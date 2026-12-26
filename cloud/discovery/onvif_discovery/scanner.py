"""One scan: who is on the network, what each camera says, and a reason for every camera that is missing.

Rules:
- Read only. No RTSP session is opened either; the video port is only checked for being open.
- A login goes only to cameras from cameras.yaml or addresses given with --hosts, once per scan. An unknown
  device that answers discovery is listed without sending it a login.
- Nothing fails silently: every expected address ends up in the result with a status and, if needed, a reason.
"""
from __future__ import annotations

import ipaddress
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from . import streams, wsdiscovery
from .client import DEVICE_PATH, Client, OnvifAuthError, OnvifError, OnvifFault, clean
from .credentials import Secrets

FOUND = "discovered"
NO_LOGIN = "discovered, not read"        # it is there, but we have no login for it
REFUSED = "login refused"
INCOMPLETE = "discovered, incomplete"    # read, but no main + sub pair or another error
MISSING = "not discovered"


@dataclass
class Options:
    inventory: dict = field(default_factory=lambda: {"site": {}, "cameras": []})
    secrets: Secrets = field(default_factory=Secrets)
    hosts: list[str] = field(default_factory=list)       # extra addresses to read
    credentials: str = ""                                # login name for `hosts`
    subnet: str = ""                                     # look at every address of this network
    multicast: bool = True
    interface: str = ""
    login: bool = True
    port: int = 80
    rtsp_port: int = 554
    timeout: float = 8.0
    discovery_seconds: float = 4.0
    discovery_port: int = wsdiscovery.PORT


def port_open(host: str, port: int, timeout: float = 1.5) -> bool:
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def scan(o: Options) -> dict:
    known = {str(c["host"]): c for c in o.inventory["cameras"]}
    expected = list(dict.fromkeys([*known, *o.hosts]))
    sweep = [str(a) for a in ipaddress.ip_network(o.subnet).hosts()] if o.subnet else []
    replies = wsdiscovery.discover(list(dict.fromkeys(expected + sweep)), o.multicast, o.interface,
                                   o.discovery_seconds, o.discovery_port)
    # An address of the subnet that did not answer is worth a line only if it looks like a camera (open video port).
    quiet = [h for h in sweep if h not in replies and h not in expected]
    with ThreadPoolExecutor(64) as pool:
        video = [h for h, is_open in zip(quiet, pool.map(lambda h: port_open(h, o.rtsp_port), quiet)) if is_open]
    hosts = sorted(dict.fromkeys([*expected, *replies, *video]), key=lambda h: (_ip_key(h), h))
    with ThreadPoolExecutor(8) as pool:
        cameras = list(pool.map(lambda h: _safe_look(o, h, known.get(h), replies.get(h)), hosts))
    _name_new_cameras(cameras, o.inventory["cameras"])
    for cam in cameras:
        cam["entry"] = make_entry(cam, o.inventory["site"]) if cam["status"] == FOUND else None
    return {"cameras": cameras, "multicast": o.multicast, "subnet": o.subnet}


def _ip_key(host: str) -> int:
    try:
        return int(ipaddress.IPv4Address(host))
    except ValueError:
        return 2 ** 32              # host names last


def _safe_look(o: Options, host: str, known: dict | None, reply: dict | None) -> dict:
    cam = {"host": host, "id": str(known["id"]) if known else "", "name": str(known.get("name", "")) if known else "",
           "known": known is not None, "credentials": "", "status": MISSING, "reason": "",
           "answered_discovery": reply is not None, "manufacturer": "", "model": "", "firmware": "", "serial": "",
           "clock_offset_s": None, "profiles": [], "main": None, "sub": None, "problems": []}
    try:
        _look(o, cam, known, reply)
    except OnvifAuthError as e:
        cam.update(status=REFUSED, reason=f"the camera refused the login {cam['credentials']} ({e})")
    except OnvifError as e:
        cam.update(status=INCOMPLETE, reason=f"ONVIF error: {e}")
    except Exception as e:          # one strange camera must not stop the scan or vanish from the result
        cam.update(status=INCOMPLETE, reason=f"unexpected answer ({type(e).__name__}: {clean(str(e))})")
    return cam


