"""Sections are auto-named "A - A", "B - B", ... by their position in the
project's sections list (v0.36.0) — see MainWindow._relabel_sections_metadata_only
and _section_letter_name in gui.py. Offscreen QApplication, no real renders."""

import json
import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication      # noqa: E402

from cloud2section.gui import MainWindow, _section_letter_name  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app, tmp_path):
    w = MainWindow()
    w._toml_path = tmp_path / "Proj.toml"
    w._state["project"]["name"] = "My House"
    w._state["project"]["page_template"] = ""   # isolate relabeling from
    # drawing-number filenames (built-in template is the fresh-project
    # default, see BUILTIN_TEMPLATE_SENTINEL) -- kept off here so PNG stems
    # stay exactly the section name, easy to assert on.
    cloud = tmp_path / "scan.laz"
    cloud.touch()
    w._state["clouds"] = [{"name": "scan.laz", "path": "scan.laz"}]
    w._write_current()
    w._spawned = []
    w._bg_spawn = lambda argv: w._spawned.append(argv)
    yield w
    w._bg_shutdown()
    w._dirty = False        # a modal save prompt in closeEvent would hang pytest
    w.close()


def _section(name, p1=(0.0, 0.0), p2=(10.0, 0.0)):
    return {"name": name, "p1": list(p1), "p2": list(p2),
            "w_front": None, "w_back": None, "slab_depth": None,
            "cell_size": None, "n_voxel_layers": None, "render_mode": None,
            "point_size": None, "cut_point_size": None, "clouds": None,
            "cloud_point_sizes": None, "include_layout": True}


def _write_sections_json(win, sections):
    """sections.json + real PNGs for the given section state dicts (name +
    p1/p2 used as-is, so geometry matches and nothing reads as stale). Each
    PNG's bytes encode its own name, so a later test can tell "renamed in
    place" apart from "dropped and something else written"."""
    out = win._output_dir()
    out.mkdir(parents=True, exist_ok=True)
    images = []
    for sec in sections:
        name = sec["name"]
        png = out / f"{name}.png"
        png.write_bytes(f"PNG-CONTENT-{name}".encode())
        images.append({
            "type": "section", "name": name, "filepath": str(png),
            "p1_xy": sec["p1"], "p2_xy": sec["p2"],
            "xsize_mm": 1234.5, "ysize_mm": 678.9,
        })
    (out / "sections.json").write_text(
        json.dumps({"project": "My House", "images": images}))
    return out


def _assert_no_leftover_temp_files(out):
    assert not list(out.glob("__c2s_relabel_*"))


# ── _section_letter_name: pure spreadsheet-column-style sequence ────────────

def test_letter_name_sequence():
    assert _section_letter_name(0) == "A - A"
    assert _section_letter_name(1) == "B - B"
    assert _section_letter_name(25) == "Z - Z"
    assert _section_letter_name(26) == "AA - AA"
    assert _section_letter_name(27) == "AB - AB"
    assert _section_letter_name(51) == "AZ - AZ"
    assert _section_letter_name(52) == "BA - BA"


# ── newly drawn sections ─────────────────────────────────────────────────────

def test_new_sections_get_sequential_letters(win):
    win._on_facade_drawn("section", [0.0, 0.0], [10.0, 0.0])
    win._on_facade_drawn("section", [0.0, 5.0], [10.0, 5.0])
    win._on_facade_drawn("section", [0.0, 10.0], [10.0, 10.0])
    assert [s["name"] for s in win._state["sections"]] == \
        ["A - A", "B - B", "C - C"]


def test_facades_keep_free_form_names(win):
    win._on_facade_drawn("facade", [0.0, 0.0], [10.0, 0.0])
    assert win._state["facades"][0]["name"] == "new_facade"


# ── reorder relabels in place, metadata-only ─────────────────────────────────

def test_reorder_relabels_sections_without_rerender(win):
    # p1 distinguishes the two sections so identity survives the rename.
    sec_a = _section("A - A", p1=(0.0, 0.0))
    sec_b = _section("B - B", p1=(0.0, 5.0))
    win._state["sections"] = [sec_a, sec_b]
    out = _write_sections_json(win, [sec_a, sec_b])
    win._populate_tree()

    win._on_tree_reordered("section", 0, 2)   # swap the two

    names = [s["name"] for s in win._state["sections"]]
    p1s = [tuple(s["p1"]) for s in win._state["sections"]]
    assert names == ["A - A", "B - B"]
    # The original "B - B" (p1=(0,5)) is now first -> it holds "A - A".
    assert p1s == [(0.0, 5.0), (0.0, 0.0)]

    # Nothing was re-rendered: no background render was queued...
    assert win._bg_dirty == set()
    # ...and every PNG's bytes are exactly the original file that was
    # renamed into that slot, not a fresh/dropped one.
    assert (out / "A - A.png").read_bytes() == b"PNG-CONTENT-B - B"
    assert (out / "B - B.png").read_bytes() == b"PNG-CONTENT-A - A"
    _assert_no_leftover_temp_files(out)
    data = json.loads((out / "sections.json").read_text())
    assert {i["name"] for i in data["images"]} == {"A - A", "B - B"}


