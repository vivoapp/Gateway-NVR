"""Enrollment, tickets and rotation requests, against the mock server and its rules."""
import base64
import http.server
import json
import logging
import threading

import jwt
import pytest

from edge_agent import identity as idn
from edge_agent import protocol as p
from edge_agent.__main__ import enroll
from edge_agent.api import Api
from edge_agent.config import Config
from edge_agent.errors import AgentError, ApiError, Unreachable
from edge_agent.jws import b64url, compact_jws, rotate_payload, ticket_payload
from edge_agent.keystore import SoftwareSigner
from edge_agent.tickets import REFUSED, Tickets


def test_confirmed_values():
    """Written out on purpose: the mock server uses protocol.py too, so it would not notice a wrong value."""
    assert (p.ENROLL_PATH, p.TICKET_PATH, p.ROTATE_PATH, p.CABLE_PATH) == (
        "/api/gateway/v1/enroll", "/api/gateway/v1/tickets", "/api/gateway/v1/keys/rotate", "/cable")
    assert (p.CLOCK_SKEW, p.UNKNOWN_KEY, p.REPLAYED, p.TICKET_INVALID) == (
        "clock_skew", "unknown_key", "replayed", "ticket_invalid")
    assert REFUSED == {"key_revoked", "key_retiring", "gateway_disabled"}
    t = p.Timing()
    assert (t.ping_interval, t.missed_pings, t.health_interval) == (3, 3, 30)
    assert (t.backoff_initial, t.backoff_max, t.jitter, t.stable_after) == (1, 60, 0.2, 60)
    assert (t.slow_initial, t.slow_max) == (600, 3600)
    payload = rotate_payload("g", 5.5)
    assert len(payload.pop("nonce")) == 22
    assert payload == {"iss": "g", "aud": "vivo-rails", "purpose": "rotate", "iat": 5}


@pytest.fixture
def server():
    """Answers with what a test puts into `answers` and keeps what it was sent. Knows nothing of protocol.py."""
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            fake.seen.append((self.path, self.headers["Content-Type"], json.loads(body)))
            status, answer = fake.answers.pop(0)
            data = answer if isinstance(answer, bytes) else json.dumps(answer).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *_):
            pass
    fake = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    fake.seen, fake.answers, fake.url = [], [], f"http://127.0.0.1:{fake.server_port}"
    thread = threading.Thread(target=fake.serve_forever, args=(0.02,))
    thread.start()
    yield fake
    fake.shutdown()
    thread.join()
    fake.server_close()


def test_the_requests_as_the_rails_side_described_them(server):
    """Yosef, 30 December 2026. Every name is written out here."""
    key, now = SoftwareSigner.generate(), 1798620000.9
    api = Api(server.url, clock=lambda: now)
    server.answers = [(201, {"kid": key.kid}), (200, {"ticket": "vgt_fake-ticket", "expires_at": "2026-12-30T10:00:00Z"})]
    assert api.enroll("gw-1", "FAKE-CODE", key.public_pem) == key.kid
    assert api.ticket(key, "gw-1") == "vgt_fake-ticket"
    enroll_, ticket = server.seen
    assert enroll_ == ("/api/gateway/v1/enroll", "application/json", {
        "gateway_id": "gw-1", "code": "FAKE-CODE", "algorithm": "ES256", "public_key": key.public_pem})
    assert key.public_pem.startswith("-----BEGIN PUBLIC KEY-----\n")
    assert ticket[:2] == ("/api/gateway/v1/tickets", "application/json") and set(ticket[2]) == {"jws"}
    header, payload, signature = [base64.urlsafe_b64decode(x + "==") for x in ticket[2]["jws"].split(".")]
    header, payload = json.loads(header), json.loads(payload)
    assert (header["alg"], header["kid"]) == ("ES256", key.kid) and set(header) == {"alg", "typ", "kid"}
    assert len(payload.pop("nonce")) == 22 and len(signature) == 64 and "=" not in ticket[2]["jws"]
    assert payload == {"iss": "gw-1", "aud": "vivo-rails", "purpose": "ticket", "iat": 1798620000}


