# 0011 — The worker-side scripts travel with each call

- Status: Accepted
- Date: 2026-12-08, recorded 2026-12-09 (taken before this repo existed)

## Context

The relay ([0003](0003-remote-ffmpeg-dies-with-its-client.md)) and the shipper
([0004](0004-playback-output-over-the-session.md), [0008](0008-init-replay-cache.md)) run on the
worker, but they speak a private protocol with the wrapper and the receiver. Installed in the
worker image, they could differ from the wrapper calling them whenever the two images are not
upgraded together.

## Decision

- **The relay and the shipper live inside the wrapper** as here-documents and are sent with every
  call (`sh -c '<script>' …`). The worker image carries only sshd, the tools those scripts use
  (POSIX sh, coreutils, awk, cmp) and the ffmpeg dirs.
- The wrapper stays one file, so a change to the protocol is one diff and one test suite.

## Consequences

- Wrapper and worker images can be upgraded independently, as long as the worker has the tools;
  only the ffmpeg dirs couple a worker to its callers ([0009](0009-one-worker-image-with-every-jellyfin-ffmpeg.md)).
- Every call carries a few KB of script and is quoted in-process to keep that cheap
  ([0002](0002-ssh-controlmaster-transport.md)).
- The worker-side scripts must stay POSIX sh: the worker's `/bin/sh` is dash.
