"""Configuration loading (TOML)."""
from __future__ import annotations

import os
import re
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from .errors import ConfigError

DEFAULT_STATE_DIR = "/data/vivo-agent"
DEFAULT_HEALTH_URL = "http://127.0.0.1:9101/health"
DEFAULT_HEALTH_ACTION = "health"
_ACTION = re.compile(r"[a-z][a-z0-9_]*")            # it is the name of a Ruby method
KNOWN = {"agent": {"state_dir", "rotation_days"}, "backend": {"url", "channel"}, "health": {"url", "action"},
         "test_token": {"file", "gateway_id"}}
LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


@dataclass(frozen=True)
class Config:
    state_dir: Path
    backend_url: str
    channel: str | None = None                  # needed by `run` only
    health_url: str = DEFAULT_HEALTH_URL
    health_action: str = DEFAULT_HEALTH_ACTION
    rotation_days: float = 90.0
    test_token_file: Path | None = None         # test only, see simple_token.py
    test_token_gateway_id: str | None = None


def check_url(name: str, url, encrypted: bool = True) -> str:
    """The address without a trailing slash. `encrypted`: refuse what would leave this machine as plain http."""
    if not isinstance(url, str) or not url:
        raise ConfigError(f"no address: set {name} in the config file")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port                              # raises when the port is not a number
    except ValueError:
        raise ConfigError(f"{name} is not a valid address") from None
    if parts.username is not None or parts.password is not None or parts.query or parts.fragment:
        raise ConfigError(f"{name} must not contain a login, a query or a fragment")        # value not shown
    if not host or parts.scheme not in ("http", "https"):
        raise ConfigError(f"{name} must be a full http(s) address: {url}")
    if encrypted and parts.scheme != "https" and host not in LOCAL_HOSTS:
        raise ConfigError(f"{name} must start with https:// (http only for this machine itself): {url}")
    return url.rstrip("/")


def load_config(path: str | os.PathLike) -> Config:
    try:
        with open(path, "rb") as f:
            raw = tomllib.load(f)
    except OSError as e:
        raise ConfigError(f"cannot read the config file {path}: {e.strerror}") from None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        raise ConfigError(f"{path} is not valid TOML: {e}") from None
    # A misspelled or removed setting must not be silently ignored.
    unknown = [k for k in raw if k not in KNOWN]
    for section, names in KNOWN.items():
        values = raw.get(section, {})
        if not isinstance(values, dict):
            raise ConfigError(f"[{section}] in {path} must be a section")
        unknown += [f"{section}.{k}" for k in values if k not in names]
    if unknown:
        raise ConfigError(f"unknown setting(s) in {path}: {', '.join(sorted(unknown))}")
    agent, backend, health = raw.get("agent", {}), raw.get("backend", {}), raw.get("health", {})
    state_dir = agent.get("state_dir", DEFAULT_STATE_DIR)
    if not isinstance(state_dir, str) or not state_dir:
        raise ConfigError("agent.state_dir must be a folder")
    days = agent.get("rotation_days", Config.rotation_days)
    if isinstance(days, bool) or not isinstance(days, (int, float)) or not days >= 1:
        raise ConfigError("agent.rotation_days must be 1 or more")
    channel = backend.get("channel")
    if channel is not None and (not isinstance(channel, str) or not channel):
        raise ConfigError("backend.channel must be the name of the Action Cable channel")
    action = health.get("action", DEFAULT_HEALTH_ACTION)
    if not isinstance(action, str) or not _ACTION.fullmatch(action):
        raise ConfigError("health.action must be the name of a channel action, like \"health\"")
    base = Path(path).resolve().parent                          # relative paths start here, as in the uploader
    token = raw.get("test_token")
    if token is not None and not all(isinstance(token.get(k), str) and token[k] for k in ("file", "gateway_id")):
        raise ConfigError("[test_token] needs both file (the path, never the token itself) and gateway_id")
    return Config(
        state_dir=base / state_dir,
        backend_url=check_url("backend.url", backend.get("url")),
        channel=channel,
        health_url=check_url("health.url", health.get("url", DEFAULT_HEALTH_URL), encrypted=False),
        health_action=action,
        rotation_days=float(days),
        test_token_file=base / token["file"] if token else None,
        test_token_gateway_id=token["gateway_id"] if token else None)
