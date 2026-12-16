#!/usr/bin/env python3
"""Regenerate resources/THIRD_PARTY_LICENSES.md from the Cargo.lock of
rust/, rust-cli/ and rust-gui/ (every crate compiled into the app), plus
THIRD_PARTY_LICENSES_RUST.txt with those crates' full licence texts (a
compiled program carries no licence files of its own, so MIT/Apache notices
must be reproduced here). Needs `cargo` (dependency graph via `cargo metadata
--locked`). Standard library only.

Output is deterministic (no dates): `--check` fails when the files no longer
match the locks (build-flatpak.sh and tools/update.sh run it). A licence
outside the open-source list below fails too.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "resources" / "THIRD_PARTY_LICENSES.md"
OUT_RUST_TEXTS = ROOT / "resources" / "THIRD_PARTY_LICENSES_RUST.txt"
CARGO_MANIFEST = ROOT / "rust" / "Cargo.toml"
# The native core, the command-line tool `c2s` and the desktop app (which
# link each other as path dependencies -- our own code, not credited).
CARGO_MANIFESTS = [CARGO_MANIFEST, ROOT / "rust-cli" / "Cargo.toml",
                   ROOT / "rust-gui" / "Cargo.toml"]
# Some crates (egui, accesskit, ...) publish no licence file. Where Apache-2.0
# is one of their licences its standard text is all that is needed.
APACHE = ROOT / "tools" / "licences" / "Apache-2.0.txt"
# Other people's work inside our source (fonts, the web viewer's three.js) or inside a crate whose own
# licence file doesn't cover them: (name, licence, text, url).
EMBEDDED = [("Hack font", "MIT AND Bitstream-Vera",
             ROOT / "rust-gui" / "assets" / "Hack-Regular.txt",
             "https://github.com/source-foundry/Hack"),
            ("Cantarell font (inside sctk-adwaita, the Wayland title bar)", "OFL-1.1",
             ROOT / "tools" / "licences" / "Cantarell-Regular.txt",
             "https://gitlab.gnome.org/GNOME/cantarell-fonts"),
            ("three.js r160 (resources/web, the exported web viewer)", "MIT",
             ROOT / "tools" / "licences" / "three.js-LICENSE.txt",
             "https://github.com/mrdoob/three.js")]

# Open-source licence families we accept without a human look. Anything
# else makes this script fail, so tools/update.sh rolls the update back.
OPEN_SOURCE = re.compile(
    r"MIT|BSD|Apache|LGPL|GPL|PSF|MPL|ISC|Zlib|CC0|Boost|BSL-1\.0|Unlicense"
    r"|Unicode-3\.0|OFL-1\.1"
    # IJG: the Independent JPEG Group's free licence (FSF: free, GPL-compatible),
    # in jpeg-encoder (the panoramas' JPG export)
    r"|IJG", re.I)


def all_open(expr: str) -> bool:
    """Every part of "A AND B" must be open source: one free part must not
    hide the other (egui's font pack is "MIT AND ... AND Ubuntu-font-1.0")."""
    return all(OPEN_SOURCE.search(part) for part in re.split(r"\bAND\b", expr))


def _cargo() -> str:
    found = shutil.which("cargo") or os.path.expanduser("~/.cargo/bin/cargo")
    if not os.path.exists(found):
        sys.exit("cargo not found -- needed to list the Rust crates (install rustup, "
                 "see docs/rust-migration.md)")
    return found


def rust_crates() -> list[dict]:
    """Every crate reachable from the shipped Rust (c2s_core, `c2s` and the
    desktop app) through NORMAL (non-build, non-dev) dependency edges on x86_64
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
        "Licence texts of the Rust crates and fonts compiled into ScanArc toolkit's",
        "native core (c2s_core), command-line tool (c2s) and desktop app. Generated",
        "by tools/gen_licenses.py from the Cargo.lock of rust/, rust-cli/ and",
        "rust-gui/ -- do not edit by hand.",
        "",
    ]
    for text, users in sorted(groups.items(), key=lambda kv: kv[1][0]):
        parts += ["=" * 76, "Used by: " + ", ".join(users), "=" * 76, "", text]
    return "\n".join(parts)


def render(crates: list[dict]) -> str:
    unknown = [f"{c['name']} ({c['license']})" for c in crates if not all_open(c["license"])]
    if unknown:
        sys.exit("Rust crate licence not recognised as open source -- needs a "
                 "human look before shipping: " + ", ".join(unknown))
    return "\n".join([
        "# Third-party software used by ScanArc toolkit",
        "",
        "ScanArc toolkit itself is free software under the **AGPL-3.0-or-later**",
        "(see `LICENSE`). It is built on the open-source crates below, with",
        "thanks to their authors. All of these licences are compatible with",
        "distributing the combined application under the AGPL-3.0.",
        "",
        "This file is generated by `tools/gen_licenses.py` from the `Cargo.lock`",
        "of `rust/`, `rust-cli/` and `rust-gui/` -- do not edit it by hand.",
        "Their full licence texts are in `THIRD_PARTY_LICENSES_RUST.txt`, next",
        "to this file.",
        "",
        "## Rust crates",
        "",
        "Compiled into the render engine `c2s_core`, the command-line tool `c2s`",
        "and the desktop app.",
        "",
        "| Crate | Version | Licence | Project |",
        "|---|---|---|---|",
        *[f"| {c['name']} | {c['version']} | {c['license']} | {c['url']} |" for c in crates],
        "",
        "## Fonts",
        "",
        *[f"- **{n}** ({lic}) -- {url}" for n, lic, _p, url in EMBEDDED],
        "",
        "## Runtime",
        "",
        "- **Rust** standard library, compiled into every program (MIT OR Apache-2.0)",
        "  -- https://www.rust-lang.org/",
        "- **Freedesktop SDK / Platform** (Flatpak runtime; many licences, mostly",
        "  MIT/LGPL) -- https://freedesktop-sdk.io/",
        "",
    ])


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
