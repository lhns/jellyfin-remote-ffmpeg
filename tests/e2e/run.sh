#!/bin/bash
# tests/e2e/run.sh <jellyfin image> <wrapper image> <worker image>
# A real Jellyfin whose ffmpeg is the wrapper, a worker container, postgres, and an HLS client.
# Needs only the docker CLI: no host bind mounts, no published ports. Logs go to $OUT (default ./e2e-out).
# shellcheck disable=SC2016  # wexec and wait_worker scripts expand in the worker
set -uo pipefail
export MSYS_NO_PATHCONV=1
jf=$1 wrapper=$2 worker=$3
here=$(cd "$(dirname "$0")" && pwd)
OUT=${OUT:-$PWD/e2e-out}
PG=postgres:16@sha256:07abc3f43c9395b0bdbbab36bc25ddb0e8d83cd4fcafb5fb7d6abe14ff156dd8
PY=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
p=jrfe2e-$$ net=jrfe2e-$$
work=$(mktemp -d)
mkdir -p "$OUT"
failed=0

# shellcheck disable=SC2329  # the EXIT trap
cleanup() {
  docker rm -f -v "$p-jf" "$p-worker" "$p-pg" >/dev/null 2>&1
  docker volume rm "$p-media" "$p-transcodes" >/dev/null 2>&1
  docker network rm "$net" >/dev/null 2>&1
  docker rmi -f "$p-jf-img" "$p-worker-img" >/dev/null 2>&1
  rm -rf "$work"
}
trap cleanup EXIT
die() { echo "FATAL: $*" >&2; collect; exit 1; }
collect() {
  docker logs "$p-jf" >"$OUT/jellyfin.log" 2>&1
  docker logs "$p-worker" >"$OUT/worker.log" 2>&1
  docker cp "$p-jf:/config/log" "$OUT/jellyfin-log" >/dev/null 2>&1
}
pass() { echo "PASS  $1"; }
fail() { echo "FAIL  $1"; failed=1; }
# py <script> [args]: runs tests/e2e/<script> against Jellyfin.
py() { docker run --rm -i --network "$net" "$PY" python -I - "http://$p-jf:8096" "${@:2}" <"$here/$1"; }
# play <case name> <start> <steps>; the client's REQ lines go to $work/<case name>.txt
play() {
  py client.py "$2" "$3" >"$work/$1.txt" 2>"$work/$1.err"
  local rc=$?
  cat "$work/$1.txt" "$work/$1.err" >>"$OUT/client.log"
  return $rc
}
wexec() { docker exec "$p-worker" sh -c "$1"; }
# Waits up to 15 s for a worker shell condition.
wait_worker() {
  for _ in $(seq 1 30); do wexec "$1" >/dev/null 2>&1 && return 0; sleep 0.5; done
  return 1
}
shas() { grep -E "^REQ (init|seg[0-9]+) " "$1" | awk '{print $2, $5}'; }

# The ffmpeg directory the wrapper has to ask for: same rule as worker/collect.sh.
ver=$(docker run --rm --entrypoint sh "$jf" -c \
  "dpkg-query -W -f='\${db:Status-Abbrev} \${Version}\n' 'jellyfin-ffmpeg*' | awk '\$1 == \"ii\" { print \$2 }'")
[ -n "$ver" ] && [ "$(echo "$ver" | wc -l)" = 1 ] || die "cannot derive the jellyfin-ffmpeg version: '$ver'"
echo "== $jf  ffmpeg $ver"

docker network create "$net" >/dev/null || die network
docker volume create "$p-media" >/dev/null || die volumes
docker volume create "$p-transcodes" >/dev/null || die volumes

# Key pair, made by the worker image's ssh-keygen.
docker run --rm --entrypoint sh "$worker" -c 'ssh-keygen -q -t ed25519 -N "" -f /tmp/id && tar -c -C /tmp id id.pub' | tar -x -m -C "$work" || die keygen
mkdir "$work/w" "$work/j"
cp "$work/id.pub" "$work/w/authorized_keys"
cp "$work/id" "$work/j/id"
printf 'FROM %s\nCOPY authorized_keys /etc/ssh-authorized/authorized_keys\n' "$worker" >"$work/w/Dockerfile"
printf 'FROM %s\nCOPY --from=%s / /opt/ssh-ffmpeg/\nCOPY id /opt/ssh-ffmpeg-key/id\nRUN chmod 0400 /opt/ssh-ffmpeg-key/id\n' "$jf" "$wrapper" >"$work/j/Dockerfile"
tar -C "$work/w" -c . | docker build -q -t "$p-worker-img" - >/dev/null || die "worker image"
tar -C "$work/j" -c . | docker build -q -t "$p-jf-img" - >/dev/null || die "jellyfin image"

# Test movie, made by the Jellyfin image's own ffmpeg.
docker run --rm -v "$p-media:/media" --entrypoint sh "$jf" -c '
mkdir -p "/media/movies/Test (2020)" && cd "/media/movies/Test (2020)" &&
/usr/lib/jellyfin-ffmpeg/ffmpeg -loglevel error -y -f lavfi -i testsrc2=size=1280x720:rate=24:duration=120 \
  -f lavfi -i sine=frequency=440:duration=120 -c:v libx264 -preset ultrafast -b:v 4M -g 48 -keyint_min 48 \
  -sc_threshold 0 -pix_fmt yuv420p -c:a aac -b:a 128k -ac 2 "Test (2020).mkv"' || die "test movie"

