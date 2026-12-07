# M19 archive upload queue: test report

7 December 2026 · Haris H

## 1. Summary

M19 meets its written scope: the final check on 5 December 2026 passed 7 of 7 checks on a run of 214.9 hours (about 9 days) with 10 cameras.

- 171,187 uploaded segments were checked. Every checksum matches the local file (size, ETag and SHA-256), and every segment has a correct index record.
- All 43,219 finished segments still on the gateway disk are uploaded. None is stuck, pending or in conflict.
- The 24-hour run of 26 to 27 November uploaded 14,400 files (29.82 GB) with no restart of the uploader.
- Measured at 10 cameras, 24-hour run: 2.76 Mbit/s average upload, CPU average 2.3 % of one core (maximum 14.4 %), memory at most 76 MB. Whole run of about 9 days, which includes the first backlog: 2.97 Mbit/s, CPU average 3.3 % (maximum 16.3 %), memory at most 96 MB.
- Section 7 states exactly what the checks cover and what they do not. Vivo repeats the test for acceptance (section 8).

The interrupted-upload tests (internet cuts, reboots, process kills, storage errors) and the catch-up time are in the separate M20 report.

## 2. What was tested and how it was set up

The uploader ran on the reference gateway (the main N150) from 26 November, against a real Backblaze B2 bucket, with the 10 cameras recording at the time.

| Item | Setting |
| --- | --- |
| Uploader | Python service in a container (image `vivo-cloud-uploader:0.1.0`), run by a normal user's rootless Docker, restarts by itself (`unless-stopped`) |
| Container limits | non-root user, read-only container files, all Linux capabilities dropped, 1 CPU, 512 MB memory |
| Input | finished 60-second substream segments of 10 cameras (H.264; about 2.1 MB per segment in the 24-hour run), named `<camera>_<start>Z_<end>Z.mp4`, in `<camera>/<date>/` folders; mounted read-only |
| Storage | Backblaze B2, S3-compatible API over HTTPS; bucket `Vivocontrol`, key prefix `dev-gateway-01` |
| Secrets | in `/etc/vivo/cloud.env` on the gateway, not in the repository |
| Uploader memory | state file and daily index files `index-<date>.jsonl` on the gateway's system disk (can be rebuilt from the bucket) |
| Main settings | 2 workers (cameras uploaded at the same time), upload speed limit 0 (none), folder scan every 2 s, retry delay 2 s doubling up to 300 s, one stats line a minute |
| Checker | `tools/m19_acceptance.py`, run inside the uploader container; it compares the bucket, the local files, the uploader's log and the index records |
| Code | Vivo repository, folder `cloud/uploader`; the pull request was reviewed and merged by the gateway developer on 7 December 2026 |

The uploader only reads the recorder's folder. Local cleanup stays with the gateway developer (M9).

## 3. Results against the written scope

Every written point of M19 is met. The first four rows are the "Done when" points of the scope; the rest are the "You deliver" points.

| Written point | Result | Evidence |
| --- | --- | --- |
| A 24-hour run at 10 cameras uploads every finished segment exactly once, and every checksum matches the local file | Met | 24-hour run 26 to 27 Nov: 14,400 files. Checker 7 of 7 on 28 Nov (69,017 and 76,178 files) and on 5 Dec: 171,187 of 171,187 checksums match; 43,219 of 43,219 local segments uploaded. No segment uploaded twice in the last about 4 days of log (57,472 segments) |
| Every uploaded segment has a matching index record | Met | 5 Dec: 171,187 of 171,187 |
| The same uploader works against a second S3-compatible store by changing configuration only | Met | A second MinIO took 250 of 250 segments in the PC test (test.sh second-check) with the same image and settings file; only the endpoint differs. Local MinIO demo: 82 uploaded = 82 in the bucket. 157 automated tests pass, 3 of them against a real MinIO. Only endpoint, bucket and keys change, and they come from the settings file |
| The uploader never deletes or changes local recordings | Met | The recorder's folder is mounted read-only in the container. Checker "local files unchanged": 7 of 7 on 28 Nov (see section 7 for 5 Dec) |
| Picks up finished segments only, never one still being written | Met | Takes only .mp4 files. The recorder renames a segment from .mp4.part to .mp4 when it is complete, and .part files are ignored. No checksum mismatch in 171,187 segments |
| Encrypted, authenticated upload; credentials kept out of the repository | Met | HTTPS to the B2 S3 endpoint (its address in the gateway settings starts with https), requests signed with the storage keys (SigV4). Keys only in `/etc/vivo/cloud.env`. The repository holds no fixed login (cleanup of 4 Dec, search for the old demo login finds nothing) |
| Upload starts as soon as a segment is finished; segments wait in a queue during an outage and upload in order | Met | Example from the index: a segment that ended at 06:58:00Z on 7 Dec was uploaded at 06:58:05Z. Outage queue and catch-up: M20 report |
| A queue that survives a reboot or a crash without losing or skipping segments | Met | All 18 tests of the M20 report passed (5 internet cuts, 5 reboots, 5 uploader kills, 3 storage errors) |
| An index record per segment: camera ID, UTC start and end, SHA-256, object path | Met | One JSON line per segment in `index-<date>.jsonl` with `camera_id`, `start_utc`, `end_utc`, `sha256`, `key` (object path), plus `size`, `etag`, `bucket`, `uploaded_at`. The gateway developer's script reads these files and he confirmed the line format on 7 Dec. A record can repeat after a crash (delivered at least once), so a reader treats key as unique |
| A configurable upload speed limit | Met | Setting `upload_limit_mbps`. It was set to 2 Mbit/s from 14:07 to 14:59 UTC on 28 Nov (reboot test) and then back to 0 (no limit) |
| Measured upload rate and CPU use at 10 cameras | Met | Section 6 |

