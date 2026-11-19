"""packaging/flatpak/sync_metainfo.py: keeps the Flatpak AppStream metainfo's
<releases> list in sync with __version__, so `flatpak list`/GNOME Software
stop reporting a stale version after a rebuild (real report: About dialog
correctly showed v0.28.0, but the Flatpak-level version display was frozen
at v0.13.0 — the last version anyone hand-edited into the metainfo.xml).

sync_metainfo.py lives outside the cloud2section package (it's a packaging-
time tool, not shipped), so it's imported directly by file path.
"""

import importlib.util
import re
import subprocess
import sys
import xml.dom.minidom as minidom
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).parent.parent / "packaging" / "flatpak" / "sync_metainfo.py"

_spec = importlib.util.spec_from_file_location("sync_metainfo", _SCRIPT)
sync_metainfo = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(sync_metainfo)


_SAMPLE_METAINFO = """<?xml version="1.0" encoding="UTF-8"?>
<component type="desktop-application">
  <id>com.scanarc.Cloud2Section</id>
  <releases>
    <release version="0.13.0" date="2026-07-06">
      <description>
        <p>Old entry.</p>
      </description>
    </release>
  </releases>
</component>
"""


@pytest.fixture
def metainfo_file(tmp_path, monkeypatch):
    p = tmp_path / "metainfo.xml"
    p.write_text(_SAMPLE_METAINFO)
    monkeypatch.setattr(sync_metainfo, "_METAINFO", p)
    return p


def test_inserts_bare_release_when_no_matching_commit(metainfo_file, monkeypatch):
    monkeypatch.setattr(sync_metainfo, "_current_version", lambda: "9.9.9")
    monkeypatch.setattr(sync_metainfo, "_release_description", lambda v: None)
    assert sync_metainfo.sync() is True
    text = metainfo_file.read_text()
    assert re.search(r'<release version="9\.9\.9" date="[\d-]+" />', text)
    minidom.parseString(text)   # still well-formed XML


def test_inserts_release_with_description(metainfo_file, monkeypatch):
    monkeypatch.setattr(sync_metainfo, "_current_version", lambda: "9.9.9")
    monkeypatch.setattr(sync_metainfo, "_release_description",
                        lambda v: "does a thing & <matters>")
    assert sync_metainfo.sync() is True
    text = metainfo_file.read_text()
    assert '<release version="9.9.9"' in text
    assert "does a thing &amp; &lt;matters&gt;" in text   # XML-escaped
    minidom.parseString(text)


def test_new_entry_inserted_before_older_ones(metainfo_file, monkeypatch):
    """AppStream expects descending-by-version order -- the new entry must
    land as the FIRST child of <releases>, ahead of the existing 0.13.0."""
    monkeypatch.setattr(sync_metainfo, "_current_version", lambda: "9.9.9")
    monkeypatch.setattr(sync_metainfo, "_release_description", lambda v: None)
    sync_metainfo.sync()
    text = metainfo_file.read_text()
    assert text.index('version="9.9.9"') < text.index('version="0.13.0"')


def test_noop_when_version_already_recorded(metainfo_file, monkeypatch):
    monkeypatch.setattr(sync_metainfo, "_current_version", lambda: "0.13.0")
    assert sync_metainfo.sync() is False
    assert metainfo_file.read_text() == _SAMPLE_METAINFO


def test_running_twice_does_not_duplicate(metainfo_file, monkeypatch):
    monkeypatch.setattr(sync_metainfo, "_current_version", lambda: "9.9.9")
    monkeypatch.setattr(sync_metainfo, "_release_description", lambda v: None)
    assert sync_metainfo.sync() is True
    assert sync_metainfo.sync() is False
    text = metainfo_file.read_text()
    assert text.count('version="9.9.9"') == 1


# ── _release_description: derived from this repo's own commit convention ────

def test_release_description_extracts_summary_after_em_dash(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "t@t.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=repo, check=True)
    (repo / "f.txt").write_text("x")
    subprocess.run(["git", "add", "."], cwd=repo, check=True)
    subprocess.run(
        ["git", "commit", "-q", "-m", "feat: v1.2.3 — added a thing, fixed another"],
        cwd=repo, check=True,
    )
    import cloud2section.gui  # noqa: F401 -- ensure package importable, unrelated
    orig_root = sync_metainfo._ROOT
    sync_metainfo._ROOT = repo
    try:
        assert sync_metainfo._release_description("1.2.3") == \
            "added a thing, fixed another"
        assert sync_metainfo._release_description("9.9.9") is None
    finally:
        sync_metainfo._ROOT = orig_root
