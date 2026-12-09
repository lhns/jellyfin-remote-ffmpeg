#!/bin/sh
# Runs inside a Jellyfin image: stages its jellyfin-ffmpeg under /out as /usr/lib/jellyfin-ffmpeg-<version>.
set -eu
ref=$1
# The glob also lists never-installed names (status "un").
# shellcheck disable=SC2046  # one name per word
set -- $(dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 'jellyfin-ffmpeg*' | awk '$1 == "ii" { print $2 }')
[ $# = 1 ] || { echo "expected exactly one jellyfin-ffmpeg package, got: $*" >&2; exit 1; }
pkg=$1
v=$(dpkg-query -W -f='${Version}' "$pkg")
name=jellyfin-ffmpeg-$v
dir=/out/usr/lib/$name
mkdir -p "$dir" /out/usr/share/jellyfin-remote-ffmpeg/sources /out/usr/share/jellyfin-remote-ffmpeg/depends \
  /out/usr/share/jellyfin-remote-ffmpeg/fonts
cp -a /usr/lib/jellyfin-ffmpeg/. "$dir/dist/"
install -m 0755 /tmp/ffmpeg-shim "$dir/ffmpeg"
ln -s ffmpeg "$dir/ffprobe"
id=$(printf %s "$ref" | sha256sum | cut -c1-16)
echo "$name $ref $(sha256sum <"$dir/dist/ffmpeg" | cut -d' ' -f1) $(sha256sum <"$dir/dist/ffprobe" | cut -d' ' -f1)" \
  >"/out/usr/share/jellyfin-remote-ffmpeg/sources/$id"
dpkg-query -W -f='${Depends}' "$pkg" >"/out/usr/share/jellyfin-remote-ffmpeg/depends/$id"
# libass falls back to these fonts for text subtitles without attachments: burn-in needs them.
dpkg-query -W -f='${db:Status-Abbrev} ${Package}\n' 'fonts-*' 'fontconfig*' | awk '$1 == "ii" { print $2 }' \
  >"/out/usr/share/jellyfin-remote-ffmpeg/fonts/$id"
