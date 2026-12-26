# M4 ONVIF discovery: test report

26 December 2026 · Haris H · **Part 1 of 2: PC tests. The gateway run with real cameras is not done yet.**

## Summary

51 of 51 automated tests pass on a PC, on Windows and on Linux, against fake cameras over real HTTP and UDP. This does not
show that the tool reads the real test cameras correctly; that is part 2.

| System | Python | Result |
|---|---|---|
| Windows 10 | 3.13 | 51 of 51 pass |
| Ubuntu 24.04.5, x86_64 (Docker container on the PC) | 3.12.3 | 51 of 51 pass, none skipped |

## Written scope

| Written point | PC tests | Real cameras |
|---|---|---|
| Finds every ONVIF test camera and reports its profiles correctly | Pass with fake cameras | **Open** |
| A camera without ONVIF, or with it off, is listed as not discovered with a reason | Pass (ONVIF off, web page only, unplugged, discovery off) | **Open**: needs ONVIF turned off on one camera |
| Output matches the M3 configuration made by hand | Pass: `gen_config.py` accepts the entries; field names and order are those of `cameras.yaml` | **Open**: `compare` with the 10 cameras |
| Passwords from the M3 secrets file, never in the repository | Pass: same format, hidden in all output | **Open** |
| Results table per camera model | The table is produced | **Open**: one model on site (N501), so one row |

## Not tested yet

- Real cameras, and whether the N501 lists its Media2 service (if not, the address the recorder's tool uses is tried).
- The gateway itself. The Linux run was in a container, with PyYAML 6.0.5 from `requirements.txt`; the gateway uses
  Ubuntu's own `python3-yaml` package.
- Whether the gateway's firewall drops replies to multicast. The direct question is there for this case.

## Gateway run (to fill in)

| Item | Result |
|---|---|
| Date, who ran it, recorder version | |
| `scan`: cameras discovered of 10 | |
| `compare`: cameras matching of 10 | |
| Multicast replies through the firewall | |
| Camera with ONVIF turned off: reason shown | |
