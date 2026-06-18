#!/usr/bin/env bash
# cloud2section installer
# Run from the project root:  bash packaging/install.sh
# Or download and run standalone (installs from PyPI):  bash install.sh
set -euo pipefail

APP_NAME="cloud2section"
VENV_DIR="$HOME/.local/share/$APP_NAME/venv"
BIN_DIR="$HOME/.local/bin"
ICON_DIR="$HOME/.local/share/icons/hicolor/scalable/apps"
DESKTOP_DIR="$HOME/.local/share/applications"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

echo "=== cloud2section installer ==="

# --- Detect Python 3.11+ ---
PYTHON=""
PYVER=""
for py in python3.14 python3.13 python3.12 python3.11 python3; do
    if command -v "$py" &>/dev/null; then
        PYVER=$("$py" -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')" 2>/dev/null || true)
        MAJOR="${PYVER%%.*}"
        MINOR="${PYVER##*.}"
        if [ "${MAJOR:-0}" -ge 3 ] && [ "${MINOR:-0}" -ge 11 ]; then
            PYTHON="$py"
            break
        fi
    fi
done

if [ -z "$PYTHON" ]; then
    echo "ERROR: Python 3.11+ is required but not found."
    echo "Install Python 3.11 or newer and retry."
    exit 1
fi
echo "Python: $PYTHON ($PYVER)"

# --- Create or reuse venv ---
mkdir -p "$(dirname "$VENV_DIR")"
if [ ! -d "$VENV_DIR" ]; then
    echo "Creating venv at $VENV_DIR ..."
    "$PYTHON" -m venv "$VENV_DIR"
else
    echo "Reusing existing venv at $VENV_DIR"
fi

# --- Install package ---
"$VENV_DIR/bin/pip" install -q --upgrade pip

if [ -f "$PROJECT_ROOT/pyproject.toml" ] && grep -q 'name = "cloud2section"' "$PROJECT_ROOT/pyproject.toml"; then
    echo "Installing from local source: $PROJECT_ROOT"
    "$VENV_DIR/bin/pip" install -q -e "$PROJECT_ROOT[gui]"
else
    echo "Installing cloud2section[gui] from PyPI ..."
    "$VENV_DIR/bin/pip" install -q --upgrade "cloud2section[gui]"
fi

# --- Wrapper scripts in ~/.local/bin ---
mkdir -p "$BIN_DIR"

cat > "$BIN_DIR/cloud2section" <<EOF
#!/usr/bin/env bash
exec "$VENV_DIR/bin/cloud2section" "\$@"
EOF
chmod +x "$BIN_DIR/cloud2section"

cat > "$BIN_DIR/cloud2section-ui" <<EOF
#!/usr/bin/env bash
exec "$VENV_DIR/bin/cloud2section-ui" "\$@"
EOF
chmod +x "$BIN_DIR/cloud2section-ui"

echo "Wrappers: $BIN_DIR/cloud2section  $BIN_DIR/cloud2section-ui"

# --- Icon ---
mkdir -p "$ICON_DIR"
cat > "$ICON_DIR/cloud2section.svg" <<'SVGEOF'
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
  <path d="M18 44 C10 44 6 38 6 32 C6 26 10 22 16 21 C17 14 23 8 32 8 C40 8 46 14 48 20 C54 21 58 26 58 32 C58 38 54 44 46 44 Z" fill="#5b9bd5"/>
  <line x1="2" y1="30" x2="62" y2="30" stroke="#e07020" stroke-width="3.5" stroke-linecap="round"/>
  <circle cx="22" cy="25" r="2" fill="white" opacity="0.7"/>
  <circle cx="30" cy="22" r="2" fill="white" opacity="0.7"/>
  <circle cx="38" cy="25" r="2" fill="white" opacity="0.7"/>
  <circle cx="26" cy="37" r="2" fill="white" opacity="0.7"/>
  <circle cx="35" cy="38" r="2" fill="white" opacity="0.7"/>
  <circle cx="42" cy="35" r="2" fill="white" opacity="0.7"/>
</svg>
SVGEOF
echo "Icon: $ICON_DIR/cloud2section.svg"

# --- Desktop entry ---
mkdir -p "$DESKTOP_DIR"
cat > "$DESKTOP_DIR/cloud2section.desktop" <<EOF
[Desktop Entry]
Name=cloud2section
Comment=X-ray sections from LiDAR point clouds, for FreeCAD
Exec=$BIN_DIR/cloud2section-ui %f
Icon=cloud2section
Type=Application
Categories=Graphics;Science;Engineering;
MimeType=application/toml;
StartupNotify=true
EOF
chmod 644 "$DESKTOP_DIR/cloud2section.desktop"
echo "Desktop entry: $DESKTOP_DIR/cloud2section.desktop"

# --- Refresh caches ---
if command -v update-desktop-database &>/dev/null; then
    update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true
fi
if command -v gtk-update-icon-cache &>/dev/null; then
    gtk-update-icon-cache -f -t "$HOME/.local/share/icons/hicolor" 2>/dev/null || true
fi

echo ""
echo "Done! cloud2section is installed."
echo "  Launch from the GNOME app menu (search 'cloud2section')"
echo "  Or run: cloud2section-ui [project.toml]"

if [[ ":$PATH:" != *":$BIN_DIR:"* ]]; then
    echo ""
    echo "  NOTE: $BIN_DIR is not in your PATH."
    echo "  Add this line to ~/.bashrc then open a new terminal:"
    echo "    export PATH=\"\$HOME/.local/bin:\$PATH\""
fi