Not part of M19 (scope): the cloud storage account, cloud retention rules, the cloud index database itself, and cloud playback.

## 4. The 24-hour run and the checks of 28 November

The 24-hour run uploaded all 10 cameras' segments, 14,400 files, with no restart and no gap. All times are UTC.

| Step | When | Result |
| --- | --- | --- |
| Start with a backlog | 26 Nov | A 3-day backlog of about 43,300 files cleared in under 3 hours. In the first 10 minutes 3,475 files went up |
| 24-hour run, all 10 cameras | 26 Nov 16:43 to 27 Nov 16:43 | 14,400 files, 29.82 GB (2.98 GB per camera per day, range 2.56 to 3.42). 3 uploads failed with a temporary B2 server error and all succeeded on retry. CPU average 2.3 % (maximum 14.4 %), memory at most 76 MB, average 2.76 Mbit/s, busiest minute 7.3 Mbit/s |
| Checker, before the reboots | 28 Nov 04:01 | PASS 7 of 7 (69,017 files) |
| 5 gateway reboots during upload | 28 Nov 14:22 to 14:52 | 5 of 5 passed: the uploader came back by itself, all 10 camera folders were there, no gaps. 8 files were in flight: 6 were uploaded again, 2 were found already in the bucket (`already_present`) and not uploaded twice |
| Checker, after the reboots | 28 Nov 15:46 | PASS 7 of 7 (76,178 files) |

