"""Who this gateway is: the record that says which key is in use, and the rules for making a new one.

`identity.json` is the only thing that decides. It holds the gateway id and up to two key ids:

  active_key    the key Vivo Control knows
  pending_key   a new key, from an enrollment or a rotation, that has not been confirmed yet

Changing from one key to the next is a single rename of this file, so a power cut leaves the old state or
the new state. The key file is always on the disk before the record names it.
"""
from __future__ import annotations

import json
import logging
import time
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from .errors import AlreadyEnrolled, IdentityUnreadable, KeyMissing, KeyUnavailable, StateError
from .keystore import KeyStore, Signer
from .state import check_state_dir, locked, write_atomic

log = logging.getLogger("edge_agent")

VERSION = 1
ENROLL, ROTATE = "enroll", "rotate"
NOT_ENROLLED, PENDING, ENROLLED, KEY_MISSING, UNREADABLE = (
    "not enrolled", "enrollment pending", "enrolled", "key missing", "identity unreadable")


@dataclass(frozen=True)
class Record:
    gateway_id: str | None = None
    active_key: str | None = None
    pending_key: str | None = None
    pending_for: str | None = None              # ENROLL or ROTATE
    active_since: int | None = None             # UTC seconds; the age decides about the next rotation

    def valid(self) -> bool:
        texts = (self.gateway_id, self.active_key, self.pending_key, self.pending_for)
        return (all(v is None or (isinstance(v, str) and v) for v in texts)
                and bool(self.active_key or self.pending_key)
                and (self.active_key is None) == (self.gateway_id is None) == (self.active_since is None)
                and (self.active_since is None or type(self.active_since) is int)
                and (self.pending_key is None) == (self.pending_for is None)
                and self.pending_for in (None, ENROLL, ROTATE)
                and not (self.pending_for == ROTATE and not self.active_key))


@dataclass(frozen=True)
class Status:
    state: str
    gateway_id: str | None = None
    kid: str | None = None
    detail: str = ""


class Identity:
    def __init__(self, state_dir: Path, keys: KeyStore, clock=time.time):
        self.clock = clock
        self.dir = Path(state_dir)
        self.path = self.dir / "identity.json"
        self.keys = keys

    # ---- the record -------------------------------------------------------------------
    def read(self) -> Record | None:
        """The record, or None on a gateway that never had one. A damaged record is an error, not None."""
        check_state_dir(self.dir)
        try:
            data = self.path.read_bytes()
        except FileNotFoundError:
            return None
        except OSError as e:
            raise StateError(f"cannot read {self.path}: {e.strerror}") from None
        damaged = IdentityUnreadable(f"{self.path} is damaged. Register this gateway again")
        try:
            raw = json.loads(data)
        except ValueError:
            raise damaged from None
        if not isinstance(raw, dict):
            raise damaged
        version = raw.pop("version", None)
        if isinstance(version, int) and version > VERSION:
            # After a rollback. StateError, not "damaged": registering again must not write over it.
            raise StateError(f"{self.path} was written by a newer agent (version {version}); "
                             f"this one reads version {VERSION}")
        if version != VERSION or set(raw) != set(asdict(Record())):
            raise damaged
        record = Record(**raw)
        if not record.valid():
            raise damaged
        return record

    def _write(self, record: Record) -> None:
        check_state_dir(self.dir, writing=True)
        write_atomic(self.path, (json.dumps({"version": VERSION, **asdict(record)}, indent=1) + "\n").encode())

    # ---- looking ----------------------------------------------------------------------
    def status(self) -> Status:
        """The state in one word for people and health reports. Changes nothing in the record."""
        try:
            record = self.read()
        except IdentityUnreadable as e:
            return Status(UNREADABLE, detail=str(e))
        if record is None:
            return Status(NOT_ENROLLED)
        kid = record.active_key or record.pending_key
        try:
            self.keys.load(kid)
        except KeyUnavailable as e:
            return Status(KEY_MISSING, record.gateway_id, kid, f"{e}. Register this gateway again")
        return Status(ENROLLED if record.active_key else PENDING, record.gateway_id, kid)

    def signer(self) -> Signer:
        """The key in use. Never makes one."""
        record = self.read()
        if record is None or not record.active_key:
            raise KeyMissing("this gateway is not enrolled")
        return self._load(record.active_key)

    def _load(self, kid: str) -> Signer:
        try:
            return self.keys.load(kid)
        except KeyUnavailable as e:
            log.error("event=key_missing kid=%s reason=%r", kid, str(e))
            raise KeyMissing(f"key missing: {e}. No new key was made. An admin has to register this gateway "
                             "again") from None

    # ---- changing ---------------------------------------------------------------------
    def _new_key(self, record: Record, purpose: str) -> Signer:
        signer = self.keys.create()             # on the disk before the record names it
        self._write(replace(record, pending_key=signer.kid, pending_for=purpose))
        return signer

    def prepare_key(self, register_again: bool = False) -> Signer:
        """The key to enroll with.

        A new key is made on a gateway without an identity record, or when a person asks for a new
        registration (`register_again`). A key that was made but never confirmed is used again. Until the
        new registration is confirmed, the record keeps the old key.
        """
        check_state_dir(self.dir, writing=True)
        with locked(self.dir):
            try:
                record = self.read()
            except IdentityUnreadable:
                if not register_again:
                    raise
                log.warning("event=identity_replaced reason=damaged_record")
                record = None
            if record is None:
                return self._new_key(Record(), ENROLL)
            if not register_again:
                if record.active_key:
                    self._load(record.active_key)
                    raise AlreadyEnrolled(f"this gateway is already enrolled as {record.gateway_id}")
                return self._load(record.pending_key)
            if record.pending_for == ENROLL:
                try:
                    return self.keys.load(record.pending_key)
                except KeyUnavailable:
                    pass                        # a person asked for a new registration: make a new key
            return self._new_key(record, ENROLL)

    def rotation_key(self) -> Signer:
        """The next key of an enrolled gateway: the one of a rotation that has begun, or a new one.

        A rotation needs the key in use. With that key missing this fails, and no key is made.
        """
        check_state_dir(self.dir, writing=True)
        with locked(self.dir):
            record = self.read()
            if record is None or not record.active_key:
                raise KeyMissing("this gateway is not enrolled")
            self._load(record.active_key)
            if record.pending_for == ENROLL:
                raise StateError("a new registration of this gateway has begun: no rotation now")
            if record.pending_key:
                try:
                    return self.keys.load(record.pending_key)
                except KeyUnavailable as e:
                    log.warning("event=rotation_key_lost kid=%s reason=%r", record.pending_key, str(e))
            return self._new_key(record, ROTATE)

    def activate_pending(self, kid: str, gateway_id: str) -> None:
        """Vivo Control confirmed this new key: from now on it is the key in use. The old file stays for now."""
        if not isinstance(gateway_id, str) or not gateway_id:
            raise ValueError("gateway_id must be a non-empty text")
        with locked(self.dir):
            record = self.read()
            if record is None or record.pending_key != kid:
                raise StateError("this key is not waiting to be confirmed")
            self._load(kid)
            self._write(Record(gateway_id=gateway_id, active_key=kid, active_since=int(self.clock())))
        log.info("event=key_active gateway_id=%s kid=%s", gateway_id, kid)

    def delete_unused_keys(self) -> None:
        """Delete every key the record does not name. Only after a ticket with the key in use has worked."""
        with locked(self.dir):
            record = self.read()
            if record is None or not record.active_key:
                return
            for kid in self.keys.ids() - {record.active_key, record.pending_key}:
                self.keys.delete(kid)
