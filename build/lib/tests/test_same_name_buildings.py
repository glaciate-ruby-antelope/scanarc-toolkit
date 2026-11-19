"""Two buildings, each with a same-named element ("North" facade on "house"
and on "barn"): the building becomes part of the element's identity, so both
are rendered to their own PNG and get their own FreeCAD objects, while each
print page still shows the plain name."""

import json
import os

import numpy as np
import pytest

from cloud2section.project import (
    duplicate_names, load_project, project_duplicate_names, qualified_names,
)


# ── the rule ─────────────────────────────────────────────────────────────────

def test_unique_names_are_left_alone_even_with_a_building():
    # No repeated name -> identity is the plain name: existing projects that
    # set `building` keep their PNG names and FreeCAD objects.
    assert qualified_names([("North", "house"), ("South", "house"), ("EG", "")]) \
        == ["North", "South", "EG"]


def test_shared_name_is_qualified_by_building():
    ids = qualified_names([("North", "house"), ("North", "barn"), ("South", "house")])
    assert ids == ["house North", "barn North", "South"]
    assert duplicate_names([("facade", i) for i in ids]) == []


def test_same_name_same_building_is_still_a_duplicate():
    ids = qualified_names([("North", "house"), ("North", "house")])
    assert len(duplicate_names([("facade", i) for i in ids])) == 1
    # ... and so are two with no building at all
    ids = qualified_names([("North", ""), ("North", "")])
    assert len(duplicate_names([("facade", i) for i in ids])) == 1
    # one with, one without: distinct
    assert qualified_names([("North", ""), ("North", "barn")]) == ["North", "barn North"]


# ── loader + end-to-end run ──────────────────────────────────────────────────

def _write_las(path, n=4000):
    import laspy
    rng = np.random.default_rng(3)
    las = laspy.create(point_format=0, file_version="1.2")
    las.x = rng.uniform(0.0, 10.0, n)
    las.y = rng.uniform(-1.0, 1.0, n)
    las.z = rng.uniform(0.0, 3.0, n)
    las.write(str(path))


TOML = '''[project]
name = "Farm"
output_dir = "sections"
page_template = "<built-in>"

[[clouds]]
name = "c1"
path = "scan.las"

[[facades]]
name = "North"
building = "house"
points = [[0.0, 0.5], [10.0, 0.5]]
include_layout = true

[[facades]]
name = "North"
building = "barn"
points = [[0.0, 0.8], [5.0, 0.8]]
include_layout = true
'''


@pytest.fixture
def farm(tmp_path):
    _write_las(tmp_path / "scan.las")
    toml = tmp_path / "Farm.toml"
    toml.write_text(TOML, encoding="utf-8")
    return toml


def test_loader_keeps_title_and_makes_name_unique(farm):
    proj = load_project(farm)
    assert [f.name for f in proj.facades] == ["house North", "barn North"]
    assert [f.title for f in proj.facades] == ["North", "North"]
    assert project_duplicate_names(proj) == []


def test_run_renders_both_and_macro_keeps_them_apart(farm):
    from click.testing import CliRunner
    from cloud2section.cli import main as cli_main

    res = CliRunner().invoke(cli_main, ["run", str(farm)])
    assert res.exit_code == 0, res.output
    assert "Duplicate element name" not in res.output
    out = farm.parent / "sections"
    assert (out / "200 house North.png").is_file()
    assert (out / "201 barn North.png").is_file()
    images = json.loads((out / "sections.json").read_text())["images"]
    assert [i["name"] for i in images] == ["house North", "barn North"]

    macro = (farm.parent / "Farm.FCMacro").read_text(encoding="utf-8")
    # separate FreeCAD objects (keys) and tree labels ...
    assert "'houseNorthLevel'" in macro or "houseNorth" in macro
    assert "barnNorth" in macro
    assert "200 house North" in macro and "201 barn North" in macro
    # ... while each page prints the plain name + its own building
    assert macro.count("'PlanName': 'North'") == 2
    assert "'BuildingName': 'house'" in macro and "'BuildingName': 'barn'" in macro

    # `--only` accepts the bare name (both) or one identity
    res = CliRunner().invoke(cli_main, ["run", str(farm), "--no-macro", "--only", "barn North"])
    assert res.exit_code == 0, res.output
    assert "house North" not in res.output.split("▸ rendering", 1)[-1].split("\n")[0]
    images = json.loads((out / "sections.json").read_text())["images"]
    assert sorted(i["name"] for i in images) == ["barn North", "house North"]


# ── GUI ──────────────────────────────────────────────────────────────────────

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from tests.test_gui_queue import _facade, app, win  # noqa: E402,F401
from tests.test_gui_names import _select, warnings  # noqa: E402,F401


