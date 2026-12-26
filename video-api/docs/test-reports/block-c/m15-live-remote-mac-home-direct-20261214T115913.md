# M15 live view: remote-mac-home-direct

Run 2026-12-14T11:59:13Z. API https://77-112-153-128.sslip.io, camera cam01, stream sub, 10 attempts.
First frame is measured from the live-session request to the first decoded video frame in the browser.

Result: **2 passed, 0 failed**

| Check | Result | Target | |
|---|---|---|---|
| First frame, median of 10 | 2.05 s (10 of 10 played) | 3 s or less | PASS |
| Revocation: refused renewal cuts the video | renewal 403, video stopped 1343 ms after it | refused, video stops within 2 s | PASS |

| Attempt | First frame | ICE path (local -> remote) |
|---|---|---|
| 1 | 3.83 s | srflx/udp -> host 173.52.219.76:8555  |
| 2 | 2.06 s | srflx/udp -> host 173.52.219.76:8555  |
| 3 | 2.18 s | srflx/udp -> host 173.52.219.76:8555  |
| 4 | 2.01 s | srflx/udp -> host 173.52.219.76:8555  |
| 5 | 1.98 s | srflx/udp -> host 173.52.219.76:8555  |
| 6 | 2.04 s | srflx/udp -> host 173.52.219.76:8555  |
| 7 | 2.03 s | srflx/udp -> host 173.52.219.76:8555  |
| 8 | 2.08 s | srflx/udp -> host 173.52.219.76:8555  |
| 9 | 2.04 s | srflx/udp -> host 173.52.219.76:8555  |
| 10 | 2.06 s | srflx/udp -> host 173.52.219.76:8555  |
