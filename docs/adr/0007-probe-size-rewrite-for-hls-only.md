# 0007 — Smaller probe size, for HLS playback transcodes only

- Status: Accepted
- Date: 2026-12-08, recorded 2026-12-09 (taken before this repo existed)

## Context

Jellyfin passes large `-analyzeduration` and `-probesize` values, so ffmpeg reads until every
stream, including each PGS subtitle track, has shown a packet. On large files that delays the
first segment by many seconds. Library probing relies on the same values: subtitle canvas sizes
come from them.

## Decision

- **An ffmpeg call that writes HLS** (`-f hls`, or an `.m3u8` that is not an input) gets
  `-analyzeduration 5M -probesize 50M`, on the remote and the local path alike.
- ffprobe and every other ffmpeg call pass through unchanged.

## Consequences

- The wrapper edits Jellyfin's arguments, so a Jellyfin release that changes how it names or
  passes those options needs a matching change here; the tests pin which calls are rewritten.
- A playback whose streams only show up after 50 MB would start without them; PGS burn-in and
  audio transcodes were unaffected in the cases measured (README.md, "Measured").