def test_the_rotation_request_as_the_rails_side_described_it(server):
    """Yosef, 30 December 2026. Every name is written out here, and the signatures are checked with PyJWT."""
    old, new = SoftwareSigner.generate(), SoftwareSigner.generate()
    server.answers = [(200, {})]
    Api(server.url, clock=lambda: 1798620000.9).rotate(old, new, "gw-1")
    (path, content_type, body), = server.seen
    assert (path, content_type) == ("/api/gateway/v1/keys/rotate", "application/json")
    assert set(body) == {"algorithm", "public_key", "old_jws", "new_jws"}
    assert (body["algorithm"], body["public_key"]) == ("ES256", new.public_pem)
    nonces = []
    for name, key in (("old_jws", old), ("new_jws", new)):
        assert jwt.get_unverified_header(body[name]) == {"alg": "ES256", "typ": "JWT", "kid": key.kid}
        payload = jwt.decode(body[name], key.public_pem, algorithms=["ES256"], audience="vivo-rails",
                             options={"verify_iat": False})
        nonces.append(payload.pop("nonce"))
        assert payload == {"iss": "gw-1", "aud": "vivo-rails", "purpose": "rotate", "iat": 1798620000}
    assert len(nonces[0]) == 22 and nonces[0] == nonces[1]      # one message; a nonce counts once per key
    assert "PRIVATE" not in json.dumps(body)


@pytest.mark.parametrize("answer", [{}, {"kid": "something"}, [], b"", b"not JSON"])
def test_the_answer_to_a_rotation_does_not_matter(server, answer):
    """Not described by the Rails side. The ticket with the new key, right after it, is the proof."""
    server.answers = [(200, answer)]
    Api(server.url).rotate(SoftwareSigner.generate(), SoftwareSigner.generate(), "gw-1")


@pytest.mark.parametrize("server_time", ["2026-12-30T08:00:00Z", "2026-12-30T08:00:00+00:00", "2026-12-30T08:00:00.000Z",
                                         "2026-12-30T08:00:00", "2026-12-30T13:30:00+05:30"])
def test_clock_skew_as_the_rails_side_described_it(server, server_time):
    """Yosef, 31 December 2026: server_time is inside "error", ISO 8601, UTC."""
    server.answers = [(401, {"error": {"code": "clock_skew", "message": "text", "correlation_id": "0b9c-41",
                                       "server_time": server_time}})]
    with pytest.raises(ApiError) as e:
        Api(server.url).ticket(SoftwareSigner.generate(), "gw-1")
    e = e.value
    assert (e.code, e.status, e.server_time, e.correlation_id) == ("clock_skew", 401, 1798617600, "0b9c-41")
    assert "0b9c-41" in e.full and "0b9c-41" not in str(e)      # str() goes into the status, which must stay the same


@pytest.mark.parametrize("server_time", [None, "", "soon", 5, [], {}, True, "2026-13-40T99:00:00Z", "0001-01-01T00:00:00+23:00"])
def test_server_time_that_cannot_be_read(server, server_time):
    server.answers = [(401, {"error": {"code": "clock_skew", "server_time": server_time}})]
    with pytest.raises(ApiError) as e:
        Api(server.url).ticket(SoftwareSigner.generate(), "gw-1")
    assert e.value.code == "clock_skew" and (e.value.server_time is None or type(e.value.server_time) is float)


def test_unknown_key_as_the_rails_side_described_it(server):
    server.answers = [(401, {"error": {"code": "unknown_key", "message": "The key is not enrolled.",
                                       "correlation_id": "0b9c-42"}})]
    with pytest.raises(ApiError) as e:
        Api(server.url).ticket(SoftwareSigner.generate(), "gw-1")
    assert (e.value.code, e.value.status, e.value.correlation_id) == ("unknown_key", 401, "0b9c-42")


@pytest.mark.parametrize("answer", [b"<html>", b"", [], {}, {"error": "text"}, {"error": {"code": 5}},
                                    {"error": {"code": "x y", "correlation_id": "a\nb"}}])
def test_an_error_in_another_form(server, answer):
    server.answers = [(422, answer)]
    with pytest.raises(ApiError) as e:
        Api(server.url).ticket(SoftwareSigner.generate(), "gw-1")
    assert (e.value.code, e.value.full) == ("unknown_error", "unknown_error (HTTP 422)")


def refused(call, *args, **fields):
    with pytest.raises(ApiError) as e:
        call(*args, **fields)
    return e.value.status, e.value.code


