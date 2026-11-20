"""Background render queue tests (offscreen QApplication, spawn stubbed)."""

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication      # noqa: E402

from cloud2section.gui import MainWindow, _load_state_from_toml  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app, tmp_path):
    w = MainWindow()
    w._toml_path = tmp_path / "Proj.toml"
    w._state["project"]["name"] = "My House"
    cloud = tmp_path / "scan.laz"
    cloud.touch()
    w._state["clouds"] = [{"name": "scan.laz", "path": "scan.laz"}]
    w._state["facades"] = [_facade("nord"), _facade("sud")]
    w._write_current()
    # Recorder instead of a real QProcess (returns None: "not running").
    w._spawned = []
    w._bg_spawn = lambda argv: w._spawned.append(argv)
    yield w
    w._bg_shutdown()
    w._dirty = False        # a modal save prompt in closeEvent would hang pytest
    w.close()


def _facade(name):
    return {"name": name, "p1": [0.0, 0.0], "p2": [10.0, 0.0],
            "w_front": None, "w_back": None, "slab_depth": None,
            "cell_size": None, "n_voxel_layers": None, "render_mode": None,
            "point_size": None, "cut_point_size": None, "clouds": None}


# ── enqueue / debounce ───────────────────────────────────────────────────────

def test_enqueue_arms_timer_and_dirty(win):
    win._bg_enqueue("nord")
    assert win._bg_dirty == {"nord"}
    assert win._bg_timer.isActive()
    assert win._spawned == []                  # nothing until the timer fires


def test_batch_spawn_writes_shadow_and_argv(win):
    win._bg_enqueue("nord")
    win._bg_enqueue("sud")
    win._bg_maybe_start()                      # fire the debounce manually

    assert len(win._spawned) == 1
    argv = win._spawned[0]
    shadow = win._toml_path.parent / ".Proj.autogen.toml"
    assert argv[:2] == ["run", str(shadow)]      # CLI-neutral (see gui_common._cli_command)
    assert "--no-macro" in argv
    assert argv[argv.index("--only") + 1] == "nord"      # sorted batch
    assert argv.count("--only") == 2
    assert shadow.is_file()
    # shadow content is the current in-memory state
    st = _load_state_from_toml(shadow)
    assert [f["name"] for f in st["facades"]] == ["nord", "sud"]
    assert win._bg_inflight == {"nord", "sud"}
    assert win._bg_dirty == set()


# ── guards (silent skip, dirty preserved) ────────────────────────────────────

def test_guard_no_toml(win):
    win._toml_path = None
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    assert win._spawned == [] and win._bg_dirty == {"nord"}


def test_guard_missing_cloud(win):
    (win._toml_path.parent / "scan.laz").unlink()
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    assert win._spawned == [] and win._bg_dirty == {"nord"}


def test_guard_foreground_proc(win):
    class FakeProc:
        def state(self):
            from PyQt6.QtCore import QProcess
            return QProcess.ProcessState.Running

    win._proc = FakeProc()
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    assert win._spawned == [] and win._bg_dirty == {"nord"}
    win._proc = None


def test_guard_deleted_name_skipped(win):
    win._bg_enqueue("ghost")                   # not in state
    win._bg_maybe_start()
    assert win._spawned == []


# ── failure holds, edit re-arms ──────────────────────────────────────────────

def test_failure_holds_names(win):
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    assert win._bg_inflight == {"nord"}
    win._bg_on_done(1)                         # batch failed
    assert win._bg_failed == {"nord"}
    assert win._bg_inflight == set()
    # held: a manual retry does nothing
    win._bg_dirty.add("nord")
    win._bg_maybe_start()
    assert len(win._spawned) == 1
    # an edit re-arms
    win._bg_enqueue("nord")
    assert win._bg_failed == set()
    win._bg_maybe_start()
    assert len(win._spawned) == 2


def test_success_triggers_next_batch(win):
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    win._bg_enqueue("sud")                     # arrived mid-batch
    win._bg_proc = None                        # recorder never runs
    win._bg_on_done(0)
    assert len(win._spawned) == 2
    assert "sud" in win._spawned[1]


# ── rename / delete bookkeeping ──────────────────────────────────────────────

