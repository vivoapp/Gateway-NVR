"""The running agent against the mock server: connect, health, cuts, revocation, wrong clock."""
import datetime
import http.server
import ipaddress
import json
import logging
import os
import threading
import time

import pytest

from edge_agent import protocol as p
from edge_agent.agent import CLOCK_WRONG, CONNECTED, KEY_UNKNOWN, OFFLINE, REVOKED, STOPPED, Backoff
from edge_agent.api import Api
from edge_agent.cable import Cable
from edge_agent.errors import ConnectionLost
from helpers import FAST, HEALTH, Line, wait_until

# The agent runs on Linux only. Windows refuses to replace a file while another program reads it.
enroll_while_running = pytest.mark.skipif(os.name != "posix", reason="Windows does not replace a file that is being read")


@pytest.fixture
def line(mock):
    line = Line(mock.port)
    yield line
    line.close()


def test_connects_and_sends_the_health_json_unchanged(mock, registered, start):
    agent = start()
    agent.wait_for(CONNECTED)
    reports = mock.gateways[registered].health
    wait_until(lambda: len(reports) >= 3)
    assert all(h == HEALTH for _, h in reports)
    assert mock.online(registered)
    headers = mock.cable_requests[0]
    assert "origin" not in headers and "authorization" not in headers
    assert headers["sec-websocket-protocol"] == "actioncable-v1-json"
    assert len(mock.issued) == 1                                # one connection, one ticket
    agent.stop()
    assert agent.status()["state"] == STOPPED


def test_messages_on_the_wire(mock, registered, start, monkeypatch):
    """Written out in full: Rails reads exactly these names."""
    seen = []
    from starlette.websockets import WebSocket
    real = WebSocket.receive_json

    async def spy(self, *a, **k):
        seen.append(message := await real(self, *a, **k))
        return message
    monkeypatch.setattr(WebSocket, "receive_json", spy)
    start()
    wait_until(lambda: len(seen) >= 2)
    identifier = '{"channel": "Watch::GatewayChannel"}'
    assert seen[0] == {"command": "subscribe", "identifier": identifier}
    assert set(seen[1]) == {"command", "identifier", "data"} and seen[1]["command"] == "message"
    assert isinstance(seen[1]["data"], str)
    assert json.loads(seen[1]["data"]) == {"action": "health", "gateway_id": registered, "health": HEALTH}


@pytest.mark.parametrize("mode", ["silent", "refused"])
def test_internet_cut(mock, registered, start, line, mode):
    agent = start(line.url)
    agent.wait_for(CONNECTED)
    line.cut(mode)
    detail = agent.wait_for(OFFLINE)["detail"]
    assert detail == ("no ping for 0.9 s" if mode == "silent" else "the connection was closed") or "cannot" in detail
    line.repair()
    agent.wait_for(CONNECTED)
    assert len(set(mock.issued)) == len(mock.issued) >= 2       # a new ticket every time


def test_server_restart(mock, registered, start):
    agent = start()
    agent.wait_for(CONNECTED)
    mock.disconnect(registered, "server_restart", reconnect=True)
    wait_until(lambda: len(mock.cable_requests) >= 2)
    agent.wait_for(CONNECTED)


def test_invalid_ticket_means_get_a_new_one(mock, registered, start, monkeypatch):
    real, bad = Api.ticket, ["used-up", "used-up"]
    monkeypatch.setattr(Api, "ticket", lambda self, *a: bad.pop() if bad else real(self, *a))
    agent = start()
    agent.wait_for(CONNECTED)
    assert len(mock.cable_requests) == 3 and not agent.agent.refused


def test_ticket_works_once_and_for_60_seconds(mock, registered, gateway):
    def use(ticket):
        stop = threading.Event()
        with pytest.raises(ConnectionLost, match="ticket_invalid"):
            Cable(mock.url, mock.channel, p.Timing(**FAST)).run(ticket, stop, stop.set, lambda: None, lambda: None)
            raise ConnectionLost("ok ticket_invalid" if stop.is_set() and expected else "accepted")
    expected = True
    ticket = Api(mock.url).ticket(gateway().signer(), registered)
    use(ticket)                                                 # accepted
    expected = False
    use(ticket)
    ticket, now = Api(mock.url).ticket(gateway().signer(), registered), mock.clock()
    mock.clock = lambda: now + 61
    use(ticket)


