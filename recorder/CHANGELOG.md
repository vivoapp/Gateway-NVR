# Changelog

## Unreleased

- cameras.yaml matches the reference gateway again: cam02 to cam10 have `hwaccel: preset-intel-qsv-h264`
  since their substreams moved to H.264 on Nov 26. The line was set on the gateway but missing here, so
  the generated Frigate config here differed from the running one. Now the generated Frigate and go2rtc
  configs are the same as on the gateway (checked Dec 7).

- Main-stream upload names: `site.main_upload_index` can now be the uploader's index folder, as Haris's
  uploader writes one index file per day (`index-YYYY-MM-DD.jsonl`). Every `.jsonl` file in the folder
  is read, each from where it stopped (inode and offset per file in `recordings/main/state.json`);
  files the uploader removes are forgotten, hidden files are skipped, and a folder that cannot be
  listed keeps every place for the next pass. A single index file still works.
  The folder must be on the recording disk, the only disk the storage guard sees.
  `tests/unit/test_main_upload.py` (34 tests).

- Production main stream (Simon, Dec 4 2026): `tools/onvif_encoder.py` can set the picture size
  (`--width`/`--height`, together). All 10 cameras switched on the reference gateway on Dec 4 at
  11:45 UTC to H.265 2560x1440, 15 fps, 2048 kbit/s CBR, a keyframe every 60 frames (4 s), with the
  recorder stopped for 28 s (findings F13); measured afterwards 14.9 fps and about 2.1 Mbit/s on every
  camera, recording gap about 45 s per camera. cameras.yaml comments updated. At constant 2 Mbit/s the
  10 cameras record about 216 GB a day, so main-stream retention has to come down from 7 days.

- Main-stream upload names for the cloud uploader (Option C, docs/main-upload.md): the storage guard
  gives each finished Frigate segment of the cameras in `site.main_upload_cameras` a second name (a
  hard link, no extra space) in `recordings/main/`, and removes it once the uploader's index lists the
  file as verified (same name, size and SHA-256). At the safe limit, verified footage goes first; footage
  not yet uploaded goes last and is listed in `recordings/main/early-deletions.jsonl`. New health alerts
  `upload_waiting` (warning, over 24 h) and `main_deleted_before_upload` (critical). `tools/mp4info.py`
  reads an MP4's length, codec, size and frame rate from its index. Off by default
  (`main_upload_cameras: []`). `tests/unit/test_main_upload.py` (25 tests).

- Cloud uploader tests (M20, Haris): `tests/b2_block.py` cuts only the gateway's route to Backblaze B2
  for a set time (`block --minutes N`, `--dry-run`, `unblock`, `status`). DROP rules per B2 address in
  OUTPUT and FORWARD (the uploader's rootless Docker uses rootlesskit's gvisor network in the host's
  namespace, so its traffic leaves through OUTPUT), marked `vivo-b2-block`; a systemd timer restores
  the route 2 minutes after the planned end even if the script is killed, and nothing is blocked
  without it. Checks before, during and after the cut; times in `reports/b2-block-events.jsonl`.
  Dry run on the reference gateway Nov 30 2026: 4 IPv4 addresses (all answer), 4 IPv6 (no route).
  `tests/unit/test_b2_block.py` (15 tests).

- 1080p picture comparison for the cloud recording options (Nov 30 2026): `tests/picture_compare.py`
  converts three main-stream segments from the last 24 hours (brightest, darkest, busiest) to 1080p
  H.264 at 600 kbit/s and 1 Mbit/s with Quick Sync, times it, and scores each against the original
  with VMAF, SSIM and PSNR. Runs in a throwaway container from the Frigate image with recordings
  read-only, 1 CPU and no network; stills stay on the gateway (root only), the report has numbers only.

- Mender images (M27): `gateway/setup.sh` merges its Docker log limits and `live-restore` into
  `/etc/docker/daemon.json` instead of writing over the file, so the image's `"data-root": "/data/docker"`
  (and any other key) is kept; before, a run would have moved Docker's data back to the root partition.
  Our values win where both set a key; a file that already has them is left as it is; a file that is not
  a JSON object stops the step before anything is written. Found on the test N150 on Nov 25 2026.
  `tests/unit/test_setup_daemon_json.py` (8 tests).
