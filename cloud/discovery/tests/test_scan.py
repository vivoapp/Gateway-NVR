"""The scan against fake cameras over real HTTP and UDP on this machine."""
import socket
import sys
import time

import pytest

from fake_camera import PASSWORD, STREAMS, envelope, probe_match
from onvif_discovery import wsdiscovery
from onvif_discovery.client import Client

A, B, C = "127.0.0.11", "127.0.0.12", "127.0.0.13"


def test_a_normal_camera_is_read_completely(lab):
    lab.camera(A, serial="SN-42")
    c = lab.scan(A)[A]
    assert (c["status"], c["reason"], c["problems"]) == ("discovered", "", [])
    assert (c["manufacturer"], c["model"], c["serial"]) == ("A_ONVIF_CAMERA", "N501", "SN-42")
    assert c["firmware"] == "V1.0.4.12-build:20260203164758"
    main, sub = c["profiles"]
    assert (main["codec"], main["width"], main["height"], main["fps"], main["kbps"], main["gop"]) == ("H265", 2560, 1440, 15, 2048, 60)
    assert (main["path"], main["port"], sub["path"]) == ("/media/live/1/1", 554, "/media/live/1/2")
    assert (c["main"], c["sub"]) == ("0001", "0002")


@pytest.mark.parametrize("media2", ["listed", "hidden", "config-only"])
def test_the_real_codec_wins_over_the_older_service(lab, media2):
    lab.camera(A, media2=media2)
    c = lab.scan(A)[A]
    main = c["profiles"][0]
    assert (c["status"], main["codec"], main["fps"], main["codec_from"]) == ("discovered", "H265", 15, "media2")
    assert main["audio"] == "G711 8"


def test_a_codec_only_the_older_service_reports_is_flagged(lab):
    lab.camera(A, media2="none")
    c = lab.scan(A)[A]
    assert c["status"] == "discovered" and c["profiles"][0]["codec"] == "H264"
    assert any("main codec comes from the older ONVIF service" in p for p in c["problems"])


def test_a_camera_whose_clock_is_in_1970_can_still_be_read(lab):
    lab.camera(A, clock_offset=-56 * 365 * 86400)
    c = lab.scan(A)[A]
    assert c["status"] == "discovered"
    assert any("camera clock is off by -" in p for p in c["problems"])


def test_wrong_password_is_reported_and_tried_only_once(lab):
    cam = lab.camera(A, password="something else")
    c = lab.scan(A)[A]
    assert c["status"] == "login refused" and "TESTCAM" in c["reason"]
    assert cam.logins == 1


def test_onvif_turned_off_is_listed_with_the_reason(lab):
    lab.camera(A, onvif="off", answers_discovery=False)
    c = lab.scan(A)[A]
    assert c["status"] == "not discovered" and "video port" in c["reason"] and "turned off" in c["reason"]


def test_a_web_page_is_not_an_onvif_camera(lab):
    cam = lab.camera(A, onvif="web", answers_discovery=False)
    c = lab.scan(A)[A]
    assert c["status"] == "not discovered" and "not with ONVIF" in c["reason"]
    assert cam.logins == 0


def test_an_unplugged_camera_is_listed_with_the_reason(lab):
    c = lab.scan(A)[A]
    assert c["status"] == "not discovered" and "switched off, unplugged or a wrong address" in c["reason"]


def test_a_camera_with_only_discovery_turned_off_is_still_read(lab):
    lab.camera(A, answers_discovery=False)
    c = lab.scan(A)[A]
    assert c["status"] == "discovered" and "does not answer WS-Discovery" in c["problems"][0]


def test_an_unknown_camera_never_gets_a_login(lab):
    cam = lab.camera(B, answers_discovery=False)
    c = lab.scan(A, subnet="127.0.0.8/29")[B]
    assert c["status"] == "discovered, not read" and not c["known"] and "--hosts" in c["reason"]
    assert cam.requests and cam.logins == 0


def test_the_subnet_lists_a_camera_without_onvif_but_not_empty_addresses(lab):
    lab.camera(B, onvif="off", answers_discovery=False)
    found = lab.scan(subnet="127.0.0.8/29")
    assert list(found) == [B] and found[B]["status"] == "not discovered"


def test_no_login_mode_sends_no_login(lab):
    cam = lab.camera(A)
    c = lab.scan(A, login=False)[A]
    assert c["status"] == "discovered, not read" and c["model"] == "N501"
    assert cam.logins == 0


@pytest.mark.parametrize("secrets", [{}, {"TESTCAM_USER": "admin", "TESTCAM_PASSWORD": "change-me"}])
def test_a_missing_or_template_login_is_never_sent(lab, secrets):
    from onvif_discovery.credentials import Secrets
    cam = lab.camera(A)
    c = lab.scan(A, secrets=Secrets(secrets))[A]
    assert c["status"] == "discovered, not read" and "TESTCAM" in c["reason"] and cam.logins == 0


def test_new_cameras_get_the_next_numbers_in_address_order(lab):
    for host in (A, B, C):
        lab.camera(host)
    found = lab.scan(B, hosts=[C, A], credentials="TESTCAM")
    assert {h: (c["id"], c["name"]) for h, c in found.items()} == {
        A: ("cam02", "VIVO-CAM-02"), B: ("cam01", "VIVO-CAM-01"), C: ("cam03", "VIVO-CAM-03")}