def _fake_render(win, name, sec_type="facade"):
    """A cached render for `name`: PNG + sections.json entry."""
    out = win._output_dir()
    out.mkdir(parents=True, exist_ok=True)
    png = out / f"{name}.png"
    png.write_bytes(b"png")
    meta = out / "sections.json"
    data = json.loads(meta.read_text()) if meta.is_file() else {"images": []}
    data["images"].append({"type": sec_type, "name": name, "filepath": str(png),
                           "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0]})
    meta.write_text(json.dumps(data))
    return png


def _names_on_disk(win):
    data = json.loads((win._output_dir() / "sections.json").read_text())
    return sorted(i["name"] for i in data["images"])


def test_same_name_on_two_buildings_is_not_a_conflict(win, warnings):
    win._state["facades"][0].update(name="North", building="house")
    win._state["facades"][1].update(name="sud", building="barn")
    _select(win, "facade", 1)
    win._bg_dirty.clear()
    props = win._facade_props
    props.name_edit.setText("North")
    props.name_edit.editingFinished.emit()
    assert props.name_warn.isHidden() and warnings == []
    assert win._render_ids() == ["house North", "barn North"]
    assert "barn North" in win._bg_dirty         # rendered under its own identity
    root = win._tree_roots["facade"]             # told apart in the list
    assert [root.child(i).text(0) for i in range(2)] == ["house North", "barn North"]
    assert "North" not in win._bg_dirty

    win._bg_maybe_start()
    argv = win._spawned[0]
    assert "barn North" in argv and "North" not in argv


def test_list_always_shows_building_before_name(win):
    # Also for a name used only once (where the identity stays the bare name).
    _select(win, "facade", 0)
    win._facade_props.building_edit.setText("House")
    root = win._tree_roots["facade"]
    assert [root.child(i).text(0) for i in range(2)] == ["House nord", "sud"]
    assert win._render_ids() == ["nord", "sud"]
    win._facade_props.name_edit.setText("Nordfassade")
    assert root.child(0).text(0) == "House Nordfassade"
    win._populate_tree()
    assert win._tree_roots["facade"].child(0).text(0) == "House Nordfassade"


def test_same_name_same_building_still_warns(win, warnings):
    win._state["facades"][0].update(name="North", building="house")
    win._state["facades"][1].update(name="sud", building="house")
    _select(win, "facade", 1)
    win._bg_dirty.clear()
    win._facade_props.name_edit.setText("North")
    assert not win._facade_props.name_warn.isHidden()
    assert "house North" not in win._bg_dirty    # never render over the other's PNG
    # a different building resolves it
    win._facade_props.building_edit.setText("barn")
    assert win._facade_props.name_warn.isHidden()
    assert "barn North" in win._bg_dirty


def test_existing_render_follows_its_new_identity_without_rerender(win):
    """Naming the barn's facade "North" turns the house's already-rendered
    "North" into "house North" -- its PNG is renamed, not re-rendered."""
    win._state["facades"][0].update(name="North", building="house")
    win._state["facades"][1].update(name="sud", building="barn")
    _fake_render(win, "North")
    _select(win, "facade", 1)
    win._bg_dirty.clear()
    win._facade_props.name_edit.setText("North")
    assert _names_on_disk(win) == ["house North"]
    assert (win._output_dir() / "house North.png").is_file()
    assert "house North" not in win._bg_dirty

    # Deleting the barn's facade turns it back.
    win._bg_dirty.clear()
    from PyQt6.QtWidgets import QMessageBox
    orig = QMessageBox.question
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
    try:
        win._tree.clearSelection()
        win._tree_roots["facade"].child(1).setSelected(True)
        win._delete_selected_items()
    finally:
        QMessageBox.question = orig
    assert win._render_ids() == ["North"]
    assert _names_on_disk(win) == ["North"]
    # (the delete also renumbers, so the file may carry a number prefix)
    pngs = [f.name for f in win._output_dir().glob("*.png")]
    assert len(pngs) == 1 and pngs[0].endswith("North.png") and "house" not in pngs[0]


def test_building_edit_on_shared_name_renames_cached_render(win):
    win._state["facades"][0].update(name="North", building="house")
    win._state["facades"][1].update(name="North", building="barn")
    _fake_render(win, "house North")
    _fake_render(win, "barn North")
    _select(win, "facade", 1)
    win._bg_dirty.clear()
    win._facade_props.building_edit.setText("stable")
    assert _names_on_disk(win) == ["house North", "stable North"]
    assert win._bg_dirty == set()                # metadata-only
