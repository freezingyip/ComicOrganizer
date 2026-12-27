#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
mkdir -p .build
sparkle=.build/sparkle
if [ ! -d "$sparkle/Sparkle.framework" ]; then
  curl -fsSL https://github.com/sparkle-project/Sparkle/releases/download/2.11.0/Sparkle-2.11.0.tar.xz -o .build/sparkle.tar.xz
  echo '34940e60a4f8a0b1c3bcbb8a6ecc15a0708b55d0b667e9a3bfc732df354bb89e  .build/sparkle.tar.xz' | shasum -a 256 -c -
  mkdir -p "$sparkle"
  tar xf .build/sparkle.tar.xz -C "$sparkle" ./Sparkle.framework ./bin ./LICENSE
fi
stage=$(mktemp -d .build/app.XXXXXX)
bundle='漫畫整理工具.app'
app="$stage/$bundle/Contents"
mkdir -p "$app/MacOS" "$app/Resources" "$app/Frameworks"
cp ComicOrganizer/Info.plist "$app/"
cp comic_backend.py comic_ocr.py comic_identify.py vision_ocr.swift ComicOrganizer/AppIcon.icns "$app/Resources/"
cp "$sparkle/LICENSE" "$app/Resources/Sparkle-LICENSE.txt"
ditto "$sparkle/Sparkle.framework" "$app/Frameworks/Sparkle.framework"
swiftc -target arm64-apple-macosx13.0 -module-cache-path /tmp/comic-swift-cache -O -parse-as-library -D COMIC_UPDATES -F "$sparkle" -Xlinker -rpath -Xlinker @executable_path/../Frameworks ComicOrganizer/ComicOrganizer.swift -o "$app/MacOS/ComicOrganizer"
swiftc -target arm64-apple-macosx13.0 -module-cache-path /tmp/comic-swift-cache -O vision_ocr.swift -o "$app/Resources/vision_ocr"
swiftc -target arm64-apple-macosx13.0 -module-cache-path /tmp/comic-swift-cache -O epub_render.swift -o "$app/Resources/epub_render"
codesign --force --sign - "$app/Resources/vision_ocr"
codesign --force --sign - "$app/Resources/epub_render"
codesign --force --sign - "$stage/$bundle"
codesign --verify --deep --strict "$stage/$bundle"
if [ -e "$bundle" ]; then mv "$bundle" "$stage/previous.app"; fi
mv "$stage/$bundle" "$bundle"
