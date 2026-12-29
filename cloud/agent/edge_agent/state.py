"""Files that survive a power cut: after a cut a file holds its old content or its new content, never half."""
from __future__ import annotations

import os
import stat
from contextlib import contextmanager
from pathlib import Path

try:
    import fcntl
except ImportError:                             # Windows, development only
    fcntl = None

from .errors import StateError

STATUS_FILE = "status.json"                     # what the running agent says about itself
POSIX = os.name == "posix"                      # Windows (development only) has no owner and mode to check


def check_state_dir(path: Path, writing: bool = False) -> None:
    """Stop when the folder is not there. Creating it could put the key on a disk that an update replaces."""
    try:
        info = os.stat(path)
    except FileNotFoundError:
        raise StateError(f"the state folder {path} does not exist. The agent does not create it: check that the "
                         "data partition is mounted, then create the folder for the agent's user (mode 700)") from None
    except OSError as e:
        raise StateError(f"cannot use the state folder {path}: {e.strerror}") from None
    if not stat.S_ISDIR(info.st_mode):
        raise StateError(f"{path} is not a folder")
    if not POSIX:
        return
    if info.st_mode & 0o077:
        raise StateError(f"the state folder {path} is open to other users (mode {info.st_mode & 0o777:o}): "
                         "it holds the gateway's key, so set it to 700")
    if writing and info.st_uid != os.geteuid():
        # For example a command run with plain sudo: root's files would be unreadable for the service.
        raise StateError(f"{path} belongs to user id {info.st_uid}, but this runs as {os.geteuid()}: "
                         "run the command as the agent's own user")


def sync_dir(path: Path) -> None:
    """Make a new, renamed or deleted file name in this folder permanent."""
    if not POSIX:
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def locked(directory: Path):
    """One change at a time: the `enroll` command may run while the service changes its key."""
    if fcntl is None:
        yield
        return
    fd = os.open(directory, os.O_RDONLY)        # the folder itself is the lock; the kernel frees it on a crash
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def write_atomic(path: Path, data: bytes, durable: bool = True) -> None:
    """Write next to the file, flush to the disk, then rename over it. Only the owner can read the file.

    `durable=False` skips the flush, for a file that may be lost in a power cut.
    """
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.unlink(missing_ok=True)             # left by a power cut
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            if durable:
                os.fsync(f.fileno())
        os.replace(tmp, path)
        if durable:
            sync_dir(path.parent)
    except OSError as e:
        raise StateError(f"cannot write {path}: {e.strerror}") from None
