"""TEST ONLY, to be deleted: connect with the simple gateway token that Vivo Control also accepts.

Used on 29 December 2026, before Vivo Control had enrollment and tickets, to try the connection, the health report and
the reconnects on the develop server. Not needed for an enrolled gateway. The token is a password that an admin issues:
it is used again for every connection. It is read from a file that only the agent's user can read, and never logged.

It is off unless `[test_token]` is in config.toml. To remove it: this file, tests/test_simple_token.py, and what
`grep -rn test_token` finds.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .errors import KeyMissing
from .identity import ENROLLED, Status
from .state import POSIX

TOKEN_MISSING = "test token missing"
_TOKEN = re.compile(r"[!-~]{1,4096}")


class SimpleToken:
    """Takes the place of `Tickets` in the agent."""
    problem = ""

    def __init__(self, file: Path, gateway_id: str):
        self.file = Path(file)
        self.gateway_id = gateway_id

    def get(self) -> str:
        """The token. Read again for every connection, so a new one works without a restart."""
        try:
            info = os.stat(self.file)
            text = self.file.read_text(encoding="ascii").strip()
        except UnicodeDecodeError:
            text = ""
        except OSError as e:
            raise KeyMissing(f"cannot read the token file {self.file}: {e.strerror}") from None
        if POSIX and info.st_mode & 0o077:
            raise KeyMissing(f"the token file {self.file} is open to other users (mode {info.st_mode & 0o777:o}): "
                             "set it to 600")
        if not _TOKEN.fullmatch(text):
            raise KeyMissing(f"the token file {self.file} must hold the token and nothing else")
        return text

    def status(self) -> Status:
        try:
            self.get()
        except KeyMissing as e:
            return Status(TOKEN_MISSING, self.gateway_id, detail=str(e))
        return Status(ENROLLED, self.gateway_id)

    def in_use(self) -> int | None:
        """Changes when the file changes."""
        try:
            return os.stat(self.file).st_mtime_ns
        except OSError:
            return None

    def own_id(self) -> str:
        return self.gateway_id

    def rotate_if_due(self) -> None:
        pass
