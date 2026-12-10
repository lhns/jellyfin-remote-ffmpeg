#!/bin/sh
# Started in the background by entrypoint.sh, once per container start: runs each ffmpeg dir's
# CUDA filters and NVENC on a few synthetic frames, so the driver JIT-compiles their kernels into
# $HOME/.nv now instead of in the first real transcode (README.md, "Worker"). Never fails the
# container; each run is bounded and idle-priority, and a real job just runs alongside.
log() { echo "prewarm: $*"; }

ls /dev/nvidia[0-9]* >/dev/null 2>&1 || { log "skipped, no NVIDIA device"; exit 0; }

# sshd first: wait (at most 10 s) until something listens on port 22.
i=0
while [ $i -lt 20 ] && ! awk '$2 ~ /:0016$/ && $4 == "0A" { f = 1 } END { exit !f }' \
    /proc/net/tcp /proc/net/tcp6 2>/dev/null; do
  sleep 0.5
  i=$((i + 1))
done

prio=
ionice -c 3 true 2>/dev/null && prio="ionice -c 3"
# run <seconds> <command>: idle priority, KILLed 5 s after its TERM.
run() {
  t=$1
  shift
  # shellcheck disable=SC2086  # $prio is empty or three words
  $prio nice -n 19 timeout -k 5 "$t" "$@" </dev/null >/dev/null 2>&1
}

tmp=$(mktemp -d) || exit 0
trap 'rm -rf "$tmp"' EXIT
for d in /usr/lib/jellyfin-ffmpeg-*/; do
  d=${d%/} n=${d##*/}
  f=$d/ffmpeg
  [ -x "$f" ] || continue
  # A driver too old for this build's CUDA or NVENC fails here.
  if ! run 30 "$f" -v quiet -init_hw_device cuda=cu:0 -f lavfi -i nullsrc=s=64x64 -frames:v 1 -f null -; then
    log "$n: skipped, CUDA init failed"
    continue
  fi
  filters=$("$f" -hide_banner -filters 2>/dev/null)
  has() { printf '%s\n' "$filters" | grep -q " $1 "; }
  t0=$(date +%s) failed='' ran=''
  # job <name> <ffmpeg arguments>: one bounded run on 5 frames of a synthetic 720p source.
  job() {
    j=$1
    shift
    ran="$ran $j"
    run 90 "$f" -nostdin -y -init_hw_device cuda=cu:0 -filter_hw_device cu "$@" || failed="$failed $j"
  }
  src='testsrc2=size=1280x720:rate=24'

  # Upload, scale and H.264 encode; its output feeds the decode job.
  v=format=nv12,hwupload_cuda
  has scale_cuda && v=$v,scale_cuda=640:360
  rm -f "$tmp/a.mp4"
  job h264_nvenc -f lavfi -i "$src" -vf "$v" -c:v h264_nvenc -frames:v 5 "$tmp/a.mp4"

  # NVDEC decode, deinterlace and transpose, HEVC encode.
  v=
  for x in yadif_cuda bwdif_cuda; do has $x && v=$v,$x; done
  has transpose_cuda && v=$v,transpose_cuda=dir=clock
  v=${v#,}
  if [ -s "$tmp/a.mp4" ]; then
    job hevc_nvenc -hwaccel cuda -hwaccel_output_format cuda -hwaccel_device cu -i "$tmp/a.mp4" \
      ${v:+-vf "$v"} -c:v hevc_nvenc -frames:v 5 -f null -
  fi

  # Tonemapping needs an HDR-tagged 10-bit source.
  if has tonemap_cuda; then
    job tonemap_cuda -f lavfi -i "$src" -vf "format=p010le,setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc,hwupload_cuda,tonemap_cuda=format=nv12:p=bt709:t=bt709:m=bt709:tonemap=bt2390:peak=100:desat=0" \
      -c:v h264_nvenc -frames:v 5 -f null -
  fi

  if has overlay_cuda; then
    job overlay_cuda -f lavfi -i "$src" -f lavfi -i 'color=c=white@0.5:s=320x180:r=24' \
      -filter_complex '[0]format=nv12,hwupload_cuda[m];[1]format=yuva420p,hwupload_cuda[o];[m][o]overlay_cuda' \
      -c:v h264_nvenc -frames:v 5 -f null -
  fi

  log "$n: done in $(($(date +%s) - t0)) s:$ran${failed:+; failed:$failed}"
done
exit 0