# ---- enrollment -------------------------------------------------------------------------------
@pytest.fixture
def cfg(state_dir, mock):
    return Config(state_dir, mock.url)


def test_enroll_command(cfg, mock, gateway, state_dir, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    gateway_id, code = mock.new_code()
    assert enroll(cfg, False, lambda: f" {code}\n", gateway_id) == 0
    out = capsys.readouterr().out
    kid = gateway().signer().kid
    assert gateway().status() == idn.Status(idn.ENROLLED, gateway_id, kid)
    assert kid in out and kid in caplog.text                    # for the admin to compare
    everything = out + caplog.text + "".join(f.read_text() for f in state_dir.iterdir())
    assert code not in everything
    assert Api(mock.url).ticket(gateway().signer(), gateway_id) in mock.tickets


def test_failed_enrollment_keeps_the_key_for_the_next_code(cfg, mock, gateway):
    with pytest.raises(AgentError, match="invalid_code.*new one"):
        enroll(cfg, False, lambda: "wrong-code", "mock-gw-1")
    kid = gateway().status().kid
    assert gateway().status().state == idn.PENDING
    enroll(cfg, False, lambda: mock.new_code("mock-gw-1")[1], "mock-gw-1")
    assert gateway().signer().kid == kid


@pytest.mark.parametrize("gateway_id", [None, "", "gw 1", "gw-1\n", "x" * 65])
def test_enroll_needs_the_gateway_id_before_anything_is_sent(cfg, mock, state_dir, gateway_id):
    with pytest.raises(AgentError, match="--gateway-id"):
        enroll(cfg, False, lambda: pytest.fail("asked for the code"), gateway_id)
    assert mock.requests == [] and not list(state_dir.glob("key-*"))


@pytest.mark.parametrize("code", ["", " \n", "ab cd", "\x16", "\x1b[200~abcd", "abcd\u00e9"])
def test_a_badly_pasted_code_is_not_sent(cfg, mock, code, capsys):
    with pytest.raises(AgentError, match="no code given|Nothing was sent"):
        enroll(cfg, False, lambda: code, "gw-1")
    assert mock.requests == [] and "abcd" not in capsys.readouterr().out


def test_a_code_for_another_gateway(cfg, mock, gateway):
    with pytest.raises(AgentError, match="invalid_code"):
        enroll(cfg, False, lambda: mock.new_code("gw-1")[1], "gw-2")
    assert gateway().status().state == idn.PENDING


@pytest.mark.parametrize("answer, words", [({}, "no key id"), ({"kid": None}, "no key id"), ({"kid": "a\nb"}, "no key id"),
                                           (b"<html>", "no key id"), ({"kid": "other"}, "the key id other")])
def test_enroll_answer_without_our_key_id(server, state_dir, gateway, answer, words):
    """The code is used up, so the key must be kept. But it is not used on a guess."""
    server.answers = [(200, answer)]
    with pytest.raises(AgentError, match=f"accepted the code.*{words}.*Do not run this again"):
        enroll(Config(state_dir, server.url), False, lambda: "FAKE-CODE", "gw-1")
    assert gateway().status().state == idn.PENDING and len(server.seen) == 1
    assert len(list(state_dir.glob("key-*"))) == 1


@pytest.mark.parametrize("fault", ["lost request", "lost answer"])
def test_enrollment_with_a_lost_message(cfg, mock, gateway, fault):
    gateway_id, code = mock.new_code()
    mock.faults[p.ENROLL_PATH] = [fault]
    with pytest.raises(AgentError, match="new one"):
        enroll(cfg, False, lambda: code, gateway_id)
    assert len(mock.requests) == 1                              # the code is sent once, never again by itself
    enroll(cfg, False, lambda: mock.new_code(gateway_id)[1], gateway_id)
    assert gateway().status().state == idn.ENROLLED


def test_code_works_once_and_for_24_hours(mock):
    api, key = Api(mock.url), SoftwareSigner.generate()
    name, code = mock.new_code()
    assert api.enroll(name, code, key.public_pem) == key.kid
    assert refused(api.enroll, name, code, key.public_pem) == (401, "invalid_code")
    name, code = mock.new_code()
    now = mock.clock()
    mock.clock = lambda: now + 24 * 3600 + 5
    assert refused(api.enroll, name, code, key.public_pem) == (401, "invalid_code")


def test_register_again_after_a_lost_key(cfg, mock, gateway, state_dir, registered):
    old = gateway().signer().kid
    (state_dir / f"key-{old}.pem").unlink()
    with pytest.raises(AgentError, match="key missing"):
        enroll(cfg, False, lambda: mock.new_code(registered)[1])
    assert list(state_dir.glob("key-*")) == []
    enroll(cfg, True, lambda: mock.new_code(registered)[1])
    assert gateway().signer().kid != old
    assert Tickets(gateway(), Api(mock.url), 90).get() in mock.tickets


# ---- tickets ------------------------------------------------------------------------------------
@pytest.fixture
def post(mock):
    return lambda token: Api(mock.url)._post(p.TICKET_PATH, {p.TICKET_REQUEST: token})


def test_replayed_request_is_refused(mock, gateway, registered, post):
    token = compact_jws(gateway().signer(), ticket_payload(registered, mock.clock()))
    assert post(token)["ticket"]
    assert refused(post, token) == (401, "replayed")
    now = mock.clock()
    mock.clock = lambda: now + 55                               # still inside the time window
    assert refused(post, token) == (401, "replayed")


@pytest.mark.parametrize("off, ok", [(0, True), (-58, True), (58, True), (-63, False), (63, False), (120, False)])
def test_time_window(mock, gateway, registered, off, ok):
    api = Api(mock.url, clock=lambda: mock.clock() + off)
    if ok:
        assert api.ticket(gateway().signer(), registered)
        return
    with pytest.raises(ApiError) as e:
        api.ticket(gateway().signer(), registered)
    assert (e.value.status, e.value.code) == (401, "clock_skew")
    assert abs(e.value.server_time - mock.clock()) < 3


def test_revoked_and_disabled(mock, gateway, registered):
    ask = lambda: Api(mock.url).ticket(gateway().signer(), registered)          # noqa: E731
    mock.set_revoked(registered)
    assert refused(ask) == (403, "key_revoked")
    mock.set_revoked(registered, False)
    mock.set_enabled(registered, False)
    assert refused(ask) == (403, "gateway_disabled")
    mock.set_enabled(registered, True)
    assert ask()


def test_the_mock_server_is_strict(mock, gateway, registered, post):
    """A mock that accepts everything would prove nothing."""
    signer, now = gateway().signer(), mock.clock()
    good = ticket_payload(registered, now)
    assert refused(post, compact_jws(SoftwareSigner.generate(), good)) == (401, "unknown_key")
    for wrong in ({"aud": "other"}, {"purpose": "rotate"}, {"iss": "other-gateway"}, {"iat": str(now)},
                  {"nonce": b64url(b"short")}, {"public_key": "x"}):
        assert refused(post, compact_jws(signer, {**good, **wrong})) == (401, "invalid_claims"), wrong
    # a signature in DER form, the mistake that der_to_raw prevents
    signing_input = compact_jws(signer, good).rsplit(".", 1)[0]
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec
    der = signer._private.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256()))
    assert refused(post, f"{signing_input}.{b64url(der)}") == (401, "invalid_signature")
    # another key's signature under this key's id
    other = SoftwareSigner.generate()
    other.kid = signer.kid
    assert refused(post, compact_jws(other, good)) == (401, "invalid_signature")
    hs = jwt.encode(good, "x" * 32, algorithm="HS256", headers={"kid": signer.kid})
    assert refused(post, hs) == (400, "invalid_request")
    assert refused(post, "nonsense") == (400, "invalid_request")


