# Changelog

A release `vX.Y.Z` takes its notes from the `## [X.Y.Z]` section here; rename `Unreleased`
when tagging.

## [Unreleased]

- First release as its own repo: the wrapper image (wrapper, ffprobe, ssh launcher, OpenSSH
  client) and the worker image (sshd, jellyfin-ffmpeg 7.1.4-3 and 8.1.3-1 from Jellyfin
  10.11.11 (`jellyfin.pgsql` fork) and 12.4).
- The ssh launcher runs ssh on its own loader instead of the Jellyfin image's.
- Removed the init cache's cleanup of its first on-disk layout.
- `FFMPEG_SSH_KEY` defaults to `/opt/ssh-ffmpeg-key/id`, outside the wrapper image's mount.