def test_rename_swaps_queue_name(win):
    win._bg_enqueue("nord")
    win._populate_tree()
    win._rename_item("facade", 0, "north")
    assert "nord" not in win._bg_dirty
    assert "north" in win._bg_dirty


def _write_facade_sections_json(win, name, extra=None):
    """A sections.json entry (+ a real PNG on disk) for one already-rendered
    facade, matching its geometry -- so the rename path finds a valid cache
    to patch in place instead of falling back to a re-render."""
    out = win._output_dir()
    out.mkdir(parents=True, exist_ok=True)
    png = out / f"{name}.png"
    png.write_bytes(b"\x89PNG")
    entry = {
        "type": "facade", "name": name, "filepath": str(png),
        "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0],
        "xsize_mm": 1234.5, "ysize_mm": 678.9, "center_mm": [1.0, 2.0, 3.0],
    }
    if extra:
        entry.update(extra)
    (out / "sections.json").write_text(
        json.dumps({"project": "My House", "images": [entry]}))
    return png


def test_rename_patches_metadata_without_rerender(win):
    """A pure rename with an existing, valid cached render should patch
    sections.json + rename the PNG in place -- not enqueue a re-render."""
    old_png = _write_facade_sections_json(win, "nord")
    win._populate_tree()

    win._rename_item("facade", 0, "north")

    assert "nord" not in win._bg_dirty and "north" not in win._bg_dirty
    assert not old_png.exists()
    new_png = win._output_dir() / "north.png"
    assert new_png.is_file()

    data = json.loads((win._output_dir() / "sections.json").read_text())
    entry = data["images"][0]
    assert entry["name"] == "north"
    assert entry["filepath"] == str(new_png.resolve())
    # Every other cached field is untouched.
    assert entry["xsize_mm"] == 1234.5 and entry["ysize_mm"] == 678.9
    assert entry["center_mm"] == [1.0, 2.0, 3.0]


def test_rename_preserves_numbered_filename_prefix(win):
    """When page_template numbering is on, the on-disk PNG is named
    "<number> <name>.png" (see cli.py). A pure rename must keep that same
    number -- only the name portion changes -- not drop the prefix or
    require a full re-render."""
    old_png = _write_facade_sections_json(win, "204 nord", extra={"name": "nord"})
    win._populate_tree()

    win._rename_item("facade", 0, "north")

    assert "nord" not in win._bg_dirty and "north" not in win._bg_dirty
    assert not old_png.exists()
    new_png = win._output_dir() / "204 north.png"
    assert new_png.is_file()
    entry = json.loads((win._output_dir() / "sections.json").read_text())["images"][0]
    assert entry["name"] == "north"
    assert entry["filepath"] == str(new_png.resolve())


def test_drop_render_metadata_removes_entry_png_and_sidecars(win):
    """Deleting an element must remove its cached render entirely — the
    sections.json entry, the PNG and any CAD sidecars — so no outdated file
    lingers in the sections folder or in later exports."""
    png = _write_facade_sections_json(win, "nord")
    out = win._output_dir()
    (out / "nord_cadview.png").write_bytes(b"\x89PNG")
    (out / "nord_fcview.png").write_bytes(b"\x89PNG")   # pre-merge legacy name
    (out / "nord_dxfview.png").write_bytes(b"\x89PNG")  # pre-merge legacy name
    (out / "nord_cadtile_r0_c0.png").write_bytes(b"\x89PNG")
    (out / "nord_cadtile_r0_c1.png").write_bytes(b"\x89PNG")

    assert win._drop_render_metadata("facade", "nord")

    assert not png.exists()
    assert not (out / "nord_cadview.png").exists()
    assert not (out / "nord_fcview.png").exists()
    assert not (out / "nord_dxfview.png").exists()
    assert not (out / "nord_cadtile_r0_c0.png").exists()
    assert not (out / "nord_cadtile_r0_c1.png").exists()
    data = json.loads((out / "sections.json").read_text())
    assert data["images"] == []


def test_drop_render_metadata_skips_inflight(win):
    png = _write_facade_sections_json(win, "nord")
    win._bg_inflight = {"nord"}
    assert not win._drop_render_metadata("facade", "nord")
    assert png.exists()