def test_key_id_as_the_server_sees_it(mock, gateway, registered):
    assert set(mock.keys) == {gateway().signer().kid}           # computed by the mock from the PEM it got


# ---- what must never happen ------------------------------------------------------------------------
def test_no_redirect_is_followed(mock, gateway, registered):
    from tools.mock_server import MockBackend
    other = MockBackend().start()
    try:
        mock.redirect_to = other.url
        with pytest.raises(Unreachable, match="HTTP 307"):
            Api(mock.url).ticket(gateway().signer(), registered)
        assert other.requests == []
    finally:
        other.stop()


@pytest.mark.parametrize("answer", [{}, {"ticket": None}, {"ticket": ""}, {"ticket": "a b"}, {"ticket": "a\nb"},
                                    {"ticket": "x" * 5000}, {"ticket": 5}])
def test_unusable_ticket(monkeypatch, answer):
    api = Api("http://127.0.0.1:1")
    monkeypatch.setattr(api, "_post", lambda *_: answer)
    with pytest.raises(Unreachable):
        api.ticket(SoftwareSigner.generate(), "g")


def test_server_text_does_not_reach_the_log_unchecked(mock, gateway, registered, monkeypatch):
    from tools.mock_server import Problem

    def bad(_body):
        raise Problem(401, "x\nevent=fake " + "y" * 500)
    monkeypatch.setattr(mock, "_ticket", bad)
    assert refused(Api(mock.url).ticket, gateway().signer(), registered) == (401, "unknown_error")


