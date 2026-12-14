#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
info='漫畫整理工具.app/Contents/Info.plist'
version=$(plutil -extract CFBundleShortVersionString raw "$info")
build=$(plutil -extract CFBundleVersion raw "$info")
minimum=$(plutil -extract LSMinimumSystemVersion raw "$info")
account=com.freezingyip.ComicOrganizer
key=$(.build/sparkle/bin/generate_keys --account "$account" -p)
test "$key" = "$(plutil -extract SUPublicEDKey raw "$info")" || { echo '更新公鑰不符'; exit 1; }
codesign --verify --strict --deep '漫畫整理工具.app'
mkdir -p dist
zip="ComicOrganizer-$version-arm64.zip"
ditto -c -k --keepParent --norsrc '漫畫整理工具.app' "dist/$zip"
sign=.build/sparkle/bin/sign_update
signature=$("$sign" --account "$account" -p "dist/$zip")
"$sign" --account "$account" --verify "dist/$zip" "$signature"
size=$(stat -f%z "dist/$zip")
cat > dist/appcast.xml <<XML
<?xml version="1.0" encoding="utf-8"?>
<rss version="2.0" xmlns:sparkle="http://www.andymatuschak.org/xml-namespaces/sparkle">
<channel><title>漫畫整理工具</title>
<item>
<title>漫畫整理工具 $version</title>
<sparkle:version>$build</sparkle:version>
<sparkle:shortVersionString>$version</sparkle:shortVersionString>
<sparkle:minimumSystemVersion>$minimum</sparkle:minimumSystemVersion>
<enclosure url="https://github.com/freezingyip/ComicOrganizer/releases/download/v$version/$zip" length="$size" type="application/octet-stream" sparkle:edSignature="$signature"/>
</item></channel></rss>
XML
shasum -a 256 "dist/$zip"