docker run -d --name "$p-pg" --network "$net" -e POSTGRES_PASSWORD=e2e -e POSTGRES_USER=jf -e POSTGRES_DB=jellyfin "$PG" >/dev/null || die postgres
docker run -d --name "$p-worker" --network "$net" -v "$p-media:/media:ro" -v "$p-transcodes:/cache/transcodes" "$p-worker-img" >/dev/null || die worker
docker run -d --name "$p-jf" --network "$net" -v "$p-media:/media:ro" -v "$p-transcodes:/cache/transcodes" \
  -e JELLYFIN_FFMPEG=/opt/ssh-ffmpeg/bin/ffmpeg -e TMPDIR=/cache/transcodes/tmp \
  -e FFMPEG_SSH_WORKER="$p-worker:22" -e FFMPEG_SSH_REMOTE="/usr/lib/jellyfin-ffmpeg-$ver" \
  -e POSTGRES_HOST="$p-pg" -e POSTGRES_PORT=5432 -e POSTGRES_DB=jellyfin -e POSTGRES_USER=jf -e POSTGRES_PASSWORD=e2e \
  "$p-jf-img" >/dev/null || die jellyfin

# The wrapper silently falls back to the local ffmpeg while sshd is down, so wait for it.
for _ in $(seq 1 60); do grep -q 'Server listening' <<<"$(docker logs "$p-worker" 2>&1)" && break; sleep 1; done
for _ in $(seq 1 60); do docker exec "$p-pg" pg_isready -U jf >/dev/null 2>&1 && break; sleep 1; done
py setup.py || die "jellyfin setup"

# a. start at 0, then nothing is left on the worker
if play a 0 i,s0,s1,s2; then pass "a: start at 0: init + segments 0..2 are 200"; else fail "a: start at 0 (see $OUT/client.log)"; fi
if wait_worker 'for p in /proc/[0-9]*; do [ "$(cat $p/comm 2>/dev/null)" = ffmpeg ] && exit 1; done; exit 0'; then
  pass "a: no ffmpeg left on the worker"; else fail "a: ffmpeg still running on the worker 15 s after stop"; fi
if wait_worker '[ "$(ls -A /var/cache/ffmpeg-ship)" = init ]'; then
  pass "a: shipdir holds only init/"; else fail "a: shipdir not clean: $(wexec 'ls -A /var/cache/ffmpeg-ship' | tr '\n' ' ')"; fi

# b. the transcode went through the worker's shipper
if grep -Eq '^[0-9a-f]{64}\.[23]$' <<<"$(wexec 'ls /var/cache/ffmpeg-ship/init/v2')"; then
  pass "b: init cache entry on the worker"; else fail "b: no init cache entry on the worker: $(wexec 'ls -A /var/cache/ffmpeg-ship/init/v2' 2>&1 | tr '\n' ' ')"; fi

# c. second start: init cache hit, identical bytes
if play c 0 i,s0,s1; then
  if [ "$(shas "$work/c.txt")" = "$(shas "$work/a.txt" | grep -E '^(init|seg0|seg1) ')" ]; then
    pass "c: second start serves identical init + segments 0,1"
  else
    fail "c: bytes differ from case a"; diff <(shas "$work/a.txt") <(shas "$work/c.txt")
  fi
else fail "c: second start (see $OUT/client.log)"; fi

# c2. a hit compares ffmpeg's own copies of the replayed segments, held until their successors exist:
# the client reads past them (segments 3 and 4 are ffmpeg's own), so the compares are done, and the
# entry must survive them (a deterministic encoder, README.md "Init cache")
if play c2 0 i,s0,s1,s2,s3,s4; then
  if [ "$(shas "$work/c2.txt" | grep -E '^(init|seg0|seg1|seg2) ')" = "$(shas "$work/a.txt")" ]; then
    pass "c2: replayed segments equal case a's"; else fail "c2: bytes differ from case a"; fi
else fail "c2: start at 0 (see $OUT/client.log)"; fi
if wait_worker '[ "$(ls -A /var/cache/ffmpeg-ship)" = init ]' &&
  grep -Eq '^[0-9a-f]{64}\.[23]$' <<<"$(wexec 'ls /var/cache/ffmpeg-ship/init/v2')"; then
  pass "c2: the compares kept the init cache entry"
else fail "c2: init cache entry evicted: $(wexec 'ls -A /var/cache/ffmpeg-ship/init/v2' 2>&1 | tr '\n' ' ')"; fi

# d. seek to 60 s
if play d 60 i,sN+0,sN+1; then pass "d: start at 60 s: init + two segments are 200"; else fail "d: start at 60 s (see $OUT/client.log)"; fi

# e. worker gone: CPU fallback
docker stop "$p-worker" >/dev/null
if play e 0 i,s0; then pass "e: worker stopped: local fallback serves init + segment 0"; else fail "e: local fallback (see $OUT/client.log)"; fi

[ $failed = 0 ] || collect
exit $failed
