#!/bin/sh
# Convert a square PNG artwork to a macOS icon resource with all standard sizes.
set -eu
if [ "$#" -ne 1 ] || [ ! -f "$1" ]; then
  echo 'Usage: ComicOrganizer/make-icon.sh path/to/square-icon.png' >&2
  exit 2
fi
source_image=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
dimensions=$(/usr/bin/sips -g pixelWidth -g pixelHeight "$source_image")
width=$(printf '%s\n' "$dimensions" | awk '/pixelWidth:/ {print $2}')
height=$(printf '%s\n' "$dimensions" | awk '/pixelHeight:/ {print $2}')
if [ -z "$width" ] || [ "$width" != "$height" ]; then
  echo '圖示必須是正方形圖片。' >&2
  exit 2
fi
cd "$(dirname "$0")/.."
workdir=$(mktemp -d "${TMPDIR:-/tmp}/comic-icon.XXXXXX")
trap 'rm -rf "$workdir"' EXIT HUP INT TERM
iconset="$workdir/AppIcon.iconset"
mkdir -p "$iconset"
# sips preserves alpha. iconutil expects these exact filenames and sizes.
for spec in '16 icon_16x16.png' '32 icon_16x16@2x.png' '32 icon_32x32.png' '64 icon_32x32@2x.png' '128 icon_128x128.png' '256 icon_128x128@2x.png' '256 icon_256x256.png' '512 icon_256x256@2x.png' '512 icon_512x512.png' '1024 icon_512x512@2x.png'; do
  set -- $spec
  /usr/bin/sips -s format png -z "$1" "$1" "$source_image" --out "$iconset/$2" >/dev/null
done
/usr/bin/iconutil -c icns "$iconset" -o ComicOrganizer/AppIcon.icns
printf '已建立 %s\n' 'ComicOrganizer/AppIcon.icns'
