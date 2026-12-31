# M21 Edge Agent: test report

29 December 2026 (updated 31 December 2026) · Haris H · **PC tests: pass. Real gateway against the develop server:
enrollment, tickets, connection, reconnect and refusal pass. Key rotation: tested against our mock server only.**

## Summary

- **30 December, real enrollment:** `vivocontrol-n150` was enrolled at `develop.vivocontrol.com` with a one-time code, on
  the first try, and connected three times, each time with a new ticket. Yosef confirmed the key id, the tickets and the
  health reports.
- **29 December, connection:** with a simple test token the agent sent a health report every 30 seconds, reconnected about
  1 second after a drop, and stopped fast retries when its token was cancelled. Yosef confirmed the server side.
- **PC, mock server:** 235 of 235 automated tests pass on Linux. On Windows 226 pass and 9 are skipped, because
  they need Linux file permissions, or replace a file while it is being read, which Windows refuses.
- **Next:** key rotation against the develop server. Since 31 December our request has the form that Yosef described on
  30 December. It is tested against the mock server only.
- **Still to do on a gateway:** internet cuts, reboots, a wrong clock, an update with a rollback (see "Still open").

| System | Python | Result |
|---|---|---|
| Windows 10 | 3.13.7 | 226 pass, 9 skipped |
| Linux, x86_64 (Docker container on the PC, normal user) | 3.12.16 | 235 of 235 pass, none skipped |

## Written scope

"Mock" is the test server in `tools/mock_server.py`. It checks signatures and key ids with other code than the agent's.

| Written point | PC, against the mock | Real gateway, against develop |
|---|---|---|
| 5 internet cuts | Pass, 5 of 5 (3 closed connections, 2 silent lines) | One drop made by the server: pass. **Open**: real internet cuts |
| 5 reboots | Pass, 5 of 5 (the process is killed and started again). As a service in a container: also 5 of 5 | **Open** |
| Clean refusal | Pass: revoked key, retiring key and disabled gateway are tried slowly; an unknown key has its own status; the key is always kept | Pass with a cancelled test token. **Open**: with an enrolled key |
| No listening port | Pass: read from the Linux kernel during the cuts | **Open** |
| Valid ticket accepted, replay refused | Pass | Valid ticket: pass, 3 of 3. **Open**: replay |
| Rotation, with a power cut at every step | Pass: cut before every line that changes something, more than 400 cuts | **Open** |
| Missing key is reported and never replaced | Pass: file lost, damaged, empty or another key | Pass in the self-test, with a throw-away key |
| Update and rollback | Pass, simulated: two copies of the program, one data folder | **Open**: a real Mender update on `vivocontrol-n150-2` |
| Clock 2 minutes wrong | Pass, simulated: refused, logged, works again when corrected | **Open**: a real change of the clock, not on the main gateway, which gives the time to the cameras |
| Signature conversion (DER to raw r and s) | Pass: two published RFC 6979 pairs, and 2,000 signatures checked by other code | Pass: Vivo Control accepted our signatures and computed the same key id |
| No ticket, token or code in a log | Pass, also at the most detailed log level | Pass: none in the output of both runs |

## Real enrollment, 30 December 2026

Run by Haris on the main gateway (`vivocontrol-n150`, 192.168.30.200) as the normal user `haris`, as on the day before. The
key was made on the gateway and is in `~/m21-state`. The self-test passed first, and the gateway's clock agreed with the
server's to the second.

| Time (UTC) | Event | Agent | Vivo Control (from Yosef, 31 December) |
|---|---|---|---|
| 15:21:51 | Enroll with the one-time code | `enrolled as vivocontrol-n150`, first try | Key enrolled at 15:21:51, active |
| 15:22:17 to 15:23:48 | Connection 1 | `connected`, 0.2 s after `connecting`; stopped by hand | Ticket used at 15:22:17; gateway online |
| 15:23:51 to 15:25:44 | Connection 2, new ticket | `connected`; stopped by hand | Ticket used at 15:23:51 |
| 15:26:11 to 15:27:07 | Connection 3, new ticket | `connected`; stopped by hand | Ticket used at 15:26:11; last health report at 15:26:41 |
| 15:28:50 | | not running | Gateway marked offline, as expected |

- **Key id:** `gSteMdcrWBKrI2AwAB3_V9kMmpLn4O3BCW2WYC_5Y-U`. Vivo Control returned the same one that the agent had computed;
  the agent does not use a key otherwise. It is a hash of the public key, not a secret.
- **Health reports:** they arrived. The last one, at 15:26:41, is the second report of connection 3, 30 seconds after it
  began. Neither side has a list of all reports: the agent does not log each one, and Vivo Control keeps only the time of
  the latest report and the changes of the status.

