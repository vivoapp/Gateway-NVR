"""Main-stream upload names for the cloud uploader (Option C; docs/main-upload.md).

The storage guard (tools/storage_guard.py) calls this once a minute. Nothing is copied:

- Frigate keeps its main-stream segments in frigate/media/recordings/YYYY-MM-DD/HH/<camera>/MM.SS.mp4
  (UTC, about 10 s each) and deletes them by age (record_days).
- For each camera in main_upload_cameras, every finished segment gets a second name,
  recordings/main/<camera>/<YYYY-MM-DD>/<camera>_<start>Z_<end>Z.mp4 (the substream naming). It is a
  hard link: one file on the disk, two names, no extra space. The cloud uploader reads these names.
- When the uploader's index lists a name as verified in Backblaze with the same size and SHA-256, the
  upload name is removed. That deletes no video while Frigate still has its own name; after Frigate's
  retention, the video is gone once both names are. The index is one file, or a folder of files (the
  uploader writes one per day, index-YYYY-MM-DD.jsonl); every .jsonl file in the folder is read.
- recordings/main/<camera>/stream.json holds the codec, picture size and frame rate measured from the
  newest segment, so a changed camera setting shows.
- recordings/main/state.json: the newest linked segment per camera, and how far each index file was read.
"""
import calendar
import hashlib
import json
import os
import re
import time
from pathlib import Path

import mp4box
import mp4info
from substream_archiver import SEGMENT_RE, day_dir, parse_stamp, segment_name

DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
HOUR_RE = re.compile(r"^\d{2}$")
FRIGATE_FILE_RE = re.compile(r"^(?P<m>\d{2})\.(?P<s>\d{2})\.mp4$")
INDEX_FILE_RE = re.compile(r"^[^.].*\.jsonl$")   # files of an index folder; hidden ones (being written) are not
SETTLE_S = 30            # Frigate copies a finished segment from its cache: wait until the copy is done
DAMAGED_AFTER_S = 600    # a segment still unreadable after this long is skipped, not waited for
LOOKBACK_S = 900         # a segment Frigate moves in late (up to this much older than the newest) still gets its name
HOUR = 3600


def log(msg: str) -> None:
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())} {msg}", flush=True)


def _timegm(name: str) -> int:
    """Start of a YYYY-MM-DD day, UTC."""
    return calendar.timegm(time.strptime(name, "%Y-%m-%d"))


def listdir(path: Path) -> list[str]:
    try:
        return sorted(os.listdir(path))
    except OSError:
        return []


def frigate_segments(frigate_main: Path, cam: str, after: float) -> list[tuple[int, Path]]:
    """(start, path) of the camera's Frigate segments that start after `after`, oldest first."""
    first_day = time.strftime("%Y-%m-%d", time.gmtime(max(after, 0)))
    found = []
    for day in listdir(frigate_main):
        if not DATE_RE.match(day) or day < first_day:
            continue
        t0 = _timegm(day)
        for hour in listdir(frigate_main / day):
            if not HOUR_RE.match(hour) or t0 + (int(hour) + 1) * HOUR <= after:
                continue
            folder = frigate_main / day / hour / cam
            for name in listdir(folder):
                if m := FRIGATE_FILE_RE.match(name):
                    start = t0 + int(hour) * HOUR + int(m["m"]) * 60 + int(m["s"])
                    if start > after:
                        found.append((start, folder / name))
    return sorted(found)


def upload_segments(root: Path, before: float | None = None) -> list[tuple[int, Path]]:
    """(start, path) of the upload names still waiting, oldest first; only days before `before` if given."""
    found = []
    for cam in listdir(root):
        if not (root / cam).is_dir():
            continue
        for day in listdir(root / cam):
            if not DATE_RE.match(day) or (before is not None and _timegm(day) >= before):
                continue
            for name in listdir(root / cam / day):
                if m := SEGMENT_RE.match(name):
                    found.append((parse_stamp(m["start"]), root / cam / day / name))
    return sorted(found)


def oldest_waiting(root: Path) -> int | None:
    """Start of the oldest upload name still waiting for the uploader; reads one day folder per camera."""
    oldest = None
    for cam in listdir(root):
        for day in listdir(root / cam):
            if not DATE_RE.match(day):
                continue
            starts = [parse_stamp(m["start"]) for n in listdir(root / cam / day) if (m := SEGMENT_RE.match(n))]
            if starts:
                oldest = min(starts) if oldest is None else min(oldest, min(starts))
                break
    return oldest


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def load_state(path: Path) -> dict:
    try:
        state = json.loads(path.read_text())
        return state if isinstance(state, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path: Path, state: dict) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(state, indent=1, sort_keys=True) + "\n")
    os.replace(tmp, path)


