# Design

What this repo builds, how it is versioned, tested and released, and how a deployment uses it.
The mechanisms are in the [README](../README.md); the decisions and their reasons in
[docs/adr](adr/README.md). This document points there rather than repeating them.

## Layout

```
wrapper/
  ffmpeg-wrapper      the wrapper; relay, shipper and receiver are here-documents inside it (ADR 0011)
  ssh-launcher        runs the bundled ssh on the bundled loader (ADR 0010)
  Containerfile       the wrapper image
worker/
  Containerfile       the worker image: one ARG and one stage per source Jellyfin image (ADR 0009)
  collect.sh          runs in each source image: copies its jellyfin-ffmpeg, records the source
  ffmpeg-shim         <dir>/ffmpeg and <dir>/ffprobe: run dist/ with this version's libraries
  setup.sh            final stage: system libraries, sshd, the build-time checks
  sshd_config         /etc/ssh/sshd_config.d/worker.conf
  entrypoint.sh       host key per start, authorized_keys, sshd
tests/
  test_args.py             unit tests: argument rewrites, pre-flight and fallback, stdout routing
  test_shipping.py         unit tests: segment shipping and its stops
  test_init_cache.py       unit tests: the init cache
  test_links.py            unit tests: N+1 links
  test_twin.py             unit tests: the prefetch twin
  helpers.py               the shipping tests' fixtures and stubs
  fakes/                   fake ffmpeg and ffprobe for the remote side
  run-unit.sh              runs the unit tests inside a given Jellyfin image
  lint.sh                  shellcheck, dash -n and perl -c, also on the wrapper's embedded scripts
  sources.sh               the source Jellyfin images, from worker/Containerfile
  smoke.sh                 checks of both built images
  e2e/                     real Jellyfin + wrapper image + worker image, playback over the API
.github/workflows/   ci.yml, release.yml
renovate.json
docs/design.md, docs/adr/
```

The wrapper stays one file on purpose: the relay and shipper speak a private protocol with it
(ADR 0011), and changes made to it elsewhere port as one patch ("Porting" below).

## Images and versions

- **Two images, one version.** `ghcr.io/lhns/jellyfin-remote-ffmpeg` (wrapper, ADR 0010) and
  `ghcr.io/lhns/jellyfin-remote-ffmpeg-worker` (ADR 0009) are built from the same commit and get
  the same tags: `X.Y.Z` for a release tag `vX.Y.Z`, `sha-<short>` for every push to `main`. No
  `latest`: consumers pin a digest.
- **Semantic versions** describe the interface a deployment sees: a new or dropped ffmpeg dir, a
  changed environment variable, mount path or protocol between wrapper and worker. Dropping a
  dir or changing an existing variable is a minor bump before 1.0 and a major one after.
- **The worker's ffmpeg dirs** are named after the jellyfin-ffmpeg package version in each source
  image (`/usr/lib/jellyfin-ffmpeg-8.1.3-1-trixie`), derived at build time, never written by hand.
  A Jellyfin release that keeps its jellyfin-ffmpeg keeps its dir, so a caller's
  `FFMPEG_SSH_REMOTE` changes only when its ffmpeg does.
- **Sources are recorded** in the image (`/usr/share/jellyfin-remote-ffmpeg/sources/`: dir, source
  image ref, sha256 of ffmpeg and ffprobe) and, on pushed images, in the label
  `io.github.lhns.jellyfin-remote-ffmpeg.sources` = `<source digest>=<dir>;…`, readable from the
  registry without pulling layers. The release notes list them as a table.

### Adding a Jellyfin version

1. Add an `ARG JELLYFIN_<NAME>=<image>:<tag>@sha256:<digest>` with its `# renovate:` comment, a
   `src-<name>` stage and its `COPY --from` line in `worker/Containerfile` (the file shows the
   pattern). CI picks the new image up for the unit, smoke and end-to-end jobs by itself.
2. Release. The new dir appears in the release notes.

