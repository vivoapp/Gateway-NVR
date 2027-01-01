"""A stand-in for Vivo Control, for tests only: enrollment, tickets, rotation, Action Cable, revocation.

    python -m tools.mock_server            # prints a one-time code, then takes commands

It listens on 127.0.0.1 only and keeps everything in memory. Signatures and key ids are checked with other
code than the agent's (PyJWT, and the DER form made by the cryptography library), so one mistake cannot hide
in both. The names come from edge_agent/protocol.py; tests with every name written out check those.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import secrets
import socket
import sys
import threading
import time
from dataclasses import dataclass, field

import jwt
import uvicorn
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.websockets import WebSocket, WebSocketDisconnect

from edge_agent import protocol as p

CODE_LIFETIME = 24 * 3600


class Problem(Exception):
    def __init__(self, status: int, code: str, **more):
        self.status, self.code = status, code
        self.body = {p.ERROR_FIELD: {p.ERROR_CODE: code, p.ERROR_MESSAGE: f"The mock server says {code}.",
                                     p.ERROR_CORRELATION_ID: secrets.token_hex(8), **more}}


@dataclass
class Key:
    pem: str
    gateway_id: str
    revoked: bool = False                       # by an admin, who can take it back
    ends: float | None = None                   # the old key after a rotation: "retiring" until then, revoked after it
    replaces: str | None = None                 # a rotated key that has not had a ticket yet


@dataclass
class Gateway:
    enabled: bool = True
    health: list = field(default_factory=list)  # (time, health JSON)
    unknown_actions: list = field(default_factory=list)
    sockets: set = field(default_factory=set)


def spki(pem) -> tuple[str, str]:
    """(kid, normalized PEM) of a P-256 public key."""
    try:
        key = serialization.load_pem_public_key(pem.encode())
        assert isinstance(key, ec.EllipticCurvePublicKey) and isinstance(key.curve, ec.SECP256R1)
    except Exception:
        raise Problem(422, "invalid_public_key") from None
    form = serialization.PublicFormat.SubjectPublicKeyInfo
    digest = hashlib.sha256(key.public_bytes(serialization.Encoding.DER, form)).digest()
    return (base64.urlsafe_b64encode(digest).decode().rstrip("="),
            key.public_bytes(serialization.Encoding.PEM, form).decode())


class MockBackend:
    def __init__(self, channel: str = "Watch::GatewayChannel", ping_interval: float = 3, port: int = 0,
                 certificate: tuple[str, str] | None = None):
        self.channel, self.ping_interval, self.port, self.certificate = channel, ping_interval, port, certificate
        self.clock = time.time                  # a test can set it wrong
        self.codes: dict[str, tuple[str, float]] = {}
        self.gateways: dict[str, Gateway] = {}
        self.keys: dict[str, Key] = {}
        self.tickets: dict[str, tuple[str, float, str | None]] = {}         # ticket -> (gateway id, until, kid)
        self.nonces: dict[tuple[str, str], float] = {}          # (kid, nonce): each works once per key
        self.simple_tokens: dict[str, str] = {}                 # test_token: token -> gateway id, used again and again
        self.issued: list[str] = []             # every ticket, so a test can look for them where they must not be
        self.requests: list[tuple[str, int, str]] = []          # (path, status, error code)
        self.cable_requests: list[dict] = []                    # headers of every connection
        self.faults: dict[str, list[str]] = {}                  # path -> "lost request" or "lost answer", used once
        self.redirect_to: str | None = None
        self.server = None

    # ---- what an admin does ------------------------------------------------------------------
    def new_code(self, gateway_id: str | None = None) -> tuple[str, str]:
        gateway_id = gateway_id or f"mock-gw-{len(self.gateways) + 1}"
        self.gateways.setdefault(gateway_id, Gateway())
        code = secrets.token_urlsafe(9)
        self.codes[code] = (gateway_id, self.clock() + CODE_LIFETIME)
        return gateway_id, code

    def set_revoked(self, gateway_id: str, revoked: bool = True) -> None:
        for key in self.keys.values():
            if key.gateway_id == gateway_id:
                key.revoked = revoked
        if revoked:
            self.disconnect(gateway_id, "revoked", reconnect=False)

    def set_enabled(self, gateway_id: str, enabled: bool) -> None:
        self.gateways[gateway_id].enabled = enabled
        if not enabled:
            self.disconnect(gateway_id, "disabled", reconnect=False)

    def disconnect(self, gateway_id: str, why: str, reconnect: bool) -> None:
        async def send(ws):
            try:
                await ws.send_json({"type": "disconnect", "reason": why, "reconnect": reconnect})
                await ws.close()
            except (RuntimeError, WebSocketDisconnect):
                pass                            # already gone
        for ws in list(self.gateways[gateway_id].sockets):
            asyncio.run_coroutine_threadsafe(send(ws), self.loop).result(5)

    def ended(self, key: Key) -> bool:
        return key.revoked or (key.ends is not None and self.clock() >= key.ends)

    def working_keys(self) -> set[str]:
        return {kid for kid, key in self.keys.items() if not self.ended(key)}

    def online(self, gateway_id: str) -> bool:
        """Heard from in the last 90 seconds."""
        health = self.gateways[gateway_id].health
        return bool(health) and self.clock() - health[-1][0] < 90

    # ---- the three requests ------------------------------------------------------------------
    def _enroll(self, body: bytes) -> dict:
        fields = json.loads(body)
        if set(fields) != {p.ENROLL_GATEWAY_ID, p.ENROLL_CODE, p.ENROLL_ALGORITHM, p.ENROLL_PUBLIC_KEY} \
                or fields[p.ENROLL_ALGORITHM] != p.ALG:
            raise Problem(422, "invalid_request")
        gateway_id, expires = self.codes.pop(fields[p.ENROLL_CODE], (None, 0))
        if gateway_id is None or gateway_id != fields[p.ENROLL_GATEWAY_ID] or self.clock() > expires:
            raise Problem(401, "invalid_code")
        kid, pem = spki(fields.get(p.ENROLL_PUBLIC_KEY))
        for key in self.keys.values():          # one registration each: the keys before are revoked for good
            if key.gateway_id == gateway_id:
                key.ends = self.clock()
        self.keys[kid] = Key(pem, gateway_id)
        return {p.ENROLL_KEY_ID: kid}

    def _signed(self, token: str, purpose: str, pem: str | None = None) -> tuple[str, dict]:
        """(kid, payload) after every check of the design. `pem`: a key that is not registered yet."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise Problem(400, "invalid_request") from None
        kid = header.get("kid")
        if header != {"alg": p.ALG, "typ": p.TYP, "kid": kid}:
            raise Problem(400, "invalid_request")
        now, key = self.clock(), None
        if pem is None:
            key = self.keys.get(kid)
            if key is None:
                raise Problem(401, p.UNKNOWN_KEY)
        elif spki(pem)[0] != kid:
            raise Problem(401, "invalid_signature")
        try:
            claims = jwt.decode(token, pem or key.pem, algorithms=["ES256"], options={
                "verify_aud": False, "verify_iat": False})
        except jwt.PyJWTError:
            raise Problem(401, "invalid_signature") from None
        if set(claims) != {"iss", "aud", "purpose", "iat", "nonce"} \
                or claims["aud"] != p.AUDIENCE or claims["purpose"] != purpose or type(claims["iat"]) is not int \
                or len(base64.urlsafe_b64decode(claims["nonce"] + "==")) != p.NONCE_BYTES \
                or (key and claims["iss"] != key.gateway_id):
            raise Problem(401, "invalid_claims")
        if key and self.ended(key):
            raise Problem(403, p.KEY_REVOKED)
        if key and not self.gateways[key.gateway_id].enabled:
            raise Problem(403, p.GATEWAY_DISABLED)
        if abs(now - claims["iat"]) > p.CLOCK_WINDOW:
            raise Problem(401, p.CLOCK_SKEW, **{p.SERVER_TIME: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))})
        return kid, claims

    def _use_nonce(self, *nonce: str) -> None:
        now = self.clock()
        self.nonces = {n: t for n, t in self.nonces.items() if now - t < p.NONCE_MEMORY}
        if nonce in self.nonces:
            raise Problem(401, p.REPLAYED)
        self.nonces[nonce] = now

    def _ticket(self, body: bytes) -> dict:
        kid, claims = self._signed(json.loads(body)[p.TICKET_REQUEST], p.PURPOSE_TICKET)
        self._use_nonce(kid, claims["nonce"])
        key = self.keys[kid]
        if key.replaces:                        # the first ticket with the new key ends the old one
            self.keys[key.replaces].ends = self.clock()
            key.replaces = None
        ticket = "vgt_" + secrets.token_urlsafe(32)
        self.issued.append(ticket)
        self.tickets[ticket] = (key.gateway_id, self.clock() + p.TICKET_LIFETIME, kid)
        return {p.TICKET_FIELD: ticket, p.TICKET_EXPIRES: int(self.clock()) + p.TICKET_LIFETIME}

    def _rotate(self, body: bytes) -> dict:
        fields = json.loads(body)
        if set(fields) != {p.ROTATE_ALGORITHM, p.ROTATE_PUBLIC_KEY, p.ROTATE_BY_OLD, p.ROTATE_BY_NEW} \
                or fields[p.ROTATE_ALGORITHM] != p.ALG:
            raise Problem(422, "invalid_request")
        old_kid, claims = self._signed(fields[p.ROTATE_BY_OLD], p.PURPOSE_ROTATE)
        new_kid, pem = spki(fields[p.ROTATE_PUBLIC_KEY])
        if self._signed(fields[p.ROTATE_BY_NEW], p.PURPOSE_ROTATE, pem) != (new_kid, claims) or new_kid == old_kid:
            raise Problem(401, "invalid_signature")
        self._use_nonce(old_kid, claims["nonce"])
        self._use_nonce(new_kid, claims["nonce"])
        old = self.keys[old_kid]
        if old.ends is not None:                # it was replaced before: tickets yes, another rotation no
            raise Problem(403, p.KEY_RETIRING)
        self.keys[new_kid] = Key(pem, old.gateway_id, replaces=old_kid)
        old.ends = self.clock() + p.OLD_KEY_LIFETIME
        return {}

    async def _post(self, request: Request):
        path, body = request.url.path, await request.body()
        handler = {p.ENROLL_PATH: self._enroll, p.TICKET_PATH: self._ticket, p.ROTATE_PATH: self._rotate}[path]
        fault = self.faults[path].pop(0) if self.faults.get(path) else None
        try:
            if self.redirect_to:
                return JSONResponse({}, 307, {"Location": self.redirect_to + path})
            if fault == "lost request":
                raise Problem(503, "unavailable")
            answer = handler(body)
            if fault == "lost answer":
                raise Problem(503, "unavailable")
        except Problem as e:
            self.requests.append((path, e.status, e.code))
            return JSONResponse(e.body, e.status)
        except (ValueError, KeyError, TypeError, AttributeError):
            self.requests.append((path, 400, "invalid_request"))
            return JSONResponse(Problem(400, "invalid_request").body, 400)
        self.requests.append((path, 200, ""))
        return JSONResponse(answer)

    # ---- Action Cable --------------------------------------------------------------------------
    async def _cable(self, ws: WebSocket):
        self.cable_requests.append(dict(ws.headers))
        await ws.accept(subprotocol=p.CABLE_SUBPROTOCOL)
        token = ws.query_params.get("token")
        gateway_id, expires, kid = self.tickets.pop(token, (None, 0, None))                 # works once
        if token in self.simple_tokens:
            gateway_id, expires = self.simple_tokens[token], self.clock() + 1
        if gateway_id is None or self.clock() > expires:
            await ws.send_json({"type": "disconnect", "reason": p.TICKET_INVALID, "reconnect": True})
            await ws.close()
            return
        gateway = self.gateways[gateway_id]
        gateway.sockets.add(ws)
        identifier = json.dumps({"channel": self.channel})
        subscribed = False

        async def pings():
            while True:
                await asyncio.sleep(self.ping_interval)
                await ws.send_json({"type": "ping", "message": int(time.time())})
        task = asyncio.create_task(pings())
        try:
            await ws.send_json({"type": "welcome"})
            while True:
                command = await ws.receive_json()
                if command["command"] == "subscribe":
                    subscribed = json.loads(command["identifier"]) == {"channel": self.channel}
                    kind = "confirm_subscription" if subscribed else "reject_subscription"
                    await ws.send_json({"type": kind, "identifier": command["identifier"]})
                elif command["command"] == "message" and subscribed and command["identifier"] == identifier:
                    data = json.loads(command["data"])
                    if data.get(p.GATEWAY_ID) != gateway_id:
                        continue
                    # Like Action Cable: the action picks the method. An action the channel lacks does nothing.
                    if data.get(p.ACTION) == "health":
                        if kid and kid not in self.working_keys():      # looked at with a health message only
                            await ws.send_json({"type": "disconnect", "reason": p.GATEWAY_KEY_REVOKED,
                                                "reconnect": False})
                            await ws.close()
                            return
                        gateway.health.append((self.clock(), data["health"]))
                    else:
                        gateway.unknown_actions.append(data.get(p.ACTION))
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            task.cancel()
            gateway.sockets.discard(ws)

    # ---- running it ----------------------------------------------------------------------------
    @property
    def url(self) -> str:
        return f"{'https' if self.certificate else 'http'}://127.0.0.1:{self.port}"

    def start(self) -> "MockBackend":
        app = Starlette(routes=[Route(path, self._post, methods=["POST"])
                                for path in (p.ENROLL_PATH, p.TICKET_PATH, p.ROTATE_PATH)]
                        + [WebSocketRoute(p.CABLE_PATH, self._cable), Route("/fake-health", self._fake_health)])
        sock = socket.socket()
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.bind(("127.0.0.1", self.port))
        self.port = sock.getsockname()[1]
        cert, key = self.certificate or (None, None)
        # No access log: it would hold the tickets.
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="critical", access_log=False, lifespan="off",
                                                    timeout_graceful_shutdown=1, ssl_certfile=cert, ssl_keyfile=key,
                                                    ws_ping_interval=None))

        def serve():
            self.loop = asyncio.new_event_loop()
            self.loop.run_until_complete(self.server.serve(sockets=[sock]))
            self.loop.close()
        self.thread = threading.Thread(target=serve, daemon=True)
        self.thread.start()
        while not self.server.started:
            if not self.thread.is_alive():
                raise RuntimeError("the mock server did not start")
            time.sleep(0.01)
        return self

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(10)

    async def _fake_health(self, _request):
        now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        return JSONResponse({"time": now, "cameras": {"cam01": {"online": True, "main_segment_age_s": 4}},
                             "recorder": {"frigate_up": True}, "alerts": []})


