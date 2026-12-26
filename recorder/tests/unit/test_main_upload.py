"""Unit tests for the main-stream upload names (Option C): tools/mp4info.py, tools/main_upload.py, and
how the storage guard and the health service use them. A fake recording disk in a temporary folder.

usage: python3 -m unittest discover -s tests/unit -v
"""
import hashlib
import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import health  # noqa: E402
import main_upload as mu  # noqa: E402
import mp4info  # noqa: E402
import storage_guard as sg  # noqa: E402

HOUR = 3600
NOW = time.time() // HOUR * HOUR + 1800          # half past an hour
MB = 1_000_000


def box(kind: bytes, payload: bytes) -> bytes:
    return struct.pack(">I4s", 8 + len(payload), kind) + payload


def make_mp4(seconds: float = 10, fps: int = 25, fourcc: bytes = b"hvc1", width: int = 2880, height: int = 1620,
             body: int = 1000) -> bytes:
    """A small but well-formed MP4: ftyp, moov with one video track, mdat."""
    scale = 90000
    samples, delta = int(seconds * fps), scale // fps
    mvhd = box(b"mvhd", struct.pack(">IIIII", 0, 0, 0, 1000, int(seconds * 1000)) + bytes(80))
    tkhd = box(b"tkhd", struct.pack(">IIIII", 7, 0, 0, 1, 0) + struct.pack(">I", int(seconds * 1000)) + bytes(52)
               + struct.pack(">II", width << 16, height << 16))
    mdhd = box(b"mdhd", struct.pack(">IIIII", 0, 0, 0, scale, samples * delta) + bytes(4))
    hdlr = box(b"hdlr", bytes(8) + b"vide" + bytes(12) + b"VideoHandler\0")
    stsd = box(b"stsd", struct.pack(">II", 0, 1) + struct.pack(">I4s", 86, fourcc) + bytes(78))
    stts = box(b"stts", struct.pack(">IIII", 0, 1, samples, delta))
    stbl = box(b"stbl", stsd + stts)
    trak = box(b"trak", tkhd + box(b"mdia", mdhd + hdlr + box(b"minf", stbl)))
    return box(b"ftyp", b"isom" + bytes(4) + b"isomiso2") + box(b"moov", mvhd + trak) + box(b"mdat", b"v" * body)


class Mp4Info(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_reads_length_codec_size_and_frame_rate(self):
        f = self.dir / "a.mp4"
        f.write_bytes(make_mp4(seconds=9.96, fps=25))
        self.assertEqual(mp4info.read(f), {"duration": 9.96, "codec": "hevc", "width": 2880, "height": 1620, "fps": 25.0})
        f.write_bytes(make_mp4(seconds=60, fps=15, fourcc=b"avc1", width=640, height=360))
        self.assertEqual(mp4info.read(f), {"duration": 60.0, "codec": "h264", "width": 640, "height": 360, "fps": 15.0})

    def test_damaged_files_raise(self):
        f = self.dir / "b.mp4"
        f.write_bytes(box(b"ftyp", b"isom") + box(b"mdat", b"x" * 100))
        with self.assertRaises(mp4info.Mp4Error):
            mp4info.read(f)
        f.write_bytes(make_mp4()[:120])
        with self.assertRaises(mp4info.Mp4Error):
            mp4info.read(f)

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_matches_a_segment_made_like_frigates(self):
        out = self.dir / "seg%02d.mp4"
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i",
                        "testsrc2=size=320x180:rate=25", "-t", "12", "-c:v", "libx264", "-g", "25", "-f", "segment",
                        "-segment_time", "10", "-segment_format", "mp4", "-reset_timestamps", "1", str(out)],
                       check=True)
        info = mp4info.read(self.dir / "seg00.mp4")
        self.assertEqual((info["codec"], info["width"], info["height"], info["fps"]), ("h264", 320, 180, 25.0))
        self.assertAlmostEqual(info["duration"], 10, delta=0.2)


