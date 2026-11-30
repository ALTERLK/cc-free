#!/bin/sh
# Turns a recording (the frame list recorder.mjs wrote: each frame with how long it stayed) into an mp4 for the manual:
# H.264, 1600 px wide, 30 fps, small enough for the repository.
#   docs/manual/tools/make_video.sh <frames/NAME.txt> <out.mp4> [width]
set -eu
LIST="$1"
OUT="$2"
W="${3:-1600}"
ffmpeg -hide_banner -loglevel error -y -f concat -safe 0 -i "$LIST" \
  -vf "scale=${W}:-2:flags=lanczos,fps=30,format=yuv420p" \
  -c:v libx264 -preset slow -crf 26 -tune stillimage -movflags +faststart -an "$OUT"
ls -l "$OUT" | awk '{printf "%s  %.1f MB\n", $NF, $5/1048576}'
