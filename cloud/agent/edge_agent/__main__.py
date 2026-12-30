"""Command line: `python -m edge_agent run|enroll|status|self-test|sample`."""
from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import re
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature

from . import identity as idn
from .api import Api
from .config import Config, load_config
from .errors import AgentError, ApiError, IdentityUnreadable, Unreachable
from .jws import compact_jws, ticket_payload
from .keystore import FileKeyStore, Signer, SoftwareSigner
from .protocol import Timing
from .simple_token import SimpleToken
from .state import POSIX, STATUS_FILE, check_state_dir

log = logging.getLogger("edge_agent")

ENROLL_TIMEOUT = 30


def run(cfg: Config) -> int:
    from .agent import Agent                    # here, so that only `run` needs the websockets package
    agent = Agent(cfg, idn.Identity(cfg.state_dir, FileKeyStore(cfg.state_dir)))
    check_state_dir(cfg.state_dir, writing=True)
    stop = threading.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: stop.set())
    agent.run(stop)
    return 0


def enroll(cfg: Config, register_again: bool, read_code=None, gateway_id: str | None = None) -> int:
    """Register this gateway with the one-time code from the admin. The code is sent once and never kept.

    The code belongs to one gateway id. When registering again, the id in the record is used unless another is given.
    """
    gateway = idn.Identity(cfg.state_dir, FileKeyStore(cfg.state_dir))
    if gateway_id is None:
        try:
            record = gateway.read()
        except IdentityUnreadable:
            if not register_again:
                raise
            record = None
        gateway_id = record.gateway_id if record else None
    if not gateway_id or not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", gateway_id):
        raise AgentError("which gateway is this? Add --gateway-id with the id that the code was made for")
    key = gateway.prepare_key(register_again)
    print(f"server:          {cfg.backend_url}\ngateway id:      {gateway_id}")
    print(f"key fingerprint: {key.kid}\n(compare it with what Vivo Control shows)", flush=True)
    log.info("event=enrolling fingerprint=%s", key.kid)
    code = (read_code or read_code_from_user)().strip()
    if not code:
        raise AgentError("no code given")
    if not re.fullmatch(r"[!-~]+", code):       # nobody sees what was pasted
        raise AgentError("the code has a space or an unreadable character in it. Nothing was sent: run this again")
    print(f"code read ({len(code)} characters), sending it once", flush=True)
    try:
        # A longer wait than usual: a lost answer costs the code.
        kid = Api(cfg.backend_url, timeout=ENROLL_TIMEOUT).enroll(gateway_id, code, key.public_pem)
    except (ApiError, Unreachable) as e:
        log.error("event=enrollment_failed reason=%r", e.full)
        raise AgentError(f"not enrolled: {e.full}. The code may be used up: ask the admin for a new one and run this "
                         "command again") from None
    if kid != key.kid:
        raise AgentError(f"Vivo Control accepted the code, but its answer has {f'the key id {kid}' if kid else 'no key id'}"
                         f" and ours is {key.kid}. The key is kept but not used. Do not run this again: ask the Rails side")
    gateway.activate_pending(key.kid, gateway_id)
    print(f"enrolled as {gateway_id}")
    return 0


def read_code_from_user() -> str:
    """Not an option on the command line: that would leave the code in the shell history."""
    return getpass.getpass("one-time code (not shown): ") if sys.stdin.isatty() else sys.stdin.readline()


def connection_line(state_dir: Path, now: float) -> str:
    """What the running agent last wrote about its connection."""
    try:
        s = json.loads((state_dir / STATUS_FILE).read_bytes())
        since = time.strftime("%Y-%m-%d %H:%M:%S UTC", time.gmtime(s["since"]))
        line = f"{s['state']} since {since}" + (f" ({s['detail']})" if s["detail"] else "")
        old = now - s["updated"]
    except FileNotFoundError:
        return "the agent has not run yet"
    except (OSError, ValueError, KeyError, TypeError):
        return "unknown (status file not readable)"
    if s["state"] != "stopped" and old > 3 * Timing.health_interval:
        line += f"; NOT UP TO DATE: last written {old:.0f} s ago, is the agent running?"
    return line


