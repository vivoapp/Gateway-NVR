"""Which key is in use, and above all: when a new one may be made."""
import json
import logging
import os

import pytest

from edge_agent import identity as idn
from edge_agent.errors import (AlreadyEnrolled, IdentityUnreadable, KeyMissing, KeyUnavailable, StateError)
from edge_agent.keystore import FileKeyStore, SoftwareSigner

posix_only = pytest.mark.skipif(os.name != "posix", reason="Windows has no file owner and mode")


def key_files(state_dir):
    return sorted(p.name for p in state_dir.glob("key-*"))


def test_new_gateway(gateway, state_dir):
    assert gateway().status().state == idn.NOT_ENROLLED
    assert key_files(state_dir) == []                           # looking never makes a key
    key = gateway().prepare_key()
    assert gateway().status() == idn.Status(idn.PENDING, None, key.kid)
    with pytest.raises(KeyMissing):
        gateway().signer()                                      # not usable before it is confirmed
    gateway().activate_pending(key.kid, "test-gateway")
    assert gateway().status() == idn.Status(idn.ENROLLED, "test-gateway", key.kid)
    assert gateway().signer().public_pem == key.public_pem


def test_every_gateway_makes_its_own_key(tmp_path):
    assert FileKeyStore(tmp_path).create().kid != FileKeyStore(tmp_path).create().kid


def test_second_try_uses_the_same_unconfirmed_key(gateway, state_dir):
    assert gateway().prepare_key().kid == gateway().prepare_key().kid
    assert len(key_files(state_dir)) == 1


# ---- key missing: never a new key by itself ----------------------------------------------
def lose(path):
    path.unlink()


def damage(path):
    path.write_bytes(path.read_bytes()[:60])


def empty(path):
    path.write_bytes(b"")


def swap(path):
    path.write_bytes(SoftwareSigner.generate().private_pem())   # a good key, but another one


@pytest.mark.parametrize("harm", [lose, damage, empty, swap])
def test_missing_key_is_reported_and_not_replaced(gateway, state_dir, enrolled, harm, caplog):
    harm(state_dir / f"key-{enrolled}.pem")
    before = {p.name: p.read_bytes() for p in state_dir.iterdir()}
    for _ in range(3):                                          # also not after some restarts
        status = gateway().status()
        assert (status.state, status.gateway_id, status.kid) == (idn.KEY_MISSING, "test-gateway", enrolled)
        with pytest.raises(KeyMissing):
            gateway().signer()
        with pytest.raises(KeyMissing):
            gateway().prepare_key()
    assert {p.name: p.read_bytes() for p in state_dir.iterdir()} == before
    assert "event=key_missing" in caplog.text


def test_missing_unconfirmed_key_is_not_replaced(gateway, state_dir):
    lose(state_dir / f"key-{gateway().prepare_key().kid}.pem")
    assert gateway().status().state == idn.KEY_MISSING
    with pytest.raises(KeyMissing):
        gateway().prepare_key()
    assert key_files(state_dir) == []
    gateway().prepare_key(register_again=True)                  # a person decided
    assert gateway().status().state == idn.PENDING


def test_registering_again_after_a_lost_key(gateway, state_dir, enrolled):
    lose(state_dir / f"key-{enrolled}.pem")
    new = gateway().prepare_key(register_again=True)
    assert new.kid != enrolled
    assert gateway().status().state == idn.KEY_MISSING          # until Vivo Control confirms the new one
    gateway().activate_pending(new.kid, "test-gateway")
    assert gateway().status() == idn.Status(idn.ENROLLED, "test-gateway", new.kid)


# ---- a working identity is not given up by accident ------------------------------------
def test_enrolled_gateway_refuses_a_new_key(gateway, state_dir, enrolled):
    with pytest.raises(AlreadyEnrolled):
        gateway().prepare_key()
    assert key_files(state_dir) == [f"key-{enrolled}.pem"]


def test_old_key_stays_in_use_until_the_new_one_is_confirmed(gateway, state_dir, enrolled):
    new = gateway().prepare_key(register_again=True)
    assert gateway().signer().kid == enrolled
    assert gateway().prepare_key(register_again=True).kid == new.kid
    gateway().activate_pending(new.kid, "test-gateway")
    assert gateway().signer().kid == new.kid
    assert len(key_files(state_dir)) == 2                       # the old file is not deleted here


def test_only_the_waiting_key_can_be_confirmed(gateway, enrolled):
    with pytest.raises(StateError):
        gateway().activate_pending(enrolled, "test-gateway")
    gateway().prepare_key(register_again=True)
    with pytest.raises(StateError):
        gateway().activate_pending(enrolled, "test-gateway")
    assert gateway().signer().kid == enrolled


def test_unused_keys_are_deleted_and_named_ones_kept(gateway, state_dir, enrolled):
    FileKeyStore(state_dir).create()                            # for example from a power cut
    new = gateway().rotation_key()
    gateway().delete_unused_keys()
    assert FileKeyStore(state_dir).ids() == {enrolled, new.kid}


