"""Scan-group import + cleaning-toggle UI (gui.py): group creation, the
Clouds tree's group/member population (incl. lazy on-expand loading),
context-menu-driven clean toggling, re-linking, and removal (offscreen
QApplication -- functional, not just TOML round-trip)."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt                              # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox     # noqa: E402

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
    # load (CloudLoader QThread) that _add_cloud_group/_remove_selection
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


def _group_item(win, name: str):
    for i in range(win._cloud_tree.topLevelItemCount()):
        it = win._cloud_tree.topLevelItem(i)
        data = it.data(0, Qt.ItemDataRole.UserRole)
        if data == ("group", name):
            return it
    return None


def test_add_cloud_group_creates_group_and_tagged_clouds(win, tmp_path):
    paths = [_touch(tmp_path, f"Scan_{i:03d}.e57") for i in range(3)]
    win._add_cloud_group(paths, "Terrestrial scans")

    assert [g["name"] for g in win._state["cloud_groups"]] == ["Terrestrial scans"]
    assert win._state["cloud_groups"][0]["clean"] is False   # off by default
    grouped = [c for c in win._state["clouds"] if c.get("group") == "Terrestrial scans"]
    assert len(grouped) == 3
    assert all(c["clean"] is None for c in grouped)   # inherit by default

    # A freshly created/grown group is auto-expanded (see _add_cloud_group) so
    # its members are immediately visible without an extra click.
    assert win._cloud_tree.topLevelItemCount() == 1
    git = _group_item(win, "Terrestrial scans")
    assert git is not None
    assert git.isExpanded()
    assert git.childCount() == 3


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


def test_group_children_populate_lazily_on_expand(win, tmp_path):
    """A group NOT previously expanded gets a bare expand indicator and zero
    real children on rebuild -- costly per-file point-count reads only
    happen once the user actually opens it (see _on_cloud_tree_expanded)."""
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(4)]
    win._add_cloud_group(paths, "scans")
    win._cloud_expanded_groups.clear()   # simulate "collapsed on last rebuild"
    win._rebuild_cloud_panel()

    git = _group_item(win, "scans")
    assert git.childCount() == 0
    assert "scans" not in win._cloud_group_populated

    win._on_cloud_tree_expanded(git)   # what fires when the user clicks to expand
    assert git.childCount() == 4
    assert "scans" in win._cloud_group_populated
    assert "scans" in win._cloud_expanded_groups


def test_effective_clean_inherits_and_overrides(win, tmp_path):
    paths = [_touch(tmp_path, "a.e57"), _touch(tmp_path, "b.e57")]
    win._add_cloud_group(paths, "scans")
    win._state["cloud_groups"][0]["clean"] = True
    clouds = {c["name"]: c for c in win._state["clouds"]}
    assert win._effective_clean(clouds["a.e57"]) is True    # inherits group default

    clouds["b.e57"]["clean"] = False   # explicit per-cloud override
    assert win._effective_clean(clouds["b.e57"]) is False

    clouds["b.e57"]["clean"] = None    # back to inherit
    assert win._effective_clean(clouds["b.e57"]) is True


def test_toggle_clean_selection_on_group_resets_member_overrides(win, tmp_path):
    """Toggling a group's Clean state must be authoritative: every member's
    own override is reset to inherit, so a stale per-scan override can't
    silently exempt it from a group-level 'enable cleaning' click."""
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(2)]
    win._add_cloud_group(paths, "scans")
    members = [c for c in win._state["clouds"] if c.get("group") == "scans"]
    members[0]["clean"] = False   # a stale explicit override

    assert win._state["cloud_groups"][0]["clean"] is False
    win._toggle_clean_selection([("group", "scans")])
    assert win._state["cloud_groups"][0]["clean"] is True
    assert all(c["clean"] is None for c in win._state["clouds"])
    assert all(win._effective_clean(c) for c in win._state["clouds"])

    win._toggle_clean_selection([("group", "scans")])
    assert win._state["cloud_groups"][0]["clean"] is False
    assert all(c["clean"] is None for c in win._state["clouds"])


def test_toggle_clean_selection_on_individual_cloud(win, tmp_path):
    photo = _touch(tmp_path, "photo.laz")
    win._add_cloud_paths([photo])
    name = win._state["clouds"][0]["name"]
    assert win._effective_clean(win._state["clouds"][0]) is False

    win._toggle_clean_selection([("cloud", name)])
    assert win._state["clouds"][0]["clean"] is True
    win._toggle_clean_selection([("cloud", name)])
    assert win._state["clouds"][0]["clean"] is False


def test_toggle_clean_selection_multi_select_sets_all_to_the_same_state(win, tmp_path):
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(3)]
    win._add_cloud_paths(paths)   # 3 standalone (ungrouped) clouds
    names = [c["name"] for c in win._state["clouds"]]
    rows = [("cloud", n) for n in names]

    # Mixed/initial state (all off) -> not all clean -> toggling turns all ON.
    win._toggle_clean_selection(rows)
    assert all(c["clean"] is True for c in win._state["clouds"])

    # All clean -> toggling turns all OFF.
    win._toggle_clean_selection(rows)
    assert all(c["clean"] is False for c in win._state["clouds"])


def test_standalone_cloud_unaffected_by_grouping(win, tmp_path):
    """A plain add-point-cloud entry (e.g. a photogrammetry cloud) stays
    fully outside the group/cleaning system -- effective_clean is always
    False and it renders as a flat, unindented top-level leaf."""
    photo = _touch(tmp_path, "photo.laz")
    win._add_cloud_paths([photo])
    assert win._state["clouds"][0]["group"] is None
    assert win._effective_clean(win._state["clouds"][0]) is False
    win._rebuild_cloud_panel()
    assert win._cloud_tree.topLevelItemCount() == 1   # one flat leaf, no group header
    leaf = win._cloud_tree.topLevelItem(0)
    assert leaf.data(0, Qt.ItemDataRole.UserRole)[0] == "cloud"
    assert leaf.childCount() == 0


def test_remove_selection_removes_group_and_members(win, tmp_path, monkeypatch):
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(2)]
    win._add_cloud_group(paths, "scans")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)

    win._remove_selection([("group", "scans")])

    assert win._state["cloud_groups"] == []
    assert win._state["clouds"] == []
    win._rebuild_cloud_panel()
    assert win._cloud_tree.topLevelItemCount() == 0


def test_remove_selection_declined_keeps_everything(win, tmp_path, monkeypatch):
    paths = [_touch(tmp_path, "s0.e57")]
    win._add_cloud_group(paths, "scans")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.No)

    win._remove_selection([("group", "scans")])

    assert len(win._state["cloud_groups"]) == 1
    assert len(win._state["clouds"]) == 1


def test_remove_selection_single_cloud_leaves_group_and_other_members(win, tmp_path, monkeypatch):
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(2)]
    win._add_cloud_group(paths, "scans")
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    name0 = win._state["clouds"][0]["name"]

    win._remove_selection([("cloud", name0)])

    assert len(win._state["cloud_groups"]) == 1   # group itself untouched
    assert len(win._state["clouds"]) == 1
    assert win._state["clouds"][0]["name"] != name0


def test_double_click_renames_group_and_updates_members(win, tmp_path, monkeypatch):
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(2)]
    win._add_cloud_group(paths, "scans")
    monkeypatch.setattr("cloud2section.gui.QInputDialog.getText",
                        lambda *a, **k: ("renamed scans", True))

    git = _group_item(win, "scans")
    win._on_cloud_tree_double_click(git, 0)

    assert [g["name"] for g in win._state["cloud_groups"]] == ["renamed scans"]
    assert all(c["group"] == "renamed scans" for c in win._state["clouds"])


def test_double_click_on_individual_cloud_does_nothing(win, tmp_path, monkeypatch):
    photo = _touch(tmp_path, "photo.laz")
    win._add_cloud_paths([photo])
    called = []
    monkeypatch.setattr("cloud2section.gui.QInputDialog.getText",
                        lambda *a, **k: called.append(1) or ("x", True))
    leaf = win._cloud_tree.topLevelItem(0)
    win._on_cloud_tree_double_click(leaf, 0)
    assert not called
    assert win._state["clouds"][0]["name"] == photo.name


def test_relink_selection_group_applies_new_folder_to_matching_members(win, tmp_path, monkeypatch):
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(3)]
    win._add_cloud_group(paths, "scans")

    newdir = tmp_path / "relocated"
    newdir.mkdir()
    for p in paths[:2]:   # only relocate 2 of the 3 -- the 3rd stays "missing"
        (newdir / p.name).write_bytes(b"")

    chosen = newdir / paths[0].name
    monkeypatch.setattr("cloud2section.gui.QFileDialog.getOpenFileName",
                        lambda *a, **k: (str(chosen), ""))
    warned = []
    monkeypatch.setattr("cloud2section.gui.QMessageBox.warning",
                        lambda *a, **k: warned.append(a))

    win._relink_selection([("group", "scans")])

    by_name = {c["name"]: c for c in win._state["clouds"]}
    assert win._resolve_cloud_path(by_name[paths[0].name]) == chosen
    assert win._resolve_cloud_path(by_name[paths[1].name]) == newdir / paths[1].name
    # The third scan had no matching file in the new folder -- left alone.
    assert win._resolve_cloud_path(by_name[paths[2].name]) == paths[2]
    assert warned   # reported the one that couldn't be found


def test_common_filename_prefix_used_as_suggested_group_name():
    assert _common_filename_prefix(["Scan_001", "Scan_002", "Scan_014"]) == "Scan"


def test_clean_state_visible_on_rows_without_expanding(win, tmp_path):
    """A group's/cloud's effective clean state must be visible directly in
    the tree (column 2), not only inside the right-click menu -- otherwise
    the state of ~300 scans is invisible without right-clicking each one."""
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(2)]
    win._add_cloud_group(paths, "scans")
    win._state["cloud_groups"][0]["clean"] = True
    win._rebuild_cloud_panel()

    git = _group_item(win, "scans")
    assert git.text(2) == "Clean"
    assert git.child(0).text(2) == "Clean"   # member inherits, shown too

    win._state["cloud_groups"][0]["clean"] = False
    win._rebuild_cloud_panel()
    git = _group_item(win, "scans")
    assert git.text(2) == ""
    assert git.child(0).text(2) == ""


def test_missing_file_flagged_red_on_collapsed_group(win, tmp_path):
    """A relocated/missing scan must be visible on the group header even
    while the group is collapsed (never populated) -- a cheap Path.exists()
    check, unlike the point-count label's real file-header read."""
    paths = [_touch(tmp_path, f"s{i}.e57") for i in range(2)]
    win._add_cloud_group(paths, "scans")
    win._cloud_expanded_groups.clear()   # simulate collapsed
    paths[0].unlink()   # one member's file goes missing
    win._rebuild_cloud_panel()

    git = _group_item(win, "scans")
    assert git.childCount() == 0             # still unpopulated (collapsed)
    assert "scans" not in win._cloud_group_populated
    assert git.foreground(0).color().name() == "#c0392b"
