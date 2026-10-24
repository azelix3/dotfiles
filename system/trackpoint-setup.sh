#!/bin/sh
# Smoother TrackPoint: raise its report rate from 100 to 200 per second (the PS/2 maximum),
# now and on every boot (udev rule). Run as root:  sudo system/trackpoint-setup.sh   (--undo to revert)
set -e
RULE=/etc/udev/rules.d/90-trackpoint-rate.rules
if [ "$(id -u)" != 0 ]; then echo "Run with sudo: sudo $0 $*"; exit 1; fi
if [ "$1" = "--undo" ]; then
    rm -f "$RULE"
    udevadm control --reload
    for d in /sys/bus/serio/devices/*; do
        [ "$(cat "$d/protocol" 2>/dev/null)" = "TPPS/2" ] && echo 100 > "$d/rate"
    done
    echo "TrackPoint back to 100 reports/s."
    exit 0
fi
cat > "$RULE" <<'RULES'
# macshell: smoother TrackPoint (200 reports per second instead of 100)
ACTION=="add|change", SUBSYSTEM=="serio", ATTR{protocol}=="TPPS/2", ATTR{rate}="200"
RULES
udevadm control --reload
for d in /sys/bus/serio/devices/*; do
    if [ "$(cat "$d/protocol" 2>/dev/null)" = "TPPS/2" ]; then
        echo 200 > "$d/rate"
        echo "TrackPoint $(basename "$d"): $(cat "$d/rate") reports/s"
    fi
done
