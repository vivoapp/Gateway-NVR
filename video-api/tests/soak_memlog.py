#!/usr/bin/env python3
"""72-hour test helper: each container's memory once a minute, with program memory and file cache apart.

The 72-hour test's memory check (tests/soak72.py) counts memory usage minus inactive file cache, so
recently used file cache counts too. Recorders fill that cache when they write video files, and
Linux frees it when it needs the space, so it is not a leak. This log keeps the program memory
("anon") separate, as evidence for the report. It only reads the containers' cgroup files and
stops by itself at --until.

  sudo systemd-run --unit vivo-soak-memlog -p Nice=10 /usr/bin/python3 soak_memlog.py \\
    --until 2026-12-03T15:50:00Z --out /srv/vivo/video-api-soak/memlog.jsonl
"""
import argparse
import calendar
import json
import subprocess
import time
from pathlib import Path

NAMES = ("video-api", "go2rtc", "frigate", "substream", "storage")
KEYS = ("anon", "file", "active_file", "inactive_file", "shmem", "slab")
MB = 2 ** 20


def container_ids() -> dict[str, str]:
    out = subprocess.run(["docker", "ps", "--no-trunc", "--format", "{{.ID}} {{.Names}}"],
                         capture_output=True, text=True, timeout=20).stdout
    pairs = (line.split(None, 1) for line in out.splitlines() if line.strip())
    return {name: cid for cid, name in pairs if name in NAMES}


def read(cid: str) -> dict:
    base = Path(f"/sys/fs/cgroup/system.slice/docker-{cid}.scope")
    mem = {}
    for line in (base / "memory.stat").read_text().splitlines():
        key, value = line.split()
        if key in KEYS:
            mem[key] = round(int(value) / MB, 1)
    mem["current"] = round(int((base / "memory.current").read_text()) / MB, 1)
    mem["test_measure"] = round(mem["current"] - mem.get("inactive_file", 0), 1)   # what soak72.py counts
    return mem


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--until", required=True, help="UTC end, e.g. 2026-12-03T15:50:00Z")
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--every", type=float, default=60.0)
    a = ap.parse_args()
    end = calendar.timegm(time.strptime(a.until, "%Y-%m-%dT%H:%M:%SZ"))
    while time.time() < end:
        t0 = time.time()
        sample = {"t": round(t0, 1), "mem": {}}
        try:
            for name, cid in sorted(container_ids().items()):
                try:
                    sample["mem"][name] = read(cid)
                except (OSError, ValueError) as e:
                    sample["mem"][name] = {"error": str(e)}
        except (OSError, subprocess.SubprocessError) as e:
            sample["error"] = str(e)
        with a.out.open("a") as f:
            f.write(json.dumps(sample, sort_keys=True) + "\n")
        time.sleep(max(1.0, a.every - (time.time() - t0)))


if __name__ == "__main__":
    main()
