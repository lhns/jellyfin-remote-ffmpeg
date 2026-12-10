#!/bin/bash
# tests/smoke.sh <wrapper image> <worker image>
set -euo pipefail
wrapper=$1 worker=$2
here=$(cd "$(dirname "$0")" && pwd)

# The worker build itself runs every ffmpeg dir and checks their libraries (worker/setup.sh).
echo "== worker: $worker"
docker run --rm --entrypoint sh "$worker" -c '
set -eu
mkdir -p /run/sshd /run/sshd-keys
ssh-keygen -q -t ed25519 -N "" -f /run/sshd-keys/ssh_host_ed25519_key
/usr/sbin/sshd -t && echo "sshd -t ok"
test -d /var/cache/ffmpeg-ship
'

# The entrypoint as deployed: sshd listens at once as PID 1, the CUDA pre-warm runs in the
# background. $2 replaces the pre-warm (a slow stub proves sshd does not wait for it).
# entry <name> <extra Dockerfile line> <log line expected>
entry() {
  local t=jrf-smoke-entry-$1 c logs
  printf 'FROM %s\nRUN mkdir -p /etc/ssh-authorized && : >/etc/ssh-authorized/authorized_keys\n%s\n' \
    "$worker" "$2" | docker build -q -t "$t" - >/dev/null
  c=$(docker run -d "$t")
  for _ in $(seq 1 10); do
    logs=$(docker logs "$c" 2>&1)
    grep -q 'Server listening' <<<"$logs" && grep -qx "$3" <<<"$logs" && break
    sleep 0.5
  done
  echo "$logs"
  grep -q 'Server listening' <<<"$logs" || { echo "sshd not listening within 5 s"; exit 1; }
  grep -qx "$3" <<<"$logs" || { echo "no pre-warm line: $3"; exit 1; }
  [ "$(docker exec "$c" cat /proc/1/comm)" = sshd ] || { echo "PID 1 is not sshd"; exit 1; }
  docker rm -f "$c" >/dev/null
  docker rmi -f "$t" >/dev/null
}
echo "== worker entrypoint, no GPU"
entry nogpu '' 'prewarm: skipped, no NVIDIA device'
echo "== worker entrypoint, a pre-warm that takes 60 s"
entry slow "RUN printf '#!/bin/sh\\necho prewarm: slow stub\\nsleep 60\\n' >/usr/local/lib/jellyfin-remote-ffmpeg/prewarm.sh" \
  'prewarm: slow stub'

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
[ "${BASH_VERSINFO[0]}" -ge 5 ]
perl -v >/dev/null
timeout --version | head -n1
'
  docker rmi -f "$tag" >/dev/null
done < <(sh "$here/sources.sh")
echo "smoke: PASS"
