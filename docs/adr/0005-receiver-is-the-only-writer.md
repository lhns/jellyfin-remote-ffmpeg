# 0005 — The receiver is the only writer into Jellyfin's transcode dir

- Status: Accepted
- Date: 2026-12-08, recorded 2026-12-09 (taken before this repo existed)

## Context

Jellyfin stops a transcode by killing the process it started and then deletes or reuses the
playlist's files; a restarted transcode reuses the playlist name. Any write that lands after that
kill corrupts the next job's files.

## Decision

- **The process Jellyfin holds is a perl receiver** that forks ssh. It is the only writer of
  shipped files: each is written to `<playlist>.ship` and renamed into place, a name Jellyfin's
  listings ignore.
- **Its stop is the job's stop.** Jellyfin's `q` reaches the receiver (USR1) as well as ffmpeg;
  the receiver exits at once, which ends ssh, and the relay's TERM makes the shipper KILL ffmpeg
  rather than let it drain. The tail (last segments, final playlist) is never shipped.
- A `q` that arrives before the receiver handles USR1 still goes to ffmpeg, which ends the job the
  slow way.

## Consequences

- Nothing lands after Jellyfin's kill or `q`; Jellyfin can start the next job as soon as the PID
  is gone.
- A kill during a transfer can leave an empty `<playlist>.ship`; the next job with that name
  overwrites it and Jellyfin's cleanup removes it.
- Anything that wants to add files to the transcode dir for a shipping job (for example a
  placeholder) must do it in the receiver.
