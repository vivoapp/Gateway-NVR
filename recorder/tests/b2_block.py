#!/usr/bin/env python3
"""Cut the gateway's route to Backblaze B2 for a set time, for the cloud uploader's internet-cut tests (M20).

usage (on the gateway):
  sudo tests/b2_block.py block --minutes 10 --dry-run   # show the plan, change nothing
  sudo tests/b2_block.py block --minutes 10             # cut for 10 minutes, then restore by itself
  sudo tests/b2_block.py unblock                        # restore now (also clears a leftover cut)
  sudo tests/b2_block.py status

Only traffic to Backblaze's addresses is dropped. The site's internet, the cameras, recording, live view,
SSH and the VPN are not touched. Tell the group before and after each cut.

How the cut is made:
- The B2 host names come from /etc/vivo/cloud.env: the host of S3_ENDPOINT_URL, and the bucket's own name
  under it (virtual-hosted style). Only those two keys are read. Each name is resolved to all its IPv4 and
  IPv6 addresses.
- One DROP rule per address at the top of OUTPUT (the uploader runs in rootless Docker, whose traffic
  leaves from the host) and of FORWARD (containers behind a bridge), with iptables and ip6tables, each
  marked with the comment vivo-b2-block. DROP, not REJECT: the uploader sees timeouts, as in a real outage.
- Every 30 s the names are resolved again, and a new address is blocked too.

Safety:
- Before the first rule, a systemd timer (vivo-b2-unblock) is set to remove every marked rule 2 minutes
  after the planned end, even if this script is killed. If the timer cannot be set, nothing is blocked.
- Ctrl+C, a closed SSH session and SIGTERM restore the route at once. The rules are not saved, so a
  reboot restores it as well.
- Before the cut, each B2 address and a control address (1.1.1.1:443) must answer; during the cut, no B2
  address may answer and the control address must. After the restore, B2 must answer again.

Every step is written with its UTC time to reports/b2-block-events.jsonl, and each cut gets a short
report in reports/, so the uploader's catch-up can be timed from the exact cut and restore.
"""
import argparse
import json
import os
import shlex
import signal
import socket
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import vivo  # noqa: E402

TAG = "vivo-b2-block"
UNIT = "vivo-b2-unblock"
CHAINS = ("OUTPUT", "FORWARD")
TOOLS = {4: "iptables", 6: "ip6tables"}
CLOUD_ENV = vivo.ETC / "cloud.env"
EVENTS = vivo.REPORTS / "b2-block-events.jsonl"
CONTROL = ("1.1.1.1", 443)
MAX_MINUTES = 26 * 60          # the 24-hour block of the retest plan fits
SAFETY_MARGIN_S = 120
RESOLVE_EVERY_S = 30


class Stop(Exception):
    """Ctrl+C, SIGTERM or a closed SSH session: restore at once."""


def say(text: str) -> None:
    try:
        print(text, flush=True)
    except OSError:            # the terminal went away; the event log still has everything
        pass


def run(cmd: list[str], check: bool = True) -> str:
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)}: {p.stderr.strip() or p.returncode}")
    return p.stdout


def hosts(env: dict) -> list[str]:
    host = urllib.parse.urlparse(env.get("S3_ENDPOINT_URL", "")).hostname
    if not host:
        raise SystemExit(f"S3_ENDPOINT_URL is missing in {CLOUD_ENV}")
    names = [host]
    if env.get("S3_BUCKET"):
        names.append(f"{env['S3_BUCKET']}.{host}".lower())
    return names


def resolve(names: list[str], getaddrinfo=socket.getaddrinfo) -> set[str]:
    addrs = set()
    for name in names:
        try:
            infos = getaddrinfo(name, 443, proto=socket.IPPROTO_TCP)
        except socket.gaierror:
            continue
        addrs.update(info[4][0] for info in infos)
    return addrs


def family(ip: str) -> int:
    return 6 if ":" in ip else 4


def tcp_probe(ip: str, port: int = 443, timeout: float = 3.0) -> bool:
    try:
        with socket.create_connection((ip, port), timeout=timeout):
            return True
    except OSError:
        return False


