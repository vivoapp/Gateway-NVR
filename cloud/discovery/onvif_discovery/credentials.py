"""Camera logins from the recorder's secrets file (M3), and hiding them in everything we print.

The format is the recorder's (recorder/secrets.env.example): one `<NAME>_USER` / `<NAME>_PASSWORD` pair
per `credentials` name in cameras.yaml. The file is only read, and never by another name or format.
"""
from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import quote, unquote

PLACEHOLDER = "change-me"           # the template's value: never send it to a camera
_URL_LOGIN = re.compile(r"([a-z]+://)[^/@\s]+@", re.I)
# Some cameras put the login into the stream path (?user=..&password=..)
_QUERY_LOGIN = re.compile(r"((?:password|passwd|pwd|pass)=)[^&\s|\"]+", re.I)


class SecretsError(Exception):
    pass


class Secrets:
    def __init__(self, values: dict | None = None):
        self._values = dict(values or {})
        hidden = set()
        for key, value in self._values.items():
            if "PASSWORD" in key and len(value) >= 3:
                hidden |= {value, unquote(value), quote(unquote(value), safe="")}
        self._hidden = sorted(hidden, key=len, reverse=True)      # longest first: one may contain another

    def __repr__(self) -> str:                                    # so a traceback or log cannot show values
        return f"Secrets({len(self._values)} values)"

    @classmethod
    def load(cls, path: Path) -> "Secrets":
        try:
            text = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            raise SecretsError(f"{path} does not exist") from None
        except PermissionError:
            raise SecretsError(f"no permission to read {path}: it is readable by root only, so run with sudo, "
                               "or use --no-login to look without logging in") from None
        except (OSError, UnicodeDecodeError) as e:
            raise SecretsError(f"cannot read {path}: {type(e).__name__}") from None
        values = {}
        for line in text.splitlines():                            # the same rules as recorder/tools/vivo.py
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip().strip('"').strip("'")
        return cls(values)

    def login(self, name: str) -> tuple[str, str] | None:
        """(user, password) for a credentials name, or None when it is missing or still the template's."""
        user = self._values.get(f"{name}_USER", "")
        password = self._values.get(f"{name}_PASSWORD", "")
        if not user or not password or password == PLACEHOLDER:
            return None
        # The file holds passwords URL-encoded, because go2rtc puts them into RTSP URLs. ONVIF needs the real one.
        return unquote(user), unquote(password)

    def redact(self, value):
        """The same value (text, list or dict) with every login replaced by ***."""
        if isinstance(value, dict):
            return {k: self.redact(v) for k, v in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.redact(v) for v in value]
        if not isinstance(value, str):
            return value
        value = _QUERY_LOGIN.sub(r"\1***", _URL_LOGIN.sub(r"\1***:***@", value))
        for secret in self._hidden:
            value = value.replace(secret, "***")
        return value
