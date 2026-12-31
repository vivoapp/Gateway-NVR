"""The six fields of the index record that describe the video: stream, codec, width, height, fps, duration_s.

`tests/data` holds two small real files made with ffmpeg (black picture), shaped like the gateway's:
H.265 2560x1440 with AAC sound for the main stream, H.264 640x360 for the substream. The expected values
are what ffprobe prints for them. A third file has uneven frame times, as real cameras do.
"""
import json
import logging
import os
import random
import sqlite3
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import m19_acceptance as acc  # noqa: E402
from fake_recorder import mp4_file  # noqa: E402

from conftest import BASE, seg_key, seg_rel, sha, step, write_segment  # noqa: E402
from segment_uploader.config import load_config  # noqa: E402
from segment_uploader.index import IndexSink  # noqa: E402
from segment_uploader.mp4info import VIDEO_FIELDS, video_fields  # noqa: E402
from test_status_and_config import write_config  # noqa: E402

DATA = Path(__file__).resolve().parent / "data"
MAIN = DATA / "main_hevc_2560x1440_15fps.mp4"
SUB = DATA / "sub_h264_640x360_25fps.mp4"
EXPECTED = {
    "main": {"codec": "hevc", "width": 2560, "height": 1440, "fps": 15.0, "duration_s": 10.0},
    "sub": {"codec": "h264", "width": 640, "height": 360, "fps": 25.0, "duration_s": 59.96},
}
FILES = {"main": MAIN, "sub": SUB}
# The state file exactly as version 0.1.0 (on the gateway until this change) creates it.
SCHEMA_0_1_0 = """
CREATE TABLE IF NOT EXISTS segments (
    key             TEXT PRIMARY KEY,   -- object key = logical identity of the segment
    rel_path        TEXT NOT NULL,
    camera_id       TEXT,               -- from the file name
    start_utc       INTEGER,            -- segment start, seconds since the epoch (UTC)
    end_utc         INTEGER,            -- segment end (start + nominal length unless the name has it)
    size            INTEGER NOT NULL,
    mtime_ns        INTEGER NOT NULL,
    sha256          TEXT,
    md5             TEXT,
    state           TEXT NOT NULL,
    attempts        INTEGER NOT NULL DEFAULT 0,
    next_attempt_at REAL NOT NULL DEFAULT 0,
    last_error      TEXT,
    etag            TEXT,
    first_seen      REAL NOT NULL,
    uploaded_at     REAL,
    local_deleted   INTEGER NOT NULL DEFAULT 0,   -- unused: kept so older state files still open
    index_sent      INTEGER NOT NULL DEFAULT 0    -- 1 once the index record was handed to the sink, 2 = given up (a record that cannot be built)
);
CREATE INDEX IF NOT EXISTS idx_segments_due ON segments (state, next_attempt_at);
"""
OLD_FIELDS = {"schema", "camera_id", "start_utc", "end_utc", "bucket", "key", "size", "sha256", "etag", "uploaded_at"}


class ListSink(IndexSink):
    def __init__(self):
        self.records = []

    def emit(self, record):
        self.records.append(record)


# ---- reading the header -------------------------------------------------------------------------------

@pytest.mark.parametrize("stream", ["main", "sub"])
def test_the_header_gives_the_same_values_as_ffprobe(stream):
    assert video_fields(FILES[stream]) == (EXPECTED[stream], None)


def test_the_frame_rate_is_the_average_when_frame_times_are_uneven():
    """ffprobe on this file: r_frame_rate 30/1, avg_frame_rate 2475/151 = 16.39. The average is the right one."""
    fields, problem = video_fields(DATA / "uneven_h264_320x180_avg_16.39fps.mp4")
    assert problem is None
    assert fields == {"codec": "h264", "width": 320, "height": 180, "fps": 16.39, "duration_s": 10.0}


