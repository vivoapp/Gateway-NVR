"""Which key gets the next ticket, and the change to a new key (rotation).

The order of a rotation, so that a power cut at any point leaves a key that works:

  1. make the new key and note it in the record as pending; the old key stays in use
  2. tell Vivo Control about it, signed with both keys
  3. get a ticket with the new key
  4. make the new key the one in use
  5. delete the old key

After a restart between 1 and 4 nobody knows whether step 2 arrived. So the new key is tried first: if it
gets a ticket, go on with step 4; if Vivo Control does not know it, do step 2 again with the same key.

On the side of Vivo Control, the old key is "retiring" from step 2 until step 3, or for 24 hours at most. It still
gets tickets, but cannot begin another rotation. So a new key that is lost after step 2 cannot be replaced from here:
this gateway needs a new enrollment code within those 24 hours.
"""
from __future__ import annotations

import logging
import time

from . import protocol as p
from .api import Api
from .errors import AgentError, ApiError, IdentityUnreadable, StateError, Unreachable
from .identity import ROTATE, Identity, Status
from .keystore import Signer

log = logging.getLogger("edge_agent")

REFUSED = {p.KEY_REVOKED, p.KEY_RETIRING, p.GATEWAY_DISABLED}


class Tickets:
    def __init__(self, identity: Identity, api: Api, rotation_days: float, timing: p.Timing = p.Timing(),
                 clock=time.time, monotonic=time.monotonic):
        self.identity = identity
        self.api = api
        self.rotation_seconds = rotation_days * 86400
        self.timing = timing
        self.clock = clock
        self.monotonic = monotonic
        self._rotate_not_before = 0.0
        self.problem = ""                       # for the status: what a person has to do although the connection works

    def get(self) -> str:
        """A new ticket for the next connection."""
        record = self.identity.read()
        if record is not None and record.pending_for == ROTATE:
            ticket = self._change_key(record.gateway_id, begun_before=True)
            if ticket:
                return ticket
        else:
            self.problem = ""                   # for example registered again after a new key was lost
        signer = self.identity.signer()         # raises when there is no key; never makes one
        ticket = self.api.ticket(signer, self.identity.read().gateway_id)
        self._delete_old_keys()
        return ticket

    def status(self) -> Status:
        return self.identity.status()

    def in_use(self) -> str | None:
        """The id of the key in use. Changes when the gateway is registered again."""
        try:
            record = self.identity.read()
        except IdentityUnreadable:
            return None
        return record.active_key if record else None

    def own_id(self) -> str:
        return self.identity.read().gateway_id

    def rotate_if_due(self) -> None:
        """Called while the connection is up. After a change of the key the agent has to connect again: the ticket
        with the new key ends the old one."""
        if self.monotonic() < self._rotate_not_before:
            return
        record = self.identity.read()
        if record is None or not record.active_key or record.pending_for not in (None, ROTATE):
            return
        begun = record.pending_for == ROTATE
        if not begun and self.clock() - record.active_since < self.rotation_seconds:
            return
        if not begun:
            log.info("event=rotation_started old_kid=%s", record.active_key)
        try:
            self._change_key(record.gateway_id, begun_before=begun)
        except (ApiError, Unreachable, StateError) as e:
            self._later(self.timing.rotate_retry, e)

    def _later(self, seconds: float, e: AgentError) -> None:
        self._rotate_not_before = self.monotonic() + seconds
        log.warning("event=rotation_postponed retry_in_s=%.0f reason=%r (the old key stays in use)", seconds, str(e))

    def _change_key(self, gateway_id: str, begun_before: bool) -> str | None:
        """Steps 1 to 5. Returns the ticket, or None when the old key has to be used for now."""
        new = self.identity.rotation_key()
        if begun_before:
            try:
                return self._finish(new, gateway_id)
            except ApiError as e:
                if e.code != p.UNKNOWN_KEY:
                    raise
            if self.monotonic() < self._rotate_not_before:
                return None
        try:
            self.api.rotate(self.identity.signer(), new, gateway_id)
        except Unreachable as e:
            self._later(self.timing.rotate_retry, e)
            return None
        except ApiError as e:
            if e.code in REFUSED - {p.KEY_RETIRING}:
                raise
            if e.code == p.KEY_RETIRING and not self.problem:   # Vivo Control has a new key that is not on this disk
                self.problem = ("the new key of a rotation is lost and the old one ends within 24 hours. "
                                "Register this gateway again")
                log.error("event=new_key_lost detail=%r", self.problem)
            self._later(self.timing.rotate_refused_retry, e)
            return None
        return self._finish(new, gateway_id)

    def _finish(self, new: Signer, gateway_id: str) -> str:
        ticket = self.api.ticket(new, gateway_id)
        self.problem = ""
        try:
            self.identity.activate_pending(new.kid, gateway_id)
        except StateError as e:
            # For example a full disk. The ticket is good, and the new key is tried first next time too.
            self._later(self.timing.rotate_retry, e)
            return ticket
        self._delete_old_keys()
        log.info("event=rotation_done kid=%s", new.kid)
        return ticket

    def _delete_old_keys(self) -> None:
        try:
            self.identity.delete_unused_keys()
        except StateError as e:
            log.warning("event=old_key_not_deleted reason=%r", str(e))     # tried again after the next ticket