def test_drop_render_metadata_skips_during_live_foreground_run(win):
    """A delete/rename-fallback during a live foreground "Process
    all/selected" run must not race that run's own sections.json write --
    matters more now that the editing surface stays live during a
    foreground run (see gui-behavior.md's "Foreground generate no longer
    freezes editing"), which makes this reachable in normal use rather than
    only via the background queue."""
    from PyQt6.QtCore import QProcess

    class FakeProc:
        def state(self):
            return QProcess.ProcessState.Running

    png = _write_facade_sections_json(win, "nord")
    win._proc = FakeProc()
    try:
        assert not win._drop_render_metadata("facade", "nord")
        assert png.exists()
    finally:
        win._proc = None


def test_rename_falls_back_when_png_missing(win):
    """No valid cached PNG to preserve -- fall back to the normal
    discard+enqueue re-render, same as before this optimization existed."""
    _write_facade_sections_json(win, "nord")
    (win._output_dir() / "nord.png").unlink()   # PNG gone, entry still present
    win._populate_tree()

    win._rename_item("facade", 0, "north")

    assert "nord" not in win._bg_dirty
    assert "north" in win._bg_dirty


def test_rename_falls_back_on_name_collision(win):
    """Renaming to a name that already has a cached entry (a different
    element that happens to occupy that name in sections.json) must not
    clobber it -- fall back instead of overwriting someone else's PNG.
    The old name's render is dropped outright (entry + PNG): the element no
    longer answers to that name, so keeping the file would orphan it."""
    _write_facade_sections_json(win, "nord")
    out = win._output_dir()
    (out / "eastwing.png").write_bytes(b"\x89PNG")
    data = json.loads((out / "sections.json").read_text())
    data["images"].append({
        "type": "facade", "name": "eastwing", "filepath": str(out / "eastwing.png"),
        "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0],
    })
    (out / "sections.json").write_text(json.dumps(data))
    win._populate_tree()

    win._rename_item("facade", 0, "eastwing")   # collides in sections.json

    assert "nord" not in win._bg_dirty
    assert "eastwing" in win._bg_dirty
    # The collided entry's PNG survives untouched; the outdated old-name
    # render is gone from disk and sections.json.
    assert (out / "eastwing.png").is_file()
    assert not (out / "nord.png").exists()
    data_after = json.loads((out / "sections.json").read_text())
    assert {i["name"] for i in data_after["images"]} == {"eastwing"}


def test_cancel_requeues_inflight(win):
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    assert win._bg_inflight == {"nord"}
    win._bg_cancel(requeue=True)
    assert win._bg_dirty == {"nord"} and win._bg_inflight == set()
    assert not win._bg_timer.isActive()


def test_shutdown_clears_everything_and_shadow(win):
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    shadow = win._toml_path.parent / ".Proj.autogen.toml"
    assert shadow.is_file()
    win._bg_shutdown()
    assert win._bg_dirty == set() == win._bg_inflight == win._bg_failed
    assert not shadow.exists()


# ── foreground run clears dirty for what it rendered ─────────────────────────
# _run_launch_dirty is the snapshot _run_generate takes right after _save(),
# i.e. "what's dirty as of the state this run will actually render." Tests
# set it explicitly to simulate that snapshot without going through the full
# _run_generate flow (subprocess launch, _save(), etc.).

def test_foreground_done_clears_only_names(win):
    win._bg_dirty = {"nord", "sud"}
    win._run_launch_dirty = {"nord", "sud"}   # both were dirty at launch

    class FakeProc:
        def arguments(self):
            return ["-m", "cloud2section", "run", "x.toml", "--only", "nord"]

        def state(self):
            from PyQt6.QtCore import QProcess
            return QProcess.ProcessState.Running   # blocks the bg resume

    win._proc = FakeProc()
    try:
        win._on_proc_done(0, None)
        assert win._bg_dirty == {"sud"}
    finally:
        win._proc = None


def test_foreground_done_all_clears_everything(win):
    win._bg_dirty = {"nord", "sud"}
    win._bg_failed = {"nord"}
    win._run_launch_dirty = {"nord", "sud"}   # both were dirty at launch

    class FakeProc:
        def arguments(self):
            return ["-m", "cloud2section", "run", "x.toml"]

        def state(self):
            from PyQt6.QtCore import QProcess
            return QProcess.ProcessState.NotRunning

    win._proc = FakeProc()
    try:
        win._on_proc_done(0, None)
        # _bg_dirty ends up empty, so _on_proc_done's own _bg_maybe_start()
        # call is a no-op (guarded by `if self._bg_dirty:`). _renumber_metadata_only
        # still runs unconditionally and checks .state() (project has a default
        # page_template, so numbering is active) -- NotRunning lets it proceed.
        assert win._bg_dirty == set() and win._bg_failed == set()
    finally:
        win._proc = None


