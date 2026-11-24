#!/usr/bin/env bash
# Update every pinned library to its newest release -- safely.
#
#   bash tools/update.sh
#
# What it does:
#   1. re-resolves requirements.lock (Python) and the Cargo.lock of rust/
#      (native core), rust-cli/ (c2s) and rust-gui/ (desktop app) to the newest
#      compatible versions (all pin exact versions + checksums)
#   2. installs exactly those into the dev venv, rebuilds the Rust parts
#   3. regenerates the third-party licence list (+ Rust licence texts)
#   4. runs the whole test suite twice, with the native core and without it,
#      and the desktop app's own tests
# If anything fails, everything is rolled back to the previous locks and
# nothing changes. If it passes: rebuild the Flatpak
# (bash packaging/flatpak/build-flatpak.sh) and commit.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PY=.venv/bin/python
[ -x "$PY" ] || { echo "No dev venv -- see CLAUDE.md > Environment to rebuild it."; exit 1; }
export PATH="$HOME/.cargo/bin:$PATH"
HAVE_RUST=0
if command -v cargo >/dev/null 2>&1 && [ -x .venv/bin/maturin ]; then HAVE_RUST=1; fi

LIC=cloud2section/resources/THIRD_PARTY_LICENSES.md
LIC_RUST=cloud2section/resources/THIRD_PARTY_LICENSES_RUST.txt
BACKUPS=(requirements.lock rust/Cargo.lock rust-cli/Cargo.lock rust-gui/Cargo.lock "$LIC" "$LIC_RUST")

build_rust() {
    [ "$HAVE_RUST" = 1 ] || return 0
    VIRTUAL_ENV="$PWD/.venv" .venv/bin/maturin develop --release -q -m rust/Cargo.toml
    cargo build --release -q --manifest-path rust-cli/Cargo.toml
    cargo build --release -q --manifest-path rust-gui/Cargo.toml
    # gen_licenses.py reads the crate sources offline; a build skips test-only ones
    cargo fetch -q --locked --target x86_64-unknown-linux-gnu --manifest-path rust-gui/Cargo.toml
}

sync_venv() {
    "$PY" -m pip install -q --require-hashes -r requirements.lock
    "$PY" -m pip install -q --no-deps -e .
    build_rust
}

for f in "${BACKUPS[@]}"; do cp "$f" "$f.bak"; done
drop_backups() { for f in "${BACKUPS[@]}"; do rm -f "$f.bak"; done; }
restore() {
    echo ""; echo "!! Update failed -- rolling back to the previous versions."
    for f in "${BACKUPS[@]}"; do mv "$f.bak" "$f"; done
    sync_venv || true
    exit 1
}
trap restore ERR

echo "== Resolving newest versions =="
"$PY" -m pip install -q --upgrade uv
"$PY" -m uv pip compile pyproject.toml --extra gui --universal --python-version 3.13 \
    --generate-hashes --no-header -q --upgrade -o requirements.lock
if [ "$HAVE_RUST" = 1 ]; then
    rustup update stable >/dev/null 2>&1 || echo "  (rustup update skipped)"
    cargo update -q --manifest-path rust/Cargo.toml
    cargo update -q --manifest-path rust-cli/Cargo.toml
    cargo update -q --manifest-path rust-gui/Cargo.toml
else
    echo "  (no Rust toolchain -- Rust crates not updated; see docs/rust-migration.md)"
fi

if diff -q requirements.lock requirements.lock.bak >/dev/null \
   && diff -q rust/Cargo.lock rust/Cargo.lock.bak >/dev/null \
   && diff -q rust-cli/Cargo.lock rust-cli/Cargo.lock.bak >/dev/null \
   && diff -q rust-gui/Cargo.lock rust-gui/Cargo.lock.bak >/dev/null; then
    drop_backups
    echo "Already up to date -- nothing to do."
    exit 0
fi

echo "== Changes =="
diff <(grep -E '^[A-Za-z0-9_.-]+==' requirements.lock.bak) \
     <(grep -E '^[A-Za-z0-9_.-]+==' requirements.lock) | grep -E '^[<>]' || true
for lock in rust/Cargo.lock rust-cli/Cargo.lock rust-gui/Cargo.lock; do
    diff <(grep -A1 '^name = ' "$lock.bak" | grep -v '^--') \
         <(grep -A1 '^name = ' "$lock" | grep -v '^--') | grep -E '^[<>]' || true
done

echo "== Installing into the dev venv (+ rebuilding the native core) =="
sync_venv
"$PY" tools/gen_licenses.py

echo "== Running tests (native core) =="
QT_QPA_PLATFORM=offscreen "$PY" -m pytest tests/ -q -W ignore::DeprecationWarning
echo "== Running tests (pure numpy) =="
CLOUD2SECTION_NO_RUST=1 QT_QPA_PLATFORM=offscreen "$PY" -m pytest tests/ -q -W ignore::DeprecationWarning
if [ "$HAVE_RUST" = 1 ]; then
    echo "== Running tests (desktop app) =="
    (cd rust-gui && cargo test --release -q)
fi

trap - ERR
drop_backups
echo ""
echo "Update OK (every licence is still a recognised open-source one)."
echo "Next: rebuild (bash packaging/flatpak/build-flatpak.sh) and commit."