# ---- revoked ----------------------------------------------------------------------------------------
def test_every_403_of_the_design_is_tried_slowly(mock, registered, start, monkeypatch, caplog):
    from tools.mock_server import Problem

    def no(_body):
        raise Problem(403, "key_retiring")
    monkeypatch.setattr(mock, "_ticket", no)
    agent = start(timing={"slow_initial": 30, "slow_max": 30})
    assert agent.wait_for(REVOKED)["detail"] == "key_retiring (HTTP 403)"
    time.sleep(0.5)
    assert len([r for r in mock.requests if r[1] == 403]) == 1
    assert "correlation_id" in caplog.text and "retry_in_s=30 " in caplog.text


@pytest.mark.parametrize("off, on, code", [
    (lambda m, g: m.set_revoked(g), lambda m, g: m.set_revoked(g, False), "key_revoked"),
    (lambda m, g: m.set_enabled(g, False), lambda m, g: m.set_enabled(g, True), "gateway_disabled")])
def test_revoked_then_allowed_again(mock, registered, start, gateway, caplog, off, on, code):
    agent = start()
    agent.wait_for(CONNECTED)
    kid = gateway().signer().kid
    off(mock, registered)
    agent.wait_for(REVOKED)
    before = len(mock.requests)
    wait_until(lambda: code in agent.status()["detail"])        # the first slow check
    time.sleep(1)                                               # fast tries would be about 5 in this time
    assert len(mock.requests) - before <= 2
    assert "event=revoked_or_refused" in caplog.text and "the key is kept" in caplog.text
    assert gateway().signer().kid == kid
    on(mock, registered)
    agent.wait_for(CONNECTED)
    assert gateway().signer().kid == kid


@enroll_while_running
def test_registered_again_while_revoked(mock, registered, start):
    """The new key is used at once, not at the next slow check."""
    from edge_agent.__main__ import enroll
    agent = start(timing={"slow_initial": 600, "slow_max": 3600})
    agent.wait_for(CONNECTED)
    mock.set_revoked(registered)
    agent.wait_for(REVOKED)
    enroll(agent.cfg, True, lambda: mock.new_code(registered)[1])
    agent.wait_for(CONNECTED, 10)


def test_revoked_stays_slow_when_the_internet_fails_too(mock, registered, start, line):
    agent = start(line.url)
    agent.wait_for(CONNECTED)
    mock.set_revoked(registered)
    agent.wait_for(REVOKED)
    line.cut("refused")
    wait_until(lambda: "ConnectionRefused" in agent.status()["detail"])
    assert agent.status()["state"] == REVOKED


def test_replayed_in_the_running_agent(mock, registered, start, monkeypatch, caplog):
    """401 replayed: the next try is made soon, with a new nonce, and works."""
    from tools.mock_server import Problem
    real, sent = mock._ticket, []

    def used_before(body):
        sent.append(json.loads(body)["jws"])
        if len(sent) < 3:
            raise Problem(401, "replayed")
        return real(body)
    monkeypatch.setattr(mock, "_ticket", used_before)
    agent = start(timing={"slow_initial": 600, "slow_max": 3600})
    agent.wait_for(CONNECTED)
    assert len(set(sent)) == len(sent) == 3
    assert caplog.text.count("event=not_connected reason='replayed (HTTP 401)") == 2
    assert "revoked_or_refused" not in caplog.text


# ---- a key that Vivo Control does not have ---------------------------------------------------------------
def test_unknown_key_is_not_a_refusal(mock, registered, start, gateway, caplog):
    """401 unknown_key: its own state and log line, the normal waiting times, and the key is kept."""
    kid = gateway().signer().kid
    known = dict(mock.keys)
    mock.keys.clear()
    agent = start(timing={"slow_initial": 600, "slow_max": 3600})
    since = agent.wait_for(KEY_UNKNOWN)["since"]
    wait_until(lambda: caplog.text.count("event=key_unknown") >= 3)             # not the 10 minutes of a 403
    assert {r[1:] for r in mock.requests} >= {(401, "unknown_key")} and mock.issued == []
    assert "register this gateway again" in caplog.text and "correlation_id" in caplog.text
    assert "revoked_or_refused" not in caplog.text
    assert agent.status()["since"] == since                     # one problem, not a new one with every try
    assert gateway().signer().kid == kid
    mock.keys.update(known)                                     # for example a restored database
    agent.wait_for(CONNECTED)


