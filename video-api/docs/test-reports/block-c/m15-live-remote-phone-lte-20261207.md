# M15 live view: remote phone on mobile data, through TURN

Run 2026-12-07, 10:38 to 11:11 UTC. API https://77-112-153-128.sslip.io (Vivo's AWS test server, us-east-2),
camera cam01, stream sub (H.264), 10 attempts per run.

- Viewer: iPhone, Chrome for iOS (Safari's WebKit engine underneath), on LTE mobile data in Korea. Not on the
  office network and not on a VPN.
- Signaling: phone -> Caddy on the AWS server (real certificate) -> the gateway's outbound test tunnel -> Video API.
  No inbound port is open at the office.
- Media: go2rtc on the gateway (UDP 8555) <-> coturn on the AWS server <-> phone. The office router has no UDP 8555
  forward yet, so the direct path cannot work today and every session used TURN.
- Grants: the test grant issuer on the AWS server (the Rails stand-in), ES256, 60 s.
- First frame is measured in the browser from the live-session request to the first video frame shown
  (requestVideoFrameCallback), with the test page `web/player.html`.

## Result

| Check | Result | Target | |
|---|---|---|---|
| First frame through TURN, median of 10 (11:02 UTC run) | 2.61 s (10 of 10 played) | 5 s or less | PASS |
| Revocation: a refused renewal cuts the video | renewal 403, video stopped 1145 ms after it on the phone | refused, video stops within 2 s | PASS |
| First frame without forcing TURN, median of 10 (11:09 UTC run) | 2.67 s (10 of 10 played, all fell back to TURN) | for information | |
| First frame, remote direct (no TURN) | not tested: needs the UDP 8555 forward on the office router | 3 s or less | OPEN |

The Mac at home ran the same TURN test at 10:28 UTC: median 2.26 s, 10 of 10, revocation 1214 ms
(`m15-live-remote-mac-home-turn-20261207T102845.md`).

## Forced TURN, 11:02 UTC

Times in seconds from the live-session request: d = first frame decoded, f = first frame shown.
"Lost" is the phone's own count (RTP sequence gaps). RTT is the ICE round trip phone <-> TURN <-> gateway.

| Attempt | First frame | Path (phone -> gateway) | Lost | RTT |
|---|---|---|---|---|
| 1 | 2.70 s | relay/udp -> host :8555 | 0 | 260 ms |
| 2 | 2.60 s | relay/udp -> host :8555 | 0 | 262 ms |
| 3 | 2.65 s | relay/udp -> host :8555 | 0 | 256 ms |
| 4 | 2.55 s | relay/udp -> host :8555 | 0 | 270 ms |
| 5 | 2.57 s | relay/udp -> host :8555 | 0 | 275 ms |
| 6 | 2.61 s | relay/udp -> host :8555 | 0 | 269 ms |
| 7 | 2.55 s | relay/udp -> host :8555 | 0 | 263 ms |
| 8 | 2.60 s | relay/udp -> host :8555 | 0 | 281 ms |
| 9 | 2.62 s | relay/udp -> host :8555 | 0 | 259 ms |
| 10 | 2.64 s | relay/udp -> host :8555 | 0 | 273 ms |

Where the time goes in a typical attempt: session created 0.3 s, ICE gathered 1.1 s, answer applied 1.4 s,
ICE connected 1.7 s, first frame shown 2.6 s. The gateway's camera sends a keyframe every second.

Safari hides the gateway's address in its stats, so the path shows "host :8555". The captures below show the
addresses.

## Packet counts at each point, 11:02:44 to 11:03:40 UTC (the forced TURN run)

| Point | Full-size video packets (over 900 bytes) | Source |
|---|---|---|
| Sent by the gateway to the TURN server | 1047 | gateway capture `m15-phone3-20261207T110156Z.pcap` |
| Received by the TURN server from the office | 1046 | AWS capture `m15-aws-20261207T110206Z.pcap` |
| Sent by the TURN server to the phone | 1044 | AWS capture |
| Lost, as the phone counted them | 0 | phone stats |

Over the whole AWS capture (11:02:44 to 11:10:39 UTC: the forced TURN run, the revocation test and the run
without forcing TURN), the TURN server received 2429 full-size video packets from the office and sent all 2429
on to the phone.

Each session used one relay port on the TURN server (49152 to 49252). The gateway also sent ICE checks to the
phone's second relay address and to its LAN candidate; coturn refused the LAN one (private peers are denied).

## Revocation, 11:05 UTC

- 11:05:23.105 live_start (cam01, sub, remote).
- The phone stopped its regular renewals, waited 3 s, counted 15 frames in the next second, then asked to renew
  with a grant for cam02 only.
- 11:05:29.943 grant_refused, reason camera_not_in_grant (HTTP 403).
- 11:05:29.951 live_end, reason renewal_refused, cut dropped: the gateway blocked this session's media.
- The gateway capture shows its last video packet to the phone 413 ms after live_end, while the block rule was
  being applied, and nothing after it. The phone's consent checks still reached the gateway for 2.5 s, until
  the page closed the connection.
- On the phone the picture stopped 1145 ms after the refused renewal; the peer connection still showed
  "connected", as expected, because the cut is on the gateway.

## Without forcing TURN, 11:09 UTC (for information)

10 of 10 played, median 2.67 s. Each attempt tried the direct path first, found no route (no office forward), and
used TURN on its own. ICE connected at about 2.1 s, 0.4 s later than with forced TURN. Attempt 1 took 5.34 s: its
first frame was decoded at 2.8 s, but the iPhone needed until 5.3 s to start showing video for the first time
after the page loaded. Attempts 2 to 10 took 2.6 to 2.7 s.

## Earlier runs the same evening, and what they showed

| Time (UTC) | Result | Cause |
|---|---|---|
| 10:38 to 10:44 | several attempts with no picture | the test page: a run was started twice, and iPhone Safari left the live video paused. Fixed (below); the capture showed video reaching the phone in every attempt. |
| 10:48 to 10:50 | 7 of 10 played, median 11.26 s | packet loss on the way to the phone (seen in the 10:56 run's stats; this run had no stats yet) |
| 10:56 to 10:58 | 9 of 10 played, median 2.80 s | attempts 1 to 4 lost more than half of their packets (for example 187 received, 196 lost, 175 retransmission requests), so a whole keyframe took 11 to 16 s to arrive; attempts 5 to 10 lost none and took 2.6 to 3.0 s |

The loss was not on the gateway: in every lossy attempt the gateway sent the video steadily, a keyframe every
second, to one relay port, the same as in the clean attempts. The upload load did not change either: the
main-stream uploader sent a steady 2.1 to 2.5 Mbit/s from 10:24 to 11:11, in lossy and clean minutes alike.
The loss stopped at about 10:58 without any change on our side. The AWS capture started at 11:02, after it had
stopped, so it cannot say whether the packets were lost on the office uplink, on the internet route, or on the
mobile network. go2rtc does not resend lost packets and cannot ask the camera for an early keyframe, so with heavy
loss the first picture waits for a keyframe that arrives whole.

## Test page changes made during the run

- iPhone Safari (and Chrome on iOS) can leave a live video paused despite `autoplay` and `muted`: the page now
  starts it with `play()` and unlocks the video element during the button tap.
- A run can no longer be started twice at the same time.
- The video stays at the top of the screen while the results scroll, because iPhone Safari pauses a muted video
  that leaves the screen.
- Each attempt logs where its time went and the phone's receive stats (packets received and lost, retransmission
  and keyframe requests, keyframes decoded), the transport to TURN, the round trip, and whether the video was on
  screen.

## Evidence

- Phone screenshots of the runs and the revocation line: `phone-1048-turn-lossy.png`,
  `phone-1056-turn-partly-lossy.png`, `phone-1102-turn-pass.png`, `phone-1105-revocation.png`, `phone-1109-auto.png`
  (with the milestone files, not in Git).
- Gateway: audit log `/srv/vivo/video-api/audit/2026-12-07.jsonl` (live_start, grant_refused, live_end).
- Captures, headers only (96 bytes per packet), in the milestone ZIP, never in Git:
  gateway `m15-phone-20261207T103733Z.pcap`, `m15-phone2-20261207T104726Z.pcap`, `m15-phone3-20261207T110156Z.pcap`
  and the Mac run's `m15-turn-mac-20261207T102702Z.pcap` (each with a `-paths.md` summary saying "through the TURN
  server"), and AWS `m15-aws-20261207T110206Z.pcap` (kept by the tester, not in the ZIP, because it holds the
  phone's public address).