### What was different from our mock server

Found by comparing Yosef's description with the program, and changed before the one-time code was used. With the version of
29 December the enrollment would have failed, and the code might have been used up.

| Part | Before | Vivo Control |
|---|---|---|
| Enroll request | `code`, `public_key` | also `gateway_id` and `algorithm` |
| Enroll answer | the gateway id | the key id (`kid`) |
| Ticket request | the signed message itself | `{"jws": "<signed message>"}` |
| Errors | `{"error": "<code>"}` | `{"error": {"code", "message", "correlation_id"}}` |
| 403 answers | `key_revoked`, `gateway_disabled` | also `key_retiring` |

The mock server now works the same way, and tests with every name written out check the requests.

### Described by the Rails side, but not seen from the real server yet

None of these answers has been triggered on develop. The agent's handling is tested against the mock server only.

| Answer | What the agent does |
|---|---|
| 401 `clock_skew`, with `server_time` inside `error` (ISO 8601, UTC) | Status "clock wrong", logs the difference, never changes the clock |
| 401 `unknown_key`: the key is not enrolled | Status "key unknown", keeps the key, says that the gateway must be registered again; the normal waiting times, up to 60 s |
| 401 `replayed` | New ticket request with a new nonce, normal waiting times |
| 403 `key_revoked`, `key_retiring`, `gateway_disabled` | Status "revoked or refused", keeps the key, waits 10 minutes up to 1 hour |
| `ticket_invalid` on the connection, `reconnect: true` | New ticket, normal waiting times |

Yosef described `server_time` and `unknown_key` on 31 December. Until then the agent expected `server_time` as a number: a
wrong clock would have been reported, but with the difference "unknown".

## Gateway run with the simple token, 29 December 2026

Run by Haris on the main gateway (`vivocontrol-n150`, 192.168.30.200) as the normal user `haris`: no sudo, nothing
installed, all files in the home folder. The code is commit `27789d9`. Server: `develop.vivocontrol.com`, channel
`Watch::GatewayChannel`, action `health`.

The connection used the simple gateway token (`[test_token]`, test only), because Vivo Control had no tickets then. So this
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
- **`unauthorized` for a bad token:** this is what develop answered. The ticket system is agreed to answer
  `ticket_invalid` with `reconnect: true`, so that the agent gets a new ticket at once. Not checked on the real server yet.
- The log does not show whether that last answer had `reconnect: false`: once refused, the agent stays on slow checks
  whatever the reason is.

## The service, in a container on the PC, 31 December 2026

`deploy/test.sh` installs the agent like on a gateway, under a real systemd (Ubuntu 24.04, Python 3.12.3), against the mock
server. 31 of 31 checks pass:

- The installation refuses to start without the user or the folder, or when others can open the folder.
- Runs as `vivo-agent` with no rights, no open port, and can write to its own folder only.
- Connects by itself after an enrollment, a crash, 3 reboots and 2 power cuts of the container, an update, and going back
  to the version before. The key stays the same.
- Says so when the key folder is missing, does not make it, and connects when it is back.

This is not a real gateway: no real disk, no Mender, and not Vivo Control.

## Limits of these tests

- The longest run on the gateway took about 40 minutes, with the simple token. The three connections with tickets took
  1 to 2 minutes each. There is no long run yet.
- With tickets, no connection was dropped by the server or the network yet: the agent was stopped and started by hand.
- On the gateway the agent was started by hand. The systemd service is tested in a container only (below), so a start after
  a reboot of a real gateway is not tested.
- The power-cut test proves the order of the steps, not that a given disk keeps what was flushed.
- For the rotation, the mock server follows Yosef's description. The real server has not seen our request yet.

## Answered by the Rails side

- **The recorder's health service is down:** the agent stays connected and sends no health report. Yosef confirmed that
  this is intended. After 90 seconds without a report, Vivo Control shows the gateway as offline and its cameras as unknown.

## Still open

- **Key rotation:** test it against develop.
- **Yosef, about the rotation:** when does a gateway get `key_retiring`? If Vivo Control has the new key but the gateway
  lost it, can the old key start another rotation? Does the open connection stay open?
- **The error answers** listed above, against develop.
- **Mohamed:** the fixed user id for `vivo-agent` and the mode of `/data/vivo-agent`. After that: the service on
  `vivocontrol-n150-2` (`deploy/README.md`), later on `vivocontrol-n150`, and moving the key of `vivocontrol-n150` out of
  the home folder, or registering it again.
- **On a gateway:** 5 internet cuts, 5 reboots, no listening port, the wrong clock, a Mender update with a rollback, a
  long run.
- Remove the option for the simple test token.