def test_unknown_key_after_a_refusal_stays_slow(mock, registered, start, caplog):
    agent = start(timing={"slow_initial": 0.3, "slow_max": 30})
    agent.wait_for(CONNECTED)
    mock.set_revoked(registered)
    agent.wait_for(REVOKED)
    mock.keys.clear()                                           # the admin has removed the revoked key
    agent.wait_for(KEY_UNKNOWN)
    before = len(mock.requests)
    time.sleep(0.5)                                             # the slow wait has reached 0.6 s or more
    assert len(mock.requests) - before <= 1


# ---- the clock ----------------------------------------------------------------------------------------
@pytest.mark.parametrize("off", [120, -120])
def test_wrong_clock(mock, registered, start, caplog, off):
    offset = [off]
    agent = start(clock=lambda: time.time() + offset[0])
    detail = agent.wait_for(CLOCK_WRONG)["detail"]
    assert detail in (f"difference to Vivo Control: {n:+d} s" for n in (off - 1, off, off + 1))
    assert "event=clock_wrong" in caplog.text and mock.issued == []
    offset[0] = 0                                               # chrony has corrected the clock
    agent.wait_for(CONNECTED)


# ---- not able to connect: say so, and go on when it is solved -------------------------------------------
@enroll_while_running
def test_key_missing_then_registered_again(mock, registered, start, gateway, state_dir, caplog):
    from edge_agent.__main__ import enroll
    old = gateway().signer().kid
    (state_dir / f"key-{old}.pem").rename(state_dir / "moved")
    agent = start()
    agent.wait_for("key missing")
    time.sleep(0.5)
    assert list(state_dir.glob("key-*")) == [] and mock.issued == []
    assert caplog.text.count("event=not_ready") == 1            # said once, not in every round
    enroll(agent.cfg, True, lambda: mock.new_code(registered)[1])               # while the service runs
    agent.wait_for(CONNECTED)
    assert gateway().signer().kid != old


def test_not_enrolled(start, mock, state_dir):
    start().wait_for("not enrolled")
    assert list(state_dir.glob("key-*")) == [] and mock.requests == []


def test_wrong_channel_name(mock, registered, start):
    agent = start(channel="Other::Channel")
    assert "Other::Channel was refused" in agent.wait_for(OFFLINE)["detail"]


def test_the_action_is_a_setting(mock, registered, start):
    agent = start(action="other_action")
    unknown = mock.gateways[registered].unknown_actions
    wait_until(lambda: unknown)
    assert set(unknown) == {"other_action"} and mock.gateways[registered].health == []
    assert agent.agent.message("later", items=[1]) == {"action": "later", "gateway_id": registered, "items": [1]}


def test_missing_folder_stops_the_agent(start, state_dir):
    from edge_agent.errors import StateError
    state_dir.rmdir()
    agent = start()
    wait_until(lambda: agent.error)
    assert isinstance(agent.error, StateError) and not state_dir.exists()
    agent.error = None


def test_health_service_down(mock, registered, start, caplog):
    works = threading.Event()

    def health(_url):
        if not works.is_set():
            raise ConnectionRefusedError(111, "Connection refused")
        return HEALTH
    agent = start(health=health)
    agent.wait_for(CONNECTED)
    time.sleep(0.7)
    assert mock.gateways[registered].health == [] and agent.status()["state"] == CONNECTED
    assert caplog.text.count("event=health_unavailable") == 1
    works.set()
    wait_until(lambda: mock.gateways[registered].health)


# ---- the key changes while the connection is up ----------------------------------------------------------
@pytest.fixture
def old_key_is_due(mock, start):
    """A connected agent with the real 10 minutes after a refusal. Call the result: its key is too old now."""
    clock = [0]
    mock.clock = lambda: time.time() + clock[0]
    agent = start(clock=mock.clock, days=90, timing={"slow_initial": 600, "slow_max": 3600})
    agent.agent.tickets.identity.clock = mock.clock             # or every new key would be 91 days old too

    def due():
        agent.wait_for(CONNECTED)
        clock[0] = 91 * 86400
        return agent
    return due


