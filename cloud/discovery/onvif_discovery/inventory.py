"""The recorder's camera list (cameras.yaml, M3). Only read, never written."""
from __future__ import annotations

from pathlib import Path

import yaml


class InventoryError(Exception):
    pass


def load(path: Path) -> dict:
    """{"site": {...}, "cameras": [...]} from cameras.yaml."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as e:
        raise InventoryError(f"cannot read {path}: {type(e).__name__}") from None
    cameras = data.get("cameras") if isinstance(data, dict) else None
    if not isinstance(cameras, list) or not all(isinstance(c, dict) and c.get("id") and c.get("host") for c in cameras):
        raise InventoryError(f"{path}: needs a 'cameras' list where every camera has an id and a host")
    return {"site": data.get("site") or {}, "cameras": cameras}
