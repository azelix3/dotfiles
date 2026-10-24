#!/bin/sh
# macOS-style boot: hidden GRUB menu (+ themed menu when opened), Apple-logo splash,
# and auto-login on tty1 straight into the locked SwayFX desktop.
# Run once:  sudo sh system/macboot-setup.sh      Undo:  sudo sh system/macboot-setup.sh --undo
set -e
USER_NAME=${SUDO_USER:?run with sudo from your user account}
USER_HOME=$(getent passwd "$USER_NAME" | cut -d: -f6)
STAGE=$USER_HOME/.local/share/macboot
AUTOLOGIN=/etc/systemd/system/getty@tty1.service.d/autologin.conf

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo sh $0" >&2
    exit 1
fi

if [ "$1" = "--undo" ]; then
    [ -f /etc/default/grub.bak-macboot ] && cp /etc/default/grub.bak-macboot /etc/default/grub
    [ -f /etc/grub.d/10_linux.bak-macboot ] && cp /etc/grub.d/10_linux.bak-macboot /etc/grub.d/10_linux
    rm -f "$AUTOLOGIN"
    plymouth-set-default-theme bgrt 2>/dev/null || true
    update-initramfs -u
    update-grub
    systemctl daemon-reload
    echo "Restored the previous boot setup."
    exit 0
fi

echo "==> Installing Plymouth (boot splash)"
apt-get install -y plymouth plymouth-label

echo "==> Boot splash theme"
rm -rf /usr/share/plymouth/themes/macos
cp -r "$STAGE/plymouth/macos" /usr/share/plymouth/themes/macos
chown -R root:root /usr/share/plymouth/themes/macos
plymouth-set-default-theme macos
# Load the GPU driver early so the splash shows at native resolution
grep -qx amdgpu /etc/initramfs-tools/modules || echo amdgpu >> /etc/initramfs-tools/modules

echo "==> GRUB theme + hidden menu"
rm -rf /boot/grub/themes/macos
mkdir -p /boot/grub/themes
cp -r "$STAGE/grub/macos" /boot/grub/themes/macos
[ -f /etc/default/grub.bak-macboot ] || cp /etc/default/grub /etc/default/grub.bak-macboot
set_grub() {
    if grep -q "^#\?$1=" /etc/default/grub; then
        sed -i "s|^#\?$1=.*|$1=$2|" /etc/default/grub
    else
        echo "$1=$2" >> /etc/default/grub
    fi
}
set_grub GRUB_TIMEOUT_STYLE hidden          # hold Shift or press Esc during boot to show the menu
set_grub GRUB_TIMEOUT 1
set_grub GRUB_THEME '"/boot/grub/themes/macos/theme.txt"'
set_grub GRUB_GFXMODE 1920x1200,auto
set_grub GRUB_GFXPAYLOAD_LINUX keep
set_grub GRUB_CMDLINE_LINUX_DEFAULT '"quiet splash loglevel=3 rd.udev.log_level=3 vt.global_cursor_default=0"'
# Don't print "Loading Linux ..." / "Loading initial ramdisk ..." over the splash
[ -f /etc/grub.d/10_linux.bak-macboot ] || cp /etc/grub.d/10_linux /etc/grub.d/10_linux.bak-macboot
sed -i 's/^quiet_boot="0"/quiet_boot="1"/' /etc/grub.d/10_linux

echo "==> Auto-login on tty1 (the desktop then opens on the lock screen)"
mkdir -p "$(dirname "$AUTOLOGIN")"
cat > "$AUTOLOGIN" <<EOF
[Service]
ExecStart=
ExecStart=-/sbin/agetty -o '-p -f -- \\\\u' --noclear --skip-login --nonewline --noissue --autologin $USER_NAME %I \$TERM
EOF
systemctl daemon-reload

echo "==> Rebuilding initramfs and GRUB config"
update-initramfs -u
update-grub

echo
echo "Done. Reboot to see it. Hold Shift or press Esc right after the Lenovo logo to open the boot menu."
echo "To undo everything: sudo sh $0 --undo"
