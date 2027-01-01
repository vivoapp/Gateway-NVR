"""The service: get a ticket, connect, stay connected, and come back after every kind of failure."""
from __future__ import annotations

import json
import logging
import random
import time
import urllib.request
from pathlib import Path

from . import identity as idn
from . import protocol as p
from .api import Api, reason
from .cable import Cable
from .config import Config
from .errors import (AgentError, ApiError, ConfigError, ConnectionLost, KeyChanged, KeyMissing, Refused, StateError,
                     Unreachable)
from .simple_token import SimpleToken
from .state import STATUS_FILE, write_atomic
from .tickets import REFUSED, Tickets

log = logging.getLogger("edge_agent")

CONNECTING, CONNECTED, OFFLINE, CLOCK_WRONG, KEY_UNKNOWN, REVOKED, STOPPED = (
    "connecting", "connected", "offline", "clock wrong", "key unknown", "revoked or refused", "stopped")


class Backoff:
    """Waiting times between tries: doubled every time, with a random share on top."""

    def __init__(self, first: float, most: float, jitter: float, random_=random.random):
        self.first, self.most, self.jitter, self.random = first, most, jitter, random_
        self.tries = 0

    def next(self) -> float:
        base = min(self.most, self.first * 2 ** min(self.tries, 30))
        self.tries += 1
        return base * (1 + self.jitter * self.random())

    def reset(self) -> None:
        self.tries = 0


