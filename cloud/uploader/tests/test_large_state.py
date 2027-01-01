"""The uploader must not get slower or bigger with the number of segments it has ever uploaded.

On the reference gateway the main-stream state file reached 1.5 million rows in two and a half weeks. Every loop read
all of them (about 47 MB/s from the disk), and every name was kept in memory. Small test files never showed it.

SQLite counts the steps a query takes. So these tests run the same work on a small and on a 30 times larger state
file and compare the steps: a search that goes through all rows takes about 30 times more.
"""
import os
import random
import sqlite3
from datetime import timedelta

import pytest

from conftest import BASE, FakeClock, seg_key, seg_rel, step, write_segment
from helpers import CountingStorage
from segment_uploader.mp4info import VIDEO_FIELDS
from segment_uploader.store import Store

NOW = BASE.timestamp()
DAY = 86400
SMALL, LARGE = 1_000, 30_000


def fill(store, rows):
    """Put `rows` finished segments into the state file, the newest 10 minutes old, one every 8 s, as on the main stream."""
    def values():
        for i in range(rows):
            start = BASE - timedelta(seconds=600 + 8 * (rows - i))
            rel = f"cam01/{start:%Y-%m-%d}/cam01_{start:%Y%m%dT%H%M%S}Z.mp4"
            t = start.timestamp()
            yield f"site-1/{rel}", rel, t, t + 8, t + 10, t + 12
    store._db.executemany(
        "INSERT INTO segments (key, rel_path, camera_id, start_utc, end_utc, size, mtime_ns, sha256, md5, state, attempts,"
        " etag, first_seen, uploaded_at, index_sent) VALUES (?,?,'cam01',?,?,9000000,1,'s','m','uploaded',1,'e',?,?,1)",
        values())
    store._db.commit()


def steps(store, work) -> int:
    """How much work SQLite did for `work()`, in units of 10 of its own small steps."""
    count = [0]

    def tick():
        count[0] += 1

    store._db.set_progress_handler(tick, 10)
    try:
        work()
    finally:
        store._db.set_progress_handler(None, 0)
    return count[0]


@pytest.fixture(scope="module")
def stores(tmp_path_factory):
    made = []
    for rows in (SMALL, LARGE):
        store = Store(tmp_path_factory.mktemp("large") / "state.db")
        fill(store, rows)
        made.append(store)
    yield made
    for store in made:
        store.close()


def some_key(store):
    return store._db.execute("SELECT key FROM segments ORDER BY start_utc DESC LIMIT 1").fetchone()["key"]


def oldest(store, n):
    """A time that exactly the n oldest segments were uploaded before."""
    return store._db.execute("SELECT uploaded_at FROM segments ORDER BY uploaded_at LIMIT 1 OFFSET ?", (n,)).fetchone()[0]


# What the service does again and again. Not here: loading the names at start-up, and counts() for the stats line once
# a minute, which reads one small index.
REGULAR = {
    "what is due": lambda s: lambda: s.due(NOW, 50),
    "index records to send": lambda s: lambda: s.unsent_index(200),
    "a new file": lambda s: lambda: s.register(f"new-{random.random()}", "r", 1, 1, NOW, "cam01", 1, 2),
    "one upload": lambda s: lambda key=some_key(s): (
        s.mark_uploading(key), s.set_file_info(key, 1, "s", "m", dict.fromkeys(VIDEO_FIELDS)),
        s.mark_uploaded(key, "e", NOW), s.mark_index_sent(key)),
    "nothing to forget": lambda s: lambda: s.prune(0),
    "an hour to forget": lambda s: lambda before=oldest(s, 450): s.prune(before),
    "a restart": lambda s: s.reset_interrupted,
}


@pytest.mark.parametrize("name", REGULAR)
def test_regular_work_does_not_grow_with_the_state_file(stores, name):
    small, large = (steps(store, REGULAR[name](store)) for store in stores)
    assert large <= small * 1.5 + 20, f"{name}: {small} steps with {SMALL} segments, {large} with {LARGE}"


def test_the_measure_itself_sees_a_search_through_all_rows(stores):
    """Proof that the test above can fail: the search of version 0.1.1, which had no index to use."""
    def old_search(store):
        return lambda: store._db.execute("SELECT * FROM segments NOT INDEXED WHERE state='uploaded' AND index_sent=0"
                                         " ORDER BY start_utc, key LIMIT 200").fetchall()
    small, large = (steps(store, old_search(store)) for store in stores)
    assert large > small * 20


def test_a_whole_loop_does_not_grow_with_the_state_file(cfg, s3, new_service, tmp_path):
    """Scan, upload and index record together, so a new search added to the loop later is measured as well."""
    idle, busy = [], []
    for n, rows in enumerate((SMALL, LARGE)):
        cfg.state_db = tmp_path / f"state-{rows}.db"
        svc = new_service()
        svc.clock = FakeClock(NOW)
        fill(svc.store, rows)
        svc.recover()
        svc.run_once()                                                # the first scan looks at everything
        idle.append(steps(svc.store, svc.run_once))
        write_segment(cfg, seg_rel("cam02", n), os.urandom(300))
        busy.append(steps(svc.store, svc.run_once))
        assert svc.store.get(seg_key("cam02", n))["index_sent"] == 1     # uploaded and its record handed over
    assert idle[1] <= idle[0] * 1.5 + 20 and busy[1] <= busy[0] * 1.5 + 20, (idle, busy)


# ---- the faster searches still find the same rows -------------------------------------------------------------------

