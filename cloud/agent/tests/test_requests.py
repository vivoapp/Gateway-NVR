"""Enrollment, tickets and rotation requests, against the mock server and its rules."""
import base64
import json
import logging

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
from edge_agent.tickets import Tickets


def test_confirmed_values():
    """Written out on purpose: the mock server uses protocol.py too, so it would not notice a wrong value."""
    assert (p.ENROLL_PATH, p.TICKET_PATH, p.ROTATE_PATH, p.CABLE_PATH) == (
        "/api/gateway/v1/enroll", "/api/gateway/v1/tickets", "/api/gateway/v1/keys/rotate", "/cable")
    assert (p.CLOCK_SKEW, p.REPLAYED, p.KEY_REVOKED, p.GATEWAY_DISABLED, p.TICKET_INVALID, p.SERVER_TIME) == (
        "clock_skew", "replayed", "key_revoked", "gateway_disabled", "ticket_invalid", "server_time")
    t = p.Timing()
    assert (t.ping_interval, t.missed_pings, t.health_interval) == (3, 3, 30)
    assert (t.backoff_initial, t.backoff_max, t.jitter, t.stable_after) == (1, 60, 0.2, 60)
    assert (t.slow_initial, t.slow_max) == (600, 3600)
    payload = rotate_payload("g", "PEM", 5.5)
    assert len(payload.pop("nonce")) == 22
    assert payload == {"iss": "g", "aud": "vivo-rails", "purpose": "rotate", "iat": 5, "public_key": "PEM"}


def refused(call, *args):
    with pytest.raises(ApiError) as e:
        call(*args)
    return e.value.status, e.value.code


# ---- enrollment -------------------------------------------------------------------------------
@pytest.fixture
def cfg(state_dir, mock):
    return Config(state_dir, mock.url)


def test_enroll_command(cfg, mock, gateway, state_dir, capsys, caplog):
    caplog.set_level(logging.DEBUG)
    gateway_id, code = mock.new_code()
    assert enroll(cfg, False, lambda: f" {code}\n") == 0
    out = capsys.readouterr().out
    kid = gateway().signer().kid
    assert gateway().status() == idn.Status(idn.ENROLLED, gateway_id, kid)
    assert kid in out and kid in caplog.text                    # for the admin to compare
    everything = out + caplog.text + "".join(f.read_text() for f in state_dir.iterdir())
    assert code not in everything
    assert Api(mock.url).ticket(gateway().signer(), gateway_id) in mock.tickets


def test_failed_enrollment_keeps_the_key_for_the_next_code(cfg, mock, gateway):
    with pytest.raises(AgentError, match="invalid_code.*new one"):
        enroll(cfg, False, lambda: "wrong-code")
    kid = gateway().status().kid
    assert gateway().status().state == idn.PENDING
    enroll(cfg, False, lambda: mock.new_code()[1])
    assert gateway().signer().kid == kid


@pytest.mark.parametrize("fault", ["lost request", "lost answer"])
def test_enrollment_with_a_lost_message(cfg, mock, gateway, fault):
    gateway_id, code = mock.new_code()
    mock.faults[p.ENROLL_PATH] = [fault]
    with pytest.raises(AgentError, match="new one"):
        enroll(cfg, False, lambda: code)
    assert len(mock.requests) == 1                              # the code is sent once, never again by itself
    enroll(cfg, False, lambda: mock.new_code(gateway_id)[1])
    assert gateway().status().state == idn.ENROLLED


def test_code_works_once_and_for_24_hours(mock):
    api, key = Api(mock.url), SoftwareSigner.generate()
    _, code = mock.new_code()
    api.enroll(code, key.public_pem)
    assert refused(api.enroll, code, key.public_pem) == (401, "invalid_code")
    _, code = mock.new_code()
    now = mock.clock()
    mock.clock = lambda: now + 24 * 3600 + 5
    assert refused(api.enroll, code, key.public_pem) == (401, "invalid_code")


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
    return lambda token: Api(mock.url)._post(p.TICKET_PATH, token.encode(), p.TICKET_CONTENT_TYPE)


def test_replayed_request_is_refused(mock, gateway, registered, post):
    token = compact_jws(gateway().signer(), ticket_payload(registered, mock.clock()))
    assert post(token)["ticket"]
    assert refused(post, token) == (401, "replayed")
    now = mock.clock()
    mock.clock = lambda: now + 59                               # still inside the time window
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
                  {"nonce": b64url(b"short")}):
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
    return set(mock.keys)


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
    payload = rotate_payload(registered, new.public_pem, mock.clock())

    def send(a, b, other=payload):
        body = {p.ROTATE_BY_OLD: compact_jws(a, payload), p.ROTATE_BY_NEW: compact_jws(b, other)}
        return api._post(p.ROTATE_PATH, json.dumps(body).encode(), "application/json")
    assert refused(send, new, new) == (401, "unknown_key")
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


def test_old_key_ends_after_24_hours(mock, gateway, registered, due):
    old = gateway().signer()
    mock.faults[p.TICKET_PATH] = ["lost request"]
    due().rotate_if_due()                                       # accepted, but no ticket with the new key yet
    now = mock.clock()
    mock.clock = lambda: now + 24 * 3600 + 5
    late = Api(mock.url, clock=mock.clock)
    assert refused(late.ticket, old, registered) == (401, "unknown_key")
    assert Tickets(gateway(), late, 90).get() in mock.tickets   # the new key works, even a day later
    assert gateway().signer().kid != old.kid


def test_lost_new_key_in_the_middle_of_a_rotation(mock, gateway, registered, due, state_dir):
    mock.faults[p.TICKET_PATH] = ["lost request"]
    due().rotate_if_due()
    lost = gateway().read().pending_key
    (state_dir / f"key-{lost}.pem").unlink()
    assert due(90).get() in mock.tickets
    assert gateway().signer().kid not in (lost, None) and kids(mock) == {gateway().signer().kid}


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