def test_foreground_done_keeps_edit_made_during_the_run_dirty(win):
    """Regression test: editing an element (e.g. its point size) WHILE a full
    "Process all" run is already in flight must not have its dirty flag wiped
    when that run completes -- the run's output can't possibly reflect an
    edit made after it launched. Before the fix, _on_proc_done unconditionally
    cleared _bg_dirty for a no-"--only" run, silently losing that edit: it
    stayed marked dirty only until the run finished, then was cleared as if
    it had been rendered, and the background queue never picked it up.

    _on_proc_done resumes the background queue itself once it's done (calls
    _bg_maybe_start()), which -- since the fixture has a real toml_path/cloud
    and _bg_spawn stubbed -- immediately moves any still-dirty, still-valid
    name from _bg_dirty into _bg_inflight. So "not lost" means "still dirty
    OR now in flight", not "still literally in _bg_dirty"."""
    win._run_launch_dirty = {"nord"}          # only "nord" was dirty at launch
    win._bg_dirty = {"nord", "sud"}           # "sud" got edited mid-run

    class FakeProc:
        def arguments(self):
            return ["-m", "cloud2section", "run", "x.toml"]   # full run, no --only

        def state(self):
            from PyQt6.QtCore import QProcess
            return QProcess.ProcessState.NotRunning   # this proc just finished

    win._proc = FakeProc()
    try:
        win._on_proc_done(0, None)
        assert "nord" not in win._bg_dirty and "nord" not in win._bg_inflight
        assert "sud" in (win._bg_dirty | win._bg_inflight)
    finally:
        win._proc = None


def test_foreground_done_only_run_keeps_unrelated_mid_run_edit_dirty(win):
    """Same race, but for a --only run: editing a DIFFERENT element while a
    --only render for one element is in flight must not clear the other
    element's dirty flag either."""
    win._run_launch_dirty = {"nord"}
    win._bg_dirty = {"nord", "sud"}   # "sud" edited mid-run, unrelated to --only nord

    class FakeProc:
        def arguments(self):
            return ["-m", "cloud2section", "run", "x.toml", "--only", "nord"]

        def state(self):
            from PyQt6.QtCore import QProcess
            return QProcess.ProcessState.Running   # blocks the bg resume

    win._proc = FakeProc()
    try:
        win._on_proc_done(0, None)
        assert win._bg_dirty == {"sud"}
    finally:
        win._proc = None


# ── drawing enqueues ─────────────────────────────────────────────────────────

def test_draw_enqueues_new_item(win):
    win._on_facade_drawn("section", [0.0, 0.0], [5.0, 5.0])
    new_name = win._state["sections"][-1]["name"]
    assert new_name in win._bg_dirty
    assert win._bg_timer.isActive()


# ── on-load staleness enqueue ────────────────────────────────────────────────

def test_load_file_enqueues_stale_sections(app, tmp_path):
    toml = tmp_path / "P.toml"
    toml.write_text(
        '[project]\nname = "P"\noutput_dir = "sections"\n\n'
        '[[clouds]]\nname = "scan.laz"\npath = "scan.laz"\n\n'
        '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n',
        encoding="utf-8",
    )
    (tmp_path / "scan.laz").touch()
    w = MainWindow()
    try:
        w._load_file(toml)               # no sections.json → everything stale
        assert w._bg_dirty == {"nord"}
        assert w._bg_timer.isActive()
    finally:
        w._bg_shutdown()
        w._dirty = False
        w.close()


