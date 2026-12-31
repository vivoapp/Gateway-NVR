"""A fake ONVIF camera on a 127.0.0.x address: HTTP service, WS-Discovery answer and an open "video port".

It checks logins the way a camera does (digest, and a timestamp close to the camera's own clock) and
remembers every request, so the tests can prove what was and was not sent.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

USER, PASSWORD = "tester", "p@ss/w&rd-Test1"      # made up for these tests; special characters on purpose
PASSWORD_IN_FILE = "p%40ss%2Fw%26rd-Test1"         # URL-encoded, as the M3 secrets file wants it

# Two streams like the test cameras': the older service says H264 for the main stream, Media2 the real H265.
STREAMS = [
    dict(token="0001", path="/media/live/1/1", codec="H265", old_codec="H264", w=2560, h=1440, fps=15, kbps=2048, gop=60),
    dict(token="0002", path="/media/live/1/2", codec="H264", old_codec="H264", w=640, h=360, fps=15, kbps=512, gop=15),
]


def envelope(body: str) -> bytes:
    return ('<?xml version="1.0"?><e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope" '
            'xmlns:tt="http://www.onvif.org/ver10/schema" xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
            'xmlns:m="urn:media" xmlns:ter="http://www.onvif.org/ver10/error">'
            f"<e:Body>{body}</e:Body></e:Envelope>").encode()


def fault(code: str, reason: str) -> bytes:
    return envelope(f"<e:Fault><e:Code><e:Value>e:Sender</e:Value><e:Subcode><e:Value>{code}</e:Value></e:Subcode>"
                    f"</e:Code><e:Reason><e:Text>{reason}</e:Text></e:Reason></e:Fault>")


class FakeCamera:
    """onvif: "on", "off" (nothing on the port) or "web" (only a web page answers).
    media2: "listed", "hidden" (works but is not in GetServices), "config-only" (no profiles) or "none"."""

    def __init__(self, host, port, rtsp_port, *, onvif="on", media2="listed", rtsp=True, clock_offset=0, streams=None,
                 password=PASSWORD, serial="SN-1", maker="A_ONVIF_CAMERA", model="N501", audio="G711", replies=None,
                 xaddr_host=None, uri=None):
        self.host, self.port, self.media2, self.password = host, port, media2, password
        self.clock_offset, self.serial, self.maker, self.model = clock_offset, serial, maker, model
        self.streams = STREAMS if streams is None else streams
        self.audio, self.replies, self.uri = audio, replies or {}, uri
        self.xaddr_host, self.rtsp_port = xaddr_host or host, rtsp_port
        self.requests: list[tuple[str, str]] = []            # (operation, whole request)
        self._close = []
        if onvif != "off":
            self._serve_http(web_only=onvif == "web")
        if rtsp:
            s = socket.create_server((host, rtsp_port))
            self._close.append(s.close)

    def close(self):
        for close in self._close:
            close()

    @property
    def logins(self) -> int:
        return sum("UsernameToken" in body for _, body in self.requests)

    def _serve_http(self, web_only):
        cam = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"])).decode()
                m = re.search(r"<s:Body><(\w+)", body)
                cam.requests.append((m[1], body))
                status, reply = (404, b"<html>not here</html>") if web_only else cam.answer(self.path, m[1], body)
                self.send_response(status)
                self.send_header("Content-Length", str(len(reply)))
                if status == 302:
                    self.send_header("Location", "http://127.0.0.1:9/elsewhere")
                self.end_headers()
                self.wfile.write(reply)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer((self.host, self.port), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self._close += [server.shutdown, server.server_close]

    def _login_ok(self, body) -> bool:
        def value(tag):
            m = re.search(rf"<{tag}(?:\s[^>]*)?>([^<]*)<", body)
            return m[1] if m else ""
        digest = hashlib.sha1(base64.b64decode(value("Nonce")) + value("Created").encode() + self.password.encode())
        try:
            created = dt.datetime.strptime(value("Created"), "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        except ValueError:
            return False
        ours = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=self.clock_offset)
        return (value("Username") == USER and value("Password") == base64.b64encode(digest.digest()).decode()
                and abs((created - ours).total_seconds()) < 30)

    def answer(self, path, op, body) -> tuple[int, bytes]:
        if op in self.replies:
            return self.replies[op]
        if op == "GetSystemDateAndTime":
            t = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=self.clock_offset)
            return 200, envelope(
                "<tds:GetSystemDateAndTimeResponse><tds:SystemDateAndTime><tt:UTCDateTime>"
                f"<tt:Time><tt:Hour>{t.hour}</tt:Hour><tt:Minute>{t.minute}</tt:Minute><tt:Second>{t.second}</tt:Second></tt:Time>"
                f"<tt:Date><tt:Year>{t.year}</tt:Year><tt:Month>{t.month}</tt:Month><tt:Day>{t.day}</tt:Day></tt:Date>"
                "</tt:UTCDateTime></tds:SystemDateAndTime></tds:GetSystemDateAndTimeResponse>")
        if not self._login_ok(body):
            return 400, fault("ter:NotAuthorized", "Sender not Authorized")
        is_media2 = path == "/onvif/media2_service"
        if is_media2 and (self.media2 == "none" or (self.media2 == "config-only" and op == "GetProfiles")):
            return 400, fault("ter:ActionNotSupported", "Optional Action Not Implemented")
        if op == "GetDeviceInformation":
            return 200, envelope(f"<r><Manufacturer>{self.maker}</Manufacturer><Model>{self.model}</Model>"
                                 f"<FirmwareVersion>V1.0.4.12-build:20260203164758</FirmwareVersion>"
                                 f"<SerialNumber>{self.serial}</SerialNumber></r>")
        if op == "GetServices":
            base = f"http://{self.xaddr_host}:{self.port}/onvif"
            listed = [("http://www.onvif.org/ver10/media/wsdl", f"{base}/media_service")]
            if self.media2 == "listed":
                listed.append(("http://www.onvif.org/ver20/media/wsdl", f"{base}/media2_service"))
            return 200, envelope("<r>" + "".join(
                f"<Service><Namespace>{n}</Namespace><XAddr>{x}</XAddr></Service>" for n, x in listed) + "</r>")
        if op == "GetProfiles":
            return 200, envelope("<r>" + "".join(self._profile(s, is_media2) for s in self.streams) + "</r>")
        if op == "GetVideoEncoderConfigurations":
            return 200, envelope("<r>" + "".join(self._encoder("m:Configurations", s) for s in self.streams) + "</r>")
        if op == "GetStreamUri":
            token = re.search(r"<ProfileToken>(\w+)<", body)[1]
            s = next(s for s in self.streams if s["token"] == token)
            return 200, envelope(f"<r><Uri>{self.uri or f'rtsp://{self.host}:554' + s['path']}</Uri></r>")
        return 400, fault("ter:ActionNotSupported", "Optional Action Not Implemented")

    @staticmethod
    def _encoder(tag, s) -> str:
        return (f'<{tag} token="e{s["token"]}" GovLength="{s["gop"]}" Profile="Main"><tt:Encoding>{s["codec"]}</tt:Encoding>'
                f"<tt:Resolution><tt:Width>{s['w']}</tt:Width><tt:Height>{s['h']}</tt:Height></tt:Resolution>"
                f"<tt:RateControl><tt:FrameRateLimit>{s['fps']}</tt:FrameRateLimit><tt:BitrateLimit>{s['kbps']}</tt:BitrateLimit>"
                f"</tt:RateControl></{tag}>")

    def _profile(self, s, is_media2) -> str:
        audio = f"<tt:Encoding>{self.audio}</tt:Encoding><tt:SampleRate>8</tt:SampleRate>"
        source = f"<tt:SourceToken>{s.get('source', 'v0')}</tt:SourceToken>"
        head = f'<m:Profiles token="{s["token"]}"><m:Name>p{s["token"]}</m:Name>'
        if is_media2:
            return (f"{head}<m:Configurations><m:VideoSource>{source}</m:VideoSource>{self._encoder('m:VideoEncoder', s)}"
                    + (f"<m:AudioEncoder>{audio}</m:AudioEncoder>" if self.audio else "") + "</m:Configurations></m:Profiles>")
        return (f"{head}<tt:VideoSourceConfiguration>{source}</tt:VideoSourceConfiguration>"
                f'<tt:VideoEncoderConfiguration token="e{s["token"]}"><tt:Encoding>{s["old_codec"]}</tt:Encoding>'
                f"<tt:Resolution><tt:Width>{s['w']}</tt:Width><tt:Height>{s['h']}</tt:Height></tt:Resolution>"
                f"<tt:RateControl><tt:FrameRateLimit>25</tt:FrameRateLimit><tt:BitrateLimit>6000</tt:BitrateLimit></tt:RateControl>"
                "<tt:H264><tt:GovLength>100</tt:GovLength><tt:H264Profile>Main</tt:H264Profile></tt:H264>"
                "</tt:VideoEncoderConfiguration>"
                + (f"<tt:AudioEncoderConfiguration>{audio}</tt:AudioEncoderConfiguration>" if self.audio else "")
                + "</m:Profiles>")


def probe_match(host, port, types="dn:NetworkVideoTransmitter", xaddrs=None, scopes=None) -> bytes:
    scopes = scopes if scopes is not None else "onvif://www.onvif.org/name/Front%20Gate onvif://www.onvif.org/hardware/N501"
    return envelope(f"<ProbeMatches><ProbeMatch><Types>{types}</Types><Scopes>{scopes}</Scopes>"
                    f"<XAddrs>{xaddrs or f'http://{host}:{port}/onvif/device_service'}</XAddrs></ProbeMatch></ProbeMatches>")


class Responder:
    """Answers WS-Discovery questions on one address."""

    def __init__(self, host, udp_port, reply: bytes, ignore_first=0):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((host, udp_port))
        self.questions = []
        self.reply, self.ignore = reply, ignore_first
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        while True:
            try:
                data, sender = self.sock.recvfrom(65535)
                self.questions.append(data)
                if len(self.questions) > self.ignore:
                    self.sock.sendto(self.reply, sender)
            except OSError:
                return

    def close(self):
        self.sock.close()
