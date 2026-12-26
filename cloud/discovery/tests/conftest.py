import socket

import pytest

from fake_camera import PASSWORD_IN_FILE, USER, FakeCamera, Responder, probe_match
from onvif_discovery.credentials import Secrets
from onvif_discovery.scanner import Options, scan


def free_port(kind=socket.SOCK_STREAM) -> int:
    with socket.socket(socket.AF_INET, kind) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Lab:
    """Fake cameras on 127.0.0.x that share one ONVIF port, one video port and one discovery port."""

    def __init__(self):
        self.port, self.rtsp, self.udp = free_port(), free_port(), free_port(socket.SOCK_DGRAM)
        self._open = []

    def camera(self, host, answers_discovery=True, **kw) -> FakeCamera:
        cam = FakeCamera(host, self.port, self.rtsp, **kw)
        self._open.append(cam)
        if answers_discovery:
            self.responder(host, probe_match(host, self.port))
        return cam

    def responder(self, host, reply, **kw) -> Responder:
        r = Responder(host, self.udp, reply, **kw)
        self._open.append(r)
        return r

    def scan(self, *known, **kw) -> dict:
        """Scan with these addresses in the camera list; returns {address: camera}."""
        cams = [{"id": f"cam{i:02d}", "name": f"VIVO-CAM-{i:02d}", "host": h, "credentials": "TESTCAM"}
                for i, h in enumerate(known, 1)]
        kw = {"secrets": Secrets({"TESTCAM_USER": USER, "TESTCAM_PASSWORD": PASSWORD_IN_FILE}),
              "inventory": {"site": {"hwaccel": "preset-intel-qsv-h265"}, "cameras": cams}, "multicast": False,
              "port": self.port, "rtsp_port": self.rtsp, "discovery_port": self.udp, "discovery_seconds": 0.4,
              "timeout": 2.0, **kw}
        self.result = scan(Options(**kw))
        return {c["host"]: c for c in self.result["cameras"]}

    def close(self):
        for x in self._open:
            x.close()


@pytest.fixture
def lab():
    lab = Lab()
    yield lab
    lab.close()
