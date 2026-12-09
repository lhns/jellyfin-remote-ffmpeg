#!/bin/bash
# tests/smoke.sh <wrapper image> <worker image>
set -euo pipefail
wrapper=$1 worker=$2
here=$(cd "$(dirname "$0")" && pwd)

echo "== worker: $worker"
docker run --rm --entrypoint sh "$worker" -c '
set -eu
[ ! -e /usr/lib/jellyfin-ffmpeg ] || { echo "/usr/lib/jellyfin-ffmpeg exists"; exit 1; }
n=0
for d in /usr/lib/jellyfin-ffmpeg-*/; do
  d=${d%/}; n=$((n + 1))
  test -x "$d/ffmpeg" && test -x "$d/ffprobe"
  "$d/ffmpeg" -hide_banner -version | head -n1
  "$d/ffprobe" -version | head -n1
done
[ "$n" -ge 1 ] || { echo "no ffmpeg dirs"; exit 1; }
mkdir -p /run/sshd /run/sshd-keys
ssh-keygen -q -t ed25519 -N "" -f /run/sshd-keys/ssh_host_ed25519_key
/usr/sbin/sshd -t && echo "sshd -t ok"
test -d /var/cache/ffmpeg-ship
'

while read -r jf; do
  echo "== wrapper on $jf"
  tag=jrf-smoke:$(printf %s "$jf" | sha256sum | cut -c1-12)
  printf 'FROM %s\nCOPY --from=%s / /opt/ssh-ffmpeg/\n' "$jf" "$wrapper" | docker build -q -t "$tag" - >/dev/null
  docker run --rm --entrypoint bash "$tag" -c '
set -eu
b=/opt/ssh-ffmpeg/bin
test -x $b/ffmpeg && test -x $b/ffprobe && test -x $b/ssh
test -L $b/ffprobe
$b/ssh -V
FFMPEG_SSH_WORKER= $b/ffmpeg -version | head -n1
FFMPEG_SSH_WORKER= $b/ffprobe -version | head -n1
[ "${BASH_VERSINFO[0]}" -gt 4 ] || { [ "${BASH_VERSINFO[0]}" = 4 ] && [ "${BASH_VERSINFO[1]}" -ge 3 ]; }
perl -v >/dev/null
timeout --version | head -n1
'
  docker rmi -f "$tag" >/dev/null
done < <(sh "$here/sources.sh")
echo "smoke: PASS"