def fetch_health(url: str, timeout: float = 5) -> dict:
    """The recorder's health JSON (M22), as it is."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=timeout) as answer:
        health = json.loads(answer.read(1024 * 1024))
    if not isinstance(health, dict):
        raise ValueError("not a JSON object")
    return health


class Agent:
    def __init__(self, cfg: Config, identity: idn.Identity, timing: p.Timing = p.Timing(),
                 clock=time.time, monotonic=time.monotonic, random_=random.random, fetch=fetch_health):
        if not cfg.channel:
            raise ConfigError("backend.channel is not set: use the name that the Rails side confirmed")
        self.cfg, self.timing = cfg, timing
        self.clock, self.monotonic, self.fetch = clock, monotonic, fetch
        if cfg.test_token_file:
            self.tickets = SimpleToken(cfg.test_token_file, cfg.test_token_gateway_id)
        else:
            self.tickets = Tickets(identity, Api(cfg.backend_url, clock, timing.request_timeout), cfg.rotation_days,
                                   timing, clock, monotonic)
        self.cable = Cable(cfg.backend_url, cfg.channel, timing, monotonic)
        self.fast = Backoff(timing.backoff_initial, timing.backoff_max, timing.jitter, random_)
        self.slow = Backoff(timing.slow_initial, timing.slow_max, 0, random_)
        self.refused = False                    # stays set until a connection works again
        self.up_since: float | None = None
        self.key = None                         # the key in use when this connection was opened
        self._health_ok = True
        self._status = {"state": "", "detail": ""}
        self._status_written = 0.0

    # ---- the local status ----------------------------------------------------------------
    def report(self, state: str, detail: str = "") -> None:
        """For `status` on this gateway. A file, so that the agent never has to open a port."""
        changed = (state, detail) != (self._status["state"], self._status["detail"])
        now = self.monotonic()
        if not changed and now - self._status_written < self.timing.health_interval:
            return
        if changed:
            self._status = {"state": state, "detail": detail, "since": int(self.clock())}
        self._status_written = now
        try:
            write_atomic(Path(self.cfg.state_dir) / STATUS_FILE,
                         json.dumps({**self._status, "updated": int(self.clock())}).encode(), durable=False)
        except StateError as e:
            log.warning("event=status_not_written reason=%r", str(e))

    def _wait(self, seconds: float, stop) -> None:
        end = self.monotonic() + seconds
        before = self.tickets.in_use()
        while (left := end - self.monotonic()) > 0 and not stop.wait(min(left, self.timing.health_interval)):
            self.report(self._status["state"], self._status["detail"])          # shows that the agent is alive
            if self.tickets.in_use() != before:         # registered again: do not sit out an hour of "revoked"
                log.info("event=identity_changed (trying again now)")
                self.refused = False
                self.slow.reset()
                self.fast.reset()
                return

    # ---- the health report -----------------------------------------------------------------
    def message(self, action: str, **fields) -> dict:
        """A message for any action of the channel."""
        return {p.ACTION: action, p.GATEWAY_ID: self.tickets.own_id(), **fields}

    def _health_message(self) -> dict | None:
        try:
            health = self.fetch(self.cfg.health_url)
        except Exception as e:                  # the recorder's health service is not our problem to die from
            if self._health_ok:
                log.warning("event=health_unavailable reason=%r (no health report until it is back)", reason(e))
            self._health_ok = False
            return None
        if not self._health_ok:
            log.info("event=health_available")
        self._health_ok = True
        return self.message(self.cfg.health_action, health=health)

    # ---- the main loop ---------------------------------------------------------------------
    def _up(self) -> None:
        self.up_since = self.monotonic()
        self.refused = False
        self.slow.reset()
        self.report(CONNECTED, self.tickets.problem)
        log.info("event=connected channel=%s", self.cfg.channel)

    def _tick(self) -> None:
        self.tickets.rotate_if_due()
        self.report(CONNECTED, self.tickets.problem)
        if self.tickets.in_use() not in (None, self.key):       # by a rotation, or a new enrollment in another process
            raise KeyChanged("the key has changed")             # the old key's connection ends at its next health report

    def _not_ready(self) -> str | None:
        status = self.tickets.status()
        if status.state == idn.ENROLLED:
            return None
        if self._status["state"] != status.state:
            log.error("event=not_ready state=%r detail=%r", status.state, status.detail)
        self.report(status.state, status.detail)
        return status.state

    def _down(self) -> bool:
        """There is no connection any more. Was there one?"""
        was_up = self.up_since is not None
        if was_up and self.monotonic() - self.up_since >= self.timing.stable_after:
            self.fast.reset()
        self.up_since = None
        return was_up

    def _failed(self, e: AgentError) -> float:
        """Log and report why there is no connection. Returns how long to wait."""
        was_up = self._down()
        if isinstance(e, Refused) or (isinstance(e, ApiError) and e.code in REFUSED):
            self.refused = True
        unknown = isinstance(e, ApiError) and e.code == p.UNKNOWN_KEY
        if self.refused and not unknown:        # also when a later slow check fails for another reason
            wait = self.slow.next()
            log.error("event=revoked_or_refused reason=%r retry_in_s=%.0f (the key is kept)", e.full, wait)
            self.report(REVOKED, str(e))
            return wait
        wait = (self.slow if self.refused else self.fast).next()
        if unknown:                             # not revoked: Vivo Control has no such key. Only a person can solve it
            log.error("event=key_unknown reason=%r retry_in_s=%.1f (the key is kept; register this gateway again)",
                      e.full, wait)
            self.report(KEY_UNKNOWN, "Vivo Control does not know this key. Register this gateway again")
            return wait
        if isinstance(e, ApiError) and e.code == p.CLOCK_SKEW:
            off = "unknown" if e.server_time is None else f"{self.clock() - e.server_time:+.0f} s"
            log.error("event=clock_wrong difference=%r retry_in_s=%.1f (this clock compared with Vivo Control; "
                      "the agent does not change the clock)", off, wait)
            self.report(CLOCK_WRONG, f"difference to Vivo Control: {off}")
            return wait
        log.warning("event=%s reason=%r retry_in_s=%.1f", "connection_lost" if was_up else "not_connected",
                    e.full, wait)
        self.report(OFFLINE, str(e))
        return wait

    def run(self, stop) -> None:
        log.info("event=running backend=%s state_dir=%s", self.cfg.backend_url, self.cfg.state_dir)
        if self.cfg.test_token_file:
            log.warning("event=test_token_in_use gateway_id=%s (TEST ONLY: no key, no tickets, no rotation)",
                        self.cfg.test_token_gateway_id)
        while not stop.is_set():
            if self._not_ready():
                self._wait(self.timing.not_ready_retry, stop)
                continue
            if not self.refused and self._status["state"] not in (OFFLINE, CLOCK_WRONG, KEY_UNKNOWN):
                self.report(CONNECTING)
            try:
                ticket = self.tickets.get()
                self.key = self.tickets.in_use()
                self.cable.run(ticket, stop, self._up, self._tick, self._health_message)
            except KeyMissing:
                continue                        # seen again, and reported, at the top
            except KeyChanged:
                self._down()
                log.info("event=key_changed (connecting again with the new key)")
            except (ApiError, Unreachable, ConnectionLost, Refused) as e:
                self._wait(self._failed(e), stop)
        self.report(STOPPED)
        log.info("event=stopped")