def test_rotation_while_connected(mock, registered, gateway, old_key_is_due, caplog):
    """Vivo Control closes the old key's connection at its next health message, and for good. So connect again first."""
    old = gateway().signer().kid
    agent = old_key_is_due()
    wait_until(lambda: gateway().signer().kid != old)
    new, reports = gateway().signer().kid, mock.gateways[registered].health
    wait_until(lambda: len(mock.cable_requests) == 2, 5)
    agent.wait_for(CONNECTED, 5)
    seen = len(reports)
    wait_until(lambda: len(reports) > seen + 3, 5)
    assert len(mock.cable_requests) == 2 and mock.working_keys() == {new}
    assert "revoked" not in caplog.text and "connection_lost" not in caplog.text


def test_rotation_with_a_lost_answer_while_connected(mock, registered, gateway, old_key_is_due, caplog, monkeypatch):
    """Vivo Control made the first ticket for the new key, so the old one has ended, but the gateway does not know it."""
    real, lost = mock._ticket, []

    def answer_lost(body):
        answer = real(body)
        if not lost and len(mock.working_keys() - {old}) == 1:
            from tools.mock_server import Problem
            lost.append(mock.clock())
            raise Problem(503, "unavailable")
        return answer
    old = gateway().signer().kid
    agent = old_key_is_due()
    monkeypatch.setattr(mock, "_ticket", answer_lost)
    wait_until(lambda: lost and len(mock.cable_requests) == 2, 5)
    agent.wait_for(CONNECTED, 5)
    assert "gateway_key_revoked" in caplog.text and "revoked_or_refused" not in caplog.text
    assert mock.working_keys() == {gateway().signer().kid} != {old}


def test_rotation_with_a_full_disk_while_connected(mock, registered, gateway, old_key_is_due, caplog, monkeypatch):
    """The new key works but cannot be noted as the one in use. The connection must come back with it all the same."""
    from edge_agent.errors import StateError
    from edge_agent.identity import Identity

    def full(*_a):
        raise StateError("No space left on device")
    old = gateway().signer().kid
    agent = old_key_is_due()
    monkeypatch.setattr(Identity, "activate_pending", full)
    wait_until(lambda: len(mock.cable_requests) == 2, 5)
    agent.wait_for(CONNECTED, 5)
    assert gateway().signer().kid == old and mock.working_keys() == {gateway().read().pending_key}
    assert "revoked_or_refused" not in caplog.text
    monkeypatch.undo()
    wait_until(lambda: gateway().signer().kid != old, 5)        # the disk has space again


def test_new_key_lost_while_connected(mock, registered, gateway, old_key_is_due, caplog, state_dir, monkeypatch):
    """The status says what to do while the old key still works."""
    from tools.mock_server import Problem
    real = mock._rotate

    def accepted_but_lost(body):
        real(body)                                              # the second time this is key_retiring
        (state_dir / f"key-{gateway().read().pending_key}.pem").unlink()
        raise Problem(503, "unavailable")
    monkeypatch.setattr(mock, "_rotate", accepted_but_lost)
    agent = old_key_is_due()
    wait_until(lambda: "Register this gateway again" in agent.status()["detail"], 5)
    assert "event=new_key_lost" in caplog.text
    assert agent.status()["state"] == CONNECTED and len(mock.cable_requests) == 1


def test_revoked_at_a_health_message(mock, registered, start, caplog):
    """The same answer as after a rotation, but there is no newer key: one quick try, then the slow ones."""
    agent = start(timing={"slow_initial": 600, "slow_max": 3600})
    agent.wait_for(CONNECTED)
    for key in mock.keys.values():
        key.revoked = True
    assert agent.wait_for(REVOKED)["detail"] == "key_revoked (HTTP 403)"
    assert "gateway_key_revoked" in caplog.text and "retry_in_s=600" in caplog.text
    time.sleep(1)
    assert [r[1] for r in mock.requests].count(403) == 1 and len(mock.cable_requests) == 1


@enroll_while_running
def test_registered_again_while_connected(mock, registered, start, gateway, caplog):
    """A new enrollment ends the old key too."""
    from edge_agent.__main__ import enroll
    agent = start(timing={"slow_initial": 600, "slow_max": 3600})
    agent.wait_for(CONNECTED)
    enroll(agent.cfg, True, lambda: mock.new_code(registered)[1])
    reports = mock.gateways[registered].health
    wait_until(lambda: len(mock.cable_requests) == 2, 5)
    seen = len(reports)
    wait_until(lambda: len(reports) > seen + 3, 5)
    assert mock.working_keys() == {gateway().signer().kid} and "revoked_or_refused" not in caplog.text


