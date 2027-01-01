# deploy/ : the uploader on the gateway

`compose.yaml` runs the uploader (M19 + M20) on the gateway. `compose.test.yaml` and `test.sh` try the same
setup on a PC with fake storage. The older `docker-compose.yml` and `run.sh` one folder up are the evaluation
demo (they make a throw-away MinIO login when they start) and are for local testing only.

## What the gateway setup does

| Setting | Why |
|---|---|
| runs as user 10001, not root | a bug or attack cannot act as root |
| `/srv/vivo/recordings/substream` mounted read-only | the uploader can never change or delete the recorder's files |
| container filesystem read-only, all Linux rights dropped, `no-new-privileges` | nothing to modify or escalate |
| 1 CPU, 512 MB, 200 processes | cannot starve Frigate and go2rtc |
| logs rotate at 20 MB, 5 files | cannot fill the OS disk |
| secrets only from `/etc/vivo/cloud.env` | nothing secret in Git |
| base image pinned by version and digest, Python packages pinned | the gateway can be rebuilt exactly |

## Try it on your PC first

```bash
cd cloud/uploader/deploy
./test.sh start fast      # builds the image, starts MinIO + 10 simulated cameras (a segment every 5 s)
./test.sh check           # after about a minute: proves the settings above and compares the counts
./test.sh logs
./test.sh clean           # removes everything, including the generated test passwords
```

## M19 acceptance (on your PC and on the gateway)

```bash
./test.sh start               # a segment per camera per minute (use "fast" for a quick look)
./test.sh snapshot            # remember the local files, to prove later they were not changed
# ... leave it running (24 hours for the real acceptance run) ...
./test.sh accept              # checksums, exactly once, index records, local files unchanged
                              # (while running, segments from the last 30 s count as "in flight" and are reported)
./test.sh pause               # stop the simulated cameras; wait about 10 seconds for the queue to empty
./test.sh accept --strict     # the final check: no grace, any difference fails
./test.sh resume
./test.sh report > m19-report.md      # the same, as a report with upload rate and CPU
./test.sh second              # also start a second store (second MinIO), same image and config file
./test.sh second-check        # both stores hold the same segments
```

### Check a running uploader on the gateway

`tools/m19_acceptance.py` checks a running or finished uploader without trusting the uploader's own state file. It
re-reads the recorder's files, asks the bucket for every object, and compares them with the state file, the log and the
index records. Seven checks:

1. every finished local segment is uploaded
2. every uploaded object matches the local file (size, ETag and SHA-256)
3. the bucket holds exactly the uploaded segments
4. no segment is stuck (pending, conflict or missing)
5. no segment was uploaded twice (needs the log)
6. every uploaded segment has a correct index record
7. local files are unchanged since the `snapshot` (needs the manifest)

Exit code 0 means all passed, 1 means a check failed. `python tools/m19_acceptance.py --help` lists every option. On
the gateway it runs inside the uploader container, which has the settings, the keys and the read-only recordings. It is
part of the image (`/app/tools/m19_acceptance.py`); use an image built from this version, because an older image has a
checker with known faults (fixed on 30 November 2026). From this `deploy/` folder:

```bash
# 1. At the start of a run: write down the local files. The manifest stays in the state folder.
docker compose exec -T uploader python tools/m19_acceptance.py snapshot \
    --config /etc/vivo-uploader/config.toml --out /data/state/manifest.json

# 2. After the run (24 hours or more): save the log, then start the report in the background.
#    The run of 5 December (172,000 uploaded objects) took about 1 hour 45 minutes.
docker compose logs --no-color uploader > ~/uploader-final.log
nohup docker compose exec -T uploader python tools/m19_acceptance.py report \
    --config /etc/vivo-uploader/config.toml --manifest /data/state/manifest.json \
    --log - --grace 14400 < ~/uploader-final.log > ~/m19-final-report.md 2> ~/m19-final.err &

# 3. Wait until it has finished, then read the report.
pgrep -f m19_acceptance || echo finished
tail -3 ~/m19-final.err
cat ~/m19-final-report.md
```

Rules for a run on a live gateway:

- **`--grace`** counts everything newer than that many seconds as "still in flight" and leaves it out (the number is
  printed). The default is 30 s. Set it longer than the run time (14,400 s for the run above).
- **`--strict`** means no grace. Use it only on a quiet system: recorder stopped, queue empty. Then any difference is a
  failure.
- **`--deep`** downloads and hashes every object. Slow, but the strongest check.
- **`verify`** instead of `report` prints a short pass/fail list instead of the full report.
- The report also prints the measurements: run length, segments, volume, average and busiest-minute upload rate, and
  CPU, memory and rate from the uploader's own `event=stats` lines.
- The log only reaches back as far as Docker keeps it (5 files of 20 MB, about 4 days), so the "uploaded twice" check
  covers that part of the run.
- If the checker file is copied into the container from somewhere else (for example a newer file in `/tmp`), run it with
  `-e PYTHONPATH=/app` so it finds the uploader's code.

The 24-hour acceptance run (M19): start the uploader against the real bucket with all cameras recording, write the
manifest (step 1), let it run for 24 hours, then save the log and run the report (steps 2 and 3). Pass: all 7 checks
pass. Read the result together with the limits in [`docs/M19_TEST_REPORT.md`](../docs/M19_TEST_REPORT.md).

## M20 recovery (on your PC)

```bash
./test.sh gaps                # gap report of the running uploader: never uploaded AND the file is gone
./test.sh recovery --quick    # about 6 minutes: all 18 tests with short faults, to see that it works
./test.sh recovery            # the real run, about 45 minutes (leave the window open)
./test.sh recovery --outage-days 3      # if the agreed outage length is 3 days (default 2)
./test.sh recovery-report > m20-report.md
```

