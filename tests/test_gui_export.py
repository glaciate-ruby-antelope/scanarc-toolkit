"""GUI Export menu tests (offscreen QApplication)."""

import json
import os
from pathlib import Path

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox   # noqa: E402
from PyQt6.QtCore import QProcess                        # noqa: E402

import cloud2section.gui as gui                           # noqa: E402
from cloud2section.gui import MainWindow                  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app, tmp_path):
    w = MainWindow()
    w._toml_path = tmp_path / "Proj.toml"
    w._state["project"]["name"] = "My House"
    # This file's staleness/export-readiness matrix is orthogonal to the
    # built-in-template-by-default feature (see gui._default_state) and
    # fixtures write plain unnumbered PNG filenames throughout -- opt out of
    # numbering explicitly so `_stale_export_names` compares apples to apples.
    w._state["project"]["page_template"] = ""
    w._state["facades"] = [_facade("nord")]
    w._state["plans"] = [_plan("EG")]
    w._write_current()
    yield w
    w._bg_shutdown()
    w._dirty = False        # a modal save prompt in closeEvent would hang pytest
    w.close()


def _facade(name):
    return {"name": name, "p1": [0.0, 0.0], "p2": [10.0, 0.0],
            "w_front": None, "w_back": None, "slab_depth": None,
            "cell_size": None, "n_voxel_layers": None, "render_mode": None,
            "point_size": None, "cut_point_size": None, "clouds": None}


def _plan(name):
    return {"name": name, "z_bottom": 0.0, "z_top": 3.0,
            "cell_size": None, "n_voxel_layers": None, "render_mode": None,
            "point_size": None, "clouds": None}


def _write_sections_json(win, names, with_png=True):
    """sections.json whose entries match the fixture elements' geometry."""
    out = win._output_dir()
    out.mkdir(parents=True, exist_ok=True)
    by_name = {d["name"]: (d, t)
               for key, t in (("facades", "facade"), ("sections", "section"),
                              ("plans", "plan"))
               for d in win._state.get(key, [])}
    images = []
    for n in names:
        png = out / f"{n}.png"
        if with_png:
            png.write_bytes(b"\x89PNG")
        item, sec_type = by_name.get(n, ({}, "facade"))
        entry = {"name": n, "type": sec_type, "filepath": str(png)}
        if sec_type == "plan":
            entry["z_bottom"] = item.get("z_bottom", 0.0)
            entry["z_top"] = item.get("z_top", 3.0)
        else:
            entry["p1_xy"] = item.get("p1", [0.0, 0.0])
            entry["p2_xy"] = item.get("p2", [10.0, 0.0])
        images.append(entry)
    (out / "sections.json").write_text(
        json.dumps({"project": "My House", "images": images}))


# ── menu ─────────────────────────────────────────────────────────────────────

def test_export_menu_actions_exist(win):
    labels = {a.text() for a in (win._export_dxf_act, win._export_ifc_act,
                                 win._export_macro_act)}
    assert labels >= {"Export DXF…", "Export IFC…", "Export FreeCAD Macro"}
    # Export is a submenu of File, not a top-level menu.
    top = [m.title() for m in win.menuBar().findChildren(QMenu)
           if m.parent() is win.menuBar()]
    assert "Export" not in top
    assert win._export_menu.title() == "Export"
    file_menu = next(m for m in win.menuBar().findChildren(QMenu)
                     if m.title() == "File")
    assert win._export_menu.parent() is file_menu
    assert {a.text() for a in win._export_menu.actions()} >= labels


# ── Process menu: parallel jobs ─────────────────────────────────────────────

def test_process_all_requests_auto_jobs(win, monkeypatch):
    runs = []
    monkeypatch.setattr(win, "_run_generate", lambda extra: runs.append(extra))
    win._generate_all()
    assert runs == [["--jobs", "0"]]


def test_process_selected_stays_sequential(win, monkeypatch):
    runs = []
    monkeypatch.setattr(win, "_run_generate", lambda extra: runs.append(extra))
    win._selected_key = ("facade", 0)
    win._generate_selected()
    assert runs == [["--only", "nord"]]


# ── staleness matrix ─────────────────────────────────────────────────────────

def test_stale_all_when_no_sections_json(win):
    assert win._stale_export_names() == {"nord", "EG"}


def test_stale_empty_when_complete(win):
    _write_sections_json(win, ["nord", "EG"])
    assert win._stale_export_names() == set()


def test_stale_missing_name(win):
    _write_sections_json(win, ["nord"])          # EG absent from json
    assert win._stale_export_names() == {"EG"}


