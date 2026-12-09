# 0013 — A seeking job prefetches its input with a demux-only twin

- Status: Accepted
- Date: 2026-12-09

## Context

A transcode that seeks into a large file on slow storage spends its first seconds both starting
the GPU and reading cold data; it reads only once the GPU is ready. Reading the same bytes in
parallel turns the main job's first reads into page-cache hits. The twin must never change the
main job's output, never touch the GPU and never outlive the job.

## Decision

- **A shipping job with `-ss` before a regular-file `-i` also runs a second ffmpeg**: the main
  job's input options from an allowlist (`-ss`, `-analyzeduration`, `-probesize`, input `-f`, the
  first `-i`) and its positive `-map 0:…`, then `-c copy -t <2 × hls_time + 1> -f null -`.
- **Allowlist, fail closed**: an unknown option is never copied (a copied `-init_hw_device` alone
  starts CUDA), and anything unexpected starts no twin.
- **Bounded and owned by the job**: `timeout --foreground -s KILL 10` keeps it in the session's
  process group, which the relay kills; the shipper TERMs it when ffmpeg ends or on a stop, only
  while its pid is still the shipper's child. Its output and status are discarded.
- **Not for position-0 jobs** (their gain is unmeasured and the init cache serves them) nor the
  local fallback.

## Consequences

- Each seek reads some tens of MB more from storage, most of which the main job then reads from
  the page cache.
- The allowlist ties the twin to the argument shapes Jellyfin uses today; a new shape starts no
  twin rather than a wrong one.
- One more process per seeking job on the worker, gone within 10 s at the latest.
