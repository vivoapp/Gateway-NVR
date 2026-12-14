# Block C test reports (M14 to M18)

The reports named in the Block C results pages ([block-c-1](../../block-c-1-results.md),
[block-c-2](../../block-c-2-results.md), [block-c-3](../../block-c-3-results.md)), copied from
`video-api/reports` on the workstation. All times are UTC. They hold measurements only, no footage,
pictures or grants.

## On the Vivo reference gateway (vivo-n150, real Frigate 0.18.0 recordings)

| File | What it is |
|---|---|
| m14-check-gateway-20261122-150122.md | M14: every route, the security set and the audit log, 21 of 21 |
| m16-probe-gateway-20261122-151825.md | M16 on the gateway itself (the building-network figure): first picture and 20 seeks over 24 hours |
| m16-playback-gateway-vpn-20261122T151938.md | M16 in a real browser (hls.js, headless Chrome) on the workstation in Korea, over the VPN (about 340 ms round trip) |
| m16-playback-gateway-vpn-20261122T151314.md | the same, 6 minutes earlier; kept as the raw record |
| m17-clips-gateway-20261122-152051.md | M17: clips, 8 of 8; the clip was checked on the gateway and never left it |
| m18-contract-20261123-123627.md | M18: the contract suite against Frigate on the gateway (4 of 4) and against the mock on the workstation (4 of 4) |
| m15-live-gateway-vpn-20261129T050359.md | M15 over the VPN after the go2rtc settings: first frame median 1.91 s, 10 of 10; video stopped 411 ms after the refused renewal |
| m15-load-gateway-vpn-20261129T051454.md | M15 load: 10 cameras recording, 10 viewers (5 on cam01), one camera connection per stream, CPU peak 44.7%, the 6th cam01 viewer refused with 429 |
| soak72-gateway-20261203T154545Z.md | The 72-hour test, Nov 30 to Dec 3: 4 passed, 2 failed (explained in block-c-3) |

## Remote, through Vivo's AWS test server (Dec 7)

| File | What it is |
|---|---|
| m15-live-remote-mac-home-turn-20261207T102845.md | M15 through TURN from a Mac on a home connection in Korea: median 2.26 s, 10 of 10; revocation 1.21 s |
| m15-live-remote-phone-lte-20261207.md | M15 from an iPhone on LTE: through TURN median 2.61 s, 10 of 10; revocation 1.15 s; without forcing TURN 2.67 s; the earlier runs and findings F12 and F13 |
| m15-turn-mac-20261207T102702Z-paths.md, m15-phone-20261207T103733Z-paths.md, m15-phone2-20261207T104726Z-paths.md, m15-phone3-20261207T110156Z-paths.md | Summaries of the gateway's packet captures: every remote session went through the TURN server (the captures themselves are in the milestone ZIP) |

## Remote, direct path without a port forward (Dec 14)

| File | What it is |
|---|---|
| m15-live-remote-mac-home-direct-20261214T115913.md | M15 from a Mac on a home connection in Korea, TURN allowed but not forced: 10 of 10 direct to the office's public address on UDP 8555, median 2.05 s; revocation 1.34 s |
| m15-direct-20261214T115532Z-paths.md | Summary of the gateway's packet capture: all 11 sessions went from the gateway's UDP 8555 straight to the viewer, none through the TURN server. The viewer's address is replaced by "viewer (home)"; the capture itself stays with the tester |

## On the workstation lab (Nov 8): Frigate 0.18.0 and go2rtc 1.9.14 with four fake cameras

| File | What it is |
|---|---|
| m14-check-lab-20261108-061624.md | M14, 21 of 21 |
| m15-live-lab-20261108T063719.md | M15 on the building network: first frame and the cut on a refused renewal |
| m15-live-lab-turn-20261108T064311.md | M15 through TURN, 0 of 10: the run that showed findings F4 (relay ports reused); fixed, and passed through Vivo's server on Dec 7 |
| m15-live-gateway-vpn-20261124T123425.md | M15 on the gateway over the VPN, cam01 H.264 substream: first frame 10 of 10 (median 1.91 s), the cut failed (findings F11) |
| m15-live-gateway-vpn-20261124T123921.md | The same after the F11 fix: first frame median 2.00 s, video stopped 363 ms after the refused renewal |
| m16-playback-lab-20261108T061936.md | M16, 14 minutes of footage |
| m17-clips-lab-20261108-062240.md | M17, with the keep time set to 60 s |

## On the workstation against the mock recorder (Nov 22)

| File | What it is |
|---|---|
| m16-playback-mock-mac-20261122T141617.md | M16 through the mock recorder, 2 of 2 |
| m17-clips-mock-mac-20261122-141805.md | M17 through the mock, 8 of 9: the clip read 1,790 s long (findings F9); kept as the raw record |
| m17-clips-mock-mac-20261122-142353.md | the same after the fix, 9 of 9 |