def test_one_broken_camera_does_not_stop_the_others(lab):
    lab.camera(A, replies={"GetProfiles": (200, b"<broken")})
    lab.camera(B)
    found = lab.scan(A, B)
    assert (found[A]["status"], found[B]["status"]) == ("discovered, incomplete", "discovered")
    assert "not valid XML" in found[A]["reason"]


@pytest.mark.parametrize("reply, reason", [
    ((200, b'<!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>'), "DTD"),
    ((200, b"x" * (2 * 1024 * 1024 + 10)), "too large"),
    ((200, b"<x/>"), "not an ONVIF answer"),
    ((302, b""), "HTTP 302"),
    ((500, b""), "HTTP 500"),
])
def test_strange_answers_are_reported(lab, reply, reason):
    lab.camera(A, replies={"GetDeviceInformation": reply})
    c = lab.scan(A)[A]
    assert c["status"] == "discovered, incomplete" and reason in c["reason"]


def test_a_clock_with_nonsense_values_does_not_matter(lab):
    lab.camera(A, replies={"GetSystemDateAndTime": (200, envelope(
        "<GetSystemDateAndTimeResponse><UTCDateTime><Year>0</Year></UTCDateTime></GetSystemDateAndTimeResponse>"))})
    c = lab.scan(A)[A]
    assert c["status"] == "discovered" and c["clock_offset_s"] is None


def test_a_wrong_service_address_from_the_camera_is_not_followed(lab):
    lab.camera(A, xaddr_host="10.255.255.1")
    assert lab.scan(A)[A]["status"] == "discovered"


def test_one_stream_only_is_incomplete(lab):
    lab.camera(A, streams=STREAMS[:1])
    c = lab.scan(A)[A]
    assert c["status"] == "discovered, incomplete" and "no substream" in c["reason"] and c["entry"] is None


def test_a_login_inside_the_stream_address_is_refused_and_hidden(lab):
    lab.camera(A, uri="rtsp://127.0.0.11:554/user=admin&amp;password=hunter22&amp;channel=1")
    c = lab.scan(A)[A]
    assert c["entry"] is None and c["status"] == "discovered, incomplete"


def test_only_reading_operations_are_sent(lab):
    cam = lab.camera(A)
    lab.scan(A)
    assert cam.requests and all(op.startswith("Get") for op, _ in cam.requests)
    assert not any(PASSWORD in body for _, body in cam.requests)
    with pytest.raises(ValueError):
        Client(A).call("http://x", "ns", "SetNTP")


def test_discovery_asks_again_when_the_first_question_is_lost(lab):
    lab.camera(A, answers_discovery=False)
    r = lab.responder(A, probe_match(A, lab.port), ignore_first=1)
    assert lab.scan(A)[A]["answered_discovery"] and len(r.questions) == 2


def test_discovery_waits_after_the_last_question_however_long_sending_takes(lab, monkeypatch):
    """On the gateway, asking 254 addresses takes about 6 s, longer than the whole wait of 4 s."""
    first, last = lab.responder(A, probe_match(A, lab.port)), lab.responder(C, probe_match(C, lab.port), ignore_first=1)

    timeouts = set()

    class SlowSocket(socket.socket):
        def sendto(self, *args):
            time.sleep(0.05)
            timeouts.add(self.gettimeout())
            return super().sendto(*args)

    monkeypatch.setattr(socket, "socket", SlowSocket)
    silent = [f"127.0.0.{n}" for n in range(20, 30)]                    # sending takes 0.6 s, waiting 0.4 s
    found = wsdiscovery.discover([A, *silent, C], multicast=False, seconds=0.4, port=lab.udp)
    assert set(found) == {A, C}
    assert timeouts == {None}                                           # no question is skipped because of a short timeout
    assert len(first.questions) == 1 and len(last.questions) == 2       # who answered is not asked again


def test_discovery_ignores_other_devices_and_garbage(lab):
    lab.responder(A, probe_match(A, 80, types="wsdp:Device", scopes="ldap:///printer"))
    lab.responder(B, b"\xff\x00 not xml")
    found = lab.scan(A, B)
    assert not found[A]["answered_discovery"] and not found[B]["answered_discovery"]


def test_discovery_uses_the_sender_not_the_address_in_the_reply(lab):
    lab.camera(A, answers_discovery=False)
    lab.responder(A, probe_match(A, 0, xaddrs=f"http://10.9.9.9:{lab.port}/onvif/device_service"))
    assert lab.scan(A, port=1)[A]["status"] == "discovered"


def test_multicast_finds_a_camera_nobody_listed(lab):
    """Real multicast, kept on this machine by using the loopback interface."""
    lab.camera("127.0.0.1", answers_discovery=False)
    r = lab.responder("" if sys.platform != "win32" else "127.0.0.1", probe_match("127.0.0.1", lab.port))
    r.sock.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP,
                      socket.inet_aton(wsdiscovery.GROUP) + socket.inet_aton("127.0.0.1"))
    found = lab.scan(multicast=True, interface="127.0.0.1")
    assert found["127.0.0.1"]["answered_discovery"] and not found["127.0.0.1"]["known"]
