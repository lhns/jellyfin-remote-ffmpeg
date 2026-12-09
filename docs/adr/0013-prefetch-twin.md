# 0013 — A seeking job prefetches its input with a demux-only twin

- Status: Accepted
- Date: 2026-12-09, amended 2026-12-09 (mechanism moved to the README)

## Context

A transcode that seeks into a large file on slow storage spends its first seconds both starting
the GPU and reading cold data; it reads only once the GPU is ready. Reading the same bytes in
parallel turns the main job's first reads into page-cache hits. The twin must never change the
main job's output, never touch the GPU and never outlive the job.

## Decision

How it works, its arguments and bounds: [README.md, "Prefetch twin"](../../README.md#prefetch-twin).

- **A shipping job that seeks into a regular file also runs a demux-only ffmpeg** over the same
  input, for the first segments' span, while the main job starts the GPU.
- **Allowlist, fail closed**: only the main job's input options and its own input-0 streams are
  copied. An unknown option is never copied (a copied `-init_hw_device` alone starts CUDA), and
  anything unexpected starts no twin.
- **Bounded and owned by the job**: it stays in the session's process group, has its own wall
  bound, is stopped with the job, and its output and status are discarded.
- **Not for position-0 jobs** (their gain is unmeasured and the init cache serves them) nor the
  local fallback.

## Consequences

- Each seek reads some tens of MB more from storage, most of which the main job then reads from
  the page cache.
- The allowlist ties the twin to the argument shapes Jellyfin uses today; a new shape starts no
  twin rather than a wrong one.
- One more process per seeking job on the worker, gone within 10 s at the latest.