### Bumping or dropping one

- **Renovate** tracks every `ARG` and the Debian base by digest. A bump replaces that source's
  ffmpeg in the next release; if its jellyfin-ffmpeg changed, the old dir is gone from that
  release.
- That is fine as long as the deployment moves the Jellyfin image and the worker image together
  (see "Consuming the images"). A deployment that must hold a Jellyfin back while taking a newer
  worker gets a second `ARG` here, pinned to the held image, removed once it has moved.
- To drop a version, remove its `ARG`, stage and `COPY` line; a minor release.

## CI

GitHub Actions, `.github/workflows/ci.yml`, on every pull request, every push to `main` and by
hand.

- **Runner**: `runs-on` is the repository variable `CI_RUNNER` (a self-hosted ARC scale set whose
  pods get Docker from rootless Podman), else `ubuntu-latest`. **Pull requests from forks always
  run on `ubuntu-latest`**: the repo is public, and a fork's code must not run on the owner's
  runners.
  The repository setting "require approval for all outside collaborators" stays on as well.
- **Podman's Docker API** means Buildah builds (the runner image exports `DOCKER_BUILDKIT=0`):
  Containerfiles use no BuildKit-only syntax (heredocs, `RUN --mount`, `COPY --chmod`), and the
  tests use no host bind mounts or host networking. The same commands run on `ubuntu-latest`'s
  Docker, with BuildKit.
- **Jobs**:
  - `lint`: `tests/lint.sh` (shellcheck on every script and on the relay and shipper inside the
    wrapper, `dash -n` on those two, `perl -c` on the receiver) and actionlint.
  - `sources`: the source Jellyfin images, read from `worker/Containerfile`, as the matrix of
    the other jobs.
  - `unit`: `tests/run-unit.sh <image>` for each source image: the unit tests inside the real
    Jellyfin image, so the wrapper runs on that image's bash, perl and coreutils.
  - `e2e`, for each source image: builds both images (the worker build itself runs the `ldd`,
    sha256 and no-`/usr/lib/jellyfin-ffmpeg` checks of ADR 0009), runs `tests/smoke.sh`, then
    `tests/e2e/run.sh`: Jellyfin from that image with the wrapper image at `/opt/ssh-ffmpeg`,
    the worker image, a generated test movie, playback through Jellyfin's API. Cases: start (and proof the job ran through the worker's shipper), an
    init-cache hit with identical bytes, a seek, and a stopped worker (local fallback).
- **Not covered by CI**: the GPU. Runners have none, so NVENC, CUDA filters and tonemapping run
  only in a deployment; Jellyfin's default (no hardware acceleration) makes the worker encode with
  libx264, which exercises the same wrapper, shipper and cache paths.

## Release flow

1. Changes reach `main` through pull requests with green CI. Each push to `main` publishes
   `sha-<short>` images, for trying a change in a deployment before a release.
2. A release is a tag `vX.Y.Z` on `main` with a `## [X.Y.Z]` section in `CHANGELOG.md`.
   `release.yml` builds both images from the tag, adds the sources label to the worker, pushes
   both as `X.Y.Z`, and creates a GitHub Release: the changelog section and the table of ffmpeg
   dirs and their source images.
3. A Renovate bump of a source Jellyfin image is released like any change. Cutting a patch
   release on every merged source bump can be automated later; until then it is a manual tag.

## Consuming the images

A Kubernetes deployment, as an example; any container runtime that can mount one image into
another's container works the same way.

