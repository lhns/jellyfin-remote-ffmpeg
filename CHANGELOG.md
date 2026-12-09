# Changelog

A release `vX.Y.Z` takes its notes from the `## [X.Y.Z]` section here; rename `Unreleased`
when tagging.

## [Unreleased]

- First release as its own repo: the wrapper image (wrapper, ffprobe, ssh launcher, OpenSSH
  client) and the worker image (sshd, jellyfin-ffmpeg 7.1.4-3 and 8.1.3-1 from Jellyfin
  10.11.11 (`jellyfin.pgsql` fork) and 12.4).
- The ssh launcher runs ssh on its own loader instead of the Jellyfin image's.
- Removed the init cache's cleanup of its first on-disk layout.
- N+1 links: once segment N is in place, N+1 is a dangling link so Jellyfin serves N at once.
  Always on; there is no `FFMPEG_SSH_ANNOUNCE`.
- Prefetch twin for seeking jobs (ADR 0013), identical to the version merged upstream.
- `FFMPEG_SSH_KEY` defaults to `/opt/ssh-ffmpeg-key/id`, outside the wrapper image's mount.
- The Jellyfin image needs bash 5.0 or later, not 4.3: the wrapper uses `$EPOCHREALTIME`.
- The worker image installs every source's full `Depends`: joining them fused the last
  dependency of one source with the first of the next.
- With the worker unreachable or lacking `FFMPEG_SSH_REMOTE`, hardware ffmpeg calls fail at once
  instead of running locally; software calls still fall back (ADR 0006).
- The shipper ignores SIGPIPE throughout: a stop that broke the session's stdout and stderr no
  longer kills it before its cleanup and the init cache's settle.
