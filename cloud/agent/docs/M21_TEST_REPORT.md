# M21 Edge Agent: test report

29 December 2026 · Haris H · **PC tests: pass. First run on the real gateway against the develop server: pass, with the
simple test token. Enrollment, tickets and key rotation: tested against our mock server only.**

## Summary

- **Real gateway and real develop server:** the agent connected, sent a health report every 30 seconds, reconnected
  about 1 second after a drop, and stopped fast retries when its token was cancelled. Yosef confirmed the server side.
- **PC, mock server:** 183 of 183 automated tests pass on Linux. On Windows 176 pass and 7 are skipped, because they check
  Linux file permissions.
- **Not possible yet:** enrollment, tickets and rotation against Vivo Control. It does not have them, and the work waits
  for Simon's approval. Some field names in our code are therefore our own and will change (`edge_agent/protocol.py`).
- **Still to do on a gateway:** internet cuts, reboots, a wrong clock, an update with a rollback (see "Still open").

| System | Python | Result |
|---|---|---|
| Windows 10 | 3.13.7 | 176 pass, 7 skipped |
| Linux, x86_64 (Docker container on the PC, normal user) | 3.12.16 | 183 of 183 pass, none skipped |

## Written scope

"Mock" is the test server in `tools/mock_server.py`. It checks signatures and key ids with other code than the agent's.

| Written point | PC, against the mock | Real gateway, against develop |
|---|---|---|
| 5 internet cuts | Pass, 5 of 5 (3 closed connections, 2 silent lines) | One drop made by the server: pass. **Open**: real internet cuts |
| 5 reboots | Pass, 5 of 5 (the process is killed and started again) | **Open** |
| Clean refusal | Pass: revoked key and disabled gateway, the key is kept | Pass with a cancelled test token |
| No listening port | Pass: read from the Linux kernel during the cuts | **Open** |
| Valid ticket accepted, replay refused | Pass | Not possible yet |
| Rotation, with a power cut at every step | Pass: cut before every line that changes something, more than 400 cuts | Not possible yet |
| Missing key is reported and never replaced | Pass: file lost, damaged, empty or another key | Pass in the self-test, with a throw-away key |
| Update and rollback | Pass, simulated: two copies of the program, one data folder | **Open**: a real Mender update on `vivocontrol-n150-2` |
| Clock 2 minutes wrong | Pass, simulated: refused, logged, works again when corrected | **Open**: a real change of the clock, not on the main gateway, which gives the time to the cameras |
| Signature conversion (DER to raw r and s) | Pass: two published RFC 6979 pairs, and 2,000 signatures checked by other code | Pass in the self-test |
| No ticket, token or code in a log | Pass, also at the most detailed log level | Pass: none in the log of the run |

## Gateway run, 29 December 2026

Run by Haris on the main gateway (`vivocontrol-n150`, 192.168.30.200) as the normal user `haris`: no sudo, nothing
installed, all files in the home folder. The code is commit `27789d9`. Server: `develop.vivocontrol.com`, channel
`Watch::GatewayChannel`, action `health`.

The connection used the simple gateway token (`[test_token]`, test only), because Vivo Control has no tickets yet. So this
run shows that the connection, the health report, the reconnect and the refusal work. It shows nothing about enrollment,
tickets or rotation.

| Time (UTC) | Event | Agent log | Vivo Control (from Yosef) |
|---|---|---|---|
| before the run | Self-test of the key, with a throw-away key | 7 of 7 checks pass | not involved |
| 11:24:23 | Connect | `connected`, 0.2 s after `connecting` | Online since 11:24:23 |
| 11:32:23 to 11:33:53 | Health reports | (not logged one by one) | One every 30 s: 11:32:23, 11:32:53, 11:33:23, 11:33:53 |
| 11:48:46 | Connection dropped by the server | `connection_lost`, `retry_in_s=1.1` | Dropped at 11:48:46 |
| 11:48:47 | Reconnect | `connected` | Subscribed at 11:48:47; reports at 11:48:47, 11:49:17, 11:49:47 |
| 11:51:30 | Token cancelled by the server | `revoked_or_refused`, `retry_in_s=600` | Closed with `reconnect: false`; no attempt seen until 11:53:03 |
| 12:01:30 | Slow check with the cancelled token | Refused with `unauthorized`, `retry_in_s=1200` | (not asked) |

**Health data as Vivo Control read it:** cam01 to cam04 and cam06 to cam10 online and recording, recorder up. cam05
offline, with `camera_offline` and `recording_gap`; Vivo Control opened its own alert for it.

### Seen in this run

- **cam05's alert times were wrong, not caused by the agent:** cam05 went offline on 24 December at 21:32 UTC (its last
  recorded segment), but `camera_offline` said "since" 29 December, 10:56:22, and `recording_gap` said 25 December,
  06:19:57. Izzatullokh found two bugs in the recorder's health service: it kept the start times only in memory, so
  `recording_gap` showed the start of the service; and one failed or slow answer from go2rtc dropped the start time of
  `camera_offline`. Both are fixed in the code, to be installed on 2 January 2027. The agent sends the values unchanged.
- **`unauthorized` for a bad token:** this is what develop answers today. The ticket system is agreed to answer
  `ticket_invalid` with `reconnect: true`, so that the agent gets a new ticket at once. To be checked when it is built.
- The log does not show whether that last answer had `reconnect: false`: once refused, the agent stays on slow checks
  whatever the reason is.

## Limits of these tests

- The run on the gateway took about 40 minutes. There is no long run yet.
- The agent was started by hand. There is no systemd service yet, so a start after a reboot is not tested.
- The power-cut test proves the order of the steps, not that a given disk keeps what was flushed.
- The mock server follows the agreed design, but the names the Rails side has not confirmed are ours in both programs.

## Still open

- **Simon:** approval of enrollment, tickets and rotation in Vivo Control. After that: the real names from Yosef, and all
  "Not possible yet" points again against develop.
- **Mohamed:** the fixed user id for `vivo-agent` and the mode of `/data/vivo-agent`. After that: the systemd service.
- **On a gateway:** 5 internet cuts, 5 reboots, no listening port, the wrong clock, a Mender update with a rollback, a
  long run.
- **Yosef:** what Vivo Control should show when the recorder's health service is down. The agent then stays connected
  but has nothing to send, so the gateway would count as offline after 90 seconds.
- Remove the simple test token when the ticket system works.