def test_load_file_geometry_change_detected(app, tmp_path):
    import json as jsonlib
    toml = tmp_path / "P.toml"
    toml.write_text(
        '[project]\nname = "P"\noutput_dir = "sections"\n\n'
        '[[clouds]]\nname = "scan.laz"\npath = "scan.laz"\n\n'
        '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n',
        encoding="utf-8",
    )
    (tmp_path / "scan.laz").touch()
    sections = tmp_path / "sections"; sections.mkdir()
    png = sections / "nord.png"; png.write_bytes(b"\x89PNG")
    def write_meta(p2):
        (sections / "sections.json").write_text(jsonlib.dumps({
            "project": "P", "images": [{
                "name": "nord", "type": "facade", "filepath": str(png),
                "p1_xy": [0.0, 0.0], "p2_xy": p2}]}))

    write_meta([10.0, 0.0])              # matches the TOML → up to date
    w = MainWindow()
    try:
        w._load_file(toml)
        assert w._bg_dirty == set()

        write_meta([9.0, 0.0])           # rendered with OLD geometry → stale
        w2 = MainWindow()
        try:
            w2._load_file(toml)
            assert w2._bg_dirty == {"nord"}
        finally:
            w2._bg_shutdown(); w2._dirty = False; w2.close()
    finally:
        w._bg_shutdown()
        w._dirty = False
        w.close()


# ── Cell size / transparent-background / tile-big-PNG (Project settings >
# Settings tab, v0.34.0 -- moved from the Clouds panel and staged; see
# tests/test_gui_window.py for the dialog-level staging/defaults coverage).
# These exercise the actual background-queue integration on Save: every
# element in the project (both "nord" and "sud" here) gets enqueued.

def test_settings_save_cell_size_change_enqueues_everything(win):
    win._settings_dlg.refresh(win._state)
    win._bg_dirty.clear()
    win._settings_dlg._cell_size_combo.setCurrentText("2 mm")
    win._settings_dlg._on_save()
    assert win._state["project"]["cell_size"] == pytest.approx(0.002)
    assert win._bg_dirty == {"nord", "sud"}
    assert win._dirty is True


def test_settings_save_reselecting_same_cell_size_is_a_noop(win):
    win._settings_dlg.refresh(win._state)
    win._bg_dirty.clear()
    win._dirty = False
    win._settings_dlg._cell_size_combo.setCurrentText("5 mm")   # already the default
    win._settings_dlg._on_save()
    assert win._bg_dirty == set()


def test_settings_save_transparent_bg_change_enqueues_everything(win):
    win._state["project"]["transparent_background"] = False
    win._settings_dlg.refresh(win._state)
    win._bg_dirty.clear()
    win._settings_dlg._transparent_bg_cb.setChecked(True)
    win._settings_dlg._on_save()
    assert win._state["project"]["transparent_background"] is True
    assert win._bg_dirty == {"nord", "sud"}
    assert win._dirty is True


def test_settings_save_dark_bg_change_enqueues_everything(win):
    win._state["project"]["dark_background"] = False
    win._settings_dlg.refresh(win._state)
    win._bg_dirty.clear()
    win._settings_dlg._dark_bg_cb.setChecked(True)
    win._settings_dlg._on_save()
    assert win._state["project"]["dark_background"] is True
    assert win._bg_dirty == {"nord", "sud"}
    assert win._dirty is True


def test_settings_save_tile_big_png_change_does_not_enqueue(win):
    """tile_big_png only affects export-time tiling, not rendered pixels --
    unlike cell size/transparent background, toggling it must not touch the
    background render queue at all."""
    win._settings_dlg.refresh(win._state)
    win._bg_dirty.clear()
    win._settings_dlg._tile_big_png_cb.setChecked(False)
    win._settings_dlg._on_save()
    assert win._state["project"]["tile_big_png"] is False
    assert win._bg_dirty == set()


def test_settings_refresh_never_fires_change_handlers(win):
    """Opening/refreshing the dialog must only ever *display* the stored
    values, never enqueue a re-render just from opening a project."""
    win._state["project"]["cell_size"] = 0.004
    win._state["project"]["transparent_background"] = True
    win._bg_dirty.clear()
    win._settings_dlg.refresh(win._state)
    assert win._settings_dlg._cell_size_combo.currentText() == "4 mm"
    assert win._settings_dlg._transparent_bg_cb.isChecked() is True
    assert win._bg_dirty == set()


# ── reorder auto-renumber (metadata-only, no re-render) ──────────────────────

