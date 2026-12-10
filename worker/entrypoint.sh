#!/bin/sh
set -e
mkdir -p /run/sshd /run/sshd-keys
# Host keys are generated per start so no private key ships in the image.
[ -f /run/sshd-keys/ssh_host_ed25519_key ] || ssh-keygen -q -t ed25519 -N '' -f /run/sshd-keys/ssh_host_ed25519_key
# Copied: sshd StrictModes rejects a ConfigMap mount's permissions.
install -d -m 0700 /root/.ssh
install -m 0600 /etc/ssh-authorized/authorized_keys /root/.ssh/authorized_keys
# CUDA kernels compiled now, not in the first transcode; in the background so sshd never waits.
/usr/local/lib/jellyfin-remote-ffmpeg/prewarm.sh </dev/null &
exec /usr/sbin/sshd -D -e
