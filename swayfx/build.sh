#!/usr/bin/env bash
# Build SwayFX 0.5.1 (+ scenefx 0.3) with the macshell patches into ~/.local/opt/swayfx.
# Patches: layout glide animation, fullscreen zoom, native traffic lights in title bars,
# gap = resize handle, split towards the cursor, bottom-only rounding for subsurfaces.
# Tunables at run time: SWAYFX_ANIM_MS (default 170, 0 = off), SWAYFX_FS_ANIM_MS (default 200).
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
SWAYFX_VER=0.5.1
SCENEFX_VER=0.3
SRC="$HOME/.local/src/swayfx"
PREFIX="$HOME/.local/opt/swayfx"

if [ -e "$SRC" ]; then
    mv "$SRC" "$SRC.old-$(date +%s)"
fi
mkdir -p "$SRC/subprojects/scenefx"
curl -fsSL "https://github.com/WillPower3309/swayfx/archive/refs/tags/$SWAYFX_VER.tar.gz" \
    | tar xz -C "$SRC" --strip-components=1
curl -fsSL "https://github.com/wlrfx/scenefx/archive/refs/tags/$SCENEFX_VER.tar.gz" \
    | tar xz -C "$SRC/subprojects/scenefx" --strip-components=1

cd "$SRC"
patch -p1 < "$HERE/macshell.patch"

meson setup build -Dscenefx:default_library=static -Dscenefx:examples=false -Dwerror=false \
    -Dprefix="$PREFIX" -Dbuildtype=release -Dforce_fallback_for=scenefx
ninja -C build
ninja -C build install
echo "SwayFX installed to $PREFIX (start it with: swayfx)"
