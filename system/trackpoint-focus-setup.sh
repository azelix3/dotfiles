#!/bin/sh
# TrackPoint window switching: push the stick towards a window to focus it (the cursor no longer moves
# with the stick; buttons and middle-button scrolling still work). Installs a small system service.
# Run as root from your user:  sudo system/trackpoint-focus-setup.sh      (--undo removes it)
# The service is a root-owned copy of ~/.config/macshell/trackpoint_focus.py (never the user's file),
# reads only your macshell settings.json, has no network access, and writes only /run/macshell.
set -e
[ "$(id -u)" = 0 ] || { echo "Run with sudo: sudo $0 $*"; exit 1; }
DEST=/usr/local/lib/macshell/trackpoint_focus.py
UNIT=/etc/systemd/system/macshell-trackpoint.service
# the earlier inertia (glide) version is replaced by this one
if [ -f /etc/systemd/system/macshell-trackpoint-glide.service ]; then
    systemctl disable --now macshell-trackpoint-glide.service 2>/dev/null || true
    rm -f /etc/systemd/system/macshell-trackpoint-glide.service /usr/local/lib/macshell/trackpoint_glide.py
fi
if [ "$1" = "--undo" ]; then
    systemctl disable --now macshell-trackpoint.service 2>/dev/null || true
    rm -f "$UNIT" "$DEST"
    systemctl daemon-reload
    echo "TrackPoint window switching removed: the stick moves the cursor again."
    exit 0
fi
[ -n "$SUDO_USER" ] || { echo "Run it with sudo from your user account: sudo $0"; exit 1; }
USER_HOME=$(getent passwd "$SUDO_USER" | cut -d: -f6)
SRC="$USER_HOME/.config/macshell/trackpoint_focus.py"
[ -f "$SRC" ] || { echo "Not found: $SRC"; exit 1; }
install -D -o root -g root -m 0644 "$SRC" "$DEST"
cat > "$UNIT" <<UNITEOF
[Unit]
Description=macshell TrackPoint window switching

[Service]
ExecStart=/usr/bin/python3 -I $DEST $USER_HOME/.config/macshell/settings.json
Restart=always
RestartSec=2
RuntimeDirectory=macshell
RuntimeDirectoryMode=0755
NoNewPrivileges=yes
PrivateNetwork=yes
ProtectSystem=strict
ProtectHome=read-only
PrivateTmp=yes

[Install]
WantedBy=multi-user.target
UNITEOF
systemctl daemon-reload
systemctl enable macshell-trackpoint.service
systemctl restart macshell-trackpoint.service
sleep 1
systemctl --no-pager --lines=5 status macshell-trackpoint.service | head -8
echo "Done. Push the TrackPoint towards a window to focus it. Options: System Settings > Trackpad > TrackPoint."
