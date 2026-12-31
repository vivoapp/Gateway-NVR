#!/usr/bin/env python3
"""Simulates cameras recording video segments, for demos and tests.

Same layout and names as the gateway recorder:

    <dir>/<camera_id>/<YYYY-MM-DD>/<camera_id>_<YYYYMMDDTHHMMSS>Z.mp4     (UTC start time)

Like the real recorder it writes each segment as `<name>.mp4.part` and renames it to `.mp4` when
finished, so the uploader never sees half-written files. With `--end-in-name` the finished file carries the
end time too (`<camera_id>_<start>Z_<end>Z.mp4`, the name the M7 archiver will use).

Each file has a real MP4 header (codec, picture size, frame rate, length) and random bytes as its video, so the
uploader can read the header but no player can show a picture.

    python tools/fake_recorder.py --dir recordings --cameras 2 --interval 3 --size-mb 2
    python tools/fake_recorder.py --dir recordings/main --codec hevc --width 2560 --height 1440 --segment-seconds 10
"""
import argparse
import os
import struct
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path


FOURCC = {"h264": b"avc1", "hevc": b"hev1"}


def box(kind: bytes, *parts: bytes) -> bytes:
    body = b"".join(parts)
    return struct.pack(">I4s", 8 + len(body), kind) + body


def mp4_file(size: int, seconds: float = 60.0, fps: float = 15, codec: str = "h264",
             width: int = 640, height: int = 360) -> bytes:
    """An MP4 of `size` bytes: a header with these values, then random bytes (at least one) as the video."""
    frames, scale = round(seconds * fps), round(fps * 1000)         # every frame lasts 1000 / scale seconds
    stsd = box(b"stsd", struct.pack(">II", 0, 1), box(FOURCC[codec], bytes(78)))
    stts = box(b"stts", struct.pack(">IIII", 0, 1, frames, 1000))
    mdia = box(b"mdia",
               box(b"mdhd", struct.pack(">IIIIII", 0, 0, 0, scale, frames * 1000, 0)),
               box(b"hdlr", struct.pack(">II4s12x", 0, 0, b"vide"), b"video\0"),
               box(b"minf", box(b"stbl", stsd, stts)))
    tkhd = box(b"tkhd", bytes(76), struct.pack(">II", width << 16, height << 16))
    mvhd = box(b"mvhd", struct.pack(">IIIII", 0, 0, 0, 1000, round(seconds * 1000)), bytes(80))
    head = box(b"ftyp", b"isom", bytes(4), b"isom") + box(b"moov", mvhd, box(b"trak", tkhd, mdia))
    return head + box(b"mdat", os.urandom(max(size - len(head) - 8, 1)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default="recordings")
    ap.add_argument("--cameras", type=int, default=2)
    ap.add_argument("--interval", type=float, default=3.0, help="seconds between segments")
    ap.add_argument("--name-format", default="cam{:02d}",
                    help='camera id pattern, e.g. "VIVO-CAM-{:02d}" for the real names')
    ap.add_argument("--size-mb", type=float, default=2.0)
    ap.add_argument("--end-in-name", action="store_true",
                    help="name finished files <camera>_<start>Z_<end>Z.mp4, like the real recorder (M7); "
                         ".part files keep the short name <camera>_<start>Z.mp4.part")
    ap.add_argument("--segment-seconds", type=float, default=60.0,
                    help="length of a segment: written in the MP4 header, and with --end-in-name also in the name")
    ap.add_argument("--codec", choices=sorted(FOURCC), default="h264")
    ap.add_argument("--width", type=int, default=640)
    ap.add_argument("--height", type=int, default=360)
    ap.add_argument("--fps", type=float, default=15)
    ap.add_argument("--count", type=int, default=0, help="segments per camera (0 = run forever)")
    ap.add_argument("--start-hours-ago", type=float, default=0,
                    help="simulate a clock that starts this many hours ago (for compressed long runs)")
    ap.add_argument("--time-step", type=float, default=0,
                    help="with --start-hours-ago: simulated seconds that pass per round (60 = one segment per minute)")
    ap.add_argument("--retain-minutes", type=float, default=0,
                    help="delete own segments older than this, like the recorder's retention (0 = keep all)")
    args = ap.parse_args()

    root = Path(args.dir)
    n = 0
    try:
        while args.count == 0 or n < args.count:
            n += 1
            if args.start_hours_ago and args.time_step:
                now = (datetime.now(timezone.utc) - timedelta(hours=args.start_hours_ago)
                       + timedelta(seconds=args.time_step * (n - 1)))
            else:
                now = datetime.now(timezone.utc)
            for cam in range(1, args.cameras + 1):
                camera_id = args.name_format.format(cam)
                cam_dir = root / camera_id / now.strftime("%Y-%m-%d")
                cam_dir.mkdir(parents=True, exist_ok=True)
                stamp = now.strftime('%Y%m%dT%H%M%S')
                end = (now + timedelta(seconds=args.segment_seconds)).strftime('%Y%m%dT%H%M%S')
                final = cam_dir / (f"{camera_id}_{stamp}Z_{end}Z.mp4" if args.end_in_name else f"{camera_id}_{stamp}Z.mp4")
                if final.exists():                      # a restart in the same second: never rewrite a segment
                    continue
                part = cam_dir / f"{camera_id}_{stamp}Z.mp4.part"
                with open(part, "wb") as f:
                    f.write(mp4_file(int(args.size_mb * 1024 * 1024), args.segment_seconds, args.fps, args.codec,
                                     args.width, args.height))
                os.replace(part, final)                 # atomic: file appears complete
                print(f"recorded {final} ({final.stat().st_size} bytes)", flush=True)
            if args.retain_minutes > 0:
                cutoff = time.time() - args.retain_minutes * 60
                for old in root.glob("*/*/*.mp4"):
                    if old.stat().st_mtime < cutoff:
                        old.unlink()
            time.sleep(args.interval)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