def test_no_rotation_without_the_key_in_use(gateway, state_dir, enrolled):
    lose(state_dir / f"key-{enrolled}.pem")
    with pytest.raises(KeyMissing):
        gateway().rotation_key()
    assert key_files(state_dir) == []


def test_new_registration_and_rotation_do_not_mix(gateway, enrolled):
    rotating = gateway().rotation_key()
    again = gateway().prepare_key(register_again=True)
    assert again.kid != rotating.kid                            # Vivo Control may know the rotation's key already
    with pytest.raises(StateError):
        gateway().rotation_key()


# ---- a damaged record is not a new gateway ------------------------------------------------
RECORD = {"version": 1, "gateway_id": "g", "active_key": "x", "pending_key": None, "pending_for": None, "active_since": 1}


@pytest.mark.parametrize("content", [
    b"", b"\x00" * 200, b"{", b"[]", b"\xff\xfe", b"{}", b'{"version": 1}',
    *(json.dumps({**RECORD, **wrong}).encode() for wrong in (
        {"active_key": None}, {"gateway_id": None}, {"gateway_id": 5}, {"active_since": None}, {"active_since": "1"},
        {"pending_key": "y"}, {"pending_for": "rotate"}, {"pending_key": "y", "pending_for": "other"},
        {"active_key": None, "gateway_id": None, "active_since": None},
        {"active_key": None, "gateway_id": None, "active_since": None, "pending_key": "y", "pending_for": "rotate"},
        {"extra": 1}))])
def test_damaged_record(gateway, state_dir, enrolled, content):
    gateway().path.write_bytes(content)
    assert gateway().status().state == idn.UNREADABLE
    with pytest.raises(IdentityUnreadable):
        gateway().prepare_key()
    assert key_files(state_dir) == [f"key-{enrolled}.pem"] and gateway().path.read_bytes() == content
    gateway().prepare_key(register_again=True)
    assert gateway().status().state == idn.PENDING


def test_record_of_a_newer_agent_is_never_overwritten(gateway, enrolled):
    """After a Mender rollback the older agent must leave the newer record alone."""
    path = gateway().path
    path.write_text(json.dumps({**json.loads(path.read_text()), "version": 2, "more": "x"}))
    before = path.read_bytes()
    for again in (False, True):
        with pytest.raises(StateError, match="newer agent"):
            gateway().prepare_key(register_again=again)
    assert path.read_bytes() == before


@pytest.mark.parametrize("kid", ["../../etc/passwd", "", "a" * 42, "a" * 42 + "/", None])
def test_a_key_id_cannot_leave_the_folder(state_dir, kid):
    with pytest.raises(KeyUnavailable):
        FileKeyStore(state_dir).path(kid)


# ---- the folder and the files -----------------------------------------------------------
def test_missing_folder_is_an_error_and_is_not_created(gateway, state_dir):
    state_dir.rmdir()
    for call in (gateway().status, gateway().prepare_key):
        with pytest.raises(StateError, match="does not exist"):
            call()
    assert not state_dir.exists()


@posix_only
def test_files_are_for_the_owner_only(gateway, state_dir, enrolled):
    old = os.umask(0)
    try:
        gateway().prepare_key(register_again=True)
    finally:
        os.umask(old)
    assert {p.stat().st_mode & 0o777 for p in state_dir.iterdir()} == {0o600}


@posix_only
def test_opened_key_file_is_closed_again_with_a_warning(gateway, state_dir, enrolled, caplog):
    path = state_dir / f"key-{enrolled}.pem"
    path.chmod(0o644)
    gateway().signer()
    assert path.stat().st_mode & 0o777 == 0o600
    assert "event=key_file_open_to_others" in caplog.text


@posix_only
def test_folder_open_to_others_is_refused(gateway, state_dir):
    state_dir.chmod(0o750)
    with pytest.raises(StateError, match="open to other users"):
        gateway().prepare_key()


@posix_only
def test_wrong_user_is_refused(gateway, state_dir, monkeypatch):
    monkeypatch.setattr(os, "geteuid", lambda: state_dir.stat().st_uid + 1)
    with pytest.raises(StateError, match="own user"):
        gateway().prepare_key()
    assert key_files(state_dir) == []


@posix_only
def test_key_file_of_another_user(gateway, state_dir, enrolled):
    """What a changed user id after an update looks like: the file is there but cannot be read."""
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    (state_dir / f"key-{enrolled}.pem").chmod(0)
    status = gateway().status()
    assert status.state == idn.KEY_MISSING and "Permission denied" in status.detail


def test_no_key_material_in_logs_or_text(gateway, state_dir, caplog):
    caplog.set_level(logging.DEBUG)
    key = gateway().prepare_key()
    gateway().activate_pending(key.kid, "test-gateway")
    body = (state_dir / f"key-{key.kid}.pem").read_text().splitlines()[1:-1]
    seen = caplog.text + repr(key) + str(vars(gateway())) + (state_dir / "identity.json").read_text()
    assert key.kid in caplog.text
    assert not any(line in seen for line in body)
