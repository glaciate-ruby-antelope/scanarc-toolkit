#!/usr/bin/env bash
# Build a self-contained Flatpak bundle of cloud2section.
#
#   bash packaging/flatpak/build-flatpak.sh
#
# Output: cloud2section-<version>.flatpak in the repo root — copy it to any Linux
# machine and install with:  flatpak install --user cloud2section-<version>.flatpak
#
# Prerequisite (once, on the build machine):  sudo dnf install -y flatpak-builder
set -euo pipefail

APP_ID="com.scanarc.Cloud2Section"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
MANIFEST="$SCRIPT_DIR/$APP_ID.yaml"
RUNTIME_VERSION="26.08"   # keep equal to runtime-version in the manifest

cd "$PROJECT_ROOT"

# Version from the package source of truth.
VERSION="$(python3 -c 'import re,pathlib; print(re.search(r"__version__ = \"([^\"]+)\"", pathlib.Path("cloud2section/__init__.py").read_text()).group(1))')"
BUNDLE="$PROJECT_ROOT/cloud2section-$VERSION.flatpak"

echo "=== cloud2section Flatpak builder (v$VERSION) ==="

# Never ship a build the tests reject (takes ~7 s). Skipped only when there
# is no dev venv on this machine (e.g. building on a second computer).
if [ -x .venv/bin/python ]; then
    # Rebuild the (not shipped) stage-2 Rust CLI first when Rust is
    # installed: its oracle tests (tests/test_rust_cli_*.py) compare it with
    # the Python code and must never run against a stale binary.
    if [ -x "$HOME/.cargo/bin/cargo" ] || command -v cargo >/dev/null 2>&1; then
        echo "--- Rebuilding rust-cli (oracle tests) ---"
        PATH="$HOME/.cargo/bin:$PATH" cargo build -q --release --manifest-path rust-cli/Cargo.toml \
            || { echo "ERROR: rust-cli failed to build -- not building."; exit 1; }
    fi
    echo "--- Running tests ---"
    # Test THIS checkout, whatever path the venv's editable install points at
    # (a venv synced from another machine has that machine's paths baked in,
    # and the tests' `python -m cloud2section` subprocesses then fail).
    export PYTHONPATH="$PROJECT_ROOT"
    QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests/ -q -W ignore::DeprecationWarning \
        || { echo "ERROR: tests failed -- not building."; exit 1; }
    # The Flatpak ships the native core, so both paths must pass.
    CLOUD2SECTION_NO_RUST=1 QT_QPA_PLATFORM=offscreen .venv/bin/python -m pytest tests/ -q -W ignore::DeprecationWarning \
        || { echo "ERROR: tests (numpy path) failed -- not building."; exit 1; }
    unset PYTHONPATH
fi

# Gentle reminder when the pinned libraries haven't been refreshed for a while.
LOCK_AGE_DAYS=$(( ( $(date +%s) - $(stat -c %Y requirements.lock) ) / 86400 ))
if [ "$LOCK_AGE_DAYS" -gt 60 ]; then
    echo "NOTE: libraries were last updated $LOCK_AGE_DAYS days ago -- consider: bash tools/update.sh"
fi

# Keep the AppStream <releases> list (what `flatpak list`/GNOME Software show
# as "the version") in sync with __version__ -- otherwise every rebuild keeps
# reporting whatever version was last hand-written into the metainfo.xml,
# even though the actual installed app content (and its own About dialog) is
# current. Idempotent: no-op when this version is already recorded.
python3 "$SCRIPT_DIR/sync_metainfo.py"

if ! command -v flatpak-builder >/dev/null 2>&1; then
    echo "ERROR: flatpak-builder not found. Install it with:"
    echo "  sudo dnf install -y flatpak-builder"
    exit 1
fi

# --- Flathub remote + runtime/sdk (user install, no root needed) ---
flatpak remote-add --if-not-exists --user flathub \
    https://flathub.org/repo/flathub.flatpakrepo
flatpak install --user -y flathub \
    "org.freedesktop.Platform//$RUNTIME_VERSION" \
    "org.freedesktop.Sdk//$RUNTIME_VERSION" \
    "org.freedesktop.Sdk.Extension.rust-stable//$RUNTIME_VERSION"

# --- Build into a local repo, then export a single-file bundle ---
BUILD_DIR="$SCRIPT_DIR/.build"
REPO_DIR="$SCRIPT_DIR/.repo"
STATE_DIR="$SCRIPT_DIR/.flatpak-builder"

# The single "cloud2section" module is a `type: dir` source over the whole
# working tree, so its cache checksum changes on virtually every edit during
# development -- flatpak-builder's module build cache (STATE_DIR) never
# actually gets reused here, it just accumulates uselessly. Reset it before
# each build; removing it is explicitly documented as safe (`man
# flatpak-builder`, CACHING section).
rm -rf "$STATE_DIR"

# The slow part users actually notice is flatpak-builder's own "Pruning
# cache" step at the end of the build -- that's an `ostree prune` of
# REPO_DIR, which (unlike STATE_DIR above) was never reset between builds,
# so its object store only ever grew, making every subsequent prune scan
# more history than the last (a real reported slowdown that got worse with
# every rebuild). Nothing here depends on REPO_DIR's prior history --
# `flatpak build-bundle` right below always exports a fresh, self-contained
# single-file bundle from whatever this run just built -- so reset it too:
# pruning a brand-new, empty repo is effectively instant.
rm -rf "$REPO_DIR"

flatpak-builder --user --force-clean --disable-cache \
    --state-dir="$STATE_DIR" --repo="$REPO_DIR" "$BUILD_DIR" "$MANIFEST"

flatpak build-bundle "$REPO_DIR" "$BUNDLE" "$APP_ID"

echo ""
echo "Bundle written to:"
echo "  $BUNDLE"

# --- Install/update on this machine so the script leaves you ready to run ---
if flatpak info --user "$APP_ID" >/dev/null 2>&1; then
    echo ""
    echo "Updating existing install..."
    flatpak install --user -y --reinstall "$BUNDLE"
else
    echo ""
    echo "Installing..."
    flatpak install --user -y "$BUNDLE"
fi

echo ""
echo "Done! Installed on this machine."
echo ""
echo "To update another machine, copy the bundle over and run:"
echo "  flatpak install --user --reinstall \"cloud2section-$VERSION.flatpak\""
echo ""
echo "Run the GUI:"
echo "  flatpak run $APP_ID"
echo ""
echo "Run the CLI:"
echo "  flatpak run --command=cloud2section $APP_ID run project.toml"
