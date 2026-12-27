#!/bin/zsh
# Compile Bookbind's window and place it in the .app.
#
# The result is committed, because one of the three released builds is assembled on
# a Linux runner that has no Swift compiler — so all three get the same binary from
# the repo rather than two of them building one.
#
#   ./build/make_window.sh
#
# Needs Xcode's command line tools (`xcode-select --install`, which is already there
# wherever `swiftc` is).
set -euo pipefail
cd "$(dirname "$0")/.."

OUT="Bookbind.app/Contents/MacOS/Bookbind"
TMP=$(mktemp -d build/.window.XXXXXXXX)
trap 'rm -rf "$TMP"' EXIT
SDK=$(xcrun --sdk macosx --show-sdk-path)

for arch in arm64 x86_64; do
  echo "compiling $arch"
  swiftc -parse-as-library -swift-version 5 -O \
    -file-prefix-map "$PWD=/src" -file-prefix-map "$(pwd -P)=/src" \
    -sdk "$SDK" -target "${arch}-apple-macos11.0" \
    -module-cache-path "$TMP/modcache" \
    -o "$TMP/Bookbind-$arch" build/window.swift
  strip -x "$TMP/Bookbind-$arch"
done

# Stage the whole bundle, sign the exact resource set, then publish only verified files.
# Signing just the executable can pass as a loose Mach-O but fail inside its .app.
ditto Bookbind.app "$TMP/Bookbind.app"
STAGED="$TMP/Bookbind.app/Contents/MacOS/Bookbind"
lipo -create -output "$STAGED" "$TMP/Bookbind-arm64" "$TMP/Bookbind-x86_64"
chmod +x "$STAGED"
for arch in arm64 x86_64; do lipo -archs "$STAGED" | grep -qw "$arch"; done
codesign --force --sign - "$TMP/Bookbind.app"
codesign --verify --deep --strict --all-architectures "$TMP/Bookbind.app"
mkdir -p Bookbind.app/Contents/_CodeSignature
cp -p "$TMP/Bookbind.app/Contents/_CodeSignature/CodeResources" Bookbind.app/Contents/_CodeSignature/CodeResources
mv -f "$STAGED" "$OUT"
codesign --verify --deep --strict --all-architectures Bookbind.app
file "$OUT"
