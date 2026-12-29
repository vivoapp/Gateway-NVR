import json
import socket
import threading
import time

from edge_agent.agent import Agent
from edge_agent.protocol import Timing

FAST = dict(ping_interval=0.3, health_interval=0.2, backoff_initial=0.05, backoff_max=0.4, stable_after=1,
            slow_initial=0.6, slow_max=1.2, request_timeout=3, not_ready_retry=0.1, rotate_retry=0.2,
            rotate_refused_retry=30)
HEALTH = {"time": "2026-12-29T15:25:00Z", "cameras": {"cam01": {"online": True, "main_segment_age_s": 4}},
          "recorder": {"frigate_up": True}, "alerts": [], "disk": {"percent_used": 41.5}}


def wait_until(condition, seconds=15, what="the condition"):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if result := condition():
            return result
        time.sleep(0.01)
    raise AssertionError(f"{what} was not reached in {seconds} s")


class Running:
    """The agent in a thread."""

    def __init__(self, cfg, identity, health, **more):
        self.cfg = cfg
        self.halt = threading.Event()
        timing = Timing(**{**FAST, **more.pop("timing", {})})
        self.agent = Agent(cfg, identity, timing, fetch=health, **more)
        self.error = None
        self.thread = threading.Thread(target=self._run, daemon=True)
        self.thread.start()

    def _run(self):
        try:
            self.agent.run(self.halt)
        except BaseException as e:
            self.error = e

    def status(self):
        try:
            return json.loads((self.cfg.state_dir / "status.json").read_bytes())
        except (OSError, ValueError):
            return {"state": None, "detail": ""}

    def wait_for(self, state, seconds=15):
        return wait_until(lambda: self.error is None and (s := self.status())["state"] == state and s, seconds,
                          f"state {state!r}")

    def stop(self):
        self.halt.set()
        self.thread.join(10)
        assert not self.thread.is_alive()
        assert self.error is None, repr(self.error)


class Line:
    """The internet line between the agent and the server, which a test can cut.

    "silent": nothing gets through but no connection is closed, like a pulled cable. "refused": connections are
    closed and new ones are not accepted.
    """

    def __init__(self, port: int):
        self.target = port
        self.mode = "up"
        self.connections = 0
        self._socks: set = set()
        self._listen()
        self.port = self._server.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"

    def _listen(self, port=0):
        self._server = socket.socket()
        self._server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._server.bind(("127.0.0.1", port))
        self._server.listen(16)
        self._accepting = threading.Thread(target=self._accept, args=(self._server,), daemon=True)
        self._accepting.start()

    def _stop_listening(self):
        self._close(self._server)               # the shutdown in it ends a waiting accept(), which holds the port
        self._accepting.join(5)

    def _accept(self, server):
        while True:
            try:
                client, _ = server.accept()
            except OSError:
                return
            self.connections += 1
            backend = socket.create_connection(("127.0.0.1", self.target))
            self._socks |= {client, backend}
            for a, b in ((client, backend), (backend, client)):
                threading.Thread(target=self._pump, args=(a, b), daemon=True).start()

    def _pump(self, a, b):
        try:
            while data := a.recv(65536):
                if self.mode != "up":
                    return                      # lost on the way; the sockets stay open
                b.sendall(data)
        except OSError:
            pass
        if self.mode == "up":
            self._close(a, b)

    def _close(self, *socks):
        for s in socks:
            self._socks.discard(s)
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            s.close()

    def cut(self, mode):
        self.mode = mode
        if mode == "refused":
            self._stop_listening()
            self._close(*list(self._socks))

    def repair(self):
        self._close(*list(self._socks))
        was, self.mode = self.mode, "up"
        if was == "refused":
            self._listen(self.port)

    def close(self):
        self.mode = "closed"
        self._stop_listening()
        self._close(*list(self._socks))
