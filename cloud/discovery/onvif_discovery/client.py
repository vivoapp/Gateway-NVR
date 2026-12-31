"""Read-only ONVIF requests to one camera (standard library only).

Only Get... operations exist here, so this module cannot change a camera. It works like the recorder's
tools/onvif_probe.py, which is proven on the test cameras: logins are signed with the camera's own clock,
because cameras refuse a login whose time is far from theirs and their clocks are often wrong.
"""
from __future__ import annotations

import base64
import datetime as dt
import hashlib
import http.client
import os
import re
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urlsplit
from xml.sax.saxutils import escape, quoteattr

NS_DEVICE = "http://www.onvif.org/ver10/device/wsdl"
NS_MEDIA1 = "http://www.onvif.org/ver10/media/wsdl"
NS_MEDIA2 = "http://www.onvif.org/ver20/media/wsdl"
DEVICE_PATH = "/onvif/device_service"
MAX_REPLY = 2 * 1024 * 1024         # a camera's answer is a few kB; never read without a limit
_WSS = "http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-"


class OnvifError(Exception):
    """No usable ONVIF answer (connection failed, or what answered does not speak ONVIF)."""


class OnvifFault(OnvifError):
    """The camera speaks ONVIF and refused this request."""


class OnvifAuthError(OnvifFault):
    """The camera refused the login."""


def clean(value: str | None, limit: int = 200) -> str:
    """Camera text on one line, without control characters: it ends up in YAML, tables and terminals."""
    return " ".join("".join(c if c.isprintable() else " " for c in value or "").split())[:limit]


def local(el) -> str:
    return el.tag.rsplit("}", 1)[-1] if isinstance(el.tag, str) else ""


def find(el, *names):
    """First descendant reached by following these tag names (namespaces ignored: vendors mix them up)."""
    for name in names:
        if el is None:
            return None
        el = next((c for c in el.iter() if c is not el and local(c) == name), None)
    return el


def text(el, *names) -> str:
    found = find(el, *names)
    return clean(found.text) if found is not None else ""


def parse_xml(data: bytes) -> ET.Element:
    """Parse XML from the network. ONVIF never needs a DTD, and DTDs are how XML bombs are built."""
    if b"<!DOCTYPE" in data or b"<!ENTITY" in data:
        raise OnvifError("the answer contains a DTD")
    try:
        return ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError):
        raise OnvifError("the answer is not valid XML") from None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None                 # a signed login only ever goes to the address we chose


# No proxy: cameras are on the local network, whatever http_proxy says.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


