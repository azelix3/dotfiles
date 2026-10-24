#!/bin/sh
# macOS-style lock screen (macshell) with fingerprint unlock, and plain Linux boot text.
# Run once:  sudo sh system/lockscreen-setup.sh
set -e

if [ "$(id -u)" -ne 0 ]; then
    echo "Run with sudo: sudo sh $0" >&2
    exit 1
fi

echo "==> Installing lock screen + fingerprint support"
# gir1.2-gtksessionlock-0.1: secure Wayland locking (ext-session-lock) from Python
# python3-pam: password check; fprintd: fingerprint service (Goodix reader)
# libpam-fprintd: fingerprint for sudo / console logins too
apt-get install -y gir1.2-gtksessionlock-0.1 python3-pam fprintd libpam-fprintd accountsservice

echo "==> PAM rule for the lock screen"
# Password only: the lock screen talks to fprintd itself, in parallel with typing.
cat > /etc/pam.d/macshell-lock <<'EOF'
# macshell lock screen: password check only (fingerprint is handled by the app via fprintd)
auth     required  pam_unix.so
account  required  pam_unix.so
EOF

echo "==> PAM rule for swaylock (fallback locker): password only"
cat > /etc/pam.d/swaylock <<'EOF2'
auth required pam_unix.so
account required pam_unix.so
EOF2

echo "==> Fingerprint for sudo and console logins"
pam-auth-update --enable fprintd

echo "==> Boot: no splash, normal Linux boot text"
sed -i 's|^GRUB_CMDLINE_LINUX_DEFAULT=.*|GRUB_CMDLINE_LINUX_DEFAULT="quiet"|' /etc/default/grub
[ -f /etc/grub.d/10_linux.bak-macboot ] && cp /etc/grub.d/10_linux.bak-macboot /etc/grub.d/10_linux
update-grub

echo
echo "Done. Now enroll a finger (as your normal user, not root):  fprintd-enroll"