def log_event(kind: str, **fields) -> dict:
    t = time.time()
    event = {"t": round(t, 3), "utc": vivo.utc(t), "event": kind, **fields}
    vivo.REPORTS.mkdir(exist_ok=True)
    with EVENTS.open("a") as f:
        f.write(json.dumps(event) + "\n")
    return event


class Cutter:
    """The firewall side. Everything that touches the system goes through `run`, so tests can fake it."""

    def __init__(self, run=run, dry: bool = False):
        self.run, self.dry = run, dry

    def change(self, cmd: list[str], check: bool = True) -> str:
        if self.dry:
            say("  would run: " + shlex.join(cmd))
            return ""
        return self.run(cmd, check=check)

    def tagged(self) -> list[tuple[str, list[str]]]:
        found = []
        for tool in TOOLS.values():
            for chain in CHAINS:
                for line in self.run([tool, "-w", "-S", chain], check=False).splitlines():
                    if line.startswith("-A ") and TAG in line:
                        found.append((tool, shlex.split(line)))
        return found

    def add(self, ip: str) -> int:
        """Drop everything to `ip`; returns the number of rules set (an IPv6 rule may fail on a host without IPv6)."""
        n = 0
        for chain in CHAINS:
            cmd = [TOOLS[family(ip)], "-w", "-I", chain, "1", "-d", ip,
                   "-m", "comment", "--comment", TAG, "-j", "DROP"]
            try:
                self.change(cmd)
                n += 1
            except RuntimeError as e:
                if family(ip) == 4:
                    raise
                say(f"  warning: {e}")
        return n

    def remove_all(self) -> int:
        rules = self.tagged()
        for tool, args in rules:
            self.change([tool, "-w", "-D", *args[1:]])
        return len(rules)

    def arm(self, seconds: int, script: Path) -> None:
        self.disarm()
        self.change(["systemd-run", f"--unit={UNIT}", f"--on-active={seconds}s",
                     "--timer-property=AccuracySec=1s", "--description=Restore the route to Backblaze B2",
                     sys.executable, str(script), "unblock", "--reason", "safety timer"])

    def disarm(self) -> None:
        self.change(["systemctl", "stop", f"{UNIT}.timer"], check=False)
        self.change(["systemctl", "reset-failed", f"{UNIT}.timer", f"{UNIT}.service"], check=False)


