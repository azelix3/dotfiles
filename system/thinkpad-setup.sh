#!/bin/sh
# ThinkPad T14 Gen 3 (AMD Ryzen 6850U / Radeon 680M) tuning for Debian 13 + sway.
# Run once:  sudo sh system/thinkpad-setup.sh
set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo sh $0" >&2
    exit 1
fi

echo "==> Installing packages"
apt-get update
# - pipewire-audio: PipeWire sound server (replaces PulseAudio, adds Bluetooth audio)
# - alsa-utils: mixer tools; cava: audio visualizer used by the taskbar
# - power-profiles-daemon: battery/balanced/performance profiles (drives amd-pstate EPP)
# - fwupd: Lenovo BIOS/firmware updates through LVFS
# - libglib2.0-bin: gsettings (dark mode, icon/cursor theme for GTK apps)
# - systemd-zram-generator: compressed swap in RAM
# - xdg-desktop-portal-wlr/-gtk: screen sharing and file pickers on sway
apt-get install -y pipewire-audio pipewire-pulse wireplumber pipewire-alsa libspa-0.2-bluetooth \
    alsa-utils cava power-profiles-daemon fwupd libglib2.0-bin dconf-gsettings-backend \
    systemd-zram-generator xdg-desktop-portal-wlr xdg-desktop-portal-gtk
apt-get remove -y pulseaudio pulseaudio-module-bluetooth 2>/dev/null || true

echo "==> Power profiles"
systemctl enable --now power-profiles-daemon
powerprofilesctl set balanced || true

echo "==> zram swap (zstd, up to half of RAM)"
cat > /etc/systemd/zram-generator.conf <<'EOF'
[zram0]
zram-size = min(ram / 2, 8192)
compression-algorithm = zstd
EOF
cat > /etc/sysctl.d/99-zram.conf <<'EOF'
# Tuned for swap on zram (values used by Fedora/ChromeOS)
vm.swappiness = 180
vm.page-cluster = 0
vm.watermark_boost_factor = 0
vm.watermark_scale_factor = 125
EOF
systemctl daemon-reload
systemctl start systemd-zram-setup@zram0.service || true
sysctl --system >/dev/null

echo "==> Battery charge limit (start charging below 75%, stop at 80%)"
# Keeps the battery healthy when mostly plugged in. To charge to 100% for a trip:
#   echo 100 | sudo tee /sys/class/power_supply/BAT0/charge_control_end_threshold
# To disable permanently: sudo systemctl disable thinkpad-charge-threshold
cat > /etc/systemd/system/thinkpad-charge-threshold.service <<'EOF'
[Unit]
Description=ThinkPad battery charge thresholds
After=multi-user.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'echo 75 > /sys/class/power_supply/BAT0/charge_control_start_threshold; echo 80 > /sys/class/power_supply/BAT0/charge_control_end_threshold'

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now thinkpad-charge-threshold.service

echo "==> Firmware updates available from Lenovo (LVFS)"
fwupdmgr refresh --force >/dev/null 2>&1 || true
fwupdmgr get-updates 2>/dev/null || echo "(no firmware updates listed)"

echo
echo "Done. Firmware updates (if listed above) can be installed with: sudo fwupdmgr update"
