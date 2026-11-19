"""Cancel must kill the whole process GROUP, not just the direct child.

`cloud2section run --jobs 0` forks a ProcessPoolExecutor of worker processes
-- real OS children of the spawned "python -m cloud2section run" process, not
of the GUI. A plain QProcess.kill() only SIGKILLs that one direct child, so a
worker already mid-render at cancel time used to keep running to completion
and write its PNG well after the user clicked Cancel (real report: "cancel
doesn't really cancel, more images appear afterward"). See gui.py's
`_spawn_env`/`_kill_process_tree` and __main__.py's guarded `os.setsid()`.
"""

import os
import signal

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication      # noqa: E402

import cloud2section.gui as gui                # noqa: E402
from cloud2section.gui import (                # noqa: E402
    MainWindow, _GUI_SUBPROCESS_ENV, _kill_process_tree, _spawn_env,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


class FakeProc:
    """Stand-in for QProcess exposing only what _kill_process_tree touches."""
    def __init__(self, pid=4242):
        self._pid = pid
        self.killed = False

    def processId(self):
        return self._pid

    def kill(self):
        self.killed = True

    def waitForFinished(self, msecs):
        self.waited = msecs
        return True


# ── _spawn_env ───────────────────────────────────────────────────────────────

def test_spawn_env_sets_gui_subprocess_marker():
    env = _spawn_env()
    assert env.value(_GUI_SUBPROCESS_ENV) == "1"


# ── _kill_process_tree ───────────────────────────────────────────────────────

def test_kill_process_tree_killpgs_then_kills(monkeypatch):
    calls = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: calls.append((pid, sig)))
    proc = FakeProc(pid=9999)
    _kill_process_tree(proc)
    assert calls == [(9999, signal.SIGKILL)]
    assert proc.killed is True
    assert proc.waited > 0   # reaped before the caller drops its reference


def test_kill_process_tree_survives_already_dead_group(monkeypatch):
    """The group may already be gone by the time Cancel is clicked (process
    exited on its own) -- killpg raising must not prevent the fallback
    proc.kill() / propagate as an unhandled exception."""
    def boom(pid, sig):
        raise ProcessLookupError()
    monkeypatch.setattr(os, "killpg", boom)
    proc = FakeProc()
    _kill_process_tree(proc)   # must not raise
    assert proc.killed is True


def test_kill_process_tree_no_pid_skips_killpg(monkeypatch):
    calls = []
    monkeypatch.setattr(os, "killpg", lambda pid, sig: calls.append((pid, sig)))
    proc = FakeProc(pid=0)   # QProcess.processId() returns 0 when not running
    _kill_process_tree(proc)
    assert calls == []
    assert proc.killed is True


# ── wired into the real cancel call sites ───────────────────────────────────

@pytest.fixture
def win(app, tmp_path):
    w = MainWindow()
    w._toml_path = tmp_path / "Proj.toml"
    w._state["clouds"] = [{"name": "scan.laz", "path": "scan.laz"}]
    (tmp_path / "scan.laz").touch()
    w._write_current()
    w._spawned = []
    w._bg_spawn = lambda argv: w._spawned.append(argv)
    yield w
    w._bg_shutdown()
    w._dirty = False
    w.close()


def test_cancel_generate_uses_kill_process_tree(win, monkeypatch):
    from PyQt6.QtCore import QProcess
    calls = []
    monkeypatch.setattr(gui, "_kill_process_tree", lambda proc: calls.append(proc))
    monkeypatch.setattr("cloud2section.gui_render._kill_process_tree", lambda proc: calls.append(proc))

    class FakeQProc:
        def state(self):
            return QProcess.ProcessState.Running
        finished = type("Sig", (), {"disconnect": lambda self: None})()
        errorOccurred = finished
        readyReadStandardOutput = finished

    win._proc = FakeQProc()
    try:
        win._cancel_generate()
        assert calls == [win._proc]
    finally:
        # _cancel_generate doesn't null out self._proc -- leaving the fake
        # "Running" stand-in in place would make the fixture's real
        # win.close() (during teardown) think a foreground render is still
        # in flight and pop a real, unmocked "Quit anyway?" confirmation
        # dialog, which hangs forever under offscreen with no user to click it.
        win._proc = None


