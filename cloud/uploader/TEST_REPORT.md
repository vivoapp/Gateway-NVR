# Test report: M19 archive upload queue and M20 interrupted upload and recovery

> **Gateway results of M19 and M20:** [`docs/M19_TEST_REPORT.md`](docs/M19_TEST_REPORT.md) and
> [`docs/M20_TEST_REPORT.md`](docs/M20_TEST_REPORT.md) (December 2026). Where this file has a PC value for the same
> thing, the gateway value in those reports counts.

Sections 2 to 6 were run on a PC in October and November 2026 (Docker Desktop, MinIO as the storage, 10 simulated
cameras). Sections 7 and 8 cover the versions 0.1.1 and 0.1.2, on a PC and on the gateway.

**The 24-hour acceptance run on the real gateway with Backblaze B2 is done:** 26 to 27 November 2026, 10 cameras,
14,400 files (29.82 GB), no restart of the uploader. The final check on 5 December passed 7 of 7 checks over 214.9 hours.

## 1. What each acceptance item is based on

| Acceptance item (scope document) | Evidence | State |
|---|---|---|
| M19: every segment exactly once, checksums match (24 h, 10 cameras) | `tools/m19_acceptance.py` run on a PC (section 3) and on the gateway (M19 report, sections 4 and 5); 18 recovery tests (section 4) | Done, on a PC and on the gateway |
| M19: every segment has an index record | Same checker, "every uploaded segment has a correct index record"; M19 report, section 5 | Done, on a PC and on the gateway |
| M19: second S3 store by configuration only | `./test.sh second` / `second-check` (section 3) | Done with a second MinIO. The gateway uses the real Backblaze B2 since 26 November |
| M19: never deletes local files | Recordings are mounted read-only in the container; the checker proves every local file unchanged; no delete setting exists | Done |
| M19: configurable speed limit | `upload_limit_mbps`; test `test_speed_workers.py` (limit applied once, rate measured) | Done |
| M19: measured upload rate and CPU at 10 cameras | Section 3 (PC numbers); M19 report, section 6 (gateway numbers) | Done. Gateway, 24-hour run: 2.76 Mbit/s and 2.3 % of one core on average, memory at most 76 MB |
| M20: checksum check after each upload | Every upload is read back (size, ETag = MD5, SHA-256 in metadata); `test_integrity.py`, `test_minio_integration.py` | Done |
| M20: gap report | `python -m segment_uploader gaps`; `test_gaps.py`; "gap report" check after each of the 18 tests | Done |
| M20: scripted tests: 5 cuts, 5 reboots, 5 uploader kills, 3 storage errors | `tools/m20_recovery.py`; section 4: **18 of 18 passed** | Done (on a PC) |
| M20: measured catch-up time | Section 4 (measured) and the table of calculated times for the agreed upload speed | Measured on a PC; **real value needs Vivo's upload speed** |
| M20: retention-days recommendation for M9 | Section 5 | Done for an outage of 2 days; **needs Vivo's agreed outage length** |

## 2. Automated tests

`./run.sh test` (Docker, with the real MinIO): last run on the PC on 29 October **130 passed, none skipped**.
After step 11 (section 6) the package has 157 tests: 154 pass here without Docker and
3 (the real-MinIO ones) are skipped; run `./run.sh test` once more after replacing the files and expect 157 passed.
The test files and what each covers are listed in `README.md`.

## 3. M19 acceptance run on the PC

Setup: `deploy/test.sh`, the gateway container settings (user 10001, recordings read-only, read-only
container, all Linux rights dropped, 1 CPU, 512 MB, log rotation), 10 cameras named `VIVO-CAM-01..10`, a new
segment per camera every 5 s (fast mode), MinIO as storage.

| Check | Result |
|---|---|
| Hardening (`./test.sh check`) | 8 of 8 ok |
| While running (`./test.sh accept`) | PASS: 190 of 200 uploaded, the 10 newest (last 30 s) reported as in flight; checksums, exactly-once, index and unchanged-files checks all ok |
| After stopping the cameras (`./test.sh accept --strict`) | **PASS: 220 of 220 uploaded, 220 objects in the bucket, none stuck, none uploaded twice, 220 index records, 170 local files unchanged** |
| Second store (`./test.sh second-check`) | PASS: 250 of 250 uploaded to the second MinIO with the same image and config file; only `S3_ENDPOINT_URL` differs |
| Measured (report of that run) | 250 segments, 262 MB; upload rate average 4.9 Mbps (busiest minute 16.8 Mbps); uploader CPU average 1.3 %, maximum 4.5 % of one core; memory maximum 57 MB; 2 workers, no speed limit |

