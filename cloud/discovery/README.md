# ONVIF camera discovery (Vivo CAM module M4)

Finds the ONVIF cameras on the gateway's camera network, reads what each one is (manufacturer, model, firmware,
serial number, every stream profile), picks main stream and substream, and writes entries in the format of the
recorder's camera list (`recorder/cameras.yaml`, M3). A camera that cannot be found or read is listed with the reason.

**It only reads.** It never changes a camera, `cameras.yaml` or Frigate; a person checks the entries and adds them.

Status: run on the reference gateway on 28 December 2026, 9 of 10 cameras pass; cam05 was already offline. See
[`docs/M4_TEST_REPORT.md`](docs/M4_TEST_REPORT.md).

## Before the first run on the gateway

1. **Agreement of the recorder's owner.** `recorder/docs/shared-gateway.md` says other services never connect to the
   cameras over ONVIF. This tool has to, so it needs a written exception. It opens no RTSP session.
2. **The secrets file.** `/etc/vivo/secrets.env` is readable by root only, so a scan with logins is run by someone with
   sudo. `--no-login` needs neither sudo nor the file, but shows only who is there.
3. Tell the group before and after the run.

## Install

Nothing to install on the gateway: Python 3.11 or newer and PyYAML are there already (Ubuntu's `python3-yaml`, from the
recorder's setup). It runs directly on the host, not in a container, because discovery needs the camera network itself.

## Use

```bash
cd /opt/vivo-cloud/Gateway-NVR/cloud/discovery

# first scan: who is there? asks every address of the camera network; no login, no sudo
python3 -B -m onvif_discovery scan --no-login --subnet 192.168.30.0/24

# read every camera in cameras.yaml and save the results where only root can read them
sudo python3 -B -m onvif_discovery scan --out /root/m4-scan

# compare the saved scan with what was configured by hand in M3
sudo python3 -B -m onvif_discovery compare /root/m4-scan/results.json

# read a new camera and get its cameras.yaml entry (VIVOCAM is the login's name, never the password)
sudo python3 -B -m onvif_discovery scan --hosts 192.168.30.211 --credentials VIVOCAM
```

**Use `--subnet` to find a camera that is not in `cameras.yaml`.** Without it, only listed cameras are asked directly. The
others get only a multicast question, and the gateway's firewall drops their replies. The scan prints a hint when
`--subnet` is not used. A camera found this way is listed as `discovered, not read`, because an unknown device never gets
a login; read it with `--hosts` and `--credentials`.

| Option | Meaning |
|---|---|
| `--cameras FILE` | The recorder's camera list. Default `/opt/vivo-gateway/cameras.yaml` (or `VIVO_INVENTORY`) |
| `--secrets FILE` | The recorder's secrets file. Default `/etc/vivo/secrets.env` (or the folder in `VIVO_ETC`) |
| `--hosts A,B` and `--credentials NAME` | More addresses to read, and which login of the secrets file they use |
| `--subnet 192.168.30.0/24` | Also look at every address of a private network (/22 or smaller): ONVIF discovery question and a check whether the video port is open. Needed to find cameras that are not in the list. Off by default; the scan then prints a hint |
| `--interface IP` | The gateway's own address on the camera network, when it has several networks |
| `--no-multicast` | Ask only known addresses |
| `--no-login` | Do not read the secrets file and send no login |
| `--port`, `--timeout` | ONVIF port for cameras that do not answer discovery (80), seconds per answer (8) |
| `--all` | Also write entries for cameras that are already in the list |
| `--out FOLDER` | Save `results.md`, `results.json` and `cameras.discovered.yaml`. The last one lists only cameras that are not in `cameras.yaml` yet; if there are none, it holds a comment that says so. Differences in listed cameras are found by `compare` |

Exit code: 0 all good, 1 a camera is missing, incomplete or different, 2 the command could not run.

### Add a new camera to the recorder

1. Copy only the entries (from `- id:` on) under the existing `cameras:` line of `cameras.yaml`. Never paste a second
   `cameras:` line: YAML keeps only the last one, and the existing cameras would be gone.
2. Add the new camera's id to `site.main_upload_cameras` in the same file if its main stream must go to the cloud. Without
   it, the camera records locally but its main stream never reaches the cloud, and `gen_config.py` does not warn about it.

## Results

| Result | Meaning |
|---|---|
| `discovered` | Read completely, main and substream found |
| `discovered, incomplete` | It is there, but something is missing (no second stream, a strange answer); see the reason |
| `discovered, not read` | It is there, but no login was available or allowed for it |
| `login refused` | The camera refused the login. It is tried once, so a camera is not locked by repeated tries |
| `not discovered` | With the reason: no answer at all, or the video port is open but ONVIF is off or not supported |

## How it works

1. **Find:** a WS-Discovery question by multicast, and the same question directly to every known address. The direct
   question matters because the gateway's firewall drops the replies to a multicast (seen on 28 December 2026). With
   `--subnet`, every address of the network gets the direct question.
2. **Read:** the camera's clock first (logins are signed with it, because camera clocks are often wrong), then device
   information and stream profiles.
3. **Codec:** from the newer Media2 service. The test cameras' older service reported H.264 while they sent H.265
   (`recorder/docs/findings.md`, F5). If only the older service answers, the result says so.
4. **Main and substream:** main is the largest picture; the substream is the smaller stream closest to 640x360, the
   recorder's detect size.
5. **Entry:** known cameras keep their id. New ones get the number after the highest in use. `hwaccel` is written only
   when the substream's codec differs from the site's decoder, `audio` follows from the camera's audio codec. M3 has no
   field for the serial number, so it is a comment.

### Security

- Logins come only from the M3 secrets file. Its URL-encoded passwords are decoded for ONVIF. The template's `change-me`
  is never sent.
- A login goes only to cameras in `cameras.yaml` or given with `--hosts`, never to an unknown device, and only as a
  digest. Redirects, proxies and service addresses on another host are not followed.
- Passwords are replaced by `***` in all output, also when a camera repeats them.
- Camera answers are not trusted: limited size, no DTDs, one line of text, quoted in YAML.
- `results.*` hold serial numbers and addresses: do not commit them (`out/` is ignored), and save them in a folder
  only root can read, not in `/tmp`.

## Test

```bash
pip install -r requirements-dev.txt
pytest
```

The tests start fake cameras on 127.0.0.x, with real HTTP and UDP. On Linux without a local Python setup, from `cloud/`'s
parent folder: `docker run --rm -v "$PWD:/repo:ro" -w /repo/cloud/discovery python:3.12-slim-bookworm sh -c
"pip install -q -r requirements-dev.txt && pytest -p no:cacheprovider"`.

## Limits

- Frame rate and bitrate are the camera's settings, not measurements. `recorder/tools/probe_cameras.py` measures.
- Login by WS-Security digest over HTTP only; cameras that accept only HTTP Digest or HTTPS are reported, not read.
- IPv4 only. A device with several lenses or channels: only the first video source is used, with a note.
- Not included: adding cameras to Frigate, a screen in Vivo's apps, changing camera settings, certifying models.
