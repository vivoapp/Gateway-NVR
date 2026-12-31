# M4 ONVIF discovery: test report

31 December 2026 · Haris H · **PC tests: pass. Gateway run of 28 December: 9 of 10 cameras pass; cam05 was already offline.**

## Summary

- **Gateway, real cameras:** 9 of 10 cameras were discovered and match `cameras.yaml`. A camera with ONVIF turned off was
  listed with the right reason.
- **Open, not an M4 problem:** cam05 (192.168.30.205) has been offline since 24 December, before this test (known issue,
  confirmed by Izzatullokh on 28 and 29 December). The tool correctly listed it as not discovered, with the reason.
- **Found in review:** a scan without `--subnet` cannot find an unlisted camera on the gateway, because the firewall drops
  its reply. The tool now prints a hint and the README's first scan uses `--subnet`. The first real
  `--subnet` scan (31 December, 02:04 UTC) found four unlisted devices, and a bug in the wait for answers, now fixed.
  **Open:** one more scan with the fixed version.
- **PC, fake cameras:** 55 of 55 automated tests pass on Windows and on Linux, over real HTTP and UDP.

| System | Python | Result |
|---|---|---|
| Windows 10 | 3.13 | 55 of 55 pass |
| Ubuntu 24.04.5, x86_64 (Docker container on the PC) | 3.12.3 | 55 of 55 pass, none skipped |

## Written scope

| Written point | PC tests | Real cameras |
|---|---|---|
| Finds every ONVIF test camera and reports its profiles correctly | Pass with fake cameras | Pass for 9 of 10. **Open**: cam05 |
| A camera without ONVIF, or with it off, is listed as not discovered with a reason | Pass (ONVIF off, web page only, unplugged, discovery off) | Pass: ONVIF turned off on cam10; cam05 (no answer) is listed with a reason too |
| Output matches the M3 configuration made by hand | Pass: `gen_config.py` accepts the entries; field names and order are those of `cameras.yaml` | Pass for 9 of 10: `compare` found no difference. **Open**: cam05 |
| Passwords from the M3 secrets file, never in the repository | Pass: same format, hidden in all output | Pass: the login from the secrets file worked on 9 cameras; no login in the result files |
| Results table per camera model | The table is produced | Pass: one model on site, see below |

## Gateway run, 28 December 2026

Run on the reference gateway by Izzatullokh.

| Item | Result |
|---|---|
| Versions | Frigate 0.18.0, go2rtc 1.9.14. The recorder itself has no release number yet |
| `scan`: cameras discovered of 10 | 9. cam05: "no answer on ports 80 and 554: switched off, unplugged or a wrong address" |
| `compare`: cameras matching of 10 | 9, no differences. cam05 fails because it was not discovered |
| Camera with ONVIF turned off (cam10): reason shown | "a device answers on port 80 but not with ONVIF (Remote end closed connection without response); video port 554 is open: ONVIF is turned off or not supported" |
| ONVIF turned on again (`scan --no-login`) | cam10 is seen again; 9 of 10 seen |
| Multicast replies through the firewall | Dropped. 192.168.30.104, a device not in `cameras.yaml`, answered every scan; the firewall log shows its blocked replies (source port 3702), so the results do not mention it (found by Izzatullokh) |

### Scan with `--subnet`, 31 December 2026, 02:04 UTC

Run on the reference gateway by Izzatullokh. No recording was affected.

| Item | Result |
|---|---|
| Unlisted devices found | 4: 192.168.30.104, 192.168.30.31, 192.168.30.75 and 192.168.30.128, all "discovered, not read". That is as designed: an unlisted device gets no login |
| Bug found | Every device showed "does not answer WS-Discovery", also our own cameras. Asking 254 addresses takes about 6 s on the gateway, but the 4 s wait for answers started before that and was over too early |
| Fix | The wait starts after the last question of each round. Izzatullokh tried this change on the gateway: 10 devices answered in 14 s, the 9 working cameras and 192.168.30.104 (model YML12D_IRN) |
| The other three devices | They answer from another port, so the firewall still drops their replies. They are found by their address, which is enough |

### Camera models

As read on 28 December 2026. The main streams were changed to 750 kbps on 30 December, so the main stream's bitrate below is
the setting from before that change.

| Make and model | Firmware | ONVIF | Main stream | Substream | Problems |
|---|---|---|---|---|---|
| A_ONVIF_CAMERA N501 (9 cameras) | V1.0.4.12-build:20260203164758 | Works, codec read from Media2 | H.265 2560x1440, 15 fps, 2048 kbps, GOP 60 | H.264 640x360, 15 fps, 512 kbps, GOP 15 | None |

Frame rate and bitrate are the cameras' settings, not measurements.

### Entries for new cameras

All 10 cameras were in `cameras.yaml` already, so `cameras.discovered.yaml` was empty (0 bytes). That was as designed, but
unclear: the file now holds a comment that says why. The entries were made afterwards on a PC from the saved `results.json`:
all 9 are the same as in `cameras.yaml`, and the recorder's `gen_config.py` accepts them.

## Still open

- **cam05:** offline since 24 December, repair expected around 4 January 2027 (date not confirmed). Once Izzatullokh
  confirms that it is back, run `scan` and `compare` again for 10 of 10.
- **`--subnet`:** Izzatullokh runs the scan once more on the gateway with the fixed version.
- Adding a camera that is not in `cameras.yaml` has been tested with fake cameras only.
