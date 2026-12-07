# M20 interrupted upload and recovery: test report

4 December 2026 (updated 7 December 2026) · Haris H

## 1. Summary

M20 passed all 18 tests on the real gateway (192.168.30.200). After the route to Backblaze was closed for 24 hours, the queue was empty again 2 h 57 min after the route came back, and nothing was lost.

- **All 18 tests passed:** 5 reboots, 5 uploader kills, 3 storage errors and 5 internet cuts (5 min, 15 min, 30 min, 60 min and 24 h).
- **After the 24-hour block:** uploaded files 154,228 = objects in the bucket 154,228. 0 lines with `conflict`, `missing` or `ERROR`. 0 `already_present`. The gap report says "No gaps".
- **Catch-up (end of block to empty queue):** 4 min 31 s, 5 min 48 s, 7 min 21 s, 7 min 56 s and, for the 24-hour block, 2 h 57 min.
- **7-day outage (calculated):** about 100,800 files (about 210 GB) and about 20 to 21 hours of catch-up. This needs 8 days of substream on the gateway. It keeps 3 days today.
- **Limits of the tests** are listed in section 6.

## 2. Test setup

All tests ran on the main gateway (`vivocontrol-n150`, 192.168.30.200) with the 10 real cameras, against the real Backblaze B2 bucket.

| Item | Value |
| --- | --- |
| Uploader | Image `vivo-cloud-uploader:0.1.0`, container `vivo-cloud-uploader-1`, rootless Docker, restart policy `unless-stopped` |
| Settings | `workers = 2`, `backoff_initial = 2` s, `backoff_max = 300` s, no speed limit (limit 0) |
| Storage | Backblaze B2 bucket `Vivocontrol`, prefix `dev-gateway-01` |
| What is uploaded | Substream (H.264, 640x360, 15 fps): 14,400 files a day, 29.82 GB a day, 2.07 MB per file, 2.76 Mbit/s for 10 cameras |
| Site upload speed | 104.59 Mbps (measured by Jorge on `.199`, shared line) |
| Local retention | 3 days of substream (about 43,250 files on disk) |

In the reboot and kill tests the speed limit was set to 2 Mbit/s so that files were always in flight. It was set back to 0 after each series.

**How the faults were made.** Reboots of the gateway at the agreed times. Kills with `docker kill`. Storage errors with a test proxy (`tools/fault_proxy.py`). Internet cuts: Izzatullokh blocked only the route to Backblaze, nothing else, and posted the start and end times in the group.

**How each test was checked.** Uploaded files against objects in the bucket (`status --remote`), a log scan for `conflict`, `missing` and `ERROR`, and the gap report (`gaps`). For the 24-hour block a logger wrote one line a minute (queue counts, log lines, CPU, memory).

The M19 acceptance run (24 hours, 10 cameras; the checker passed 7 of 7) is reported separately.

## 3. Results of the 18 tests

All 18 tests passed. After every test event the uploader recovered on its own, with no duplicate and no missing file.

| Test | Count | When (UTC) | Result |
| --- | --- | --- | --- |
| Gateway reboots | 5 | 28 Nov, 14:22 to 14:52 | 5 of 5. Uploader back by itself, 10 camera folders, no gaps. 8 files were in flight: 6 uploaded again, 2 found in the bucket (`already_present`), none twice |
| Uploader kills | 5 | 1 Dec, 04:55 to 05:21 | 5 of 5. The file in flight was reconciled each time. No `conflict`, `missing` or `ERROR`. Final: uploaded 113,538 = bucket 113,538 |
| Storage errors | 3 | 1 Dec (two), internet cuts (one) | 3 of 3: wrong credentials, storage full, storage unreachable |
| Internet cuts | 5 | 1 Dec to 3 Dec | 5 of 5, table below |

**Storage errors.** The first two were made with the test proxy. The real key was never touched.

- Wrong credentials (the proxy answers `403 InvalidAccessKeyId`, as B2 does for a wrong key), 05:35 to about 05:42: the log shows `storage_refused_credentials`, `service_paused_for=248s`. One try per file, no hammering, 20 files waiting. After the fault: no `upload_failed`, `conflict` or `ERROR`.
- Storage full (`507 StorageFull`), 05:43 to about 05:48: `storage_full`, `service_paused_for=244s`. 11 files waiting. After the fault: uploaded 113,747 = bucket 113,747.
- Storage unreachable: shown by the five internet cuts (`upload_failed kind=outage`, waits growing to the 300 s limit).

**Internet cuts.** Catch-up is the time from the end of the block to an empty queue.