def _write_numbered_sections_json(win, entries):
    """sections.json + real PNGs for already-rendered elements whose on-disk
    stems carry drawing-number prefixes ({stem: name} pairs, geometry
    matching the fixture facades so nothing reads as stale)."""
    out = win._output_dir()
    out.mkdir(parents=True, exist_ok=True)
    images = []
    for stem, name in entries:
        png = out / f"{stem}.png"
        png.write_bytes(b"\x89PNG")
        images.append({
            "type": "facade", "name": name, "filepath": str(png),
            "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0],
            "xsize_mm": 1234.5, "ysize_mm": 678.9,
        })
    (out / "sections.json").write_text(
        json.dumps({"project": "My House", "images": images}))
    return out


def test_reorder_renames_numbered_pngs_without_rerender(win):
    """Dragging an element to a new tree position shifts the drawing numbers;
    the cached PNGs must be renamed in place (pixels unchanged) and the
    sections.json images array re-sorted to the new order — with nothing
    enqueued for re-render."""
    win._state["project"]["page_template"] = "tpl.svg"
    # No include_layout -> the shared 900+ shelf: nord=900, sud=901.
    out = _write_numbered_sections_json(win, [("900 nord", "nord"),
                                              ("901 sud", "sud")])
    win._populate_tree()

    win._on_tree_reordered("facade", 0, 2)     # nord after sud

    assert win._bg_dirty == set()
    assert (out / "900 sud.png").is_file()
    assert (out / "901 nord.png").is_file()
    assert not (out / "900 nord.png").exists()
    assert not (out / "901 sud.png").exists()
    data = json.loads((out / "sections.json").read_text())
    assert [i["name"] for i in data["images"]] == ["sud", "nord"]
    assert data["images"][0]["filepath"] == str((out / "900 sud.png").resolve())
    assert data["images"][1]["filepath"] == str((out / "901 nord.png").resolve())
    # Untouched cached fields survive.
    assert data["images"][0]["xsize_mm"] == 1234.5


def test_reorder_without_template_touches_nothing(win):
    """Numbering is off without a page_template — plain-name filenames can't
    drift, so a reorder must not rename or enqueue anything."""
    win._state["project"]["page_template"] = ""   # override the built-in default
    out = _write_numbered_sections_json(win, [("nord", "nord"), ("sud", "sud")])
    win._populate_tree()
    win._on_tree_reordered("facade", 0, 2)
    assert win._bg_dirty == set()
    assert (out / "nord.png").is_file() and (out / "sud.png").is_file()
    data = json.loads((out / "sections.json").read_text())
    # Order still reconciled? No — renumber is a no-op entirely without numbering.
    assert [i["name"] for i in data["images"]] == ["nord", "sud"]


def test_renumber_falls_back_to_enqueue_when_png_missing(win):
    win._state["project"]["page_template"] = "tpl.svg"
    out = _write_numbered_sections_json(win, [("900 nord", "nord"),
                                              ("901 sud", "sud")])
    (out / "900 nord.png").unlink()
    win._populate_tree()

    win._on_tree_reordered("facade", 0, 2)     # nord now 901, sud now 900

    assert "nord" in win._bg_dirty             # rename impossible -> re-render
    assert (out / "900 sud.png").is_file()     # the healthy one still renamed


def test_renumber_deferred_while_batch_inflight(win):
    """A reorder during a running background batch must not race its
    sections.json write — disk untouched now, reconciled from _bg_on_done."""
    win._state["project"]["page_template"] = "tpl.svg"
    out = _write_numbered_sections_json(win, [("900 nord", "nord"),
                                              ("901 sud", "sud")])
    win._populate_tree()
    win._bg_inflight = {"sud"}

    win._on_tree_reordered("facade", 0, 2)
    assert (out / "900 nord.png").is_file()    # untouched mid-batch

    win._bg_proc = None
    win._bg_on_done(0)                         # batch over -> deferred reconcile
    assert (out / "900 sud.png").is_file()
    assert (out / "901 nord.png").is_file()


def test_include_layout_toggle_renumbers_siblings(win):
    """Giving one element a layout number moves it into the 200+ range and
    shifts the 900+ shelf — siblings' cached filenames follow, no re-render."""
    win._state["project"]["page_template"] = "tpl.svg"
    out = _write_numbered_sections_json(win, [("900 nord", "nord"),
                                              ("901 sud", "sud")])
    win._state["facades"][0]["include_layout"] = True   # nord -> 200, sud -> 900
    win._populate_tree()

    win._renumber_metadata_only()

    assert (out / "200 nord.png").is_file()
    assert (out / "900 sud.png").is_file()
    assert win._bg_dirty == set()


