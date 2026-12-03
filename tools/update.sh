#!/usr/bin/env bash
# Update every pinned library to its newest release -- safely.
#
#   bash tools/update.sh
#
# What it does:
#   1. updates the Rust toolchain and re-resolves the Cargo.lock of rust/
#      (render engine), rust-cli/ (c2s) and rust-gui/ (desktop app) to the
#      newest compatible versions (all pin exact versions + checksums)
#   2. rebuilds, regenerates the third-party licence list (+ licence texts)
#   3. runs every test: the engine, the command line with its recorded cases,
#      and the desktop app
# If anything fails, everything is rolled back to the previous locks and
# nothing changes. If it passes: rebuild the Flatpak
# (bash packaging/flatpak/build-flatpak.sh) and commit.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
export PATH="$HOME/.cargo/bin:$PATH"
command -v cargo >/dev/null 2>&1 || { echo "No Rust toolchain -- install rustup first."; exit 1; }

CRATES=(rust rust-cli rust-gui)
# Libraries kept at a version on purpose (reason in docs/known-issues.md)
HOLD=("e57@0.11.14")
LIC=resources/THIRD_PARTY_LICENSES.md
LIC_RUST=resources/THIRD_PARTY_LICENSES_RUST.txt
BACKUPS=(rust/Cargo.lock rust-cli/Cargo.lock rust-gui/Cargo.lock "$LIC" "$LIC_RUST")

build() {
    for c in "${CRATES[@]}"; do cargo build --release -q --manifest-path "$c/Cargo.toml"; done
    # gen_licenses.py reads the crate sources offline; a build skips test-only ones
    cargo fetch -q --locked --target x86_64-unknown-linux-gnu --manifest-path rust-gui/Cargo.toml
}

for f in "${BACKUPS[@]}"; do cp "$f" "$f.bak"; done
drop_backups() { for f in "${BACKUPS[@]}"; do rm -f "$f.bak"; done; }
restore() {
    echo ""; echo "!! Update failed -- rolling back to the previous versions."
    for f in "${BACKUPS[@]}"; do mv "$f.bak" "$f"; done
    build || true
    exit 1
}
trap restore ERR

echo "== Resolving newest versions =="
rustup update stable >/dev/null 2>&1 || echo "  (rustup update skipped)"
for c in "${CRATES[@]}"; do
    cargo update -q --manifest-path "$c/Cargo.toml"
    for h in "${HOLD[@]}"; do
        if grep -q "^name = \"${h%@*}\"" "$c/Cargo.lock"; then
            cargo update -q --manifest-path "$c/Cargo.toml" -p "${h%@*}" --precise "${h#*@}"
        fi
    done
done

if diff -q rust/Cargo.lock rust/Cargo.lock.bak >/dev/null \
   && diff -q rust-cli/Cargo.lock rust-cli/Cargo.lock.bak >/dev/null \
   && diff -q rust-gui/Cargo.lock rust-gui/Cargo.lock.bak >/dev/null; then
    drop_backups
    echo "Already up to date -- nothing to do."
    exit 0
fi

echo "== Changes =="
for lock in rust/Cargo.lock rust-cli/Cargo.lock rust-gui/Cargo.lock; do
    diff <(grep -A1 '^name = ' "$lock.bak" | grep -v '^--') \
         <(grep -A1 '^name = ' "$lock" | grep -v '^--') | grep -E '^[<>]' || true
done

echo "== Rebuilding =="
build
python3 -I tools/gen_licenses.py

echo "== Running tests =="
for c in "${CRATES[@]}"; do cargo test --release -q --locked --manifest-path "$c/Cargo.toml"; done

trap - ERR
drop_backups
echo ""
echo "Update OK (every licence is still a recognised open-source one)."
echo "Next: rebuild (bash packaging/flatpak/build-flatpak.sh) and commit."
