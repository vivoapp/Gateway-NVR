"""SQLite state store: one row per logical segment (identified by its object key)."""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .mp4info import VIDEO_FIELDS

PENDING, UPLOADING, UPLOADED, CONFLICT, MISSING = (
    "pending", "uploading", "uploaded", "conflict", "missing")

SCHEMA = """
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
    index_sent      INTEGER NOT NULL DEFAULT 0,   -- 1 once the index record was handed to the sink, 2 = given up (a record that cannot be built)
    codec           TEXT,               -- these five: from the MP4 header, read together with the hashes.
    width           INTEGER,            -- Kept here because the local file may be gone when the index
    height          INTEGER,            -- record is written. NULL = not readable, or uploaded by a version
    fps             REAL,               -- before 0.1.1
    duration_s      REAL
);
CREATE INDEX IF NOT EXISTS idx_segments_due ON segments (state, next_attempt_at);
"""

# Columns added after the first version. A state file made by an older version gets them on start.
_ADDED_COLUMNS = {"camera_id": "TEXT", "start_utc": "INTEGER", "end_utc": "INTEGER",
                  "index_sent": "INTEGER NOT NULL DEFAULT 0",
                  "codec": "TEXT", "width": "INTEGER", "height": "INTEGER", "fps": "REAL", "duration_s": "REAL"}

# For the two searches that run again and again on the uploaded rows, which are nearly all rows (1.5 million on
# the reference gateway): records still to send (every loop) and rows old enough to forget (every hour). Without
# it SQLite reads the whole table each time. Made after the columns above, because an older file may lack them;
# the first start of a large state file reads it once for this.
_DONE_INDEX = "CREATE INDEX IF NOT EXISTS idx_segments_done ON segments (state, index_sent, uploaded_at)"


def read_counts(db_path: str | Path) -> dict[str, int]:
    """Segments per state, read without changing the state file (safe while the service is running).

    A missing state file counts as empty. The read-only connection never takes the write lock, so
    `status` cannot fail with "database is locked" during a long scan.
    """
    if not Path(db_path).exists():
        return {}
    db = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=10)
    try:
        return {r[0]: r[1] for r in db.execute("SELECT state, COUNT(*) FROM segments GROUP BY state")}
    finally:
        db.close()


