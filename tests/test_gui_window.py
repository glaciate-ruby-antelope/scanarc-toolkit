"""Window-chrome behaviour: title bar, Project Information dialog, and the
non-blocking preview load (offscreen QApplication)."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication   # noqa: E402

from cloud2section.gui import MainWindow, CloudLoader   # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def win(app, tmp_path):
    w = MainWindow()
    w._toml_path = tmp_path / "MyProj.toml"
    w._state["project"]["name"] = "My House"
    w._state["project"]["cell_size"] = 0.002
    w._state["clouds"] = [{"name": "lidar", "path": "cloud/lidar.laz"}]
    w._state["facades"] = [_facade("nord")]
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


# ── window title ─────────────────────────────────────────────────────────────

def test_title_is_just_app_name(win):
    assert win.windowTitle() == "cloud2section"


def test_title_stays_app_name_when_dirty(win):
    win._mark_dirty()
    win._update_title()
    assert win.windowTitle() == "cloud2section"


def test_title_unaffected_by_no_project(app):
    w = MainWindow()
    assert w.windowTitle() == "cloud2section"
    w.close()


# ── Project Information dialog ──────────────────────────────────────────────

def test_project_info_shows_current_state(win):
    win._show_project_info()
    assert win._info_dlg.isVisible()
    f = win._info_dlg._fields
    assert f["name"].text() == "My House"
    assert "MyProj.toml" in f["toml"].text()
    assert f["cell_size"].text() == "2.00 mm"
    assert "1 facade(s), 0 section(s), 0 plan(s)" in f["counts"].text()
    assert "lidar" in win._info_dlg._clouds_view.toPlainText()
    assert "cloud/lidar.laz" in win._info_dlg._clouds_view.toPlainText()


def test_project_info_unsaved_project(app):
    w = MainWindow()
    w._show_project_info()
    f = w._info_dlg._fields
    assert f["toml"].text() == "(not saved yet)"
    assert w._info_dlg._clouds_view.toPlainText() == "(none)"
    w.close()


def test_project_info_refreshes_on_reopen(win):
    win._show_project_info()
    win._state["project"]["name"] = "Renamed House"
    win._show_project_info()
    assert win._info_dlg._fields["name"].text() == "Renamed House"


# ── preview load: non-blocking ───────────────────────────────────────────────

def test_progress_dialog_non_modal_for_preview_load(win, monkeypatch):
    started = {}

    class FakeLoader:
        def __init__(self, paths):
            started["paths"] = paths
        def isRunning(self):
            return False
        progress = type("Sig", (), {"connect": lambda *a: None})()
        ready = type("Sig", (), {"connect": lambda *a: None})()
        error = type("Sig", (), {"connect": lambda *a: None})()
        def start(self):
            started["started"] = True

    monkeypatch.setattr("cloud2section.gui.CloudLoader", FakeLoader)
    (win._toml_path.parent / "cloud").mkdir(exist_ok=True)
    cloud_file = win._toml_path.parent / "cloud" / "lidar.laz"
    cloud_file.touch()

    win._start_cloud_load([cloud_file])
    assert started.get("started")
    assert win._progress_dlg.isModal() is False


def test_second_preview_load_is_refused_while_one_runs(win, monkeypatch):
    class RunningLoader:
        def isRunning(self):
            return True

    win._loader = RunningLoader()
    calls = []
    monkeypatch.setattr(win, "_status", win._status)
    win._status.showMessage = lambda *a, **k: calls.append(a)
    win._start_cloud_load([win._toml_path.parent / "cloud" / "lidar.laz"])
    assert calls   # refused with a status message, no new loader created
