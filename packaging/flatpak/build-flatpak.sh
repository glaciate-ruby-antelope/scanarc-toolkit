#!/usr/bin/env bash
# Build a self-contained Flatpak bundle of ScanArc toolkit.
#
#   bash packaging/flatpak/build-flatpak.sh
#
# Output: ScanArc-toolkit-<version>.flatpak in the repo root — copy it to any Linux
# machine and install with:  flatpak install --user ScanArc-toolkit-<version>.flatpak
#
# Prerequisite (once, on the build machine):  sudo dnf install -y flatpak-builder
set -euo pipefail

APP_ID="com.scanarc.Cloud2Section"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
MANIFEST="$SCRIPT_DIR/$APP_ID.yaml"
RUNTIME_VERSION="26.08"   # keep equal to runtime-version in the manifest

cd "$PROJECT_ROOT"

# Version: rust-gui/Cargo.toml (sync_metainfo.py checks rust-cli agrees).
VERSION="$(sed -n 's/^version = "\(.*\)"$/\1/p' rust-gui/Cargo.toml | head -1)"
BUNDLE="$PROJECT_ROOT/ScanArc-toolkit-$VERSION.flatpak"

echo "=== ScanArc toolkit Flatpak builder (v$VERSION) ==="

# Never ship a build the tests reject: the engine, the command line (with the
# 903 recorded cases, see rust-cli/tests/golden.rs) and the desktop app, and
# licence lists that match the locked crates. Skipped only when Rust is not
# installed on this machine (e.g. building on a second computer).
CARGO="$(command -v cargo || echo "$HOME/.cargo/bin/cargo")"
if [ -x "$CARGO" ]; then
    echo "--- Running tests ---"
    for crate in rust rust-cli rust-gui; do
        PATH="$(dirname "$CARGO"):$PATH" "$CARGO" test -q --release --locked --manifest-path "$crate/Cargo.toml" \
            || { echo "ERROR: $crate tests failed -- not building."; exit 1; }
    done
    PATH="$(dirname "$CARGO"):$PATH" python3 -I tools/gen_licenses.py --check \
        || { echo "ERROR: licence lists are out of date (run tools/gen_licenses.py) -- not building."; exit 1; }
fi

# No personal or client data in what is built and pushed (tools/check_private.py).
python3 -I tools/check_private.py --all \
    || { echo "ERROR: personal or client data in the repository -- not building."; exit 1; }

# Gentle reminder when the pinned libraries haven't been refreshed for a while.
LOCK_AGE_DAYS=$(( ( $(date +%s) - $(stat -c %Y rust-gui/Cargo.lock) ) / 86400 ))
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

# --runtime-repo: a double-click install (GNOME Software, Discover) fetches
# the runtime from Flathub by itself.
flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
    "$REPO_DIR" "$BUNDLE" "$APP_ID"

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
echo "  flatpak install --user --reinstall \"ScanArc-toolkit-$VERSION.flatpak\""
echo ""
echo "Run the GUI:"
echo "  flatpak run $APP_ID"
echo ""
echo "Run the CLI:"
echo "  flatpak run --command=cloud2section $APP_ID run project.toml"