def test_stale_missing_png(win):
    _write_sections_json(win, ["nord", "EG"])
    (win._output_dir() / "nord.png").unlink()
    assert win._stale_export_names() == {"nord"}


def test_stale_includes_bg_dirty(win):
    _write_sections_json(win, ["nord", "EG"])
    win._bg_dirty.add("nord")
    assert win._stale_export_names() == {"nord"}
    win._bg_dirty.clear()


# ── _ensure_ready_for_export ────────────────────────────────────────────────

def test_ready_no_elements(win, monkeypatch):
    win._state["facades"] = []
    win._state["plans"] = []
    infos = []
    monkeypatch.setattr(QMessageBox, "information",
                        staticmethod(lambda *a, **k: infos.append(a)))
    assert win._ensure_ready_for_export("dxf") is False
    assert infos


def test_ready_when_fresh(win):
    _write_sections_json(win, ["nord", "EG"])
    assert win._ensure_ready_for_export("dxf") is True


def test_ready_renders_stale_subset_then_chains(win, monkeypatch):
    _write_sections_json(win, ["EG"])            # nord stale
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    runs = []
    monkeypatch.setattr(win, "_run_generate", lambda extra: runs.append(extra))
    assert win._ensure_ready_for_export("dxf") is False
    assert win._pending_export == "dxf"
    assert runs == [["--only", "nord"]]


def test_ready_renders_all_when_everything_stale(win, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    runs = []
    monkeypatch.setattr(win, "_run_generate", lambda extra: runs.append(extra))
    assert win._ensure_ready_for_export("ifc") is False
    assert runs == [[]]


def test_ready_user_declines_render(win, monkeypatch):
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Cancel))
    runs = []
    monkeypatch.setattr(win, "_run_generate", lambda extra: runs.append(extra))
    assert win._ensure_ready_for_export("dxf") is False
    assert runs == [] and win._pending_export is None


# ── _run_export spawning ─────────────────────────────────────────────────────

class RecordingProc(QProcess):
    calls: list = []

    def start(self, prog, args):                 # never actually spawn
        RecordingProc.calls.append((prog, list(args)))


@pytest.fixture
def record_proc(monkeypatch):
    RecordingProc.calls = []
    monkeypatch.setattr(gui, "QProcess", RecordingProc)
    monkeypatch.setattr("cloud2section.gui_render.QProcess", RecordingProc)
    return RecordingProc.calls


def test_run_export_dxf_argv(win, record_proc):
    _write_sections_json(win, ["nord", "EG"])
    win._run_export("dxf")
    assert len(record_proc) == 1
    _, args = record_proc[0]
    i = args.index("export")           # c2s: args start there; python: after "-m cloud2section"
    assert args[:i] in ([], ["-m", "cloud2section"])
    assert args[i:i + 2] == ["export", "dxf"]
    assert args[i + 2].endswith("Proj.toml")
    assert "--force" not in args


def test_run_export_dxf_overwrite_cancel(win, record_proc, monkeypatch):
    _write_sections_json(win, ["nord", "EG"])
    (win._toml_path.parent / "My_House.dxf").write_bytes(b"old dxf")
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Cancel))
    win._run_export("dxf")
    assert record_proc == []


def test_run_export_dxf_overwrite_confirmed(win, record_proc, monkeypatch):
    _write_sections_json(win, ["nord", "EG"])
    (win._toml_path.parent / "My_House.dxf").write_bytes(b"old dxf")
    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    win._run_export("dxf")
    assert len(record_proc) == 1
    _, args = record_proc[0]
    i = args.index("export")
    assert args[i:i + 2] == ["export", "dxf"]


def test_run_export_macro_no_prompt(win, record_proc, monkeypatch):
    _write_sections_json(win, ["nord", "EG"])
    (win._toml_path.parent / "My_House.FCMacro").write_text("old")

    def boom(*a, **k):
        raise AssertionError("macro export must not prompt")

    monkeypatch.setattr(QMessageBox, "question", staticmethod(boom))
    win._run_export("macro")
    assert len(record_proc) == 1


# ── non-modal activity indicator ─────────────────────────────────────────────

def test_run_export_shows_activity_bar_not_a_dialog(win, record_proc):
    """Export shows the same non-modal status-bar pair as the background
    render queue and foreground generate (real user request: no activity's
    progress may block window interaction) -- indeterminate, since export
    never streams progress."""
    _write_sections_json(win, ["nord", "EG"])
    win._run_export("dxf")
    assert not win._activity_progress_bar.isHidden()
    assert not win._activity_cancel_btn.isHidden()


