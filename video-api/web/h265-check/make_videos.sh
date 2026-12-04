#!/usr/bin/env bash
# Make the synthetic clips for the H.265 playback check (index.html in this folder). No site footage:
# ffmpeg's own test pattern, with a running clock so smooth playback is easy to see.
#
#   h265-main.mp4        H.265 Main, 2560x1440, 15 fps, keyframe every 4 s, 2 Mbit/s, MP4 tagged hvc1 with faststart:
#                        the production main stream (Simon, Dec 4) in the gateway's upload container (Option C)
#   h265-main-frag.mp4   the same stream as fragmented MP4, the way a web player (hls.js, dash.js) feeds it
#   h264-1080p.mp4       H.264 High, 1920x1080, 15 fps: the reference every browser should play
#   h264-1080p-frag.mp4  the same as fragmented MP4
#
# usage: video-api/web/h265-check/make_videos.sh   (needs ffmpeg with libx265 and libx264)
# The clips are not committed (.gitignore); run this again to remake them.
set -euo pipefail
cd "$(dirname "$0")"
SECS=10
Q=(-hide_banner -loglevel error -y)

ffmpeg "${Q[@]}" -f lavfi -i "testsrc=size=2560x1440:rate=15:duration=$SECS" \
  -c:v libx265 -preset fast -profile:v main -pix_fmt yuv420p \
  -x265-params "keyint=60:min-keyint=60:scenecut=0:level-idc=50:log-level=error" \
  -b:v 2000k -maxrate 2000k -bufsize 2000k -tag:v hvc1 -movflags +faststart h265-main.mp4

ffmpeg "${Q[@]}" -f lavfi -i "testsrc=size=1920x1080:rate=15:duration=$SECS" \
  -c:v libx264 -preset fast -profile:v high -level 4.0 -pix_fmt yuv420p -g 15 -keyint_min 15 -sc_threshold 0 \
  -b:v 1000k -maxrate 1500k -bufsize 2000k -movflags +faststart h264-1080p.mp4

for f in h265-main h264-1080p; do
  tag=(); [ "$f" = h265-main ] && tag=(-tag:v hvc1)
  ffmpeg "${Q[@]}" -i "$f.mp4" -c copy "${tag[@]}" -movflags +frag_keyframe+empty_moov+default_base_moof "$f-frag.mp4"
done

for f in h265-main.mp4 h265-main-frag.mp4 h264-1080p.mp4 h264-1080p-frag.mp4; do
  printf '%-22s %8s bytes  ' "$f" "$(wc -c < "$f" | tr -d ' ')"
  ffprobe -v error -select_streams v:0 -show_entries stream=codec_name,codec_tag_string,profile,level,width,height,r_frame_rate \
    -of csv=p=0 "$f"
done