- M11 power test with an operator: the cut time is noted when the operator confirms the power is
  off (it was noted when the runner asked, 22 to 41 s early on Nov 20), the power-on time just before
  the power is switched on, so both can only make the result look worse; a cut the gateway still answers
  30 s after is flagged, and the report lists every substream file that crosses a cut. Known limitation
  14. `tests/unit/test_m11_power.py` (5 tests).
- Health service (M22): when go2rtc's stream list does not answer (5 s timeout), the cameras show as
  unknown (`online` null, no `camera_offline`) until that has lasted 30 s; before, one failed call showed
  all 10 cameras offline while recording went on (M25 finding, known limitation 13). The Prometheus
  output leaves `vivo_camera_online` out while unknown. Three unit tests.
- H.264 substream for live view (Block C, M15): `cameras.yaml` takes a per-camera `hwaccel` (Frigate
  decodes that camera's detect input with it), and `tools/onvif_encoder.py` shows and sets a camera's
  encoder over ONVIF Media2 (`set` writes only with `--yes`). On the reference gateway cam01's
  substream is H.264 since Nov 24 2026, 12:21 UTC (the camera keeps the Main profile); the other
  9 cameras stay H.265 until the 24-hour measurement is agreed. `docs/SEGMENT_FORMAT.md` change log.
- Docker pin: `docker-ce-rootless-extras` is now installed by name at `DOCKER_CE_VERSION` and held, with
  `uidmap`, `dbus-user-session` and `acl` (the cloud uploader's rootless Docker needs them; asked by Haris
  on Nov 23 2026). It had come in as a dependency at a newer version and was not held. `tests/m1_check.sh`
  checks its version and hold. On the reference gateway it was downgraded from 5:29.9.2 and held on Nov 23.
- Mender images (M27): `gateway/setup.sh` keeps an existing `LABEL=` entry for the recording disk
  (Mohamed's image mounts `/srv/vivo` by `LABEL=vivo-media`, because every disk has its own UUID)
  instead of stopping with "no fstab entry". The mount options stay the same. It stops if two
  attached disks carry that label. `tests/unit/test_setup_fstab.py`; `tests/m1_check.sh` accepts either.
- Early-deletion notice (M9), as offered to Haris on Oct 29, on the reference gateway since Nov 3:
  the `storage` service lists substream segments deleted before `substream_days` ended (disk above the safe
  limit) in `recordings/substream/early-deletions.jsonl`, one line per camera and hour, and the health
  endpoint shows a tenth alert, `early_deletion` (warning, for 24 hours). `tests/m9_pressure.py` checks the
  list and `tests/m22_check.py` the alert (simulated). Segment format unchanged (docs/SEGMENT_FORMAT.md).
- Milestone 4 (M25, M26), run on the reference gateway Nov 19 to 21; results in docs/milestone-4-results.md,
  reports in docs/test-reports/milestone-4/:
  - M25: `tests/m25_load.py`, the load and resource acceptance run with everything in scope on (both
    streams, retention, health endpoint): 1 h at 4 and 8 cameras, then 24 h at 10; checks CPU, RAM
    (and its growth), temperature, disk headroom (including whether the agreed retention fits at the
    measured rate) and unexplained gaps against the limits in docs/acceptance-limits-proposal.md.
  - M26: `tests/m26_matrix.py` runs the M10, M11 and M12 fault tests as one matrix from a workstation,
    with a results table and a check that no gap falls outside the steps; gateway steps run as
    transient systemd units, so a dropped SSH session cannot stop one half-way.
  - M26: `tests/handoff_check.py` (no secrets committed, versions pinned, generated files current, a
    page and a test for every module, unit tests, everything committed), docs/deploy.md (blank
    machine to working gateway), docs/known-limitations.md, docs/m26-handoff.md (with the
    walkthrough agenda).
  - M26: the matrix runs the two steps that need someone on site first.
  - docs/deploy.md is also the runbook: more health alerts in "When something is wrong", and a new
    "Recover" step (what recovers on its own after each fault, measured in M26; replacing the
    recording disk or the whole gateway).
  - Reports: the end of a time span shows its date when it falls on the next day (`vivo.utc_end`).
  - The handoff check's unit tests split their fake keys and URL logins, so its own secret scan passes.
- Milestone 3 (Resilience and monitoring: M10, M11, M12, M22), on the reference gateway since Nov 4;
  results in docs/milestone-3-results.md:
  - M22: health endpoint `tools/health.py` as the host service `vivo-health` (port 9101, `/health` JSON and
    `/metrics` Prometheus): cameras, recorder, disk and SMART, containers, gateway, and nine alert conditions
    with trigger levels (docs/m22-health.md). It includes the M12 segment-age monitor. `tests/m22_check.py`
    triggers each alert on purpose; `recorder_down` (it stops Frigate) only when named in `--only`.
  - M11: `vivo-gateway.service` is bound to the recording disk's mount (it stops when the disk goes away);
    `vivo-disk-watch.timer` starts it again when the disk returns. `tests/m11_faults.py`: power cuts (by
    hand, with a smart plug, or as immediate reboots without saving with `--crash`), full disk, missing
    disk, corrupted segment.
  - M11 power loss, from the cuts on the reference gateway on Nov 6: new footage now reaches the recording
    disk within about 6 s instead of up to 35 s (data written out after 3 s, journal commit every 2 s; the
    `setup.sh` disk step); `bin/vivo-clean-empty` removes empty segments a cut left before the recorder
    starts; `vivo-cut-cleanup.service` (`tools/cut_cleanup.py`) takes segments a cut left broken out of
    Frigate's index, so clips and playback no longer stop there.
  - `tools/mp4box.py` checks that an MP4 is whole (its boxes add up to its size). ffprobe cannot see a
    file cut short when its index is at the start, as in Frigate's segments; the M11 corrupted-segment
    test, the M11 power report and M12 use it.
  - Substream archiver (M7): a segment gets its final name only once it is written to the disk and is a
    whole MP4, so a power cut can leave a `.part` file but no broken segment under a final name (asked
    by Haris after the power-cut tests; docs/SEGMENT_FORMAT.md change log).
  - M10: `tests/m10_recovery.py` (reboots from a workstation, Frigate kills, camera disconnects, gap log).
  - M12: `tests/m12_integrity.py` (missing intervals, unplayable segments with their cause, clock check,
    manual spot-check list).
  - `tests/testlib.py`: each gap goes to the latest event that started before it ended (events closer
    together than their limit keep their own gaps); `window_gaps`, `all_gaps` and `parse_result`.
    `tests/m10_recovery.py reboot` and `tests/m11_faults.py power` exit 1 when their report has a failed check.
    `tests/m10_recovery.py disconnect --block` simulates a short network drop (docs/findings.md F12);
    `tests/m12_integrity.py --start ... --streams main` scans a fixed period or one stream.
  - `setup.sh`: `/opt/vivo-gateway` is owned by root (the health service runs its files as root); the
    stack step installs the health, disk-watch and cut-cleanup units; the firewall opens 9101 to `LAN_CIDRS`.
  - `tools/vivo.py` no longer fails without root when it cannot read `/etc/vivo/secrets.env`.
- Milestone 2 groundwork, built and tested in the new workstation lab (`tests/lab/`, ten fake cameras),
  not yet on the reference gateway:
  - M7: `substream` service (`tools/substream_archiver.py`) saves each camera's substream as 60 s MP4
    segments in the agreed layout (docs/SEGMENT_FORMAT.md), with `.part` files renamed when complete.
    Frame times from the arrival clock, so a camera reconnect cannot leave a segment claiming hours
    (docs/findings.md F11). New `tests/m7_check.py` (names, lengths, gaps, random minutes on both streams).
  - M8 and M9: `storage` service (`tools/storage_guard.py`): substream retention (3 days), old exports
    deleted through Frigate's API (7 days), and a safe limit on the recording disk: above 90 % the oldest
    footage goes first, down to 85 %. New `vivo-disk` command (disk use, days stored, SMART) and
    `tests/m9_pressure.py` (disk-pressure test).
  - M6: `tests/m6_benchmark.py` (4, 8 and 10 cameras, 3 rounds).
  - Storage policy in the `site` section of `cameras.yaml`; `tools/gen_config.py` also writes
    `services/config.json` for the two services, which run in the pinned go2rtc image (Python and ffmpeg,
    no new image). PyYAML is now only needed by the tools that read `cameras.yaml`.
  - `setup.sh`: the disk step makes `recordings/substream`; the stack step installs `vivo-disk`.
    On an installed gateway: `sudo gateway/setup.sh --only disk,stack`.
  - Unit tests in `tests/unit/`.
- Milestone 1 groundwork: setup script (M1), Frigate and go2rtc compose and generated configs (M2, M5),
  camera probe, reconnect and 24 h run tools (M3), acceptance checks and module docs.
- Pinned: Docker 29.9.1, containerd 2.4.2, Compose 5.6.0, Frigate 0.18.0, go2rtc 1.9.14.
- Reference N150 (Oct 20-21, 2026): new `kernel` step installs the Ubuntu HWE kernel
  (`KERNEL_PACKAGE=linux-generic-hwe-24.04`, 7.0.0-38 on the gateway) because the 6.8 kernel has no
  driver ID for the N150 graphics (docs/findings.md F3). The stack step waits for the reboot.
- `--site` installs a reviewed site.env from `gateway/sites/` (`vivo-n150.site.env` for the reference gateway).
- The ssh step now refuses to run while another account logs in by password without a key
  (`--allow-password-lockout` overrides).
- Applied on the reference gateway with Vivo's approval: HWE kernel 7.0.0-38 running (Quick Sync verified with vainfo),
  SSH key only (password login off), host VAAPI tools.
- Reference N150 (Oct 22, 2026): full M1 applied (`--create-lv 760G` recording volume on the NVMe,
  chrony also serving NTP to the camera LAN, firewall, stack). Ten Vivo cameras in `cameras.yaml`
  with one shared credential name `VIVOCAM`. New `tools/onvif_probe.py` (read-only identity, clock,
  profiles and stream paths). Firewall step now reads open SSH sessions from the kernel (sudo drops
  SSH_CONNECTION). `tests/qsv_proof.sh` fixed for ffmpeg 8 (benchmark line is info level).
  Checks on the gateway: M1 16/16, Quick Sync proof (13x less CPU), M2 12/12, M5 all automated checks.
- Detect decoding switched to `preset-intel-qsv-h265` (findings F9: VAAPI crashed on these cameras'
  H.265); `tests/m2_check.py` now fails on ffmpeg crashes in the last 10 minutes; camera table bitrate
  no longer goes negative when a stream reconnects. New `tests/m5_browser.mjs` (live view checked in
  headless Chrome): 20/20 passed on the reference gateway.
- New `tools/onvif_time.py`: sets each camera's NTP server, NTP clock mode and on-screen timezone over
  ONVIF. Applied on the reference gateway: all ten cameras now sync from the gateway (were at 1970,
  Manual mode, China timezone); on-screen time is Puerto Rico (AST4). M2 kill test passed: Frigate
  back in 8 s, every camera recording again within 8 s (15/15).
- `setup.sh --add-disk /dev/XXX`: erases a disk and grows the LVM recording volume onto it while
  mounted. Applied on the reference gateway (Oct 23): the freed 512 GB SATA SSD took `vivo-media` from
  760 GiB to 1.21 TiB with no recording gap. Dry runs no longer stop at the ERASE prompts or on LVM
  lookups of disks that are not volumes yet. New `tests/m3_watch.py`: records camera power cycles done
  by hand on site (drop, camera back, stream back, recording back), tested with a simulated cam10
  outage (gateway reconnect 1 s); running for 48 h for Vivo's M3 test.
- Reboot proof on the reference gateway (Oct 24, 12:44 UTC): SSH back in 58 s, all ten cameras
  recording again 61 to 62 s after the reboot command, M1 16/16 and M2 13/13 on the new boot.
  M3 reconnect proven from the recordings (`tests/m3_gaps_report.py`): 10 of 10 cameras, gaps 43 to
  63 s. All Milestone 1 results on one page: docs/milestone-1-results.md.
