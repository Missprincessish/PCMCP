#!/bin/sh
# Builds the PCMCP app shell shipped in the package: bin/PCMCP (universal arm64 + x86_64, macOS 12+) and bin/AppIcon.icns.
# Needs Xcode command line tools. Run from anywhere: sh pcmcp_swarm/app/build.sh
set -eu
cd "$(dirname "$0")"
mkdir -p bin build
for arch in arm64 x86_64; do
  xcrun swiftc -O -target "$arch-apple-macos12" -framework Cocoa -framework WebKit -framework UserNotifications \
    -o "build/PCMCP-$arch" PCMCPApp.swift
done
lipo -create -output bin/PCMCP build/PCMCP-arm64 build/PCMCP-x86_64
rm -rf build
ICON_SRC="../../assets/icon.png"
SET="$(mktemp -d)/AppIcon.iconset"; mkdir -p "$SET"
for s in 16 32 128 256 512; do
  sips -z $s $s "$ICON_SRC" --out "$SET/icon_${s}x${s}.png" >/dev/null
  d=$((s*2)); sips -z $d $d "$ICON_SRC" --out "$SET/icon_${s}x${s}@2x.png" >/dev/null
done
iconutil -c icns "$SET" -o bin/AppIcon.icns
rm -rf "$(dirname "$SET")"
lipo -info bin/PCMCP
