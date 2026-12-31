"""Codec, picture size, frame rate and length of a segment, read from the MP4 file's own header.

These five values go into the index record (index.py). Only the file's index (the `moov` box, a few
kB) is read, never the video itself, and no extra program such as ffprobe is needed.

The box reader is taken from the recorder's `recorder/tools/mp4info.py`, so both sides use the same
codec names ("h264", "hevc") and get the same numbers for the same file. It is a copy because the
uploader's image is built from `cloud/uploader` only and cannot import from `recorder/`.
"""
from __future__ import annotations

import struct
from pathlib import Path

CODECS = {b"hvc1": "hevc", b"hev1": "hevc", b"avc1": "h264", b"avc3": "h264"}
MAX_MOOV = 64 * 1024 * 1024          # a 10 s or 60 s segment's index is a few kB

# The names in the index record and the columns in the state file.
VIDEO_FIELDS = ("codec", "width", "height", "fps", "duration_s")


class Mp4Error(ValueError):
    pass


def video_fields(path: Path) -> tuple[dict, str | None]:
    """({codec, width, height, fps, duration_s}, problem) of a segment. Never raises.

    A value that cannot be read is None and `problem` says why. An unreadable header must never stop
    an upload: the video is safe in the cloud first, the description comes second.

    `fps` is frames divided by length, the same as ffprobe's avg_frame_rate (its r_frame_rate is wrong for
    cameras with uneven frame times). `width` and `height` are what the header says: if a camera changes its
    picture size in the middle of a recording, the header keeps the first size.
    """
    fields = dict.fromkeys(VIDEO_FIELDS)
    try:
        info = read(path)
    except Exception as exc:                 # any kind of damage: struct.error, IndexError, Mp4Error ...
        return fields, f"{type(exc).__name__}: {exc}"
    fields.update(codec=info["codec"] or None, width=info["width"] or None, height=info["height"] or None,
                  fps=info["fps"] or None, duration_s=info["duration"] or None)     # 0 means "not known"
    missing = [name for name in VIDEO_FIELDS if fields[name] is None]
    return fields, f"not in the header: {', '.join(missing)}" if missing else None


def boxes(data: bytes, start: int, end: int):
    """(kind, body start, box end) of each box between start and end."""
    pos = start
    while pos + 8 <= end:
        size, kind = struct.unpack(">I4s", data[pos:pos + 8])
        head = 8
        if size == 1:
            if pos + 16 > end:
                raise Mp4Error(f"damaged {kind!r} box")
            size, head = struct.unpack(">Q", data[pos + 8:pos + 16])[0], 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            raise Mp4Error(f"damaged {kind!r} box at byte {pos}")
        yield kind, pos + head, pos + size
        pos += size


def child(data: bytes, start: int, end: int, kind: bytes):
    """(body start, box end) of the first child box of this kind, or None."""
    for k, body, stop in boxes(data, start, end):
        if k == kind:
            return body, stop
    return None


def read_moov(path: Path) -> bytes:
    """The file's moov box, found by walking the top-level boxes."""
    size = path.stat().st_size
    with path.open("rb") as f:
        pos = 0
        while pos + 8 <= size:
            f.seek(pos)
            head = f.read(16)
            box, kind = struct.unpack(">I4s", head[:8])
            if box == 1:
                box = struct.unpack(">Q", head[8:16])[0] if len(head) == 16 else 0
            elif box == 0:
                box = size - pos
            if box < 8:
                raise Mp4Error(f"damaged box header at byte {pos} of {size}")
            if kind == b"moov":
                if box > MAX_MOOV or pos + box > size:
                    raise Mp4Error("moov box cut short or too large")
                f.seek(pos)
                return f.read(box)
            pos += box
    raise Mp4Error("no moov box")


def full_box_times(data: bytes, body: int) -> tuple[int, int]:
    """(timescale, duration) of an mvhd or mdhd box (version 0 or 1)."""
    if data[body] == 1:
        return struct.unpack(">IQ", data[body + 20:body + 32])
    return struct.unpack(">II", data[body + 12:body + 20])


def video_track(data: bytes, moov: tuple[int, int]) -> dict | None:
    for kind, body, stop in boxes(data, *moov):
        if kind != b"trak":
            continue
        mdia = child(data, body, stop, b"mdia")
        hdlr = mdia and child(data, *mdia, b"hdlr")
        if not hdlr or data[hdlr[0] + 8:hdlr[0] + 12] != b"vide":
            continue
        track = {}
        tkhd = child(data, body, stop, b"tkhd")
        if tkhd:   # width and height are the last 8 bytes, 16.16 fixed point
            w, h = struct.unpack(">II", data[tkhd[1] - 8:tkhd[1]])
            track["width"], track["height"] = w >> 16, h >> 16
        mdhd = child(data, *mdia, b"mdhd")
        stbl = (minf := child(data, *mdia, b"minf")) and child(data, *minf, b"stbl")
        if mdhd:
            track["timescale"], track["duration"] = full_box_times(data, mdhd[0])
        if stbl and (stsd := child(data, *stbl, b"stsd")):
            entry = stsd[0] + 8               # version and flags, entry count, then the first entry
            fourcc = data[entry + 4:entry + 8]
            track["codec"] = CODECS.get(fourcc, fourcc.decode("latin-1").strip())
        if stbl and (stts := child(data, *stbl, b"stts")):
            count = struct.unpack(">I", data[stts[0] + 4:stts[0] + 8])[0]
            samples = ticks = 0
            for i in range(count):
                n, delta = struct.unpack(">II", data[stts[0] + 8 + 8 * i:stts[0] + 16 + 8 * i])
                samples, ticks = samples + n, ticks + n * delta
            track["samples"], track["ticks"] = samples, ticks
        return track
    return None


def read(path: Path) -> dict:
    """{"duration": seconds, "codec", "width", "height", "fps"} of the file's video. Raises on a bad file."""
    data = read_moov(path)
    moov = (8, len(data)) if struct.unpack(">I", data[:4])[0] != 1 else (16, len(data))
    track = video_track(data, moov)
    if not track:
        raise Mp4Error("no video track")
    duration = 0.0
    if mvhd := child(data, *moov, b"mvhd"):
        scale, length = full_box_times(data, mvhd[0])
        duration = length / scale if scale else 0.0
    if not duration and track.get("timescale"):
        duration = track.get("duration", 0) / track["timescale"]
    fps = None
    if track.get("ticks") and track.get("timescale"):
        fps = round(track["samples"] * track["timescale"] / track["ticks"], 2)
    return {"duration": round(duration, 3), "codec": track.get("codec"), "width": track.get("width"),
            "height": track.get("height"), "fps": fps}
