# 0004 — Playback output is shipped over the session, not through a shared transcode dir

- Status: Accepted
- Date: 2026-12-08, recorded 2026-12-09 (taken before this repo existed)

## Context

The usual remote-ffmpeg setup has the worker write HLS playlists and segments into a transcode
dir shared with Jellyfin. Jellyfin stats every file in that dir on each segment request. On a
network filesystem with coherent caches (CephFS, NFS without attribute-cache tuning), a stat of a
file another client still holds dirty waits for that client to flush, so the first segments of
every transcode stall.

## Decision

- **An HLS transcode writes on the worker's local disk**: the wrapper rewrites the playlist and
  `-hls_segment_filename` paths into a per-job dir under the ship dir (`FFMPEG_SSH_SHIPDIR`) and
  adds `-hls_flags temp_file`, so a final name means a complete file.
- **A shipper on the worker sends each finished file over the session's stdout** as a record
  (`FFSHIP F <size> <name>` and the bytes), the playlist after the segments it lists, then
  `FFSHIP X <status>`; it deletes each file once sent. ffmpeg's own stdout goes to stderr.
- Every other call (ffprobe, non-HLS outputs, subtitle extraction) is unchanged and still reads and
  writes Jellyfin's paths on the worker.

## Consequences

- The worker still needs Jellyfin's media and transcode paths, at the same paths, for inputs, its
  TMPDIR and non-HLS outputs.
- The ship dir must be per-worker scratch on local disk, sized for the segments in flight and the
  init cache; files normally leave it within the poll interval (100 ms).
- Segments appear in Jellyfin's dir one transfer later than ffmpeg finishes them.
- The record format is a private protocol between the wrapper's two halves, which always travel
  together ([0011](0011-worker-side-scripts-travel-with-each-call.md)).
