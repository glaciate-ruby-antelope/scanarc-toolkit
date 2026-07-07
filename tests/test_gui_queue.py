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
    assert argv[:3] == ["-m", "cloud2section", "run"]
    assert argv[3] == str(shadow)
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
    clobber it -- fall back instead of overwriting someone else's PNG."""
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
    # Nothing was touched on disk before the collision was detected.
    assert (out / "nord.png").is_file()
    data_after = json.loads((out / "sections.json").read_text())
    assert {i["name"] for i in data_after["images"]} == {"nord", "eastwing"}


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

def test_foreground_done_clears_only_names(win):
    win._bg_dirty = {"nord", "sud"}

    class FakeProc:
        def arguments(self):
            return ["-m", "cloud2section", "run", "x.toml", "--only", "nord"]

        def state(self):
            from PyQt6.QtCore import QProcess
            return QProcess.ProcessState.Running   # blocks the bg resume

    win._proc = FakeProc()
    win._on_proc_done(0, None)
    assert win._bg_dirty == {"sud"}
    win._proc = None


def test_foreground_done_all_clears_everything(win):
    win._bg_dirty = {"nord", "sud"}
    win._bg_failed = {"nord"}

    class FakeProc:
        def arguments(self):
            return ["-m", "cloud2section", "run", "x.toml"]

    win._proc = FakeProc()
    win._on_proc_done(0, None)
    assert win._bg_dirty == set() and win._bg_failed == set()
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
