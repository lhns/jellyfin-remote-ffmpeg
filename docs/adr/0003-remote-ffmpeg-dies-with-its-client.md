# 0003 — The remote ffmpeg dies with its client

- Status: Accepted
- Date: 2026-12-05, recorded 2026-12-09 (taken before this repo existed)

## Context

Without a pty, sshd kills nothing when a session drops, and ffmpeg ignores both stdin EOF and
SIGPIPE. A killed wrapper, ssh or Jellyfin pod therefore leaves the remote ffmpeg running and
writing. Jellyfin also closes ffmpeg's stdin early in some calls, so EOF alone cannot mean "the
client is gone".

## Decision

- **A relay on the worker** runs ffmpeg with stdin from a FIFO it feeds from the session. When the
  session's stdin ends, it TERMs the session's process group, then KILLs it 5 s later.
- **The wrapper holds ssh's stdin open exactly as long as it lives** (`feed`), so the relay sees
  EOF only when the client dies, never when a caller closes stdin early or never had one.
- Keys (`q`, `p`, `u`) pass through the relay unbuffered.

## Consequences

- Nothing may feed media to ffmpeg on stdin: a stdin closed early by the caller no longer reaches
  ffmpeg. Jellyfin does not (its stdin users pass `-nostdin`).
- The 5 s between TERM and KILL is the budget for any work on the worker after a stop (the
  shipper's stop path, [0008](0008-init-replay-cache.md)); shortening it skips that work.
- A client lost without a TCP close is noticed only by the keepalives ([0002](0002-ssh-controlmaster-transport.md)).
