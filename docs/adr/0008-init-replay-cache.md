# 0008 — The worker replays a cached fMP4 start

- Status: Accepted
- Date: 2026-12-08, amended 2026-12-09, recorded 2026-12-09 (taken before this repo existed)

## Context

An fMP4 HLS client asks for the init file first. Jellyfin answers with a transcode from position 0
and serves the init only once segment 1 exists, even when the client then seeks elsewhere, and it
serves segment N only once N+1 exists. Every start, resume and seek therefore waits for a cold
ffmpeg to encode two to three segments from the start of the file.

## Decision

- **The worker keeps the init and segments 0, 1 and, where known whole, 2** of position-0 fMP4
  jobs, in `<ship dir>/init/v2/<key>.<depth>`.
- **The key** is the job's command line (the ffmpeg path included) with its output paths and
  playlist name taken out, plus size, mtime, inode and ctime of every input and of the ffmpeg
  file, plus the boot id. A different input, ffmpeg or argument (bitrate, audio, subtitles) is a
  different entry; a `-ss` job never uses the cache.
- **A hit ships the cached files first, then runs ffmpeg with unchanged arguments** and drops
  ffmpeg's own copies of those files. It never answers from the cache alone: a request for a
  segment arriving with the init would find no job.
- **Only whole segments are stored.** A segment is whole once its successor exists, or, when the
  job stops, if ffprobe finds it at least `-hls_time` long and keyframes were forced at every
  `-hls_time` or every `-g` frames (then also a multiple of `-g` frames). Video copy and other
  keyframe settings only use the successor rule.
- **A hit is checked against ffmpeg's own output**: a copy known whole that differs from the
  entry's removes the entry for good.
- **Bounded**: entries over 200 MB are not kept; past 2 GiB the least recently used go. The stop
  path's checks get 1 s each and fail closed, inside the relay's 5 s
  ([0003](0003-remote-ffmpeg-dies-with-its-client.md)).

## Consequences

- The cache assumes two position-0 runs with the same arguments give interchangeable segments.
  The content check catches an encoder that does not, at the cost of that entry.
- Entries are local to one worker and its ship dir; they do not survive a restart of the worker
  (by design of the key's boot id, and because the ship dir is scratch).
- One worker shared by several Jellyfin versions is safe: each version's ffmpeg has its own path
  and file, and both are in the key.
