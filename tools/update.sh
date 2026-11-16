#!/usr/bin/env bash
# Update every pinned library to its newest release -- safely.
#
#   bash tools/update.sh
#
# What it does:
#   1. re-resolves requirements.lock to the newest versions (with hashes)
#   2. installs exactly those into the dev venv
#   3. regenerates the third-party licence list
#   4. runs the whole test suite
# If the tests fail, everything is rolled back to the previous lock and
# nothing changes. If they pass: rebuild the Flatpak
# (bash packaging/flatpak/build-flatpak.sh) and commit.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
PY=.venv/bin/python
[ -x "$PY" ] || { echo "No dev venv -- see CLAUDE.md > Environment to rebuild it."; exit 1; }

sync_venv() {
    "$PY" -m pip install -q --require-hashes -r requirements.lock
    "$PY" -m pip install -q --no-deps -e .
}

cp requirements.lock requirements.lock.bak
cp cloud2section/resources/THIRD_PARTY_LICENSES.md THIRD_PARTY_LICENSES.md.bak
restore() {
    echo ""; echo "!! Update failed -- rolling back to the previous versions."
    mv requirements.lock.bak requirements.lock
    mv THIRD_PARTY_LICENSES.md.bak cloud2section/resources/THIRD_PARTY_LICENSES.md
    sync_venv || true
    exit 1
}
trap restore ERR

echo "== Resolving newest versions =="
"$PY" -m pip install -q --upgrade uv
"$PY" -m uv pip compile pyproject.toml --extra gui --universal --python-version 3.13 \
    --generate-hashes --no-header -q --upgrade -o requirements.lock

if diff -q requirements.lock requirements.lock.bak >/dev/null; then
    rm requirements.lock.bak THIRD_PARTY_LICENSES.md.bak
    echo "Already up to date -- nothing to do."
    exit 0
fi

echo "== Changes =="
diff <(grep -E '^[A-Za-z0-9_.-]+==' requirements.lock.bak) \
     <(grep -E '^[A-Za-z0-9_.-]+==' requirements.lock) | grep -E '^[<>]' || true

echo "== Installing into the dev venv =="
sync_venv
"$PY" tools/gen_licenses.py

echo "== Running tests =="
QT_QPA_PLATFORM=offscreen "$PY" -m pytest tests/ -q -W ignore::DeprecationWarning

trap - ERR
rm requirements.lock.bak THIRD_PARTY_LICENSES.md.bak
echo ""
echo "Update OK (every licence is still a recognised open-source one)."
echo "Next: rebuild (bash packaging/flatpak/build-flatpak.sh) and commit."