| Cut | Block (UTC) | Length | Backlog peak (files) | Catch-up | Uploaded and bucket, final check |
| --- | --- | --- | --- | --- | --- |
| 1 | 1 Dec, 13:25 to 13:30 | 5 min | 86 | 4 min 31 s | 118,428 and 118,437 |
| 2 | 1 Dec, 13:39 to 13:54 | 15 min | 180 | 5 min 48 s | 118,698 and 118,698 |
| 3 | 2 Dec, 11:06 to 11:36 | 30 min | 335 | 7 min 21 s | 131,738 and 131,738 |
| 4 | 2 Dec, 11:46 to 12:46 | 60 min | about 620 | 7 min 56 s | 132,478 and 132,478 |
| 5 | 2 Dec, 13:11 to 3 Dec, 13:16 | 24 h 5 min | about 14,480 | 2 h 57 min | 154,228 and 154,228 |

In every cut the uploader stayed up (no restart), with no `conflict`, `missing` or `ERROR`. Retry waits grew to the 300 s limit (281.7 s in cut 4), so it did not hammer the storage. The 9 files of difference in cut 1 are normal: the bucket is listed a few seconds after the counts, and 10 new files arrive every minute.

Catch-up grows slowly with the length of the cut. In cuts 1 to 3 about 3.5 minutes of it is the uploader waiting for its retry timer, not slow uploading. The drain speed was 1.3 to 1.8 files a second (22 to 30 Mbit/s).

## 4. The 24-hour block in detail

The route to Backblaze was closed for 24 h 5 min (13:11 UTC on 2 Dec to 13:16 UTC on 3 Dec). The queue was empty again at 16:13 UTC, so the measured catch-up is 2 h 57 min (accurate to 1 minute, the logger writes one line a minute).

**During the block.** Measured on 3 Dec at 13:05 UTC, 11 minutes before the end:

- The uploader was up for 31 hours with no restart. The uploaded counter stayed at 132,608 for the whole block.
- 14,360 files were waiting and the number grew by about 10 a minute, so about 14,480 (about 30 GB) at the end.
- The oldest waiting file had 358 attempts and a wait of about 200 s (`kind=outage`, `EndpointConnectionError`). No hammering.
- 43,240 files were on the disk (about 3 days), so nothing was deleted before it was uploaded.
- CPU 0 to 7 %, memory about 118 MiB of the 512 MiB limit.

**Catch-up.** Uploads started again at about 13:18 UTC, about 2 minutes after the end of the block (the retry timer). The queue had 284 files at 16:10, 14 files at 16:13 and none at 16:14.

- 16,250 files were uploaded during the catch-up: the backlog plus about 1,770 new files that arrived in the meantime.
- Speed: about 1.6 files a second (about 27 Mbit/s), which clears the backlog at a net speed of about 83 files a minute.
- The site upload speed is 104.59 Mbps, so the uploader used about a quarter of it. It runs with `workers = 2` and no speed limit. We did not test whether more workers are faster.
- CPU peak about 11 %, memory 118 to 133 MiB of 512 MiB, uploader up for 43 hours with no restart.
- Log lines per minute rose to 90 to 120 during the catch-up and went back to the normal 21 when the queue was empty.

**Checks after the catch-up.**

- The uploaded counter then rose by exactly 10 a minute (148,858 at 16:14 UTC on 3 Dec to 154,208 at 01:09 UTC on 4 Dec: 5,350 files in 535 minutes). Nothing was stuck.
- Final check on 4 Dec: 0 lines with `conflict`, `missing` or `ERROR` and 0 `already_present` since the end of the block. Uploaded 154,228 = objects in the bucket 154,228. 43,250 files on the disk.
- Gap report: "No gaps: every segment the uploader has seen is uploaded or still on the disk."

**Note on 06:42 UTC.** Izzatullokh told us that Ubuntu's automatic security updates restarted the block service at 06:42 UTC on 3 Dec, so the route to Backblaze was open for about 1 second at 06:42:43 and again at 06:42:50. We checked it. The uploader log has no entry from 06:42:40 to 06:42:59. There was no `uploaded` or `already_present` event in the whole block (16,460 log lines), and the counter stayed at 132,608 for the 24 hours. Nothing was sent in those seconds.

## 5. A 7-day outage and the gateway storage

A 7-day outage is calculated, not tested: about 100,800 files (about 210 GB) wait, and the catch-up takes about 20 to 21 hours. The gateway must keep 8 days of substream for this. It keeps 3 days today. Simon agreed in the group on 1 Dec that the real test is 24 hours and the 7-day figures are calculated from it.

|  | 24-hour block (measured) | 7-day outage (calculated) |
| --- | --- | --- |
| Files waiting at the end | about 14,480 | about 100,800 |
| Size waiting | about 30 GB | about 210 GB |
| Catch-up | 2 h 57 min | about 20 to 21 h |

**How it is calculated.** 7 days x 14,400 files = 100,800 files, at 2.07 MB each. The measured net speed is about 83 files a minute, so 100,800 files take about 20 hours, plus about 2 minutes for the retry timer. As a rule of thumb the catch-up takes about 0.12 times the length of the outage (24 h gave 2 h 57 min).

**What the gateway must keep.** The substream must stay on the disk for the outage plus the catch-up: 7 days plus about 21 hours is under 8 days. With 3 days, about 4 days of a 7-day outage (57,600 files, about 119 GB) would be deleted by the gateway's retention before it could be uploaded.

