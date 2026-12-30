"""The results as cameras.yaml entries (M3 format) and as a Markdown table."""
from __future__ import annotations

import json
import re

_PLAIN = re.compile(r"[A-Za-z/][A-Za-z0-9_./-]*|\d+\.\d+\.\d+\.\d+")
_NOT_TEXT = {"true", "false", "yes", "no", "on", "off", "null", "y", "n"}
QUOTED = ("model", "firmware", "notes")         # quoted in M3's file too
# Below the `cameras:` line on purpose: with a second `cameras:` in cameras.yaml, YAML silently keeps only the last one.
COPY_BELOW = "# Copy only the entries below this line. A second 'cameras:' line would replace the existing camera list.\n"


def describe(p: dict) -> str:
    parts = [f"{p['codec']} {p['codec_profile']}".strip(), f"{p['width']}x{p['height']}"]
    parts += [f"{p['fps']} fps"] if p["fps"] is not None else []
    parts += [f"{p['kbps']} kbps"] if p["kbps"] is not None else []
    parts += [f"GOP {p['gop']}"] if p["gop"] is not None else []
    return " ".join(parts)


def scalar(key: str, value) -> str:
    """A YAML value. Camera text is always quoted (JSON strings are valid YAML), so it cannot change the file."""
    if isinstance(value, int):
        return str(value)
    if key not in QUOTED and _PLAIN.fullmatch(value) and value.lower() not in _NOT_TEXT:
        return value
    return json.dumps(value, ensure_ascii=False)


def yaml_entries(result: dict, include_known: bool = False) -> str:
    """Entries to paste under `cameras:` in cameras.yaml. By default only cameras that are not in it yet."""
    blocks = []
    for cam in result["cameras"]:
        if not cam["entry"] or (cam["known"] and not include_known):
            continue
        profiles = {p["token"]: p for p in cam["profiles"]}
        lines = []
        for key, value in cam["entry"].items():
            line = f"{'  - ' if not lines else '    '}{key}: {scalar(key, value)}"
            if key in ("main_path", "sub_path"):
                p = profiles[cam[key[:-5]]]
                line += f"  # {describe(p)} (ONVIF profile {p['token']})"
            elif key == "credentials":
                line += f"  # -> {value}_USER / {value}_PASSWORD"
            lines.append(line)
        if cam["serial"]:
            lines.insert(1, f"    # serial number {cam['serial']}")      # M3 has no field for it
        blocks.append("\n".join(lines))
    return "cameras:\n" + COPY_BELOW + "\n\n".join(blocks) + "\n" if blocks else ""


def why_no_entries(result: dict) -> str:
    """A YAML comment for cameras.discovered.yaml when there is nothing to paste, so it is never an empty file."""
    ready = sum(bool(c["entry"]) for c in result["cameras"])        # without --all, these are all in the list already
    unread = sum(not c["entry"] and not c["known"] for c in result["cameras"])
    out = ["# No new camera to add to cameras.yaml."]
    if ready:
        out.append(f"# Cameras read completely: {ready}, all already in cameras.yaml. Use --all to write them here too.")
    if unread:
        out.append(f"# Addresses not in cameras.yaml that could not be read completely: {unread}. See results.md.")
    return "\n".join(out) + "\n"


def cell(value) -> str:
    return str(value if value not in (None, "") else "-").replace("\\", "\\\\").replace("|", "\\|")


def row(*values) -> str:
    return "| " + " | ".join(cell(v) for v in values) + " |"


def table(result: dict) -> str:
    cams = result["cameras"]
    out = ["## Cameras", "", row("Camera", "Address", "Result", "Make and model", "Firmware", "Serial number",
                                 "Reason and problems"), "|---|---|---|---|---|---|---|"]
    for c in cams:
        new = "" if c["known"] else " (new)"
        out.append(row((c["id"] or "unknown") + new, c["host"], c["status"],
                       f"{c['manufacturer']} {c['model']}".strip(), c["firmware"], c["serial"],
                       "; ".join(dict.fromkeys(x for x in [c["reason"], *c["problems"]] if x)) or "none"))
    out += ["", "## Stream profiles", "",
            row("Camera", "Profile", "Used as", "Stream", "Audio", "RTSP address", "Codec read from"),
            "|---|---|---|---|---|---|---|"]
    for c in cams:
        for p in c["profiles"]:
            use = "main" if p["token"] == c["main"] else "sub" if p["token"] == c["sub"] else ""
            address = f"rtsp://{c['host']}:{p['port']}{p['path']}" if p["path"] else p.get("path_error", "")
            out.append(row(c["id"] or c["host"], f"{p['name']} ({p['token']})", use, describe(p),
                           p["audio"] or "none", address, p["codec_from"]))
    out += ["", "Frame rate and bitrate are the camera's settings (upper limits), not measurements.",
            "", "## Camera models", "",
            row("Make and model", "Cameras", "ONVIF works", "Problems"), "|---|---|---|---|"]
    models: dict[str, list] = {}
    for c in cams:
        models.setdefault(f"{c['manufacturer']} {c['model']}".strip() or "unknown (not read)", []).append(c)
    for model, group in models.items():
        problems = dict.fromkeys(x for c in group for x in [c["reason"], *c["problems"]] if x)
        works = sum(c["status"] == "discovered" for c in group)
        out.append(row(model, len(group), f"{works} of {len(group)}", "; ".join(problems) or "none"))
    return "\n".join(out) + "\n"
