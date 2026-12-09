# 0012 — Segment N+1 is announced with a dangling link, always

- Status: Accepted
- Date: 2026-12-09

## Context

Jellyfin serves HLS segment N only once a file named N+1 exists in its transcode dir, because
with a shared dir a file can be incomplete; it checks existence only. With shipped output a final
name already means a complete file ([0004](0004-playback-output-over-the-session.md)), so waiting
for N+1 costs one segment's encode on every start and seek for nothing. The receiver is the only
writer into that dir ([0005](0005-receiver-is-the-only-writer.md)), so it is the one place that can
announce N+1.

## Decision

- **Once N is in place, the receiver makes N+1 a symlink** to
  `/dev/null/ffmpeg-wrapper-<pid>-<time>`, a path that cannot exist. ffmpeg's real N+1 is renamed
  over it; `symlink` never replaces an existing file.
- **A dangling link, not an empty file**: `File.Exists` is true for it, so Jellyfin serves N, while
  a request for N+1 itself, should the link outlive its job, is a 404 rather than a 200 with an
  empty segment, which a player would take as data.
- **Only links to the job's own target are removed**: by the receiver on every exit it sees, by the
  wrapper's stdin feeder after the receiver was SIGKILLed, and by the next job with that playlist
  name for a SIGKILLed job's link. A file, or another job's or a foreign link, is never touched.
- **Always on**, no switch: it changes no ffmpeg argument and no file content, only when Jellyfin
  answers; an off path would be a second, untested behaviour to keep.

## Consequences

- Every shipping job's segments are served as soon as they arrive.
- While a stale link exists (at most until the feeder or the next job removes it), a request for
  that segment is a 404 instead of a restart of the transcode there.
- The behaviour depends on Jellyfin checking only existence before serving; a Jellyfin that reads
  or sizes N+1 first would need this revisited. The end-to-end test runs against every listed
  Jellyfin.
