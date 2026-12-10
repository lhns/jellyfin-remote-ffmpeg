# 0006 — A bounded pre-flight on every call, and the local binary as fallback

- Status: Accepted
- Date: 2026-12-09, amended 2026-12-09, 2026-12-10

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
- **Amended 2026-12-09: a hardware call never falls back.** After a failed pre-flight, an ffmpeg
  call with a hardware option, codec or filter exits 1 with one stderr line; only software calls
  run locally. The detection is a denylist (README.md, "Remote ffmpeg").
- **Amended 2026-12-10: an attachment extraction (`-dump_attachment`) runs locally, without a
  pre-flight**: it writes into Jellyfin's attachment folder. Jellyfin's bulk form, by its exact
  argv, is answered with exit 0 when a local ffprobe finds no attachment stream (README.md, "Font
  extraction").

## Consequences

- Each call pays one extra round trip on a warm master; a half-dead master costs up to 3 s per
  call until the keepalives end it.
- The fallback runs Jellyfin's arguments unchanged, so it keeps ffprobe and software paths
  working; a hardware transcode fails at once and visibly instead of late on the CPU host.
- A worker that is reachable but lacks the configured `FFMPEG_SSH_REMOTE` counts as unreachable:
  its hardware transcodes fail loudly, its software calls fall back. The deployment must still
  check that the worker carries its caller's ffmpeg
  ([0009](0009-one-worker-image-with-every-jellyfin-ffmpeg.md)).
- A hardware codec or filter missing from the denylist would still fall back; a file name is
  never matched (inputs and the output are skipped).