These rates are from a simulated recorder running about 12 times faster than the real one (a segment every 5 s
instead of every 60 s) against a local MinIO. They show the uploader has plenty of room; they are **not** the
numbers for the acceptance report. The real recorder produces about 1.33 Mbps for 10 cameras.

## 4. M20 recovery tests (18 of 18 passed)

Run on the PC on 29 October with `./test.sh recovery` (about 45 minutes, MinIO). The real uploader and a
10-camera fake recorder ran as processes of the test script, a test proxy sat in front of the storage, and
the script killed processes with SIGKILL. After every test the script checked from the outside, without
trusting the uploader's own state:

1. everything that was waiting got uploaded without anyone touching it
2. every local segment uploaded; size, ETag and SHA-256 equal; the bucket holds exactly the uploaded segments;
   none stuck; none uploaded twice; every index record present and correct; local files unchanged (strict mode)
3. the gap report shows no lost segment

| # | Test | Waiting at end of fault | Catch-up | Result |
|---|---|---|---|---|
| C1 | Internet cut for 15 s | 28 segments | 1 s | PASS |
| C2 | Internet cut for 1 minute | 120 | 15 s | PASS |
| C3 | Five short cuts of 3 s, uploads cut in the middle | 48 | 3 s | PASS |
| C4 | Internet cut for 5 minutes | 600 | 72 s | PASS |
| C5 | Outage of the agreed length: 2 days of video (compressed) | 28,760 | 1,660 s | PASS |
| R1 | Power cut during an upload, 10 s down | 10 | 3 s | PASS |
| R2 | Reboot, 30 s down | 0 | 0 s | PASS |
| R3 | Two reboots within a minute | 0 | 0 s | PASS |
| R4 | Reboot while the internet is also down | 50 | 6 s | PASS |
| R5 | Reboot, 2 minutes down | 0 | 0 s | PASS |
| K1 | Uploader killed in the middle of an upload | 10 | 2 s | PASS |
| K2 | Killed after the storage stored the file, before the uploader noted it | 10 | 3 s | PASS |
| K3 | Killed with a long queue | 60 | 4 s | PASS |
| K4 | Killed three times in a row | 0 | 0 s | PASS |
| K5 | Killed and left off for 90 s | 180 | 11 s | PASS |
| S1 | Storage refuses the credentials (403) for 1 minute | 120 | 16 s | PASS |
| S2 | Storage is full (507) for 1 minute | 120 | 18 s | PASS |
| S3 | Storage server errors (500), then every second request failing | 160 | 12 s | PASS |

What the tests showed beyond "nothing was lost":

- **Cuts and errors:** the uploader noticed every outage and waited with growing delays instead of hammering the
  storage (for example 34 attempts in a 300 s cut, 6 in a 60 s credentials failure). Refused credentials and a full
  storage were logged as ERROR (`storage_refused_credentials`, `storage_full`) and paused the whole service.
- **Kills and reboots:** after a kill in the middle of an upload the restart recovered the interrupted upload
  (`recovered_interrupted`). After a kill right after the storage stored the file, the restart found the object
  already there (`already_present`) and did not upload it again.
