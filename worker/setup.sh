#!/bin/sh
# Image build step: installs what the collected ffmpeg builds depend on, then proves that each
# build runs on its own libraries.
set -eu
share=/usr/share/jellyfin-remote-ffmpeg

# Dependencies of every build, as one `apt-get satisfy` so the versions agree. Each file is one
# Depends field without a newline: the comma keeps two files' ends from fusing.
deps=$(for f in "$share"/depends/*; do cat "$f"; printf ', '; done)
set -f
IFS=,
set --
for d in $deps; do
  d=${d# }
  [ -z "$d" ] || set -- "$@" "$d"
done
unset IFS
set +f
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get satisfy -y --no-install-recommends "$@"
# shellcheck disable=SC2046  # one package per word
apt-get install -y --no-install-recommends openssh-server $(sort -u "$share"/fonts/*)
rm -rf /var/lib/apt/lists/* /etc/ssh/ssh_host_*
mkdir -p /var/cache/ffmpeg-ship

# The builds' RPATH points here; if it exists the shim no longer decides which libs are used.
[ ! -e /usr/lib/jellyfin-ffmpeg ] || { echo "/usr/lib/jellyfin-ffmpeg must not exist" >&2; exit 1; }

fail=0
while read -r name ref ffmpeg_sha ffprobe_sha; do
  d=/usr/lib/$name
  [ "$(sha256sum <"$d/dist/ffmpeg" | cut -d' ' -f1)" = "$ffmpeg_sha" ] &&
  [ "$(sha256sum <"$d/dist/ffprobe" | cut -d' ' -f1)" = "$ffprobe_sha" ] ||
    { echo "$name: binaries differ from the recorded source $ref (two sources with one version?)" >&2; fail=1; }
done <<EOT
$(cat "$share"/sources/*)
EOT
[ $fail = 0 ] || exit 1

# shellcheck disable=SC2013  # dir names and library paths have no spaces
for d in $(cut -d' ' -f1 "$share"/sources/* | sed 's|^|/usr/lib/|'); do
  for f in "$d/dist/ffmpeg" "$d/dist/ffprobe" $(find "$d/dist/lib" -type f); do
    [ "$(head -c4 "$f" | od -An -c | tr -d ' ')" = '177ELF' ] || continue
    LD_LIBRARY_PATH=$d/dist/lib ldd "$f" >/tmp/ldd.out 2>&1 || { cat /tmp/ldd.out; fail=1; continue; }
    if grep -q 'not found' /tmp/ldd.out; then echo "$f:"; grep 'not found' /tmp/ldd.out; fail=1; fi
    # A library that exists in this version's dist/lib must come from there, never from another
    # version or the system.
    # shellcheck disable=SC2013
    for p in $(grep -o '=> /[^ ]*' /tmp/ldd.out | cut -c4-); do
      case $p in "$d"/dist/lib/*) continue;; esac
      if [ -e "$d/dist/lib/${p##*/}" ]; then echo "$f: ${p##*/} resolves to $p"; fail=1; fi
    done
  done
  "$d/ffmpeg" -hide_banner -version | head -n1
  "$d/ffprobe" -version | head -n1
  "$d/ffmpeg" -hide_banner -encoders | grep -q h264_nvenc || { echo "$d: no h264_nvenc encoder" >&2; fail=1; }
done
rm -f /tmp/ldd.out
exit $fail
