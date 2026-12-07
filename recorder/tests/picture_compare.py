#!/usr/bin/env python3
"""Picture comparison for the 1080p cloud recording options (retest plan step 1, Nov 30 2026).

usage (on the gateway, as root; nothing to install, it can be piped in):
  sudo python3 tests/picture_compare.py [--camera cam01]

What it does, all on the gateway:
- Picks three 10-second main-stream segments from the last 24 hours: the brightest daylight hour
  (10:00 to 15:00 site time) and the darkest hour of one camera (night mode first), and the biggest
  segment of any camera (the busiest scene).
- Converts each to what Option B would upload: 1920x1080 H.264 at 15 fps with Quick Sync (VA-API), at
  600 kbit/s (ButterflyMX's figure) and 1 Mbit/s (close to Option A2), and times the conversion.
- Scores each conversion against the original main stream scaled to 1080p: VMAF (0 to 100), SSIM and
  PSNR. Option C uploads the original itself, so it is the reference.
- Saves one still per version (today's 640x360 substream, the main stream, both conversions) in
  /srv/vivo/picture-compare/<time>/, root only. The stills stay on the gateway.
- Writes a report with numbers only to /opt/vivo-gateway/reports/.

Safety: recordings are mounted read-only into a throwaway container from the Frigate image (its
ffmpeg), with 1 CPU, no network and the render device only; the container and the converted clips are
removed at the end. Recording, cameras and the uploader are not touched.
"""
import argparse
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

REC = Path("/srv/vivo/frigate/media/recordings")
SUB = Path("/srv/vivo/recordings/substream")
WORK = Path("/tmp/vivo-picture-compare")          # converted clips, removed at the end
KEEP_ROOT = Path("/srv/vivo/picture-compare")      # stills, root only
REPORTS = Path("/opt/vivo-gateway/reports")
PROBE = "vivo-picture-compare"
RATES = (600, 1000)                                 # kbit/s for the 1080p H.264 versions
STILL_AT = 5.0                                      # seconds into each segment
SITE_TZ = ZoneInfo("America/New_York")             # the site's local time, for day and night
FIND_FF = 'F="$(ls /usr/lib/ffmpeg/*/bin/$0 | sort -V | tail -1)"; exec "$F" "$@"'


def run(cmd: list[str], timeout: float = 120) -> str:
    return subprocess.run(cmd, check=True, capture_output=True, text=True, timeout=timeout).stdout


def tool(name: str, *args: str, timeout: float = 900) -> tuple[int, str, str]:
    p = subprocess.run(["docker", "exec", PROBE, "sh", "-c", FIND_FF, name, *args],
                       capture_output=True, text=True, timeout=timeout)
    return p.returncode, p.stdout, p.stderr


