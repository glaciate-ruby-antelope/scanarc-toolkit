#!/usr/bin/env python3
"""Read-only report: is anything cloud2section is built on out of date?

    .venv/bin/python tools/check_updates.py

Checks (changes nothing):
  1. pinned libraries in requirements.lock vs the newest releases on PyPI
  2. the Flatpak runtime in the manifest: end-of-life? newer one available?
  3. the dev venv's Python vs the newest stable Python uv knows about
  4. the Rust crates of rust/, rust-cli/ and rust-gui/ (`cargo update --dry-run`) and the
     Rust toolchain (`rustup check`) -- skipped when Rust isn't installed

Ends with one summary line starting "UP TO DATE" or "UPDATES AVAILABLE".
To apply library updates safely (tests gate, auto-rollback): tools/update.sh
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
MANIFEST = ROOT / "packaging" / "flatpak" / "com.scanarc.Cloud2Section.yaml"
COMPILE = ["pip", "compile", "pyproject.toml", "--extra", "gui", "--universal",
           "--python-version", "3.13", "--generate-hashes", "--no-header", "-q"]


def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, cwd=ROOT, **kw)


def pins(text: str) -> dict[str, str]:
    return {n.lower(): v for n, v in re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\;]+)", text, re.M)}


def check_libraries() -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "new.lock"
        r = run([sys.executable, "-m", "uv", *COMPILE, "--upgrade", "-o", str(out)])
        if r.returncode != 0:
            print("  (could not query PyPI: " + (r.stderr.strip().splitlines() or ["?"])[-1] + ")")
            return []
        new = pins(out.read_text())
    old = pins(LOCK.read_text())
    return [f"{n} {old.get(n, '(new)')} -> {v}" for n, v in sorted(new.items()) if old.get(n) != v]


def check_runtime() -> list[str]:
    cur = re.search(r"runtime-version:\s*'?([\d.]+)", MANIFEST.read_text()).group(1)
    notes = []
    r = run(["flatpak", "remote-info", "--user", "flathub", f"org.freedesktop.Platform//{cur}"])
    if "End-of-life" in r.stdout:
        notes.append(f"Flatpak runtime {cur} is END-OF-LIFE (no more security fixes)")
    r = run(["flatpak", "remote-ls", "--user", "flathub", "--runtime", "--all", "--columns=ref"])
    branches = sorted(set(re.findall(r"org\.freedesktop\.Platform/x86_64/(\d\d\.08)\b", r.stdout)))
    if branches and branches[-1] > cur:
        notes.append(f"Flatpak runtime {cur} -> {branches[-1]} available")
    return notes


def check_python() -> list[str]:
    r = run([sys.executable, "-m", "uv", "python", "list", "--only-downloads"])
    stable = sorted({tuple(map(int, m)) for m in
                     re.findall(r"cpython-(\d+)\.(\d+)\.\d+-linux-x86_64-gnu\b", r.stdout)})
    if stable and stable[-1] > sys.version_info[:2]:
        new = ".".join(map(str, stable[-1]))
        return [f"Python {sys.version_info[0]}.{sys.version_info[1]} -> {new} exists (dev venv only; "
                f"informational -- switch only once every library, pye57 last, ships a {new} wheel)"]
    return []


def _rust_tool(name: str) -> str | None:
    found = shutil.which(name) or os.path.expanduser(f"~/.cargo/bin/{name}")
    return found if os.path.exists(found) else None


def check_rust() -> list[str]:
    cargo, rustup = _rust_tool("cargo"), _rust_tool("rustup")
    if not cargo:
        return []
    notes = []
    seen = set()
    for manifest in ("rust/Cargo.toml", "rust-cli/Cargo.toml", "rust-gui/Cargo.toml"):
        r = run([cargo, "update", "--dry-run", "--manifest-path", manifest])
        if r.returncode != 0:
            print("  (could not query crates.io: " + (r.stderr.strip().splitlines() or ["?"])[-1] + ")")
        for m in re.finditer(r"Updating (\S+) v(\S+) -> v(\S+)", r.stderr):
            if m.groups() not in seen:
                seen.add(m.groups())
                notes.append(f"crate {m.group(1)} {m.group(2)} -> {m.group(3)}")
    if rustup:
        r = run([rustup, "check"])
        notes += [f"Rust toolchain: {line.strip()}" for line in r.stdout.splitlines()
                  if "update available" in line.lower()]
    return notes


def main() -> None:
    age_days = int((time.time() - LOCK.stat().st_mtime) / 86400)
    print(f"cloud2section update check  (requirements.lock last changed {age_days} day(s) ago)")
    sections = [("Libraries", check_libraries()), ("Flatpak runtime", check_runtime()),
                ("Python", check_python()), ("Rust (native core, c2s, desktop app)", check_rust())]
    total = 0
    for title, items in sections:
        if title != "Python":
            total += len(items)
        print(f"\n{title}:")
        for it in items:
            print(f"  - {it}")
        if not items:
            print("  ok")
    print()
    print(f"UPDATES AVAILABLE: {total} item(s). Libraries: run tools/update.sh" if total
          else "UP TO DATE")


if __name__ == "__main__":
    main()
