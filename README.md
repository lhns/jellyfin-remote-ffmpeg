# jellyfin-remote-ffmpeg

Run Jellyfin's ffmpeg on another host, typically one with the GPU, over SSH. Jellyfin itself
stays unchanged: it calls a wrapper as its ffmpeg and ffprobe, and the wrapper runs the exact
jellyfin-ffmpeg build of that Jellyfin on a worker, or the local binary when the worker is not
there.

Two images, released together:

| Image | What | Used as |
|---|---|---|
| `ghcr.io/lhns/jellyfin-remote-ffmpeg` | the wrapper, ffprobe, an ssh launcher and an OpenSSH client with its libraries; `FROM scratch` | a read-only mount in the Jellyfin container, by default at `/opt/ssh-ffmpeg` (a Kubernetes image volume) |
| `ghcr.io/lhns/jellyfin-remote-ffmpeg-worker` | sshd and every listed Jellyfin's ffmpeg in `/usr/lib/jellyfin-ffmpeg-<version>/` | the worker container, with the GPU |

Design, release flow and deployment: [docs/design.md](docs/design.md). Decisions:
[docs/adr](docs/adr/README.md).

## Configuration

Set in the Jellyfin container:

| Variable | Default | Meaning |
|---|---|---|
| `JELLYFIN_FFMPEG` | (Jellyfin's) | `/opt/ssh-ffmpeg/bin/ffmpeg`: Jellyfin calls the wrapper |
| `FFMPEG_SSH_WORKER` | empty | `host[:port]` of the worker; empty runs every call locally |
| `FFMPEG_SSH_USER` | `root` | user on the worker |
| `FFMPEG_SSH_KEY` | `/opt/ssh-ffmpeg-key/id` | private key; ssh requires it not to be group- or world-readable |
| `FFMPEG_SSH_REMOTE` | `/usr/lib/jellyfin-ffmpeg` | the worker's ffmpeg dir for this Jellyfin: `/usr/lib/jellyfin-ffmpeg-<version>` with the worker image, `<version>` being the jellyfin-ffmpeg package version in this Jellyfin's image |
| `FFMPEG_SSH_LOCAL` | `/usr/lib/jellyfin-ffmpeg` | the local ffmpeg dir, for the fallback |
| `FFMPEG_SSH_TMPDIR` | `/cache/transcodes/tmp` | ffmpeg's `TMPDIR` on both sides; keep it equal to Jellyfin's `TMPDIR` |
| `FFMPEG_SSH_SHIPDIR` | `/var/cache/ffmpeg-ship` | scratch dir on the worker for playback output and the init cache |
| `FFMPEG_SSH_BIN` | `/opt/ssh-ffmpeg/bin/ssh` | the ssh to run |

Requirements in the Jellyfin image: bash 5.0 or later, perl and coreutils. Both official and
Debian-based Jellyfin images have them; the smoke test checks every listed image.

## Worker

The worker needs the paths Jellyfin passes to ffmpeg at the same paths: the media library
(read-only is enough) and Jellyfin's transcode dir. The ship dir should be local disk, private to
the worker. Its `authorized_keys` comes from `/etc/ssh-authorized/authorized_keys` (copied at
start, so a read-only mount with any permissions works); host keys are generated at every start.

**CUDA pre-warm.** The NVIDIA driver JIT-compiles each ffmpeg build's CUDA filter kernels on first
use, about 20 s per build, and caches them in `/root/.nv/ComputeCache`, which a new container
starts without. So once sshd is up, the entrypoint runs each ffmpeg dir once in the background on
a few synthetic frames: upload, `scale_cuda`, NVDEC, `yadif_cuda`, `bwdif_cuda`,
`transpose_cuda`, `tonemap_cuda` and `overlay_cuda` (those the build has), `h264_nvenc` and
`hevc_nvenc`. Each run is under a timeout, at idle CPU and I/O priority; a transcode that starts
meanwhile just runs alongside. The container log gets one line per dir, `prewarm: <dir>: done in
<n> s: <jobs>` (with any failed jobs), `prewarm: <dir>: skipped, CUDA init failed` for a driver
that cannot run that build, or a single `prewarm: skipped, no NVIDIA device`. The pre-warm never
fails the container. A persistent volume at `/root/.nv` keeps the cache across restarts as well,
so even the pre-warm finds it compiled; that is optional.

## Remote ffmpeg

Every ffmpeg or ffprobe call but an attachment extraction (next section) first runs
`ffmpeg -version` on the worker and runs the local binary with the same arguments if that fails,
except a hardware call: one with a hardware option (`-init_hw_device`, `-hwaccel*`,
`-filter_hw_device`) or a hardware codec or filter (`*_nvenc`, `*_cuvid`, `*_qsv`, `*_vaapi`,
`*_cuda`, `*_opencl`, `hwupload`, `hwdownload`) in any argument but the inputs and the output.
That exits 1 at once with
`ffmpeg-wrapper: GPU worker unreachable; not running a hardware transcode locally`. Jellyfin's
startup probes (`-hwaccel_flags +<flag>` on a null source, `-init_hw_device vaapi=…` and
`drm=…`/`vulkan=…` with no input) still run locally, matched by their exact shape: refused,
Jellyfin would turn the feature off until it restarts. An empty `FFMPEG_SSH_WORKER` runs
everything locally. Then:

- **The remote ffmpeg dies with its client.** sshd kills nothing when a session drops (no pty) and
  ffmpeg ignores stdin EOF, so ffmpeg reads stdin through a relay on the worker, and the wrapper
  holds ssh's stdin open for as long as it lives. EOF on the worker therefore means the client is
  gone, and the relay TERMs, then 5 s later KILLs, the session's process group.
- **Keys reach ffmpeg unbuffered**: `q` (stop), `p`/`u` (Jellyfin's throttling pause and resume).
  A stdin the caller closes early does not reach ffmpeg, so nothing may feed media on stdin;
  Jellyfin does not (subtitle extraction runs with `-nostdin`).
- **The pre-flight takes no stdin** (`ssh -n`): otherwise it takes the `?q` of Jellyfin's pause-key
  check, and throttling never starts. **It is bounded** (`timeout 3`): through a ControlMaster
  whose worker stopped answering, `ConnectTimeout` never applies.
- **stdout, stderr and exit codes pass through.** A remote transcode's stdout goes to stderr
  unless its output is stdout (last argument `-`, `pipe:` or `pipe:1`) or the call is ffprobe or a
  capability query; the local fallback leaves stdout alone.
- **Playback transcodes probe less**: an HLS ffmpeg call gets `-analyzeduration 5M -probesize
  50M`, local or remote; ffprobe and every other call keep Jellyfin's values, from which subtitle
  canvas sizes come.
- **Arguments are quoted in-process** (`qadd`): no fork per value (see "Measured").
- **One SSH connection per Jellyfin pod** (ControlMaster, kept 300 s), with keepalives on both
  ends: a worker gone without a TCP close ends the master and its calls in about 40 s.

Not covered: a worker that loses its client without a TCP close keeps the transcode until sshd's
keepalive (15 s × 4) notices.

## Font extraction

Every ffmpeg call with a `-dump_attachment` option runs on the local ffmpeg: Jellyfin names its
outputs in its attachment folder, by path or as the working directory, and the worker has neither
(there the fonts landed in the ssh user's home and Jellyfin got none).

Before every transcode that burns in subtitles, seeks included, Jellyfin (10.11, 12.4) runs
`ffmpeg -dump_attachment:t "" -y -i file:<media> -t 0 -f null null` in that folder, whenever the
file lists an attachment not yet there. It also lists image attachments (cover art), which this
call never writes, so for such a file it runs on every start. That exact call, with the folder
still empty, first gets a local ffprobe of the stream types (`timeout 2`):

- **No `attachment` stream, an audio or video stream**: exit 0 without running anything. ffmpeg
  would write nothing as well, and exit 0 unless it fails on the file itself (an undecodable
  stream, say), which then fails the transcode instead of this call. Jellyfin reads only the exit
  code and that its folder still exists. ffprobe opens the file with the same library and
  defaults, so it sees the streams the dump would; a font after the clusters is found through the
  SeekHead.
- **Anything else** (an attachment stream, no audio or video, ffprobe failing or timing out): the
  call runs. So does it, without the probe, when the folder has files: the file has attachments.

## Segment shipping

An HLS transcode never writes into Jellyfin's transcode dir from the worker: on a shared network
filesystem, Jellyfin's stat of every segment on each request waits for the worker to flush each
file it still holds dirty.

- **Worker**: ffmpeg's playlist and `-hls_segment_filename` paths are rewritten into
  `<ship dir>/<pid>/out` and `-hls_flags temp_file` is added, so a final name means complete. A
  loop ships each finished file over the session's stdout (`FFSHIP F <size> <name>` and the
  bytes), deletes it, and after ffmpeg exits sends the rest, the playlist last, then
  `FFSHIP X <ffmpeg's exit status>`.
- **Jellyfin**: the PID Jellyfin holds is a perl receiver that forks ssh. It writes each file to
  `<playlist>.ship` and renames it into place, so it is the only writer and nothing lands after
  Jellyfin's `Kill()`.
- **Stop**: Jellyfin's `q` ends the job at once, without the tail ffmpeg would still encode and
  ship. The wrapper's key reader signals the receiver (USR1), which exits 0 and ends ssh; the
  relay's TERM then reaches the shipper, which KILLs ffmpeg (on TERM it would drain as on `q`).
  A `q` before perl handles USR1 still goes to ffmpeg and ends the job the slow way.
- **Timing**: a file reaches Jellyfin one transfer after ffmpeg renames it into place (the
  worker polls every 100 ms).
- **Leftovers**: a `Kill()` during a transfer leaves an empty `<playlist>.ship`, which the next
  job with that name overwrites and Jellyfin's cleanup removes. The worker removes job dirs whose
  shell is gone.
- **Budget**: the relay KILLs 5 s after its TERM; everything the shipper does on a stop (the init
  cache's checks, cleanup) must fit in that.

## N+1 links

Jellyfin serves segment N only once a file named N+1 exists, which costs one segment's encode on
every start and seek. Here a final name already means complete, so once N is in place the
receiver links N+1 to `/dev/null/ffmpeg-wrapper-<pid>-<time>`, a path that cannot exist (the
link never replaces a file), and ffmpeg's real N+1 is renamed over it ([ADR 0012](docs/adr/0012-n-plus-1-links.md)).

- Jellyfin serves N once the link exists; a request for the link itself is a 404 on Jellyfin
  12.4 and 10.11.
- **Cleanup**: the receiver removes its link on every exit it sees, the wrapper's stdin feeder
  after a SIGKILL (within ~1 s), and the next job at that name any stale one. Only links to that
  job's own target are removed, never a file.
- Until then a request for that segment gets a 404 instead of a restart there.

## Prefetch twin

A shipping job that seeks (`-ss` before `-i`) into a regular file also starts, alongside ffmpeg, a
demux-only ffmpeg over the same input: `-c copy -t <2 × hls_time + 1> -f null -`. It reads the
first segments' bytes while the main job is still initialising the GPU, so the main job's reads
hit the page cache ([ADR 0013](docs/adr/0013-prefetch-twin.md)).

- **Arguments**: an allowlist from the main job's input side (`-ss`, `-analyzeduration`,
  `-probesize`, input `-f`, the first `-i`) and its positive `-map 0:…`; nothing else, hardware
  options included. Anything unexpected (a filter-output map, no input-0 map, a non-file input, a
  fractional `-hls_time`) starts no twin.
- **Only the job's own streams**: with `-map 0`, a mapped subtitle stream that never reaches `-t`
  keeps ffmpeg reading to its wall bound.
- **Bounds**: `timeout --foreground -s KILL 10`. `--foreground` keeps it in the session's process
  group, which the relay kills. When ffmpeg ends, and in the shipper's stop trap, it gets a TERM,
  which `timeout` passes on (a KILL to `timeout` would orphan its ffmpeg), if its pid is still a
  child of the shipper. Its exit status is ignored, and stdin, stdout and stderr are `/dev/null`:
  stdout is the FFSHIP stream.
- Not for position-0 jobs (unmeasured; init-cache hits are all position 0) or the local fallback.

## Init cache

An fMP4 client asks for the init file (`<playlist>-1.mp4`) first, and Jellyfin answers with a job
at position 0 that it serves only once segment 0 is in place (segment 1 then exists as a link,
"N+1 links"), even when the client then seeks elsewhere. The worker keeps the init and the first
one to three whole segments of such jobs in `<ship dir>/init/v2/<key>.<depth>`, so the next start
of the same file with the same arguments ships them before ffmpeg has produced anything
([ADR 0008](docs/adr/0008-init-replay-cache.md)).

- **Key**: the command line without this job's paths and playlist name; size, mtime, inode and
  ctime of every input and of ffmpeg; the boot id.
- **Hit**: starts ffmpeg with unchanged arguments and, while it starts, ships the entry's files;
  ffmpeg's output follows, minus its own copies of the replayed files. Each copy is held until
  it is known whole (the init at once, a segment once its successor arrives, from an ffmpeg that
  did not fail) and compared with the entry's; if it differs, the entry goes for good and the job
  stores nothing.
- **Deterministic encoders only**: two runs of the same job must give the same bytes. NVENC does;
  libx264 with several threads does not, and then every hit evicts its entry: the cache is off,
  never wrong. The end-to-end test pins Jellyfin's encoder to one thread for that reason.
- **Entries**: a miss links the files aside as they ship; an entry appears, by renaming a dir of
  links, once its last segment is known whole: segment N+1 exists, or, when the job ends,
  ffprobe finds segment N at least `-hls_time` long. That holds only with keyframes forced at
  every `-hls_time` (Jellyfin's `-force_key_frames expr:gte(t,n_forced*<hls_time>)`) or every
  `-g` frames (then a segment must also be a multiple of `-g` frames): a cut segment is at least
  a frame short. Otherwise, and for video copy, only the next-segment rule counts.
- **Depth**: 1 to 3 segments. A resume stops its position-0 job once segment 0 is in place, often
  before segment 1 is whole, so depth 1 is what most resumes leave. Any later job of the key, a
  hit of depth 1 or 2 included, replaces the entry with a deeper one once its own next segments
  are whole; a shallower entry never replaces a deeper one. With depth 3 a start at 0 is served
  through segment 2 before ffmpeg has produced any (the replayed 2 links 3). Deeper would only
  cost disk.
- **Trade-off of depth 1**: a resume needs only the init and is fully served. A start at 0 gets
  segment 0 at once but segment 1 only from its own ffmpeg, which still has to start and encode
  two segments; the player can rebuffer around second 3. Segment 1 comes about when a miss would
  serve it, and the same job deepens the entry.
- **Bounds**: entries over 200 MB are not kept, and the least recently used go once the cache
  passes 2 GiB. The one ffprobe in the stop path gets 1 s and fails closed.

## Measured

Numbers from a production deployment (NVENC worker, 4K and HD files) unless noted; each is the
reason for the decision named.

- **ControlMaster**: saves about 1 s per call.
- **Probe size** ([0007](docs/adr/0007-probe-size-rewrite-for-hls-only.md)): the first segment of
  four 4K files came after 4–8 s instead of 19–30 s; PGS burn-in and TrueHD to AAC unaffected.
- **In-process quoting**: the wrapper's own work per call fell from 0.9–1.1 s to 0.14–0.17 s in the
  Jellyfin pod, with the remote command line byte-identical. The cause was forks (4–6 ms each
  there, 15 ms with exec) and a char-by-char loop that is quadratic in bash under a UTF-8 locale.
- **Segment shipping** ([0004](docs/adr/0004-playback-output-over-the-session.md)): before, each
  stat of a segment still dirty on the worker took 0.3–5 s, and the first ~45 s of every
  transcode stalled. The gain after the change was not measured as a number.
- **`q` without the tail** ([0005](docs/adr/0005-receiver-is-the-only-writer.md)): the tail cost
  about 1.3 s per seek before Jellyfin could start the next job.
- **Init cache** ([0008](docs/adr/0008-init-replay-cache.md)): a resume reached READY in 5.7 s on a
  hit against 8.4 s on a miss. Jellyfin serves the init of a position-0 job only once segment 1
  exists, 5.8 s after the request without the cache.
- **Depth-1 entries** (local test, end-to-end setup: Jellyfin 12.4, libx264 on CPU, 720p, no
  CUDA init): 3 of 3 resumes left a depth-1 entry. A start at 0 on one got segment 0 0.5–0.7 s
  after the playlist and segment 1 1.4–2.0 s later (at 1.9–2.6 s; a miss at 1.9–2.6 s, depth 3 at
  0.6–0.9 s), and 5 of 5 such jobs deepened the entry to depth 3.
- **N+1 links** ([0012](docs/adr/0012-n-plus-1-links.md)): with ffmpeg held, segment N was served
  0.06–0.43 s after it was in place with the link, and waited for N+1 without it (Jellyfin 12.4
  and 10.11, local test).
- **Prefetch twin** ([0013](docs/adr/0013-prefetch-twin.md)): on 4K remuxes on spinning disks,
  segment 1 came about 1 s earlier (median of 8 against 8, p≈0.05), for about 40–90 MB of extra
  reads per start, most of which the main job then reads from the page cache. Segment 1 is the
  measure because Jellyfin serves segment 0 once segment 1 exists; segment 0 alone gained 0.14 s.
  A mapped subtitle stream with `-map 0` kept a twin reading 722 MB in 15 s, hence the own-streams
  rule.
- **Font extraction**: for a 4K remux without attachment streams (17 streams, an image attachment),
  the call took 1.4–2.1 s through the worker and 0.28–0.38 s with the local ffprobe's answer, in
  the Jellyfin pod. On a generated 305 MB 4K HEVC file, run locally: 0.82–2.39 s against
  0.12–0.17 s.
- **Keepalives**: a worker lost without a TCP close ends its calls in about 40 s, not at the
  ~15 min TCP timeout.
- **Throughput**: every playback byte passes through the one ControlMaster connection, about
  30 MB/s in a test rig; 4K NVENC needs about 11 MB/s. Not measured in production.

## Limitations and open questions

- **Without the worker only software calls work**: a failed pre-flight, a missing
  `FFMPEG_SSH_REMOTE` dir included, fails hardware transcodes ("Remote ffmpeg") and runs
  everything else on the Jellyfin host's CPU with Jellyfin's arguments unchanged. Deployments
  should check that the worker carries their Jellyfin's ffmpeg ([docs/design.md](docs/design.md),
  "Consuming the images").
- **One worker per wrapper**: no host selection or load balancing.
- **NVENC/CUDA only on the worker**: VA-API and QSV data paths of jellyfin-ffmpeg are not where
  its binaries expect them in the worker image ([0009](docs/adr/0009-one-worker-image-with-every-jellyfin-ffmpeg.md)).

## Development

- `tests/test_*.py`: the wrapper against stubs (ssh that runs the remote command locally, the
  fake ffmpeg and ffprobe in `tests/fakes/`, which write like ffmpeg's HLS muxer); the font
  extraction tests also against the image's own ffmpeg. Runs in each listed Jellyfin image:
  `tests/run-unit.sh <image>`.
- `tests/smoke.sh`: both images built, the wrapper image mounted into each listed Jellyfin image,
  the worker's entrypoint (sshd at once, the pre-warm in the background).
- `tests/e2e/run.sh`: a real Jellyfin, the wrapper image, the worker image and a generated movie;
  playback through the API.
- `tests/lint.sh`: shellcheck, also on the scripts embedded in the wrapper, and `perl -c`.
- CI runs all four on every pull request ([docs/design.md](docs/design.md), "CI").

## Licence

GPL-3.0 (`LICENSE`). The worker image redistributes jellyfin-ffmpeg binaries (GPL-3.0); their source
is jellyfin-ffmpeg's at the version in the dir name.