def main() -> int:
    mock = MockBackend(port=int(sys.argv[1]) if len(sys.argv) > 1 else 8099).start()
    gateway_id, code = mock.new_code()
    simple = secrets.token_urlsafe(12)
    mock.simple_tokens[simple] = gateway_id
    print(f"""Mock server on {mock.url} (this machine only). For config.toml:

[backend]
url = "{mock.url}"
channel = "{mock.channel}"

[health]
url = "{mock.url}/fake-health"

One-time code for {gateway_id}: {code}
Or, for the test_token option, the simple token of {gateway_id}: {simple}
Commands: code, revoke, reinstate, disable, enable, drop, state, quit""", flush=True)
    actions = {"revoke": lambda: mock.set_revoked(gateway_id), "disable": lambda: mock.set_enabled(gateway_id, False),
               "reinstate": lambda: mock.set_revoked(gateway_id, False),
               "enable": lambda: mock.set_enabled(gateway_id, True),
               "drop": lambda: mock.disconnect(gateway_id, "server_restart", True),
               "code": lambda: print("new one-time code:", mock.new_code(gateway_id)[1], flush=True)}
    for line in sys.stdin:
        command = line.strip()
        if command == "quit":
            break
        if command in actions:
            actions[command]()
        gateway = mock.gateways[gateway_id]
        print(f"connected={bool(gateway.sockets)} online={mock.online(gateway_id)} health_reports={len(gateway.health)} "
              f"keys={sorted(mock.working_keys())}", flush=True)
    mock.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
