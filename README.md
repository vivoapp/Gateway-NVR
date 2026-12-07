# Vivo Gateway NVR

Software for the Vivo CAM edge gateway (reference unit: Intel N150, Ubuntu Server 24.04 LTS).
Each part lives in its own folder, owned by one developer, and is deployed as its own Docker
Compose project on the gateway.

| Folder | What | Modules | Owner | Installed on the gateway at |
|---|---|---|---|---|
| [`recorder/`](recorder/) | Linux baseline, Frigate recording, go2rtc live streams, camera ingestion, storage, health | M1 to M12, M22, M25, M26 | Izzatullokh | `/opt/vivo-gateway` |
| [`cloud/`](cloud/) | Cloud archive upload to Backblaze B2, camera discovery, edge agent, hardening, remote support | M4, M19, M20, M21, M23, M24 | Haris | `/opt/vivo-cloud` |
| [`video-api/`](video-api/) | Vivo Video API for Vivo Watch: grants, cameras, live view (WebRTC/TURN), playback, clips | M13 to M18 | Izzatullokh | `/opt/vivo-video-api` |

Other parts get their own folder when their owners add them.

## Shared contracts

Agreements between the parts. Change them only by written agreement between the owners.

- [Substream segment format](recorder/docs/SEGMENT_FORMAT.md): the recorder writes one-minute
  substream segments that the cloud uploader reads (`/srv/vivo/recordings/substream`).
- [Sharing the gateway](recorder/docs/shared-gateway.md): how other services reach the recorder
  (camera list, go2rtc, Frigate API), their accounts, and the rules on the shared gateway.
- [Video API contract](video-api/docs/api-contract.md): what Rails and Vivo Watch can ask the gateway,
  and the grant format Rails signs.

## Rules for everyone

- No passwords, keys or tokens in Git. Secrets live in `/etc/vivo/*.env` on the gateway (root, mode 600).
- Pin every image by version and digest, so a gateway can be rebuilt exactly.
- Tell the group before a reboot, a firewall change or an internet cut on the shared gateway.
