# M15 live view: remote-mac-home, forced TURN

Run 2026-12-07T10:28:45Z. API https://77-112-153-128.sslip.io, camera cam01, stream sub, 10 attempts.
First frame is measured from the live-session request to the first decoded video frame in the browser.

Result: **2 passed, 0 failed**

| Check | Result | Target | |
|---|---|---|---|
| First frame, median of 10 | 2.26 s (10 of 10 played) | 5 s or less | PASS |
| Revocation: refused renewal cuts the video | renewal 403, video stopped 1214 ms after it | refused, video stops within 2 s | PASS |

| Attempt | First frame | ICE path (local -> remote) |
|---|---|---|
| 1 | 6.30 s | relay/udp -> host 173.52.219.76:8555  |
| 2 | 2.25 s | relay/udp -> host 173.52.219.76:8555  |
| 3 | 2.13 s | relay/udp -> host 173.52.219.76:8555  |
| 4 | 2.34 s | relay/udp -> host 173.52.219.76:8555  |
| 5 | 2.27 s | relay/udp -> host 173.52.219.76:8555  |
| 6 | 2.81 s | relay/udp -> host 173.52.219.76:8555  |
| 7 | 2.22 s | relay/udp -> host 173.52.219.76:8555  |
| 8 | 2.32 s | relay/udp -> host 173.52.219.76:8555  |
| 9 | 2.14 s | relay/udp -> host 173.52.219.76:8555  |
| 10 | 2.26 s | relay/udp -> host 173.52.219.76:8555  |