The 18 tests are 5 internet cuts (C1-C5, C5 is an outage of the agreed length), 5 gateway reboots (R1-R5),
5 uploader kills (K1-K5) and 3 storage errors (S1-S3). `./test.sh recovery --list` prints them. Each one is
checked from the outside afterwards (all M19 checks in strict mode plus the gap report), and the time the
uploader needed to catch up is measured. The report ends with the calculated catch-up times and the
retention recommendation for M9.

`tools/m20_recovery.py` is for a PC or a test machine: it kills processes and cuts the storage line, so **never run it on
a gateway that is recording.** On the reference gateway the 18 tests were run in November and December 2026; how each one
was done is in [`docs/M20_TEST_REPORT.md`](../docs/M20_TEST_REPORT.md).

## Install on the gateway (first time)

1. Get the code to `/opt/vivo-cloud` (a checkout of the repository; on the reference gateway `/opt/vivo-cloud/Gateway-NVR`).
2. `/etc/vivo/cloud.env` must be filled by Jorge or Izzatullokh (template: `cloud.env.example`) with the
   B2 endpoint, bucket, region, site prefix and the application key. Check that your user can read it:
   `head -c 0 /etc/vivo/cloud.env && echo readable`.
3. `mkdir -p /var/lib/vivo-cloud` if it does not exist, then give it to the container user once:
   `cd /opt/vivo-cloud/Gateway-NVR/cloud/uploader/deploy && docker compose --profile setup run --rm init-data`
   (the `cloud/uploader/deploy` folder of the checkout; this path is the reference gateway)
4. Write the stream name for the index records into `.env` (next to `compose.yaml`; not in Git):
   `echo "UPLOAD_STREAM=sub" >> .env`. Without it every `docker compose` command here stops with a message.
5. `docker compose up -d --build`, then `docker compose ps` and `docker compose logs -f uploader`.
6. In the first minutes you should see `event=detected` and `event=uploaded` lines.

## Start the main-stream uploader (second instance)

The main stream has its own uploader next to the substream one: same image, same `cloud.env`, but its own project name,
recordings folder, state folder and key prefix.

| | Substream | Main stream |
|---|---|---|
| Compose project | `vivo-cloud` (set in `compose.yaml`) | `vivo-cloud-main` (set with `-p`) |
| Recordings | `/srv/vivo/recordings/substream` | `/srv/vivo/recordings/main` (`main.env`) |
| State folder | `/var/lib/vivo-cloud` | `/srv/vivo/cloud-main` (`main.env`) |
| Key prefix | `S3_KEY_PREFIX` in `/etc/vivo/cloud.env` | `main-dev-gateway-01` (`compose.main.yaml`) |
| Stream name in the index | `UPLOAD_STREAM=sub` in `.env` | `UPLOAD_STREAM=main` in `main.env` |

```bash
cd /opt/vivo-cloud/Gateway-NVR/cloud/uploader/deploy
docker compose --env-file main.env -p vivo-cloud-main -f compose.yaml -f compose.main.yaml up -d
```

**Never leave out `-p vivo-cloud-main`.** Without it Compose uses the name `vivo-cloud` and replaces the running substream
uploader. Use the same four options for every other command on this instance, for example `ps` or `logs -f uploader` in
place of `up -d`.

## Things to confirm on the gateway (not testable on a PC)

- **Who can read the segments.** In rootless Docker the container user is not the owner of the recorder's files,
  so they count as "other". Folders need `r-x` and files `r--` for everyone (usually the default, 755 and 644).
  Check with `ls -ln /srv/vivo/recordings/substream | head`. If not, ask Izzatullokh.
- **`/etc/vivo/cloud.env` permissions.** The repo rule says root, mode 600, but then the `haris` user cannot read
  it. It needs to be readable by `haris` (for example group `haris`, mode 640). Ask Jorge.
- **Resource limits** need cgroup v2 delegation for rootless Docker. Jorge confirmed they work; `./test.sh check`
  style checks can be repeated with `docker inspect`.
- **B2 endpoint and bucket path** (Simon): `S3_ENDPOINT_URL`, `S3_BUCKET`, and what `S3_KEY_PREFIX` (site id) should be.

## Updating

Change the image tag (`vivo-cloud-uploader:0.1.2` in `compose.yaml` and `compose.test.yaml`) when the code changes,
then `docker compose up -d --build`. Update the base image tag and digest together in `Dockerfile`.

Both uploaders use the same image, so an update is one build and two restarts. Use `up -d`, not `docker restart`: a
restart keeps the old image and the old settings. Uploads that were interrupted are checked again at the start.

### From 0.1.0 to 0.1.1 (the six new index fields)

1. `.env` needs the line `UPLOAD_STREAM=sub` and `main.env` the line `UPLOAD_STREAM=main`. If one is missing, Compose stops
   with a message and the running uploader is left alone.
2. Substream: `docker compose up -d --build`. Look at a new index line; it must have `"stream":"sub"` and the five video
   values: `docker compose exec -T uploader sh -c 'tail -n 1 "$(ls -t /data/state/index/*.jsonl | head -n 1)"'`
3. Main stream: the start command above (with `--env-file main.env -p vivo-cloud-main`), then the same look with the same
   four options. It must have `"stream":"main"`.
4. To go back: check out the version before it and run the same `up -d` commands. The old version works with the
   updated state file.

### From 0.1.1 to 0.1.2 (less disk reading and memory)

No setting changes. Update the substream, then the main stream, with the same commands as above. The first start reads a
large state file once to build an index, before the `event=startup` line appears in the log. Going back works the same way.
