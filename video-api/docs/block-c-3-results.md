# Block C, milestone "M15, M18": results

Status (Dec 14, 2026): **M15 and M18 pass on the Vivo reference gateway, every row.** Live view passed
on the gateway over the VPN, under load with 10 cameras and 10 viewers, from outside the site through
Vivo's TURN server from a computer and from a phone on mobile data (Dec 7), and from outside the site
directly, without a port forward on the office router (Dec 14), with packet captures of the path.
**The 72-hour test** ran from Nov 30 to Dec 3: 4 of its 6 checks passed, and the 2 fails are
explained below (a planned reboot the script did not mark as planned, one camera restarting by itself,
and a memory measure that counted Linux's file cache).

Where it was tested:
- **Lab** (Nov 8): Frigate 0.18.0 and go2rtc 1.9.14 with four fake cameras; the substream was the
  H.264 one planned for live view (640x360, 15 fps, a keyframe every second).
- **Gateway** (Nov 23 to Dec 3): the reference N150 (vivo-n150) with its 10 cameras and real
  recordings, reached from the workstation in Korea over the lab VPN (about 340 ms round trip). The
  substream is H.264 on all 10 cameras since Nov 26.
- **Remote** (Dec 7 and Dec 14): Vivo's AWS test server (us-east-2) ran the TURN server (coturn) and
  the test page with a real certificate. The gateway reached it through one outbound test tunnel, so no
  port was opened at the office. Viewers: a Mac on a home connection and an iPhone on LTE mobile data,
  both in Korea, neither on the VPN. On Dec 14 the same setup was rebuilt for the direct-path test, with
  TURN allowed but not forced.

The reports are in [test-reports/block-c](test-reports/block-c/README.md).

## M15: Live-view delivery

| Done when (contract section 13) | Result | Evidence |
|---|---|---|
| First frame on the building network within 2 s (median of 10) | **Pass** over the VPN (Nov 29): median 1.91 s, 10 of 10 played. The VPN adds about 340 ms per round trip, so this is a harder case than a laptop in the building (lab: 0.53 s). | `m15-live-gateway-vpn-20261129T050359` |
| A refused renewal cuts the video | **Pass** everywhere: over the VPN the video stopped 411 ms after the refused renewal (Nov 29); remotely through TURN 1.21 s on the Mac and 1.15 s on the iPhone (Dec 7); remotely on the direct path 1.34 s on the Mac (Dec 14). On the phone run the gateway sent its last video packet 413 ms after closing the session, and nothing after it. | `m15-live-gateway-vpn-20261129T050359`, `m15-live-remote-mac-home-turn-20261207T102845`, `m15-live-remote-phone-lte-20261207`, `m15-live-remote-mac-home-direct-20261214T115913` |
| Through TURN within 5 s (median of 10) | **Pass** (Dec 7): Mac at home median 2.26 s, 10 of 10; iPhone on LTE median 2.61 s, 10 of 10. The TURN server relayed 2,429 of 2,429 full-size video packets from the office to the phone. | `m15-live-remote-mac-home-turn-20261207T102845`, `m15-live-remote-phone-lte-20261207`, captures below |
| From outside the site within 3 s direct; packet captures show the path | **Pass** (Dec 14), without a port forward on the office router (Vivo's decision, Dec 7): a Mac on a home connection, TURN allowed but not forced, connected directly in 10 of 10 attempts (each ICE path: the viewer's public address to the office's public address on UDP 8555), median 2.05 s; the first attempt took 3.83 s, the other nine 1.98 to 2.18 s. The gateway's capture shows all 11 sessions of the run (10 attempts and the revocation test) going from the gateway's UDP 8555 straight to the viewer, none through the TURN server. The direct path depends on the viewer's network: on LTE (Dec 7) the phone found no direct route and used TURN on its own, median 2.67 s, 10 of 10. | `m15-live-remote-mac-home-direct-20261214T115913`, `m15-direct-20261214T115532Z-paths`, `m15-live-remote-phone-lte-20261207` |
| Limits answer 429 | **Pass**: unit tests for the per-site remote limit and the per-camera viewer limit; on the gateway a 6th viewer of cam01 was refused with 429 `camera_viewers` (Nov 29) | `tests/unit/test_live.py`, `m15-load-gateway-vpn-20261129T051454` |
| 10 cameras plus 10 viewers: one camera connection per stream, no gap, CPU peak under 85% | **Pass** (Nov 29, 10 minutes, all 10 cameras recording): 10 of 10 viewers played at 15 fps (5 on cam01), one camera connection per stream in all 56 samples of 12 streams, no recording gap, CPU peak 44.7% | `m15-load-gateway-vpn-20261129T051454` |
| Live view comes back on its own within 2 minutes after a restart | **Pass** in the 72-hour test: after 16 planned Video API, go2rtc and Frigate restarts, live view and playback were back in 13.9 s at worst | `soak72-gateway-20261203T154545Z` |

Remote test, before the clean runs (Dec 7, same evening). The first phone runs showed two problems
that were not the gateway's: the iPhone left the live video paused (findings F12; fixed in the test
page), and for about 10 minutes the phone's mobile path lost more than half of the video packets, so
the first picture took 11 to 16 s (findings F13). The gateway sent everything on time in those runs,
and the loss stopped by itself. All runs are listed in `m15-live-remote-phone-lte-20261207`.

Packet captures (headers only, 96 bytes per packet; in the milestone ZIP, never in Git):

| Capture | Where | Shows |
|---|---|---|
| `m15-turn-mac-20261207T102702Z` | gateway | the Mac run: video from the gateway's UDP 8555 to the TURN server's relay ports |
| `m15-phone-20261207T103733Z`, `m15-phone2-20261207T104726Z`, `m15-phone3-20261207T110156Z` | gateway | the phone runs, the same path |
| `m15-aws-20261207T110206Z` | TURN server | the same sessions arriving from the office and leaving for the phone. Not in the ZIP because it holds the tester's phone address; its counts are in the phone report |
| `m15-direct-20261214T115532Z` | gateway | the Dec 14 direct run: video from the gateway's UDP 8555 straight to the viewer, no relay. Not in the ZIP because it holds the tester's home address; its summary, with that address replaced by "viewer (home)", is |

## M18: Second-adapter mock validation

| Done when | Lab (Nov 8) | Gateway and workstation (Nov 23) | Evidence |
|---|---|---|---|
| The same contract test suite passes against Frigate and against a mock recorder, switched by one setting | Pass, 8 of 8 | **Pass, 8 of 8**: 4 of 4 against the real Frigate on the gateway (timeline, playback playlist and pieces, a clip, an empty range), 4 of 4 against the mock on the workstation, at commit 289d162 | `m18-contract-20261123-123627` |

The same M16 and M17 scripts that ran on the gateway also passed through the mock recorder (block-c-2,
"Against the mock recorder"), so more than the contract suite works the same on both.

## 72-hour test

From Nov 30 15:45 to Dec 3 15:45 UTC on the gateway, all 10 cameras recording, with scripted live
views, playbacks and exports all the time and planned restarts of the Video API, go2rtc, Frigate and
the whole gateway (`tests/soak72.py`). The script's own result: **4 passed, 2 failed.**

| Check | Result | |
|---|---|---|
| Recording back within 60 s after each planned restart | 16 events, slowest 41.0 s | PASS |
| Live view and playback back within 120 s | slowest 13.9 s | PASS |
| At least 99% of scripted actions succeed | 8,988 of 8,992 (99.96%); the 4 failures were during the planned reboot | PASS |
| CPU under 85% (5-minute average) | peak 54.6% | PASS |
| No recording gap over 10 s outside planned restarts | (a) the planned reboot on Dec 2 at 06:00 UTC: 74 to 85 s on every camera; the script did not mark it as planned because the gateway came back in under 3 minutes, and recording was back 27 s after the gateway started. (b) cam08, 45 s on Nov 30 at 17:34 UTC: the camera itself restarted (Jorge confirmed). | FAIL, explained |
| Memory: last 12 h within 10% of hours 12 to 24 | the script's measure includes Linux's file cache, which grows with recording (substream 1.11x). A separate log of the real process memory from Dec 2 stayed within the limit: substream 0.99x, go2rtc 1.08x. | FAIL, explained |

One unplanned event: on Dec 3 at 06:42 UTC Ubuntu's automatic security updates restarted some gateway
services, with no recording gap and no failed action. Simon asked on Dec 4 for two script fixes before
the next endurance test: the memory measure without the file cache, and the planned reboot marked as
planned. Both are fixed in `tests/soak72.py` (Dec 11) and apply from the next run; the result above
stays as it was measured:

- Memory is now the program memory ("anon" in the container's cgroup), the same measure as the
  separate log. The total with recently used file cache is still logged, for comparison.
- A reboot is found by the Linux boot ID, however short it is, and counts as planned when the gateway
  started within 15 minutes of the planned time. Any other reboot, or a pause of the test itself, is
  listed in the report but excuses no recording gap.

## Findings

See [findings.md](findings.md): go2rtc's alias streams cannot separate viewers (F1), the cut by
dropping packets (F2), go2rtc masking its secrets in its API answers (F3), TURN relay ports being
reused (F4, fixed), the live gate's request folder (F11, fixed), iPhone browsers leaving a live video
paused (F12) and heavy packet loss on a viewer's path delaying the first picture (F13).

## Open points

- The direct path depends on the viewer's network: from a home connection it formed by itself through
  the office NAT (Dec 14), with no port forward and with `WEBRTC_PUBLIC` off; from mobile data it did
  not (Dec 7), and TURN carried the video. So production still needs Vivo's TURN server.
- Production: Haris's M21 connection replaces the test tunnel for the API calls, and Vivo runs its own
  TURN server (the test server's coturn setup is in `docs/turn-runbook.md`).
- The remote test setup was removed after each test (Dec 7 and Dec 14): the test tunnel, the TURN
  settings and the test grant key on the gateway; the TURN server and the test page on the AWS server.
