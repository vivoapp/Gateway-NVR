"""Unit tests for tests/b2_block.py with a fake firewall, clock and network.

usage: python3 -m unittest discover -s tests/unit -v
"""
import signal
import socket
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import b2_block as bb  # noqa: E402

V4 = ["149.137.136.9", "149.137.137.254"]
V6 = ["2605:72c0:6fc:b3::b005:1"]
SCRIPT = Path("/opt/vivo-gateway/tests/b2_block.py")


class FakeFirewall:
    """Keeps iptables/ip6tables rules per chain and answers -I, -D and -S like the real tools."""

    def __init__(self, fail_timer=False, no_ipv6=False):
        self.rules = {(t, c): [] for t in bb.TOOLS.values() for c in bb.CHAINS}
        self.calls, self.fail_timer, self.no_ipv6 = [], fail_timer, no_ipv6
        self.timer_armed = False

    def __call__(self, cmd, check=True):
        self.calls.append(cmd)
        tool = cmd[0]
        if tool == "systemd-run":
            if self.fail_timer:
                raise RuntimeError("systemd-run: failed")
            self.timer_armed = True
            return ""
        if tool == "systemctl":
            if "stop" in cmd:
                self.timer_armed = False
            return ""
        if tool == "ip6tables" and self.no_ipv6 and "-I" in cmd:
            raise RuntimeError("ip6tables: no IPv6")
        op = cmd[2]
        if op == "-S":
            return "\n".join([f"-P {cmd[3]} ACCEPT"]       # nf_tables prints the comment in quotes
                             + [f"-A {cmd[3]} {r}".replace(f"--comment {bb.TAG}", f'--comment "{bb.TAG}"')
                                for r in self.rules[(tool, cmd[3])]]
                             + [f"-A {cmd[3]} -j ufw-before-output"])
        if op == "-I":
            self.rules[(tool, cmd[3])].insert(0, " ".join(cmd[5:]).replace("-d " + cmd[6], "-d " + cmd[6] + ("/32" if ":" not in cmd[6] else "/128")))
            return ""
        if op == "-D":
            self.signal_during_cleanup = signal.getsignal(signal.SIGINT)
            rule = " ".join(cmd[4:])
            self.rules[(tool, cmd[3])].remove(rule)
            return ""
        raise AssertionError(cmd)

    def blocked(self):
        out = set()
        for (tool, chain), rules in self.rules.items():
            for r in rules:
                out.add((tool, chain, r.split()[1].split("/")[0]))
        return out

    def count(self):
        return sum(len(r) for r in self.rules.values())


class Net:
    """B2 addresses answer unless the fake firewall drops them; the control address always answers."""

    def __init__(self, fw, leak=None, down=False):
        self.fw, self.leak, self.down = fw, leak, down

    def probe(self, ip, port=443):
        if self.down and ip != bb.CONTROL[0]:
            return False
        if ip == bb.CONTROL[0]:
            return True
        if ip == self.leak:
            return True
        if self.fw.no_ipv6 and ":" in ip:      # a host without IPv6 cannot reach a v6 address at all
            return False
        return not any(a == ip for _, _, a in self.fw.blocked())


class Clock:
    def __init__(self, interrupt_after=None):
        self.t, self.sleeps, self.interrupt_after = 1_000_000.0, 0, interrupt_after

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps += 1
        if self.interrupt_after and self.sleeps > self.interrupt_after:
            raise bb.Stop("SIGINT")
        self.t += s


def run_block(fw, minutes=5, resolve=None, net=None, clock=None, dry=False):
    clock = clock or Clock()
    net = net or Net(fw)
    events = []
    rc = bb.block(minutes, bb.Cutter(run=fw, dry=dry), ["s3.example.com"], SCRIPT,
                  resolve_fn=resolve or (lambda names: set(V4 + V6)), probe=net.probe,
                  log=lambda kind, **f: events.append((kind, f)), clock=clock.now, sleep=clock.sleep)
    return rc, events, clock