- **C5:** 28,760 segments written during the outage were uploaded oldest first, camera by camera (0 out of
  order), in 1,660 s after the storage came back (19.5 segments per second; the first upload came 185 s after the
  storage was back, which is the uploader's wait before its next try, at most `backoff_max` = 300 s).
  C5 is compressed: the whole outage's files are written at once and the storage stays down for 10 minutes of
  real time, not 2 days.
- The harness itself was checked with deliberate damage: skipping the "is it already there?" check makes K2
  fail; not recovering interrupted uploads makes K1 fail.

### Bugs found by these tests and fixed

| Found by | Problem | Fix |
|---|---|---|
| Building the proxy | The storage client still made one hidden retry, against the design "retries are done by the service" | `total_max_attempts` 1 |
| Full test run | An older test assumed strict oldest-first across cameras with 2 workers | Test uses `workers = 1` |
| Long C5 run | The test script wrote a file over an earlier test's file (the uploader refused to overwrite and flagged 14 `conflict`) | Script never rewrites an existing segment |
| PC run | C1 failed once in `--quick` mode: the cut fell between two recorder rounds | Cuts last at least 1.5 rounds; C3 cuts while an upload is in flight |

## 5. Catch-up time and retention (for M9)

Calculation for 10 cameras at about 1 MB per minute (1.33 Mbps, 14.4 GB per day), `tools/m20_retention.py`.
Catch-up time = pile size / (upload speed - live rate), plus up to 5 minutes before the first retry.

| Upload speed | Catch-up after a 2-day outage (28.8 GB) | After a 3-day outage (43.2 GB) |
|---|---|---|
| 5 Mbps | 17.5 h | 26 h |
| 10 Mbps | 7.5 h | 11 h |
| 20 Mbps | 3.5 h | 5.2 h |
| 50 Mbps | 1.4 h | 2.1 h |
| 100 Mbps | 44 min | 1.1 h |
| 1.33 Mbps or less | never catches up | never catches up |

**Recommendation for M9: keep local substream segments for at least outage days + 1 day, that is 3 days for a
2-day outage (about 43 GB) and 4 days for a 3-day outage (about 58 GB).** The uploader sends the oldest
segment first, so the catch-up time does not make the oldest file older; what has to hold is
`retention >= outage + margin`. The 1-day margin is a choice (outage noticed late, gateway or uploader down at
the same time), not a measurement. The recorder team's current setting of 3 days fits a 2-day outage.

## 6. Code review fixes (step 10)

A second developer read the code (31 October) and listed nine findings. Each real one is fixed and has tests
(`tests/test_step10.py`, `tests/test_gaps.py`); details in `CHANGELOG.md`.

| Finding | Problem | Fix |
|---|---|---|
| CR-3 | A conflict whose file was still on the disk showed as "waiting, a queue, not a gap" | New "stuck" group in the gap report (exit code 3) |
| CR-2 | One index record that cannot be sent blocked all the ones behind it | The next records are still tried; a refused record is given up after 10 tries with one ERROR |
| CR-1 | State file and memory grew with every segment ever seen | `state_keep_days` (45): old uploaded rows are forgotten at start-up and hourly |
| CR-4 | The delete guard switched itself off with an empty key prefix | Empty prefix refused at start-up; `delete()` refuses without a prefix |
| CR-5 | `status` could fail with "database is locked" | `status` opens the state file read-only |
| CR-6 | A bad file retried every 5 minutes for ever | After 12 failures: one ERROR, then one try an hour |
| CR-7, CR-8 | `mkdir` per record; two sets without a limit | Fixed |
| CR-9 | "Oldest first" is per camera with 2 workers | A question for Vivo, no code |

After step 10 the 18 recovery tests were run again with `--quick` (18 of 18 passed, with the new check "nothing stuck"
after every test). The full 45-minute run of 29 October was made before step 10; run `./test.sh recovery` once more on
the PC if Vivo wants the full run on the final code.

### Review of the pull request (20 November, step 11)

Vivo's reviewer found no blockers and two small fixes, both done: `prune()` now checks each row again when it deletes
it (new test, which fails without the fix), and `.test/` is ignored in `cloud/uploader/.gitignore`. Result:
154 passed, 3 skipped (real MinIO) without Docker.

## 7. Six new index fields (31 December, version 0.1.1)

Every index record now also has `stream`, `codec`, `width`, `height`, `fps` and `duration_s`. Tested on a PC first, then
**live on the reference gateway `vivocontrol-n150` for both uploaders since 31 December** (substream 13:50 UTC, main
stream 13:53 UTC).

### On the gateway, with real cameras

Before the update the new code read real camera files, without touching the running uploaders: 963 files of 9 cameras
(900 substream, 63 main), none unreadable. The recorder team compared the header reader with ffprobe on 45 main
recordings of 9 cameras: codec, size, frame rate and length all match.

After the update, checked about 13 to 16 minutes later:

| Check | Substream | Main stream |
|---|---|---|
| Cameras with new records | 9 of 9 that record | 9 of 9 that record |
| Values in the newest records | `sub`, h264, 640x360, about 15 fps, about 60 s | `main`, hevc, 2560x1440, 15 fps, about 8 s |
| New records | 144 | 735 |
| Records with an empty value, in the first 3 minutes | 0 of 9 | 0 of 172 |
| Files of the last 8 minutes with the same size and SHA-256 as their record | 72 of 72 | 50 of 50 |
| Files not in the index yet | 0 | 12, the oldest 70 s old: just finished |
| Segments known from before the update | 539,405 kept | 1,474,427 kept |
| Errors or warnings in the log | none | none |

- **Recorder's cleanup:** no upload name in `recordings/main` was older than 10 minutes, so it accepts the new records.
- **cam05** has no recordings in either folder (camera offline), so it has no records.
- **Not checked here:** the complete M19 checker was not run on the gateway for this version. It lists every
  uploaded object, about 2 million for both uploaders.

### On a PC

Docker Desktop, with MinIO as the storage.

**Automated tests:** 182 passed, none failed, none skipped, the real-MinIO tests included (157 before this change,
25 new; `tests/test_video_fields.py`).

**Both uploaders side by side, with the update from the previous version.** The real deploy files were used
(`compose.yaml`; for the main stream also `compose.main.yaml` and `main.env`); only the folders and the storage were
replaced. Each uploader first ran the version before this change, then was updated with `docker compose up -d` and kept
its state file.

| Check | Substream | Main stream |
|---|---|---|
| Records from before the update | 20, unchanged | 20, unchanged |
| New records with all six fields filled | 22 of 22, all `"stream":"sub"` | 22 of 22, all `"stream":"main"` |
| Real videos (made with ffmpeg) compared with ffprobe | 2 of 2 equal: H.264 640x360 15 fps 60.0 s; H.265 640x360 25 fps 59.96 s | 2 of 2 equal: H.265 2560x1440 15 fps, 8.0 s and 12.2 s |
| M19 checker, `--strict` | PASS: 42 of 42 uploaded, size and SHA-256 match, none twice | PASS: 42 of 42 uploaded, size and SHA-256 match, none twice |

**Other checks**

| Check | Result |
|---|---|
| `UPLOAD_STREAM` missing | Compose stops with a message; the uploader itself also refuses to start |
| Recorder's cleanup (`recorder/tools/main_upload.py`) with the new main index | 42 of 42 upload names removed as verified |
| The same, with the main records changed to `sub` on purpose | 22 names stay for ever: the reason a wrong or missing setting is refused |
| Damaged or cut MP4 headers (over 350 variants) | No error; the upload goes on, the values are `null` with one warning |
| Uneven frame times (ffprobe: `r_frame_rate` 30, `avg_frame_rate` 16.39) | `fps` is 16.39, the average |
| Picture size changed from 2560x1440 to 1920x1080 inside one file | **Known limit:** the record keeps the header's 2560x1440. Uploading and checksums are not affected; no size change is planned |
| Going back to the version before, with the updated state file | Starts, nothing is uploaded again |
| The 18 M20 recovery tests, `--quick` (upload step changed, so run again) | 18 of 18 passed |
| Extra time per file | 0.07 to 0.16 ms for the header; the checksums of the same files take 3.3 to 11.3 ms |

## 8. Large state file (1 January, version 0.1.2)

With 0.1.1 the main-stream uploader on the reference gateway read about 47 MB/s from the disk all the time and used about
315 MB of memory (48 MB in RAM, 267 MB in swap). The earlier tests did not show this: the largest measured run had 171,187
segments, the main stream has 1.5 million, and disk reading was not measured.

Version 0.1.2 was tested on a PC first and is **live on the reference gateway `vivocontrol-n150` for both uploaders since
1 January 2027** (substream 09:28 UTC, main stream 09:37 UTC).

### On the gateway, with real cameras

Measured with the same command in each container: just before the update, in the first 15 minutes after it, and on
2 January at 03:42 UTC:

| | 0.1.1 | 0.1.2 | 0.1.2 after 18 hours |
|---|---|---|---|
| Main stream: reading from the disk, over 20 s | 46.3 MB/s | 0.0 MB/s | 0.0 MB/s |
| Main stream: memory (RAM and swap) | 308 MB | 95 MB | 109 MB |
| Substream: reading from the disk, over 20 s | 0.0 MB/s | 0.0 MB/s | 0.0 MB/s |
| Substream: memory (RAM and swap) | 144 MB | 67 MB | 67 MB |

A second measurement of the main stream over 65 s gave 0.00 MB/s from the disk and 2.38 MB/s in total. The uploader still
reads every new video file, but the gateway has it in memory at that moment, so the disk is not used.

The memory follows the number of file names in the newest three date folders (`recent_days = 2`), no longer all segments.

Checks after the update, the last five rows over the 18 hours until 2 January, 03:42 UTC:

| Check | Substream | Main stream |
|---|---|---|
| Uploaded segments known at the start | 550,007 | 1,538,364 |
| Cameras with new records | 9 of 9 that record | 9 of 9 that record |
| Records with an empty value, in 3 minutes | 0 of 27 | 0 of 134 |
| Starts of the uploader | 1, the update | 1, the update |
| Uploaded files in the log | 9,881 | 58,743 |
| Errors in the log | none | none |
| Uploads that failed and were tried again (warnings) | 13 | 38 |
| Files waiting longer than 10 minutes, at the end | 0 | 0 |

Causes of the 51 failed tries:

| Cause | Substream | Main stream |
|---|---|---|
| Temporary Backblaze server error (`InternalError`, `ServiceUnavailable`, 503) | 6 | 27 |
| Connection closed before an answer | 1 | 7 |
| No answer in time (read timeout) | 6 | 4 |

- **Nothing was lost:** all 51 files were uploaded at the second try, with one index record each.
- **More often than in November:** about 1 in 760 substream files and 1 in 1,550 main files, against 3 of 14,400 in the
  24-hour run. The failures are spread over the whole time, without a long outage. Version 0.1.2 did not change how files
  are sent or tried again.
- **Recorder's cleanup:** again no upload name in `recordings/main` was older than 10 minutes.
- **Comparison by the recorder team:** 0.1.1 and 0.1.2 on another computer with 1.5 million rows each gave the same
  uploads, index records and rows, also after going back to 0.1.1 and forward again.
- **Not checked for this version:** the complete M19 checker on the gateway, and the full 45-minute run of the recovery
  tests (only `--quick`, see below).

### On a PC

State file with 1,510,000 uploaded segments (742 MB) written by 0.1.1, the gateway's config file and container limits
(1 CPU, 512 MB), MinIO as the storage, 9 simulated cameras with a 1 MB segment every 8 s.

| | 0.1.1 | 0.1.2 |
|---|---|---|
| Reading, all files together, over 30 s | 221 MB/s | 3.8 MB/s (most of it the new video files) |
| CPU, share of one core | 24 % | 3 to 4 % |
| Memory | 308 MB | 81 MB |
| Hourly search for old segments, none found | 595 MB read | less than 0.1 MB read |
| Forgetting 2,716 old segments (one hour of the main stream) | 7.7 GB read, 12.6 s | 1.6 MB read, 0.1 s |
| Start until ready | 6 s | 11 s the first time (makes the index), then 7 s |

"Read" is what the program asks for, including data the PC still had in its memory. So a loop is faster on the PC than on
the gateway and runs more often, and the MB/s are higher.

- **Update and way back:** 0.1.1, 0.1.2, 0.1.1 and 0.1.2 again on the same state file, while the cameras kept writing. All
  270 new files are in the bucket once, with one index record each, and size and SHA-256 match. No errors or warnings.
- **Automated tests:** 196 passed (182 before this change, 14 new), the real-MinIO tests included. They ran in parallel
  parts. Two tests that measure time (`test_speed_workers.py`) failed while the PC was busy with the other parts and
  passed three times out of three when run alone.
- **Proof that the new tests work:** with the code of 0.1.1, 8 of the 14 fail.
- **The 18 M20 recovery tests, `--quick`:** 18 of 18 passed.

## 9. Still to do

- **Vivo's agreed outage length and upload speed** (this report assumes 2 days; the table shows other speeds). With
  them the catch-up time and the retention days are fixed.
- **Index delivery:** how the index records reach Vivo's backend is not decided; the default file sink writes
  `index-<date>.jsonl` and a different sink can be added in `index.py`.
