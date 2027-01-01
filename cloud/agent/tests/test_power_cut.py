"""Power is cut before every single line of the code that changes the key or the record. After the restart
there must always be a clear state, and never an enrolled gateway without its key.

This proves the order of the steps. That a real disk keeps what was flushed is checked on the gateway.
"""
import os
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from edge_agent import identity as idn
from edge_agent import state
from edge_agent.api import Api
from edge_agent.identity import Identity
from edge_agent.keystore import FileKeyStore
from edge_agent.tickets import Tickets

HERE = Path(__file__).parent


def cut(folder, step, line, *more):
    return subprocess.run([sys.executable, str(HERE / "power_cut_child.py"), str(folder), step, str(line), *more],
                          capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(HERE.parent)})


def open_gateway(folder):
    return Identity(folder, FileKeyStore(folder))


@pytest.mark.parametrize("step", ["first", "again", "activate"])
def test_cut_before_every_line(tmp_path, step):
    start = tmp_path / "start"
    start.mkdir(mode=0o700)
    old = None
    if step != "first":
        old = open_gateway(start).prepare_key().kid
    if step == "again":
        open_gateway(start).activate_pending(old, "test-gateway")

    def one(line):
        folder = tmp_path / f"cut-{line}"
        shutil.copytree(start, folder)
        done = cut(folder, step, line)
        assert done.returncode == 9, done.stderr
        gateway = open_gateway(folder)
        status = gateway.status()
        if step == "first":
            assert status.state in (idn.NOT_ENROLLED, idn.PENDING)
            gateway.prepare_key()                               # simply goes on after the restart
            assert gateway.status().state == idn.PENDING
        elif step == "again":
            assert (status.state, status.kid) == (idn.ENROLLED, old) and gateway.signer().kid == old
            gateway.prepare_key(register_again=True)
        else:
            assert status.state in (idn.PENDING, idn.ENROLLED) and status.kid == old
            if status.state == idn.PENDING:
                gateway.activate_pending(old, "test-gateway")
            assert gateway.signer().kid == old
        assert step == "activate" or not list(folder.glob("key-*.tmp"))
        return status.state

    full = tmp_path / "full"
    shutil.copytree(start, full)
    done = cut(full, step, 0)
    assert done.returncode == 0, done.stderr
    lines = int(done.stdout)
    assert lines > 20
    with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        states = set(pool.map(one, range(1, lines + 1)))
    if step != "again":
        assert len(states) == 2                                 # cuts before and after the change were both hit


def test_rotation_cut_before_every_line(tmp_path, mock):
    """The whole rotation against the mock server. After every cut the gateway must get a ticket again, and a
    second rotation must work too."""
    def enrolled(name):
        folder = tmp_path / name
        folder.mkdir(mode=0o700)
        gateway_id, code = mock.new_code(name)
        gateway = open_gateway(folder)
        key = gateway.prepare_key()
        assert Api(mock.url).enroll(gateway_id, code, key.public_pem) == key.kid
        gateway.activate_pending(key.kid, gateway_id)
        return folder, key.kid

    def one(line):
        folder, old = enrolled(f"cut-{line}")
        done = cut(folder, "rotate", line, mock.url)
        assert done.returncode == 9, done.stderr
        gateway = open_gateway(folder)                          # the restart
        assert gateway.status().state == idn.ENROLLED
        seen = gateway.status().kid != old, gateway.read().pending_key is not None, len(FileKeyStore(folder).ids())
        assert Tickets(gateway, Api(mock.url), rotation_days=90).get() in mock.tickets
        Tickets(gateway, Api(mock.url), rotation_days=0).rotate_if_due()
        ticket = Tickets(open_gateway(folder), Api(mock.url), rotation_days=90).get()
        assert mock.tickets[ticket][0] == f"cut-{line}"
        record = gateway.read()
        assert record.pending_key is None and FileKeyStore(folder).ids() == {record.active_key}
        assert [k for k in mock.working_keys() if mock.keys[k].gateway_id == f"cut-{line}"] == [record.active_key]
        return seen

    folder, old = enrolled("full")
    done = cut(folder, "rotate", 0, mock.url)
    assert done.returncode == 0, done.stderr
    assert open_gateway(folder).signer().kid != old
    with ThreadPoolExecutor(min(8, os.cpu_count() or 1)) as pool:
        states = set(pool.map(one, range(1, int(done.stdout) + 1)))
    # (new key in use, rotation noted, key files): every stage of the rotation was cut at least once
    assert states >= {(False, False, 1), (False, False, 2), (False, True, 2), (True, False, 2), (True, False, 1)}


def test_data_is_flushed_before_the_rename(tmp_path, monkeypatch):
    calls = []
    for name in ("fsync", "replace"):
        real = getattr(os, name)
        monkeypatch.setattr(os, name, lambda *a, _n=name, _r=real: (calls.append(_n), _r(*a))[1])
    state.write_atomic(tmp_path / "f", b"x")
    assert calls == ["fsync", "replace"] + (["fsync"] if state.POSIX else [])      # the last one: the folder


def test_failed_write_keeps_the_old_content(tmp_path, monkeypatch):
    path = tmp_path / "f"
    state.write_atomic(path, b"old")

    def full_disk(_fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "fsync", full_disk)
    with pytest.raises(state.StateError, match="No space left"):
        state.write_atomic(path, b"new")
    assert path.read_bytes() == b"old"