def test_nobody_answers():
    with pytest.raises(Unreachable) as e:
        Api("http://127.0.0.1:1", timeout=5).ticket(SoftwareSigner.generate(), "g")
    assert "127.0.0.1" not in str(e.value)


# ---- rotation ---------------------------------------------------------------------------------------
@pytest.fixture
def due(mock, gateway):
    """A new Tickets object: the state after a restart. Every key is old enough to be replaced."""
    return lambda days=0: Tickets(gateway(), Api(mock.url), rotation_days=days)


def kids(mock):
    return mock.working_keys()


def test_rotation(mock, gateway, registered, due, state_dir):
    old = gateway().signer().kid
    due(90).rotate_if_due()
    assert gateway().signer().kid == old                        # not old enough
    due().rotate_if_due()
    new = gateway().signer().kid
    assert new != old and kids(mock) == {new}                   # the ticket with the new key ended the old one
    assert [f.name for f in state_dir.glob("key-*")] == [f"key-{new}.pem"]
    assert [r[0] for r in mock.requests[-2:]] == [p.ROTATE_PATH, p.TICKET_PATH]
    assert due(90).get() in mock.tickets


def test_rotation_request_is_signed_by_both_keys(mock, gateway, registered):
    old, new, third = gateway().signer(), SoftwareSigner.generate(), SoftwareSigner.generate()
    api = Api(mock.url)
    payload = rotate_payload(registered, mock.clock())

    def send(a, b, other=payload, **more):
        return api._post(p.ROTATE_PATH, {p.ROTATE_ALGORITHM: "ES256", p.ROTATE_PUBLIC_KEY: new.public_pem,
                                         p.ROTATE_BY_OLD: compact_jws(a, payload),
                                         p.ROTATE_BY_NEW: compact_jws(b, other), **more})
    assert refused(send, new, new) == (401, "unknown_key")
    assert refused(send, old, new, **{p.ROTATE_ALGORITHM: "RS256"}) == (422, "invalid_request")
    assert refused(send, old, new, **{p.ROTATE_PUBLIC_KEY: third.public_pem}) == (401, "invalid_signature")
    assert refused(send, old, new, {**payload, "purpose": "ticket"}) == (401, "invalid_claims")
    assert refused(send, old, old) == (401, "invalid_signature")
    assert refused(send, old, third) == (401, "invalid_signature")
    assert refused(send, old, new, {**payload, "iat": payload["iat"] - 1}) == (401, "invalid_signature")
    assert kids(mock) == {old.kid}
    api.rotate(old, new, registered)
    assert kids(mock) == {old.kid, new.kid}


@pytest.mark.parametrize("path", [p.ROTATE_PATH, p.TICKET_PATH])
@pytest.mark.parametrize("fault", ["lost request", "lost answer"])
def test_rotation_with_a_lost_message(mock, gateway, registered, due, path, fault):
    old = gateway().signer().kid
    mock.faults[path] = [fault]
    due().rotate_if_due()
    record = gateway().read()
    assert record.active_key == old and record.pending_for == idn.ROTATE
    assert due(90).get() in mock.tickets                        # restart: finished with the same new key
    assert gateway().read().active_key == record.pending_key and kids(mock) == {record.pending_key}


def test_old_key_works_while_rotation_does_not(mock, gateway, registered, due):
    old = gateway().signer().kid
    mock.faults[p.ROTATE_PATH] = ["lost request"] * 5
    tickets = due()
    tickets.rotate_if_due()
    for _ in range(3):
        assert tickets.get() in mock.tickets
    assert gateway().signer().kid == old
    assert len(mock.faults[p.ROTATE_PATH]) == 4                 # not tried again at once


