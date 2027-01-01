"""The M21 acceptance list, with the agent as a real process: 5 internet cuts, 5 reboots, a refusal, an update
with a rollback, and no open port. The mock server stands in for Vivo Control."""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from helpers import FAST, Line, wait_until

HERE = Path(__file__).parent
CODE = HERE.parent


def listening_ports(pid: int) -> list[str]:
    """Every listening TCP or bound UDP socket of the process, from the kernel (Linux)."""
    inodes = set()
    for fd in Path(f"/proc/{pid}/fd").iterdir():
        try:
            inodes.add(os.readlink(fd))
        except FileNotFoundError:
            pass
    found = []
    for name, state in (("tcp", "0A"), ("tcp6", "0A"), ("udp", "07"), ("udp6", "07")):
        path = Path(f"/proc/{pid}/net/{name}")
        for row in (path.read_text().splitlines()[1:] if path.exists() else []):
            fields = row.split()
            if fields[3] == state and f"socket:[{fields[9]}]" in inodes:
                found.append(f"{name} {fields[1]}")
    return found


@pytest.fixture
def run(state_dir, mock, tmp_path):
    processes, logs = [], []

    def run(url=None, code=CODE, days=90):
        log = open(tmp_path / f"agent-{len(logs)}.log", "w+")
        logs.append(log)
        processes.append(subprocess.Popen(
            [sys.executable, "-B", str(HERE / "agent_child.py"), str(state_dir), url or mock.url, mock.channel,
             f"{mock.url}/fake-health", json.dumps(FAST), str(days)],
            stdout=log, stderr=log, env={**os.environ, "PYTHONPATH": str(code)}))
        return processes[-1]
    run.output = lambda: "".join(Path(log.name).read_text() for log in logs)
    yield run
    for process in processes:
        process.kill()
        process.wait()
    for log in logs:
        log.close()


def connected(mock, gateway_id, count):
    """The gateway is connected for the `count`th time at least, and its reports arrive."""
    def check():
        gateway = mock.gateways[gateway_id]
        return len(mock.issued) >= count and gateway.sockets and gateway.health
    wait_until(check, 30, f"connection {count}")
    reports = mock.gateways[gateway_id].health
    seen = len(reports)
    wait_until(lambda: len(reports) > seen, 30, "a new health report")


def test_five_internet_cuts_and_no_open_port(mock, registered, run):
    line = Line(mock.port)
    try:
        process = run(line.url)
        connected(mock, registered, 1)
        for i in range(5):
            tickets = len(mock.issued)
            line.cut("silent" if i % 2 else "refused")
            wait_until(lambda: run.output().count("event=connection_lost") == i + 1, 30, f"cut {i + 1} noticed")
            if sys.platform == "linux":
                assert listening_ports(process.pid) == []
            line.repair()
            connected(mock, registered, tickets + 1)
        assert process.poll() is None                           # the same process all the time
        if sys.platform == "linux":
            assert listening_ports(process.pid) == []
            # Windows has no socketpair: Python makes one from a short-lived loopback port. Linux does not.
            assert "BIND" not in run.output()
    finally:
        line.close()


def test_five_reboots(mock, registered, run, gateway):
    kid = gateway().signer().kid
    for i in range(5):
        process = run()
        connected(mock, registered, i + 1)
        process.kill()                                          # no chance to say goodbye
        process.wait()
        wait_until(lambda: not mock.gateways[registered].sockets)
    assert gateway().signer().kid == kid and len(set(mock.issued)) == 5


def test_reboots_during_rotation(mock, registered, run, gateway):
    """Every key is replaced as soon as it is made, and the process is killed again and again."""
    first = gateway().signer().kid
    for i in range(5):
        process = run(days=0)
        connected(mock, registered, i + 1)
        process.kill()
        process.wait()
    run()
    connected(mock, registered, len(mock.issued) + 1)
    assert gateway().signer().kid != first and mock.working_keys() == {gateway().signer().kid}


def test_clean_refusal(mock, registered, run, gateway):
    mock.set_revoked(registered)
    process = run()
    wait_until(lambda: "event=revoked_or_refused" in run.output(), 30)
    assert process.poll() is None and mock.cable_requests == [] and mock.issued == []
    assert "Traceback" not in run.output()
    assert gateway().signer()


def test_update_and_rollback(mock, registered, run, gateway, tmp_path):
    """Like Mender: two copies of the program (A and B), one data folder that belongs to neither."""
    for slot in "AB":
        shutil.copytree(CODE / "edge_agent", tmp_path / slot / "edge_agent", ignore=shutil.ignore_patterns("__pycache__"))
    first = gateway().signer().kid

    def once(slot, days=90, until=lambda: True):
        process = run(code=tmp_path / slot, days=days)
        connected(mock, registered, len(mock.issued) + 1)
        wait_until(until)
        process.kill()
        process.wait()
    once("A")
    once("B")                                                   # the update keeps the identity
    assert gateway().signer().kid == first
    once("B", days=0, until=lambda: gateway().signer().kid != first)            # the new version changes the key
    second = gateway().signer().kid
    assert second != first
    (tmp_path / "B" / "edge_agent" / "agent.py").write_text("raise SystemExit('broken update')")
    assert run(code=tmp_path / "B").wait(30) != 0
    once("A")                                                   # the rollback works with the new key
    assert gateway().signer() and mock.gateways[registered].enabled
    assert run.output().count("event=key_created") >= 1
