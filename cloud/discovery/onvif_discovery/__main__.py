"""Command line: `python3 -m onvif_discovery scan|compare` (see README.md)."""
from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import sys
from pathlib import Path

from . import __version__, inventory, output
from .compare import compare
from .credentials import Secrets, SecretsError
from .scanner import FOUND, MISSING, Options, scan

ETC = Path(os.environ.get("VIVO_ETC", "/etc/vivo"))
CAMERAS = Path(os.environ.get("VIVO_INVENTORY", "/opt/vivo-gateway/cameras.yaml"))


def addresses(value: str) -> list[str]:
    try:
        return [str(ipaddress.IPv4Address(a.strip())) for a in value.split(",")]
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None


def network(value: str) -> str:
    try:
        net = ipaddress.IPv4Network(value)
    except ValueError as e:
        raise argparse.ArgumentTypeError(str(e)) from None
    if net.prefixlen < 22 or not net.is_private:
        raise argparse.ArgumentTypeError("give a private network of at most 1022 addresses (/22 or smaller)")
    return str(net)


def login_name(value: str) -> str:
    if not re.fullmatch(r"[A-Z][A-Z0-9_]{0,31}", value):       # the rule of recorder/tools/gen_config.py
        raise argparse.ArgumentTypeError("give the login's NAME from the secrets file, for example VIVOCAM")
    return value


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="onvif_discovery", description="Find ONVIF cameras (Vivo CAM module M4). "
                                 "Read only: no camera and no recorder file is changed.")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="command", required=True)
    s = sub.add_parser("scan", help="find the cameras and describe them")
    s.add_argument("--cameras", type=Path, help=f"the recorder's camera list (default {CAMERAS})")
    s.add_argument("--secrets", type=Path, default=ETC / "secrets.env", help="the recorder's secrets file")
    s.add_argument("--hosts", type=addresses, default=[], help="more camera addresses to read, comma separated")
    s.add_argument("--credentials", type=login_name, help="login name for --hosts, e.g. VIVOCAM")
    s.add_argument("--subnet", type=network, help="also look at every address, e.g. 192.168.30.0/24")
    s.add_argument("--interface", type=lambda v: addresses(v)[0],
                   help="our own address on the camera network (default: the system's choice)")
    s.add_argument("--no-multicast", action="store_true", help="only ask known addresses directly")
    s.add_argument("--no-login", action="store_true", help="only see who is there; the secrets file is not read")
    s.add_argument("--port", type=int, default=80, help="ONVIF port of cameras that do not answer discovery")
    s.add_argument("--timeout", type=float, default=8, help="seconds to wait for each answer")
    s.add_argument("--all", action="store_true", help="also write entries for cameras already in the list")
    s.add_argument("--out", type=Path, help="folder for results.md, results.json and cameras.discovered.yaml")
    c = sub.add_parser("compare", help="compare a saved scan with cameras.yaml")
    c.add_argument("results", type=Path, help="results.json of a scan")
    c.add_argument("--cameras", type=Path, default=CAMERAS)
    return ap


def main(argv=None) -> int:
    """Exit code: 0 all good, 1 a camera is missing, incomplete or different, 2 the command could not run."""
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")               # a camera's name must not break a plain terminal
    args = parser().parse_args(argv)
    try:
        return run_compare(args) if args.command == "compare" else run_scan(args)
    except (inventory.InventoryError, SecretsError, OSError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2


def run_compare(args) -> int:
    try:
        result = json.loads(args.results.read_text(encoding="utf-8"))
        report, good = compare(result, inventory.load(args.cameras))
    except (ValueError, KeyError, TypeError):
        print(f"ERROR: {args.results} is not a results.json of a scan", file=sys.stderr)
        return 2
    print(report)
    return 0 if good else 1


def run_scan(args) -> int:
    cameras = {"site": {}, "cameras": []}
    if args.cameras or CAMERAS.exists():
        cameras = inventory.load(args.cameras or CAMERAS)
    else:
        print(f"note: no camera list at {CAMERAS}; every camera counts as new", file=sys.stderr)
    secrets = Secrets() if args.no_login else Secrets.load(args.secrets)
    result = secrets.redact(scan(Options(
        inventory=cameras, secrets=secrets, hosts=args.hosts, credentials=args.credentials or "",
        subnet=args.subnet or "",
        multicast=not args.no_multicast, interface=args.interface or "", login=not args.no_login, port=args.port,
        timeout=args.timeout)))
    report, entries = output.table(result), output.yaml_entries(result, args.all)
    print(report)
    if entries:
        print("## Entries for cameras.yaml (check them, then add them by hand)\n\n```yaml\n" + entries + "```")
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
        for name, content in (("results.md", report), ("cameras.discovered.yaml", entries or output.why_no_entries(result)),
                              ("results.json", json.dumps(result, indent=2, ensure_ascii=False) + "\n")):
            (args.out / name).write_text(content, encoding="utf-8")
        print(f"wrote results.md, results.json and cameras.discovered.yaml to {args.out}")
    if not args.subnet:
        print("hint: only listed cameras were asked directly; use --subnet to find others "
              "(for example --subnet 192.168.30.0/24)", file=sys.stderr)
    if not result["cameras"]:
        print("no camera found, and none was expected", file=sys.stderr)
        return 1
    bad = {MISSING} if args.no_login else {c["status"] for c in result["cameras"]} - {FOUND}
    return 1 if any(c["status"] in bad for c in result["cameras"]) else 0


if __name__ == "__main__":
    sys.exit(main())
