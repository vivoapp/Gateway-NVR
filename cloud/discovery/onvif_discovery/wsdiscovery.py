"""WS-Discovery: ask the network which ONVIF devices are there (UDP port 3702).

The question goes out by multicast and also directly to each given address. The direct question matters on the
gateway: its firewall refuses unexpected incoming packets, and a reply to a multicast does not look like a reply
to the firewall, while a reply to a direct question does.
"""
from __future__ import annotations

import socket
import time
import uuid
from urllib.parse import unquote, urlsplit

from .client import DEVICE_PATH, OnvifError, clean, find, local, parse_xml, text

GROUP, PORT = "239.255.255.250", 3702
_PROBE = ('<?xml version="1.0" encoding="UTF-8"?><s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
          'xmlns:a="http://schemas.xmlsoap.org/ws/2004/08/addressing" '
          'xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery" xmlns:dn="http://www.onvif.org/ver10/network/wsdl">'
          "<s:Header><a:MessageID>uuid:{id}</a:MessageID><a:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</a:To>"
          "<a:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</a:Action></s:Header>"
          "<s:Body><d:Probe><d:Types>dn:NetworkVideoTransmitter</d:Types></d:Probe></s:Body></s:Envelope>")


def parse_match(data: bytes, sender: str) -> dict | None:
    """What one reply says, or None if it is not an ONVIF device's. The sender's address is the camera's address."""
    try:
        root = parse_xml(data)
    except OnvifError:
        return None
    match = find(root, "ProbeMatch")
    if match is None:
        return None
    scopes = text_long(match, "Scopes").split()
    if "NetworkVideoTransmitter" not in text(match, "Types") and not any("onvif.org" in s for s in scopes):
        return None                 # a printer or a Windows PC
    port, path = 80, DEVICE_PATH
    for address in text_long(match, "XAddrs").split():
        try:
            u = urlsplit(address)
            if u.scheme == "http" and u.path.startswith("/"):
                port, path = u.port or 80, u.path
                if u.hostname == sender:
                    break           # the address on our network wins over others the camera lists
        except ValueError:
            continue

    def scope(kind: str) -> str:
        return next((clean(unquote(s.rsplit("/", 1)[-1])) for s in scopes if f"onvif.org/{kind}/" in s), "")

    return {"port": port, "path": path, "name": scope("name"), "hardware": scope("hardware")}


def text_long(el, name: str) -> str:
    """Scopes and addresses are long lists: do not cut them at clean()'s usual length."""
    found = next((e for e in el.iter() if local(e) == name), None)
    return clean(found.text, 8000) if found is not None else ""


def discover(hosts: list[str], multicast: bool = True, interface: str = "", seconds: float = 4.0,
             port: int = PORT) -> dict[str, dict]:
    """{address: details} of every ONVIF device that answered. Raises OSError if `interface` is not ours.

    `seconds` is the time to wait for answers, half of it after each of the two rounds; sending comes on top."""
    found: dict[str, dict] = {}
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind((interface, 0))
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 1)      # stay on this network
        if interface:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(interface))
        targets = ([GROUP] if multicast else []) + hosts
        for _ in range(2):                                                   # ask twice: UDP can get lost
            sock.settimeout(None)   # not what is left of the last wait: a slow send would then be skipped
            for target in targets:
                if target in found:
                    continue
                try:
                    sock.sendto(_PROBE.format(id=uuid.uuid4()).encode(), (target, port))
                except OSError:
                    pass            # no route to this address: the scan reports it as not answering
            # Wait from the last question on: sending to a whole subnet takes longer than the wait itself.
            wait_until = time.monotonic() + seconds / 2
            while (left := wait_until - time.monotonic()) > 0:
                sock.settimeout(left)
                try:
                    data, (sender, _) = sock.recvfrom(65535)
                except TimeoutError:
                    break
                except ConnectionError:
                    continue        # Windows reports a closed port on an earlier address here
                details = parse_match(data, sender)
                if details:
                    found.setdefault(sender, details)
    return found
