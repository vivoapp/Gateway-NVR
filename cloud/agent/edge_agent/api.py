"""The three requests to Vivo Control: enroll, ticket, rotate.

An error never carries the request, so the one-time code, a signed message or a ticket cannot get into a log.
"""
from __future__ import annotations

import datetime
import http.client
import json
import re
import time
import urllib.error
import urllib.request

from . import protocol as p
from .errors import ApiError, Unreachable
from .jws import compact_jws, rotate_payload, ticket_payload
from .keystore import Signer

MAX_ANSWER = 64 * 1024
_CODE = re.compile(r"[a-z][a-z0-9_]{0,39}")
_ID = re.compile(r"[A-Za-z0-9_-]{1,64}")
_TICKET = re.compile(r"[!-~]{1,4096}")


def reason(e: BaseException) -> str:
    """Why a connection failed, in words that never contain an address or a ticket."""
    inner = getattr(e, "reason", None)
    if isinstance(inner, BaseException):
        e = inner
    text = getattr(e, "verify_message", None) or (e.strerror if isinstance(e, OSError) else None)
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


def utc_seconds(text) -> float | None:
    """ISO 8601 text as UTC seconds. None when it is something else. Without a time zone it is UTC."""
    try:
        moment = datetime.datetime.fromisoformat(text)
        return (moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)).timestamp()
    except (TypeError, ValueError, OverflowError):
        return None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None                             # a signed request goes to the configured server only


class Api:
    def __init__(self, base_url: str, clock=time.time, timeout: float = 10):
        self.base_url = base_url
        self.clock = clock
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def _post(self, path: str, body: dict) -> dict:
        request = urllib.request.Request(self.base_url + path, data=json.dumps(body).encode(), method="POST", headers={
            "Content-Type": "application/json", "Accept": "application/json", "User-Agent": "vivo-edge-agent"})
        try:
            try:
                with self._opener.open(request, timeout=self.timeout) as answer:
                    status, data = answer.status, answer.read(MAX_ANSWER)
            except urllib.error.HTTPError as e:
                with e:
                    status, data = e.code, e.read(MAX_ANSWER)
        except (OSError, http.client.HTTPException) as e:
            raise Unreachable(reason(e)) from None
        try:
            fields = json.loads(data)
        except ValueError:
            fields = None
        if not isinstance(fields, dict):
            fields = {}
        if 200 <= status < 300:
            return fields
        if status >= 500 or not 400 <= status:
            raise Unreachable(f"HTTP {status}")
        error = fields.get(p.ERROR_FIELD)
        if not isinstance(error, dict):
            error = {}
        code, correlation_id = error.get(p.ERROR_CODE), error.get(p.ERROR_CORRELATION_ID)
        raise ApiError(code if isinstance(code, str) and _CODE.fullmatch(code) else "unknown_error", status,
                       utc_seconds(error.get(p.SERVER_TIME)),
                       correlation_id if isinstance(correlation_id, str) and _ID.fullmatch(correlation_id) else None)

    def enroll(self, gateway_id: str, code: str, public_pem: str) -> str | None:
        """Send the public key with the one-time code. Returns the key id that Vivo Control registered.

        None: the code was accepted, but the answer holds no key id.
        """
        kid = self._post(p.ENROLL_PATH, {p.ENROLL_GATEWAY_ID: gateway_id, p.ENROLL_CODE: code,
                                         p.ENROLL_ALGORITHM: p.ALG, p.ENROLL_PUBLIC_KEY: public_pem}
                         ).get(p.ENROLL_KEY_ID)
        return kid if isinstance(kid, str) and _ID.fullmatch(kid) else None

    def ticket(self, signer: Signer, gateway_id: str) -> str:
        """A ticket for one connection. Use it at once: it works once, for 60 seconds."""
        jws = compact_jws(signer, ticket_payload(gateway_id, self.clock()))
        ticket = self._post(p.TICKET_PATH, {p.TICKET_REQUEST: jws}).get(p.TICKET_FIELD)
        if not isinstance(ticket, str) or not _TICKET.fullmatch(ticket):
            raise Unreachable("the answer has no ticket")
        return ticket

    def rotate(self, old: Signer, new: Signer, gateway_id: str) -> None:
        """Announce the new key. One message, signed once with each key."""
        payload = rotate_payload(gateway_id, self.clock())
        self._post(p.ROTATE_PATH, {p.ROTATE_ALGORITHM: p.ALG, p.ROTATE_PUBLIC_KEY: new.public_pem,
                                   p.ROTATE_BY_OLD: compact_jws(old, payload),
                                   p.ROTATE_BY_NEW: compact_jws(new, payload)})
