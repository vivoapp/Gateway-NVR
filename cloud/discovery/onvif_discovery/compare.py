"""Compare a scan with what the gateway developer configured by hand in cameras.yaml (the M4 acceptance point)."""
from __future__ import annotations

from .output import row

# What ONVIF can tell. id, name, credentials and notes are choices of a person, not facts from the camera.
FIELDS = {"port": 554, "main_path": "", "sub_path": "", "hwaccel": "", "audio": "aac", "model": "", "firmware": ""}


def compare(result: dict, inventory: dict) -> tuple[str, bool]:
    """(report, everything matches)."""
    scanned = {c["host"]: c for c in result["cameras"]}
    out = [row("Camera", "Address", "Result", "Differences"), "|---|---|---|---|"]
    good = True
    for want in inventory["cameras"]:
        host = str(want["host"])
        cam = scanned.get(host)
        if cam is None or not cam["entry"]:
            why = f"{cam['status']}: {cam['reason']}" if cam else "not in the scan"
            out.append(row(want["id"], host, "FAIL", why))
            good = False
            continue
        site_default = inventory["site"].get("hwaccel", "")
        differences = []
        for key, default in FIELDS.items():
            default = site_default if key == "hwaccel" else default
            configured, seen = want.get(key, default), cam["entry"].get(key, default)
            if configured != seen:
                differences.append(f"{key}: cameras.yaml has {configured!r}, the camera says {seen!r}")
        good = good and not differences
        out.append(row(want["id"], host, "FAIL" if differences else "PASS", "; ".join(differences) or "none"))
    hosts = {str(c["host"]) for c in inventory["cameras"]}
    for cam in result["cameras"]:
        if cam["host"] not in hosts:
            out.append(row(cam["id"] or "unknown", cam["host"], "not in cameras.yaml", cam["status"]))
    passed = sum("| PASS |" in line for line in out)
    out += ["", f"{passed} of {len(inventory['cameras'])} cameras match in: {', '.join(FIELDS)}."]
    return "\n".join(out) + "\n", good and bool(inventory["cameras"])