class Client:
    def __init__(self, host: str, port: int = 80, path: str = DEVICE_PATH, timeout: float = 8.0):
        self.host, self.port, self.timeout = host, port, timeout
        self.device_url = f"http://{host}:{port}{path}"
        self.offset = dt.timedelta(0)                # camera clock minus our clock
        self._login: tuple[str, str] | None = None

    def set_login(self, user: str, password: str) -> None:
        self._login = (user, password)

    def service_url(self, xaddr: str, default_path: str) -> str:
        """A service address reported by the camera, always on the camera's own IP: some report another host."""
        try:
            u = urlsplit(xaddr.strip())
            port = u.port if u.hostname == self.host and u.scheme == "http" else None
        except ValueError:
            return f"http://{self.host}:{self.port}{default_path}"
        return f"http://{self.host}:{port or self.port}{u.path or default_path}"

    def _security(self) -> str:
        user, password = self._login
        nonce = os.urandom(16)
        created = (dt.datetime.now(dt.timezone.utc) + self.offset).strftime("%Y-%m-%dT%H:%M:%SZ")
        # Only this digest is sent, never the password itself.
        digest = hashlib.sha1(nonce + created.encode() + password.encode()).digest()
        return (f'<s:Header><Security s:mustUnderstand="1" xmlns="{_WSS}wssecurity-secext-1.0.xsd"><UsernameToken>'
                f"<Username>{escape(user)}</Username>"
                f'<Password Type="{_WSS}username-token-profile-1.0#PasswordDigest">'
                f"{base64.b64encode(digest).decode()}</Password>"
                f'<Nonce EncodingType="{_WSS}soap-message-security-1.0#Base64Binary">'
                f"{base64.b64encode(nonce).decode()}</Nonce>"
                f'<Created xmlns="{_WSS}wssecurity-utility-1.0.xsd">{created}</Created>'
                "</UsernameToken></Security></s:Header>")

    def call(self, url: str, namespace: str, operation: str, inner: str = "", auth: bool = True) -> ET.Element:
        if not operation.startswith("Get"):
            raise ValueError(f"read-only client: {operation} is not allowed")
        header = self._security() if auth and self._login else ""
        body = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                f'xmlns:tt="http://www.onvif.org/ver10/schema">{header}<s:Body>'
                f"<{operation} xmlns={quoteattr(namespace)}>{inner}</{operation}></s:Body></s:Envelope>")
        try:
            # Building the request can fail too: the path in the URL comes from the camera.
            req = urllib.request.Request(url, data=body.encode(),
                                         headers={"Content-Type": "application/soap+xml; charset=utf-8"})
            with _OPENER.open(req, timeout=self.timeout) as r:
                status, data = r.status, r.read(MAX_REPLY + 1)
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                data = e.read(MAX_REPLY + 1)
            except (OSError, http.client.HTTPException):
                data = b""
        except (OSError, http.client.HTTPException, ValueError) as e:
            reason = getattr(e, "reason", None) or e
            raise OnvifError("no answer in time" if isinstance(reason, TimeoutError)
                             else clean(str(reason)) or type(e).__name__) from None
        if len(data) > MAX_REPLY:
            raise OnvifError("the answer is too large")
        return self._reply(status, data)

    @staticmethod
    def _reply(status: int, data: bytes) -> ET.Element:
        try:
            root = parse_xml(data)
        except OnvifError as e:
            if status in (401, 403):
                raise OnvifAuthError(f"HTTP {status}") from None
            raise OnvifError(f"HTTP {status}" if status != 200 else str(e)) from None
        fault = find(root, "Fault")
        if local(root) != "Envelope":
            raise OnvifError(f"HTTP {status}, not an ONVIF answer")
        if fault is not None or status != 200:
            codes = " ".join(clean(e.text) for e in (fault.iter() if fault is not None else ())
                             if local(e) in ("Value", "faultcode"))
            reason = text(fault, "Text") or text(fault, "faultstring") or codes or f"HTTP {status}"
            refused = re.search(r"not\s*authorized|failed\s*authentication|unauthorized", f"{codes} {reason}", re.I)
            raise (OnvifAuthError if status in (401, 403) or refused else OnvifFault)(reason)
        return root

    # --- device service ---------------------------------------------------------------------------------

    def read_clock(self) -> int | None:
        """Read the camera's clock without a login and sign later logins with it. Returns the offset in seconds."""
        r = self.call(self.device_url, NS_DEVICE, "GetSystemDateAndTime", auth=False)
        if find(r, "GetSystemDateAndTimeResponse") is None:
            raise OnvifError("not an ONVIF answer")
        utc = find(r, "UTCDateTime")
        try:
            when = dt.datetime(*(int(text(utc, k)) for k in ("Year", "Month", "Day", "Hour", "Minute", "Second")),
                               tzinfo=dt.timezone.utc)
            self.offset = when - dt.datetime.now(dt.timezone.utc)
        except (ValueError, OverflowError):
            return None             # no usable clock in the answer: sign with ours
        return round(self.offset.total_seconds())

    def device_information(self) -> dict:
        r = self.call(self.device_url, NS_DEVICE, "GetDeviceInformation")
        return {"manufacturer": text(r, "Manufacturer"), "model": text(r, "Model"),
                "firmware": text(r, "FirmwareVersion"), "serial": text(r, "SerialNumber")}

    def media_services(self) -> dict:
        """{"media1": url or None, "media2": url or None} as the camera lists them."""
        found = {"media1": None, "media2": None}
        try:
            r = self.call(self.device_url, NS_DEVICE, "GetServices", "<IncludeCapability>false</IncludeCapability>")
            for service in (e for e in r.iter() if local(e) == "Service"):
                key = {NS_MEDIA1: "media1", NS_MEDIA2: "media2"}.get(text(service, "Namespace"))
                if key:
                    found[key] = self.service_url(text(service, "XAddr"), "/onvif/media_service")
        except OnvifAuthError:
            raise
        except OnvifError:
            pass                    # older cameras have no GetServices
        if not found["media1"]:
            try:
                r = self.call(self.device_url, NS_DEVICE, "GetCapabilities", "<Category>Media</Category>")
                found["media1"] = self.service_url(text(r, "Media", "XAddr"), "/onvif/media_service")
            except OnvifAuthError:
                raise
            except OnvifError:
                if not found["media2"]:
                    raise
        return found
