# 0001 — Our own wrapper, not rffmpeg

- Status: Accepted
- Date: before 2026-12, recorded 2026-12-09 (taken before this repo existed)

## Context

Jellyfin runs ffmpeg as a child process and talks to it through arguments, stdin (`q`, and
`p`/`u` for throttling), stdout, stderr, the exit code and files in its transcode dir. To put
ffmpeg on a GPU host, something must stand in for that binary. rffmpeg is the established
stand-in: a Python script that runs ffmpeg on one of several hosts over SSH.

rffmpeg assumes the transcode dir is shared between Jellyfin and the worker (NFS in its docs),
picks hosts from a state database, marks a host bad after one failed check for the life of the
process, does not bound a check through a hung connection, does not kill a remote ffmpeg whose
client died, and declines to change ffmpeg arguments.

## Decision

- **A bash wrapper of our own**, installed as Jellyfin's ffmpeg and ffprobe, for one fixed worker
  per caller. It borrows rffmpeg's SSH options and its list of capability flags, nothing else.
- What it adds is recorded in its own ADRs: the transport ([0002](0002-ssh-controlmaster-transport.md)),
  the remote dying with its client ([0003](0003-remote-ffmpeg-dies-with-its-client.md)), output
  over the session ([0004](0004-playback-output-over-the-session.md), [0005](0005-receiver-is-the-only-writer.md)),
  the pre-flight ([0006](0006-bounded-preflight-and-local-fallback.md)) and the argument rewrites
  ([0007](0007-probe-size-rewrite-for-hls-only.md), [0008](0008-init-replay-cache.md)).

## Consequences

- No host selection, weighting or state database: one wrapper talks to one worker. Several workers
  would need a load balancer in front of SSH or new code here.
- Shared storage is not required for playback output, but inputs and other outputs still need the
  same paths on both sides ([0004](0004-playback-output-over-the-session.md)).
- The wrapper is ours to keep working with each Jellyfin and ffmpeg release; the tests
  (`tests/`) and the end-to-end run against the real Jellyfin images are what make that feasible.
