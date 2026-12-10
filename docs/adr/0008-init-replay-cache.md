# 0008 — The worker replays a cached fMP4 start

- Status: Accepted
- Date: 2026-12-08, amended 2026-12-09 (mechanism moved to the README), 2026-12-10

## Context

An fMP4 HLS client asks for the init file first. Jellyfin answers with a transcode from position 0
and serves the init only once segment 1 exists, even when the client then seeks elsewhere, and it
serves segment N only once N+1 exists. Every start, resume and seek therefore waits for a cold
ffmpeg to encode two to three segments from the start of the file.

## Decision

How it works, its key and its bounds: [README.md, "Init cache"](../../README.md#init-cache).

- **The worker keeps the start of position-0 fMP4 jobs** (init, segments 0, 1 and, where known
  whole, 2) and replays it to the next identical start: the start is what every resume waits for.
- **The key covers everything that changes the output**: the command line, the identity of the
  inputs and of the ffmpeg file, and the boot. A seeking job never uses the cache.
- **A hit still runs ffmpeg with unchanged arguments** and drops its copies of the replayed files:
  a request for a later segment arriving with the init must find a job.
- **Only whole segments are stored, and a hit is checked against ffmpeg's own output**: a replayed
  file must never differ from what ffmpeg would have served.
- **Bounded in size and in time**: the stop path's checks must fit inside the relay's 5 s
  ([0003](0003-remote-ffmpeg-dies-with-its-client.md)).
- **Amended 2026-12-10: an entry may hold only segment 0, and a later job of the same key deepens
  it**, never the reverse: a resume stops its position-0 job before segment 1 is whole.
- **Amended 2026-12-10: a hit starts ffmpeg first and ships the replay meanwhile, and compares
  every replayed segment** with ffmpeg's own copy, held until its successor exists; a mismatch
  evicts the entry. The compare assumes a deterministic encoder: with one that is not, every hit
  evicts, so the cache is off, not wrong.

## Consequences

- The cache assumes two position-0 runs with the same arguments give interchangeable segments.
  The content check catches an encoder that does not, at the cost of that entry.
- Entries are local to one worker and its ship dir; they do not survive a restart of the worker
  (by design of the key's boot id, and because the ship dir is scratch).
- One worker shared by several Jellyfin versions is safe: each version's ffmpeg has its own path
  and file, and both are in the key.
