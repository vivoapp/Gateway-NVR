"""Read a camera's stream profiles and decide which is the main stream and which the substream.

The newer Media2 service is asked first. The test cameras' older service says H264 while they send H.265
(recorder/docs/findings.md F5); only Media2 reports the real codec. Every profile keeps where its codec came from.
"""
from __future__ import annotations

from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from .client import NS_MEDIA1, NS_MEDIA2, Client, OnvifAuthError, OnvifError, clean, find, local, text

# Where the test cameras answer Media2 (used by recorder/tools/onvif_encoder.py), for cameras that do not list it.
MEDIA2_PATH = "/onvif/media2_service"
VIDEO = ("H264", "H265")            # what the recorder can record
SUB_AREA = 640 * 360                # the recorder's detect size (cameras.yaml, site.detect)


def number(value: str) -> float | int | None:
    try:
        n = float(value)
    except ValueError:
        return None
    if n != n or abs(n) > 1e9:      # NaN or nonsense
        return None
    return int(n) if n == int(n) else round(n, 2)


def codec_name(value: str) -> str:
    value = value.upper().replace(".", "").replace("-", "")
    return {"HEVC": "H265", "AVC": "H264"}.get(value, value)


def encoder(v, a=None) -> dict:
    """Video (and audio) settings of one encoder element. Media1 uses child elements, Media2 attributes."""
    rate = find(v, "RateControl")
    return {
        "codec": codec_name(text(v, "Encoding")),
        "codec_profile": clean(v.get("Profile")) or text(v, "H264Profile") or text(v, "H265Profile"),
        "width": number(text(v, "Resolution", "Width")) or 0,
        "height": number(text(v, "Resolution", "Height")) or 0,
        "fps": number(text(rate, "FrameRateLimit")),
        "kbps": number(text(rate, "BitrateLimit")),
        "gop": number(clean(v.get("GovLength")) or text(v, "GovLength")),
        "audio": " ".join(x for x in (text(a, "Encoding"), text(a, "SampleRate")) if x),
    }


def parse_profiles(reply, service: str) -> list[dict]:
    video_tag, audio_tag = (("VideoEncoder", "AudioEncoder") if service == "media2"
                            else ("VideoEncoderConfiguration", "AudioEncoderConfiguration"))
    out = []
    for p in (e for e in reply.iter() if local(e) == "Profiles"):
        v = find(p, video_tag)
        if v is None:
            continue                # a profile without video (audio or events only)
        out.append({"token": clean(p.get("token")), "name": text(p, "Name"), "source": text(p, "SourceToken"),
                    "encoder": clean(v.get("token")), "codec_from": service, **encoder(v, find(p, audio_tag))})
    return out


def stream_uri(client: Client, urls: dict, token: str) -> str:
    """The RTSP address of one profile: from Media2 when it is there, else from the older service."""
    error = OnvifError("no media service")
    requests = (
        ("media2", NS_MEDIA2, "<Protocol>RtspUnicast</Protocol>"),
        ("media1", NS_MEDIA1, "<StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport>"
                              "<tt:Protocol>RTSP</tt:Protocol></tt:Transport></StreamSetup>"),
    )
    for service, namespace, setup in requests:
        if not urls.get(service):
            continue
        try:
            r = client.call(urls[service], namespace, "GetStreamUri",
                            f"{setup}<ProfileToken>{escape(token)}</ProfileToken>")
            uri = find(r, "Uri")
            if uri is not None and (uri.text or "").strip():
                return uri.text.strip()
            error = OnvifError("the camera gave no stream address")
        except OnvifAuthError:
            raise
        except OnvifError as e:
            error = e
    raise error


def read_profiles(client: Client) -> list[dict]:
    urls = client.media_services()
    guessed = not urls["media2"]
    if guessed:
        urls["media2"] = f"http://{client.host}:{client.port}{MEDIA2_PATH}"
    profiles = []
    try:
        profiles = parse_profiles(client.call(urls["media2"], NS_MEDIA2, "GetProfiles", "<Type>All</Type>"), "media2")
    except OnvifAuthError:
        if not guessed:             # at a guessed address a refusal says nothing about the login
            raise
        urls["media2"] = None
    except OnvifError:
        pass                        # may still answer GetVideoEncoderConfigurations below
    if (not profiles or not all(p["codec"] for p in profiles)) and urls["media1"]:
        profiles = parse_profiles(client.call(urls["media1"], NS_MEDIA1, "GetProfiles"), "media1")
        if urls["media2"]:
            _correct_from_media2(client, urls["media2"], profiles)
    for p in profiles:
        try:
            u = urlsplit(stream_uri(client, urls, p["token"]))
            if u.scheme.lower() != "rtsp" or not u.path.startswith("/"):
                raise OnvifError("the stream address is not a usable RTSP address")
            path = u.path + (f"?{u.query}" if u.query else "")
            if path != clean(path, 1000) or " " in path:
                raise OnvifError("the stream address contains invalid characters")
            p["port"], p["path"] = u.port or 554, path
        except OnvifAuthError:
            raise
        except (OnvifError, ValueError) as e:
            p["port"], p["path"], p["path_error"] = None, "", clean(str(e))
    return profiles


def _correct_from_media2(client: Client, url: str, profiles: list[dict]) -> None:
    """Profiles came from the older service: take the encoder settings from Media2 where it has the same encoder."""
    try:
        r = client.call(url, NS_MEDIA2, "GetVideoEncoderConfigurations")
    except OnvifError:
        return
    real = {clean(e.get("token")): e for e in r.iter() if local(e) == "Configurations"}
    for p in profiles:
        el = real.get(p["encoder"])
        if el is not None and text(el, "Encoding"):
            settings = encoder(el)
            settings.pop("audio")
            p.update(settings, codec_from="media2")


def choose(profiles: list[dict]) -> tuple[dict | None, dict | None, list[str]]:
    """(main stream, substream, problems). Main: the largest picture. Sub: the one closest to 640x360."""
    problems = []
    usable = [p for p in profiles if p["path"] and p["codec"] in VIDEO]
    sources = list(dict.fromkeys(p["source"] for p in usable if p["source"]))
    if len(sources) > 1:
        problems.append(f"the device has {len(sources)} video sources; only the first is used")
        usable = [p for p in usable if p["source"] == sources[0]]
    if not usable:
        return None, None, problems + ["no H.264 or H.265 stream with a usable address"]

    def area(p):
        return p["width"] * p["height"]

    main = max(usable, key=lambda p: (area(p), p["kbps"] or 0))      # max() keeps the first of equals
    smaller = [p for p in usable if p["path"] != main["path"] and 0 < area(p) < area(main)]
    if not smaller:
        return main, None, problems + ["no substream: no second, smaller stream was reported"]
    return main, min(smaller, key=lambda p: abs(area(p) - SUB_AREA)), problems
