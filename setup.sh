#!/bin/bash
# Set up this folder on a new machine: the venv (insthub from ../insthub when it is there) and the launcher.
#
#   ./setup.sh              venv, packages, then the app-list entry and the desktop icon
#   ./setup.sh --launcher   only the app-list entry and the desktop icon (again after the folder moved)
#
# Writes only to this folder, ~/.local/share/applications and the desktop folder; no sudo.
set -euo pipefail
ROOT="$(cd "$(dirname "$(readlink -f "$0")")" && pwd)"
cd "$ROOT"

APP_ID=scopes-gui        # = app.setDesktopFileName() and the WM_CLASS in scopes_gui/__main__.py: they must match

install_launcher() {
    chmod +x run.sh
    local apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    local entry="$APP_ID.desktop"
    local desktop_dir
    desktop_dir="$(xdg-user-dir DESKTOP 2>/dev/null || echo "$HOME/Desktop")"
    mkdir -p "$apps"
    cat > "$apps/$entry" <<DESKTOP
[Desktop Entry]
Type=Application
Name=Oscilloscopes
Comment=Live traces and settings of the lab's Rigol and Siglent oscilloscopes, on insthub
Exec="$ROOT/run.sh"
Path=$ROOT
Icon=$ROOT/docs/icon.svg
Terminal=false
Categories=Science;Engineering;
Keywords=scope;oscilloscope;rigol;siglent;insthub;
StartupWMClass=$APP_ID
DESKTOP
    chmod +x "$apps/$entry"
    command -v update-desktop-database >/dev/null && update-desktop-database -q "$apps" || true
    # xdg-user-dir answers $HOME when there is no desktop folder
    if [ "$desktop_dir" != "$HOME" ] && [ -d "$desktop_dir" ]; then
        cp "$apps/$entry" "$desktop_dir/$entry"
        chmod +x "$desktop_dir/$entry"
        # GNOME only launches desktop icons that are marked trusted.
        gio set "$desktop_dir/$entry" metadata::trusted true 2>/dev/null || true
    fi
    echo ">> launcher installed: $apps/$entry"
    echo ">> to keep it in the dock: Activities, type Oscilloscopes, right-click, Pin to Dash"
}

if [ "${1:-}" != "--launcher" ]; then
    command -v uv >/dev/null || { echo "uv is needed (https://docs.astral.sh/uv/)" >&2; exit 1; }
    [ -x .venv/bin/python ] || uv venv .venv
    if [ -d ../insthub ]; then
        # One install takes one address per package: the checkout overrides the repository pyproject.toml names.
        uv pip install -p .venv/bin/python -r requirements.txt --override <(echo "-e $(cd ../insthub && pwd)[gui]")
    else
        uv pip install -p .venv/bin/python -r requirements.txt
    fi
fi
install_launcher