def test_stale_export_names_flags_wrong_number(win):
    """The export staleness check backstops any renumber the metadata path
    couldn't do: a cached filename with the wrong number counts as stale."""
    win._state["project"]["page_template"] = "tpl.svg"
    _write_numbered_sections_json(win, [("900 nord", "nord"), ("901 sud", "sud")])
    assert win._stale_export_names() == set()          # numbers match order
    win._state["facades"].reverse()                    # sud first now
    assert win._stale_export_names() == {"nord", "sud"}


# ── queue retries when a blocking state ends (v0.24.0 bugfix) ────────────────
# Elements drawn while the non-modal preview loader ran used to sit in
# _bg_dirty forever: the loader guard skipped the batch and nothing retried.

class _FakeLoader:
    def __init__(self, running=True):
        self._running = running

    def isRunning(self):
        return self._running


def test_maybe_start_rearms_timer_while_loader_runs(win):
    win._loader = _FakeLoader(running=True)
    win._bg_enqueue("nord")
    win._bg_timer.stop()
    win._bg_maybe_start()
    assert win._spawned == []
    assert win._bg_dirty == {"nord"}
    assert win._bg_timer.isActive()        # self-heals on the next tick
    win._loader = None


def test_loader_finish_starts_pending_batch(win):
    """The _on_load_ready tail call: once the loader stops running, the
    queue starts the batch that was blocked during the load."""
    win._loader = _FakeLoader(running=True)
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    assert win._spawned == []
    win._loader._running = False           # load finished
    win._bg_maybe_start()                  # what _on_load_ready now calls
    assert len(win._spawned) == 1
    win._loader = None


def test_no_rearm_for_persistent_guards(win):
    """No-TOML / no-clouds guards must NOT re-arm the timer (nothing will
    unblock them without a user action, which retries anyway)."""
    win._toml_path = None
    win._bg_enqueue("nord")
    win._bg_timer.stop()
    win._bg_maybe_start()
    assert not win._bg_timer.isActive()


# ── status-bar progress from the batch's own output ──────────────────────────

def test_bg_output_updates_status_progress(win):
    class FakeProc:
        def __init__(self, chunks):
            self._chunks = chunks

        def readAllStandardOutput(self):
            return self._chunks.pop(0).encode()

        def state(self):
            from PyQt6.QtCore import QProcess
            return QProcess.ProcessState.Running

    win._bg_inflight = {"nord", "sud"}
    win._bg_progress = 0
    win._bg_proc = FakeProc(["  ▸ rendering nord …\n",
                             "    nord: 10×10 px\n  ▸ rendering sud …\n"])
    win._bg_on_output()
    assert win._status.currentMessage() == "Background render: nord (1/2)…"
    win._bg_on_output()
    assert win._status.currentMessage() == "Background render: sud (2/2)…"
    win._bg_proc = None


# ── non-modal activity indicator ─────────────────────────────────────────────

def test_bg_batch_start_shows_activity_bar_not_a_dialog(win):
    """The background queue shows the same non-modal status-bar pair as
    export/foreground generate (real user request: no activity's progress
    may block window interaction) -- indeterminate until a streaming job
    reports a real percentage."""
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    assert not win._activity_progress_bar.isHidden()
    assert not win._activity_cancel_btn.isHidden()
    assert win._activity_progress_bar.maximum() == 0   # indeterminate


def test_bg_output_streaming_percent_drives_activity_bar(win):
    class FakeProc:
        def __init__(self, chunks):
            self._chunks = chunks

        def readAllStandardOutput(self):
            return self._chunks.pop(0).encode()

        def state(self):
            from PyQt6.QtCore import QProcess
            return QProcess.ProcessState.Running

    win._bg_inflight = {"nord"}
    win._bg_progress = 0
    win._bg_proc = FakeProc([
        "  ▸ rendering nord …\n",
        "    nord: streaming 12%\n",
        "    nord: streaming 57%\n",
    ])
    win._bg_on_output()   # job start -> indeterminate
    assert win._activity_progress_bar.maximum() == 0
    win._bg_on_output()   # first percent line -> determinate
    assert win._activity_progress_bar.maximum() == 100
    assert win._activity_progress_bar.value() == 12
    win._bg_on_output()   # a later chunk with two lines -> last one wins
    assert win._activity_progress_bar.value() == 57
    win._bg_proc = None


