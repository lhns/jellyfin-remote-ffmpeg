#!/bin/sh
# tests/run-unit.sh <jellyfin image>: runs the unit tests in that image, the environment the
# wrapper runs in. Sources come from `git archive HEAD`, or from a tar on stdin when stdin is
# not a terminal and TAR_STDIN=1.
set -eu
image=$1
cd "$(dirname "$0")/.."
if [ "${TAR_STDIN:-}" = 1 ]; then src=cat; else src="git archive HEAD"; fi
$src | docker run --rm -i --entrypoint sh "$image" -c '
set -eu
apt-get update -qq >/dev/null && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3 >/dev/null
mkdir /src && tar -x -C /src && cd /src
python3 -m unittest discover -s tests -p "test_*.py" -v'
