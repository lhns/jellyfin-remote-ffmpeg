# Architecture decision records

One record per hard-to-reverse decision: Status, Context, Decision, Consequences. Measurements
and the history behind a decision go in the README ("Measured") or the commit, not here. An
accepted decision is changed only by a new record that supersedes it.

Records 0001–0008 and 0011 were taken before this repo existed and are recorded here as they
stand.

| # | Title | Status |
|---|---|---|
| [0001](0001-own-wrapper-not-rffmpeg.md) | Our own wrapper, not rffmpeg | Accepted |
| [0002](0002-ssh-controlmaster-transport.md) | SSH with a shared ControlMaster is the transport | Accepted |
| [0003](0003-remote-ffmpeg-dies-with-its-client.md) | The remote ffmpeg dies with its client | Accepted |
| [0004](0004-playback-output-over-the-session.md) | Playback output is shipped over the session | Accepted |
| [0005](0005-receiver-is-the-only-writer.md) | The receiver is the only writer into Jellyfin's transcode dir | Accepted |
| [0006](0006-bounded-preflight-and-local-fallback.md) | A bounded pre-flight on every call, the local binary as fallback | Accepted |
| [0007](0007-probe-size-rewrite-for-hls-only.md) | Smaller probe size, for HLS playback transcodes only | Accepted |
| [0008](0008-init-replay-cache.md) | The worker replays a cached fMP4 start | Accepted |
| [0009](0009-one-worker-image-with-every-jellyfin-ffmpeg.md) | One worker image carries every needed Jellyfin ffmpeg | Accepted |
| [0010](0010-wrapper-ships-as-an-image.md) | The wrapper ships as an image, with its own ssh | Accepted |
| [0011](0011-worker-side-scripts-travel-with-each-call.md) | The worker-side scripts travel with each call | Accepted |
| [0012](0012-n-plus-1-links.md) | Segment N+1 is announced with a dangling link, always | Accepted |
| [0013](0013-prefetch-twin.md) | A seeking job prefetches its input with a demux-only twin | Accepted |
