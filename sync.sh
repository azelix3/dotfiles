#!/usr/bin/env bash
# Copy the live rice from $HOME into this repo (home/), scrubbing personal paths.
# Run it whenever you change something, then commit:  ./sync.sh && git add -A && git commit -m update
set -euo pipefail
REPO=$(cd "$(dirname "$0")" && pwd)
DEST="$REPO/home"

# Paths relative to $HOME. Directories are copied whole, minus the excludes below.
INCLUDE=(
    .profile
    .bashrc
    .config/macshell
    .config/sway/config
    .config/sway/config-fx
    .config/sway/macshell-settings.conf
    .config/waybar
    .config/swaync
    .config/swaylock
    .config/foot
    .config/cava
    .config/wofi
    .config/wlogout
    .config/gtk-3.0/bookmarks
    .config/mimeapps.list
    .config/Thunar/accels.scm
    .config/Thunar/uca.xml
    .config/xfce4/xfconf/xfce-perchannel-xml/thunar.xml
    .local/bin/macshell
    .local/bin/macshell-send
    .local/bin/macshell-battery
    .local/bin/macshell-micmute
    .local/bin/swayfx
    .local/share/applications/dev.macshell.Settings.desktop
    .local/share/applications/dev.macshell.TaskManager.desktop
    .local/share/applications/dev.macshell.PhotoBooth.desktop
    .local/share/applications/zen.desktop
    .local/share/applications/tidal-hifi.desktop
    .local/share/applications/org.vinegarhq.Sober.desktop
    .local/share/icons/hicolor/512x512/apps/tidal-hifi.png
    .local/share/macboot
    Pictures/Wallpapers
)
# Never copied: backups, caches, Claude Code settings.
EXCLUDE=( '*.bak' '*.bak-*' '*.orig*' '__pycache__' '*.pyc' '.claude' )

rm -rf "$DEST"
mkdir -p "$DEST"
find_excludes=()
for e in "${EXCLUDE[@]}"; do find_excludes+=( -name "$e" -prune -o ); done

for p in "${INCLUDE[@]}"; do
    src="$HOME/$p"
    [ -e "$src" ] || { echo "skip (missing): $p"; continue; }
    if [ -d "$src" ]; then
        (cd "$HOME" && find "$p" "${find_excludes[@]}" \( -type f -o -type l \) -print) | while read -r f; do
            mkdir -p "$(dirname "$DEST/$f")"
            cp -P --preserve=mode "$HOME/$f" "$DEST/$f"   # -P keeps symlinks (swaync/mode.css)
        done
    else
        install -D -m "$(stat -c %a "$src")" "$src" "$DEST/$p"
    fi
done

# Scrub: home path -> @HOME@ (install.sh puts the real one back), user name -> @USER@.
grep -rlI -e "$HOME" -e "$USER" "$DEST" 2>/dev/null | while read -r f; do
    sed -i -e "s|$HOME|@HOME@|g" -e "s|\b$USER\b|@USER@|g" "$f"
done

# SwayFX: re-create the patch from the local source tree against pristine upstream.
SWAYFX_SRC="$HOME/.local/src/swayfx"
if [ -f "$SWAYFX_SRC/meson.build" ]; then
    ver=$(grep -m1 -oP "version: '\K[0-9.]+" "$SWAYFX_SRC/meson.build")
    tmp=$(mktemp -d)
    mkdir -p "$tmp/a" "$tmp/b"
    curl -fsSL "https://github.com/WillPower3309/swayfx/archive/refs/tags/$ver.tar.gz" | tar xz -C "$tmp/a" --strip-components=1
    (cd "$SWAYFX_SRC" && find . -path ./build -prune -o -path ./subprojects -prune -o -name '*.orig*' -prune \
        -o -type f -print | cpio -pdm --quiet "$tmp/b")
    (cd "$tmp" && diff -ruN -x build -x subprojects -x '*.orig*' a b > "$REPO/swayfx/macshell.patch") || true
    rm -rf "$tmp"
    echo "SwayFX $ver patch: $(grep -c '^diff' "$REPO/swayfx/macshell.patch") files."
fi

# Safety net: refuse if anything personal is left.
if grep -rnI -e "$HOME" -e "\b$USER\b" -e '@gmail' "$DEST"; then
    echo "!! personal info left in the files above, fix before committing" >&2
    exit 1
fi
echo "Synced $(find "$DEST" -type f | wc -l) files into home/."
