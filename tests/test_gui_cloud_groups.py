"""Scan-group import + cleaning-toggle UI (gui.py): group creation, the
Clouds panel's group/member rendering, per-cloud override, and group
removal (offscreen QApplication -- functional, not just TOML round-trip)."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox   # noqa: E402

from cloud2section.gui import MainWindow, _common_filename_prefix   # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app, tmp_path, monkeypatch):
    w = MainWindow()
    w._toml_path = tmp_path / "MyProj.toml"
    w._state["project"]["name"] = "My House"
    # Isolate the state-mutation logic under test from the real async cloud
    # load (CloudLoader QThread) that _add_cloud_group/_remove_cloud_group
    # normally chain into -- not what this test file exercises.
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: None)
    yield w
    w._bg_shutdown()
    w._dirty = False
    w.close()


def _touch(tmp_path, name: str):
    (tmp_path / "cloud").mkdir(exist_ok=True)
    p = tmp_path / "cloud" / name
    p.write_bytes(b"")
    return p


def test_add_cloud_group_creates_group_and_tagged_clouds(win, tmp_path):
    paths = [_touch(tmp_path, f"Scan_{i:03d}.e57") for i in range(3)]
    win._add_cloud_group(paths, "Terrestrial scans")

    assert [g["name"] for g in win._state["cloud_groups"]] == ["Terrestrial scans"]
    assert win._state["cloud_groups"][0]["clean"] is False   # off by default
    grouped = [c for c in win._state["clouds"] if c.get("group") == "Terrestrial scans"]
    assert len(grouped) == 3
    assert all(c["clean"] is None for c in grouped)   # inherit by default

    # Panel rebuild must not crash and must show every cloud (grouped rows +
    # any ungrouped ones), one widget per row/header.
    win._rebuild_cloud_panel()
    assert win._cloud_list_lay.count() == 1 + 3   # 1 header + 3 member rows


def test_add_cloud_group_empty_selection_creates_nothing(win):
    win._add_cloud_group([], "Empty group")
    assert win._state.get("cloud_groups", []) == []


def test_add_cloud_group_reuses_existing_group_of_the_same_name(win, tmp_path):
    """Importing more scans under an EXISTING group's exact name grows that
    group (e.g. across several import sessions as more stations become
    available) rather than creating a same-named duplicate group."""
    first = [_touch(tmp_path, "s0.e57")]
    win._add_cloud_group(first, "scans")
    win._state["cloud_groups"][0]["clean"] = True   # user already enabled cleaning

    second = [_touch(tmp_path, "s1.e57")]
    win._add_cloud_group(second, "scans")

    assert [g["name"] for g in win._state["cloud_groups"]] == ["scans"]   # no "scans_2"
    assert win._state["cloud_groups"][0]["clean"] is True   # untouched by the second import
    members = [c["name"] for c in win._state["clouds"] if c.get("group") == "scans"]
    assert sorted(members) == ["s0.e57", "s1.e57"]


def test_add_cloud_group_different_name_creates_a_second_group(win, tmp_path):
    win._add_cloud_group([_touch(tmp_path, "s0.e57")], "scans A")
    win._add_cloud_group([_touch(tmp_path, "s1.e57")], "scans B")
    assert sorted(g["name"] for g in win._state["cloud_groups"]) == ["scans A", "scans B"]


def test_effective_clean_inherits_and_overrides(win, tmp_path):
    paths = [_touch(tmp_path, "a.e57"), _touch(tmp_path, "b.e57")]
    win._add_cloud_group(paths, "scans")
    win._state["cloud_groups"][0]["clean"] = True
    clouds = {c["name"]: c for c in win._state["clouds"]}
    assert win._effective_clean(clouds["a.e57"]) is True    # inherits group default

    win._set_cloud_clean_override("b.e57", 2)   # combo index 2 = "Don't clean"
    assert win._effective_clean(clouds["b.e57"]) is False
    assert clouds["b.e57"]["clean"] is False

    win._set_cloud_clean_override("b.e57", 0)   # back to "Inherit"
    assert clouds["b.e57"]["clean"] is None
    assert win._effective_clean(clouds["b.e57"]) is True


def test_toggle_group_clean_updates_state(win, tmp_path):
    paths = [_touch(tmp_path, "a.e57")]
    win._add_cloud_group(paths, "scans")
    assert win._state["cloud_groups"][0]["clean"] is False
    win._toggle_group_clean("scans", True)
    assert win._state["cloud_groups"][0]["clean"] is True


def test_standalone_cloud_unaffected_by_grouping(win, tmp_path):
    """A plain add-point-cloud entry (e.g. a photogrammetry cloud) stays
    fully outside the group/cleaning system -- effective_clean is always
    False and it renders as a flat, unindented row."""
    photo = _touch(tmp_path, "photo.laz")
    win._add_cloud_paths([photo])
    assert win._state["clouds"][0]["group"] is None
    assert win._effective_clean(win._state["clouds"][0]) is False
    win._rebuild_cloud_panel()
    assert win._cloud_list_lay.count() == 1   # one flat row, no group header


def test_remove_cloud_group_removes_group_and_members(win, tmp_path, monkeypatch):
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(2)]
    win._add_cloud_group(paths, "scans")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)

    win._remove_cloud_group("scans")

    assert win._state["cloud_groups"] == []
    assert win._state["clouds"] == []
    win._rebuild_cloud_panel()
    assert win._cloud_list_lay.count() == 0


def test_remove_cloud_group_declined_keeps_everything(win, tmp_path, monkeypatch):
    paths = [_touch(tmp_path, "s0.e57")]
    win._add_cloud_group(paths, "scans")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.No)

    win._remove_cloud_group("scans")

    assert len(win._state["cloud_groups"]) == 1
    assert len(win._state["clouds"]) == 1


def test_common_filename_prefix_used_as_suggested_group_name():
    assert _common_filename_prefix(["Scan_001", "Scan_002", "Scan_014"]) == "Scan"
