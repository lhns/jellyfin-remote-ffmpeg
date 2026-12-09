# 0009 — One worker image carries every needed Jellyfin ffmpeg, copied from the Jellyfin images

- Status: Accepted
- Date: 2026-12-09

## Context

ffmpeg on the worker is handed the caller's arguments, so it must be the exact jellyfin-ffmpeg
build of the calling Jellyfin: its filters, encoders and option names change between releases.
Building the worker FROM each Jellyfin image gives one worker image per Jellyfin. Building
ffmpeg ourselves (for example with Nix) would not match Jellyfin's build, and its CUDA filters
need NVIDIA's unfree toolkit.

jellyfin-ffmpeg installs to `/usr/lib/jellyfin-ffmpeg` with an absolute `DT_RPATH` of
`/usr/lib/jellyfin-ffmpeg/lib`, and different versions ship different libraries under the same
sonames.

## Decision

- **One worker image** (`jellyfin-remote-ffmpeg-worker`): Debian slim, sshd, and one dir per
  jellyfin-ffmpeg version, `/usr/lib/jellyfin-ffmpeg-<package version>/`, side by side. A caller
  selects its dir with `FFMPEG_SSH_REMOTE`.
- **The binaries are copied verbatim from the Jellyfin images** listed in `worker/Containerfile`
  (one `ARG` per image, Renovate-pinned by digest) into `<dir>/dist/`. The dir name comes from the
  image's dpkg version at build time, so two images with the same jellyfin-ffmpeg share a dir, and
  a mismatch between them fails the build.
- **`<dir>/ffmpeg` and `ffprobe` are a shim** that runs `dist/` with `LD_LIBRARY_PATH=dist/lib`.
  `/usr/lib/jellyfin-ffmpeg` must never exist in the image: `DT_RPATH` is searched before
  `LD_LIBRARY_PATH`, so it would feed one version's libraries to the others. The build checks this
  and resolves every library of every version with `ldd`.
- **System libraries** are the union of the copied packages' `Depends`, installed with
  `apt-get satisfy` on the same Debian release as the Jellyfin images, plus the source images'
  font packages: libass falls back to them for text subtitles without attachments.
- **The image records its sources**: `/usr/share/jellyfin-remote-ffmpeg/sources/` in the image and,
  on released images, the label `io.github.lhns.jellyfin-remote-ffmpeg.sources`
  (`<source image digest>=<dir>;…`), so a deployment can check that its worker carries its
  Jellyfin's ffmpeg without pulling the image.

## Consequences

- A new Jellyfin release needs a worker release before its callers can move. A worker release
  drops the ffmpeg of any image no longer listed, so a deployment moves its Jellyfins and the
  worker in one change, or this repo keeps the old image listed until it has.
- Binaries stay byte-identical to the Jellyfin image's (checked by sha256 at build), but they no
  longer run from their compiled-in prefix: data paths under `/usr/lib/jellyfin-ffmpeg/share` and
  `lib/dri` are missing, which affects VA-API and QSV, not NVENC/CUDA.
- If a future Jellyfin image moves to another Debian release than the others, the shared system
  libraries may not satisfy both; the `ldd` check fails the build rather than the transcode.
- The image redistributes jellyfin-ffmpeg (GPL-3.0) binaries; its source is jellyfin-ffmpeg's at
  the copied version.
