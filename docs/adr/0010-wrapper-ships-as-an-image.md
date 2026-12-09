# 0010 — The wrapper ships as an image, with its own ssh

- Status: Accepted
- Date: 2026-12-09, amended 2026-12-09

## Context

The wrapper must appear inside the Jellyfin container as an executable `ffmpeg` and `ffprobe`,
next to an ssh client, without changing the Jellyfin image. Jellyfin images ship no ssh. A
ConfigMap cannot hold symlinks, and an ssh taken from another image's volume runs on the Jellyfin
image's loader, which only works while both share a glibc.

## Decision

- **One image, `jellyfin-remote-ffmpeg`, `FROM scratch`**, meant to be mounted read-only (a
  Kubernetes image volume) at `/opt/ssh-ffmpeg`: `bin/ffmpeg` (the wrapper), `bin/ffprobe` (a
  symlink to it), `bin/ssh` (a launcher), `libexec/ssh` and `lib/` (Debian's OpenSSH client and
  its libraries, loader included).
- **The launcher runs ssh on the bundled loader**, relative to its own path, so ssh does not
  depend on the Jellyfin image's glibc.
- The mount path is a default, not a requirement: `JELLYFIN_FFMPEG` points at `bin/ffmpeg`, and
  `FFMPEG_SSH_BIN` at `bin/ssh` if mounted elsewhere.
- **Same version as the worker image**: both are built and tagged from one commit.

## Consequences

- On the Jellyfin side the wrapper still needs bash (5.0 or later, for `$EPOCHREALTIME`), perl and
  coreutils from the Jellyfin image; the smoke test checks them in every listed Jellyfin image.
- An ssh security fix needs a release of this repo; Renovate bumps the Debian base.
- The launcher must be called by absolute path (`${0%/bin/*}` finds the mount).
