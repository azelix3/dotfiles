#!/usr/bin/env bash
# Restore the macOS-style SwayFX rice ("macshell") on a fresh Debian 13 install.
#
#   ./install.sh              run every step (asks for sudo when needed)
#   ./install.sh dotfiles     run only some steps (see STEPS below)
#   ./install.sh --list       show the steps
#
# Run as your normal user, from inside the cloned repo. Safe to re-run: existing files
# are moved to ~/.dotfiles-backup-<date>/ before being replaced.
set -euo pipefail
REPO=$(cd "$(dirname "$0")" && pwd)
BACKUP="$HOME/.dotfiles-backup-$(date +%Y%m%d-%H%M%S)"

STEPS=(packages dotfiles themes swayfx apps stt system)
declare -A HELP=(
    [packages]="apt packages from packages.txt (+ enables non-free-firmware)"
    [dotfiles]="copy home/ into \$HOME (configs, macshell, scripts, wallpapers, boot assets)"
    [themes]="WhiteSur GTK theme, icons and cursors from upstream"
    [swayfx]="download, patch and build SwayFX into ~/.local/opt/swayfx"
    [apps]="Zen browser, Tidal-hifi, Flatpak/Flathub + Sober, Claude Code/Desktop, Discord"
    [stt]="Whisper venv for Ask Claude voice dictation"
    [system]="root setup scripts: ThinkPad tuning, services, lock screen/PAM, boot, TrackPoint"
)

say()  { printf '\n\033[1;34m==> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!! %s\033[0m\n' "$*" >&2; }
ask()  { local r; read -r -p "$1 [Y/n] " r; [[ -z $r || $r =~ ^[Yy] ]]; }

step_packages() {
    say "Enabling non-free-firmware and installing packages"
    if ! grep -qE '^deb .* non-free-firmware' /etc/apt/sources.list 2>/dev/null; then
        sudo sed -i -E '/^deb(-src)? /{/non-free-firmware/!s/$/ non-free-firmware/}' /etc/apt/sources.list
    fi
    sudo apt-get update
    # shellcheck disable=SC2046
    sudo apt-get install -y $(sed 's/#.*//' "$REPO/packages.txt")
    sudo apt-get remove -y pulseaudio pulseaudio-module-bluetooth 2>/dev/null || true
    xdg-user-dirs-update || true
}

step_dotfiles() {
    say "Installing dotfiles into $HOME (old files go to $BACKUP)"
    (cd "$REPO/home" && find . \( -type f -o -type l \) -printf '%P\n') | while read -r f; do
        dst="$HOME/$f"
        if [ -e "$dst" ] || [ -L "$dst" ]; then
            mkdir -p "$(dirname "$BACKUP/$f")"
            mv "$dst" "$BACKUP/$f"
        fi
        mkdir -p "$(dirname "$dst")"
        cp -P --preserve=mode "$REPO/home/$f" "$dst"
        # put the real home path / user name back (sync.sh replaced them)
        if [ -f "$dst" ] && [ ! -L "$dst" ] && grep -qI -e '@HOME@' -e '@USER@' "$dst" 2>/dev/null; then
            sed -i -e "s|@HOME@|$HOME|g" -e "s|@USER@|$USER|g" "$dst"
        fi
    done
    chmod +x "$HOME"/.local/bin/* 2>/dev/null || true
    mkdir -p "$HOME/Pictures/Screenshots" "$HOME/.cache/macshell"
    # Tidal: no tray icon (the taskbar's Now Playing replaces it)
    if [ ! -f "$HOME/.config/tidal-hifi/config.json" ]; then
        install -D -m 644 "$REPO/extra/tidal-hifi-config.json" "$HOME/.config/tidal-hifi/config.json"
    fi
    update-desktop-database "$HOME/.local/share/applications" 2>/dev/null || true
    gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
    firefox_prefs
}

firefox_prefs() {
    # Hide Firefox's own window buttons (sway draws macOS traffic lights). Needs an existing profile.
    local found=0 d
    for d in "$HOME"/.config/mozilla/firefox/*.default* "$HOME"/.mozilla/firefox/*.default*; do
        [ -d "$d" ] || continue
        cp "$REPO/extra/firefox-user.js" "$d/user.js"; found=1
    done
    [ $found = 1 ] || warn "No Firefox profile yet: open Firefox once, then run: ./install.sh firefox"
}
step_firefox() { firefox_prefs; }

step_themes() {
    say "WhiteSur GTK theme, icons and cursors"
    local tmp; tmp=$(mktemp -d)
    git clone --depth 1 https://github.com/vinceliuice/WhiteSur-gtk-theme.git "$tmp/gtk"
    git clone --depth 1 https://github.com/vinceliuice/WhiteSur-icon-theme.git "$tmp/icons"
    git clone --depth 1 https://github.com/vinceliuice/WhiteSur-cursors.git "$tmp/cursors"
    (cd "$tmp/gtk" && ./install.sh -o normal -c dark -c light)
    (cd "$tmp/icons" && ./install.sh)
    (cd "$tmp/cursors" && ./install.sh)
    rm -rf "$tmp"
}

step_swayfx() {
    say "Building SwayFX with the macshell patches (takes a few minutes)"
    bash "$REPO/swayfx/build.sh"
}

step_apps() {
    local tmp; tmp=$(mktemp -d)

    say "Zen browser -> ~/.local/opt/zen"
    curl -fL https://github.com/zen-browser/desktop/releases/latest/download/zen.linux-x86_64.tar.xz -o "$tmp/zen.tar.xz"
    rm -rf "$HOME/.local/opt/zen"; mkdir -p "$HOME/.local/opt"
    tar xJf "$tmp/zen.tar.xz" -C "$HOME/.local/opt"
    cp "$REPO/extra/zen-macshell.js" "$HOME/.local/opt/zen/defaults/pref/macshell.js"
    xdg-settings set default-web-browser zen.desktop 2>/dev/null || true

    say "Tidal-hifi -> ~/.local/opt/tidal-hifi"
    local url
    url=$(curl -fsSL https://api.github.com/repos/Mastermindzh/tidal-hifi/releases/latest \
        | grep -oE 'https://[^"]*/tidal-hifi-[0-9.]+\.tar\.gz' | head -1)
    curl -fL "$url" -o "$tmp/tidal.tar.gz"
    rm -rf "$HOME/.local/opt/tidal-hifi"; mkdir -p "$HOME/.local/opt/tidal-hifi"
    tar xzf "$tmp/tidal.tar.gz" -C "$HOME/.local/opt/tidal-hifi" --strip-components=1
    ln -sf "$HOME/.local/opt/tidal-hifi/tidal-hifi" "$HOME/.local/bin/tidal-hifi"

    say "Flathub (user) + Sober (Roblox)"
    flatpak remote-add --user --if-not-exists flathub https://dl.flathub.org/repo/flathub.flatpakrepo
    if ask "Install Sober (Roblox)?"; then flatpak install --user -y flathub org.vinegarhq.Sober; fi

    if ask "Install Claude Code (CLI, used by the Ask Claude widget)?"; then
        curl -fsSL https://claude.ai/install.sh | bash
    fi
    if ask "Install Claude Desktop (apt repo)?"; then
        sudo install -m 644 "$REPO/extra/claude-desktop-archive-keyring.asc" /usr/share/keyrings/
        echo "deb [arch=amd64,arm64 signed-by=/usr/share/keyrings/claude-desktop-archive-keyring.asc] https://downloads.claude.ai/claude-desktop/apt/stable stable main" \
            | sudo tee /etc/apt/sources.list.d/claude-desktop.list >/dev/null
        sudo apt-get update && sudo apt-get install -y claude-desktop
    fi
    if ask "Install Discord?"; then
        curl -fL "https://discord.com/api/download?platform=linux&format=deb" -o "$tmp/discord.deb"
        sudo apt-get install -y "$tmp/discord.deb"
    fi
    rm -rf "$tmp"
}