@pytest.mark.parametrize("values", [
    {"codec": "hevc", "width": 2880, "height": 1620, "fps": 25, "seconds": 9.96},
    {"codec": "h264", "width": 640, "height": 360, "fps": 15, "seconds": 60},
])
def test_the_fake_recorder_writes_a_header_with_its_settings(tmp_path, values):
    f = tmp_path / "a.mp4"
    f.write_bytes(mp4_file(4000, **values))
    assert f.stat().st_size == 4000
    seconds = values.pop("seconds")
    assert video_fields(f) == ({**values, "duration_s": seconds}, None)


def test_a_damaged_file_gives_empty_values_and_never_raises(tmp_path):
    f = tmp_path / "a.mp4"
    good = SUB.read_bytes()
    rng = random.Random(20261231)
    samples = [b"", b"x", b"not a video at all", os.urandom(5000)]
    samples += [good[:n] for n in range(0, 2000, 37)]                       # cut short, also inside the header
    for _ in range(300):                                                    # random damage in the header
        bad = bytearray(good[:3000])
        for _ in range(rng.randint(1, 6)):
            bad[rng.randrange(len(bad))] = rng.randrange(256)
        samples.append(bytes(bad))
    for data in samples:
        f.write_bytes(data)
        fields, problem = video_fields(f)
        assert set(fields) == set(VIDEO_FIELDS)
        assert problem or all(v is not None for v in fields.values())       # a missing value always has a reason
    assert video_fields(tmp_path / "gone.mp4")[1].startswith("FileNotFoundError")


# ---- the index record, for both uploader instances ------------------------------------------------------

@pytest.mark.parametrize("stream", ["main", "sub"])
def test_each_instance_writes_all_six_fields(cfg, s3, new_service, tmp_path, stream):
    cfg.stream = stream
    data = FILES[stream].read_bytes()
    write_segment(cfg, seg_rel("cam01", 1), data)
    step(new_service())                                                     # default sink: the real index file
    lines = (tmp_path / "index" / "index-2026-10-20.jsonl").read_text().splitlines()
    assert len(lines) == 1
    r = json.loads(lines[0])
    assert {k: r[k] for k in ("stream", *VIDEO_FIELDS)} == {"stream": stream, **EXPECTED[stream]}
    # the ten fields from before are still there, with the same meaning
    assert set(r) == OLD_FIELDS | {"stream", *VIDEO_FIELDS}
    assert r["schema"] == 1 and r["key"] == seg_key("cam01", 1)
    assert r["size"] == len(data) and r["sha256"] == sha(data)
    assert s3.objects() == {seg_key("cam01", 1): data}


def test_the_values_are_kept_when_the_file_is_gone_before_the_record_is_written(cfg, s3, new_service):
    path = write_segment(cfg, seg_rel("cam01", 1), SUB.read_bytes())
    svc = new_service()
    svc.sink = ListSink()
    svc.scan_once()
    svc.upload_due()
    path.unlink()                                                           # the recorder's retention
    svc.deliver_index()
    assert {k: svc.sink.records[0][k] for k in VIDEO_FIELDS} == EXPECTED["sub"]


def test_an_unreadable_header_never_stops_the_upload(cfg, s3, new_service, caplog):
    write_segment(cfg, seg_rel("cam01", 1), os.urandom(3000))
    write_segment(cfg, seg_rel("cam01", 2), SUB.read_bytes())
    svc = new_service()
    svc.sink = ListSink()
    with caplog.at_level(logging.INFO, logger="segment_uploader"):
        step(svc)
    assert svc.store.counts() == {"uploaded": 2}
    bad, good = svc.sink.records
    assert bad["stream"] == "sub" and all(bad[k] is None for k in VIDEO_FIELDS)
    assert {k: good[k] for k in VIDEO_FIELDS} == EXPECTED["sub"]
    warnings = [r.getMessage() for r in caplog.records if "video_info_missing" in r.getMessage()]
    assert len(warnings) == 1 and seg_key("cam01", 1) in warnings[0]


