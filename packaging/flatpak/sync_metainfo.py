"""Keep com.scanarc.Cloud2Section.metainfo.xml's <releases> list in sync with
the actual shipped version, run by build-flatpak.sh before every build.

Problem this fixes: build-flatpak.sh always builds and installs whatever
rust-gui/Cargo.toml's version currently says (the app's own About dialog
shows that same value) -- but the Flatpak
AppStream metainfo's <releases> list is a hand-authored block that was last
edited at v0.13.0 and never touched since. `flatpak list` / GNOME Software
read that AppStream data for the displayed version, not the running binary,
so every rebuild after v0.13.0 kept reporting v0.13.0 regardless of what was
actually installed (real report: About dialog correctly shows v0.28.0, but
the Flatpak-level version display was stuck at v0.13.0).

Idempotent: inserts a <release> entry for the CURRENT version only if one
isn't already present, so re-running a build without a version bump is a
no-op and this never creates duplicate entries. Inserted as the first child
of <releases> (AppStream expects descending-by-version order, matching how
every prior entry in this file was already ordered).

The description text is best-effort, derived from this repo's own commit
convention -- a version bump's commit subject is "feat: v<version> —
<summary>" (verified against real history via `git log --grep`). If no
matching commit is found (e.g. the version was bumped but not committed
yet), the release entry is left bare (no <description>) rather than
guessing at content -- AppStream doesn't require one.
"""

from __future__ import annotations

import re
import subprocess
import sys
from datetime import date
from pathlib import Path

_SCRIPT_DIR = Path(__file__).resolve().parent
_ROOT = _SCRIPT_DIR.parent.parent
_METAINFO = _SCRIPT_DIR / "com.scanarc.Cloud2Section.metainfo.xml"
_EM_DASH = "—"


def _current_version() -> str:
    """The app's version: rust-gui/Cargo.toml (rust-cli/Cargo.toml must agree)."""
    found = {}
    for crate in ("rust-gui", "rust-cli"):
        text = (_ROOT / crate / "Cargo.toml").read_text()
        m = re.search(r'^version = "([^"]+)"', text, re.M)
        if not m:
            raise SystemExit(f"Could not find the version in {crate}/Cargo.toml")
        found[crate] = m.group(1)
    if len(set(found.values())) != 1:
        raise SystemExit(f"Versions differ: {found} -- keep them equal")
    return found["rust-gui"]


def _release_description(version: str) -> str | None:
    try:
        result = subprocess.run(
            ["git", "log", "--all", "--extended-regexp", "--format=%s",
             "--grep", f"^feat: v{re.escape(version)}( |\\+)"],
            cwd=_ROOT, capture_output=True, text=True, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    subject = result.stdout.strip().splitlines()[0] if result.stdout.strip() else ""
    if _EM_DASH not in subject:
        return None
    return subject.split(_EM_DASH, 1)[1].strip()


def _xml_escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def sync() -> bool:
    """Returns True if the file was modified."""
    version = _current_version()
    xml = _METAINFO.read_text()
    if f'<release version="{version}"' in xml:
        return False   # already recorded, nothing to do

    today = date.today().isoformat()
    description = _release_description(version)
    if description:
        entry = (
            f'    <release version="{version}" date="{today}">\n'
            f"      <description>\n"
            f"        <p>{_xml_escape(description)}</p>\n"
            f"      </description>\n"
            f"    </release>\n"
        )
    else:
        entry = f'    <release version="{version}" date="{today}" />\n'

    marker = "<releases>\n"
    if marker not in xml:
        raise SystemExit(f"{_METAINFO}: no <releases> block found to insert into")
    xml = xml.replace(marker, marker + entry, 1)
    _METAINFO.write_text(xml)
    return True


if __name__ == "__main__":
    changed = sync()
    version = _current_version()
    print(f"metainfo.xml: release entry for v{version} "
          f"{'added' if changed else 'already present'}")
    sys.exit(0)
