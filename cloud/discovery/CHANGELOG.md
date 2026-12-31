# Change log

## 0.1.0 (unreleased)

- First version of M4: `scan` (WS-Discovery by multicast and direct question, device information, stream profiles, main
  and substream, `cameras.yaml` entries in the M3 format, a reason for every missing camera) and `compare` (a scan
  against the camera list configured by hand).
- `cameras.discovered.yaml` is never empty: without a new camera it holds a comment that says why.
- After review: the scan prints a hint when `--subnet` is not used, because an unlisted camera is then not found behind the
  gateway's firewall; the README's first scan uses `--subnet`. The generated entries say to copy only what is below the
  `cameras:` line. The README explains `site.main_upload_cameras` and saves results in a root-only folder, not in `/tmp`.
- Fixed: with `--subnet`, no device was seen answering WS-Discovery on the gateway. Asking 254 addresses takes about 6 s
  there, and the 4 s wait for answers started before that. It now starts after the last question of each round.
- 55 automated tests with fake cameras.
- First run on the reference gateway (28 December 2026): 9 of 10 cameras discovered and equal to `cameras.yaml`; ONVIF
  turned off on one camera is reported correctly. Open: cam05, offline since 24 December (docs/M4_TEST_REPORT.md).