- **Wrapper**: an image volume on the Jellyfin pod, mounted read-only at `/opt/ssh-ffmpeg`, the
  whole image (no `subPath`; containerd rejects a file `subPath` on an image volume):

  ```yaml
  volumes:
    - name: remote-ffmpeg
      image:
        reference: ghcr.io/lhns/jellyfin-remote-ffmpeg:X.Y.Z@sha256:…
        pullPolicy: IfNotPresent
  # container:
  volumeMounts:
    - {name: remote-ffmpeg, mountPath: /opt/ssh-ffmpeg, readOnly: true}
  env:
    - {name: JELLYFIN_FFMPEG, value: /opt/ssh-ffmpeg/bin/ffmpeg}
    - {name: FFMPEG_SSH_WORKER, value: "jellyfin-ffmpeg-worker:22"}
    - {name: FFMPEG_SSH_REMOTE, value: /usr/lib/jellyfin-ffmpeg-<version>}
    - {name: FFMPEG_SSH_KEY, value: /opt/ssh-ffmpeg-key/id}   # a Secret, defaultMode 0400
  ```

  Image volumes need a Kubernetes version and container runtime with the `ImageVolume` feature.
- **Worker**: a Deployment of the worker image (`replicas: 1`, `strategy: Recreate`), the GPU
  requested as usual, the media and transcode volumes at the paths Jellyfin uses, an emptyDir on
  disk at `/var/cache/ffmpeg-ship` (with a `sizeLimit`), the public key at
  `/etc/ssh-authorized/authorized_keys`, a Service on port 22, and a network policy that lets only
  Jellyfin in.
- **Pins and Renovate**: both images pinned by tag and digest; the wrapper and worker in one
  Renovate group, since they are released together, and the Jellyfin images in the same group as
  the worker, so a Jellyfin bump and the worker that carries its ffmpeg land in one change.
- **Checking the worker**: for each Jellyfin, its image
  digest must appear in the worker's sources label, mapped to the dir in its
  `FFMPEG_SSH_REMOTE`. A deployment repo can run that as a CI step (one registry request per
  image) and as a Renovate post-upgrade task that rewrites `FFMPEG_SSH_REMOTE` from the label.
  Without it, a mismatch shows only as failing hardware transcodes and silent local fallback
  of everything else (ADR 0006).
- **One worker for several Jellyfins** is possible with one image, but each Jellyfin passes its
  own transcode paths: two Jellyfins whose transcode dirs are different volumes at the same path
  need one worker each, or distinct transcode paths. The init cache is safe to share (ADR 0008).

## What stays in the deployment

Everything that is specific to one installation: the Jellyfin and worker Deployments, Services,
network policies, GPU placement, volumes, the SSH key pair and its Secret, the Jellyfin
environment above, memory limits, Jellyfin's own settings (hardware acceleration, throttling,
transcode path), and the check above.

## Rollback

- **To an earlier release**: pin the previous digests of both images. The two images are
  independent at runtime (ADR 0011), so either can be rolled back alone, as long as the worker
  still carries the callers' ffmpeg dirs.
- **To local transcoding**: set `FFMPEG_SSH_WORKER` empty; every call runs the local binary
  (with hardware encoding set in Jellyfin, only if the Jellyfin host has that hardware).
- **Away from this repo**: nothing here keeps state that a rollback must carry (the init cache
  is scratch).

## Porting

The first commit holds the wrapper, launcher and tests exactly as they were before the move. A
patch written against those files elsewhere applies to `main` with a three-way merge, once its
paths are remapped and its preimages are in this repo's object store:

```sh
sed -e 's#\([ab]\)/<old dir>/ffmpeg-wrapper#\1/wrapper/ffmpeg-wrapper#' \
    -e 's#\([ab]\)/<old dir>/tests/#\1/tests/#' <patch> > ported.patch
git hash-object -w <each preimage named in the patch's index lines, exported from the old repo>
git apply --3way ported.patch
```

Patches port in the order they merged where they were written, each onto the result of the one
before. Expected conflicts: comments the documentation fixes rewrote next to a hunk, and tests that
two patches both append at the end of the same class (keep both).

A ported feature brings its README section and an ADR when it decides something hard to reverse.
Ported: the N+1 links (made always on here, ADR 0012) and the prefetch twin (ADR 0013), both as
merged upstream. A change made upstream before the deployment migrates is ported the same way.
