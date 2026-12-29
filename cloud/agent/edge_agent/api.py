"""The three requests to Vivo Control: enroll, ticket, rotate.

An error never carries the request, so the one-time code, a signed message or a ticket cannot get into a log.
"""
from __future__ import annotations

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
_TICKET = re.compile(r"[!-~]{1,4096}")


def reason(e: BaseException) -> str:
    """Why a connection failed, in words that never contain an address or a ticket."""
    inner = getattr(e, "reason", None)
    if isinstance(inner, BaseException):
        e = inner
    text = getattr(e, "verify_message", None) or (e.strerror if isinstance(e, OSError) else None)
    return f"{type(e).__name__}: {text}" if text else type(e).__name__


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *_args):
        return None                             # a signed request goes to the configured server only


class Api:
    def __init__(self, base_url: str, clock=time.time, timeout: float = 10):
        self.base_url = base_url
        self.clock = clock
        self.timeout = timeout
        self._opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def _post(self, path: str, body: bytes, content_type: str) -> dict:
        request = urllib.request.Request(self.base_url + path, data=body, method="POST", headers={
            "Content-Type": content_type, "Accept": "application/json", "User-Agent": "vivo-edge-agent"})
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
        code, server_time = fields.get(p.ERROR_FIELD), fields.get(p.SERVER_TIME)
        if status >= 500 or not 400 <= status:
            raise Unreachable(f"HTTP {status}")
        raise ApiError(code if isinstance(code, str) and _CODE.fullmatch(code) else "unknown_error", status,
                       server_time if type(server_time) in (int, float) else None)

    def enroll(self, code: str, public_pem: str) -> str:
        """Send the public key with the one-time code. Returns the gateway id."""
        body = json.dumps({p.ENROLL_CODE: code, p.ENROLL_PUBLIC_KEY: public_pem}).encode()
        gateway_id = self._post(p.ENROLL_PATH, body, "application/json").get(p.ENROLL_GATEWAY_ID)
        if not isinstance(gateway_id, str) or not gateway_id:
            raise Unreachable("the answer has no gateway id")
        return gateway_id

    def ticket(self, signer: Signer, gateway_id: str) -> str:
        """A ticket for one connection. Use it at once: it works once, for 60 seconds."""
        body = compact_jws(signer, ticket_payload(gateway_id, self.clock())).encode()
        ticket = self._post(p.TICKET_PATH, body, p.TICKET_CONTENT_TYPE).get(p.TICKET_FIELD)
        if not isinstance(ticket, str) or not _TICKET.fullmatch(ticket):
            raise Unreachable("the answer has no ticket")
        return ticket

    def rotate(self, old: Signer, new: Signer, gateway_id: str) -> None:
        payload = rotate_payload(gateway_id, new.public_pem, self.clock())
        body = json.dumps({p.ROTATE_BY_OLD: compact_jws(old, payload), p.ROTATE_BY_NEW: compact_jws(new, payload)})
        self._post(p.ROTATE_PATH, body.encode(), "application/json")