class Disk(unittest.TestCase):
    """A recording disk with Frigate's folders; segments are written with a given age."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.layout = sg.Layout(self.root)
        self.layout.main.mkdir(parents=True)
        quiet = mock.patch.object(mu, "log")       # tests that read the log patch it again themselves
        quiet.start()
        self.addCleanup(quiet.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def frigate(self, cam: str, start: float, age: float = 120, data: bytes | None = None) -> Path:
        start = int(start)
        f = sg.main_hour_dir(self.layout, start) / cam / time.strftime("%M.%S.mp4", time.gmtime(start))
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(make_mp4() if data is None else data)
        os.utime(f, (NOW - age, NOW - age))
        return f

    def uploads(self, dry_run=False) -> mu.Uploads:
        return mu.Uploads(self.layout.main, self.layout.main_upload, dry_run)

    def upload_name(self, cam: str, start: float, seconds: int = 10) -> Path:
        start = int(start)
        return mu.day_dir(self.layout.main_upload, cam, start) / mu.segment_name(cam, start, start + seconds)


class Linking(Disk):
    def test_first_pass_starts_now_and_older_footage_is_not_uploaded(self):
        before = self.frigate("cam01", NOW - 300)
        up = self.uploads()
        self.assertEqual(up.link_new(["cam01"], NOW), 0)
        after = self.frigate("cam01", NOW + 10, age=-1000)     # written 1010 s after NOW
        self.assertEqual(up.link_new(["cam01"], NOW + 1100), 1)
        self.assertFalse(self.upload_name("cam01", NOW - 300).exists())
        name = self.upload_name("cam01", NOW + 10)
        self.assertTrue(os.path.samefile(name, after))          # a hard link: the same file, no copy
        self.assertEqual(after.stat().st_nlink, 2)
        self.assertEqual(before.stat().st_nlink, 1)

    def start(self, up: mu.Uploads, cam="cam01", at=NOW - 3600):
        up.link_new([cam], at)

    def test_new_segments_get_names_once_settled(self):
        up = self.uploads()
        self.start(up)
        old = [self.frigate("cam01", NOW - 600 + 10 * i) for i in range(3)]
        young = self.frigate("cam01", NOW - 20, age=5)          # Frigate may still be copying it
        self.assertEqual(up.link_new(["cam01"], NOW), 3)
        self.assertTrue(all(self.upload_name("cam01", NOW - 600 + 10 * i).exists() for i in range(3)))
        self.assertFalse(self.upload_name("cam01", NOW - 20).exists())
        self.assertEqual(up.link_new(["cam01"], NOW), 0)        # nothing twice
        os.utime(young, (NOW - 60, NOW - 60))
        self.assertEqual(up.link_new(["cam01"], NOW), 1)
        self.assertEqual(old[0].stat().st_nlink, 2)

    def test_names_are_not_made_again_after_the_uploader_verified_them(self):
        up = self.uploads()
        self.start(up)
        self.frigate("cam01", NOW - 600)
        up.link_new(["cam01"], NOW)
        self.upload_name("cam01", NOW - 600).unlink()           # removed after verification
        self.assertEqual(up.link_new(["cam01"], NOW + 60), 0)
        self.assertFalse(self.upload_name("cam01", NOW - 600).exists())

    def test_a_segment_moved_in_late_still_gets_its_name(self):
        up = self.uploads()
        self.start(up)
        self.frigate("cam01", NOW - 300)
        up.link_new(["cam01"], NOW)
        self.frigate("cam01", NOW - 310)                        # older, but appeared after the pass
        self.assertEqual(up.link_new(["cam01"], NOW + 60), 1)
        self.assertTrue(self.upload_name("cam01", NOW - 310).exists())

    def test_damaged_segments_wait_then_are_skipped(self):
        up = self.uploads()
        self.start(up)
        bad = self.frigate("cam01", NOW - 900, age=120, data=make_mp4()[:200])
        self.frigate("cam01", NOW - 890, age=110)
        self.assertEqual(up.link_new(["cam01"], NOW), 0)        # might still be written: wait
        os.utime(bad, (NOW - 900, NOW - 900))
        with mock.patch.object(mu, "log") as log:
            self.assertEqual(up.link_new(["cam01"], NOW), 1)
        self.assertIn("skipping", log.call_args_list[0].args[0])
        self.assertFalse(self.upload_name("cam01", NOW - 900).exists())

    def test_end_time_comes_from_the_segment_length(self):
        up = self.uploads()
        self.start(up)
        self.frigate("cam01", NOW - 600, data=make_mp4(seconds=9.6))
        up.link_new(["cam01"], NOW)
        self.assertTrue(self.upload_name("cam01", NOW - 600, seconds=10).exists())

    def test_stream_details_follow_the_newest_segment(self):
        up = self.uploads()
        self.start(up)
        self.frigate("cam01", NOW - 600)
        up.link_new(["cam01"], NOW)
        details = json.loads((self.layout.main_upload / "cam01" / "stream.json").read_text())
        self.assertEqual({k: details[k] for k in ("codec", "width", "height", "fps")},
                         {"codec": "hevc", "width": 2880, "height": 1620, "fps": 25.0})
        self.frigate("cam01", NOW - 590, data=make_mp4(fps=15))
        with mock.patch.object(mu, "log") as log:
            up.link_new(["cam01"], NOW)
        self.assertIn("main stream changed", log.call_args_list[0].args[0])
        self.assertEqual(json.loads((self.layout.main_upload / "cam01" / "stream.json").read_text())["fps"], 15.0)

    def test_only_the_chosen_cameras_get_names(self):
        up = self.uploads()
        self.start(up)
        self.frigate("cam02", NOW - 600)
        up.link_new(["cam01"], NOW)
        self.assertFalse((self.layout.main_upload / "cam02").exists())

    def test_dry_run_makes_nothing(self):
        up = self.uploads()
        self.start(up)
        up = self.uploads(dry_run=True)
        self.frigate("cam01", NOW - 600)
        self.assertEqual(up.link_new(["cam01"], NOW), 1)
        self.assertFalse(self.upload_name("cam01", NOW - 600).exists())


class Verified(Disk):
    def setUp(self):
        super().setUp()
        self.up = self.uploads()
        self.up.link_new(["cam01"], NOW - 3600)
        self.src = [self.frigate("cam01", NOW - 600 + 10 * i) for i in range(3)]
        self.up.link_new(["cam01"], NOW)
        self.index = self.root / "cloud" / "main-index.jsonl"
        self.index.parent.mkdir()

    def record(self, start: float, **change) -> str:
        name = self.upload_name("cam01", start)
        data = name.read_bytes()
        rec = {"bucket": "b", "camera_id": "cam01", "key": f"gw/main/cam01/{name.name}", "size": len(data),
               "sha256": hashlib.sha256(data).hexdigest(), "stream": "main", "schema": 2}
        rec.update(change)
        return json.dumps(rec) + "\n"

    def test_verified_names_are_removed_and_the_video_stays(self):
        self.index.write_text(self.record(NOW - 600) + self.record(NOW - 590))
        self.assertEqual(self.up.remove_verified(self.index), 2)
        self.assertFalse(self.upload_name("cam01", NOW - 600).exists())
        self.assertTrue(self.src[0].exists())                   # Frigate's own name keeps it for its 7 days
        self.assertEqual(self.src[0].stat().st_nlink, 1)
        self.assertTrue(self.upload_name("cam01", NOW - 580).exists())

    def test_a_different_size_or_hash_keeps_the_name(self):
        self.index.write_text(self.record(NOW - 600, size=1) + self.record(NOW - 590, sha256="0" * 64))
        with mock.patch.object(mu, "log"):
            self.assertEqual(self.up.remove_verified(self.index), 0)
        self.assertTrue(self.upload_name("cam01", NOW - 600).exists() and self.upload_name("cam01", NOW - 590).exists())

    def test_the_index_is_read_once_and_a_half_written_line_waits(self):
        line = self.record(NOW - 580)
        self.index.write_text(self.record(NOW - 600) + line[:20])
        self.assertEqual(self.up.remove_verified(self.index), 1)
        with self.index.open("a") as f:
            f.write(line[20:])
        self.assertEqual(self.up.remove_verified(self.index), 1)
        self.assertEqual(self.up.remove_verified(self.index), 0)

    def test_a_new_index_file_is_read_from_the_start(self):
        self.index.write_text(self.record(NOW - 600))
        self.up.remove_verified(self.index)
        fresh = self.index.with_name("new.jsonl")
        fresh.write_text(self.record(NOW - 590))
        os.replace(fresh, self.index)                           # rotated: another file under the same name
        self.assertEqual(self.up.remove_verified(self.index), 1)

    def test_substream_records_and_bad_lines_are_ignored(self):
        self.index.write_text("not json\n" + self.record(NOW - 600, stream="sub") + '{"key": 5}\n')
        self.assertEqual(self.up.remove_verified(self.index), 0)
        self.assertTrue(self.upload_name("cam01", NOW - 600).exists())

    def test_no_index_yet(self):
        self.assertEqual(self.up.remove_verified(self.root / "missing.jsonl"), 0)
        self.assertEqual(self.up.remove_verified(None), 0)

    # an index folder: the uploader writes one file per day, index-YYYY-MM-DD.jsonl
    def folder(self) -> Path:
        folder = self.root / "cloud-main" / "index"
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def test_an_index_folder_reads_every_daily_file(self):
        folder = self.folder()
        (folder / "index-2026-12-06.jsonl").write_text(self.record(NOW - 600))
        (folder / "index-2026-12-07.jsonl").write_text(self.record(NOW - 590) + self.record(NOW - 580))
        self.assertEqual(self.up.remove_verified(folder), 3)
        self.assertFalse(any(self.upload_name("cam01", NOW - s).exists() for s in (600, 590, 580)))
        self.assertTrue(all(src.exists() for src in self.src))  # Frigate's own names keep the video

    def test_each_daily_file_keeps_its_own_place(self):
        folder = self.folder()
        old, new = folder / "index-2026-12-06.jsonl", folder / "index-2026-12-07.jsonl"
        line = self.record(NOW - 580)
        old.write_text(self.record(NOW - 600))
        new.write_text(self.record(NOW - 590) + line[:20])     # a line still being written
        self.assertEqual(self.up.remove_verified(folder), 2)
        with new.open("a") as f:
            f.write(line[20:])
        self.assertEqual(self.up.remove_verified(folder), 1)
        self.assertEqual(self.up.remove_verified(folder), 0)
        places = json.loads((self.root / "recordings" / "main" / "state.json").read_text())["index_files"]
        self.assertEqual({n: p["offset"] for n, p in places.items()},
                         {old.name: old.stat().st_size, new.name: new.stat().st_size})

    def test_a_new_day_is_read_and_a_removed_day_is_forgotten(self):
        folder = self.folder()
        old = folder / "index-2026-12-06.jsonl"
        old.write_text(self.record(NOW - 600))
        self.up.remove_verified(folder)
        old.unlink()                                            # the uploader's own retention
        (folder / "index-2026-12-07.jsonl").write_text(self.record(NOW - 590))
        self.assertEqual(self.up.remove_verified(folder), 1)
        places = json.loads((self.root / "recordings" / "main" / "state.json").read_text())["index_files"]
        self.assertEqual(list(places), ["index-2026-12-07.jsonl"])

    def test_the_uploaders_real_line_format(self):
        """The format seen in Haris's index on the gateway (Dec 7 2026): schema 1, no "stream" field,
        key = prefix/<camera>/<day>/<file name>."""
        name = self.upload_name("cam01", NOW - 600)
        data = name.read_bytes()
        day = name.parent.name
        rec = {"bucket": "Vivocontrol", "camera_id": "cam01", "end_utc": "x", "etag": "e",
               "key": f"main-dev-gateway-01/cam01/{day}/{name.name}", "schema": 1,
               "sha256": hashlib.sha256(data).hexdigest(), "size": len(data), "start_utc": "x", "uploaded_at": "x"}
        folder = self.folder()
        (folder / f"index-{day}.jsonl").write_text(json.dumps(rec) + "\n")
        self.assertEqual(self.up.remove_verified(folder), 1)
        self.assertFalse(name.exists())

    def test_a_folder_that_cannot_be_listed_keeps_every_place(self):
        folder = self.folder()
        (folder / "index-2026-12-07.jsonl").write_text(self.record(NOW - 600))
        self.up.remove_verified(folder)
        state = self.root / "recordings" / "main" / "state.json"
        before = json.loads(state.read_text())["index_files"]
        with mock.patch.object(mu.os, "listdir", side_effect=PermissionError("denied")):
            self.assertEqual(self.up.remove_verified(folder), 0)
        self.assertEqual(json.loads(state.read_text())["index_files"], before)

    def test_switching_from_a_file_to_a_folder_drops_the_old_place(self):
        self.index.write_text(self.record(NOW - 600))
        self.up.remove_verified(self.index)
        folder = self.folder()
        (folder / "index-2026-12-07.jsonl").write_text(self.record(NOW - 590))
        self.assertEqual(self.up.remove_verified(folder), 1)
        state = json.loads((self.root / "recordings" / "main" / "state.json").read_text())
        self.assertNotIn("index", state)
        self.assertIn("index-2026-12-07.jsonl", state["index_files"])

    def test_other_files_in_the_folder_are_ignored(self):
        folder = self.folder()
        (folder / ".index-2026-12-07.jsonl.tmp").write_text(self.record(NOW - 600))
        (folder / "notes.txt").write_text(self.record(NOW - 590))
        (folder / "old.jsonl").mkdir()
        self.assertEqual(self.up.remove_verified(folder), 0)
        self.assertTrue(self.upload_name("cam01", NOW - 600).exists())

    def test_a_folder_made_after_the_setting_is_read_once_it_exists(self):
        folder = self.root / "cloud-main" / "index"
        self.assertEqual(self.up.remove_verified(folder), 0)    # not there yet: nothing happens
        self.folder()
        (folder / "index-2026-12-07.jsonl").write_text(self.record(NOW - 600))
        self.assertEqual(self.up.remove_verified(folder), 1)

    def test_the_storage_guard_reads_a_folder_setting(self):
        folder = self.folder()
        (folder / "index-2026-12-07.jsonl").write_text(self.record(NOW - 600))
        policy = {"cameras": ["cam01"], "main_upload_cameras": ["cam01"], "main_upload_index": "cloud-main/index"}
        with mock.patch.object(sg, "log"):
            sg.Guard(self.layout, policy).main_uploads(NOW)
        self.assertFalse(self.upload_name("cam01", NOW - 600).exists())
        self.assertTrue(self.upload_name("cam01", NOW - 590).exists())


class FakeDisk:
    """A disk of `total` bytes; a file with two names counts once, as on the real disk."""

    def __init__(self, root: Path, total: int):
        self.root, self.total = root, total

    def usage(self, _path):
        used = sg.disk_bytes(sg.tree_files(self.root))
        return used, self.total - used, 100.0 * used / self.total


class Pressure(Disk):
    """The safe limit with upload names: verified footage goes first, footage not yet uploaded last."""

    def fake_api(self, method, path, body=None, timeout=0):
        if method == "DELETE" and path.startswith("/recordings/start/"):
            for f in sg.tree_files(sg.main_hour_dir(self.layout, int(path.split("/")[3]))):
                f.unlink()
        return {"success": True}

    def hour_of_segments(self, start: int, cams=("cam01", "cam02"), size=MB):
        for cam in cams:
            for i in range(2):
                self.frigate(cam, start + 600 * i, data=make_mp4(body=size))

    def run_guard(self, total: int, limit: float, target: float) -> int:
        policy = {"substream_days": 3, "export_days": 7, "disk_limit_percent": 90, "disk_target_percent": 85,
                  "cameras": ["cam01", "cam02"], "main_upload_cameras": ["cam01"]}
        disk = FakeDisk(self.root, total)
        with mock.patch.object(sg, "disk_usage", disk.usage), mock.patch.object(sg, "frigate_api", self.fake_api), \
                mock.patch.object(sg, "log"), mock.patch.object(mu, "log"):
            return sg.Guard(self.layout, policy).relieve_pressure(NOW, limit, target)

    def test_hours_not_yet_uploaded_stay_while_verified_ones_free_space(self):
        up = self.uploads()
        up.link_new(["cam01"], NOW - 10 * HOUR)
        old, new = int(NOW - 6 * HOUR) // HOUR * HOUR, int(NOW - 3 * HOUR) // HOUR * HOUR
        self.hour_of_segments(old, cams=("cam01",))             # cam01's oldest hour: not uploaded yet
        up.link_new(["cam01"], NOW)
        self.hour_of_segments(new, cams=("cam02",))             # cam02 is not uploaded: nothing waits on it
        self.hour_of_segments(int(NOW) // HOUR * HOUR, cams=("cam02",))   # the current hour
        hours = self.run_guard(total=8 * MB, limit=70, target=60)       # 6 MB used: 75 %
        self.assertEqual(hours, 1)
        self.assertEqual(sg.main_hours(self.layout)[0], old)    # the older, unverified hour is still there
        self.assertNotIn(new, sg.main_hours(self.layout))
        self.assertFalse(self.layout.main_early_deletions.exists())

    def test_footage_not_yet_uploaded_goes_last_and_is_listed(self):
        up = self.uploads()
        up.link_new(["cam01"], NOW - 10 * HOUR)
        old = int(NOW - 6 * HOUR) // HOUR * HOUR
        self.hour_of_segments(old, cams=("cam01",))
        self.hour_of_segments(old + HOUR, cams=("cam01",))
        up.link_new(["cam01"], NOW)
        hours = self.run_guard(total=6 * MB, limit=60, target=50)       # 4 MB, every file linked: 67 %
        self.assertEqual(hours, 1)
        self.assertNotIn(old, sg.main_hours(self.layout))
        self.assertFalse(self.upload_name("cam01", old).exists())
        self.assertTrue(self.upload_name("cam01", old + HOUR).exists())
        recs = sg.read_early_deletions(self.layout.main_early_deletions)
        self.assertEqual([(r["camera"], r["start"], r["segments"]) for r in recs], [("cam01", sg.iso(old), 2)])

    def test_without_upload_names_nothing_changes(self):
        for h in (6, 5):
            self.hour_of_segments(int(NOW - h * HOUR) // HOUR * HOUR)
        self.assertEqual(self.run_guard(total=10 * MB, limit=70, target=50), 1)   # 8 -> 4 MB: 80 -> 40 %

    def test_lab_disk_counts_a_linked_file_once(self):
        up = self.uploads()
        up.link_new(["cam01"], NOW - 10 * HOUR)
        self.hour_of_segments(int(NOW - 6 * HOUR) // HOUR * HOUR, cams=("cam01",), size=MB)
        up.link_new(["cam01"], NOW)
        frigate_files, upload_dir = sg.tree_files(self.layout.main), sg.tree_files(self.layout.main_upload)
        notes = [f for f in upload_dir if f.suffix == ".json"]
        self.assertEqual(len(upload_dir) - len(notes), len(frigate_files))
        self.assertEqual(sg.disk_bytes(sg.tree_files(self.root)), sg.size_of(frigate_files) + sg.size_of(notes))


class HealthAlerts(Disk):
    def snap(self, main_upload: dict) -> dict:
        return {"disk": {"path": "/srv/vivo", "mounted": True, "percent_used": 20.0, "limit_percent": 90,
                         "main_upload": main_upload},
                "gateway": {"clock": {"synced": True, "offset_s": 0.0}}, "recorder": {"frigate_up": True}}

    def test_waiting_too_long_is_a_warning(self):
        a = health.evaluate(self.snap({"oldest_waiting": sg.iso(NOW - 25 * HOUR)}), {}, NOW)
        self.assertEqual([(x["alert"], x["level"]) for x in a], [("upload_waiting", "warning")])
        self.assertEqual(health.evaluate(self.snap({"oldest_waiting": sg.iso(NOW - 2 * HOUR)}), {}, NOW), [])

    def test_deleted_before_upload_is_critical(self):
        rec = {"camera": "cam01", "start": sg.iso(NOW - 9 * HOUR), "end": sg.iso(NOW - 8 * HOUR),
               "deleted_at": sg.iso(NOW - 60), "segments": 360}
        a = health.evaluate(self.snap({"deleted_before_upload": [rec]}), {}, NOW)
        self.assertEqual([(x["alert"], x["target"], x["level"]) for x in a],
                         [("main_deleted_before_upload", "cam01/main", "critical")])

    def test_snapshot_reads_the_upload_folder(self):
        up = self.uploads()
        up.link_new(["cam01"], NOW - 3600)
        self.frigate("cam01", NOW - 600)
        up.link_new(["cam01"], NOW)
        part = health.Collector.main_upload(None, self.root, NOW)
        self.assertEqual(part["oldest_waiting"], sg.iso(int(NOW - 600)))
        self.assertEqual(part["deleted_before_upload"], [])