def test_bg_cancel_uses_kill_process_tree(win, monkeypatch):
    from PyQt6.QtCore import QProcess
    calls = []
    monkeypatch.setattr(gui, "_kill_process_tree", lambda proc: calls.append(proc))
    monkeypatch.setattr("cloud2section.gui_render._kill_process_tree", lambda proc: calls.append(proc))

    class FakeBgProc:
        def state(self):
            return QProcess.ProcessState.Running
        finished = type("Sig", (), {"disconnect": lambda self: None})()
        errorOccurred = finished
        readyReadStandardOutput = finished

    bg_proc = FakeBgProc()
    win._bg_proc = bg_proc
    win._bg_cancel(requeue=False)
    assert calls == [bg_proc]
    assert win._bg_proc is None   # _bg_cancel always clears it after killing
    assert win._activity_progress_bar.isHidden()   # _bg_cancel hides it too


# ── the shared non-modal Cancel button ───────────────────────────────────────
# `_activity_cancel_btn` dispatches to whichever of {generate, background
# queue, export} is actually running, behind the same confirm-then-cancel
# QMessageBox.question pattern the loading pair already uses.

def test_activity_cancel_confirmed_cancels_foreground_generate(win, monkeypatch):
    from PyQt6.QtCore import QProcess
    from PyQt6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    calls = []
    monkeypatch.setattr(win, "_cancel_generate", lambda: calls.append("generate"))

    class FakeQProc:
        def state(self):
            return QProcess.ProcessState.Running

    win._proc = FakeQProc()
    try:
        win._on_activity_cancel_clicked()
        assert calls == ["generate"]
    finally:
        win._proc = None   # see test_cancel_generate_uses_kill_process_tree


def test_activity_cancel_declined_keeps_running(win, monkeypatch):
    from PyQt6.QtCore import QProcess
    from PyQt6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.No))
    monkeypatch.setattr(win, "_cancel_generate", lambda: (_ for _ in ()).throw(
        AssertionError("must not cancel when declined")))

    class FakeQProc:
        def state(self):
            return QProcess.ProcessState.Running

    win._proc = FakeQProc()
    try:
        win._on_activity_cancel_clicked()   # must not raise
    finally:
        win._proc = None


def test_activity_cancel_prefers_generate_over_bg_queue(win, monkeypatch):
    """A foreground generate always wins the dispatch over a background
    batch -- matches `_run_generate`'s own "foreground wins" rule
    elsewhere (it kills any running background batch on start)."""
    from PyQt6.QtCore import QProcess
    from PyQt6.QtWidgets import QMessageBox

    monkeypatch.setattr(QMessageBox, "question",
                        staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes))
    calls = []
    monkeypatch.setattr(win, "_cancel_generate", lambda: calls.append("generate"))
    monkeypatch.setattr(win, "_bg_cancel", lambda **k: calls.append("bg"))

    class FakeProc:
        def state(self):
            return QProcess.ProcessState.Running

    win._proc = FakeProc()
    win._bg_proc = FakeProc()
    try:
        win._on_activity_cancel_clicked()
        assert calls == ["generate"]
    finally:
        win._proc = None
        win._bg_proc = None


def test_quit_during_foreground_render_kills_it(app, monkeypatch):
    """Quitting while "Process all" runs (after answering Yes to "Render in
    progress") must stop that run's whole process group, reaped -- it used
    to be left to QProcess's destructor ("Destroyed while process is still
    running"), which kills only the direct child and orphans --jobs 0's
    forked workers."""
    import sys
    from PyQt6.QtCore import QProcess
    from PyQt6.QtGui import QCloseEvent
    from PyQt6.QtWidgets import QMessageBox

    w = MainWindow()
    w._dirty = False
    proc = QProcess()
    proc.setProcessEnvironment(_spawn_env())
    proc.start(sys.executable, ["-c", "import time; time.sleep(60)"])
    assert proc.waitForStarted(5000)
    w._proc = proc
    monkeypatch.setattr(QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    ev = QCloseEvent()
    w.closeEvent(ev)
    assert ev.isAccepted()
    assert proc.state() == QProcess.ProcessState.NotRunning