The checker had three faults that only showed on the live gateway (a file removed by the recorder's retention during a run, no retry for temporary B2 errors, and a grace time shorter than the run). They were fixed on 30 November and the fixed version is in the repository. The final check of 5 December used that committed version.

## 5. The final check of 5 December

The final check passed 7 of 7 over the whole run from 26 November 08:12 UTC to 5 December 07:08 UTC (214.93 hours, 172,207 segments, 287.0 GB).

The committed checker (`tools/m19_acceptance.py`) ran inside the live uploader container for about 1 hour 45 minutes, with a grace time of 14,400 s. The uploader was not stopped, restarted, pulled or rebuilt, and no video was downloaded. Bucket `Vivocontrol`, prefix `dev-gateway-01`.

| Check | Result | Detail |
| --- | --- | --- |
| Every finished local segment is uploaded | PASS | 43,219 of 43,219 |
| Every uploaded checksum matches the local file | PASS | 171,187 of 171,187 by size, ETag and SHA-256. A segment whose local file is already gone (the recorder keeps about 3 days) is compared with the checksum recorded at upload time |
| The bucket holds exactly the uploaded segments | PASS | 172,204 objects; 171,187 uploaded. The other 1,017 are from the last 14,400 s and were still uploading |
| No segment stuck (pending, conflict, missing) | PASS | none |
| No segment uploaded twice (log) | PASS | 57,472 segments with an upload line in the log (the last about 4 days) |
| Every uploaded segment has a correct index record | PASS | 171,187 of 171,187 |
| Local files unchanged | PASS | 0 files left to compare: all 43,185 files of the 26 Nov manifest had been removed by the recorder's retention |

Section 7 explains what the rows "No segment uploaded twice" and "Local files unchanged" can and cannot show.

## 6. Measured upload rate, CPU and memory at 10 cameras

At 10 cameras the uploader needs about 3 Mbit/s of upload and a small part of one CPU core.

| Measure | 24-hour run (26 to 27 Nov) | Whole run (214.9 h, to 5 Dec) |
| --- | --- | --- |
| Segments | 14,400 | 172,207 |
| Data | 29.82 GB | 287.0 GB |
| Average upload rate (Mbit/s) | 2.76 | 2.97 |
| Busiest minute (Mbit/s) | 7.3 | 40.6 |
| CPU average / maximum (% of one core) | 2.3 / 14.4 | 3.3 / 16.3 |
| Memory maximum (MB) | 76 | 96 |

The uploader's own stats lines (5,541 one-minute lines in the whole run) give a per-minute average of 2.70 Mbit/s and a peak of 37.46 Mbit/s. CPU and memory come from the same lines. The whole-run figures include the 3-day backlog of about 43,000 segments that the uploader sent when it first started on 26 November, so the whole-run average (2.97 Mbit/s) is not the live data rate. The 24-hour run (2.76 Mbit/s) is the cleaner figure for a normal day.

The whole run has a much higher busiest minute than the 24-hour run because it includes backlog clearing after stops and internet cuts, when the uploader sends as fast as the line allows (about 27 Mbit/s during the catch-up of 3 December, see the M20 report). In normal running the peak is about 7 Mbit/s. The exact cause of the single busiest minute was not traced.

The upload speed limit was 0 (no limit) in all runs except the reboot test of 28 November (section 4). All figures are for the 10-camera substream; they do not apply to a larger main stream.

## 7. Notes and limits of the evidence

The results are real, and these are the points a reader should know before relying on them.

1. **"Local files unchanged" compared zero files on 5 December.** The recorder's retention had removed every file of the 26 November manifest. The check passes, but there was nothing left to compare. The real comparison is the run of 28 November (7 of 7, before and after the reboots).
2. **"No segment uploaded twice" covers the last about 4 days only.** It reads the uploader's log, which holds 57,472 of the 171,187 uploaded segments: Docker keeps only 5 log files of 20 MB, so the log reaches back about 4 days. Older periods are covered by the 24-hour run and the checks of 28 November.
3. **The newest 1,017 objects were still uploading** while the check ran. The checker leaves them out on purpose (grace time 14,400 s). A check without grace is only possible after the cameras stop.
4. **The 9-day average rate (2.97 Mbit/s) is not the live data rate.** The whole run includes the 3-day backlog sent at the start: 172,207 segments, against about 129,000 new segments in 214.9 hours at 10 a minute. The 24-hour run (2.76 Mbit/s) is the cleaner figure for a normal day. The average segment is also smaller over the whole run (1.67 MB) than in the 24-hour run (2.07 MB). That was not analysed. Camera settings changed during the run (for example the camera switch of 4 December) and may explain it.
5. **Substream only.** The numbers are for the 10-camera substream. A larger main stream is a separate test with its own volume figures. The uploader works on finished files by name, so the video format does not matter, only the amount of data.
6. **Index delivery is not tested here.** The uploader writes the index lines to files on the gateway. How the records reach Vivo's backend is not part of M19.
7. **One gateway, one test bucket.** Everything ran on the reference gateway against the Backblaze B2 test bucket. Vivo repeats the test for acceptance.

## 8. Recommendations, what is left, and how Vivo repeats the test

M19 is ready for Vivo's repeat test. Nothing in the written scope is open on the uploader.

**Recommendations**

- Keep `workers = 2` and `backoff_max = 300`. Keep the upload speed limit at 0 unless Vivo wants to keep part of the site line free. A limit below the live data rate (about 3 Mbit/s for the 10-camera substream) means the uploader can never catch up after an outage.
- 8 days of substream on the gateway are needed to cover a 7-day outage; it keeps 3 days today (the reason is in the M20 report, section 7).
- Never change the key prefix `dev-gateway-01` on a running gateway: everything would be uploaded again.
- Run the checker again after any change to the recorder's file names or folders or to the camera streams.
- To look at the uploader at any time, the `status` and `gaps` commands of `segment_uploader` show the queue and any missing segment.

**What is left**

- Vivo repeats the test on the reference gateway. The module is accepted only if it passes again.
- The 30-day bug-fix warranty starts when the module is accepted.
- Delivered in the repository, folder `cloud/uploader`: code, README (with `deploy/README.md` for the gateway), comments in every config file, this test report and the change log (`CHANGELOG.md`).

**How Vivo repeats the check**

1. The checker is part of the uploader image (`/app/tools/m19_acceptance.py`). From the deploy folder run it inside the container: `docker compose exec -T uploader python tools/m19_acceptance.py <command> ...`. The image built on 26 November holds the older version of the checker. For the 5 December check the committed version was copied into the container (`/tmp/m19_final.py`) and run with `-e PYTHONPATH=/app`. An image built from the current repository has the fixed version. `--help` lists every option.
2. At the start of a run, write down the local files: `snapshot --config /etc/vivo-uploader/config.toml --out /data/state/manifest.json`. The manifest stays in the state folder.
3. After the run, save the log (`docker compose logs --no-color uploader > ~/uploader-final.log`) and run `report` (a markdown report) or `verify` (a short pass/fail list and an exit code) with `--config /etc/vivo-uploader/config.toml --manifest /data/state/manifest.json --log - --grace 14400 < ~/uploader-final.log`.
4. On a live gateway set `--grace` longer than the run time. The 5 December check took about 1 hour 45 minutes, so start it in the background with `nohup ... &` and watch it with `pgrep -f m19_ || echo finished`. On a quiet system, with the recorder stopped and the queue empty, use `--strict`. `--deep` downloads and hashes every object: slow, but the strongest check.
5. The test passes when the 7 checks of section 5 pass. Read the results together with the limits of section 7.
