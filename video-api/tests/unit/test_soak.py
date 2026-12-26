"""The 72-hour test's pass/fail rules (tests/soak72.py), on made-up logs."""
from __future__ import annotations

import importlib.util
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("soak72", ROOT / "tests" / "soak72.py")
soak = importlib.util.module_from_spec(spec)
spec.loader.exec_module(soak)

H = 3600.0
START, END = 0.0, 72 * H
EVENTS = [{"kind": "api_restart", "start": 6 * H, "end": 6 * H + 12, "recording_back_s": 0.0, "features_back_s": 20.0},
          {"kind": "stack_restart", "start": 12.5 * H, "end": 12.5 * H + 25, "recording_back_s": 31.0, "features_back_s": 40.0}]


def samples(mem_late: float = 300.0, cpu: float = 50.0):
    out = []
    t = 0.0
    while t < END:
        mem = 300.0 if t < 60 * H else mem_late
        out.append({"t": t, "cpu": cpu, "mem": {"frigate": mem, "video-api": 80.0}})
        t += 60
    return out


def test_gaps_during_planned_restarts_do_not_count():
    gaps = [(12.5 * H - 2, 12.5 * H + 40), (30 * H, 30 * H + 8), (40 * H, 40 * H + 15)]
    assert soak.gaps_outside(gaps, EVENTS) == [(40 * H, 40 * H + 15)]


def test_actions_in_restart_windows_are_not_counted():
    actions = [{"t": 6 * H + 30, "ok": False}, {"t": 7 * H, "ok": True}, {"t": 8 * H, "ok": True, "skipped": True}]
    assert soak.success_rate(actions, EVENTS) == (1, 1)


def test_memory_growth_and_cpu():
    grew = soak.memory_growth(samples(mem_late=350.0), START, END)
    assert grew["frigate"] == (300.0, 350.0, 1.167) and grew["video-api"][2] == 1.0
    assert soak.cpu_peak_5min(samples(cpu=50.0)) == 50.0
    s = samples(cpu=50.0)
    for x in s[100:106]:
        x["cpu"] = 95.0
    assert soak.cpu_peak_5min(s) >= 85


def test_program_memory_leaves_out_file_cache():
    mb = 2 ** 20
    # cgroup v2: anon is the program; active file cache (video just written) is left out
    v2 = {"usage": 900 * mb, "stats": {"anon": 120 * mb, "file": 760 * mb, "active_file": 500 * mb, "inactive_file": 260 * mb}}
    assert soak.program_memory(v2) == (120.0, 640.0)
    # cgroup v1 names
    v1 = {"usage": 700 * mb, "stats": {"total_rss": 90 * mb, "total_inactive_file": 100 * mb}}
    assert soak.program_memory(v1) == (90.0, 600.0)
    # nothing to tell them apart: the old measure for both
    assert soak.program_memory({"usage": 50 * mb, "stats": {}}) == (50.0, 50.0)


def test_file_cache_growth_no_longer_fails_the_memory_check():
    """Dec 2026 run: the cache grew with recording (1.11x), the program did not (0.99x)."""
    s = samples()
    for x in s:
        x["mem"]["substream"] = 100.0 if x["t"] < 60 * H else 99.0
        x["mem_with_cache"] = {"substream": 500.0 if x["t"] < 60 * H else 555.0}
    checks = dict((n, ok) for n, ok, _ in soak.evaluate(EVENTS, [{"t": 0.0, "ok": True}], s, {}, START, END))
    assert checks["memory: last 12 h within 10% of hours 12 to 24"]


def state(**kw):
    return dict({"start": 0.0, "last": 36 * H - 30, "boot_id": "aaa", "reboot_plan": 36 * H}, **kw)


def test_short_planned_reboot_is_found_by_the_boot_id():
    """Dec 2 2026: the gateway was back in under 3 minutes, so the old 3-cycle rule missed the reboot."""
    ev = soak.resume_event(state(), now=36 * H + 100, boot="bbb", booted_at=36 * H + 40)
    assert ev["kind"] == "reboot" and ev["planned"] is True and ev["start"] == 36 * H - 30


def test_reboot_far_from_the_plan_is_not_planned():
    ev = soak.resume_event(state(last=50 * H), now=50 * H + 90, boot="bbb", booted_at=50 * H + 40)
    assert ev["kind"] == "reboot" and ev["planned"] is False
    ev = soak.resume_event(state(reboot_plan=None), now=36 * H + 100, boot="bbb", booted_at=36 * H + 40)
    assert ev["planned"] is False


def test_same_boot_pause_is_the_test_not_the_gateway():
    assert soak.resume_event(state(), now=36 * H, boot="aaa", booted_at=0.0) is None
    ev = soak.resume_event(state(), now=36 * H + 600, boot="aaa", booted_at=0.0)
    assert ev["kind"] == "test_paused" and ev["planned"] is False


def test_old_state_without_boot_id_keeps_the_old_rule():
    old = {"start": 0.0, "last": 36 * H - 30}
    assert soak.resume_event(old, now=36 * H + 100, boot="bbb", booted_at=None) is None
    ev = soak.resume_event(old, now=36 * H + 300, boot="bbb", booted_at=None)
    assert ev["kind"] == "reboot" and ev["planned"] is True


def test_unplanned_events_excuse_nothing():
    unplanned = {"kind": "reboot", "start": 50 * H, "end": 50 * H + 90, "planned": False}
    gaps = {"cam01": [(50 * H + 5, 50 * H + 80)]}
    actions = [{"t": t * 60.0, "ok": True} for t in range(1000)]
    checks = dict((n, ok) for n, ok, _ in soak.evaluate(EVENTS + [unplanned], actions, samples(), gaps, START, END))
    assert not checks["no recording gap over 10 s outside planned restarts"]
    assert checks["recording back within 60 s after each restart"]           # not timed, so not slow
    planned = dict(unplanned, planned=True, recording_back_s=27.0, features_back_s=40.0)
    checks = dict((n, ok) for n, ok, _ in soak.evaluate(EVENTS + [planned], actions, samples(), gaps, START, END))
    assert checks["no recording gap over 10 s outside planned restarts"]


def test_evaluate_pass_and_fail():
    actions = [{"t": t * 60.0, "ok": True} for t in range(1000)]
    checks = soak.evaluate(EVENTS, actions, samples(), {"cam01": []}, START, END)
    assert all(ok for _, ok, _ in checks), checks
    slow = [dict(EVENTS[0], recording_back_s=75.0)]
    checks = dict((n, ok) for n, ok, _ in soak.evaluate(slow, actions, samples(mem_late=340.0), {"cam01": [(50 * H, 50 * H + 30)]}, START, END))
    assert not checks["no recording gap over 10 s outside planned restarts"]
    assert not checks["recording back within 60 s after each restart"]
    assert not checks["memory: last 12 h within 10% of hours 12 to 24"]
