# Change log

## 0.1.0 (unreleased)

- First version of M4: `scan` (WS-Discovery by multicast and direct question, device information, stream profiles, main
  and substream, `cameras.yaml` entries in the M3 format, a reason for every missing camera) and `compare` (a scan
  against the camera list configured by hand).
- `cameras.discovered.yaml` is never empty: without a new camera it holds a comment that says why.
- 52 automated tests with fake cameras. Not yet run on the reference gateway.
