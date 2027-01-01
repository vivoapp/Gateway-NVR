"""One Action Cable connection: open it with a ticket, subscribe, send health reports, notice when it is dead.

The ticket is part of the address, so nothing here logs or passes on an address. The WebSocket library writes
the request line to its own log and puts the address into some errors: that log is switched off, and errors
are turned into our own words.
"""
from __future__ import annotations

import json
import logging
import time
from urllib.parse import quote, urlsplit

from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import reconnect

from . import protocol as p
from .api import reason
from .errors import ConnectionLost, Refused

log = logging.getLogger("edge_agent")

_silent = logging.Logger("edge_agent.websocket")            # not in the logger tree: no level or handler reaches it
_silent.addHandler(logging.NullHandler())
_silent.disabled = True


class _Connect(reconnect):
    def process_redirect(self, exc):
        return exc                              # a ticket goes to the configured server only


class Cable:
    def __init__(self, base_url: str, channel: str, timing: p.Timing = p.Timing(), monotonic=time.monotonic):
        parts = urlsplit(base_url)
        self._url = f"{'wss' if parts.scheme == 'https' else 'ws'}://{parts.netloc}{parts.path}{p.CABLE_PATH}"
        self._identifier = json.dumps({"channel": channel})
        self.channel = channel
        self.timing = timing
        self.monotonic = monotonic

    def run(self, ticket: str, stop, on_up, on_tick, health) -> None:
        """Stay connected until `stop` is set. Every other end is ConnectionLost or Refused.

        on_up()    once, when the channel is confirmed
        on_tick()  after every health report
        health()   the message to send, or None
        """
        log.info("event=connecting url=%s channel=%s", self._url, self.channel)         # without the ticket
        try:
            connection = _Connect(f"{self._url}?token={quote(ticket, safe='')}", subprotocols=[p.CABLE_SUBPROTOCOL],
                                  compression=None, proxy=None, open_timeout=self.timing.request_timeout,
                                  close_timeout=1, ping_interval=None, logger=_silent)
            ws = connection.__enter__()
        except InvalidStatus as e:
            raise ConnectionLost(f"the server answered HTTP {e.response.status_code}") from None
        except Exception as e:                  # whatever it is, its text may hold the address
            raise ConnectionLost(f"cannot connect: {reason(e)}") from None
        try:
            self._talk(ws, stop, on_up, on_tick, health)
        except ConnectionClosed:
            raise ConnectionLost("the connection was closed") from None
        finally:
            ws.close()

    def _talk(self, ws, stop, on_up, on_tick, health) -> None:
        patience = self.timing.ping_interval * self.timing.missed_pings
        last_ping = opened = self.monotonic()
        next_health = None                      # set once the channel is confirmed
        while not stop.is_set():
            now = self.monotonic()
            wake = min(last_ping + patience, now + 1.0, next_health if next_health is not None else now + 1.0)
            try:
                message = self._read(ws.recv(timeout=max(0.0, wake - now)))
            except TimeoutError:                # nothing is waiting to be read
                message = {}
                if self.monotonic() - last_ping >= patience:
                    raise ConnectionLost(f"no ping for {patience:g} s") from None
            kind = message.get("type")
            if kind in ("ping", "welcome"):
                last_ping = self.monotonic()
            if kind == "welcome":
                ws.send(json.dumps({"command": "subscribe", "identifier": self._identifier}))
            elif kind == "confirm_subscription" and next_health is None:
                on_up()
                next_health = self.monotonic()
            elif kind == "reject_subscription":
                raise ConnectionLost(f"the channel {self.channel} was refused")
            elif kind == "disconnect":
                why = str(message.get("reason"))[:60]
                # A key that has ended is not a refusal of this gateway: it may have a newer key. If it has none, the
                # next ticket request gets key_revoked, and that is tried slowly.
                if message.get("reconnect") is False and why != p.GATEWAY_KEY_REVOKED:
                    raise Refused(f"disconnected by Vivo Control: {why!r}")
                raise ConnectionLost(f"disconnected by Vivo Control: {why!r}")
            if next_health is None:
                if self.monotonic() - opened >= self.timing.request_timeout:
                    raise ConnectionLost("the channel was not confirmed in time")
            elif self.monotonic() >= next_health:
                next_health = self.monotonic() + self.timing.health_interval
                data = health()
                if data is not None:
                    ws.send(json.dumps({"command": "message", "identifier": self._identifier,
                                        "data": json.dumps(data)}))
                on_tick()

    @staticmethod
    def _read(text) -> dict:
        try:
            message = json.loads(text)
        except ValueError:
            return {}
        return message if isinstance(message, dict) else {}