def block(minutes: float, cutter: Cutter, names: list[str], script: Path, *, resolve_fn=resolve,
          probe=tcp_probe, log=log_event, clock=time.time, sleep=time.sleep, control=CONTROL) -> int:
    if not 0 < minutes <= MAX_MINUTES:
        raise SystemExit(f"--minutes must be above 0 and at most {MAX_MINUTES}")
    if cutter.tagged():
        raise SystemExit("a B2 cut is already active: run `tests/b2_block.py unblock` first")
    addrs = resolve_fn(names)
    if not addrs:
        raise SystemExit(f"could not resolve {', '.join(names)}")
    say(f"B2 names: {', '.join(names)}")
    say(f"addresses: {', '.join(sorted(addrs))}")

    before = {ip: probe(ip) for ip in sorted(addrs)}
    control_before = probe(*control)
    say("before the cut: " + ", ".join(f"{ip} {'answers' if ok else 'no answer'}" for ip, ok in before.items())
        + f"; control {control[0]} {'answers' if control_before else 'no answer'}")
    if not any(ok for ip, ok in before.items() if family(ip) == 4):
        raise SystemExit("no B2 address answers before the cut, so the route is already down: nothing changed")

    seconds = int(minutes * 60)
    if cutter.dry:
        say(f"plan: cut for {seconds} s, safety timer at {seconds + SAFETY_MARGIN_S} s")
        cutter.arm(seconds + SAFETY_MARGIN_S, script)
        for ip in sorted(addrs):
            cutter.add(ip)
        cutter.remove_all()
        return 0

    try:
        cutter.arm(seconds + SAFETY_MARGIN_S, script)
    except RuntimeError as e:
        raise SystemExit(f"could not set the safety timer, nothing blocked: {e}")

    def stop(signum, _frame):
        raise Stop(signal.Signals(signum).name)

    old = {s: signal.signal(s, stop) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)}
    reason, ok, t_cut = "planned end", True, None
    try:
        rules = sum(cutter.add(ip) for ip in sorted(addrs))
        t_cut = clock()
        log("cut", minutes=minutes, names=names, addresses=sorted(addrs), rules=rules)
        say(f"CUT at {vivo.utc(t_cut)}: {rules} rules, planned end {vivo.utc(t_cut + seconds)}")

        during = {ip: probe(ip) for ip in sorted(addrs)}
        leaks = [ip for ip, answered in during.items() if answered]
        control_during = probe(*control)
        log("check", b2_answering=leaks, control=control_during)
        if leaks:
            ok, reason = False, f"B2 still answers on {', '.join(leaks)}"
            say(f"FAIL: {reason}; restoring")
            return 1
        say(f"check: no B2 address answers; control {control[0]} "
            f"{'answers' if control_during else 'does NOT answer (the rest of the internet may be down)'}")

        end = t_cut + seconds
        while (left := end - clock()) > 0:
            sleep(min(RESOLVE_EVERY_S, left))
            for ip in sorted(resolve_fn(names) - addrs):
                rules += cutter.add(ip)
                addrs.add(ip)
                log("added", address=ip)
                say(f"new B2 address {ip} blocked too")
        return 0
    except Stop as e:
        reason = f"stopped early ({e})"
        return 0
    finally:
        for s in old:                          # a second Ctrl+C must not stop the cleanup half way
            signal.signal(s, signal.SIG_IGN)
        removed = cutter.remove_all()
        t_restore = clock()
        cutter.disarm()
        for s, h in old.items():
            signal.signal(s, h)
        back = any(probe(ip) for ip in sorted(addrs) if family(ip) == 4)
        log("restore", reason=reason, rules_removed=removed, b2_answers=back,
            seconds=round(t_restore - t_cut, 1) if t_cut else 0)
        say(f"RESTORED at {vivo.utc(t_restore)} ({reason}), {removed} rules removed, "
            f"B2 {'answers again' if back else 'does NOT answer yet'}")
        if t_cut:
            report(names, sorted(addrs), t_cut, t_restore, reason, ok and back)


def report(names: list[str], addrs: list[str], t_cut: float, t_restore: float, reason: str, passed: bool) -> None:
    md = ["# Backblaze B2 cut", "",
          "| | |", "|---|---|",
          f"| Cut | {vivo.utc(t_cut)} |",
          f"| Restored | {vivo.utc(t_restore)} |",
          f"| Length | {t_restore - t_cut:.0f} s |",
          f"| Ended by | {reason} |",
          f"| B2 names | {', '.join(names)} |",
          f"| Addresses blocked | {', '.join(addrs)} |",
          f"| Checks | {'PASS' if passed else '**FAIL**'} (B2 dropped during the cut, back after it) |",
          "", f"Events: {EVENTS}"]
    try:
        say("report: " + str(vivo.write_report("b2-block", "\n".join(md) + "\n")))
    except OSError as e:
        say(f"report not written: {e}")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    b = sub.add_parser("block")
    b.add_argument("--minutes", type=float, required=True)
    b.add_argument("--dry-run", action="store_true")
    u = sub.add_parser("unblock")
    u.add_argument("--reason", default="manual")
    sub.add_parser("status")
    a = ap.parse_args()

    dry = getattr(a, "dry_run", False)
    if not dry and a.mode != "status" and os.geteuid() != 0:
        raise SystemExit("run it with sudo")
    cutter = Cutter(dry=dry)
    script = Path(__file__).resolve()

    if a.mode == "status":
        rules = cutter.tagged()
        say(f"{len(rules)} B2 rules active" + "".join(f"\n  {t} {shlex.join(r)}" for t, r in rules))
        say(run(["systemctl", "list-timers", f"{UNIT}.timer", "--no-pager"], check=False).strip())
        return 0
    if a.mode == "unblock":
        removed = cutter.remove_all()
        cutter.disarm()
        log_event("restore", reason=a.reason, rules_removed=removed)
        say(f"{removed} B2 rules removed")
        return 0
    if not dry and not script.is_file():
        raise SystemExit("run it from its file on the gateway (the safety timer calls it again)")
    return block(a.minutes, cutter, hosts(vivo.read_env(CLOUD_ENV)), script)


if __name__ == "__main__":
    sys.exit(main())