def test_bg_on_done_hides_activity_bar(win):
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    win._bg_inflight = {"nord"}
    win._bg_on_done(0)
    assert win._activity_progress_bar.isHidden()
    assert win._activity_cancel_btn.isHidden()


def test_bg_on_done_failure_hides_activity_bar(win):
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    win._bg_inflight = {"nord"}
    win._bg_on_done(1)
    assert win._activity_progress_bar.isHidden()
    assert win._activity_cancel_btn.isHidden()


def test_bg_on_done_hides_activity_bar_even_when_next_batch_cant_start(win):
    """Regression: hiding used to happen only in the 'nothing left dirty'
    branch, relying on the next _bg_maybe_start() call to hide it
    otherwise -- but _bg_maybe_start's own guards (no clouds, no TOML, no
    still-valid dirty names) can no-op without spawning OR hiding anything,
    which left the bar stuck visible with nothing actually running."""
    win._bg_enqueue("nord")
    win._bg_maybe_start()
    win._bg_inflight = {"nord"}
    win._bg_dirty = {"sud"}          # something still dirty...
    win._state["clouds"] = []        # ...but _bg_maybe_start can't start it
    win._bg_on_done(0)
    assert win._activity_progress_bar.isHidden()
    assert win._activity_cancel_btn.isHidden()


# ── staleness tolerance matches TOML precision (v0.24.0 bugfix) ──────────────

def test_freshly_drawn_precision_is_not_stale(win):
    """A canvas-drawn element keeps full float precision in memory while the
    render reads the 4-decimal TOML value -- that difference (max 5e-5) must
    NOT count as stale, or every new element re-renders on every export."""
    win._state["project"]["page_template"] = ""   # isolate from number-mismatch staleness
    win._state["facades"][0]["p2"] = [10.00003, 0.0]     # unsaved precision
    _write_facade_sections_json(win, "nord")             # rendered at 10.0
    win._state["facades"] = win._state["facades"][:1]
    assert win._stale_export_names() == set()


def test_real_move_is_still_stale(win):
    win._state["facades"][0]["p2"] = [10.01, 0.0]        # 1 cm: a real edit
    _write_facade_sections_json(win, "nord")             # rendered at 10.0
    win._state["facades"] = win._state["facades"][:1]
    assert win._stale_export_names() == {"nord"}


def test_preview_load_stops_running_batch_one_progress_bar(win, monkeypatch):
    """Real report: cancel a preview load, the queue starts a batch, then
    entering Align starts a new load -> two progress bars side by side. A
    new load now stops (and requeues) the running batch."""
    from PyQt6.QtCore import QProcess

    class RunningProc:
        def state(self):
            return QProcess.ProcessState.Running
        def processId(self):
            return 0
        def kill(self):
            pass
        def waitForFinished(self, *_a):
            return True
        finished = errorOccurred = readyReadStandardOutput = type(
            "S", (), {"disconnect": lambda self: None})()

    import cloud2section.gui_clouds as gc
    monkeypatch.setattr(gc, "CloudLoader", lambda *a, **k: type("L", (), {
        "progress": type("Sig", (), {"connect": lambda s, f: None})(),
        "ready": type("Sig", (), {"connect": lambda s, f: None})(),
        "error": type("Sig", (), {"connect": lambda s, f: None})(),
        "finished": type("Sig", (), {"connect": lambda s, f: None})(),
        "start": lambda self: None, "isRunning": lambda self: True,
        "requestInterruption": lambda self: None, "deleteLater": lambda self: None,
    })())
    win._bg_proc = RunningProc()
    win._bg_inflight = {"nord"}
    win._activity_progress_bar.setVisible(True)
    win._start_cloud_load([win._toml_path.parent / "scan.laz"])
    assert win._bg_proc is None
    assert "nord" in win._bg_dirty                       # requeued, not lost
    assert not win._activity_progress_bar.isVisibleTo(win)
    assert win._load_progress_bar.isVisibleTo(win)
    win._loader = None