def test_export_done_hides_activity_bar(win, record_proc):
    _write_sections_json(win, ["nord", "EG"])
    win._run_export("dxf")
    win._on_export_done(0, "dxf", win._toml_path.parent / "My_House.dxf")
    assert win._activity_progress_bar.isHidden()
    assert win._activity_cancel_btn.isHidden()


def test_cancel_export_disconnects_before_killing(win, monkeypatch):
    """A deliberate cancel must not let the kill's eventual finished()
    still fire _on_export_done with a nonzero code -- that would
    misreport this as "Export failed" instead of the cancel it was."""
    from PyQt6.QtCore import QProcess

    calls = []
    monkeypatch.setattr(gui, "_kill_process_tree", lambda proc: calls.append(proc))
    monkeypatch.setattr("cloud2section.gui_render._kill_process_tree", lambda proc: calls.append(proc))

    class FakeExportProc:
        def state(self):
            return QProcess.ProcessState.Running
        finished = type("Sig", (), {"disconnect": lambda self: None})()
        errorOccurred = finished
        readyReadStandardOutput = finished

    win._export_proc = FakeExportProc()
    try:
        win._cancel_export()
        assert calls == [win._export_proc]
        assert win._activity_progress_bar.isHidden()
        assert win._activity_cancel_btn.isHidden()
    finally:
        # _cancel_export doesn't null out self._export_proc (matches
        # _cancel_generate) -- leaving the fake "Running" stand-in in place
        # would make the fixture's real win.close() (during teardown) think
        # an export is still in flight and pop a real, unmocked "Quit
        # anyway?" confirmation dialog, which hangs forever under offscreen
        # with no user to click it (see test_gui_cancel.py's equivalent note).
        win._export_proc = None


# ── "too big for CAD -- enable tiles?" prompt (_maybe_offer_tiling) ──────────

def _ask(monkeypatch, answer):
    asked = []

    def q(*a, **k):
        asked.append(a)
        return answer
    monkeypatch.setattr(QMessageBox, "question", staticmethod(q))
    return asked


def test_offer_tiling_yes_enables_and_saves(win, monkeypatch):
    _write_sections_json(win, ["nord", "EG"])
    monkeypatch.setattr(gui, "images_needing_tiles", lambda imgs: ["EG"])
    monkeypatch.setattr("cloud2section.gui_render.images_needing_tiles", lambda imgs: ["EG"])
    asked = _ask(monkeypatch, QMessageBox.StandardButton.Yes)
    assert win._maybe_offer_tiling() is True
    assert len(asked) == 1 and "EG" in asked[0][2]
    assert win._state["project"]["tile_big_png"] is True
    assert "tile_big_png = true" in win._toml_path.read_text(encoding="utf-8")
    assert win._settings_dlg._tile_big_png_cb.isChecked()
    # Already on: never asks again.
    assert win._maybe_offer_tiling() is False
    assert len(asked) == 1


def test_offer_tiling_no_is_remembered_until_new_image(win, monkeypatch):
    _write_sections_json(win, ["nord", "EG"])
    big = ["EG"]
    monkeypatch.setattr(gui, "images_needing_tiles", lambda imgs: list(big))
    monkeypatch.setattr("cloud2section.gui_render.images_needing_tiles", lambda imgs: list(big))
    asked = _ask(monkeypatch, QMessageBox.StandardButton.No)
    assert win._maybe_offer_tiling() is False
    assert not win._state["project"].get("tile_big_png")
    assert win._maybe_offer_tiling() is False
    assert len(asked) == 1                      # declined once, not nagged
    big.append("nord")                          # a newly oversized image
    win._maybe_offer_tiling()
    assert len(asked) == 2 and "nord" in asked[1][2] and "EG" not in asked[1][2]


def test_offer_tiling_silent_when_nothing_oversized(win, monkeypatch):
    _write_sections_json(win, ["nord", "EG"])

    def boom(*a, **k):
        raise AssertionError("must not prompt")
    monkeypatch.setattr(QMessageBox, "question", staticmethod(boom))
    assert win._maybe_offer_tiling() is False   # real fixture PNGs are tiny


def test_export_offers_tiling_before_running(win, record_proc, monkeypatch):
    _write_sections_json(win, ["nord", "EG"])
    monkeypatch.setattr(gui, "images_needing_tiles", lambda imgs: ["EG"])
    monkeypatch.setattr("cloud2section.gui_render.images_needing_tiles", lambda imgs: ["EG"])
    _ask(monkeypatch, QMessageBox.StandardButton.Yes)
    win._run_export("macro")
    assert len(record_proc) == 1
    assert "tile_big_png = true" in win._toml_path.read_text(encoding="utf-8")