def test_a_state_file_of_the_previous_version_is_upgraded_and_its_waiting_record_is_sent(cfg, s3, new_service):
    """An update on the gateway: a segment was uploaded by the old version, its index record not yet written."""
    path = write_segment(cfg, seg_rel("cam01", 1), SUB.read_bytes())
    con = sqlite3.connect(cfg.state_db)
    con.executescript(SCHEMA_0_1_0)
    con.execute("INSERT INTO segments (key, rel_path, camera_id, start_utc, end_utc, size, mtime_ns, sha256, md5, state,"
                " etag, first_seen, uploaded_at) VALUES (?,?,'cam01',?,?,?,?,?,'m','uploaded','e',1,1)",
                (seg_key("cam01", 1), seg_rel("cam01", 1), int(BASE.timestamp()) + 60, int(BASE.timestamp()) + 120,
                 path.stat().st_size, path.stat().st_mtime_ns, sha(SUB.read_bytes())))
    con.commit()
    con.close()

    write_segment(cfg, seg_rel("cam01", 2), SUB.read_bytes())
    svc = new_service()
    svc.sink = ListSink()
    svc.recover()
    step(svc, 2)
    old, new = svc.sink.records
    assert old["key"] == seg_key("cam01", 1) and old["stream"] == "sub"
    assert all(old[k] is None for k in VIDEO_FIELDS)                         # never read by the old version
    assert {k: new[k] for k in VIDEO_FIELDS} == EXPECTED["sub"]


# ---- the setting -------------------------------------------------------------------------------------

@pytest.mark.parametrize("value", ["", "Main", "substream", "main "])
def test_a_missing_or_wrong_stream_setting_is_refused_at_start_up(cfg, tmp_path, monkeypatch, value):
    conf = write_config(tmp_path, cfg)
    conf.write_text(conf.read_text().replace('stream = "sub"', f'stream = "{value}"' if value else ""))
    monkeypatch.delenv("UPLOAD_STREAM", raising=False)
    with pytest.raises(ValueError, match="UPLOAD_STREAM"):
        load_config(conf)


def test_the_environment_sets_the_stream_so_both_instances_can_share_one_config_file(cfg, tmp_path, monkeypatch):
    conf = write_config(tmp_path, cfg)
    conf.write_text(conf.read_text().replace('stream = "sub"', ""))
    for stream in ("main", "sub"):
        monkeypatch.setenv("UPLOAD_STREAM", stream)
        assert load_config(conf).stream == stream


# ---- the acceptance checker ----------------------------------------------------------------------------

@pytest.fixture
def finished(cfg, s3, new_service, tmp_path):
    for n in (1, 2):
        write_segment(cfg, seg_rel("cam01", n), SUB.read_bytes())
    step(new_service(), 2)
    index = tmp_path / "index" / "index-2026-10-20.jsonl"

    def verify(change=None):
        records = [json.loads(line) for line in index.read_text().splitlines()]
        if change:
            change(records[0])
        index.write_text("".join(json.dumps(r) + "\n" for r in records))
        return acc.main(["verify", "--config", str(write_config(tmp_path, cfg)), "--strict"])

    return verify


def test_the_checker_passes_when_the_six_fields_match_the_files(finished, capsys):
    assert finished() == 0
    out = capsys.readouterr().out
    assert "2 of 2 have one" in out and "before version" not in out and "could not be read" not in out


@pytest.mark.parametrize("field, value", [("stream", "main"), ("codec", "hevc"), ("width", 1), ("height", None),
                                          ("fps", 15.0), ("duration_s", 60)])
def test_the_checker_fails_on_a_wrong_value(finished, capsys, field, value):
    assert finished(lambda r: r.update({field: value})) == 1
    assert "wrong values" in capsys.readouterr().out


def test_the_checker_fails_when_a_new_record_lacks_a_field(finished):
    assert finished(lambda r: r.pop("fps")) == 1


def test_the_checker_accepts_and_counts_records_of_the_previous_version(finished, capsys):
    assert finished(lambda r: [r.pop(k) for k in ("stream", *VIDEO_FIELDS)]) == 0
    assert "1 from before version 0.1.1" in capsys.readouterr().out