| Substream kept | Substream on disk | Whole disk used (1,306 GB), main stream kept 7 days |
| --- | --- | --- |
| 3 days (today) | about 90 GB | about 309 GB (24 %) |
| 7 days | about 209 GB | about 429 GB (33 %) |
| 8 days | about 239 GB | about 459 GB (35 %) |

The substream size is measured (29.82 GB a day). The disk size and the main stream (31.5 GB a day) are from Izzatullokh's 29 Nov report. Retention itself belongs to M9.

**Assumptions.** The uploader keeps the measured speed (about 27 Mbit/s) and the site line keeps that much free. The volume stays at 29.82 GB a day (2.76 Mbit/s). If the volume changes, for example with the main stream, the same method applies: catch-up time = outage length x data rate / (upload speed - data rate), and it must be measured again.

## 6. Notes and limits

These points show what the tests do and do not prove.

- **Kills are manual stops.** `docker kill` and `docker stop` count as a manual stop: Docker does not restart the container after them (checked on the gateway, with `unless-stopped` and with `always`), so the restart was done by command. A crash or an out-of-memory kill is restarted by Docker's restart policy; this was not tested separately. A reboot is covered by the 5 reboot tests.
- **Two storage errors are simulated.** The test proxy answered like B2 does. After each fault the uploader was recreated with the real endpoint, which is what an operator does after fixing a key. It did not recover inside the running process. Recovery from temporary storage errors without any restart was seen in the 24-hour M19 run (3 failed uploads from a real B2 `InternalError`, all fine on retry) and is exercised by the local test script `tools/m20_recovery.py`, which was not run on the live gateway. A 500 `InternalError` test was not made on purpose, because it is not in the list of three storage errors.
- **The retry timer dominates short cuts.** After a short cut most of the catch-up is the uploader waiting for its next try (`backoff_max = 300` s). A smaller value would shorten it and cause more retries. It is a configuration value and was not changed.
- **Counter and bucket differ by a few files while files arrive.** The bucket is listed a few seconds after the counts, and 10 new files arrive every minute, so a gap of up to about 10 files is normal. At a quiet moment the two match exactly (154,228 and 154,228).
- **Recording gaps are not upload loss.** The gap report lists segments the uploader has seen and that were deleted before upload. Where the recorder made no file, the uploader cannot see it. Each reboot cost about 60 to 70 s of main stream and 48 to 53 s of substream, and camera 8 restarted by itself on 30 Nov at 17:35 UTC. These are recording gaps.
- **The long cut was 24 hours.** Only the route to Backblaze was closed. The 7-day figures in section 5 are calculated from it.
- **The numbers are for the substream as it runs today** (H.264, 640x360). The final cloud stream is not decided. A main-stream uploader would need its own measure of the volume and the catch-up. The reboot, kill and storage tests stay valid for any stream.
- **Speed.** More workers were not tested. The site line is shared.

## 7. Recommendations

Recommended retention for the substream on the gateway (M9): **8 days.** It covers a 7-day outage plus the catch-up of about 21 hours, and it uses about 35 % of the disk with today's main-stream setting. With the current 3 days, about 4 days of a 7-day outage would be lost.

- **Keep the uploader settings** `workers = 2` and no speed limit. The uploader used about a quarter of the site line and clears a 7-day outage in about 20 to 21 hours. Test more workers only if a bigger stream needs it.
- **Keep `backoff_max = 300` s.** Lower it only if a shorter catch-up after short cuts is wanted. The price is more retries during an outage.
- **Measure the volume again** when the final cloud stream is decided (rate and catch-up). The 7-day figures need a new calculation then.

## 8. Against the written scope, and what is left

The tests are finished. Steps 1 to 3 are done; step 4 is for Vivo.

| Done when (written scope) | Result |
| --- | --- |
| After every test event the uploader recovers on its own, with no duplicates and no missing segments | 18 of 18 tests passed. Uploaded = bucket (154,228), 0 errors. See sections 3, 4 and 6 |
| The gap report is correct and empty when nothing was lost | "No gaps" after the 24-hour block |
| Catch-up after the agreed outage is within the time agreed before start | 2 h 57 min for the 24-hour outage. Please confirm in writing the time that was agreed |
| The recommended retention days are written in the report | 8 days (section 7) |

1. **Repository cleanup (REPO-A): done.** The fixed MinIO login is removed from Git (commit `2debf52`, 4 December).
2. **Final full checker run: done.** On 5 December the committed `tools/m19_acceptance.py` ran inside the uploader container over 214.9 hours and passed 7 of 7 (see the M19 report).
3. **Merge: done.** Izzatullokh reviewed and merged the pull request on 7 December.
4. **Vivo repeats the tests** and accepts. The 30-day warranty follows. One point is open: the catch-up time agreed before start, confirmed in writing (table above).

The substream uploader keeps running until M19 and M20 are accepted. The report is ready for submission. The date is for Simon to confirm in writing.
