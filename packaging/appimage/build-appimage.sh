#!/usr/bin/env bash
# Build a single-file AppImage of ScanArc toolkit.
#
#   bash packaging/appimage/build-appimage.sh
#
# Output: ScanArc-toolkit-<version>-x86_64.AppImage in the repo root. Users
# mark it executable and double-click it; nothing is installed.
#
# The programs are compiled inside an Ubuntu 22.04 container (podman), so
# they need only glibc 2.35 and run on most current Linux systems; built on
# this Fedora they would refuse to start on older ones. The app links only
# glibc: OpenGL, Wayland/X11 and the file dialog (xdg portal) come from the
# user's system at run time, which is why nothing else is bundled.
#
# Prerequisite (once): podman (Fedora has it).
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$SCRIPT_DIR/../.." && pwd)"
APP_ID="com.scanarc.Cloud2Section"
WORK="$SCRIPT_DIR/.build"            # container caches, target dir, AppDir (git-ignored)

# Pinned tools, checked by SHA-256 (bump both together, deliberately).
IMAGE="docker.io/library/ubuntu:22.04"
APPIMAGETOOL_URL="https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage"
APPIMAGETOOL_SHA="ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0"
RUNTIME_URL="https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64"
RUNTIME_SHA="2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d"

cd "$PROJECT_ROOT"
VERSION="$(sed -n 's/^version = "\(.*\)"$/\1/p' rust-gui/Cargo.toml | head -1)"
OUT="$PROJECT_ROOT/ScanArc-toolkit-$VERSION-x86_64.AppImage"
# Same Rust as this machine, so the build matches what the tests ran on.
CARGO="$(command -v cargo || echo "$HOME/.cargo/bin/cargo")"
RUST_VERSION="$("$(dirname "$CARGO")/rustc" --version | awk '{print $2}')"

echo "=== ScanArc toolkit AppImage builder (v$VERSION, Rust $RUST_VERSION) ==="

# Same gate as the Flatpak: never ship a build the tests reject.
echo "--- Running tests ---"
for crate in rust rust-cli rust-gui; do
    PATH="$(dirname "$CARGO"):$PATH" "$CARGO" test -q --release --locked --manifest-path "$crate/Cargo.toml" \
        || { echo "ERROR: $crate tests failed -- not building."; exit 1; }
done
PATH="$(dirname "$CARGO"):$PATH" python3 -I tools/gen_licenses.py --check \
    || { echo "ERROR: licence lists are out of date (run tools/gen_licenses.py) -- not building."; exit 1; }
python3 -I tools/check_private.py --all \
    || { echo "ERROR: personal or client data in the repository -- not building."; exit 1; }

command -v podman >/dev/null || { echo "ERROR: podman not found: sudo dnf install -y podman"; exit 1; }

mkdir -p "$WORK/tools" "$WORK/rustup" "$WORK/cargo" "$WORK/target"
fetch() {  # url sha file
    if [ ! -f "$3" ] || ! echo "$2  $3" | sha256sum -c --quiet - 2>/dev/null; then
        curl -fsSL -o "$3" "$1"
    fi
    echo "$2  $3" | sha256sum -c --quiet - || { echo "ERROR: checksum mismatch for $1"; rm -f "$3"; exit 1; }
}
fetch "$APPIMAGETOOL_URL" "$APPIMAGETOOL_SHA" "$WORK/tools/appimagetool"
fetch "$RUNTIME_URL" "$RUNTIME_SHA" "$WORK/tools/runtime-x86_64"
chmod +x "$WORK/tools/appimagetool"

# --- Compile in the container (sources read-only; caches kept in $WORK) ---
echo "--- Compiling in $IMAGE ---"
podman run --rm --security-opt label=disable \
    -v "$PROJECT_ROOT:/src:ro" -v "$WORK:/work" \
    -e RUSTUP_HOME=/work/rustup -e CARGO_HOME=/work/cargo -e CARGO_TARGET_DIR=/work/target \
    -e RUST_VERSION="$RUST_VERSION" -e DEBIAN_FRONTEND=noninteractive \
    "$IMAGE" bash -euc '
        apt-get update -qq && apt-get install -y -qq curl ca-certificates build-essential pkg-config >/dev/null
        if [ ! -x /work/cargo/bin/rustup ]; then
            curl -fsSL https://sh.rustup.rs | sh -s -- -y -q --profile minimal --no-modify-path --default-toolchain none
        fi
        export PATH=/work/cargo/bin:$PATH
        rustup toolchain install --profile minimal "$RUST_VERSION"
        rustup default "$RUST_VERSION"
        cargo build -q --release --locked --manifest-path /src/rust-gui/Cargo.toml
    '

# --- Assemble the AppDir ---
APPDIR="$WORK/AppDir"
rm -rf "$APPDIR"
install -Dm755 "$WORK/target/release/cloud2section-ui" "$APPDIR/usr/bin/cloud2section-ui"
# the programs look in <prefix>/share/cloud2section/resources (commands.rs)
mkdir -p "$APPDIR/usr/share/cloud2section"
cp -r resources "$APPDIR/usr/share/cloud2section/resources"
install -Dm644 packaging/cloud2section.svg "$APPDIR/usr/share/icons/hicolor/scalable/apps/$APP_ID.svg"
install -Dm644 packaging/flatpak/$APP_ID.desktop "$APPDIR/usr/share/applications/$APP_ID.desktop"
install -Dm644 packaging/flatpak/$APP_ID.metainfo.xml "$APPDIR/usr/share/metainfo/$APP_ID.appdata.xml"
cp "$APPDIR/usr/share/applications/$APP_ID.desktop" "$APPDIR/"
cp packaging/cloud2section.svg "$APPDIR/$APP_ID.svg"
ln -s "$APP_ID.svg" "$APPDIR/.DirIcon"
# AppRun is the app itself; `<file>.AppImage --cli run project.toml` is the
# command line (the app's own --cli mode).
ln -s usr/bin/cloud2section-ui "$APPDIR/AppRun"

# Fail the build, not the user's first render, if anything is missing.
"$APPDIR/AppRun" --cli dump-layout tests/data/layout_fixture.json > /dev/null
(cd "$WORK" && "$APPDIR/AppRun" --cli init check /nonexistent.e57 > /dev/null && test -f check.toml && rm check.toml)

# --- Pack ---
rm -f "$OUT"
ARCH=x86_64 "$WORK/tools/appimagetool" --appimage-extract-and-run --no-appstream \
    --runtime-file "$WORK/tools/runtime-x86_64" "$APPDIR" "$OUT" > "$WORK/appimagetool.log" 2>&1 \
    || { cat "$WORK/appimagetool.log"; echo "ERROR: appimagetool failed"; exit 1; }

# The packed file must start and find its resources.
"$OUT" --cli dump-layout tests/data/layout_fixture.json > /dev/null

echo ""
echo "AppImage written to:"
echo "  $OUT"
