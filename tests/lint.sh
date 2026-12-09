#!/bin/bash
# tests/lint.sh: shellcheck on every script and on the relay and shipper inside the wrapper (plus
# dash -n: they run on the worker's dash), perl -c on the receiver, a Python parse.
# Needs shellcheck, dash, perl, python3.
set -euo pipefail
cd "$(dirname "$0")/.."
shellcheck wrapper/ffmpeg-wrapper wrapper/ssh-launcher worker/*.sh worker/ffmpeg-shim tests/*.sh tests/e2e/run.sh \
  tests/fakes/ffprobe
python3 -c 'import ast, sys; [ast.parse(open(f).read(), f) for f in sys.argv[1:]]' tests/fakes/ffmpeg tests/*.py tests/e2e/*.py
t=$(mktemp -d)
trap 'rm -rf "$t"' EXIT
# The wrapper's own assignments, evaluated alone: a changed delimiter leaves a file empty.
part() { bash -c 'eval "$(sed -n "$1" wrapper/ffmpeg-wrapper)"; printf %s "${!2}"' sh "$1" "$2" >"$t/$3"; [ -s "$t/$3" ]; }
part "/^relay='/,/^wait \$p'\$/p" relay relay.sh
part "/^IFS= read -r -d '' shipper <<'EOF'\$/,/^EOF\$/p" shipper shipper.sh
part "/^IFS= read -r -d '' receiver <<'EOF'\$/,/^EOF\$/p" receiver receiver.pl
# SC2015: the relay's mkfifo fallback is meant.
shellcheck -s sh -e SC2015 "$t/relay.sh"
shellcheck -s sh "$t/shipper.sh"
dash -n "$t/relay.sh"
dash -n "$t/shipper.sh"
perl -c "$t/receiver.pl"
echo "lint: PASS"
