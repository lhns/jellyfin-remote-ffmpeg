# Changelog

A release `vX.Y.Z` takes its notes from the `## [X.Y.Z]` section here; rename `Unreleased`
when tagging.

## [Unreleased]

## [0.1.4]

- On an init cache hit ffmpeg starts first and the entry's files ship meanwhile, so ffmpeg's
  start no longer waits for the replay (about 12 MB for 4K).
- A hit compares every replayed segment with ffmpeg's own copy, once its successor exists; before,
  only the init was checked in practice. A mismatch evicts the entry. An encoder that is not
  deterministic would evict on every hit: the cache is off, not wrong (README.md, "Init cache").

## [0.1.3]

- Resumes fill the init cache: an entry may hold the init and segment 0 alone, what a resume's
  position-0 job leaves before Jellyfin stops it, and later jobs of the same start deepen it
  (README.md, "Init cache").

## [0.1.2]

- Attachment extraction (`-dump_attachment`) runs on the local ffmpeg: on the worker the fonts
  were written to the ssh user's home and Jellyfin never got them, and 12.4's per-attachment
  extraction failed. Jellyfin's extraction before every burn-in start and seek is answered in
  about 0.3 s instead of 1.4–2.1 s when the file has no attachment stream (README.md, "Font
  extraction").

## [0.1.1]

- The worker pre-warms its CUDA kernels in the background after sshd starts, so the first
  transcode after a worker restart no longer waits about 20 s for the driver's JIT compile.
  A persistent volume at `/root/.nv` also keeps the cache across restarts (README.md, "Worker").
- Jellyfin's startup capability probes (`-hwaccel_flags`, VA-API and Vulkan device checks) run
  locally when the worker is unreachable instead of being refused, which made Jellyfin turn
  those features off until its next restart. Real hardware transcodes stay refused.
- Renovate tracks the postgres and python images of the end-to-end test.

## [0.1.0]

First release. Two images, built and tagged together:

- **`jellyfin-remote-ffmpeg`** (the wrapper, `FROM scratch`): the ffmpeg/ffprobe wrapper, an ssh
  launcher and an OpenSSH client with its own loader and libraries, for a read-only mount
  (a Kubernetes image volume) at `/opt/ssh-ffmpeg` in the Jellyfin container.
- **`jellyfin-remote-ffmpeg-worker`**: sshd and the jellyfin-ffmpeg builds of Jellyfin 12.4
  (`/usr/lib/jellyfin-ffmpeg-8.1.3-1-trixie`) and Jellyfin 10.11.11, `jellyfin.pgsql` fork
  (`/usr/lib/jellyfin-ffmpeg-7.1.4-3-trixie`), copied byte for byte from those images.

What the wrapper does (README.md):

- Runs every ffmpeg and ffprobe call on the worker over one SSH ControlMaster per pod, after a
  bounded pre-flight; the remote ffmpeg dies with its client.
- Ships HLS playback output over the session instead of a shared transcode dir; the receiver is
  the only writer there, and Jellyfin's `q` stops a job at once.
- N+1 links: segment N is served as soon as it is in place.
- An init cache on the worker replays the start of position-0 fMP4 jobs.
- A prefetch twin reads ahead for seeking jobs.
- Playback transcodes probe less (`-analyzeduration 5M -probesize 50M`).
- Fallback: with no worker reachable, or the worker lacking `FFMPEG_SSH_REMOTE`, software calls
  run on the local ffmpeg and hardware calls fail at once. An empty `FFMPEG_SSH_WORKER` runs
  everything locally.

Requirements:

- In the Jellyfin image: bash 5.0 or later, perl and coreutils.
- A runtime that can mount one image into another container (Kubernetes `ImageVolume`).
- `FFMPEG_SSH_REMOTE` set to the worker's ffmpeg dir for that Jellyfin, and the key at
  `FFMPEG_SSH_KEY` (default `/opt/ssh-ffmpeg-key/id`).
