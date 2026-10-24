# macshell sway rice (Debian 13)

macOS Tahoe-style desktop on SwayFX: `macshell` (Python GTK3 + layer-shell: taskbar, Spotlight,
Launchpad, Control Center, Notification Center, lock screen, Settings, Task Manager, Photo Booth),
Waybar as the menu bar, WhiteSur theme, patched SwayFX (animations + native traffic lights).
Tuned for a ThinkPad T14 Gen 3 AMD with a French AZERTY keyboard.

## Restore on a fresh Debian 13

```sh
sudo apt install git
git clone git@github.com:<you>/dotfiles.git ~/dotfiles   # private repo: SSH key or token needed
cd ~/dotfiles
./install.sh            # everything; or e.g. ./install.sh dotfiles themes
./install.sh --list     # the steps
```

Then reboot. The `system` step asks before each root script (`system/*.sh`); skip the ThinkPad
or TrackPoint ones on other hardware. Every root script that changes boot has an `--undo`.

## Save changes

```sh
cd ~/dotfiles && ./sync.sh && git add -A && git commit -m "update" && git push
```

`sync.sh` copies the files listed in its `INCLUDE` list from `$HOME` (no `.bak` files, caches or
Claude settings), replaces your home path / user name with `@HOME@` / `@USER@`, and refuses to
finish if anything personal is left. Add new files to `INCLUDE` when the rice grows.

## Layout

| Path | What |
| --- | --- |
| `home/` | files copied into `$HOME` |
| `packages.txt` | apt packages |
| `swayfx/` | `macshell.patch` against SwayFX 0.5.1 + `build.sh` |
| `system/` | root setup scripts (packages, services, PAM, GRUB/Plymouth, auto-login, TrackPoint) |
| `extra/` | Firefox/Zen prefs, Tidal config, Claude Desktop apt key |

Not stored (personal): profile picture, fingerprints, Wi-Fi/Bluetooth pairings, browser
profiles, app logins and history.
