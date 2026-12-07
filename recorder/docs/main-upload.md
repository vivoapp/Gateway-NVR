# Main-stream upload names for the cloud uploader (Option C)

Status: built and unit-tested (tests/unit/test_main_upload.py), tried in the lab with a pretend disk.
Off on the reference gateway (`main_upload_cameras: []`) until the cam01 cloud test.

## What it does

The cloud uploader (Haris, M19 and M20) uploads the main stream as it is, without converting it.
The gateway does not copy anything for that. The storage guard (`tools/storage_guard.py`, once a
minute) calls `tools/main_upload.py`, which:

1. For each camera in `site.main_upload_cameras` (cameras.yaml), gives every finished Frigate
   segment a second name, a hard link: one file on the disk, two names, no extra space.
   - Frigate's name: `frigate/media/recordings/YYYY-MM-DD/HH/<camera>/MM.SS.mp4` (UTC).
   - Upload name: `recordings/main/<camera>/<YYYY-MM-DD>/<camera>_<start>Z_<end>Z.mp4`, the same
     naming as the substream (SEGMENT_FORMAT.md). The end comes from the file's own length
     (`tools/mp4info.py`, which reads only the MP4 index).
   - A segment is named once Frigate has finished copying it (30 s settle time). One still
     unreadable after 10 minutes is skipped.
2. Reads the uploader's index (`site.main_upload_index`, a path on the recording disk) from where it
   stopped last time. The index is a folder of `.jsonl` files (the uploader writes one a day,
   `index-YYYY-MM-DD.jsonl`; each file keeps its own read position, and hidden files are skipped) or
   one file. It has to be on the recording disk: the storage guard runs in a container that sees
   only that disk. Each JSON line with `key`, `size` and `sha256` that matches an upload name
   (same file name, size and SHA-256) means the file is verified in Backblaze, and the upload name is
   removed. Frigate's own name stays until Frigate's retention (`record_days`) deletes it.
3. Writes `recordings/main/<camera>/stream.json` (codec, picture size, frame rate of the newest
   segment), so a changed camera setting shows, and `recordings/main/state.json` (newest named
   segment per camera, read position in the index).

## Disk safety

The storage guard counts a file with two names once. When the disk is above `disk_limit_percent`, it
deletes, oldest hour first:

1. footage whose deletion frees space now: Frigate hours whose files have no upload name waiting
   (verified, or never meant for upload), and substream segments;
2. only when nothing of that is left: the oldest hour the uploader has not verified, both names.
   Each such hour is listed in `recordings/main/early-deletions.jsonl` and raises the critical health
   alert `main_deleted_before_upload`.

The newest hour is never deleted. The health service also warns (`upload_waiting`) when the oldest
upload name is more than 24 hours old.

## Turning it on

In cameras.yaml, set `main_upload_cameras: [cam01]` and `main_upload_index` to the uploader's index
folder (for the cam01 test `cloud-main/index`, which is `/srv/vivo/cloud-main/index` on the gateway), then regenerate `services/config.json` with `tools/gen_config.py` and install it with
`gateway/setup.sh`, as for any cameras.yaml change. Main-stream segments on the reference gateway are H.265 2560x1440,
15 fps, 2 Mbit/s CBR since Dec 4 2026, 8 or 12 s long, MP4 tag hev1, with AAC audio.

Index format (Haris's uploader, seen on the gateway Dec 7 2026): one JSON line per uploaded file with
`key` (prefix, then `<camera>/<YYYY-MM-DD>/<file name>`, so it ends with the local file name), `size`
and `sha256`, among others. Records without `stream` count as main-stream ones.

Open: Safari plays H.265 only when the MP4 is
tagged hvc1, so the cloud copies may need the tag changed (a stream copy, no conversion).
