# 0002 — SSH with a shared ControlMaster is the transport

- Status: Accepted
- Date: 2026-12-09, recorded 2026-12-09 (taken before this repo existed)

## Context

Every Jellyfin ffmpeg or ffprobe call becomes a remote call, and Jellyfin makes many short ones
(probes, capability checks) besides the long transcodes. The transport must carry stdin, stdout,
stderr and the exit code unchanged, start in well under a second, and need nothing on the worker
beyond a POSIX shell and coreutils.

## Decision

- **OpenSSH**, one key pair, `root` on the worker by default. Host keys are not checked
  (`StrictHostKeyChecking=no`, `UserKnownHostsFile=/dev/null`): the worker generates them at each
  start, and the network between the two is the trust boundary.
- **One ControlMaster per Jellyfin pod** (`ControlMaster=auto`, socket in `/dev/shm`,
  `ControlPersist=300`), so a call after the first skips the handshake.
- **No pty** (`-t` never): a pty would mangle binary stdout.
- **Keepalives on both ends** (client `ServerAlive` 10 s × 3, sshd `ClientAlive` 15 s × 4), so a
  peer lost without a TCP close ends its sessions in under a minute, not at the TCP timeout.
- **Arguments are quoted in-process** (`qadd`), with no fork per value.

## Consequences

- Every byte of every call, playback output included ([0004](0004-playback-output-over-the-session.md)),
  passes through one TCP connection per Jellyfin pod. Its throughput is the ceiling for
  concurrent streams.
- A half-dead master stalls calls until the pre-flight's bound ([0006](0006-bounded-preflight-and-local-fallback.md)).
- Shorter keepalives would cut healthy sessions during a stall.
- Anyone who can reach the worker's sshd with the key runs commands as its user: the key and the
  network path are the security boundary.