def seg_start(path: Path) -> datetime:
    """REC/YYYY-MM-DD/HH/camXX/MM.SS.mp4, in UTC."""
    day, hour, _cam, name = path.parts[-4:]
    mm, ss = name[:-4].split(".")
    return datetime.strptime(f"{day} {hour}:{mm}:{ss}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)


def segments(cam: str | None, since: datetime, until: datetime) -> list[Path]:
    out = []
    t = since.replace(minute=0, second=0, microsecond=0)
    while t <= until:
        folder = REC / t.strftime("%Y-%m-%d") / t.strftime("%H")
        for camdir in ([folder / cam] if cam else sorted(folder.glob("cam*"))):
            for f in sorted(camdir.glob("*.mp4")):
                if since <= seg_start(f) <= until:
                    out.append(f)
        t += timedelta(hours=1)
    return out


def inside(path: Path, root: Path, mount: str) -> str:
    return f"{mount}/{path.relative_to(root)}"


def duration(container_path: str) -> float:
    rc, out, _ = tool("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", container_path)
    return float(out.strip()) if rc == 0 and out.strip() else 10.0


def light(container_path: str) -> tuple[float, float]:
    """Average brightness (Y) and colour (saturation) of the frame 1 s in, from a small copy."""
    rc, _, err = tool("ffmpeg", "-hide_banner", "-nostats", "-v", "info", "-ss", "1", "-i", container_path,
                      "-frames:v", "1", "-vf", "scale=320:180,signalstats,metadata=mode=print", "-f", "null", "-")
    y = re.search(r"signalstats\.YAVG=([\d.]+)", err)
    s = re.search(r"signalstats\.SATAVG=([\d.]+)", err)
    return (float(y.group(1)), float(s.group(1))) if y and s else (-1.0, -1.0)


def convert(src: str, rate: int, out: str) -> dict:
    """1080p H.264 with Quick Sync; the N150 may offer only the low-power encoder, so try both."""
    for low_power in ("0", "1"):
        rc, _, err = tool("ffmpeg", "-hide_banner", "-nostats", "-v", "info", "-benchmark", "-y",
                          "-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128", "-hwaccel_output_format", "vaapi",
                          "-i", src, "-an", "-vf", "fps=15,scale_vaapi=w=1920:h=1080",
                          "-c:v", "h264_vaapi", "-low_power", low_power, "-profile:v", "high", "-b:v", f"{rate}k",
                          "-maxrate", f"{rate * 3 // 2}k", "-bufsize", f"{rate * 2}k", "-g", "15", out)
        if rc == 0:
            break
    if rc != 0:
        raise RuntimeError(f"conversion failed: {err.strip().splitlines()[-3:]}")
    b = re.search(r"bench: utime=([\d.]+)s stime=([\d.]+)s rtime=([\d.]+)s", err)
    return {"utime": float(b.group(1)), "stime": float(b.group(2)), "rtime": float(b.group(3))} if b else {}


def score(dist: str, ref: str, log: str) -> dict:
    graph = ("[0:v]format=yuv420p,setpts=PTS-STARTPTS[d];"
             "[1:v]fps=15,scale=1920:1080:flags=bicubic,format=yuv420p,setpts=PTS-STARTPTS[r];"
             f"[d][r]libvmaf=model=version=vmaf_v0.6.1:feature=name=psnr|name=float_ssim:n_threads=1:"
             f"log_fmt=json:log_path={log}")
    rc, _, err = tool("ffmpeg", "-hide_banner", "-nostats", "-v", "error",
                      "-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128", "-i", dist,
                      "-hwaccel", "vaapi", "-hwaccel_device", "/dev/dri/renderD128", "-i", ref,
                      "-lavfi", graph, "-f", "null", "-", timeout=1800)
    if rc != 0:
        raise RuntimeError(f"scoring failed: {err.strip().splitlines()[-3:]}")
    pooled = json.loads((WORK / Path(log).name).read_text())["pooled_metrics"]
    return {"vmaf": pooled["vmaf"]["mean"], "vmaf_min": pooled["vmaf"]["min"],
            "ssim": pooled["float_ssim"]["mean"], "psnr": pooled["psnr_y"]["mean"]}


def still(src: str, at: float, out: str) -> bool:
    rc, _, _ = tool("ffmpeg", "-hide_banner", "-v", "error", "-y", "-ss", f"{at:.3f}", "-i", src,
                    "-frames:v", "1", "-q:v", "2", out)
    return rc == 0


def substream_at(cam: str, t: datetime) -> tuple[Path, float] | None:
    for day in {t.strftime("%Y-%m-%d"), (t - timedelta(minutes=2)).strftime("%Y-%m-%d")}:
        for f in sorted((SUB / cam / day).glob(f"{cam}_*Z_*Z.mp4")):
            m = re.match(rf"{cam}_(\d{{8}}T\d{{6}})Z_(\d{{8}}T\d{{6}})Z\.mp4$", f.name)
            if not m:
                continue
            a, b = (datetime.strptime(x, "%Y%m%dT%H%M%S").replace(tzinfo=timezone.utc) for x in m.groups())
            if a <= t < b:
                return f, (t - a).total_seconds()
    return None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--camera", default="cam01", help="camera for the day and night samples")
    ap.add_argument("--day-hours", default="10-15", help="site-time hours counted as daylight, from-to")
    a = ap.parse_args()
    if os.geteuid() != 0:
        raise SystemExit("run it with sudo")

    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    keep = KEEP_ROOT / stamp
    now = datetime.now(timezone.utc)
    since, until = now - timedelta(hours=24), now - timedelta(minutes=5)
    t0 = time.time()

    image = run(["docker", "inspect", "frigate", "--format", "{{.Config.Image}}"]).strip()
    subprocess.run(["docker", "rm", "-f", PROBE], capture_output=True)
    subprocess.run(["rm", "-rf", "--", "/tmp/vivo-picture-compare"], check=True)
    WORK.mkdir(mode=0o700)
    KEEP_ROOT.mkdir(mode=0o700, exist_ok=True)
    keep.mkdir(mode=0o700)
    run(["docker", "run", "-d", "--rm", "--name", PROBE, "--network", "none", "--cpus", "1",
         "--device", "/dev/dri/renderD128", "-v", f"{REC}:/rec:ro", "-v", f"{SUB}:/sub:ro",
         "-v", f"{WORK}:/w", "-v", f"{keep}:/keep", "--entrypoint", "sleep", image, "3600"])
    try:
        # 1. the three samples
        busiest = max(segments(None, since, until), key=lambda f: f.stat().st_size)
        hourly = {}
        for f in segments(a.camera, since, until):
            st = seg_start(f)
            key = st.strftime("%Y-%m-%d %H")
            if key not in hourly or abs(st.minute - 30) < abs(seg_start(hourly[key]).minute - 30):
                hourly[key] = f
        lights = {f: light(inside(f, REC, "/rec")) for f in hourly.values()}
        lights = {f: v for f, v in lights.items() if v[0] >= 0}
        lo, hi = (int(x) for x in a.day_hours.split("-"))
        daylight = {f: v for f, v in lights.items() if lo <= seg_start(f).astimezone(SITE_TZ).hour < hi}
        day = max(daylight or lights, key=lambda f: lights[f][0])
        night = min(lights, key=lambda f: (lights[f][1], lights[f][0]))
        picks = [("day", day, f"brightest daylight hour of {a.camera} (brightness {lights[day][0]:.0f}, colour {lights[day][1]:.1f})"),
                 ("night", night, f"darkest hour of {a.camera}, night mode first (brightness {lights[night][0]:.0f}, colour {lights[night][1]:.1f})"),
                 ("busy", busiest, "biggest 10-second segment of all 10 cameras")]

        rows, speed, stills = [], [], []
        for label, f, why in picks:
            cam, start = f.parts[-2], seg_start(f)
            src = inside(f, REC, "/rec")
            dur = duration(src)
            main_kbps = f.stat().st_size * 8 / dur / 1000
            entry = {"label": label, "camera": cam, "start": start.strftime("%Y-%m-%d %H:%M:%S"),
                     "local": start.astimezone(SITE_TZ).strftime("%a %H:%M"), "why": why,
                     "main_kbps": main_kbps, "versions": {}}
            if still(src, STILL_AT, f"/keep/{label}-{cam}-C-main-2880x1620.jpg"):
                stills.append(f"{label}-{cam}-C-main-2880x1620.jpg")
            sub = substream_at(cam, start + timedelta(seconds=STILL_AT))
            if sub and still(inside(sub[0], SUB, "/sub"), sub[1], f"/keep/{label}-{cam}-today-640x360.jpg"):
                stills.append(f"{label}-{cam}-today-640x360.jpg")
            for rate in RATES:
                out = f"/w/{label}-{rate}k.mp4"
                bench = convert(src, rate, out)
                size = (WORK / f"{label}-{rate}k.mp4").stat().st_size
                q = score(out, src, f"/w/{label}-{rate}k.json")
                entry["versions"][rate] = {**q, "kbps": size * 8 / dur / 1000}
                if bench:
                    speed.append({"label": label, "rate": rate, "seconds": dur, **bench})
                if still(out, STILL_AT, f"/keep/{label}-{cam}-B-{rate}k-1920x1080.jpg"):
                    stills.append(f"{label}-{cam}-B-{rate}k-1920x1080.jpg")
            rows.append(entry)
            print(f"{label}: {cam} {entry['start']} done", flush=True)
    finally:
        subprocess.run(["docker", "rm", "-f", PROBE], capture_output=True)
        subprocess.run(["rm", "-rf", "--", "/tmp/vivo-picture-compare"])

    md = ["# Picture comparison for the 1080p cloud options", "",
          f"Run on the reference gateway (vivo-n150) at {stamp}, {time.time() - t0:.0f} s. All times UTC. "
          "Three 10-second main-stream segments from the last 24 hours. Option B versions made with Quick Sync "
          "(VA-API, h264_vaapi), 1920x1080, 15 fps, keyframe every 1 s. Scores against the original main stream "
          "scaled to 1080p: VMAF 0 to 100 (about 93 and up is hard to tell apart from the original on a normal "
          "screen; 80 to 90 is good; below 70 shows clear loss), SSIM (1.0 = identical) and PSNR in dB. "
          "Option C uploads the original itself, so it is the reference (VMAF 100).", "",
          "## Samples", "", "| Sample | Camera | Start (UTC) | New York time | Why | Main stream in this segment |",
          "|---|---|---|---|---|---|"]
    md += [f"| {r['label']} | {r['camera']} | {r['start']} | {r['local']} | {r['why']} | {r['main_kbps']:.0f} kbit/s |" for r in rows]
    md += ["", "## Picture quality of the 1080p H.264 versions (Option B, and close to A2 at 1 Mbit/s)", "",
           "| Sample | Target | Real bitrate | VMAF mean | VMAF worst frame | SSIM | PSNR |", "|---|---|---|---|---|---|---|"]
    for r in rows:
        for rate, v in r["versions"].items():
            md.append(f"| {r['label']} | {rate} kbit/s | {v['kbps']:.0f} kbit/s | {v['vmaf']:.1f} | {v['vmaf_min']:.1f} | "
                      f"{v['ssim']:.4f} | {v['psnr']:.2f} dB |")
    md += ["", "## Quick Sync conversion speed (one stream at a time, decode 2880x1620 H.265, scale, encode 1080p H.264)", "",
           "| Sample | Target | Video length | Wall time | Faster than real time | CPU time |", "|---|---|---|---|---|---|"]
    md += [f"| {s['label']} | {s['rate']} kbit/s | {s['seconds']:.1f} s | {s['rtime']:.2f} s | {s['seconds'] / s['rtime']:.1f}x | "
           f"{s['utime'] + s['stime']:.2f} s |" for s in speed]
    md += ["", "One stream at a time only. Ten cameras converting all the time, next to Frigate's own decoding, is "
           "not measured here; that is the load test Option B would need."]
    md += ["", f"## Light per hour, {a.camera} (frame 1 s into the segment nearest half past)", "",
           "| Hour (UTC) | New York time | Brightness (0 to 255) | Colour | Mode |", "|---|---|---|---|---|"]
    md += [f"| {seg_start(f):%m-%d %H:%M} | {seg_start(f).astimezone(SITE_TZ):%a %H:%M} | {y:.0f} | {c:.1f} | "
           f"{'black and white (night mode)' if c < 0.5 else 'colour'} |" for f, (y, c) in sorted(lights.items(), key=lambda kv: seg_start(kv[0]))]
    md += ["", "## Stills", "", f"Kept on the gateway, root only, in `{keep}` (not in this report):", ""]
    md += [f"- {s}" for s in stills]
    REPORTS.mkdir(exist_ok=True)
    path = REPORTS / f"picture-compare-{stamp}.md"
    path.write_text("\n".join(md) + "\n")
    print("\n".join(md))
    print(f"\nreport: {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
