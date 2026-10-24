# ~/.profile: executed by the command interpreter for login shells.
# This file is not read by bash(1), if ~/.bash_profile or ~/.bash_login
# exists.
# see /usr/share/doc/bash/examples/startup-files for examples.
# the files are located in the bash-doc package.

# the default umask is set in /etc/profile; for setting the umask
# for ssh logins, install and configure the libpam-umask package.
#umask 022

# if running bash
if [ -n "$BASH_VERSION" ]; then
    # include .bashrc if it exists
    if [ -f "$HOME/.bashrc" ]; then
	. "$HOME/.bashrc"
    fi
fi

# set PATH so it includes user's private bin if it exists
if [ -d "$HOME/bin" ] ; then
    PATH="$HOME/bin:$PATH"
fi

# set PATH so it includes user's private bin if it exists
if [ -d "$HOME/.local/bin" ] ; then
    PATH="$HOME/.local/bin:$PATH"
fi

# --- macOS-style desktop autostart -------------------------------------------
# tty1 auto-logs in at boot; start SwayFX there and open it on the lock screen.
# If SwayFX dies within 15 s (crash), fall back to plain sway; if that also fails,
# stay on this console instead of looping. Other consoles (Ctrl+Alt+F2...) are untouched.
if [ -z "$WAYLAND_DISPLAY" ] && [ "$(tty)" = /dev/tty1 ]; then
    export MACSHELL_LOCK_ON_LOGIN=1
    mkdir -p "$HOME/.cache"
    for wm in "$HOME/.local/bin/swayfx" sway; do
        command -v "$wm" >/dev/null 2>&1 || continue
        started=$(date +%s)
        "$wm" >"$HOME/.cache/sway-session.log" 2>&1
        [ $(( $(date +%s) - started )) -ge 15 ] && exit 0   # normal logout: back to the lock screen
        echo "$wm exited right after starting; see ~/.cache/sway-session.log"
    done
    unset MACSHELL_LOCK_ON_LOGIN
fi