# ---- the waiting times -------------------------------------------------------------------------------------
def test_backoff():
    t = p.Timing()
    fast = Backoff(t.backoff_initial, t.backoff_max, t.jitter, lambda: 0)
    assert [fast.next() for _ in range(8)] == [1, 2, 4, 8, 16, 32, 60, 60]
    fast.reset()
    assert fast.next() == 1
    most = Backoff(t.backoff_initial, t.backoff_max, t.jitter, lambda: 1)
    assert [most.next() for _ in range(3)] == [1.2, 2.4, 4.8]
    slow = Backoff(t.slow_initial, t.slow_max, 0)
    assert [slow.next() for _ in range(5)] == [600, 1200, 2400, 3600, 3600]
    for _ in range(5000):
        fast.next()                                             # weeks offline: no overflow


def test_backoff_starts_again_only_after_a_stable_connection(mock, registered, start):
    agent = start(timing={"stable_after": 0.8})
    agent.wait_for(CONNECTED)
    agent.agent.fast.tries = 3
    mock.disconnect(registered, "x", reconnect=True)            # too early
    wait_until(lambda: agent.agent.fast.tries == 4)
    wait_until(lambda: len(mock.cable_requests) == 2)
    agent.wait_for(CONNECTED)
    time.sleep(1)
    mock.disconnect(registered, "x", reconnect=True)
    wait_until(lambda: agent.agent.fast.tries == 1)


# ---- the ticket stays secret, and only goes to the configured server -----------------------------------------
def test_no_ticket_and_no_signed_message_in_any_log(mock, registered, start, line, caplog, capfd, state_dir):
    caplog.set_level(1)
    for name in ("websockets", "websockets.client", "edge_agent"):
        logging.getLogger(name).setLevel(1)
    agent = start(line.url)
    agent.wait_for(CONNECTED)
    line.cut("silent")
    agent.wait_for(OFFLINE)
    line.repair()
    agent.wait_for(CONNECTED)
    line.cut("refused")
    agent.wait_for(OFFLINE)
    agent.stop()
    seen = caplog.text + "".join(capfd.readouterr()) + "".join(f.read_text() for f in state_dir.iterdir())
    assert "event=connected" in seen and len(mock.issued) >= 2
    assert not any(ticket in seen for ticket in mock.issued)
    assert "token=" not in seen and "eyJ" not in seen


@pytest.mark.parametrize("status, headers", [(302, True), (404, False), (500, False), (200, False)])
def test_errors_and_redirects_of_the_cable(status, headers):
    paths = []

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_GET(self):
            paths.append(self.path)
            self.send_response(status)
            if headers:
                self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(ConnectionLost, match=f"HTTP {status}") as e:
            Cable(f"http://127.0.0.1:{server.server_port}", "C").run("secret-ticket", threading.Event(), None, None, None)
        assert paths == ["/cable?token=secret-ticket"]          # the redirect was not followed
        assert "secret" not in str(e.value) and e.value.__suppress_context__
    finally:
        server.shutdown()
        server.server_close()


def test_untrusted_certificate_is_refused(tmp_path, registered, gateway, monkeypatch):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from tools.mock_server import MockBackend, spki
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - datetime.timedelta(1)).not_valid_after(now + datetime.timedelta(1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .sign(key, hashes.SHA256()))
    pem = serialization.Encoding.PEM
    (tmp_path / "c").write_bytes(cert.public_bytes(pem))
    (tmp_path / "k").write_bytes(key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    server = MockBackend(certificate=(str(tmp_path / "c"), str(tmp_path / "k"))).start()
    stop = threading.Event()
    connect = lambda ticket: Cable(server.url, server.channel).run(ticket, stop, stop.set, dict, dict)      # noqa: E731
    try:
        signer = gateway().signer()
        api = Api(server.url)
        with pytest.raises(Exception, match="certificate|CERTIFICATE|SSL"):
            api.ticket(signer, registered)
        with pytest.raises(ConnectionLost, match="SSL") as e:
            connect("secret-ticket")
        assert "secret" not in str(e.value) and server.cable_requests == []
        # the same server, now trusted: https and wss work
        monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "c"))
        from tools.mock_server import Gateway, Key
        server.gateways[registered] = Gateway()
        server.keys[signer.kid] = Key(spki(signer.public_pem)[1], registered)
        connect(Api(server.url).ticket(signer, registered))
        assert stop.is_set()
    finally:
        server.stop()
