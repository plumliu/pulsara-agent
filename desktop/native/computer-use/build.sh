#!/bin/sh
set -eu
cd "$(dirname "$0")"

# Same ARM64 target and deployment floor as Pulsara's bundled macOS runtime.
if [ "${1:-build}" = test ]; then
  scratch=$(mktemp -d)
  trap 'rm -rf "$scratch"' EXIT
  xcrun swiftc -swift-version 5 -target arm64-apple-macosx15 -warnings-as-errors \
    -D HELPER_TESTS ./*.swift Tests/*.swift -o "$scratch/tests"
  "$scratch/tests"
else
  destination=../../resources/bin
  mkdir -p "$destination"
  scratch=$(mktemp -d "$destination/.computer-use.XXXXXX")
  trap 'rm -rf "$scratch"' EXIT
  binary="$scratch/pulsara-computer-use"
  # electron-builder re-signs nested Mach-O files. Embed the identifier so
  # codesign keeps it on both standalone builds and the final app bundle.
  xcrun swiftc -swift-version 5 -target arm64-apple-macosx15 -O -whole-module-optimization \
    -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker Info.plist \
    ./*.swift -o "$binary"
  chmod 755 "$binary"
  /usr/bin/codesign --force --sign - "$binary"
  /usr/bin/codesign --verify --strict '-R=identifier "dev.pulsara.desktop.computer-use"' "$binary"
  mv "$binary" "$destination/"
fi
