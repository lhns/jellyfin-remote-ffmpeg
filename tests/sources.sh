#!/bin/sh
# Prints the source Jellyfin image refs of worker/Containerfile, one per line.
sed -n 's/^ARG JELLYFIN_[A-Za-z0-9_]*=//p' "$(dirname "$0")/../worker/Containerfile"