def status(cfg: Config) -> int:
    state_dir = cfg.state_dir
    if cfg.test_token_file:
        s = SimpleToken(cfg.test_token_file, cfg.test_token_gateway_id).status()
        check_state_dir(state_dir)
        print("status:     TEST ONLY, simple token" + ("" if s.state == idn.ENROLLED else f": {s.state}"))
        print(f"gateway id: {s.gateway_id}")
        if s.detail:
            print(f"detail:     {s.detail}")
        print(f"connection: {connection_line(state_dir, time.time())}")
        return 0 if s.state == idn.ENROLLED else 1
    s = idn.Identity(state_dir, FileKeyStore(state_dir)).status()
    print(f"status:     {s.state}")
    print(f"gateway id: {s.gateway_id or '-'}")
    print(f"key id:     {s.kid or '-'}")
    if s.detail:
        print(f"detail:     {s.detail}")
    print(f"connection: {connection_line(state_dir, time.time())}")
    return 1 if s.state in (idn.KEY_MISSING, idn.UNREADABLE) else 0


def verify(signer: Signer, message: bytes) -> bool:
    raw = signer.sign(message)
    der = encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big"))
    try:
        serialization.load_pem_public_key(signer.public_pem.encode()).verify(der, message, ec.ECDSA(hashes.SHA256()))
    except InvalidSignature:
        return False
    return len(raw) == 64


def self_test(state_dir: Path) -> int:
    """The whole key path on the real disk, with a throw-away key in its own folder. The identity is not touched."""
    check_state_dir(state_dir, writing=True)
    failed = 0

    def check(name: str, ok: bool) -> None:
        nonlocal failed
        failed += not ok
        print(f"{'PASS' if ok else 'FAIL'}  {name}")

    try:
        folder = tempfile.TemporaryDirectory(prefix="self-test-", dir=state_dir)
    except OSError as e:
        raise AgentError(f"cannot write in {state_dir}: {e.strerror}") from None
    with folder as name:
        test_dir = Path(name)
        gateway = idn.Identity(test_dir, FileKeyStore(test_dir))
        key = gateway.prepare_key()
        files = [gateway.keys.path(key.kid), gateway.path]
        check("a key and an identity record can be stored", all(f.is_file() for f in files))
        if POSIX:
            check("only this user can read them (mode 600)", all(f.stat().st_mode & 0o777 == 0o600 for f in files))
        gateway.activate_pending(key.kid, "self-test")
        again = idn.Identity(test_dir, FileKeyStore(test_dir)).signer()
        check("the same key is found again after a restart", again.kid == key.kid)
        check("a signature made with it is valid", verify(again, b"self-test"))
        gateway.keys.delete(key.kid)
        check("a missing key is reported as 'key missing'", gateway.status().state == idn.KEY_MISSING)
        try:
            gateway.prepare_key()
        except AgentError:
            pass
        check("a missing key is not replaced by a new one", not list(test_dir.glob("key-*")))
    check("the throw-away files are deleted", not test_dir.exists())
    print("RESULT:", "FAIL" if failed else "PASS")
    return 1 if failed else 0


def sample() -> int:
    """A throw-away public key and one signed ticket request, so the Rails side can check our signature."""
    signer = SoftwareSigner.generate()          # in memory only; gone when this command ends
    print("Throw-away test key, never enrolled anywhere. The iat is the time this was made.\n")
    print(signer.public_pem)
    print(f"kid: {signer.kid}\n")
    print(f"JWS: {compact_jws(signer, ticket_payload('sample-gateway', time.time()))}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="edge_agent")
    ap.add_argument("command", choices=["run", "enroll", "status", "self-test", "sample"])
    ap.add_argument("--config", default=os.environ.get("EDGE_AGENT_CONFIG", "config.toml"))
    ap.add_argument("--register-again", action="store_true",
                    help="enroll: replace a lost key or an old registration with a new key")
    ap.add_argument("--gateway-id", help="enroll: the id that the one-time code was made for")
    args = ap.parse_args(argv)
    running = args.command == "run"
    logging.basicConfig(level="INFO" if running else "WARNING", stream=sys.stdout if running else sys.stderr,
                        format="%(asctime)s %(levelname)s %(message)s")
    try:
        if args.command == "sample":
            return sample()
        cfg = load_config(args.config)
        if running:
            return run(cfg)
        if args.command == "enroll":
            return enroll(cfg, args.register_again, gateway_id=args.gateway_id)
        if args.command == "status":
            return status(cfg)
        logging.disable(logging.CRITICAL)       # the self-test removes a key on purpose; that is not an alarm
        try:
            return self_test(cfg.state_dir)
        finally:
            logging.disable(logging.NOTSET)
    except AgentError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
