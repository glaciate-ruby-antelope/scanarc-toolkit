#!/usr/bin/env python3
"""Regenerate cloud2section/resources/THIRD_PARTY_LICENSES.md from requirements.lock
(Python packages) and the Cargo.lock of rust/, rust-cli/ and rust-gui/ (the
Rust crates compiled into the app), plus THIRD_PARTY_LICENSES_RUST.txt with
those crates' full licence texts (a compiled crate ships no dist-info
folder, so MIT/Apache notices must be reproduced here). Needs `cargo` for
the Rust part (dependency graph via `cargo metadata --locked`).

Lists every third-party package the app ships with (name, pinned version,
licence, project URL), read from the metadata of the packages installed in
the CURRENT interpreter -- run it from the dev venv after syncing it to the
lock (tools/update.sh does both). Output is deterministic (no dates), so a
test can check it never drifts from the lock (tests/test_licenses.py).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOCK = ROOT / "requirements.lock"
OUT = ROOT / "cloud2section" / "resources" / "THIRD_PARTY_LICENSES.md"
OUT_RUST_TEXTS = ROOT / "cloud2section" / "resources" / "THIRD_PARTY_LICENSES_RUST.txt"
CARGO_MANIFEST = ROOT / "rust" / "Cargo.toml"
# The native core, the command-line tool `c2s` and the desktop app (which
# link each other as path dependencies -- our own code, not credited).
CARGO_MANIFESTS = [CARGO_MANIFEST, ROOT / "rust-cli" / "Cargo.toml",
                   ROOT / "rust-gui" / "Cargo.toml"]
# Some crates (egui, accesskit, ...) publish no licence file. Where Apache-2.0
# is one of their licences its standard text is all that is needed.
APACHE = ROOT / "tools" / "licences" / "Apache-2.0.txt"
# Fonts of other people's work inside our source or inside a crate whose own
# licence file doesn't cover them: (name, licence, text, url).
EMBEDDED = [("Hack font", "MIT AND Bitstream-Vera",
             ROOT / "rust-gui" / "assets" / "Hack-Regular.txt",
             "https://github.com/source-foundry/Hack"),
            ("Cantarell font (inside sctk-adwaita, the Wayland title bar)", "OFL-1.1",
             ROOT / "tools" / "licences" / "Cantarell-Regular.txt",
             "https://gitlab.gnome.org/GNOME/cantarell-fonts")]

# Things inside a wheel that carry their own, different licence.
BUNDLED = {
    "pyqt6-qt6": "Bundles the Qt 6 libraries (The Qt Company) under LGPL-3.0; "
                 "Qt source: https://download.qt.io/official_releases/qt/",
    "pye57": "Bundles libE57Format (Boost Software License 1.0) and "
             "Xerces-C++ (Apache-2.0).",
    "shapely": "Bundles GEOS (LGPL-2.1).",
    "lazrs": "Python bindings for laz-rs (Rust LAZ implementation, MIT/Apache-2.0).",
    "ifcopenshell": "Bundles Open CASCADE Technology (LGPL-2.1 with exception) "
                    "and other geometry libraries; see the project's own notices.",
    "numpy": "Bundles OpenBLAS (BSD-3-Clause) and libgfortran (GPL with runtime exception).",
}


def locked() -> list[tuple[str, str]]:
    pins = re.findall(r"^([A-Za-z0-9_.\-]+)==([^\s\;]+)", LOCK.read_text(), re.M)
    return sorted({(n.lower().replace("_", "-"), v) for n, v in pins})


# Open-source licence families we accept without a human look. Anything
# else makes this script fail, so tools/update.sh rolls the update back.
OPEN_SOURCE = re.compile(
    r"MIT|BSD|Apache|LGPL|GPL|PSF|MPL|ISC|Zlib|CC0|Boost|BSL-1\.0|Unlicense"
    r"|Unicode-3\.0|OFL-1\.1", re.I)


def all_open(expr: str) -> bool:
    """Every part of "A AND B" must be open source: one free part must not
    hide the other (egui's font pack is "MIT AND ... AND Ubuntu-font-1.0")."""
    return all(OPEN_SOURCE.search(part) for part in re.split(r"\bAND\b", expr))


def licence_of(md) -> str:
    expr = md.get("License-Expression")
    if expr:
        return expr
    lic = (md.get("License") or "").strip()
    if lic and "\n" not in lic and len(lic) < 60:
        return lic
    cls = [c.split("::")[-1].strip() for c in md.get_all("Classifier") or []
           if c.startswith("License ::")]
    return ", ".join(cls) or "see package"


def url_of(md) -> str:
    urls = {}
    for u in md.get_all("Project-URL") or []:
        k, _, v = u.partition(",")
        urls[k.strip().lower()] = v.strip()
    for key in ("homepage", "source", "repository", "source code", "github", "documentation"):
        if key in urls:
            return urls[key]
    return md.get("Home-page") or next(iter(urls.values()), "")


def _cargo() -> str:
    found = shutil.which("cargo") or os.path.expanduser("~/.cargo/bin/cargo")
    if not os.path.exists(found):
        sys.exit("cargo not found -- needed to list the Rust crates (install rustup, "
                 "see docs/rust-migration.md)")
    return found


def rust_crates() -> list[dict]:
    """Every crate reachable from the shipped Rust (c2s_core and the `c2s`
    CLI) through NORMAL (non-build, non-dev) dependency edges on x86_64
    Linux (proc-macro crates included, conservatively). Our own path crates
    (no registry source) are skipped."""
    found: dict[tuple[str, str], dict] = {}
    for manifest in CARGO_MANIFESTS:
        out = subprocess.run(
            [_cargo(), "metadata", "--locked", "--offline", "--format-version", "1",
             "--filter-platform", "x86_64-unknown-linux-gnu",
             "--manifest-path", str(manifest)],
            check=True, capture_output=True, text=True,
        ).stdout
        meta = json.loads(out)
        pkgs = {p["id"]: p for p in meta["packages"]}
        nodes = {n["id"]: n for n in meta["resolve"]["nodes"]}
        seen, stack = set(), [meta["resolve"]["root"]]
        while stack:
            for dep in nodes[stack.pop()]["deps"]:
                if any(k["kind"] is None for k in dep["dep_kinds"]) and dep["pkg"] not in seen:
                    seen.add(dep["pkg"])
                    stack.append(dep["pkg"])
        for pid in seen:
            p = pkgs[pid]
            if p.get("source") is None:          # our own path crate (c2s_core)
                continue
            found[(p["name"], p["version"])] = {
                "name": p["name"], "version": p["version"],
                "license": p.get("license") or "see crate",
                "url": p.get("repository") or p.get("homepage") or "",
                "dir": Path(p["manifest_path"]).parent,
            }
    return sorted(found.values(), key=lambda c: (c["name"], c["version"]))


_LICENCE_FILE = re.compile(r"^(LICEN[CS]E|COPYING|NOTICE|UNLICENSE)", re.I)


def render_rust_texts(crates: list[dict]) -> str:
    """Full licence texts, identical texts grouped (most crates share the
    same MIT/Apache-2.0 files)."""
    groups: dict[str, list[str]] = {}
    for c in crates:
        files = sorted(f for f in c["dir"].iterdir() if f.is_file() and _LICENCE_FILE.match(f.name))
        if not files and "Apache-2.0" in c["license"]:
            files = [APACHE]
        if not files:
            sys.exit(f"No licence file found in crate {c['name']} {c['version']} -- needs a human look")
        for f in files:
            text = f.read_text(encoding="utf-8", errors="replace").strip() + "\n"
            groups.setdefault(text, []).append(f"{c['name']} {c['version']} ({f.name})")
    for name, _lic, path, _url in EMBEDDED:
        text = path.read_text(encoding="utf-8").strip() + "\n"
        groups.setdefault(text, []).append(f"{name} ({path.name})")
    parts = [
        "Licence texts of the Rust crates and fonts compiled into cloud2section's",
        "native core (c2s_core), command-line tool (c2s) and desktop app. Generated",
        "by tools/gen_licenses.py from the Cargo.lock of rust/, rust-cli/ and",
        "rust-gui/ -- do not edit by hand.",
        "",
    ]
    for text, users in sorted(groups.items(), key=lambda kv: kv[1][0]):
        parts += ["=" * 76, "Used by: " + ", ".join(users), "=" * 76, "", text]
    return "\n".join(parts)


def render(crates: list[dict] | None = None) -> str:
    lines = [
        "# Third-party software used by cloud2section",
        "",
        "cloud2section itself is free software under the **AGPL-3.0-or-later**",
        "(see `LICENSE`). It is built on the open-source packages below, with",
        "thanks to their authors. All of these licences are compatible with",
        "distributing the combined application under the AGPL-3.0.",
        "",
        "Each package's full licence text and copyright notices ship inside the",
        "application, next to the package itself (its `*.dist-info` folder).",
        "",
        "This file is generated by `tools/gen_licenses.py` from `requirements.lock`",
        "-- do not edit it by hand.",
        "",
        "| Package | Version | Licence | Project |",
        "|---|---|---|---|",
    ]
    notes = []
    missing = []
    unknown = []
    for name, version in locked():
        try:
            md = metadata.metadata(name)
        except metadata.PackageNotFoundError:
            missing.append(name)
            continue
        lic = licence_of(md)
        if not OPEN_SOURCE.search(lic):
            unknown.append(f"{md['Name']} ({lic})")
        lines.append(f"| {md['Name']} | {version} | {lic} | {url_of(md)} |")
        if name in BUNDLED:
            notes.append(f"- **{md['Name']}**: {BUNDLED[name]}")
    if missing:
        sys.exit("Not installed in this interpreter (sync the venv to the lock "
                 "first): " + ", ".join(missing))
    if unknown:
        sys.exit("Licence not recognised as open source -- needs a human look "
                 "before shipping: " + ", ".join(unknown))
    lines += [
        "",
        "## Components bundled inside those packages",
        "",
        *notes,
        "",
    ]
    if crates:
        unknown_rust = [f"{c['name']} ({c['license']})" for c in crates
                        if not all_open(c["license"])]
        if unknown_rust:
            sys.exit("Rust crate licence not recognised as open source -- needs a "
                     "human look before shipping: " + ", ".join(unknown_rust))
        lines += [
            "## Native core (Rust crates)",
            "",
            "Compiled into the native core `c2s_core`, the command-line tool `c2s` and",
            "the desktop app (from the `Cargo.lock` of `rust/`, `rust-cli/`, `rust-gui/`).",
            "Their full licence texts are in `THIRD_PARTY_LICENSES_RUST.txt`, next",
            "to this file.",
            "",
            "| Crate | Version | Licence | Project |",
            "|---|---|---|---|",
            *[f"| {c['name']} | {c['version']} | {c['license']} | {c['url']} |" for c in crates],
            "",
            "## Fonts",
            "",
            *[f"- **{n}** ({lic}) -- {url}" for n, lic, _p, url in EMBEDDED],
            "",
        ]
    lines += [
        "## Runtime",
        "",
        "- **Python** (PSF-2.0) -- https://www.python.org/",
        "- **Rust** standard library, compiled into `c2s_core` and `c2s` (MIT OR Apache-2.0)",
        "  -- https://www.rust-lang.org/",
        "- **Freedesktop SDK / Platform** (Flatpak runtime; many licences, mostly",
        "  MIT/LGPL) -- https://freedesktop-sdk.io/",
        "",
    ]
    return "\n".join(lines)


if __name__ == "__main__":
    crates = rust_crates()
    text = render(crates)
    rust_text = render_rust_texts(crates)
    if "--check" in sys.argv:
        ok = (OUT.exists() and OUT.read_text() == text
              and OUT_RUST_TEXTS.exists() and OUT_RUST_TEXTS.read_text() == rust_text)
        sys.exit(0 if ok else
                 "THIRD_PARTY_LICENSES*.{md,txt} out of date -- run tools/gen_licenses.py")
    OUT.write_text(text)
    OUT_RUST_TEXTS.write_text(rust_text)
    print(f"wrote {OUT.relative_to(ROOT)} and {OUT_RUST_TEXTS.relative_to(ROOT)}")