def test_reorder_of_three_is_a_pure_rotation_no_rerender(win):
    # Distinct p1 per section so the assertions track real identity, not
    # just "the letters are still A, B, C somewhere".
    sec_a = _section("A - A", p1=(0.0, 0.0))
    sec_b = _section("B - B", p1=(0.0, 5.0))
    sec_c = _section("C - C", p1=(0.0, 10.0))
    win._state["sections"] = [sec_a, sec_b, sec_c]
    out = _write_sections_json(win, [sec_a, sec_b, sec_c])
    win._populate_tree()

    win._on_tree_reordered("section", 0, 3)   # A moves to the back: B, C, A

    names_by_p1 = {tuple(s["p1"]): s["name"] for s in win._state["sections"]}
    assert names_by_p1 == {
        (0.0, 5.0): "A - A",    # was B, now first
        (0.0, 10.0): "B - B",   # was C, now second
        (0.0, 0.0): "C - C",    # was A, now last
    }
    assert win._bg_dirty == set()
    _assert_no_leftover_temp_files(out)
    # Every PNG that should exist does, and nothing else is left behind.
    assert {p.name for p in out.glob("*.png")} == {
        "A - A.png", "B - B.png", "C - C.png"}


# ── delete relabels the remaining sections ───────────────────────────────────

def test_delete_relabels_remaining_sections(win):
    sec_a = _section("A - A", p1=(0.0, 0.0))
    sec_b = _section("B - B", p1=(0.0, 5.0))
    sec_c = _section("C - C", p1=(0.0, 10.0))
    win._state["sections"] = [sec_a, sec_b, sec_c]
    out = _write_sections_json(win, [sec_a, sec_b, sec_c])
    win._populate_tree()

    # Mirror _delete_selected_items: drop the deleted element's own cached
    # render (entry + PNG) before popping it from state, so its old
    # sections.json entry doesn't block "C - C" from renaming onto "B - B".
    win._drop_render_metadata("section", "B - B")
    win._state["sections"].pop(1)   # remove "B - B"
    win._renumber_metadata_only()

    assert [(s["name"], tuple(s["p1"])) for s in win._state["sections"]] == \
        [("A - A", (0.0, 0.0)), ("B - B", (0.0, 10.0))]   # C moved into B's letter
    assert win._bg_dirty == set()
    assert (out / "B - B.png").read_bytes() == b"PNG-CONTENT-C - C"
    _assert_no_leftover_temp_files(out)


def test_swap_with_one_uncached_section_never_enqueues_a_temp_name(win):
    """Regression: a section with nothing cached yet, caught in a swap
    against a target another (cached) section is still sitting on, must
    fall through straight to a real background render under its own final
    name -- never under the throwaway "__c2s_relabel_*" name used purely to
    break the disk-rename collision."""
    sec_y = _section("B - B", p1=(0.0, 5.0))   # has a cached render below
    sec_x = _section("A - A", p1=(0.0, 0.0))   # freshly drawn, nothing cached
    win._state["sections"] = [sec_y, sec_x]    # already "swapped" -> B first
    out = _write_sections_json(win, [sec_y])   # only B - B has a PNG on disk
    win._populate_tree()

    win._relabel_sections_metadata_only()

    assert [s["name"] for s in win._state["sections"]] == ["A - A", "B - B"]
    assert win._bg_dirty == {"B - B"}
    assert not any(n.startswith("__c2s_relabel_") for n in win._bg_dirty)
    assert (out / "A - A.png").is_file()   # B's real render, renamed onto A's letter
    _assert_no_leftover_temp_files(out)


# ── project load self-heals legacy/hand-edited names ─────────────────────────

def test_load_relabels_freeform_section_names(win):
    win._state["sections"] = [_section("Schnitt Nord"), _section("Schnitt Sued")]
    win._renumber_metadata_only()
    assert [s["name"] for s in win._state["sections"]] == ["A - A", "B - B"]


# ── double-click no longer opens the rename dialog for a section ────────────

def test_section_double_click_shows_hint_not_rename_dialog(win, monkeypatch):
    win._state["sections"] = [_section("A - A")]
    win._populate_tree()
    called = []
    monkeypatch.setattr(
        "cloud2section.gui.QInputDialog.getText",
        lambda *a, **k: called.append(1) or ("ignored", True),
    )
    item = win._tree_roots["section"].child(0)
    win._on_tree_double_click(item, 0)
    assert not called
    assert win._state["sections"][0]["name"] == "A - A"


def test_facade_double_click_still_opens_rename_dialog(win, monkeypatch):
    win._state["facades"] = [_section("nord")]
    win._populate_tree()
    monkeypatch.setattr(
        "cloud2section.gui.QInputDialog.getText",
        lambda *a, **k: ("renamed", True),
    )
    item = win._tree_roots["facade"].child(0)
    win._on_tree_double_click(item, 0)
    assert win._state["facades"][0]["name"] == "renamed"