class Store:
    def __init__(self, path: str | Path):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._in_bulk = False
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.execute("PRAGMA synchronous=FULL")   # a committed state survives a crash
        self._db.executescript(SCHEMA)
        have = {r["name"] for r in self._db.execute("PRAGMA table_info(segments)")}
        for column, kind in _ADDED_COLUMNS.items():
            if column not in have:
                self._db.execute(f"ALTER TABLE segments ADD COLUMN {column} {kind}")
        self._db.execute(_DONE_INDEX)
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def _exec(self, sql: str, args: tuple = ()):
        if self._in_bulk:            # inside bulk(): committed once, when the block ends
            with self._lock:
                return self._db.execute(sql, args)
        with self._lock, self._db:   # `with db` = one transaction, committed on success
            return self._db.execute(sql, args)

    @contextmanager
    def bulk(self):
        """Group many writes into one transaction (used when a scan registers many files).

        Use only for discovery writes that can be repeated. Upload results are always committed
        one by one, so a confirmed upload is never lost.
        """
        self._in_bulk = True
        try:
            yield
            with self._lock:
                self._db.commit()
        except BaseException:
            with self._lock:
                self._db.rollback()
            raise
        finally:
            self._in_bulk = False

    def get(self, key: str):
        with self._lock:
            return self._db.execute("SELECT * FROM segments WHERE key=?", (key,)).fetchone()

    def keys(self, wanted) -> set[str]:
        """The keys for which `wanted(key)` is true. Read one by one: the others never fill the memory."""
        with self._lock:
            return {r["key"] for r in self._db.execute("SELECT key FROM segments") if wanted(r["key"])}

    def register(self, key: str, rel_path: str, size: int, mtime_ns: int, now: float,
                 camera_id: str | None = None, start_utc: int | None = None,
                 end_utc: int | None = None) -> str:
        """Record a finished local file. Returns 'new', 'changed' or 'known'."""
        row = self.get(key)
        if row is None:
            self._exec(
                "INSERT INTO segments (key, rel_path, camera_id, start_utc, end_utc, size, mtime_ns,"
                " state, first_seen) VALUES (?,?,?,?,?,?,?,?,?)",
                (key, rel_path, camera_id, start_utc, end_utc, size, mtime_ns, PENDING, now))
            return "new"
        if (row["size"], row["mtime_ns"]) == (size, mtime_ns):
            return "known"
        # The local file is not what we recorded. If it is still waiting, just refresh the
        # numbers. Otherwise re-check it: the upload step compares hashes with the remote
        # object, so identical content is not uploaded twice and different content is
        # reported as a conflict instead of silently overwriting.
        if row["state"] in (PENDING, UPLOADING):
            self._exec("UPDATE segments SET size=?, mtime_ns=? WHERE key=?", (size, mtime_ns, key))
            return "known"
        self._exec(
            "UPDATE segments SET size=?, mtime_ns=?, state=?, attempts=0, next_attempt_at=0,"
            " last_error=NULL WHERE key=?", (size, mtime_ns, PENDING, key))
        return "changed"

    def due(self, now: float, limit: int):
        with self._lock:
            return self._db.execute(
                "SELECT * FROM segments WHERE state=? AND next_attempt_at<=?"
                " ORDER BY start_utc, key LIMIT ?", (PENDING, now, limit)).fetchall()

    def mark_uploading(self, key: str) -> int:
        self._exec("UPDATE segments SET state=?, attempts=attempts+1 WHERE key=?", (UPLOADING, key))
        return self.get(key)["attempts"]

    def set_file_info(self, key: str, size: int, sha256: str, md5: str, video: dict) -> None:
        """What was read from the local file: its hashes and the video values (mp4info.VIDEO_FIELDS).

        One statement, so the video values do not cost a second commit (fsync) per segment.
        """
        self._exec("UPDATE segments SET size=?, sha256=?, md5=?, codec=?, width=?, height=?, fps=?, duration_s=?"
                   " WHERE key=?", (size, sha256, md5, *(video[name] for name in VIDEO_FIELDS), key))

    def mark_uploaded(self, key: str, etag: str, now: float) -> None:
        self._exec("UPDATE segments SET state=?, etag=?, uploaded_at=?, last_error=NULL WHERE key=?",
                   (UPLOADED, etag, now, key))

    def mark_retry(self, key: str, error: str, next_at: float) -> None:
        self._exec("UPDATE segments SET state=?, last_error=?, next_attempt_at=? WHERE key=?",
                   (PENDING, error, next_at, key))

    def requeue(self, key: str, next_at: float, note: str) -> None:
        self._exec("UPDATE segments SET state=?, attempts=MAX(attempts-1,0), last_error=?,"
                   " next_attempt_at=? WHERE key=?", (PENDING, note, next_at, key))

    def set_state(self, key: str, state: str, error: str | None = None) -> None:
        self._exec("UPDATE segments SET state=?, last_error=? WHERE key=?", (state, error, key))

    def unsent_index(self, limit: int):
        """Uploaded segments whose index record has not been handed over yet, oldest first."""
        with self._lock:
            return self._db.execute(
                "SELECT * FROM segments WHERE state=? AND index_sent=0 ORDER BY start_utc, key LIMIT ?",
                (UPLOADED, limit)).fetchall()

    def mark_index_sent(self, key: str) -> None:
        self._exec("UPDATE segments SET index_sent=1 WHERE key=?", (key,))

    def prune(self, uploaded_before: float, limit: int = 5000) -> list[str]:
        """Forget uploaded segments from before `uploaded_before` (epoch seconds). Returns their keys.

        Only rows that are finished are removed: uploaded and their index record handed over (or given
        up). Anything waiting, stuck or with an index record still to send is kept. Done in slices so
        the write lock is held briefly; the caller repeats while a full slice comes back.

        The rows are chosen first and removed afterwards, and the lock is free in between. So the
        removal checks every row again (`_forget`): a row that changed in the meantime is kept.
        """
        with self._lock:
            keys = [r["key"] for r in self._db.execute(
                "SELECT key FROM segments WHERE state=? AND index_sent IN (1, 2) AND uploaded_at<? LIMIT ?",
                (UPLOADED, uploaded_before, limit))]
        return self._forget(keys, uploaded_before)

    def _forget(self, keys: list[str], uploaded_before: float) -> list[str]:
        """Delete these rows, but only those that are still finished. Returns the keys really deleted."""
        deleted: list[str] = []
        for i in range(0, len(keys), 500):
            chunk = keys[i:i + 500]
            marks = ",".join("?" * len(chunk))
            # "+state": look the rows up by key. Without the plus SQLite goes through every uploaded row instead.
            finished = "+state=? AND index_sent!=0 AND uploaded_at<?"
            with self._lock, self._db:           # check and delete in one step, one transaction
                still = [r["key"] for r in self._db.execute(
                    f"SELECT key FROM segments WHERE key IN ({marks}) AND {finished}",
                    (*chunk, UPLOADED, uploaded_before))]
                if still:
                    marks = ",".join("?" * len(still))
                    self._db.execute(f"DELETE FROM segments WHERE key IN ({marks}) AND {finished}",
                                     (*still, UPLOADED, uploaded_before))
                deleted.extend(still)
        return deleted

    def mark_index_skipped(self, key: str) -> None:
        """Give up on one record that can never be emitted, so it does not block the ones behind it."""
        self._exec("UPDATE segments SET index_sent=2 WHERE key=?", (key,))

    def reset_interrupted(self) -> int:
        """After a crash or restart, anything left 'uploading' must be checked again."""
        cur = self._exec("UPDATE segments SET state=?, next_attempt_at=0 WHERE state=?",
                         (PENDING, UPLOADING))
        return cur.rowcount

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self._db.execute("SELECT state, COUNT(*) n FROM segments GROUP BY state").fetchall()
        return {r["state"]: r["n"] for r in rows}

    def unfinished(self):
        with self._lock:
            return self._db.execute(
                "SELECT * FROM segments WHERE state!=? ORDER BY start_utc, key", (UPLOADED,)).fetchall()
