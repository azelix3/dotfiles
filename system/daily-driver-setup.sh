#!/bin/sh
# Everyday apps and background services for the macOS-style sway desktop.
# Run once:  sudo sh system/daily-driver-setup.sh
set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo sh $0" >&2
    exit 1
fi

echo "==> Apps"
# Image Viewer, Document Viewer, Text Editor, Calculator, Videos, Archive Manager, Disk Utility
apt-get update
apt-get install -y loupe papers gnome-text-editor gnome-calculator celluloid mpv \
    file-roller thunar-archive-plugin gnome-disk-utility

echo "==> Background services"
# cliphist: clipboard history (Spotlight)   wlsunset: Night Shift   udiskie: auto-mount USB drives
# mate-polkit: password prompt when an app needs admin rights (e.g. changing the time zone)
apt-get install -y cliphist wlsunset udiskie mate-polkit xdg-user-dirs

echo "==> Files: thumbnails for videos, phones (MTP) and network shares in Thunar"
apt-get install -y ffmpegthumbnailer tumbler-plugins-extra gvfs-backends gvfs-fuse

echo "==> Fonts (all languages + colour emoji)"
apt-get install -y fonts-noto-core fonts-noto-cjk fonts-noto-color-emoji

echo "==> Printing"
apt-get install -y cups system-config-printer
[ -n "$SUDO_USER" ] && usermod -aG lpadmin "$SUDO_USER"

echo "==> Let Settings change the battery charge limit without sudo"
cat > /etc/udev/rules.d/90-macshell-charge-limit.rules <<'EOF'
# macshell Settings > Battery writes these (single-user laptop)
ACTION=="add|change", SUBSYSTEM=="power_supply", KERNEL=="BAT0", RUN+="/bin/chmod 0666 /sys%p/charge_control_start_threshold /sys%p/charge_control_end_threshold"
EOF
udevadm control --reload
udevadm trigger --subsystem-match=power_supply --action=change

echo
echo "Done."