def _look(o: Options, cam: dict, known: dict | None, reply: dict | None) -> None:
    host = cam["host"]
    trusted = known is not None or host in o.hosts
    cam["credentials"] = str(known.get("credentials", "")) if known else (o.credentials if trusted else "")
    port, path = (reply["port"], reply["path"]) if reply else (o.port, DEVICE_PATH)
    client = Client(host, port, path, o.timeout)

    try:
        cam["clock_offset_s"] = client.read_clock()
    except OnvifFault as e:
        # It speaks ONVIF but wants a login even for the clock. A bare HTTP 401 could be any web page, so on an
        # unknown device that alone is not proof.
        if isinstance(e, OnvifAuthError) and not reply and not trusted:
            cam["reason"] = _why_missing(o, host, port, str(e))
            return
    except OnvifError as e:
        if reply:
            cam.update(status=INCOMPLETE, reason=f"it answered discovery, but its ONVIF service did not: {e}")
        else:
            cam["reason"] = _why_missing(o, host, port, str(e))
        return

    if not reply:
        cam["problems"].append("does not answer WS-Discovery; found by its address")
    offset = cam["clock_offset_s"]
    if offset is not None and abs(offset) > 5:
        cam["problems"].append(f"camera clock is off by {offset} s")

    login = o.secrets.login(cam["credentials"]) if o.login and cam["credentials"] else None
    if not login:
        if not o.login:
            why = "run without logins (--no-login)"
        elif not trusted:
            why = "not in cameras.yaml, so no login was sent; read it with --hosts and --credentials"
        elif not cam["credentials"]:
            why = "no login name given; add --credentials"
        else:
            why = f"the secrets file has no login {cam['credentials']} (_USER and _PASSWORD)"
        cam.update(status=NO_LOGIN, reason=why, model=(reply or {}).get("hardware", ""))
        return
    client.set_login(*login)

    cam.update(client.device_information())
    cam["profiles"] = streams.read_profiles(client)
    main, sub, problems = streams.choose(cam["profiles"])
    cam["problems"] += problems
    cam["main"], cam["sub"] = main and main["token"], sub and sub["token"]
    for label, s in (("main", main), ("sub", sub)):
        if s and s["codec_from"] == "media1":
            cam["problems"].append(f"{label} codec comes from the older ONVIF service, which can be wrong; "
                                   "measure it with recorder/tools/probe_cameras.py")
        if s and (re.search(r"(password|passwd|pwd|pass)=", s["path"], re.I) or login[1] in s["path"]):
            cam.update(status=INCOMPLETE, reason=f"the {label} stream address contains the login; "
                                                 "it must not go into cameras.yaml")
            return
    if main and sub:
        cam["status"] = FOUND
        if main["port"] != sub["port"]:
            cam.update(status=INCOMPLETE, reason="main and substream use different RTSP ports; cameras.yaml has one")
    else:
        cam.update(status=INCOMPLETE, reason=problems[-1])


def _why_missing(o: Options, host: str, port: int, error: str) -> str:
    video = port_open(host, o.rtsp_port)
    if port_open(host, port):
        return (f"a device answers on port {port} but not with ONVIF ({error}); video port {o.rtsp_port} is "
                f"{'open' if video else 'closed'}: ONVIF is turned off or not supported")
    if video:
        return (f"video port {o.rtsp_port} is open but nothing answers on port {port}: ONVIF is turned off, "
                "not supported, or on another port (--port)")
    return f"no answer on ports {port} and {o.rtsp_port}: switched off, unplugged or a wrong address"


def _name_new_cameras(cameras: list[dict], known: list[dict]) -> None:
    """New cameras get the next numbers after the highest one in use, in address order. Gaps are not reused:
    an old number may still have recordings."""
    used = [int(m[1]) for c in known if (m := re.fullmatch(r"cam(\d+)", str(c["id"])))]
    n = max(used, default=0)
    for cam in cameras:
        if not cam["known"] and cam["status"] == FOUND:
            n += 1
            cam["id"], cam["name"] = f"cam{n:02d}", f"VIVO-CAM-{n:02d}"


def make_entry(cam: dict, site: dict) -> dict:
    """The camera as cameras.yaml describes it (field names and order as in M3)."""
    by_token = {p["token"]: p for p in cam["profiles"]}
    main, sub = by_token[cam["main"]], by_token[cam["sub"]]
    entry = {"id": cam["id"], "name": cam["name"], "host": cam["host"], "port": main["port"],
             "main_path": main["path"], "sub_path": sub["path"]}
    # M3 names a decoder per camera only when its substream codec differs from the site's.
    preset = re.fullmatch(r"(.+-)(h264|h265)", str(site.get("hwaccel", "")))
    if preset and preset[2] != sub["codec"].lower():
        entry["hwaccel"] = preset[1] + sub["codec"].lower()
    audio = main["audio"].upper()
    maker, model = cam["manufacturer"], cam["model"]
    entry.update(credentials=cam["credentials"],
                 # AAC can be copied into MP4, G.711 and others must be converted, no audio is dropped
                 audio="none" if not audio else "copy" if "AAC" in audio or audio.startswith("MP4A") else "aac",
                 model=model if model.startswith(maker) else f"{maker} {model}".strip(),
                 firmware=cam["firmware"], notes="")
    return entry
