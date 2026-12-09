# 0006 — A bounded pre-flight on every call, and the local binary as fallback

- Status: Accepted
- Date: 2026-12-09, recorded 2026-12-09 (taken before this repo existed)

## Context

A worker can be absent (not configured, restarting, its node down) or half-dead (the
ControlMaster's TCP connection still open, nothing answering). Jellyfin treats a failed ffmpeg as
a failed playback, and its library scans run ffprobe constantly.

## Decision

- **Every call first runs `ffmpeg -version` on the worker** (`ssh -n`, under `timeout 3`). Any
  failure runs the local binary (`FFMPEG_SSH_LOCAL`) with the same arguments. No state is kept
  between calls: the next call tries the worker again.
- **`-n`**: the pre-flight must not read stdin, or it takes keys meant for the real call (Jellyfin's
  pause-key check, which then disables throttling).
- **`timeout`**: through a half-dead master, ssh's `ConnectTimeout` never applies.
- **An empty `FFMPEG_SSH_WORKER` means local**: the switch to turn remote ffmpeg off.

## Consequences

- Each call pays one extra round trip on a warm master; a half-dead master costs up to 3 s per
  call until the keepalives end it.
- The fallback runs Jellyfin's arguments unchanged. With hardware encoding configured in Jellyfin,
  those arguments fail on a host without that hardware: the fallback then keeps ffprobe and
  software paths working, not hardware transcodes.
- A worker that is reachable but lacks the configured `FFMPEG_SSH_REMOTE` also falls back,
  silently; the deployment must check that the worker carries its caller's ffmpeg
  ([0009](0009-one-worker-image-with-every-jellyfin-ffmpeg.md)).