step_stt() {
    say "Whisper speech-to-text venv (~/.local/share/macshell/stt, ~1 GB with the model)"
    local venv="$HOME/.local/share/macshell/stt"
    rm -rf "$venv"
    python3 -m venv --without-pip "$venv"      # Debian has no python3-venv pip by default
    curl -fsSL https://bootstrap.pypa.io/get-pip.py | "$venv/bin/python" -
    "$venv/bin/pip" install faster-whisper
    # download the 'small' model now instead of on first dictation
    "$venv/bin/python" -c "from faster_whisper import WhisperModel; import os; \
WhisperModel('small', device='cpu', compute_type='int8', download_root=os.path.expanduser('~/.local/share/macshell/stt-models'))"
}

step_system() {
    say "System setup (sudo)"
    local s
    for s in thinkpad-setup daily-driver-setup macboot-setup lockscreen-setup trackpoint-setup trackpoint-focus-setup; do
        if ask "Run system/$s.sh?"; then sudo sh "$REPO/system/$s.sh"; fi
    done
    echo "Fingerprint: enroll later in System Settings > Lock Screen (or run fprintd-enroll)."
}

main() {
    [ "$(id -u)" -ne 0 ] || { echo "Run as your normal user, not root (sudo is used when needed)."; exit 1; }
    if [ "${1:-}" = --list ] || [ "${1:-}" = -h ]; then
        for s in "${STEPS[@]}"; do printf '  %-9s %s\n' "$s" "${HELP[$s]}"; done
        printf '  %-9s %s\n' firefox "hide Firefox's window buttons (after Firefox made a profile)"
        exit 0
    fi
    local run=("$@"); [ ${#run[@]} -gt 0 ] || run=("${STEPS[@]}")
    for s in "${run[@]}"; do
        declare -F "step_$s" >/dev/null || { echo "Unknown step: $s (see --list)"; exit 1; }
    done
    sudo -v
    for s in "${run[@]}"; do "step_$s"; done

    say "Done"
    cat <<EOF
Log out, or reboot, to start the desktop:
  - with the system step's auto-login, tty1 starts SwayFX straight into the lock screen
  - otherwise log in on tty1 and run: swayfx   (plain 'sway' also works)
Not restored (personal): your profile picture (~/.face, set it in Settings > Users & Groups),
fingerprints, Wi-Fi/Bluetooth pairings, browser profiles, app logins.
EOF
}
main "$@"
