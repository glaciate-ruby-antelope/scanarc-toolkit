"""Interrupt-an-in-flight-preview-load-to-clean flow (gui.py's
_clean_clouds/_cancel_clean/_on_clean_proc_done/_on_clean_proc_error):
every exit path after interrupting a load must eventually restore the
preview, not just the successful-clean path (offscreen QApplication)."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import QProcess               # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox   # noqa: E402

from cloud2section.gui import MainWindow         # noqa: E402


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class _FakeLoader:
    """Stands in for a running CloudLoader QThread without touching disk."""
    def isRunning(self):
        return True

    def terminate(self):
        self.terminated = True

    def wait(self):
        pass


@pytest.fixture
def win(app, tmp_path, monkeypatch):
    w = MainWindow()
    w._toml_path = tmp_path / "Proj.toml"
    w._state["project"]["name"] = "Proj"
    w._state["project"]["output_dir"] = "sections"
    w._state["cloud_groups"] = [{"name": "g", "clean": True}]
    w._state["clouds"] = [{"name": "s0.e57", "path": "cloud/s0.e57", "group": "g", "clean": None}]
    yield w
    w._bg_shutdown()
    w._dirty = False
    w.close()


def _confirm_yes(*_a, **_k):
    return QMessageBox.StandardButton.Yes


def test_declining_the_interrupt_prompt_never_touches_the_load(win, monkeypatch):
    win._loader = _FakeLoader()
    monkeypatch.setattr("cloud2section.gui.QMessageBox.question",
                         lambda *a, **k: QMessageBox.StandardButton.No)
    regen = []
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: regen.append(1))
    cancel = []
    monkeypatch.setattr(MainWindow, "_cancel_load", lambda self: cancel.append(1))

    win._clean_clouds()

    assert not cancel
    assert not regen
    assert win._clean_interrupted_load is False


def test_bailing_out_at_nothing_to_clean_still_restores_preview(win, monkeypatch):
    """A real gap found during review: interrupting a load, then hitting the
    'nothing to clean' guard, used to leave _clean_interrupted_load set and
    the preview never restored."""
    win._loader = _FakeLoader()
    win._state["cloud_groups"][0]["clean"] = False   # -> no effective_clean targets
    win._state["clouds"][0]["clean"] = None
    monkeypatch.setattr("cloud2section.gui.QMessageBox.question", _confirm_yes)
    monkeypatch.setattr("cloud2section.gui.QMessageBox.information", lambda *a, **k: None)
    regen = []
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: regen.append(1))
    monkeypatch.setattr(MainWindow, "_cancel_load", lambda self: None)

    win._clean_clouds()

    assert regen == [1]
    assert win._clean_interrupted_load is False


def test_cancel_clean_after_interrupted_load_restores_preview(win, monkeypatch):
    win._loader = _FakeLoader()
    monkeypatch.setattr("cloud2section.gui.QMessageBox.question", _confirm_yes)
    monkeypatch.setattr(MainWindow, "_cancel_load", lambda self: None)
    monkeypatch.setattr(QProcess, "start", lambda self, *a, **k: None)
    regen = []
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: regen.append(1))

    win._clean_clouds()
    assert win._clean_interrupted_load is True
    assert regen == []   # not restored yet -- cleaning is (nominally) running

    win._cancel_clean()
    assert regen == [1]
    assert win._clean_interrupted_load is False


def test_clean_proc_error_after_interrupted_load_restores_preview(win, monkeypatch):
    win._loader = _FakeLoader()
    monkeypatch.setattr("cloud2section.gui.QMessageBox.question", _confirm_yes)
    monkeypatch.setattr("cloud2section.gui.QMessageBox.critical", lambda *a, **k: None)
    monkeypatch.setattr(MainWindow, "_cancel_load", lambda self: None)
    monkeypatch.setattr(QProcess, "start", lambda self, *a, **k: None)
    regen = []
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: regen.append(1))

    win._clean_clouds()
    win._on_clean_proc_error(QProcess.ProcessError.FailedToStart)

    assert regen == [1]
    assert win._clean_interrupted_load is False


def test_successful_clean_after_interrupted_load_restores_preview_once(win, monkeypatch):
    win._loader = _FakeLoader()
    monkeypatch.setattr("cloud2section.gui.QMessageBox.question", _confirm_yes)
    monkeypatch.setattr(MainWindow, "_cancel_load", lambda self: None)
    monkeypatch.setattr(QProcess, "start", lambda self, *a, **k: None)
    regen = []
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: regen.append(1))

    win._clean_clouds()
    win._on_clean_proc_done(0, QProcess.ExitStatus.NormalExit)

    assert regen == [1]   # exactly once, not twice (success path + restore path)
    assert win._clean_interrupted_load is False


def test_failed_clean_after_interrupted_load_still_restores_preview(win, monkeypatch):
    win._loader = _FakeLoader()
    monkeypatch.setattr("cloud2section.gui.QMessageBox.question", _confirm_yes)
    monkeypatch.setattr(MainWindow, "_cancel_load", lambda self: None)
    monkeypatch.setattr(QProcess, "start", lambda self, *a, **k: None)
    regen = []
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: regen.append(1))

    win._clean_clouds()
    win._on_clean_proc_done(1, QProcess.ExitStatus.CrashExit)

    assert regen == [1]
    assert win._clean_interrupted_load is False


def test_no_interrupted_load_no_extra_restore_on_cancel(win, monkeypatch):
    """The ordinary cancel path (no load was ever interrupted) must not
    call _regenerate_preview -- only the interrupt-recovery path does."""
    monkeypatch.setattr(QProcess, "start", lambda self, *a, **k: None)
    regen = []
    monkeypatch.setattr(MainWindow, "_regenerate_preview", lambda self: regen.append(1))

    win._clean_clouds()   # no loader running at all
    win._cancel_clean()

    assert regen == []