def test_the_searches_find_the_same_rows_as_reading_everything(tmp_path):
    rnd = random.Random(7)
    store = Store(tmp_path / "state.db")
    for i in range(3_000):
        state = rnd.choice(["uploaded"] * 6 + ["pending", "uploading", "conflict", "missing"])
        up = rnd.choice([None, rnd.randrange(1000)]) if state != "uploaded" else rnd.randrange(1000)
        store._db.execute("INSERT INTO segments (key, rel_path, start_utc, size, mtime_ns, state, first_seen, uploaded_at,"
                          " index_sent) VALUES (?,?,?,1,1,?,1,?,?)",
                          (f"k{i}", "r", rnd.choice([None, rnd.randrange(500)]), state, up, rnd.choice([0, 1, 1, 2])))
    store._db.commit()
    rows = [dict(r) for r in store._db.execute("SELECT * FROM segments NOT INDEXED")]

    unsent = [r for r in rows if r["state"] == "uploaded" and r["index_sent"] == 0]
    unsent.sort(key=lambda r: (r["start_utc"] is not None, r["start_utc"] or 0, r["key"]))
    assert [r["key"] for r in store.unsent_index(10_000)] == [r["key"] for r in unsent]
    assert [r["key"] for r in store.unsent_index(50)] == [r["key"] for r in unsent[:50]]       # oldest first

    old = {r["key"] for r in rows if r["state"] == "uploaded" and r["index_sent"] != 0 and r["uploaded_at"] < 400}
    assert len(old) > 500                                                                      # more than one slice
    assert set(store.prune(400)) == old
    assert {r["key"] for r in store._db.execute("SELECT key FROM segments")} == {r["key"] for r in rows} - old
    store.close()


def test_a_state_file_of_0_1_1_gets_the_index_and_still_works_with_0_1_1(tmp_path):
    store = Store(tmp_path / "state.db")
    fill(store, 20)
    store._db.execute("DROP INDEX idx_segments_done")                 # the only difference to a file of 0.1.1
    store._db.execute("UPDATE segments SET index_sent=0 WHERE rowid=3")
    store._db.commit()
    store.close()

    store = Store(tmp_path / "state.db")
    indexes = {r["name"] for r in store._db.execute("PRAGMA index_list(segments)")}
    assert "idx_segments_done" in indexes
    waiting = [r["key"] for r in store.unsent_index(200)]
    assert len(waiting) == 1 and store.counts() == {"uploaded": 20}
    store.close()

    old = sqlite3.connect(tmp_path / "state.db")                      # going back: the statements of 0.1.1
    assert old.execute("SELECT key FROM segments WHERE state=? AND index_sent=0 ORDER BY start_utc, key LIMIT ?",
                       ("uploaded", 200)).fetchall() == [(waiting[0],)]
    old.execute("UPDATE segments SET index_sent=1 WHERE key=?", (waiting[0],))
    assert old.execute("DELETE FROM segments WHERE state=? AND index_sent!=0 AND uploaded_at<?",
                       ("uploaded", NOW)).rowcount == 20
    assert old.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    old.close()


# ---- names in memory ------------------------------------------------------------------------------------------------

def test_only_names_in_recent_folders_are_kept_in_memory_after_a_restart(cfg, s3, new_service):
    svc = new_service()
    svc.clock = FakeClock(NOW)
    fill(svc.store, 10 * 10_800)                                      # 10 days of one camera
    svc.recover()
    days = {key.split("/")[-2] for key in svc._known}
    assert days == {"2026-10-18", "2026-10-19", "2026-10-20"}         # recent_days = 2: today and two days back
    assert 20_000 < len(svc._known) < 32_400
    assert svc.store.counts() == {"uploaded": 108_000}                # the state file still knows all of them


def test_names_leave_memory_as_days_go_by_and_their_files_are_not_uploaded_again(cfg, s3, new_service):
    svc = new_service(CountingStorage(cfg))
    svc.clock = FakeClock(NOW)
    first = write_segment(cfg, seg_rel("cam01", 0), os.urandom(300))
    step(svc, 2)
    assert svc._known == {seg_key("cam01", 0)} and svc.storage.puts == 1

    svc.clock.advance(5 * DAY)
    later = BASE + timedelta(days=5)
    write_segment(cfg, seg_rel("cam01", 0, later), os.urandom(300))
    step(svc, 2)                                                      # the hour is over: a full scan, which sees both files
    assert svc._known == {seg_key("cam01", 0, base=later)}
    assert first.exists() and svc.storage.puts == 2                   # the old file was seen, known, and not sent again

    svc.recover()                                                     # and the same after a restart
    step(svc, 2)
    assert svc._known == {seg_key("cam01", 0, base=later)} and svc.storage.puts == 2
    assert svc.store.counts() == {"uploaded": 2}


def test_every_folder_that_normal_scans_look_at_has_its_names_in_memory(cfg, s3, new_service, monkeypatch):
    """Otherwise every loop would ask the state file about every file in that folder."""
    svc = new_service()
    svc.clock = FakeClock(NOW)
    for days in range(5):
        write_segment(cfg, seg_rel("cam01", 0, BASE - timedelta(days=days)), os.urandom(200))
    svc.scan_once()                                                   # full: finds all five
    assert svc.store.counts() == {"pending": 5} and len(svc._known) == 3
    asked = []
    monkeypatch.setattr(svc.store, "register", lambda *a: asked.append(a))
    svc._dir_state = {}
    assert svc.scan_once() == 0 and asked == []                       # lists the three recent folders, asks nothing