class B2BlockTest(unittest.TestCase):
    def setUp(self):
        self._report, self._say = bb.report, bb.say
        bb.report = lambda *a, **k: None       # no report files from the unit tests
        bb.say = lambda text: None

    def tearDown(self):
        bb.report, bb.say = self._report, self._say

    def test_hosts_from_cloud_env(self):
        env = {"S3_ENDPOINT_URL": "https://s3.us-east-005.backblazeb2.com", "S3_BUCKET": "Vivocontrol"}
        self.assertEqual(bb.hosts(env), ["s3.us-east-005.backblazeb2.com", "vivocontrol.s3.us-east-005.backblazeb2.com"])
        with self.assertRaises(SystemExit):
            bb.hosts({})

    def test_resolve_keeps_v4_and_v6_and_skips_unknown_names(self):
        def gai(name, port, proto=0):
            if name == "missing":
                raise socket.gaierror("no")
            return [(socket.AF_INET, 1, 6, "", (V4[0], 443)), (socket.AF_INET6, 1, 6, "", (V6[0], 443, 0, 0))]
        self.assertEqual(bb.resolve(["x", "missing"], getaddrinfo=gai), {V4[0], V6[0]})

    def test_cut_blocks_every_address_in_both_chains_then_restores(self):
        fw = FakeFirewall()
        rc, events, clock = run_block(fw, minutes=5)
        self.assertEqual(rc, 0)
        kinds = [k for k, _ in events]
        self.assertEqual(kinds, ["cut", "check", "restore"])
        cut = events[0][1]
        self.assertEqual(cut["rules"], 6)                      # 3 addresses x OUTPUT and FORWARD
        self.assertEqual(events[1][1]["b2_answering"], [])
        self.assertEqual(events[2][1]["reason"], "planned end")
        self.assertEqual(events[2][1]["rules_removed"], 6)
        self.assertTrue(events[2][1]["b2_answers"])
        self.assertEqual(fw.count(), 0)                        # nothing left behind
        self.assertFalse(fw.timer_armed)
        self.assertGreaterEqual(clock.t - 1_000_000.0, 300)
        inserted = [c for c in fw.calls if "-I" in c]
        self.assertTrue(all(c[3] in bb.CHAINS and c[4] == "1" and bb.TAG in c and c[-1] == "DROP" for c in inserted))
        self.assertEqual({c[0] for c in inserted if ":" in c[6]}, {"ip6tables"})
        self.assertEqual({c[0] for c in inserted if ":" not in c[6]}, {"iptables"})

    def test_safety_timer_is_set_before_the_first_rule(self):
        fw = FakeFirewall()
        run_block(fw)
        first_timer = next(i for i, c in enumerate(fw.calls) if c[0] == "systemd-run")
        first_rule = next(i for i, c in enumerate(fw.calls) if "-I" in c)
        self.assertLess(first_timer, first_rule)
        timer = fw.calls[first_timer]
        self.assertIn(f"--on-active={300 + bb.SAFETY_MARGIN_S}s", timer)
        self.assertEqual(timer[-4:], [str(SCRIPT), "unblock", "--reason", "safety timer"])

    def test_no_timer_means_no_cut(self):
        fw = FakeFirewall(fail_timer=True)
        with self.assertRaises(SystemExit):
            run_block(fw)
        self.assertEqual(fw.count(), 0)
        self.assertFalse(any("-I" in c for c in fw.calls))

    def test_refuses_while_a_cut_is_active(self):
        fw = FakeFirewall()
        fw.rules[("iptables", "OUTPUT")].append(f"-d {V4[0]}/32 -m comment --comment {bb.TAG} -j DROP")
        with self.assertRaises(SystemExit):
            run_block(fw)
        self.assertFalse(any(c[0] == "systemd-run" for c in fw.calls))

    def test_refuses_when_b2_is_already_unreachable(self):
        fw = FakeFirewall()
        with self.assertRaises(SystemExit):
            run_block(fw, net=Net(fw, down=True))
        self.assertFalse(any(c[0] == "systemd-run" or "-I" in c for c in fw.calls))

    def test_minutes_out_of_range(self):
        for m in (0, -1, bb.MAX_MINUTES + 1):
            with self.assertRaises(SystemExit):
                run_block(FakeFirewall(), minutes=m)

    def test_ctrl_c_restores_at_once(self):
        fw = FakeFirewall()
        rc, events, clock = run_block(fw, minutes=60, clock=Clock(interrupt_after=2))
        self.assertEqual(rc, 0)
        self.assertEqual(events[-1][0], "restore")
        self.assertIn("stopped early", events[-1][1]["reason"])
        self.assertEqual(fw.count(), 0)
        self.assertFalse(fw.timer_armed)

    def test_a_leaking_address_fails_and_restores(self):
        fw = FakeFirewall()
        rc, events, _ = run_block(fw, net=Net(fw, leak=V4[1]))
        self.assertEqual(rc, 1)
        self.assertEqual(events[1][1]["b2_answering"], [V4[1]])
        self.assertIn("still answers", events[-1][1]["reason"])
        self.assertEqual(fw.count(), 0)

    def test_new_address_during_the_cut_is_blocked_too(self):
        fw = FakeFirewall()
        calls = {"n": 0}

        def resolve(names):
            calls["n"] += 1
            return set(V4 + V6) | ({"149.137.140.9"} if calls["n"] > 2 else set())
        rc, events, _ = run_block(fw, minutes=3, resolve=resolve)
        self.assertEqual(rc, 0)
        added = [f for k, f in events if k == "added"]
        self.assertEqual(added, [{"address": "149.137.140.9"}])
        self.assertTrue(any("-I" in c and "149.137.140.9" in c for c in fw.calls))
        self.assertEqual(fw.count(), 0)

    def test_host_without_ipv6_still_cuts_ipv4(self):
        fw = FakeFirewall(no_ipv6=True)
        rc, events, _ = run_block(fw)
        self.assertEqual(rc, 0)
        self.assertEqual(events[0][1]["rules"], 4)
        self.assertEqual(fw.count(), 0)

    def test_remove_all_deletes_only_marked_rules(self):
        fw = FakeFirewall()
        fw.rules[("iptables", "OUTPUT")] = [f"-d {V4[0]}/32 -m comment --comment {bb.TAG} -j DROP",
                                           "-d 10.0.0.1/32 -j DROP"]
        fw.rules[("ip6tables", "FORWARD")] = [f"-d {V6[0]}/128 -m comment --comment {bb.TAG} -j DROP"]
        self.assertEqual(bb.Cutter(run=fw).remove_all(), 2)
        self.assertEqual(fw.rules[("iptables", "OUTPUT")], ["-d 10.0.0.1/32 -j DROP"])
        self.assertEqual(fw.count(), 1)

    def test_ctrl_c_is_ignored_while_the_rules_are_removed(self):
        fw = FakeFirewall()
        run_block(fw)
        self.assertEqual(fw.signal_during_cleanup, signal.SIG_IGN)
        self.assertIsNot(signal.getsignal(signal.SIGINT), signal.SIG_IGN)   # handlers are put back after

    def test_dry_run_changes_nothing(self):
        fw = FakeFirewall()
        rc, events, clock = run_block(fw, dry=True)
        self.assertEqual(rc, 0)
        self.assertEqual(events, [])
        self.assertEqual(clock.sleeps, 0)
        self.assertTrue(all(c[2] == "-S" for c in fw.calls if c[0] in bb.TOOLS.values()))
        self.assertFalse(any(c[0] in ("systemd-run", "systemctl") for c in fw.calls))


if __name__ == "__main__":
    unittest.main()