def lose_new_key(mock, gateway, due, state_dir, path):
    """A rotation stops in the middle, and then the file of the new key is gone."""
    mock.faults[path] = ["lost request"]
    due().rotate_if_due()
    lost = gateway().read().pending_key
    (state_dir / f"key-{lost}.pem").unlink()
    return lost


def test_new_key_lost_before_vivo_control_knew_it(mock, gateway, registered, due, state_dir):
    lost = lose_new_key(mock, gateway, due, state_dir, p.ROTATE_PATH)
    tickets = due(90)
    assert tickets.get() in mock.tickets and tickets.problem == ""
    assert gateway().signer().kid != lost and kids(mock) == {gateway().signer().kid}


def test_new_key_lost_after_vivo_control_knew_it(mock, gateway, registered, due, state_dir, caplog):
    """The old key cannot begin another rotation (key_retiring), but it gets tickets for the rest of the 24 hours. The
    gateway stays connected with it, and says that it has to be registered again."""
    old = gateway().signer().kid
    lose_new_key(mock, gateway, due, state_dir, p.TICKET_PATH)
    rotations = [r[0] for r in mock.requests].count(p.ROTATE_PATH)
    for restart in 1, 2:
        tickets = due(90)
        for _ in range(3):
            assert tickets.get() in mock.tickets
        assert mock.requests[-1][1] == 200 and (p.ROTATE_PATH, 403, "key_retiring") in mock.requests
        assert [r[0] for r in mock.requests].count(p.ROTATE_PATH) == rotations + restart    # not again at once
        assert "Register this gateway again" in tickets.problem and gateway().signer().kid == old
        assert caplog.text.count("event=new_key_lost") == restart
    now = mock.clock()
    mock.clock = lambda: now + 24 * 3600 + 5
    assert refused(Tickets(gateway(), Api(mock.url, clock=mock.clock), 90).get) == (403, "key_revoked")
    assert gateway().signer().kid == old
    key = gateway().prepare_key(register_again=True)            # a person, with a new code
    Api(mock.url).enroll(registered, mock.new_code(registered)[1], key.public_pem)
    gateway().activate_pending(key.kid, registered)
    tickets.api.clock = tickets.clock = mock.clock
    assert tickets.get() in mock.tickets and tickets.problem == "" and kids(mock) == {key.kid}


def test_revoked_during_a_rotation(mock, gateway, registered, due):
    old = gateway().signer().kid
    mock.faults[p.ROTATE_PATH] = ["lost request"]
    due().rotate_if_due()
    mock.set_revoked(registered)
    assert refused(due(90).get) == (403, "key_revoked")
    assert gateway().signer().kid == old and gateway().read().pending_key                   # both keys are kept
    mock.set_revoked(registered, False)
    assert due(90).get() in mock.tickets and gateway().signer().kid != old


def test_old_key_ends_after_24_hours(mock, gateway, registered, due):
    old = gateway().signer()
    mock.faults[p.TICKET_PATH] = ["lost request"]
    due().rotate_if_due()                                       # accepted, but no ticket with the new key yet
    now = mock.clock()
    mock.clock = lambda: now + 24 * 3600 + 5
    late = Api(mock.url, clock=mock.clock)
    assert refused(late.ticket, old, registered) == (403, "key_revoked")
    assert Tickets(gateway(), late, 90).get() in mock.tickets   # the new key works, even a day later
    assert gateway().signer().kid != old.kid


def test_full_disk_in_a_rotation_does_not_stop_the_tickets(mock, gateway, registered, due, monkeypatch):
    from edge_agent import identity
    from edge_agent.errors import StateError
    real = identity.write_atomic

    def full(*_a, **_k):
        raise StateError("No space left on device")
    mock.faults[p.ROTATE_PATH] = ["lost request"]
    due().rotate_if_due()                                       # the new key is stored and noted
    monkeypatch.setattr(identity, "write_atomic", full)
    for _ in range(2):
        assert due(90).get() in mock.tickets
    monkeypatch.setattr(identity, "write_atomic", real)
    assert due(90).get() in mock.tickets
    assert kids(mock) == {gateway().signer().kid} and gateway().read().pending_key is None


def test_nonce_is_16_bytes(mock, registered, gateway):
    due_nonce = ticket_payload(registered, 0)["nonce"]
    assert len(base64.urlsafe_b64decode(due_nonce + "==")) == 16