class Uploads:
    def __init__(self, frigate_main: Path, root: Path, dry_run: bool = False):
        self.frigate_main, self.root, self.dry_run = frigate_main, root, dry_run
        self.state_path = root / "state.json"
        self.early_deletions = root / "early-deletions.jsonl"

    # names for new segments
    def link_new(self, cams: list[str], now: float) -> int:
        if not cams:
            return 0
        self.root.mkdir(parents=True, exist_ok=True)
        state = load_state(self.state_path)
        marks, recent = state.setdefault("linked_up_to", {}), state.setdefault("recent", {})
        starts = state.setdefault("started", {})
        made = 0
        for cam in cams:
            if cam not in marks:   # a camera newly switched on starts now; Frigate's older footage is not uploaded
                marks[cam] = starts[cam] = int(now)
                log(f"main-stream upload names for {cam} start with segments after "
                    f"{time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(now))} UTC")
                continue
            made += self.link_camera(cam, marks, recent, starts.get(cam, 0), now)
        if not self.dry_run:
            save_state(self.state_path, state)
        return made

    def link_camera(self, cam: str, marks: dict, recent: dict, started: int, now: float) -> int:
        mark = marks[cam]
        done = set(recent.get(cam, []))
        made = 0
        for start, src in frigate_segments(self.frigate_main, cam, max(mark - LOOKBACK_S, started)):
            if start <= mark and start in done:
                continue
            try:
                age = now - src.stat().st_mtime
            except OSError:
                continue           # Frigate removed it meanwhile
            if age < SETTLE_S:
                break              # still being copied; it and everything after it wait for the next pass
            problem = mp4box.cut_short(src)
            info = None
            if not problem:
                try:
                    info = mp4info.read(src)
                except (OSError, mp4info.Mp4Error) as e:
                    problem = str(e)
            if problem or not info or round(info["duration"]) < 1:
                if age < DAMAGED_AFTER_S:
                    break          # maybe still being written; try again next pass
                log(f"{cam}: skipping {src.relative_to(self.frigate_main)}: {problem or 'no length'}")
            elif self.link(cam, start, start + round(info["duration"]), src):
                made += 1
                self.note_stream(cam, info, start)
            done.add(start)
            mark = max(mark, start)
        marks[cam] = mark
        recent[cam] = sorted(s for s in done if s > mark - LOOKBACK_S)
        return made

    def link(self, cam: str, start: int, end: int, src: Path) -> bool:
        dst = day_dir(self.root, cam, start) / segment_name(cam, start, end)
        if self.dry_run:
            return True
        dst.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(src, dst)
        except FileExistsError:
            if not os.path.samefile(src, dst):
                log(f"{cam}: {dst.name} already exists and is another file; leaving both alone")
            return False
        except OSError as e:
            log(f"{cam}: could not make the upload name {dst.name}: {e}")
            return False
        return True

    def note_stream(self, cam: str, info: dict, start: int) -> None:
        details = {k: info[k] for k in ("codec", "width", "height", "fps")}
        path = self.root / cam / "stream.json"
        old = load_state(path)
        if {k: old.get(k) for k in details} == details or self.dry_run:
            return
        if old:
            log(f"{cam}: main stream changed from {[old.get(k) for k in details]} to {list(details.values())}")
        path.parent.mkdir(parents=True, exist_ok=True)
        save_state(path, {**details, "since": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(start))})

    # names the uploader has verified
    def remove_verified(self, index: Path | None) -> int:
        """Remove the upload names that the uploader's index lists as verified (same name, size and SHA-256).

        `index` is the uploader's index file, or its index folder: then every .jsonl file in it is read
        (the uploader writes one per day), each from where it stopped last time."""
        if not index:
            return 0
        state = load_state(self.state_path)
        if index.is_dir():
            try:
                entries = sorted(os.listdir(index))
            except OSError as e:                        # keep every file's place; try again next pass
                log(f"could not list the uploader's index folder: {e}")
                return 0
            state.pop("index", None)                    # left over from a single index file
            places = state.setdefault("index_files", {})
            names = [n for n in entries if INDEX_FILE_RE.match(n) and (index / n).is_file()]
            for gone in set(places) - set(names):
                del places[gone]                        # the uploader removed an old day's file
            removed = sum(self.read_index(index / n, places.setdefault(n, {})) for n in names)
        else:
            if index.is_file():
                state.pop("index_files", None)          # left over from an index folder
            removed = self.read_index(index, state.setdefault("index", {}))
        if not self.dry_run:
            save_state(self.state_path, state)
        return removed

    def read_index(self, path: Path, pos: dict) -> int:
        """Check the lines of one index file added since the last pass; `pos` holds its inode and offset."""
        try:
            st = path.stat()
        except OSError:
            return 0
        if pos.get("inode") != st.st_ino or pos.get("offset", 0) > st.st_size:
            pos.update(inode=st.st_ino, offset=0)      # a new or rewritten file: read it from the start
        if pos["offset"] == st.st_size:
            return 0
        try:
            with path.open("rb") as f:
                f.seek(pos["offset"])
                chunk = f.read()
        except OSError as e:
            log(f"could not read the uploader's index {path.name}: {e}")
            return 0
        whole = chunk[:chunk.rfind(b"\n") + 1]          # a line still being written waits for the next pass
        removed = 0
        for line in whole.splitlines():
            removed += self.check_record(line)
        pos["offset"] += len(whole)
        return removed

    def check_record(self, line: bytes) -> int:
        try:
            rec = json.loads(line)
            name = os.path.basename(str(rec["key"]))
            size, digest = int(rec["size"]), str(rec["sha256"]).lower()
        except (ValueError, KeyError, TypeError):
            return 0
        if rec.get("stream", "main") != "main" or not (m := SEGMENT_RE.match(name)):
            return 0
        path = day_dir(self.root, m["cam"], parse_stamp(m["start"])) / name
        try:
            if path.stat().st_size != size or sha256(path) != digest:
                log(f"{m['cam']}: {name} is in the index with another size or SHA-256; keeping it")
                return 0
        except OSError:
            return 0               # already removed, or never made here
        if not self.dry_run:
            path.unlink(missing_ok=True)
        return 1
