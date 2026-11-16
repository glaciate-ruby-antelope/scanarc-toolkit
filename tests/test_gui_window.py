"""Window-chrome behaviour: title bar, Project Information dialog, and the
non-blocking preview load (offscreen QApplication)."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import QApplication, QMessageBox   # noqa: E402

import cloud2section.gui as gui                          # noqa: E402
from cloud2section.gui import MainWindow, CloudLoader, WorldTransform  # noqa: E402
from PIL import Image                                     # noqa: E402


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

def test_title_shows_open_toml_filename(win):
    assert win.windowTitle() == "cloud2section — MyProj.toml"


def test_title_unaffected_by_dirty(win):
    win._mark_dirty()
    win._update_title()
    assert win.windowTitle() == "cloud2section — MyProj.toml"


def test_title_unaffected_by_no_project(app):
    w = MainWindow()
    assert w.windowTitle() == "cloud2section"
    w.close()


# ── canvas image reset on New/Open (previous project's preview must not
# linger on screen — nothing else re-renders it for a brand-new project) ────

def _tiny_tf():
    return WorldTransform(0, 1, 0, 1, 4, 4)


def test_reset_project_view_clears_canvas_images(win):
    img = Image.new("L", (4, 4))
    win._top_canvas.set_image(img, _tiny_tf())
    win._side_canvas.set_image(img, _tiny_tf())
    assert win._top_canvas._bg_item is not None
    assert win._side_canvas._bg_item is not None

    win._reset_project_view(dirty=False)

    assert win._top_canvas._bg_item is None
    assert win._side_canvas._bg_item is None


def test_new_project_clears_previous_canvas_image(win, monkeypatch, tmp_path):
    img = Image.new("L", (4, 4))
    win._top_canvas.set_image(img, _tiny_tf())
    win._side_canvas.set_image(img, _tiny_tf())

    monkeypatch.setattr(
        gui.QFileDialog, "getSaveFileName",
        lambda *a, **k: (str(tmp_path / "Other.toml"), ""),
    )
    win._new_project()

    assert win._top_canvas._bg_item is None
    assert win._side_canvas._bg_item is None


# ── sidebar layout persistence (splitter sizes, v0.36.0) ────────────────────

class _FakeSettings:
    def __init__(self, values):
        self._values = values

    def value(self, key, default=None):
        return self._values.get(key, default)

    def setValue(self, key, value):
        self._values[key] = value


def test_splitter_state_restored_from_settings(app, monkeypatch):
    w1 = MainWindow()
    w1._h_split.setSizes([500, 900])
    saved = w1._h_split.saveState()
    w1.close()

    fake = _FakeSettings({"h_split_state": saved})
    monkeypatch.setattr(gui, "_settings", lambda: fake)
    monkeypatch.setattr("cloud2section.gui_common._settings", lambda: fake)
    w2 = MainWindow()
    assert bytes(w2._h_split.saveState()) == bytes(saved)
    w2.close()


def test_close_event_saves_splitter_state(app, monkeypatch):
    fake = _FakeSettings({})
    monkeypatch.setattr(gui, "_settings", lambda: fake)
    monkeypatch.setattr("cloud2section.gui_common._settings", lambda: fake)
    w = MainWindow()
    w._h_split.setSizes([444, 888])
    w.close()
    assert "h_split_state" in fake._values
    assert "side_split_state" in fake._values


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

def test_preview_load_progress_shows_in_status_bar_not_a_dialog(win, monkeypatch):
    """A preview load must never show a popup dialog (real user report: it
    got in the way of editing Project settings while a large cloud was
    loading) -- progress is the status bar's own thin bar + Cancel button
    instead. Also confirms a preview load leaves the OTHER background
    activities' status-bar pair (`_activity_progress_bar`/
    `_activity_cancel_btn` -- background queue/export/foreground generate)
    untouched, since loading and those are mutually exclusive."""
    started = {}

    class FakeLoader:
        def __init__(self, paths, transform=None):
            started["paths"] = paths
        def isRunning(self):
            return False
        progress = type("Sig", (), {"connect": lambda *a: None})()
        ready = type("Sig", (), {"connect": lambda *a: None})()
        error = type("Sig", (), {"connect": lambda *a: None})()
        finished = type("Sig", (), {"connect": lambda *a: None})()
        def start(self):
            started["started"] = True
        def deleteLater(self):
            pass

    monkeypatch.setattr("cloud2section.gui.CloudLoader", FakeLoader)
    monkeypatch.setattr("cloud2section.gui_clouds.CloudLoader", FakeLoader)
    (win._toml_path.parent / "cloud").mkdir(exist_ok=True)
    cloud_file = win._toml_path.parent / "cloud" / "lidar.laz"
    cloud_file.touch()

    # win is never shown in this offscreen fixture, so a child widget's own
    # isVisible() is always False regardless of setVisible() -- isHidden()
    # reflects the widget's own explicit hidden flag instead, which is what
    # setVisible(True/False) in the code under test actually controls.
    assert win._activity_progress_bar.isHidden()
    win._start_cloud_load([cloud_file])
    assert started.get("started")
    # never touches the OTHER activities' pair for a preview load
    assert win._activity_progress_bar.isHidden()
    assert win._activity_cancel_btn.isHidden()
    assert not win._load_progress_bar.isHidden()
    assert not win._load_cancel_btn.isHidden()

    win._on_load_progress(42, "Rendering top view…")
    assert win._load_progress_bar.value() == 42

    img = Image.new("L", (4, 4))
    win._on_load_ready(img, (0, 1, 0, 1), img, (0, 1, 0, 1), "lidar.laz")
    assert win._load_progress_bar.isHidden()
    assert win._load_cancel_btn.isHidden()
    # A real reported crash: _on_load_ready used to leave self._loader
    # pointing at the just-finished CloudLoader, whose `finished ->
    # deleteLater` (see _start_cloud_load) destroys the underlying C++
    # object shortly after. A later, unrelated _bg_maybe_start() call (the
    # background render queue's own debounce timer) would then raise
    # RuntimeError touching self._loader.isRunning() on that deleted
    # object -- see test_bg_maybe_start_self_heals_deleted_loader below for
    # the direct repro of that half.
    assert win._loader is None


def test_on_load_error_also_clears_loader(win, monkeypatch):
    """Same fix as _on_load_ready -- the error path is the loader's other
    (and only other) way of finishing, so it must clear self._loader too."""
    monkeypatch.setattr("cloud2section.gui.QMessageBox.critical", lambda *a, **k: None)
    win._loader = type("L", (), {"isRunning": lambda self: False})()
    win._on_load_error("boom", "lidar.laz")
    assert win._loader is None


def test_bg_maybe_start_self_heals_deleted_loader(win):
    """Unit-level repro of the reported crash's root cause: self._loader
    references a CloudLoader whose underlying C++/Qt object has already
    been deleted (PyQt raises RuntimeError from any method call on it,
    exactly as it would after `finished -> deleteLater` fired following a
    real preview load). Before the fix, _bg_maybe_start's own
    `self._loader and self._loader.isRunning()` guard let that RuntimeError
    propagate out of this call -- and in production that call happens
    inside a QTimer callback, where an uncaught exception crashed the whole
    app (this test calls _bg_maybe_start() directly, so it only proves
    _loader_running() itself no longer raises and self-heals the stale
    reference -- it doesn't exercise the QTimer dispatch path that made the
    original crash fatal rather than just a caught error)."""
    class DeletedLoader:
        def isRunning(self):
            raise RuntimeError("wrapped C/C++ object of type CloudLoader has been deleted")

    win._loader = DeletedLoader()
    win._bg_maybe_start()          # must not raise
    assert win._loader is None


def test_load_cancel_button_confirms_then_cancels(win, monkeypatch):
    win._loader = type("L", (), {"isRunning": lambda self: True,
                                  "requestInterruption": lambda self: None})()
    win._load_progress_bar.setVisible(True)
    win._load_cancel_btn.setVisible(True)
    monkeypatch.setattr("cloud2section.gui.QMessageBox.question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)

    win._on_load_cancel_clicked()

    assert win._load_progress_bar.isHidden()
    assert win._load_cancel_btn.isHidden()


def test_load_cancel_button_declined_keeps_loading(win, monkeypatch):
    win._loader = type("L", (), {"isRunning": lambda self: True,
                                  "requestInterruption": lambda self: (_ for _ in ()).throw(
                                      AssertionError("must not cancel when declined"))})()
    win._load_progress_bar.setVisible(True)
    win._load_cancel_btn.setVisible(True)
    monkeypatch.setattr("cloud2section.gui.QMessageBox.question",
                        lambda *a, **k: QMessageBox.StandardButton.No)

    win._on_load_cancel_clicked()

    assert not win._load_progress_bar.isHidden()
    assert not win._load_cancel_btn.isHidden()
    # The fixture's teardown calls _bg_shutdown(), which would otherwise
    # hit this loader's deliberately-poisoned requestInterruption() too --
    # detach it now that this test's own assertions are done with it.
    win._loader = None


def test_second_preview_load_is_refused_while_one_runs(win, monkeypatch):
    class RunningLoader:
        def isRunning(self):
            return True
        def requestInterruption(self):
            pass
        def wait(self, _ms=None):
            pass

    win._loader = RunningLoader()
    calls = []
    monkeypatch.setattr(win, "_status", win._status)
    win._status.showMessage = lambda *a, **k: calls.append(a)
    win._start_cloud_load([win._toml_path.parent / "cloud" / "lidar.laz"])
    assert calls   # refused with a status message, no new loader created


# ── ProjectSettingsDialog: tabs + smart paste (v0.24.0) ──────────────────────
# (renamed from "Title Block Info" and given a "Settings" tab in v0.34.0)

def test_titleblock_dialog_uses_tabs(app):
    from PyQt6.QtWidgets import QTabWidget
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    assert dlg.windowTitle() == "Project Settings"
    tabs = dlg.findChild(QTabWidget)
    assert tabs is not None
    assert [tabs.tabText(i) for i in range(tabs.count())] == \
        ["Project", "Owner", "Site", "Drawing", "Settings"]
    dlg.refresh(_default_state())
    dlg._fields["project_title"].setText("T")
    dlg._on_field_changed("project_title", dlg._fields["project_title"])
    assert dlg._pending["project_title"] == "T"


def test_titleblock_paste_lv95_pair_fills_both_fields(app):
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    dlg.refresh(_default_state())
    e_edit = dlg._origin_edits["origin_e"]
    e_edit.setText("2'759'473.91, 1'190'848.12")
    dlg._on_origin_changed("origin_e", e_edit)
    assert dlg._pending["origin_e"] == 2759473.91
    assert dlg._pending["origin_n"] == 1190848.12
    assert dlg._origin_edits["origin_e"].text() == "2759473.91"
    assert dlg._origin_edits["origin_n"].text() == "1190848.12"


def test_titleblock_paste_altitude_with_unit(app):
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    dlg.refresh(_default_state())
    edit = dlg._origin_edits["origin_elevation"]
    edit.setText("593.4m")
    dlg._on_origin_changed("origin_elevation", edit)
    assert dlg._pending["origin_elevation"] == 593.4
    assert edit.text() == "593.4"


def test_titleblock_single_number_stays_in_its_field(app):
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    dlg.refresh(_default_state())
    n_edit = dlg._origin_edits["origin_n"]
    n_edit.setText("1132282.5")
    dlg._on_origin_changed("origin_n", n_edit)
    assert dlg._pending["origin_n"] == 1132282.5
    assert dlg._pending.get("origin_e") is None


def test_titleblock_paste_triple_fills_all_three_fields(app):
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    dlg.refresh(_default_state())
    e_edit = dlg._origin_edits["origin_e"]
    e_edit.setText("2753295.017,1179893.654,797.223")
    dlg._on_origin_changed("origin_e", e_edit)
    assert dlg._pending["origin_e"] == 2753295.017
    assert dlg._pending["origin_n"] == 1179893.654
    assert dlg._pending["origin_elevation"] == 797.223
    assert dlg._origin_edits["origin_elevation"].text() == "797.223"


def test_titleblock_paste_triple_into_elevation_field(app):
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    dlg.refresh(_default_state())
    edit = dlg._origin_edits["origin_elevation"]
    edit.setText("2753295.017 1179893.654 797.223")
    dlg._on_origin_changed("origin_elevation", edit)
    assert dlg._pending["origin_e"] == 2753295.017
    assert dlg._pending["origin_n"] == 1179893.654
    assert dlg._pending["origin_elevation"] == 797.223


def test_titleblock_plain_number_in_elevation_stays_elevation(app):
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    dlg.refresh(_default_state())
    edit = dlg._origin_edits["origin_elevation"]
    edit.setText("2600123.5")   # E-magnitude, but typed into elevation
    dlg._on_origin_changed("origin_elevation", edit)
    assert dlg._pending["origin_elevation"] == 2600123.5
    assert dlg._pending.get("origin_e") is None


def test_export_macro_has_ctrl_e_shortcut(win):
    assert win._export_macro_act.shortcut().toString() == "Ctrl+E"


# ── ProjectSettingsDialog "Settings" tab (v0.34.0) ───────────────────────────
# Cell size / transparent-background / tile-big-PNG moved here from the
# Clouds panel and are now staged (Save/Cancel) like every other field.

def test_settings_tab_defaults_for_new_project(app):
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    dlg.refresh(_default_state())
    assert dlg._cell_size_combo.currentText() == "5 mm"
    assert dlg._transparent_bg_cb.isChecked() is True    # "Generate transparent PNG", default on
    assert dlg._dark_bg_cb.isChecked() is True            # "Generate PNG for dark background", default on
    assert dlg._tile_big_png_cb.isChecked() is False      # "Create tiles for PNG", default off


def test_settings_tab_cell_size_snaps_to_closest_preset_without_rewriting_pending(app):
    """The combo displays the nearest preset, but a legacy/hand-edited
    non-preset cell_size must not be silently coerced to it merely by
    opening the dialog -- only touching the combo should change _pending."""
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    state = _default_state()
    state["project"]["cell_size"] = 0.0034   # 3.4 mm, not a preset
    dlg = ProjectSettingsDialog()
    dlg.refresh(state)
    assert dlg._cell_size_combo.currentText() == "3 mm"     # closest preset shown
    assert dlg._pending["cell_size"] == 0.0034              # exact value preserved

    dlg._cell_size_combo.setCurrentText("4 mm")
    assert dlg._pending["cell_size"] == pytest.approx(0.004)


def test_settings_tab_save_enqueues_rerender_only_on_cell_or_transparent_change(win):
    # `win`'s fixture already has facade "nord" (see the module's own fixture above).
    win._settings_dlg.refresh(win._state)

    # Toggling tile_big_png alone must NOT enqueue a re-render -- it only
    # affects export-time tiling, not the rendered pixels themselves.
    win._settings_dlg._tile_big_png_cb.setChecked(True)
    win._bg_dirty.clear()
    win._settings_dlg._on_save()
    assert "nord" not in win._bg_dirty
    assert win._state["project"]["tile_big_png"] is True

    # Toggling transparent background MUST enqueue a re-render.
    win._settings_dlg.refresh(win._state)
    win._settings_dlg._transparent_bg_cb.setChecked(False)
    win._bg_dirty.clear()
    win._settings_dlg._on_save()
    assert "nord" in win._bg_dirty
    assert win._state["project"]["transparent_background"] is False

    # Toggling dark background MUST also enqueue a re-render -- it changes
    # ink/paper colour, same as transparent background and cell size.
    win._settings_dlg.refresh(win._state)
    win._settings_dlg._dark_bg_cb.setChecked(False)
    win._bg_dirty.clear()
    win._settings_dlg._on_save()
    assert "nord" in win._bg_dirty
    assert win._state["project"]["dark_background"] is False


def test_settings_tab_cancel_discards_pending_edits(win):
    win._settings_dlg.refresh(win._state)
    win._settings_dlg._tile_big_png_cb.setChecked(True)
    win._settings_dlg._on_cancel()
    assert win._state["project"].get("tile_big_png", False) is False


# ── ProjectSettingsDialog "Drawing" tab: paper size + built-in-template-only ──

def test_paper_size_combo_defaults_and_stages(app):
    from cloud2section.gui import ProjectSettingsDialog, _default_state
    dlg = ProjectSettingsDialog()
    dlg.refresh(_default_state())
    assert dlg._paper_size_combo.currentText() == "A3"
    dlg._paper_size_combo.setCurrentText("A1")
    assert dlg._pending["paper_size"] == "A1"


def test_save_enables_page_template_only_when_previously_unset(win):
    """The Template SVG picker (and its 'Use built-in' button) is gone --
    saving Project settings is now the only way to turn print pages on for
    a project that doesn't already have page_template set (e.g. CLI
    `init`, or predating this feature). It must only flip this ONCE: a
    project that already has page_template (on OR a legacy custom path)
    keeps its exact stored value, since re-enabling it on every unrelated
    save would silently rename every rendered PNG on the next render
    (page_template's presence gates numbered filenames -- see
    cli.compute_drawing_numbers)."""
    win._settings_dlg.refresh(win._state)
    win._state["project"]["page_template"] = ""   # simulate a CLI-init project
    win._settings_dlg.refresh(win._state)          # re-stage _pending from that state
    win._settings_dlg._on_save()
    assert win._state["project"]["page_template"] == "<built-in>"

    # Second save (e.g. just changing drawn_by) must NOT touch an already
    # explicit legacy custom path -- only the "previously unset" case forces it.
    win._state["project"]["page_template"] = "some/custom/template.svg"
    win._settings_dlg.refresh(win._state)
    win._settings_dlg._on_save()
    assert win._state["project"]["page_template"] == "some/custom/template.svg"


# ── whole-window drag-and-drop ───────────────────────────────────────────────

class _FakeDragEvent:
    """Just enough of a QDropEvent for MainWindow._dropped_files."""
    def __init__(self, paths):
        from PyQt6.QtCore import QMimeData, QUrl
        self._md = QMimeData()
        self._md.setUrls([QUrl.fromLocalFile(str(p)) for p in paths])

    def mimeData(self):
        return self._md


def test_dropped_files_classifies_toml_and_clouds(win, tmp_path):
    ev = _FakeDragEvent([tmp_path / "proj.toml", tmp_path / "scan.LAZ",
                         tmp_path / "photo.e57", tmp_path / "notes.txt"])
    toml, clouds = win._dropped_files(ev)
    assert toml == tmp_path / "proj.toml"
    assert clouds == [tmp_path / "scan.LAZ", tmp_path / "photo.e57"]


def test_dropped_files_clouds_only(win, tmp_path):
    ev = _FakeDragEvent([tmp_path / "a.las"])
    toml, clouds = win._dropped_files(ev)
    assert toml is None and clouds == [tmp_path / "a.las"]


def test_canvases_do_not_swallow_drops(win):
    # QGraphicsView accepts drops by default and its scene eats the drag
    # events; both canvases must opt out so file drops reach MainWindow.
    for canvas in (win._top_canvas, win._side_canvas):
        assert not canvas.acceptDrops()
        assert not canvas.viewport().acceptDrops()
    assert win.acceptDrops()


# ── foreground generate: editing surface stays live ──────────────────────────
# Real user request: rendering is a background system, so "Process
# all/selected" must not freeze the canvas/parameters panel/tree the way its
# now-removed modal ProgressDialog implied it should -- only starting
# ANOTHER render/export is blocked, matching how the background auto-render
# queue already behaves (it never calls _set_generating at all).

def test_set_generating_leaves_editing_surface_enabled(win):
    win._set_generating(True)
    assert win._tabs.isEnabled()
    assert win._props_stack.isEnabled()
    assert win._tree.isEnabled()
    assert win._btn_facade_grp.isEnabled()
    assert win._btn_plan_grp.isEnabled()
    # Still blocked: starting another render/export while one is in flight.
    assert not win._gen_all_act.isEnabled()
    assert not win._export_dxf_act.isEnabled()
    win._set_generating(False)


def test_edit_during_live_foreground_run_still_enqueues(win, monkeypatch):
    """The race `_on_proc_done`'s `_run_launch_dirty` reconciliation exists
    for -- an element edited again while a foreground run is still in
    flight -- must actually be reachable now that the editing surface isn't
    frozen: `_bg_enqueue` (what every element-edit path calls) still works
    normally with `self._proc` set."""
    from PyQt6.QtCore import QProcess

    class FakeQProc:
        def state(self):
            return QProcess.ProcessState.Running

    win._set_generating(True)
    win._proc = FakeQProc()
    try:
        win._bg_enqueue("nord")
        assert win._bg_dirty == {"nord"}
        assert win._bg_timer.isActive()
        # The queue itself must still refuse to start while _proc is live
        # (existing guard in _bg_maybe_start) -- re-arms instead of losing
        # the name, and does NOT spawn anything.
        win._bg_maybe_start()
        assert win._bg_dirty == {"nord"}
        assert win._bg_timer.isActive()
    finally:
        win._proc = None
        win._set_generating(False)


# ── "Align to Building Axes" wiring ──────────────────────────────────────────
# Exercises the actual Qt wiring (_toggle_align_mode -> the handle -> Reset/
# Align/_commit_align), not just the pure geometry.align_handle_angle_deg/
# align_handle_offset math or the _apply_transform sign identity (see
# tests/test_geometry.py and tests/test_georeference_transform.py for
# those) -- a mis-wired button here would otherwise be silent: the feature
# would simply do nothing, or "Align" would silently no-op.

def _give_top_canvas_a_preview(win):
    """A minimal image + WorldTransform, standing in for a real preview
    load -- entering align mode requires SOME image on screen to rotate
    (see MainWindow._toggle_align_mode's has_image() guard)."""
    from PIL import Image
    img = Image.new("L", (100, 100))
    win._top_canvas.set_image(img, WorldTransform(-5, 5, -5, 5, 100, 100))


def test_align_action_requires_a_loaded_preview(win):
    win._toggle_align_mode()
    assert not win._top_canvas.align_handle_active()
    assert win._align_reset_btn.isHidden()
    assert win._align_apply_btn.isHidden()


def test_toggle_align_mode_shows_handle_and_switches_tab(win):
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()
    assert win._top_canvas.align_handle_active()
    assert win._tabs.currentWidget() is win._top_canvas
    assert not win._align_reset_btn.isHidden()
    assert not win._align_apply_btn.isHidden()

    # Triggering the action again while active CANCELS rather than applying.
    win._toggle_align_mode()
    assert not win._top_canvas.align_handle_active()
    assert win._align_reset_btn.isHidden()
    assert win._align_apply_btn.isHidden()


def test_align_handle_starts_at_the_current_north_deg(win):
    win._state["project"]["north_deg"] = 22.0
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()
    assert win._top_canvas.align_handle_angle() == pytest.approx(22.0)


def test_apply_align_sets_north_deg_and_enqueues_existing_elements(win):
    _give_top_canvas_a_preview(win)
    win._bg_dirty.clear()
    win._toggle_align_mode()
    # Simulate a drag to 30 degrees: both the handle's own state and the
    # live-rotation callback fire together, same as a real mouse drag (see
    # canvas.AlignHandleItem.mouseMoveEvent).
    win._top_canvas.set_align_handle_angle(30.0)
    win._on_align_handle_moved(30.0)

    win._apply_align()

    assert win._state["project"]["north_deg"] == pytest.approx(30.0)
    assert "nord" in win._bg_dirty   # win's fixture facade -- see module top
    assert not win._top_canvas.align_handle_active()
    assert win._align_reset_btn.isHidden()


def test_reset_align_commits_north_deg_zero_and_exits_mode(win):
    """Reset resets the WHOLE PROJECT back to its original north-up
    orientation -- north_deg = 0, committed and re-render-enqueued exactly
    like Align -- not merely reverting the in-progress drag (the old,
    narrower behaviour a real user found didn't actually reset an
    already-rotated project at all)."""
    win._state["project"]["north_deg"] = 10.0
    _give_top_canvas_a_preview(win)
    win._bg_dirty.clear()
    win._toggle_align_mode()   # session starts at 10.0
    win._top_canvas.set_align_handle_angle(80.0)
    win._on_align_handle_moved(80.0)

    win._reset_align()

    assert win._state["project"]["north_deg"] == pytest.approx(0.0)
    assert "nord" in win._bg_dirty
    assert not win._top_canvas.align_handle_active()   # commits and exits, like Align
    assert win._align_reset_btn.isHidden()


def test_drag_rotates_the_pixmap_live_in_the_same_direction_and_reset_commits_to_zero(win):
    """The redesign's whole point: the PIXMAP (not just the handle state)
    must visibly rotate on drag, in the SAME on-screen direction the handle
    itself sweeps (real user report on the previous, inverted sign), with
    no re-render -- and Reset must leave it at the fresh (unrotated,
    north_deg = 0) orientation."""
    win._state["project"]["north_deg"] = 10.0
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()   # session starts at 10.0
    assert win._top_canvas._bg_item.rotation() == pytest.approx(0.0)

    win._top_canvas.set_align_handle_angle(80.0)
    win._on_align_handle_moved(80.0)
    assert win._top_canvas._bg_item.rotation() == pytest.approx(70.0)   # 80 - 10

    win._reset_align()
    assert win._top_canvas._bg_item.rotation() == pytest.approx(0.0)


def test_apply_align_with_no_reload_pending_resets_the_pixmap_rotation(win):
    """win's fixture cloud path doesn't exist on disk, so _apply_align's
    fresh reload never fires -- the live-rotated pixmap must not be left
    stuck on screen with nothing coming to replace it (see _commit_align's
    "no fresh render is coming" branch)."""
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()
    win._top_canvas.set_align_handle_angle(30.0)
    win._on_align_handle_moved(30.0)
    assert win._top_canvas._bg_item.rotation() == pytest.approx(30.0)

    win._apply_align()

    assert win._top_canvas._bg_item.rotation() == pytest.approx(0.0)


# ── Align angle field (live drag <-> manual entry, both directions) ─────────────

def test_align_angle_field_visible_only_during_align_mode(win):
    assert win._align_angle_field.isHidden()
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()
    assert not win._align_angle_field.isHidden()
    win._toggle_align_mode()   # cancel
    assert win._align_angle_field.isHidden()


def test_align_angle_field_starts_at_current_north_deg(win):
    win._state["project"]["north_deg"] = 22.0
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()
    assert win._align_angle_field.value() == pytest.approx(22.0)


def test_dragging_handle_updates_the_angle_field(win):
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()
    win._top_canvas.set_align_handle_angle(45.0)
    win._on_align_handle_moved(45.0)   # mirrors a real drag (see AlignHandleItem)
    assert win._align_angle_field.value() == pytest.approx(45.0)


def test_typing_an_angle_moves_the_handle_and_rotates_the_preview(win):
    """The field is a second input to the same state as the handle -- typing
    an exact value must move the handle AND live-rotate the preview pixmap
    exactly as a drag would (real user request: no way to enter an exact
    angle by hand otherwise)."""
    win._state["project"]["north_deg"] = 10.0
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()   # session starts at 10.0

    win._align_angle_field.setValue(-5.4)

    assert win._top_canvas.align_handle_angle() == pytest.approx(-5.4)
    assert win._top_canvas._bg_item.rotation() == pytest.approx(-5.4 - 10.0)


def test_angle_field_edit_does_not_recurse_into_itself(win):
    """_on_align_angle_field_changed drives _on_align_handle_moved, which
    writes the field's value back with signals blocked -- if that block
    were missing, writing the SAME value back would re-fire valueChanged
    and recurse (or at least double-invoke) rather than settle after
    exactly one call."""
    _give_top_canvas_a_preview(win)
    win._toggle_align_mode()
    calls = []
    real = win._on_align_angle_field_changed
    win._on_align_angle_field_changed = lambda v, _real=real: (calls.append(v), _real(v))[-1]
    win._align_angle_field.valueChanged.disconnect()
    win._align_angle_field.valueChanged.connect(win._on_align_angle_field_changed)

    win._align_angle_field.setValue(17.0)

    assert calls == [pytest.approx(17.0)]   # exactly one invocation, no recursion
    assert win._align_angle_field.value() == pytest.approx(17.0)


# ── Cloud coordinate mismatch (georeferenced + local cloud in one project) ──────
# Real user report: importing one already-georeferenced (LV95) cloud alongside
# one plain local (door-threshold) cloud silently skipped translation for both
# (is_georeferenced reads the union of their bboxes as NOT georeferenced) and
# only surfaced, confusingly, as projection.py's "Grid too large" once a
# reload (e.g. committing an align) hit the resulting huge merged extent. See
# cli._cloud_frame_mismatch and CLAUDE.md/print-pages.md's Georeference section.

def _write_laz(path, xs, ys):
    import laspy
    import numpy as np
    las = laspy.create(point_format=0, file_version="1.2")
    las.x = np.array(xs)
    las.y = np.array(ys)
    las.z = np.zeros(len(xs))
    las.write(str(path))


def test_commit_align_with_mismatched_clouds_warns_and_resets_pixmap_rotation(
    win, monkeypatch, tmp_path,
):
    warnings = []
    monkeypatch.setattr(
        "cloud2section.gui.QMessageBox.warning",
        lambda *a, **k: warnings.append(a) or None,
    )
    cloud_dir = tmp_path / "cloud"
    cloud_dir.mkdir()
    geo_path = cloud_dir / "geo.laz"
    local_path = cloud_dir / "local.laz"
    _write_laz(geo_path, [2_683_400.0, 2_683_460.0], [1_247_800.0, 1_247_850.0])
    _write_laz(local_path, [-10.0, 10.0], [-5.0, 8.0])
    win._state["clouds"] = [
        {"name": "geo", "path": "cloud/geo.laz"},
        {"name": "local", "path": "cloud/local.laz"},
    ]
    _give_top_canvas_a_preview(win)
    win._bg_dirty.clear()
    win._toggle_align_mode()
    win._top_canvas.set_align_handle_angle(30.0)
    win._on_align_handle_moved(30.0)
    assert win._top_canvas._bg_item.rotation() == pytest.approx(30.0)

    win._apply_align()

    # Align still commits (north_deg + dirty enqueue are unconditional), but
    # the reload it promised can't run -- the rotated stand-in must not be
    # left on screen with nothing having replaced it.
    assert win._state["project"]["north_deg"] == pytest.approx(30.0)
    assert warnings, "expected a Cloud coordinate mismatch warning"
    assert win._top_canvas._bg_item.rotation() == pytest.approx(0.0)


def test_start_cloud_load_refuses_mismatched_clouds(win, monkeypatch, tmp_path):
    warnings = []
    monkeypatch.setattr(
        "cloud2section.gui.QMessageBox.warning",
        lambda *a, **k: warnings.append(a) or None,
    )
    geo_path = tmp_path / "geo.laz"
    local_path = tmp_path / "local.laz"
    _write_laz(geo_path, [2_683_400.0, 2_683_460.0], [1_247_800.0, 1_247_850.0])
    _write_laz(local_path, [-10.0, 10.0], [-5.0, 8.0])

    win._start_cloud_load([geo_path, local_path])

    assert warnings
    assert warnings[0][1] == "Cloud coordinate mismatch"
    assert not win._loader_running()


def test_add_cloud_paths_declines_a_mismatched_cloud(win, monkeypatch, tmp_path):
    """The mismatch must be caught BEFORE the new cloud is appended/saved --
    catching it only later (inside _regenerate_preview) would still leave
    the offending cloud written to the TOML, so reopening the project would
    hit the same wall again before the user ever reads the warning."""
    warnings = []
    monkeypatch.setattr(
        "cloud2section.gui.QMessageBox.warning",
        lambda *a, **k: warnings.append(a) or None,
    )
    cloud_dir = tmp_path / "cloud"
    cloud_dir.mkdir()
    local_path = cloud_dir / "local.laz"
    geo_path = cloud_dir / "geo.laz"
    _write_laz(local_path, [-10.0, 10.0], [-5.0, 8.0])
    _write_laz(geo_path, [2_683_400.0, 2_683_460.0], [1_247_800.0, 1_247_850.0])
    win._state["clouds"] = [{"name": "local", "path": "cloud/local.laz"}]

    win._add_cloud_paths([geo_path])

    assert warnings
    assert warnings[0][1] == "Cloud coordinate mismatch"
    names = {c["name"] for c in win._state["clouds"]}
    assert names == {"local"}   # the mismatched cloud was never appended


# ── zoom clamp (real user report: could zoom out until everything collapsed
# on top of everything else, or in until nothing but a flat colour block was
# visible) ─────────────────────────────────────────────────────────────────

def test_zoom_clamp_is_a_noop_before_any_image_is_loaded(win):
    # No _fit_scale baseline yet -- must not raise or silently clamp to 1.0.
    assert win._top_canvas._clamp_zoom_factor(0.5) == pytest.approx(0.5)
    assert win._top_canvas._clamp_zoom_factor(3.0) == pytest.approx(3.0)


def test_zoom_clamp_floors_at_the_min_ratio_of_fit_scale(win):
    _give_top_canvas_a_preview(win)
    fit_scale = win._top_canvas._fit_scale
    assert fit_scale is not None
    for _ in range(200):   # repeated small zoom-out steps, as a real scroll would do
        f = win._top_canvas._clamp_zoom_factor(0.9)
        win._top_canvas.scale(f, f)
    floor = fit_scale * win._top_canvas._ZOOM_MIN_RATIO
    assert win._top_canvas.transform().m11() == pytest.approx(floor, rel=1e-6)


def test_zoom_clamp_ceils_at_the_max_ratio_of_fit_scale(win):
    _give_top_canvas_a_preview(win)
    fit_scale = win._top_canvas._fit_scale
    assert fit_scale is not None
    for _ in range(200):
        f = win._top_canvas._clamp_zoom_factor(1.15)
        win._top_canvas.scale(f, f)
    ceiling = fit_scale * win._top_canvas._ZOOM_MAX_RATIO
    assert win._top_canvas.transform().m11() == pytest.approx(ceiling, rel=1e-6)
