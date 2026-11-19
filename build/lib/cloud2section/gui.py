"""
cloud2section visual GUI.

Layout:
  Left/Center : QTabWidget (Plan View | Elevation View), tabs at bottom.
  Right panel : Parameters (props form) + Sections (tree) + add/delete buttons.
  Bottom      : progress bar + log.

Menus:
  File    → New project / Open project / Save / Add Cloud / Project settings / Quit
  Process → Process all (Ctrl+R) / Process selected (Ctrl+Shift+R) / Regenerate Preview
"""

from __future__ import annotations

import copy
import json
import os
import re
import signal
import sys
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Optional

from PyQt6.QtCore import (
    Qt, QDate, QLocale, QProcess, QProcessEnvironment, QSettings, QThread, QTimer, pyqtSignal,
)
from PyQt6.QtGui import QAction, QActionGroup, QColor, QFont, QKeySequence, QPalette, QTextCursor
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog, QFormLayout,
    QAbstractSpinBox, QGroupBox, QHBoxLayout, QHeaderView, QInputDialog, QLabel, QLineEdit,
    QMainWindow,
    QMenu, QMessageBox, QProgressBar, QPushButton, QScrollArea, QSizePolicy,
    QSpinBox, QSplitter, QStackedWidget, QStatusBar, QStyle, QTabWidget,
    QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)

# NOTE: several imports below are no longer used in this file since the
# v0.65.0 split -- kept on purpose: tests and docs reach them as `gui.X`.
from .canvas import SideViewCanvas, TopViewCanvas, WorldTransform, preview_light_ink
from .geometry import rotated_rect_aabb
from .project import (
    BUILTIN_TEMPLATE_SENTINEL, CELL_SIZE_OPTIONS_MM, OWNER_LABEL_OPTIONS, PAPER_SIZE_OPTIONS,
    PLAN_TYPES, SCALE_OPTIONS, compute_drawing_numbers_from_lists, name_key, qualified_names,
)
from .layout import images_needing_tiles
from .projection import _DEFAULT_SURFACE_POINT_SIZE
from .theme import ThemeManager

from .gui_common import (  # noqa: F401 -- re-exported
    _CLOUD_SUFFIXES,
    _FLOAT_RE,
    _GUI_SUBPROCESS_ENV,
    _STREAM_PCT_RE,
    _THEME,
    _THOUSANDS_SEP_RE,
    _effective_slab,
    _ensure_toml_suffix,
    _fmt_float,
    _kill_process_tree,
    _last_dir,
    _last_stream_percent,
    _parse_lv95_coords,
    _parse_meters,
    _remember_dir,
    _same_cloud_files,
    _section_letter_name,
    _set_theme_manager,
    _settings,
    _spawn_env,
    _theme_manager,
    _unlink_render_artifacts,
)
from .gui_toml import (  # noqa: F401 -- re-exported
    _cloud_point_sizes_line,
    _clouds_line,
    _default_state,
    _load_state_from_toml,
    _sec_lines,
    _today_ddmmyyyy,
    _write_toml,
)
from .gui_loader import (  # noqa: F401 -- re-exported
    CloudLoader,
    _LoadInterrupted,
    _PointCountWorker,
)
from .gui_widgets import (  # noqa: F401 -- re-exported
    _OptBlankMixin,
    _OptSpin,
    _OptSpinInt,
    _RENDER_MODES,
    _ReqCombo,
    _SPIN_DECIMALS,
    _add_clear_button,
    _std_field,
)
from .gui_dialogs import (  # noqa: F401 -- re-exported
    AboutDialog,
    LogWindow,
    ProjectInfoDialog,
    ProjectSettingsDialog,
    _fmt_elapsed,
)
from .gui_props import (  # noqa: F401 -- re-exported
    FacadePropsWidget,
    PlanPropsWidget,
    PlanRegionPropsWidget,
    _CloudRenderRow,
    _PropsBase,
    _finalize_labels_shared,
    _make_form,
    _render_from_rows,
)
from .gui_clouds import _CloudsMixin
from .gui_render import _RenderMixin



# ── Main window ────────────────────────────────────────────────────────────────

def _bold_group_title(box: QGroupBox):
    """Bold just the title text of a top-level right-panel block (Clouds,
    Sections, Parameters) -- scoped to ::title so nested group boxes
    (Overrides, Render from) don't inherit it."""
    box.setStyleSheet("QGroupBox::title { font-weight: bold; }")


class _AutoStackedWidget(QStackedWidget):
    """QStackedWidget sized to the CURRENT page only.

    Qt's QStackedLayout defaults to a size hint that's the max over every
    page ever added, so switching to a shorter page (e.g. facade/plan props,
    which have fewer fields than section props) left dead space below it
    inside the scroll area — the page itself didn't get any shorter as far as
    layout was concerned. Overriding sizeHint/minimumSizeHint to defer to
    `currentWidget()`, and nudging layout on every page switch, makes the
    surrounding QScrollArea track whatever's actually showing.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.currentChanged.connect(lambda _i: self.updateGeometry())

    def sizeHint(self):
        w = self.currentWidget()
        return w.sizeHint() if w is not None else super().sizeHint()

    def minimumSizeHint(self):
        w = self.currentWidget()
        return w.minimumSizeHint() if w is not None else super().minimumSizeHint()


class _SectionTree(QTreeWidget):
    """Sections tree that reorders items by drag-drop, but only WITHIN a category.

    Qt's own move is suppressed; instead the widget computes the source/target
    index and emits ``reordered(sec_type, from_index, to_index)``.  The owner
    moves the underlying list and repopulates the tree from project state.
    """

    reordered = pyqtSignal(str, int, int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDragDropMode(QAbstractItemView.DragDropMode.InternalMove)
        self.setDropIndicatorShown(True)
        # Ctrl/Shift-click multi-select (generate/delete act on the whole
        # selection; the props panel only shows for exactly one selected item).
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)

    def dropEvent(self, event):
        event.ignore()  # never let Qt mutate the tree; we move state ourselves
        drag = self.currentItem()
        drop = self.itemAt(event.position().toPoint())
        if drag is None or drop is None:
            return
        ddata = drag.data(0, Qt.ItemDataRole.UserRole)
        tdata = drop.data(0, Qt.ItemDataRole.UserRole)
        if not ddata or not tdata or str(ddata[0]).endswith("_root"):
            return
        sec_type, from_idx = ddata
        t_raw, t_idx = tdata
        is_root = str(t_raw).endswith("_root")
        t_type = t_raw[:-5] if is_root else t_raw
        if t_type != sec_type:
            return  # cross-category move not allowed

        DI = QAbstractItemView.DropIndicatorPosition
        pos = self.dropIndicatorPosition()
        if is_root:
            to_idx = 1 << 30                      # onto the header → end of list
        elif pos == DI.AboveItem:
            to_idx = t_idx
        else:                                     # BelowItem / OnItem / OnViewport
            to_idx = t_idx + 1

        if to_idx in (from_idx, from_idx + 1):
            return  # no-op move
        self.reordered.emit(sec_type, from_idx, to_idx)


class MainWindow(_CloudsMixin, _RenderMixin, QMainWindow):
    def __init__(self):
        super().__init__()
        self._toml_path: Optional[Path] = None
        self._state: dict = _default_state()
        self._dirty = False
        self._loader: Optional[CloudLoader] = None
        self._align_start_angle = 0.0   # north_deg when the current align session began
        self._canvas_items: dict[tuple, object] = {}
        self._point_count_cache: dict[str, Optional[int]] = {}
        self._point_count_pending: set[str] = set()
        self._count_worker: Optional[_PointCountWorker] = None
        self._selected_key: Optional[tuple] = None
        # Plan regions (rectangular XY sub-areas with their own Z range,
        # see PlanRegionDef): a plan's regions are only materialised as
        # canvas items (PlanRegionItem in the top view, a narrower
        # PlanBandItem in the side view) while that plan itself is the
        # active tree selection -- see _show_plan_regions/_hide_plan_regions.
        # Keyed by (plan_index, region_index) -> (top_item, band_item).
        self._region_canvas_items: dict[tuple[int, int], tuple] = {}
        self._regions_shown_for_plan: Optional[int] = None
        self._selected_region: Optional[tuple[int, int]] = None
        self._block_prop_signals = False
        self._block_tree_signals = False

        # Undo/redo: snapshot-based, coalesced via a short settle timer so a burst
        # of edits (typing, dragging) collapses into one undo step.
        self._undo_stack: list[dict] = []
        self._redo_stack: list[dict] = []
        self._committed_state: dict = copy.deepcopy(self._state)
        self._restoring = False
        self._commit_timer = QTimer(self)
        self._commit_timer.setSingleShot(True)
        self._commit_timer.setInterval(500)
        self._commit_timer.timeout.connect(self._commit_undo_state)

        self._log_win      = LogWindow(self)
        self._about_dlg    = AboutDialog(self)
        self._info_dlg     = ProjectInfoDialog(self)
        self._settings_dlg = ProjectSettingsDialog(self)
        self.setWindowTitle("cloud2section")
        self.resize(1400, 860)
        self.setAcceptDrops(True)  # drop a .toml (open) or cloud file (add) anywhere
        self._build_menu()
        self._build_ui()
        self._status = QStatusBar()
        self.setStatusBar(self._status)
        # Cloud-preview loading shows its progress here instead of a popup
        # dialog (real user request: a modal-ish window in front of the
        # canvas made it awkward to keep editing Project settings while a
        # large cloud loaded) -- a thin bar + Cancel, both hidden until
        # a load is actually running. Right end of the
        # status bar (Qt's own convention for "permanent" widgets); the
        # message text on the left already carries the stage description.
        self._load_progress_bar = QProgressBar()
        self._load_progress_bar.setRange(0, 100)
        self._load_progress_bar.setFixedSize(140, 16)
        self._load_progress_bar.setVisible(False)
        self._load_cancel_btn = QPushButton("Cancel")
        self._load_cancel_btn.setFixedWidth(70)
        self._load_cancel_btn.setVisible(False)
        self._load_cancel_btn.clicked.connect(self._on_load_cancel_clicked)
        self._status.addPermanentWidget(self._load_progress_bar)
        self._status.addPermanentWidget(self._load_cancel_btn)
        # Same non-modal pattern, for the OTHER three background activities
        # that used to either show plain status-bar text (the render queue,
        # export) or a blocking modal (Process all/selected's now-removed
        # ProgressDialog -- real user request: rendering is a background
        # system, its progress must never lock the window). Kept as a
        # second, separate pair rather than folding all four activities
        # into one: the loading pair's cancel path (QThread
        # requestInterruption) is a different, already-correct mechanism
        # from killing a QProcess, not worth the added risk of touching it
        # for polymorphism. The background queue, export, and foreground
        # generate are mutually exclusive at any given time (existing
        # guards below), so only one of the two pairs is ever visible.
        self._activity_progress_bar = QProgressBar()
        self._activity_progress_bar.setRange(0, 100)
        self._activity_progress_bar.setFixedSize(140, 16)
        self._activity_progress_bar.setVisible(False)
        self._activity_cancel_btn = QPushButton("Cancel")
        self._activity_cancel_btn.setFixedWidth(70)
        self._activity_cancel_btn.setVisible(False)
        self._activity_cancel_btn.clicked.connect(self._on_activity_cancel_clicked)
        self._status.addPermanentWidget(self._activity_progress_bar)
        self._status.addPermanentWidget(self._activity_cancel_btn)
        # "Align to Building Axes" mode: appears only while the alignment
        # line is on screen (see _toggle_align_mode). Reset commits the
        # WHOLE PROJECT back to north_deg = 0 (its original orientation)
        # and re-renders; Align commits the line's current angle instead.
        # Both go through _commit_align.
        #
        # The angle field mirrors the handle live in both directions:
        # dragging the handle updates it (_on_align_handle_moved), and
        # typing a value into it moves the handle and live-rotates the
        # preview the same way a drag would (_on_align_angle_field_changed)
        # -- real user request, since the handle alone gives no way to
        # enter an exact angle by hand.
        self._align_angle_field = QDoubleSpinBox()
        self._align_angle_field.setRange(-360.0, 360.0)
        self._align_angle_field.setDecimals(1)
        self._align_angle_field.setSuffix(" °")
        self._align_angle_field.setFixedWidth(80)
        self._align_angle_field.setVisible(False)
        self._align_angle_field.setToolTip(
            "Current alignment angle (degrees CCW from world +X, same "
            "convention as north_deg) -- drag the handle, or type an exact "
            "value here."
        )
        self._align_angle_field.valueChanged.connect(self._on_align_angle_field_changed)
        self._align_reset_btn = QPushButton("Reset")
        self._align_reset_btn.setFixedWidth(70)
        self._align_reset_btn.setVisible(False)
        self._align_reset_btn.clicked.connect(self._reset_align)
        self._align_apply_btn = QPushButton("Align")
        self._align_apply_btn.setFixedWidth(70)
        self._align_apply_btn.setVisible(False)
        self._align_apply_btn.clicked.connect(self._apply_align)
        self._status.addPermanentWidget(self._align_angle_field)
        self._status.addPermanentWidget(self._align_reset_btn)
        self._status.addPermanentWidget(self._align_apply_btn)
        # Restore the last window size/position (falls back to the resize above).
        geo = _settings().value("window_geometry")
        if geo is not None:
            self.restoreGeometry(geo)
        # Restore sidebar layout (splitter sizes) -- must come after _build_ui()
        # added all three sidebar blocks, or Qt discards the restored state.
        h_state = _settings().value("h_split_state")
        if h_state is not None:
            self._h_split.restoreState(h_state)
        side_state = _settings().value("side_split_state")
        if side_state is not None:
            self._side_split.restoreState(side_state)

    # ── menu ──────────────────────────────────────────────────────────────────

    def _build_menu(self):
        mb = self.menuBar()

        # File
        fm = mb.addMenu("File")
        for label, shortcut, slot in (
            ("New project…",  QKeySequence.StandardKey.New,    self._new_project),
            ("Open project…", QKeySequence.StandardKey.Open,   self._open_project),
            ("Save",          QKeySequence.StandardKey.Save,   self._save),
            ("Save As…",      QKeySequence.StandardKey.SaveAs, self._save_as),
        ):
            act = QAction(label, self); act.setShortcut(shortcut)
            act.triggered.connect(slot); fm.addAction(act)
        close_act = QAction("Close Project", self)
        close_act.setShortcut(QKeySequence.StandardKey.Close)
        close_act.triggered.connect(self._close_project)
        fm.addAction(close_act)
        fm.addSeparator()
        cloud_act = QAction("Add Cloud…", self)
        cloud_act.setShortcut(QKeySequence("Ctrl+Shift+O"))
        cloud_act.triggered.connect(self._open_cloud_file)
        fm.addAction(cloud_act)
        fm.addSeparator()
        settings_act = QAction("Project settings…", self)
        settings_act.setShortcut(QKeySequence("Ctrl+I"))
        settings_act.triggered.connect(self._show_project_settings)
        fm.addAction(settings_act)
        fm.addSeparator()
        self._export_menu = fm.addMenu("Export")
        fm.addSeparator()
        qa = QAction("Quit", self); qa.setShortcut(QKeySequence.StandardKey.Quit)
        qa.triggered.connect(self.close); fm.addAction(qa)

        # Edit
        em = mb.addMenu("Edit")
        self._undo_act = QAction("Undo", self)
        self._undo_act.setShortcut(QKeySequence.StandardKey.Undo)
        self._undo_act.triggered.connect(self._undo)
        em.addAction(self._undo_act)
        self._redo_act = QAction("Redo", self)
        self._redo_act.setShortcut(QKeySequence.StandardKey.Redo)
        self._redo_act.triggered.connect(self._redo)
        em.addAction(self._redo_act)
        self._update_undo_actions()

        # Process
        pm = mb.addMenu("Process")
        self._gen_all_act = QAction("Process all", self)
        self._gen_all_act.setShortcut(QKeySequence("Ctrl+R"))
        self._gen_all_act.triggered.connect(self._generate_all)
        pm.addAction(self._gen_all_act)

        self._gen_sel_act = QAction("Process selected", self)
        self._gen_sel_act.setShortcut(QKeySequence("Ctrl+Shift+R"))
        self._gen_sel_act.setEnabled(False)
        self._gen_sel_act.triggered.connect(self._generate_selected)
        pm.addAction(self._gen_sel_act)

        pm.addSeparator()
        self._regen_act = QAction("Regenerate Preview", self)
        self._regen_act.setToolTip(
            "Re-read the point cloud and rebuild the top/side X-ray preview,\n"
            "saving the result in the project's sections folder."
        )
        self._regen_act.setEnabled(False)
        self._regen_act.triggered.connect(self._regenerate_preview)
        pm.addAction(self._regen_act)

        self._align_act = QAction("Align to Building Axes…", self)
        self._align_act.setToolTip(
            "Drag the round handle at local zero in the top view to rotate\n"
            "the preview so a facade lands parallel to a local axis -- for\n"
            "easier drafting only. Incoming clouds are north-aligned on\n"
            "import, so this also sets the project's true-north offset (the\n"
            "printed north arrow) automatically -- see the Site tab. The\n"
            "preview rotates live as you drag, in the same direction the\n"
            "handle sweeps; nothing is re-rendered until you click Align.\n"
            "Reset returns the whole project to its original north-up\n"
            "orientation. Triggering this again while active cancels."
        )
        self._align_act.setEnabled(False)
        self._align_act.triggered.connect(self._toggle_align_mode)
        pm.addAction(self._align_act)

        # File → Export submenu (created above, populated here)
        xm = self._export_menu
        self._export_dxf_act = QAction("Export DXF…", self)
        self._export_dxf_act.setToolTip(
            "Write the flat section layout as a DXF (images referenced from\n"
            "sections/, datums, section lines, Z0) next to the project TOML.\n"
            "One-shot snapshot — re-export after changing sections."
        )
        self._export_dxf_act.triggered.connect(lambda: self._run_export("dxf"))
        xm.addAction(self._export_dxf_act)

        self._export_ifc_act = QAction("Export IFC…", self)
        self._export_ifc_act.setToolTip(
            "Write the layout as an IFC4 file: Site > Building > one Storey\n"
            "per plan/facade/section, with textured image quads, datums and\n"
            "section lines. One-shot snapshot — re-export after changes."
        )
        self._export_ifc_act.triggered.connect(lambda: self._run_export("ifc"))
        xm.addAction(self._export_ifc_act)

        self._export_macro_act = QAction("Export FreeCAD Macro", self)
        self._export_macro_act.setShortcut(QKeySequence("Ctrl+E"))
        self._export_macro_act.setToolTip(
            "Regenerate the .FCMacro from the existing rendered images\n"
            "(no re-render). The macro updates an open FreeCAD document\n"
            "in place when re-run."
        )
        self._export_macro_act.triggered.connect(lambda: self._run_export("macro"))
        xm.addAction(self._export_macro_act)

        self._export_images_act = QAction("Export Images…", self)
        self._export_images_act.setToolTip(
            "Copy every rendered full-resolution PNG as-is into a folder --\n"
            "no DXF, no macro, no tiling/placement. For a workflow that just\n"
            "wants the raw renders themselves."
        )
        self._export_images_act.triggered.connect(lambda: self._run_export("images"))
        xm.addAction(self._export_images_act)

        # Window
        wm = mb.addMenu("Window")
        log_act = QAction("Show Log", self)
        log_act.setShortcut(QKeySequence("Ctrl+L"))
        log_act.triggered.connect(self._show_log)
        wm.addAction(log_act)
        info_act = QAction("Project Information", self)
        info_act.triggered.connect(self._show_project_info)
        wm.addAction(info_act)
        theme = _theme_manager()
        if theme is not None:
            am = wm.addMenu("Appearance")
            group = QActionGroup(self)
            for mode, label in (("auto", "Follow System"),
                                ("light", "Light"), ("dark", "Dark")):
                act = QAction(label, self, checkable=True)
                act.setChecked(theme.mode == mode)
                act.triggered.connect(lambda _c, m=mode: self._set_appearance(m))
                group.addAction(act)
                am.addAction(act)
        wm.addSeparator()
        about_act = QAction("About cloud2section", self)
        about_act.triggered.connect(self._show_about)
        wm.addAction(about_act)

    # ── UI ────────────────────────────────────────────────────────────────────

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(4, 4, 4, 4)
        root.setSpacing(4)

        self._h_split = QSplitter(Qt.Orientation.Horizontal)

        # ── CENTRE: tab widget with canvases (tabs at bottom) ──────────────────
        self._tabs = QTabWidget()
        self._tabs.setTabPosition(QTabWidget.TabPosition.South)
        self._tabs.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._top_canvas  = TopViewCanvas()
        self._side_canvas = SideViewCanvas()
        # Plans tab first (left) and the default selection.
        self._tabs.addTab(self._side_canvas, "Elevation View")
        self._tabs.addTab(self._top_canvas,  "Plan View")
        self._tabs.currentChanged.connect(self._on_tab_changed)

        self._top_canvas.item_selected.connect(self._on_canvas_select)
        self._side_canvas.item_selected.connect(self._on_canvas_select)
        self._top_canvas.facade_draw_requested.connect(self._on_facade_drawn)
        self._side_canvas.plan_draw_requested.connect(self._on_plan_drawn)
        self._top_canvas.region_draw_requested.connect(self._on_region_drawn)
        # Canvases follow the UI theme: white-ink preview on a dark backdrop,
        # re-tinted to black ink on white for the light theme (canvas.set_dark).
        if _theme_manager() is not None:
            for canvas in (self._top_canvas, self._side_canvas):
                canvas.set_dark(_theme_manager().dark)
                _theme_manager().changed.connect(canvas.set_dark)

        # ── LEFT panel: Clouds / Sections / Parameters, each its own bordered,
        # independently resizable block (vertical splitter). Sitting on the left
        # keeps the tab bar (bottom of the canvas) visually independent of the
        # panel blocks, so their bottom edges no longer need to line up. ───────
        self._side_split = QSplitter(Qt.Orientation.Vertical)
        self._side_split.setMinimumWidth(320)
        self._side_split.setChildrenCollapsible(False)
        self._side_split.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        # ── Clouds block ────────────────────────────────────────────────────────
        clouds_box = QGroupBox("Clouds")
        _bold_group_title(clouds_box)
        clouds_box_lay = QVBoxLayout(clouds_box)
        clouds_box_lay.setContentsMargins(6, 10, 6, 6)

        # A flat top-level leaf per project cloud. Right-click for Re-link/
        # Remove (a single cloud, or any multi-selection). Column 1 (point
        # count) mirrors the old grey label.
        self._cloud_tree = QTreeWidget()
        self._cloud_tree.setColumnCount(2)
        self._cloud_tree.setHeaderLabels(["Name", "Points"])
        # Column 0 (name) stretches to fill whatever's left of the panel --
        # dynamically, as the side panel itself is resized -- while column 1
        # (point count, e.g. "897 Mio.", 8 chars max) starts just wide enough
        # for that and stays user-resizable by dragging the header divider
        # (needs the header VISIBLE -- an Interactive section can't be
        # dragged without a header to grab). A hidden header + two Stretch/
        # ResizeToContents columns was the previous approach; Qt's default
        # setStretchLastSection(True) fights a Stretch column 0 for the
        # last section's width, which is what cropped the name roughly in
        # the middle regardless of the explicit resize modes below -- must
        # be turned off so column 1's own Interactive width (not an
        # even/arbitrary split) actually wins.
        header = self._cloud_tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Interactive)
        points_col_w = (
            self._cloud_tree.fontMetrics().horizontalAdvance("897 Mio.") + 24
        )
        self._cloud_tree.setColumnWidth(1, points_col_w)
        self._cloud_tree.setIndentation(14)
        self._cloud_tree.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._cloud_tree.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._cloud_tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._cloud_tree.customContextMenuRequested.connect(self._on_cloud_tree_context_menu)
        clouds_box_lay.addWidget(self._cloud_tree, 1)

        add_row = QWidget()
        add_hl = QHBoxLayout(add_row)
        add_hl.setContentsMargins(0, 0, 0, 0)
        self._add_cloud_btn = QPushButton("Add point cloud")
        self._add_cloud_btn.setFixedHeight(26)
        self._add_cloud_btn.clicked.connect(self._open_cloud_file)
        add_hl.addWidget(self._add_cloud_btn)
        add_hl.addStretch(1)
        clouds_box_lay.addWidget(add_row)

        # Cell size / transparent-background / tile-big-PNG used to live
        # here as live-apply controls; moved to Project settings > Settings
        # (v0.34.0), staged like every other project setting there.

        self._side_split.addWidget(clouds_box)

        # ── Sections block: the tree, then add buttons BELOW it. Deleting is
        # right-click "Remove" (context menu, see _on_tree_context_menu) or
        # the Delete key (keyPressEvent) -- no dedicated toolbar button. ────
        sections_box = QGroupBox("Sections")
        _bold_group_title(sections_box)
        sections_lay = QVBoxLayout(sections_box)
        sections_lay.setContentsMargins(6, 10, 6, 6)
        sections_lay.setSpacing(4)

        self._tree = _SectionTree()
        self._tree.setHeaderHidden(True)
        self._tree.itemSelectionChanged.connect(self._on_tree_selection_changed)
        self._tree.itemDoubleClicked.connect(self._on_tree_double_click)
        self._tree.reordered.connect(self._on_tree_reordered)
        self._tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tree.customContextMenuRequested.connect(self._on_tree_context_menu)
        sections_lay.addWidget(self._tree, stretch=1)
        self._tree_roots: dict[str, QTreeWidgetItem] = {}
        self._build_tree_roots()

        self._btn_facade_grp = QWidget()
        fg = QHBoxLayout(self._btn_facade_grp); fg.setContentsMargins(0,0,0,0); fg.setSpacing(3)
        self._btn_add_facade  = QPushButton("Add facade");  self._btn_add_facade.setFixedHeight(26)
        self._btn_add_section = QPushButton("Add section"); self._btn_add_section.setFixedHeight(26)
        fg.addWidget(self._btn_add_facade); fg.addWidget(self._btn_add_section)
        fg.addStretch()
        self._btn_add_facade.clicked.connect(lambda: self._start_draw("facade"))
        self._btn_add_section.clicked.connect(lambda: self._start_draw("section"))

        self._btn_plan_grp = QWidget()
        pg = QHBoxLayout(self._btn_plan_grp); pg.setContentsMargins(0,0,0,0); pg.setSpacing(3)
        self._btn_add_plan = QPushButton("Add plan"); self._btn_add_plan.setFixedHeight(26)
        self._btn_add_region = QPushButton("Add region"); self._btn_add_region.setFixedHeight(26)
        self._btn_add_region.setToolTip(
            "Add a rectangular sub-area with its own Z range to the selected\n"
            "plan (or the plan owning the selected region) -- e.g. a wing of\n"
            "the building with a different ceiling/floor height. Switches to\n"
            "the top view (Plan View tab) to draw the rectangle."
        )
        self._btn_add_region.setEnabled(False)
        pg.addWidget(self._btn_add_plan)
        pg.addWidget(self._btn_add_region)
        pg.addStretch()
        self._btn_add_plan.clicked.connect(lambda: self._start_draw("plan"))
        self._btn_add_region.clicked.connect(lambda: self._start_draw("region"))
        self._btn_plan_grp.setVisible(False)

        sections_lay.addWidget(self._btn_facade_grp)
        sections_lay.addWidget(self._btn_plan_grp)

        self._side_split.addWidget(sections_box)

        # ── Parameters block ─────────────────────────────────────────────────
        params_box = QGroupBox("Parameters")
        _bold_group_title(params_box)
        params_box_lay = QVBoxLayout(params_box)
        params_box_lay.setContentsMargins(6, 10, 6, 6)

        self._props_stack = _AutoStackedWidget()
        placeholder = QLabel("Select a section\nor draw one on the canvas.")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        placeholder.setStyleSheet("color: grey;")
        self._props_stack.addWidget(placeholder)            # 0
        self._facade_props  = FacadePropsWidget("facade")  # 1
        self._section_props = FacadePropsWidget("section") # 2
        self._plan_props    = PlanPropsWidget()             # 3
        self._region_props  = PlanRegionPropsWidget()        # 4
        for w in (self._facade_props, self._section_props, self._plan_props, self._region_props):
            self._props_stack.addWidget(w)
        # Shared label column width across all three forms, not per-widget, so
        # input fields start at the same x on every page (see _mk_label).
        _finalize_labels_shared([self._facade_props, self._section_props, self._plan_props,
                                  self._region_props])

        self._facade_props.changed.connect(lambda: self._on_props_changed("facade"))
        self._section_props.changed.connect(lambda: self._on_props_changed("section"))
        self._plan_props.changed.connect(lambda: self._on_props_changed("plan"))
        # Duplicate-name check: modal warning once the Name edit is committed
        # (inline label updates live from _on_props_changed). Last-warned
        # (type, index, name) so Enter + the following focus-out don't pop it
        # twice for the same name.
        self._last_dup_warned = None
        for _t in ("facade", "section", "plan"):
            self._props_for(_t)[0].building_changed.connect(
                lambda t=_t: self._on_building_changed(t))
        self._facade_props.name_committed.connect(lambda: self._on_name_committed("facade"))
        self._section_props.name_committed.connect(lambda: self._on_name_committed("section"))
        self._plan_props.name_committed.connect(lambda: self._on_name_committed("plan"))
        self._region_props.changed.connect(self._on_region_props_changed)

        params_scroll = QScrollArea()
        params_scroll.setWidgetResizable(True)
        params_scroll.setFrameShape(QScrollArea.Shape.NoFrame)
        params_scroll.setWidget(self._props_stack)
        params_box_lay.addWidget(params_scroll)

        self._side_split.addWidget(params_box)

        # Initial proportions (all three remain freely resizable by dragging the
        # handles between them): Clouds compact, Sections/Parameters share the rest.
        self._side_split.setStretchFactor(0, 0)
        self._side_split.setStretchFactor(1, 1)
        self._side_split.setStretchFactor(2, 1)
        self._side_split.setSizes([160, 340, 340])

        # Sidebar on the LEFT, canvas tabs on the right.
        self._h_split.addWidget(self._side_split)
        self._h_split.addWidget(self._tabs)
        self._h_split.setStretchFactor(0, 0)
        self._h_split.setStretchFactor(1, 1)
        self._h_split.setSizes([340, 1020])
        root.addWidget(self._h_split, stretch=1)

        # Splitter handles default to a hairline (~4-5 px) that's genuinely
        # hard to grab with a trackpad or on a high-DPI display (real user
        # report). Widen both splitters' handles and give them a visible
        # hover/pressed highlight so the grab target is both bigger and
        # discoverable — cosmetic only, doesn't change layout behavior.
        # The stylesheet is set on each QSplitter directly, NOT on the
        # QMainWindow: Qt's QStyleSheetStyle can make ANY stylesheet
        # anywhere in the ancestor chain force every descendant widget onto
        # the CSS-driven paint path, which has known quirks around
        # respecting a widget's own setPalette() calls (e.g. _OptBlankMixin's
        # grey placeholder text on a blank override field). Scoping it to
        # just the two splitters — which have no styled descendants that
        # matter — avoids that risk entirely.
        _splitter_qss = """
            QSplitter::handle { background: palette(mid); }
            QSplitter::handle:hover { background: palette(highlight); }
            QSplitter::handle:pressed { background: palette(highlight); }
            QSplitter::handle:horizontal { width: 10px; }
            QSplitter::handle:vertical { height: 10px; }
        """
        for splitter in (self._h_split, self._side_split):
            splitter.setHandleWidth(10)
            splitter.setStyleSheet(_splitter_qss)

        # Sync the add/delete button group to the default (Plans) tab.
        self._on_tab_changed(self._tabs.currentIndex())

        self._proc: Optional[QProcess] = None
        # Export subprocess (separate from the generate proc so a slow FreeCAD
        # export can never clobber the generate flow's single-proc guard).
        self._export_proc: Optional[QProcess] = None
        # Export kind waiting for a foreground render to finish (chained from
        # _on_proc_done when the user accepted the "render first" prompt).
        self._pending_export: Optional[str] = None
        # (toml path, image name) pairs the user already said "No" to in the
        # "too big for CAD -- enable tiles?" prompt (_maybe_offer_tiling), so
        # it doesn't nag on every export; a NEW oversized image asks again.
        self._tiling_declined: set[tuple[str, str]] = set()
        # Background render queue (see the "background render queue" section):
        # names whose PNG is out of date / being rendered / failed-and-held,
        # plus the queue's own proc handle and debounce timer (a few seconds
        # after the last edit, mirroring the undo _commit_timer pattern).
        self._bg_dirty:    set[str] = set()
        self._bg_inflight: set[str] = set()
        self._bg_failed:   set[str] = set()
        self._bg_progress = 0          # jobs started in the current batch
        # Snapshot of _bg_dirty taken when a foreground run (_run_generate)
        # launches -- see _on_proc_done for why this is needed.
        self._run_launch_dirty: set[str] = set()
        self._bg_proc: Optional[QProcess] = None
        self._bg_shadow: Optional[Path] = None
        self._bg_timer = QTimer(self)
        self._bg_timer.setSingleShot(True)
        self._bg_timer.setInterval(3000)
        self._bg_timer.timeout.connect(self._bg_maybe_start)

    # ── tab change ────────────────────────────────────────────────────────────

    def _on_tab_changed(self, index: int):
        # Reference tabs by widget, not a hardcoded index, so tab order is free.
        is_plans = self._tabs.widget(index) is self._side_canvas
        self._btn_facade_grp.setVisible(not is_plans)
        self._btn_plan_grp.setVisible(is_plans)
        (self._side_canvas if is_plans else self._top_canvas).fit_view()

    # ── log window ────────────────────────────────────────────────────────────

    def _show_log(self):
        self._log_win.show()
        self._log_win.raise_()
        self._log_win.activateWindow()

    def _set_appearance(self, mode: str):
        """Window > Appearance: Follow System / Light / Dark (persisted)."""
        theme = _theme_manager()
        if theme is None:
            return
        theme.set_mode(mode)
        _settings().setValue("appearance", mode)

    def _show_about(self):
        self._about_dlg.exec()

    def _show_project_info(self):
        self._info_dlg.refresh(self._state, self._toml_path, self._output_dir())
        self._info_dlg.show()
        self._info_dlg.raise_()
        self._info_dlg.activateWindow()

    def _show_project_settings(self):
        self._settings_dlg.refresh(self._state)
        self._settings_dlg.show()
        self._settings_dlg.raise_()
        self._settings_dlg.activateWindow()

    # ── tree ──────────────────────────────────────────────────────────────────

    def _build_tree_roots(self):
        self._block_tree_signals = True
        self._tree.clear()
        self._tree_roots = {}
        for key, label in (("plan","Plans"),("facade","Facades"),("section","Sections")):
            item = QTreeWidgetItem(self._tree, [label])
            item.setData(0, Qt.ItemDataRole.UserRole, (key + "_root", -1))
            item.setExpanded(True)
            # Roots are drop targets (append to category) but not draggable.
            item.setFlags(item.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            self._tree_roots[key] = item
        self._block_tree_signals = False

    def _tree_text(self, item: dict, sec_type: str, index: int) -> str:
        """Tree row label: "<building> <name>" whenever the element has a
        Building set, else just the name -- ALWAYS, not only when the name is
        shared with another element (user request: showing the building on
        some rows and not others read as a bug). Display only: the element's
        identity (`_render_ids`) still gains the building prefix only for a
        shared name, so existing files/FreeCAD objects aren't renamed."""
        name = item.get("name", "") or f"{sec_type}_{index+1}"
        building = (item.get("building") or "").strip()
        return f"{building} {name}" if building else name

    def _refresh_tree_labels(self):
        """Re-label every facade/section/plan row in place (selection kept)
        -- an edit to one element can add/remove another's building suffix."""
        self._block_tree_signals = True
        for sec_type in ("facade", "section", "plan"):
            root = self._tree_roots.get(sec_type)
            items = self._state.get(sec_type + "s", [])
            if root is None or root.childCount() != len(items):
                continue      # tree mid-rebuild; _populate_tree relabels anyway
            for i, d in enumerate(items):
                root.child(i).setText(0, self._tree_text(d, sec_type, i))
        self._block_tree_signals = False

    def _populate_tree(self):
        self._block_tree_signals = True
        self._build_tree_roots()
        for i, sec in enumerate(self._state.get("facades", [])):
            ch = QTreeWidgetItem(self._tree_roots["facade"], [self._tree_text(sec, "facade", i)])
            ch.setData(0, Qt.ItemDataRole.UserRole, ("facade", i))
        for i, sec in enumerate(self._state.get("sections", [])):
            ch = QTreeWidgetItem(self._tree_roots["section"], [self._tree_text(sec, "section", i)])
            ch.setData(0, Qt.ItemDataRole.UserRole, ("section", i))
        for i, plan in enumerate(self._state.get("plans", [])):
            ch = QTreeWidgetItem(self._tree_roots["plan"], [self._tree_text(plan, "plan", i)])
            ch.setData(0, Qt.ItemDataRole.UserRole, ("plan", i))
            # Regions nest under their plan -- lets "this new rectangle" be
            # selected directly from the tree even when several regions
            # overlap/stack visually on the canvas (real user request).
            for r_i, region in enumerate(plan.get("regions", [])):
                rch = QTreeWidgetItem(ch, [region.get("name", "") or f"region_{r_i+1}"])
                rch.setData(0, Qt.ItemDataRole.UserRole, ("region", (i, r_i)))
                # No drag-reorder for regions (unlike facades/sections/plans)
                # -- _SectionTree.dropEvent assumes an int index, and a
                # region's index is a (plan, region) tuple; region order
                # isn't meaningful enough to justify teaching it that shape.
                rch.setFlags(rch.flags() & ~Qt.ItemFlag.ItemIsDragEnabled)
            if plan.get("regions"):
                ch.setExpanded(True)
        for key in ("facade","section","plan"):
            n = len(self._state.get(key+"s", []))
            lbl = {"facade":"Facades","section":"Sections","plan":"Plans"}[key]
            self._tree_roots[key].setText(0, f"{lbl} ({n})")
        self._tree.expandAll()
        self._block_tree_signals = False

    def _tree_select_item(self, sec_type: str, index: int):
        """Select exactly this item in the tree (clearing any multi-selection) —
        used to sync the tree FROM a canvas click or a programmatic selection."""
        root = self._tree_roots.get(sec_type)
        if root and 0 <= index < root.childCount():
            self._block_tree_signals = True
            self._tree.clearSelection()
            self._tree.setCurrentItem(root.child(index))
            self._block_tree_signals = False

    def _tree_select_region(self, plan_index: int, region_index: int):
        """Select exactly a region's tree row (nested under its plan) —
        mirrors _tree_select_item for the region case."""
        root = self._tree_roots.get("plan")
        if not root or not (0 <= plan_index < root.childCount()):
            return
        plan_item = root.child(plan_index)
        if not (0 <= region_index < plan_item.childCount()):
            return
        self._block_tree_signals = True
        self._tree.clearSelection()
        self._tree.setCurrentItem(plan_item.child(region_index))
        self._block_tree_signals = False

    def _selected_tree_keys(self) -> list[tuple]:
        """(sec_type, index) for every non-root item currently selected in the
        tree -- for a region, `index` is itself a (plan_index, region_index)
        tuple (see _populate_tree)."""
        keys = []
        for it in self._tree.selectedItems():
            data = it.data(0, Qt.ItemDataRole.UserRole)
            if data and not str(data[0]).endswith("_root"):
                keys.append((data[0], data[1]))
        return keys

    def _on_tree_selection_changed(self):
        """Show props only for an exactly-one-item selection; 0 or 2+ selected
        items show no props (nothing to edit unambiguously) — see _show_no_props."""
        if self._block_tree_signals:
            return
        keys = self._selected_tree_keys()
        if len(keys) == 1:
            sec_type, index = keys[0]
            if sec_type == "region":
                self._select_region(index[0], index[1], from_tree=True)
            else:
                self._select_item(sec_type, index, from_tree=True)
        else:
            self._show_no_props()

    def _show_no_props(self):
        """Deselect on canvas and blank the props panel (0 or 2+ tree items selected)."""
        self._selected_key = None
        self._selected_region = None
        self._hide_plan_regions()
        self._btn_add_region.setEnabled(False)
        for item in self._canvas_items.values():
            item.set_selected(False)
        self._props_stack.setCurrentIndex(0)
        self._gen_sel_act.setText("Process selected")
        self._gen_sel_act.setEnabled(False)

    def _on_tree_double_click(self, item: QTreeWidgetItem, _col: int):
        if self._block_tree_signals:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data or str(data[0]).endswith("_root"):
            return
        sec_type, index = data
        if sec_type == "region":
            self._rename_region(index[0], index[1])
            return
        items = self._state.get(sec_type + "s", [])
        if not (0 <= index < len(items)):
            return
        if sec_type == "section":
            # Sections are auto-named "A - A", "B - B", ... by their order in
            # the list (see _relabel_sections_metadata_only) -- reorder in
            # the tree to change a section's letter instead of typing a name.
            self._status.showMessage(
                "Section names are assigned automatically by their order in "
                "the list (A - A, B - B, …) — drag to reorder to change them.",
                5000,
            )
            return
        current_name = items[index].get("name", "")
        new_name, ok = QInputDialog.getText(
            self, "Rename", f"Rename '{current_name}':", text=current_name
        )
        if ok and new_name.strip():
            new_name = new_name.strip()
            others = self._name_conflicts(sec_type, index, new_name)
            if others:
                # Refused outright: a duplicate means only one of the two
                # elements would ever be rendered/imported.
                self._warn_duplicate_name(new_name, others, refused=True)
                return
            self._rename_item(sec_type, index, new_name)

    def _on_tree_context_menu(self, pos):
        """Right-click on a facade/section/plan/region: 'Remove' (the only
        delete affordance now -- the toolbar '-' buttons were removed).
        Delete key still works too (see keyPressEvent)."""
        item = self._tree.itemAt(pos)
        if item is None:
            return
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if not data or str(data[0]).endswith("_root"):
            return
        if item not in self._tree.selectedItems():
            self._tree.clearSelection()
            item.setSelected(True)
            self._tree.setCurrentItem(item)
        if not self._selected_tree_keys():
            return
        menu = QMenu(self)
        remove_act = menu.addAction("Remove")
        chosen = menu.exec(self._tree.viewport().mapToGlobal(pos))
        if chosen is remove_act:
            self._delete_selected_items()

    def _rename_item(self, sec_type: str, index: int, new_name: str):
        items = self._state.get(sec_type + "s", [])
        if not (0 <= index < len(items)):
            return
        before = self._ids_snapshot()
        items[index]["name"] = new_name
        # Metadata-only where possible, else drop the outdated PNG + re-render
        # -- for this element AND any other whose identity the rename shifted
        # (a same-named element on another building, see _render_ids).
        self._reconcile_ids(before)
        ci = self._canvas_items.get((sec_type, index))
        if ci:
            ci.set_name(new_name)
        self._update_tree_label(sec_type, index, new_name)
        if self._selected_key == (sec_type, index):
            self._load_props(sec_type, items[index])
        self._mark_dirty()

    def _rename_region(self, plan_index: int, region_index: int):
        """Free-form rename via double-click, mirroring _rename_item -- a
        region's name is purely cosmetic (the render only reads its
        rectangle + Z range), so unlike a facade/section/plan rename this
        never needs to touch a cached PNG or trigger a re-render."""
        plans = self._state.get("plans", [])
        if not (0 <= plan_index < len(plans)):
            return
        regions = plans[plan_index].get("regions", [])
        if not (0 <= region_index < len(regions)):
            return
        current_name = regions[region_index].get("name", "")
        new_name, ok = QInputDialog.getText(
            self, "Rename", f"Rename '{current_name}':", text=current_name
        )
        if not ok or not new_name.strip():
            return
        new_name = new_name.strip()
        regions[region_index]["name"] = new_name
        items = self._region_canvas_items.get((plan_index, region_index))
        if items:
            for it in items:
                it.set_name(new_name)
        self._populate_tree()
        self._tree_select_region(plan_index, region_index)
        if self._selected_region == (plan_index, region_index):
            self._load_region_props(regions[region_index])
        self._mark_dirty()

    def _try_rename_metadata_only(self, sec_type: str, old_name: str, new_name: str) -> bool:
        """Rename a facade/section/plan's cached render in place (PNG file +
        sections.json entry) instead of triggering a full re-render.

        A pure rename shouldn't need to touch pixels at all, but the PNG
        filename is derived from the element's name (`<name>.png`), so
        without this the only option was a full re-projection from the point
        cloud -- which, for a project whose images were originally rendered
        by an older app version, can legitimately come back with slightly
        different dimensions and shift every later column in the flat layout
        (see layout.py's cumulative x_cursor). Patching the cached metadata in
        place guarantees that can never happen for a rename.

        Returns True on success (caller must skip the discard+enqueue
        re-render). Returns False -- touching nothing on disk -- when it's
        not safe to do this, so the caller falls back to the normal
        re-render path."""
        out_dir = self._output_dir()
        if out_dir is None:
            return False
        meta_path = out_dir / "sections.json"
        if not meta_path.is_file():
            return False
        try:
            with open(meta_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return False
        images = data.get("images", [])

        # A background batch already in flight for either name: it's working
        # from a frozen shadow-TOML snapshot and will rewrite sections.json
        # when it finishes -- racing that write is unsafe, so skip the
        # optimization this one time and let the normal path handle it.
        if old_name in self._bg_inflight or new_name in self._bg_inflight:
            return False

        idx = next((i for i, img in enumerate(images)
                    if img.get("type") == sec_type and img.get("name") == old_name), None)
        if idx is None:
            return False
        # sections.json is keyed by name alone elsewhere (_stale_export_names),
        # so refuse a collision rather than clobber another element's entry/PNG.
        if any(img.get("name") == new_name for i, img in enumerate(images) if i != idx):
            return False

        old_png = Path(images[idx].get("filepath", ""))
        if not old_png.is_file():
            return False
        # The on-disk stem may carry a drawing-number prefix ("104 old_name",
        # see cli.py's numbered filenames) that a pure rename must preserve --
        # a rename alone never changes the element's position/number, only
        # its name. Reconstruct the new stem by swapping just the name
        # portion; an on-disk name that doesn't match either the plain or
        # prefixed shape (unexpected) falls back to a full re-render rather
        # than guessing.
        old_stem = old_png.stem
        if old_stem == old_name:
            new_stem = new_name
        elif old_stem.endswith(" " + old_name):
            prefix = old_stem[: -len(old_name)]
            new_stem = f"{prefix}{new_name}"
        else:
            return False
        new_png = out_dir / f"{new_stem}.png"
        if new_png.exists():
            return False

        try:
            old_png.rename(new_png)
        except OSError:
            return False
        # Kill the old-stem CAD sidecars the rename orphaned (regenerated on
        # demand at the next export).
        _unlink_render_artifacts(old_png)

        images[idx]["name"] = new_name
        images[idx]["filepath"] = str(new_png.resolve())
        # The pinned flat-layout column anchors (layout.compute_layout) are
        # keyed "<kind>:<name>" -- rename the key too, or the element would be
        # treated as new at the next export and jump to the end of the sheet.
        cols = (data.get("layout") or {}).get("columns")
        if isinstance(cols, dict):
            old_key = f"{sec_type}:{old_name}"
            if old_key in cols:
                cols[f"{sec_type}:{new_name}"] = cols.pop(old_key)
        try:
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except OSError:
            # Best-effort: the PNG is already renamed but the JSON write
            # failed. Not worse than an interrupted background render; the
            # next full run/bg-enqueue will resync sections.json from disk.
            return False
        return True

    def _drop_render_metadata(self, sec_type: str, name: str) -> bool:
        """Remove one element's cached render — sections.json entry, PNG and
        CAD sidecars — so a delete (or a rename that falls back to a full
        re-render) never leaves an outdated PNG on disk.

        Skips (returns False) while a batch/foreground run is in flight:
        racing that run's own sections.json write is unsafe, and cli.py's
        `_cleanup_replaced_pngs` removes the file after the next run anyway."""
        if not name:
            return False
        if name in self._bg_inflight or self._bg_running() or (
                self._proc and self._proc.state() != QProcess.ProcessState.NotRunning):
            return False
        out_dir = self._output_dir()
        if out_dir is None:
            return False
        meta_path = out_dir / "sections.json"
        if not meta_path.is_file():
            return False
        try:
            with open(meta_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            return False
        images = data.get("images", [])
        idx = next((i for i, img in enumerate(images)
                    if img.get("type") == sec_type and img.get("name") == name), None)
        if idx is None:
            return False
        entry = images.pop(idx)
        if entry.get("filepath"):
            _unlink_render_artifacts(Path(entry["filepath"]))
        try:
            with open(meta_path, "w", encoding="utf-8") as f:
                json.dump(data, f, indent=2, ensure_ascii=False)
        except OSError:
            return False
        return True

    def _on_tree_reordered(self, sec_type: str, from_idx: int, to_idx: int):
        """Move an item within its category list, then rebuild tree + canvas."""
        items = self._state.get(sec_type + "s", [])
        if not (0 <= from_idx < len(items)):
            return
        obj = items.pop(from_idx)
        to_idx = max(0, min(to_idx, len(items) + 1))
        if to_idx > from_idx:
            to_idx -= 1
        to_idx = min(to_idx, len(items))
        items.insert(to_idx, obj)

        # A reorder shifts drawing numbers but never pixels: reconcile the
        # cached PNG filenames + sections.json order without re-rendering.
        self._renumber_metadata_only()
        # Indices changed → rebuild canvas items (keyed by (type, index)) and tree.
        self._rebuild_canvas_items()
        self._populate_tree()
        self._mark_dirty()
        self._select_item(sec_type, to_idx)

    def _state_numbering(self) -> dict | None:
        """Drawing numbers for the current state's element order, or None when
        numbering is off (no page_template → filenames are plain names)."""
        if not (self._state.get("project") or {}).get("page_template"):
            return None

        def pairs(key):
            return [(self._rid(d), bool(d.get("include_layout")), d.get("drawing_number"))
                    for d in self._state.get(key, [])]

        return compute_drawing_numbers_from_lists(
            plans=pairs("plans"), facades=pairs("facades"), sections=pairs("sections"))

    def _reconcile_section_render(self, index: int, old_name: str, new_name: str):
        """Reconcile one section's cached render from `old_name` to
        `new_name` on disk (state name is already final by the time this
        runs — see `_relabel_sections_metadata_only`). Same fallback policy
        as the interactive `_rename_item`: prefer a metadata-only PNG
        rename, else drop the stale cache entry and let the background
        queue re-render — always under `new_name`, never a throwaway temp,
        so a failed rename can never enqueue a render under a name nothing
        else will ever look for."""
        if old_name == new_name:
            return
        if not self._try_rename_metadata_only("section", old_name, new_name):
            self._drop_render_metadata("section", old_name)
            self._bg_discard(old_name)
            self._bg_enqueue(new_name)

    def _relabel_sections_metadata_only(self) -> bool:
        """Keep every section named "A - A", "B - B", ... top to bottom by
        its position in the project's sections list (user request: dragging
        a section to reorder it is how you change its letter, instead of
        typing a name) — metadata-only, no re-render, mirroring
        `_renumber_metadata_only` below.

        Two steps, deliberately kept separate:

        1. Update every changed section's `state["name"]` up front, in one
           pass, with no disk I/O at all. This guarantees the fallback in
           `_reconcile_section_render` above can only ever enqueue a
           section's real, final name.
        2. Reconcile each changed section's cached render on disk, old name
           -> final name. A direct rename can collide with another changing
           section's file still sitting on the target name (the common case:
           two sections swapping letters) -- detected and routed through one
           throwaway *disk-only* temp name for just the blocked side, revisited
           once its blocker has moved off that name. A section with nothing
           cached yet has nothing to collide with, so it always goes straight
           to its final name. Bounded to at most one temp hop per section
           (each index is retried at most once) even for a longer rotation
           (A->B->C->A): a temp hop always frees a name for someone else to
           claim, so the remaining conflicts keep shrinking every pass and a
           second collision on the same index just falls through to the
           normal drop+enqueue fallback rather than looping.

        Returns True if anything actually changed (caller refreshes the
        tree/canvas either way — cheap and idempotent when nothing did)."""
        sections = self._state.get("sections", [])
        desired = [_section_letter_name(i) for i in range(len(sections))]
        changes = [(i, sections[i].get("name", ""), desired[i])
                   for i in range(len(sections)) if sections[i].get("name") != desired[i]]
        if not changes:
            return False
        self._mark_dirty()

        for i, _old_name, new_name in changes:
            sections[i]["name"] = new_name

        on_disk = {i: old_name for i, old_name, _new_name in changes}
        pending = [i for i, _old_name, _new_name in changes]
        while pending:
            i = pending.pop()
            old_name, final_name = on_disk[i], desired[i]
            if old_name == final_name:
                continue
            blocked = any(j != i and on_disk[j] == final_name for j in on_disk)
            if blocked and not old_name.startswith("__c2s_relabel_"):
                temp = f"__c2s_relabel_{i}__"
                if self._try_rename_metadata_only("section", old_name, temp):
                    on_disk[i] = temp
                    pending.insert(0, i)   # revisit once the blocker moves off final_name
                    continue
                # Nothing to preserve (e.g. no cached render at all) -- fall
                # through to the normal fallback below instead of retrying.
            self._reconcile_section_render(i, old_name, final_name)
            on_disk[i] = final_name

        for i, _old_name, new_name in changes:
            ci = self._canvas_items.get(("section", i))
            if ci:
                ci.set_name(new_name)
            self._update_tree_label("section", i, new_name)
            if self._selected_key == ("section", i):
                self._load_props("section", sections[i])
        return True

    def _renumber_metadata_only(self):
        """Reconcile the current element order against two things that
        depend on it, both metadata-only (no re-render): the "A - A" /
        "B - B" / ... section letters (`_relabel_sections_metadata_only`),
        then the drawing numbers baked into every numbered element's PNG
        filename.

        For the drawing-number half: rename each mismatched PNG on disk,
        patch its sections.json `filepath`, and re-sort the images array to
        project order (layout band positions follow sections.json order at
        export time) — mirroring `_try_rename_metadata_only`'s approach for
        renames.

        An entry that can't be safely renamed (PNG missing, target name
        taken, or its name in a running background batch) is enqueued for a
        normal background re-render instead. While any batch or foreground
        run is in flight, disk isn't touched at all (relabeling included) —
        `_bg_on_done` calls this again once the run finishes, so a mid-run
        reorder still converges."""
        if self._bg_inflight or self._bg_running() or (
                self._proc and self._proc.state() != QProcess.ProcessState.NotRunning):
            return  # retried from _bg_on_done / _on_proc_done paths
        relabeled = self._relabel_sections_metadata_only()
        numbers = self._state_numbering()
        if numbers is None:
            if relabeled:
                self._populate_tree()
            return
        out_dir = self._output_dir()
        if out_dir is None:
            if relabeled:
                self._populate_tree()
            return
        meta_path = out_dir / "sections.json"
        if not meta_path.is_file():
            if relabeled:
                self._populate_tree()
            return
        try:
            with open(meta_path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, json.JSONDecodeError):
            if relabeled:
                self._populate_tree()
            return
        images = data.get("images", [])

        changed = False
        for img in images:
            kind, name = img.get("type"), img.get("name")
            n = numbers.get(kind, {}).get(name)
            if n is None or not img.get("filepath"):
                continue
            expected = f"{n} {name}"
            old_png = Path(img["filepath"])
            if old_png.stem == expected:
                continue
            new_png = out_dir / f"{expected}{old_png.suffix or '.png'}"
            if not old_png.is_file() or new_png.exists():
                self._bg_enqueue(name)
                continue
            try:
                old_png.rename(new_png)
            except OSError:
                self._bg_enqueue(name)
                continue
            _unlink_render_artifacts(old_png)   # old-stem CAD sidecars
            img["filepath"] = str(new_png.resolve())
            changed = True

        # Entries for elements no longer in the state keep their old spot at
        # the end (they're dropped by the next real run, same as before).
        by_key = {(img.get("type"), img.get("name")): img for img in images}
        ordered_keys = (
            [("facade", self._rid(d)) for d in self._state.get("facades", [])]
            + [("section", self._rid(d)) for d in self._state.get("sections", [])]
            + [("plan", self._rid(d)) for d in self._state.get("plans", [])]
        )
        reordered = [by_key[k] for k in ordered_keys if k in by_key]
        keyset = set(ordered_keys)
        reordered += [img for img in images
                      if (img.get("type"), img.get("name")) not in keyset]
        if reordered != images:
            data["images"] = reordered
            changed = True

        if changed:
            try:
                with open(meta_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2, ensure_ascii=False)
            except OSError:
                pass  # best-effort, same policy as _try_rename_metadata_only

        if relabeled:
            self._populate_tree()

    # ── canvas item management ────────────────────────────────────────────────

    def _rebuild_canvas_items(self):
        self._top_canvas.clear_items()
        self._side_canvas.clear_items()
        self._canvas_items.clear()
        # clear_items() above already removed any region items from the
        # scene (they were added via the same self._items list) -- drop the
        # now-stale references rather than leave them for _hide_plan_regions
        # to try to remove a second time.
        self._region_canvas_items.clear()
        self._regions_shown_for_plan = None
        for i, sec in enumerate(self._state.get("facades", [])):
            self._add_facade_canvas_item("facade", i, sec)
        for i, sec in enumerate(self._state.get("sections", [])):
            self._add_facade_canvas_item("section", i, sec)
        for i, plan in enumerate(self._state.get("plans", [])):
            self._add_plan_canvas_item(i, plan)
        # Re-materialise the current selection's regions (a plan itself, or
        # one of its regions) -- otherwise they'd silently vanish from both
        # canvases after an undo/redo or project reload until re-selected.
        if self._selected_key is not None and self._selected_key[0] == "plan":
            self._show_plan_regions(self._selected_key[1])
        if self._selected_region is not None:
            plan_index, r_index = self._selected_region
            items = self._region_canvas_items.get((plan_index, r_index))
            if items:
                for it in items:
                    it.set_selected(True)

    def _add_facade_canvas_item(self, sec_type: str, index: int, sec: dict):
        w_front, w_back = _effective_slab(sec, sec_type)
        key = (sec_type, index)
        item = self._top_canvas.add_facade_item(
            p1=sec["p1"], p2=sec["p2"],
            w_front=w_front, w_back=w_back,
            name=sec["name"], sec_type=sec_type,
            on_geometry_changed=lambda p1,p2,wf,wb,_k=key: self._canvas_geom_changed(_k,p1,p2,wf,wb),
            on_selected=lambda _item,_k=key: self._select_item(_k[0],_k[1],from_canvas=True),
            on_reverse=lambda _k=key: self._reverse_facade_direction(_k),
        )
        self._canvas_items[key] = item

    def _add_plan_canvas_item(self, index: int, plan: dict):
        key = ("plan", index)
        item = self._side_canvas.add_plan_item(
            z_bottom=plan["z_bottom"], z_top=plan["z_top"],
            name=plan["name"],
            on_geometry_changed=lambda zb,zt,_k=key: self._canvas_plan_changed(_k,zb,zt),
            on_selected=lambda _item,_k=key: self._select_item(_k[0],_k[1],from_canvas=True),
        )
        self._canvas_items[key] = item

    # ── plan regions ─────────────────────────────────────────────────────────
    # A region is only materialised as canvas items while its OWNING plan is
    # the active tree selection (selecting a region also selects its plan --
    # see _select_region) -- avoids permanently cluttering the top view with
    # rectangles from plans nobody is currently editing, the way facades/
    # sections (which have no such "owner" concept) are always shown.

    def _region_world_x_range(self, region: dict) -> tuple[float, float]:
        """The region's true world-X extent -- once rotated this is NOT
        simply p1/p2's raw X values (the rectangle's other two corners can
        reach further out), so it goes through the same rotated-AABB
        helper the canvas item itself uses (PlanRegionItem.world_x_range)."""
        p1, p2 = region["points"]
        x_min, _, x_max, _ = rotated_rect_aabb(p1, p2, region.get("angle_deg", 0.0))
        return x_min, x_max

    def _show_plan_regions(self, plan_index: int):
        """(Re)materialise every region of plans[plan_index] as canvas items.

        No-op if plan_index's regions are already shown AND materialised
        1:1 (region count unchanged since) -- this matters beyond avoiding
        redundant work: `_select_item` calls this synchronously from a
        region item's own `on_selected` (fired from its `mousePressEvent`,
        still on the call stack). Without the "already shown" half of this
        guard, clicking a region rectangle destroyed-and-recreated its own
        QGraphicsItem (via `_hide_plan_regions` -> `scene().removeItem`)
        from inside its own event handler -- a real reported crash: a raw
        SIGSEGV deep in libQt6Widgets (no Python traceback at all, unlike
        the unrelated CloudLoader RuntimeError bug) when Qt's scene event
        dispatch touched the now-deleted item after the handler returned.
        The region-count half matters too: `_on_region_drawn` appends to
        plan["regions"] then re-selects the SAME (already-shown) plan to
        materialise the new region -- without it, that add would silently
        no-op and the new rectangle would never appear."""
        plans = self._state.get("plans", [])
        if not (0 <= plan_index < len(plans)):
            self._hide_plan_regions()
            return
        regions = plans[plan_index].get("regions", [])
        if (self._regions_shown_for_plan == plan_index
                and len(self._region_canvas_items) == len(regions)):
            return
        self._hide_plan_regions()
        for r_index, region in enumerate(regions):
            self._add_region_canvas_items(plan_index, r_index, region)
        self._regions_shown_for_plan = plan_index

    def _hide_plan_regions(self):
        for top_item, band_item in self._region_canvas_items.values():
            self._top_canvas.remove_item(top_item)
            self._side_canvas.remove_item(band_item)
        self._region_canvas_items.clear()
        self._regions_shown_for_plan = None

    def _add_region_canvas_items(self, plan_index: int, r_index: int, region: dict):
        key = (plan_index, r_index)
        top_item = self._top_canvas.add_region_item(
            p1=region["points"][0], p2=region["points"][1], name=region["name"],
            on_geometry_changed=lambda p1, p2, angle, _k=key: self._canvas_region_rect_changed(_k, p1, p2, angle),
            on_selected=lambda _item, _k=key: self._select_region(_k[0], _k[1], from_canvas=True),
            angle_deg=region.get("angle_deg", 0.0),
        )
        band_item = self._side_canvas.add_region_band_item(
            z_bottom=region["z_bottom"], z_top=region["z_top"], name=region["name"],
            x_range=self._region_world_x_range(region),
            on_geometry_changed=lambda zb, zt, _k=key: self._canvas_region_band_changed(_k, zb, zt),
            on_selected=lambda _item, _k=key: self._select_region(_k[0], _k[1], from_canvas=True),
        )
        self._region_canvas_items[key] = (top_item, band_item)

    def _canvas_region_rect_changed(self, key: tuple[int, int], p1: list, p2: list,
                                    angle_deg: float = 0.0):
        plan_index, r_index = key
        plans = self._state.get("plans", [])
        if not (0 <= plan_index < len(plans)):
            return
        regions = plans[plan_index].get("regions", [])
        if not (0 <= r_index < len(regions)):
            return
        regions[r_index]["points"] = [list(p1), list(p2)]
        regions[r_index]["angle_deg"] = angle_deg
        if self._selected_region == key:
            self._load_region_props(regions[r_index])
        items = self._region_canvas_items.get(key)
        if items:
            _, band_item = items
            band_item.set_x_range(self._region_world_x_range(regions[r_index]))
        self._mark_dirty()
        self._bg_enqueue(self._rid(plans[plan_index]))

    def _canvas_region_band_changed(self, key: tuple[int, int], z_bottom: float, z_top: float):
        plan_index, r_index = key
        plans = self._state.get("plans", [])
        if not (0 <= plan_index < len(plans)):
            return
        regions = plans[plan_index].get("regions", [])
        if not (0 <= r_index < len(regions)):
            return
        regions[r_index]["z_bottom"] = z_bottom
        regions[r_index]["z_top"] = z_top
        if self._selected_region == key:
            self._load_region_props(regions[r_index])
        self._mark_dirty()
        self._bg_enqueue(self._rid(plans[plan_index]))

    # ── selection ─────────────────────────────────────────────────────────────

    def _props_for(self, sec_type: str):
        """(props widget, stack index) for a section type."""
        return {
            "facade":  (self._facade_props,  1),
            "section": (self._section_props, 2),
            "plan":    (self._plan_props,    3),
        }[sec_type]

    def _load_props(self, sec_type: str, item: dict):
        """Load an item into its props form without firing change signals."""
        self._block_prop_signals = True
        # Fallback shown when a hand-edited TOML entry has no render_mode:
        # the project-level default is what the CLI would actually use.
        default = self._state.get("project", {}).get("render_mode", "xray")
        self._props_for(sec_type)[0].load(item, default)
        self._block_prop_signals = False
        self._refresh_name_warning()

    # ── duplicate element names ───────────────────────────────────────────────

    _KIND_LABEL = {"facade": "facade", "section": "section", "plan": "plan"}

    def _elements(self) -> "list[tuple[str, dict]]":
        """Every facade/section/plan as (kind, state dict), in the one fixed
        order every identity helper below shares."""
        return [(kind, d) for kind in ("facade", "section", "plan")
                for d in self._state.get(kind + "s", [])]

    def _render_ids(self) -> list[str]:
        """Each element's unique identity, aligned with `_elements()` --
        project.qualified_names, the same rule `cloud2section run` applies:
        the plain name, or "<building> <name>" when that name is shared with
        another element (two buildings each having a "North" facade). This,
        not the bare name, is what the render queue, `--only`, sections.json
        and the PNG filenames are keyed by."""
        return qualified_names([(d.get("name", ""), d.get("building", ""))
                                for _k, d in self._elements()])

    def _rid(self, item: dict) -> str:
        """Identity (see `_render_ids`) of one element's state dict."""
        for (_k, d), uid in zip(self._elements(), self._render_ids()):
            if d is item:
                return uid
        return item.get("name", "")

    def _ids_snapshot(self) -> "list[tuple[str, dict, str]]":
        """(kind, state dict, identity) for every element -- take one BEFORE
        a name/building edit or a delete, hand it to `_reconcile_ids` after."""
        return [(k, d, uid) for (k, d), uid in zip(self._elements(), self._render_ids())]

    def _reconcile_ids(self, before, skip: "dict | None" = None):
        """Bring the cached renders / render queue in line after an edit that
        may have changed element identities -- including those of elements
        the user didn't touch: naming a second facade "North" turns the
        existing one into "house North", deleting it turns that one back.

        Per element whose identity changed (deleted ones are the caller's
        job; `skip` = one element the caller handles itself): rename its
        cached PNG + sections.json entry in place when possible, otherwise
        drop the outdated render and queue a re-render under the new
        identity. Never touches a cached render another element now answers
        to, and never queues a render under an identity two elements share
        (it would overwrite the other's PNG)."""
        now = {id(d): uid for (_k, d), uid in zip(self._elements(), self._render_ids())}
        owned = list(now.values())
        for kind, d, old in before:
            new = now.get(id(d))
            if d is skip or new is None or new == old:
                continue
            new_ok = bool(new) and owned.count(new) == 1
            if old in owned:
                # Another element answers to the old identity now, so the
                # cached render under it can't be told apart from this one's
                # -- leave it, render this element fresh, and re-render the
                # other too if what's cached isn't actually its geometry.
                if new_ok:
                    self._bg_enqueue(new)
                if old in self._stale_export_names():
                    self._bg_enqueue(old)
                continue
            if not new_ok:
                self._bg_discard(old)
                continue
            was_dirty = old in self._bg_dirty
            if old and self._try_rename_metadata_only(kind, old, new):
                self._bg_discard(old)
                if was_dirty:
                    self._bg_enqueue(new)
            else:
                self._drop_render_metadata(kind, old)
                self._bg_discard(old)
                self._bg_enqueue(new)
        self._refresh_tree_labels()

    def _name_conflicts(self, sec_type: str, index: int, name: str) -> list[str]:
        """Other facades/sections/plans this element would collide with if
        it were called `name` -- same identity (see `_render_ids`; compared
        with project.name_key, the shared PNG / FreeCAD object namespace
        across all three kinds), as "facade 'nord'"-style descriptions. Two
        elements sharing a name on DIFFERENT buildings don't collide."""
        if not name:
            return []
        elems = self._elements()
        pairs = [(d.get("name", ""), d.get("building", "")) for _k, d in elems]
        items = self._state.get(sec_type + "s", [])
        if not (0 <= index < len(items)):
            return []
        me = next((j for j, (_k, d) in enumerate(elems) if d is items[index]), None)
        if me is None:
            return []
        pairs[me] = (name, pairs[me][1])
        uids = qualified_names(pairs)
        key = name_key(uids[me])
        return [f"{self._KIND_LABEL[kind]} '{uids[j]}'"
                for j, (kind, _d) in enumerate(elems)
                if j != me and pairs[j][0] and name_key(uids[j]) == key]

    def _refresh_name_warning(self):
        if self._selected_key is None:
            return
        sec_type, index = self._selected_key
        if sec_type not in ("facade", "section", "plan"):
            return
        items = self._state.get(sec_type + "s", [])
        if not (0 <= index < len(items)):
            return
        self._props_for(sec_type)[0].set_name_conflict(
            self._name_conflicts(sec_type, index, items[index].get("name", "")))

    def _on_name_committed(self, sec_type: str):
        """Name field edit finished: pop a one-off warning if the new name
        duplicates another element's (the inline label stays up meanwhile)."""
        if self._selected_key is None or self._selected_key[0] != sec_type:
            return
        _, index = self._selected_key
        items = self._state.get(sec_type + "s", [])
        if not (0 <= index < len(items)):
            return
        name = items[index].get("name", "")
        others = self._name_conflicts(sec_type, index, name)
        if not others or self._last_dup_warned == (sec_type, index, name):
            return
        self._last_dup_warned = (sec_type, index, name)
        self._warn_duplicate_name(name, others)

    def _warn_duplicate_name(self, name: str, others: "list[str]", refused: bool = False):
        QMessageBox.warning(
            self, "Duplicate name",
            f"The name '{name}' is already used by " + ", ".join(others) + ".\n\n"
            "Facades, sections and plans share one namespace (image files and "
            "FreeCAD objects), so only one of them would be rendered/imported.\n"
            "The same name is fine on different buildings: fill in a "
            "different \"Building\" for each of them.\n\n"
            + ("The element was not renamed." if refused
               else "Please give this element a unique name or its own Building."))

    def _load_region_props(self, region: dict):
        self._block_prop_signals = True
        self._region_props.load(region)
        self._block_prop_signals = False

    def _on_region_props_changed(self):
        if self._block_prop_signals or self._selected_region is None:
            return
        plan_index, r_index = self._selected_region
        plans = self._state.get("plans", [])
        if not (0 <= plan_index < len(plans)):
            return
        regions = plans[plan_index].get("regions", [])
        if not (0 <= r_index < len(regions)):
            return
        d = self._region_props.get_state()
        regions[r_index].update(d)
        items = self._region_canvas_items.get((plan_index, r_index))
        if items:
            top_item, band_item = items
            top_item.set_name(d["name"])
            # set_angle preserves the rectangle's current SIZE, which means
            # p1/p2 move to stay consistent with the new angle (see
            # PlanRegionItem.set_angle) -- write them back so state doesn't
            # drift from what the canvas item (and thus the actual render)
            # now holds.
            top_item.set_angle(d["angle_deg"])
            regions[r_index]["points"] = [top_item.p1, top_item.p2]
            band_item.set_name(d["name"])
            band_item.set_geometry(d["z_bottom"], d["z_top"])
            band_item.set_x_range(self._region_world_x_range(regions[r_index]))
        self._update_tree_region_label(plan_index, r_index, d["name"])
        self._mark_dirty()
        self._bg_enqueue(self._rid(plans[plan_index]))

    def _select_item(self, sec_type: str, index: int,
                     from_tree=False, from_canvas=False):
        self._selected_key = (sec_type, index)
        self._selected_region = None
        self._btn_add_region.setEnabled(sec_type == "plan")
        if sec_type == "plan":
            self._show_plan_regions(index)   # no-op if already shown for this plan
        else:
            self._hide_plan_regions()

        # Skip the forced tab switch for a canvas-originated selection: the
        # user is already looking at whatever canvas they clicked on. This
        # matters specifically for a region click -- its rectangle lives on
        # the top canvas (Plan View tab) but sec_type is "plan" (side
        # canvas / Elevation View tab) since a region has no render job of
        # its own, so without this guard selecting a region while working in
        # the top view yanked the tab back to Elevation View on every click (real
        # user report). A tree-originated selection still switches tabs.
        if not from_canvas:
            target_widget = self._side_canvas if sec_type == "plan" else self._top_canvas
            target_tab = self._tabs.indexOf(target_widget)
            if self._tabs.currentIndex() != target_tab:
                self._tabs.setCurrentIndex(target_tab)

        for item in self._canvas_items.values():
            item.set_selected(False)
        ci = self._canvas_items.get((sec_type, index))
        if ci:
            ci.set_selected(True)

        if not from_tree:
            self._tree_select_item(sec_type, index)

        items = self._state.get(sec_type + "s", [])
        name = items[index].get("name", "") if 0 <= index < len(items) else ""
        _widget, stack_idx = self._props_for(sec_type)
        if 0 <= index < len(items):
            self._load_props(sec_type, items[index])
        self._props_stack.setCurrentIndex(stack_idx)

        self._gen_sel_act.setText(f"Process {name}" if name else "Process selected")
        self._gen_sel_act.setEnabled(True)

    def _select_region(self, plan_index: int, region_index: int,
                       from_tree=False, from_canvas=False):
        """Select a plan region: the owning plan becomes (and stays) the
        active selection -- its own band/canvas items are what "Process
        selected" etc. still operate on, since a region has no render job
        of its own -- but the SPECIFIC region's rectangle/band get the
        selected highlight and the props panel shows the region's own
        (Name, Z bottom, Z top) mini-form instead of the plan's."""
        plans = self._state.get("plans", [])
        if not (0 <= plan_index < len(plans)):
            return
        regions = plans[plan_index].get("regions", [])
        if not (0 <= region_index < len(regions)):
            return
        self._select_item("plan", plan_index, from_tree=True, from_canvas=from_canvas)
        self._selected_region = (plan_index, region_index)
        self._btn_add_region.setEnabled(True)

        for top_item, band_item in self._region_canvas_items.values():
            top_item.set_selected(False)
            band_item.set_selected(False)
        items = self._region_canvas_items.get((plan_index, region_index))
        if items:
            for it in items:
                it.set_selected(True)

        if not from_tree:
            self._tree_select_region(plan_index, region_index)

        self._load_region_props(regions[region_index])
        self._props_stack.setCurrentIndex(4)
        name = regions[region_index].get("name", "")
        self._gen_sel_act.setText(f"Process {plans[plan_index].get('name','')}" if name else "Process selected")

    def _on_canvas_select(self, item):
        for key, items in self._region_canvas_items.items():
            if item in items:
                self._select_region(key[0], key[1], from_canvas=True)
                return
        for (sec_type, index), ci in self._canvas_items.items():
            if ci is item:
                self._select_item(sec_type, index, from_canvas=True)
                return

    # ── direction reverse ─────────────────────────────────────────────────────

    def _reverse_facade_direction(self, key: tuple):
        sec_type, index = key
        items = self._state.get(sec_type + "s", [])
        if not (0 <= index < len(items)):
            return
        sec = items[index]
        sec["p1"], sec["p2"] = sec["p2"], sec["p1"]
        ci = self._canvas_items.get(key)
        if ci:
            ci.set_geometry(sec["p1"], sec["p2"], ci.w_front, ci.w_back)
        self._select_item(sec_type, index)
        self._mark_dirty()
        self._bg_enqueue(self._rid(sec))

    # ── canvas geometry callbacks ─────────────────────────────────────────────

    def _canvas_geom_changed(self, key, p1, p2, w_front, w_back):
        sec_type, index = key
        items = self._state.get(sec_type + "s", [])
        if not (0 <= index < len(items)):
            return
        items[index]["p1"] = list(p1)
        items[index]["p2"] = list(p2)
        if sec_type != "facade":
            # Facades have no depth handles (fixed depth model, v0.18.0);
            # canvas drag only changes p1/p2. Writing w_front/w_back here for
            # a facade would store _effective_slab's display-only placeholder
            # (0.0, 0.0) as if it were a real override.
            items[index]["w_front"] = w_front
            items[index]["w_back"]  = w_back
        if self._selected_key == key:
            self._load_props(sec_type, items[index])
        self._mark_dirty()
        self._bg_enqueue(self._rid(items[index]))

    def _canvas_plan_changed(self, key, z_bottom, z_top):
        _, index = key
        plans = self._state.get("plans", [])
        if not (0 <= index < len(plans)):
            return
        plans[index]["z_bottom"] = z_bottom
        plans[index]["z_top"]    = z_top
        if self._selected_key == key:
            self._load_props("plan", plans[index])
        self._mark_dirty()
        self._bg_enqueue(self._rid(plans[index]))

    # ── properties callbacks ──────────────────────────────────────────────────

    def _on_building_changed(self, sec_type: str):
        """Title-block Building field edited: print-page annotation, read
        from the TOML at macro-export time -- store it, no re-render. The one
        exception is an element sharing its name with another: there the
        building is part of the identity (see `_render_ids`), so the cached
        render is renamed to follow it (re-rendered only if that fails)."""
        if self._block_prop_signals or self._selected_key is None:
            return
        sel_type, index = self._selected_key
        items = self._state.get(sec_type + "s", [])
        if sel_type != sec_type or not (0 <= index < len(items)):
            return
        before = self._ids_snapshot()
        items[index]["building"] = self._props_for(sec_type)[0].building_edit.text().strip()
        self._reconcile_ids(before)
        self._update_tree_label(sec_type, index, items[index].get("name", ""))
        self._refresh_name_warning()
        self._mark_dirty()

    def _on_props_changed(self, sec_type: str):
        if self._block_prop_signals or self._selected_key is None:
            return
        sel_type, index = self._selected_key
        if sel_type != sec_type:
            return
        old_include = False
        before = self._ids_snapshot()
        if sec_type in ("facade", "section"):
            items = self._state.get(sec_type + "s", [])
            if not (0 <= index < len(items)):
                return
            me = items[index]
            old_include = bool(items[index].get("include_layout"))
            d = self._props_for(sec_type)[0].get_state()
            items[index].update(d)
            ci = self._canvas_items.get((sec_type, index))
            if ci:
                wf, wb = _effective_slab(d, sec_type)
                ci.set_geometry(d["p1"], d["p2"], wf, wb)
                ci.set_name(d["name"])
                self._update_tree_label(sec_type, index, d["name"])
        elif sec_type == "plan":
            plans = self._state.get("plans", [])
            if not (0 <= index < len(plans)):
                return
            me = plans[index]
            old_include = bool(plans[index].get("include_layout"))
            d = self._plan_props.get_state()
            plans[index].update(d)
            ci = self._canvas_items.get(("plan", index))
            if ci:
                ci.set_geometry(d["z_bottom"], d["z_top"])
                ci.set_name(d["name"])
                self._update_tree_label("plan", index, d["name"])
        self._mark_dirty()
        new_name = d.get("name", "")
        self._refresh_name_warning()
        # The queue is keyed by identity (see _render_ids), not the bare name.
        old_id = next((uid for _k, it, uid in before if it is me), "")
        new_id = self._rid(me)
        # A rename can shift OTHER elements' identities too (a same-named
        # element on another building gains/loses its building prefix).
        self._reconcile_ids(before, skip=me)
        if old_id and old_id != new_id:
            # Renamed: old PNG name is obsolete -- unless another element
            # still carries that identity (renaming one of a duplicate pair).
            if old_id not in self._render_ids():
                self._bg_discard(old_id)
        # Never render under an identity another element already owns: the
        # PNG (and its sections.json entry) would overwrite that element's.
        if not self._name_conflicts(sec_type, index, new_name):
            self._bg_enqueue(new_id)
        # Toggling include_layout shifts the drawing numbers of every element
        # after this one (and the 900+ shelf) — reconcile their cached PNG
        # filenames without re-rendering them (same bug class as a reorder;
        # the toggled element itself was just enqueued above anyway).
        if bool(d.get("include_layout")) != old_include:
            self._renumber_metadata_only()

    def _update_tree_label(self, sec_type: str, index: int, name: str):
        root = self._tree_roots.get(sec_type)
        items = self._state.get(sec_type + "s", [])
        if root and 0 <= index < root.childCount() and index < len(items):
            self._block_tree_signals = True
            root.child(index).setText(0, self._tree_text(items[index], sec_type, index))
            self._block_tree_signals = False

    def _update_tree_region_label(self, plan_index: int, region_index: int, name: str):
        root = self._tree_roots.get("plan")
        if not root or not (0 <= plan_index < root.childCount()):
            return
        plan_item = root.child(plan_index)
        if 0 <= region_index < plan_item.childCount():
            self._block_tree_signals = True
            plan_item.child(region_index).setText(0, name or f"region_{region_index+1}")
            self._block_tree_signals = False

    # ── delete ────────────────────────────────────────────────────────────────

    def _delete_selected_items(self):
        """Delete every currently tree-selected facade/section/plan/region
        (ctrl/shift multi-select aware; a single selection behaves exactly
        as before). A region has no render/PNG of its own -- deleting one
        only ever touches its parent plan's `regions` list, handled
        separately from the facade/section/plan path below."""
        keys = self._selected_tree_keys()
        if not keys:
            return
        region_keys = [idx for st, idx in keys if st == "region"]
        other_keys = [(st, idx) for st, idx in keys if st != "region"]

        if len(keys) == 1:
            if region_keys:
                plan_index, r_index = region_keys[0]
                plans = self._state.get("plans", [])
                regions = plans[plan_index].get("regions", []) if 0 <= plan_index < len(plans) else []
                name = regions[r_index].get("name", "region") if 0 <= r_index < len(regions) else "region"
            else:
                sec_type, index = other_keys[0]
                items = self._state.get(sec_type + "s", [])
                name = items[index].get("name", "item") if 0 <= index < len(items) else "item"
            prompt = f"Delete '{name}'?"
        else:
            prompt = f"Delete {len(keys)} selected items?"
        if QMessageBox.question(
            self, "Delete", prompt,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        ) != QMessageBox.StandardButton.Yes:
            return

        # Group regions by owning plan, delete each plan's region indices in
        # descending order (independent of every other plan's own list).
        touched_plans: set[int] = set()
        by_plan: dict[int, list[int]] = {}
        for plan_index, r_index in region_keys:
            by_plan.setdefault(plan_index, []).append(r_index)
        plans = self._state.get("plans", [])
        for plan_index, r_indices in by_plan.items():
            if not (0 <= plan_index < len(plans)):
                continue
            regions = plans[plan_index].setdefault("regions", [])
            for r_index in sorted(set(r_indices), reverse=True):
                if 0 <= r_index < len(regions):
                    regions.pop(r_index)
            touched_plans.add(plan_index)
        for plan_index in touched_plans:
            self._bg_enqueue(self._rid(plans[plan_index]))

        # Group by type and delete each type's indices in descending order so
        # removing one doesn't shift the meaning of the others still queued.
        by_type: dict[str, list[int]] = {}
        for sec_type, index in other_keys:
            by_type.setdefault(sec_type, []).append(index)
        # Identities as of BEFORE any pop: removing one of two same-named
        # elements changes the survivor's identity (see _render_ids).
        before = self._ids_snapshot()
        id_of = {id(d): uid for _k, d, uid in before}

        for sec_type, indices in by_type.items():
            items = self._state.get(sec_type + "s", [])
            canvas = self._top_canvas if sec_type != "plan" else self._side_canvas
            for index in sorted(set(indices), reverse=True):
                if not (0 <= index < len(items)):
                    continue
                name = id_of.get(id(items[index]), "")
                self._bg_discard(name)
                # Drop the cached render too — a deleted element's PNG must
                # not linger on disk or in sections.json (it would otherwise
                # still appear in exports until the next full run).
                self._drop_render_metadata(sec_type, name)
                items.pop(index)
                ci = self._canvas_items.pop((sec_type, index), None)
                if ci:
                    canvas.remove_item(ci)
                new_items: dict = {}
                for (st, idx), item in self._canvas_items.items():
                    if st == sec_type and idx > index:
                        new_items[(st, idx - 1)] = item
                    else:
                        new_items[(st, idx)] = item
                self._canvas_items = new_items

        self._reconcile_ids(before)   # survivors whose identity just changed
        # Removing an element with a print page shifts every later element's
        # drawing number: reconcile the cached PNG filenames right away.
        self._renumber_metadata_only()
        self._show_no_props()
        self._populate_tree()
        self._mark_dirty()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Delete and self._selected_tree_keys():
            self._delete_selected_items()
        else:
            super().keyPressEvent(event)

    # ── draw mode ─────────────────────────────────────────────────────────────

    def _start_draw(self, mode: str):
        if mode == "plan":
            self._tabs.setCurrentIndex(self._tabs.indexOf(self._side_canvas))
            self._side_canvas.start_draw("plan")
            self._status.showMessage("Drag in side view to define a plan band.", 4000)
        else:
            self._tabs.setCurrentIndex(self._tabs.indexOf(self._top_canvas))
            self._top_canvas.start_draw(mode)
            self._status.showMessage(f"Drag in top view to draw a new {mode}.", 4000)

    def _unique_item_name(self, group: str, base: str) -> str:
        """A name not already used in state ``group`` ("facades", "sections",
        "plans" or "clouds"); appends _2, _3, … on collision."""
        existing = {it.get("name") for it in self._state.get(group, [])}
        if base not in existing:
            return base
        i = 2
        while f"{base}_{i}" in existing:
            i += 1
        return f"{base}_{i}"

    def _on_facade_drawn(self, mode: str, p1: list, p2: list):
        sec_type = mode
        # Defaults: facades use surface render, sections use xray
        default_render = "surface" if sec_type == "facade" else "xray"
        # Sections are auto-named "A - A", "B - B", ... by list position (see
        # _relabel_sections_metadata_only) -- a new one is appended at the
        # end, so it just gets the next letter; facades keep free-form names.
        auto_name = (_section_letter_name(len(self._state.get("sections", [])))
                     if sec_type == "section"
                     else self._unique_item_name(sec_type + "s", f"new_{sec_type}"))
        new_item = {
            "name":           auto_name,
            "p1":             p1, "p2": p2,
            # Section default: 2 m in front of the cut, 0 m behind.
            # Facade default: 1 m front, full depth behind (w_back=None=∞).
            "w_front":        1.0 if sec_type == "facade" else 2.0,
            "w_back":         None if sec_type == "facade" else 0.0,
            "slab_depth": None, "cell_size": None,
            "n_voxel_layers": None,
            "render_mode":    default_render,
            "point_size":     None,
            "cut_point_size": None,
            "clouds":         None,
            "cloud_point_sizes": None,
            "include_layout": True,
        }
        self._state.setdefault(sec_type + "s", []).append(new_item)
        index = len(self._state[sec_type + "s"]) - 1
        self._add_facade_canvas_item(sec_type, index, new_item)
        self._populate_tree()
        self._mark_dirty()
        self._bg_enqueue(self._rid(new_item))
        self._select_item(sec_type, index)

    def _on_plan_drawn(self, z_bottom: float, z_top: float):
        new_plan = {
            "name": self._unique_item_name("plans", "new_plan"),
            "z_bottom": z_bottom, "z_top": z_top,
            "cell_size": None, "n_voxel_layers": None,
            "render_mode": "xray", "point_size": None, "clouds": None,
            "cloud_point_sizes": None,
            "include_layout": True,
            "regions": [],
        }
        self._state.setdefault("plans", []).append(new_plan)
        index = len(self._state["plans"]) - 1
        self._add_plan_canvas_item(index, new_plan)
        self._populate_tree()
        self._mark_dirty()
        self._bg_enqueue(self._rid(new_plan))
        self._select_item("plan", index)

    def _unique_region_name(self, plan: dict, base: str) -> str:
        existing = {r.get("name") for r in plan.get("regions", [])}
        if base not in existing:
            return base
        i = 2
        while f"{base}_{i}" in existing:
            i += 1
        return f"{base}_{i}"

    def _on_region_drawn(self, p1: list, p2: list):
        """A rectangle was drawn in the top view while a plan (or one of its
        regions) was selected -- see _btn_add_region / _start_draw("region").
        New region defaults to the parent plan's OWN Z range, so it starts
        as a visual no-op until its side-view handles are dragged to
        actually diverge (see _canvas_region_band_changed)."""
        plan_index = None
        if self._selected_region is not None:
            plan_index = self._selected_region[0]
        elif self._selected_key is not None and self._selected_key[0] == "plan":
            plan_index = self._selected_key[1]
        plans = self._state.get("plans", [])
        if plan_index is None or not (0 <= plan_index < len(plans)):
            self._status.showMessage(
                "Select a plan first, then Add Region.", 4000)
            return
        plan = plans[plan_index]
        new_region = {
            "name": self._unique_region_name(plan, "new_region"),
            "points": [list(p1), list(p2)],
            "z_bottom": plan["z_bottom"],
            "z_top": plan["z_top"],
            "angle_deg": 0.0,
        }
        plan.setdefault("regions", []).append(new_region)
        r_index = len(plan["regions"]) - 1
        self._populate_tree()
        self._mark_dirty()
        self._bg_enqueue(self._rid(plan))
        self._select_region(plan_index, r_index)

    # ── "Align to Building Axes" ─────────────────────────────────────────────
    #
    # A drag handle at local zero (world 0, 0) in the top canvas, rather
    # than a 2-point pick: dragging it live-rotates the DISPLAYED PREVIEW
    # PIXMAP only (canvas.TopViewCanvas.set_preview_rotation, no re-render,
    # no data touched) for immediate feedback, and the handle's angle
    # (geometry.align_handle_angle_deg) is fed to north_deg only when
    # "Align" is clicked -- see _commit_align. This also fixes a real user
    # report: entering align mode used to depend on a facade pick machinery
    # wired to the SAME preview-load/re-render path a big cloud was already
    # busy (re)running, so starting to align meant waiting for an
    # already-stale render to finish first; now nothing backend-side runs
    # until Align (or Reset) is clicked, and _commit_align cancels any
    # in-flight load first rather than silently no-op'ing behind it (see
    # _start_cloud_load's "already loading" guard). Dragging the handle
    # rotates the preview in the SAME on-screen direction the handle itself
    # sweeps (see geometry.align_handle_angle_deg's docstring) -- a real
    # user report on the previous sign, which visibly rotated the two
    # oppositely.
    #
    # The handle STARTS at the CURRENT north_deg (not 0) -- see
    # geometry.py's "Align to Building Axes handle" section for why this
    # alone is what makes a second/refining align session compose correctly
    # with a prior one, with no extra "undo the current transform" step
    # needed (unlike the old 2-point-pick design this replaced).
    #
    # Reset commits north_deg = 0 immediately -- the WHOLE PROJECT's
    # original, north-up orientation -- exactly like Align does but with a
    # fixed angle, rather than merely reverting the in-progress drag back
    # to wherever this align session started from (the old, narrower
    # behaviour: a real user found it didn't actually reset an already-
    # rotated project at all).

    def _toggle_align_mode(self):
        if self._top_canvas.align_handle_active():
            self._cancel_align_mode()
            return
        if not self._top_canvas.has_image():
            self._status.showMessage(
                "Load a point cloud preview first (Add point cloud).", 4000)
            return
        self._align_start_angle = float(self._state.get("project", {}).get("north_deg", 0.0))
        self._tabs.setCurrentIndex(self._tabs.indexOf(self._top_canvas))
        self._top_canvas.show_align_handle(
            self._align_start_angle, self._on_align_handle_moved,
        )
        self._align_angle_field.blockSignals(True)
        self._align_angle_field.setValue(self._align_start_angle)
        self._align_angle_field.blockSignals(False)
        self._align_angle_field.setVisible(True)
        self._align_reset_btn.setVisible(True)
        self._align_apply_btn.setVisible(True)
        self._align_act.setText("Cancel Alignment")
        self._status.showMessage(
            "Drag the round handle (or type an angle) to rotate the "
            "preview, then click Align -- or Reset to restore north-up.", 6000)

    def _on_align_handle_moved(self, angle_deg: float):
        delta = angle_deg - self._align_start_angle
        self._top_canvas.set_preview_rotation(delta)
        # Mirror the drag into the field without re-triggering
        # _on_align_angle_field_changed (which would otherwise feed straight
        # back into set_align_handle_angle/set_preview_rotation every move).
        self._align_angle_field.blockSignals(True)
        self._align_angle_field.setValue(angle_deg)
        self._align_angle_field.blockSignals(False)

    def _on_align_angle_field_changed(self, value: float):
        """Typing an exact angle moves the handle and live-rotates the
        preview exactly as a drag would -- the field and the handle are two
        inputs to the same state, kept in sync in both directions (see
        _on_align_handle_moved for the reverse direction)."""
        if not self._top_canvas.align_handle_active():
            return
        self._top_canvas.set_align_handle_angle(value)
        self._on_align_handle_moved(value)

    def _exit_align_mode(self):
        # Deliberately does NOT touch the pixmap's live rotation -- callers
        # decide that themselves (_cancel_align_mode resets it immediately,
        # _commit_align leaves it rotated as a stand-in until the fresh
        # render lands, see its comment below).
        self._top_canvas.hide_align_handle()
        self._align_angle_field.setVisible(False)
        self._align_reset_btn.setVisible(False)
        self._align_apply_btn.setVisible(False)
        self._align_act.setText("Align to Building Axes…")

    def _cancel_align_mode(self):
        self._top_canvas.reset_preview_rotation()
        self._exit_align_mode()
        self._status.showMessage("Alignment cancelled.", 3000)

    def _apply_align(self):
        angle = self._top_canvas.align_handle_angle()
        if angle is None:
            return
        self._commit_align(angle)

    def _reset_align(self):
        if not self._top_canvas.align_handle_active():
            return
        self._commit_align(0.0, reset=True)

    def _commit_align(self, angle: float, *, reset: bool = False):
        # Leave the pixmap rotated (not reset) -- it stands in for the
        # correctly-rotated render until _start_cloud_load's fresh image
        # replaces it below (a brand-new pixmap item, rotation 0 by
        # construction), instead of flashing back to unrotated first.
        self._exit_align_mode()

        proj = self._state.setdefault("project", {})
        proj["north_deg"] = angle
        self._mark_dirty()
        for name in self._element_names():
            self._bg_enqueue(name)
        if self._element_names():
            verb = "Orientation reset to north-up" if reset else "Project aligned"
            self._status.showMessage(
                f"{verb} -- existing facade/section/plan picks may no "
                "longer be in the right place. Re-pick as needed.", 8000)
        else:
            verb = "Reset to north-up" if reset else "Aligned"
            self._status.showMessage(f"{verb} (north = {angle:.2f}°).", 5000)
        # Cancel any in-flight preview load rather than silently no-op'ing
        # behind it (see the block-level comment above) -- start fresh
        # immediately. Skip silently (no modal) if a cloud file is missing,
        # same reasoning as ProjectSettingsDialog._on_save's origin-change
        # path: this fires from a button click, not an explicit "load the
        # cloud" action.
        self._cancel_load()
        if self._state.get("clouds") and not self._missing_clouds():
            self._start_cloud_load(self._cloud_paths())
        else:
            # No fresh render is coming to replace the rotated stand-in --
            # drop it now rather than leave a rotated preview stuck on
            # screen indefinitely.
            self._top_canvas.reset_preview_rotation()

    # ── save / open / new ─────────────────────────────────────────────────────

    def _mark_dirty(self):
        if not self._dirty:
            self._dirty = True
            self._update_title()
        # Schedule a coalesced undo snapshot (skipped while restoring).
        if not self._restoring:
            self._commit_timer.start()

    # ── undo / redo ─────────────────────────────────────────────────────────────

    def _commit_undo_state(self):
        """Push the previous committed state if the current state differs."""
        if self._restoring or self._state == self._committed_state:
            return
        self._undo_stack.append(self._committed_state)
        if len(self._undo_stack) > 50:
            self._undo_stack.pop(0)
        self._redo_stack.clear()
        self._committed_state = copy.deepcopy(self._state)
        self._update_undo_actions()

    def _reset_undo(self):
        """Clear history — called when a different project is loaded/created."""
        self._commit_timer.stop()
        self._undo_stack.clear()
        self._redo_stack.clear()
        self._committed_state = copy.deepcopy(self._state)
        self._update_undo_actions()

    def _undo(self):
        self._commit_timer.stop()
        self._commit_undo_state()   # flush any pending edit as one step first
        if not self._undo_stack:
            return
        self._redo_stack.append(copy.deepcopy(self._state))
        self._apply_state(self._undo_stack.pop())

    def _redo(self):
        if not self._redo_stack:
            return
        self._undo_stack.append(copy.deepcopy(self._state))
        self._apply_state(self._redo_stack.pop())

    def _apply_state(self, state: dict):
        """Replace the project state and rebuild the UI from it."""
        self._restoring = True
        self._state = copy.deepcopy(state)
        self._committed_state = copy.deepcopy(state)
        self._selected_key = None
        self._selected_region = None
        self._btn_add_region.setEnabled(False)
        self._rebuild_canvas_items()
        self._populate_tree()
        self._rebuild_cloud_panel()
        self._props_stack.setCurrentIndex(0)
        self._gen_sel_act.setEnabled(False)
        self._dirty = True
        self._update_title()
        self._restoring = False
        self._update_undo_actions()

    def _update_undo_actions(self):
        self._undo_act.setEnabled(bool(self._undo_stack))
        self._redo_act.setEnabled(bool(self._redo_stack))

    def _update_title(self):
        # App name, plus the open .toml's filename once a project is saved
        # somewhere (nothing to show for a brand-new, not-yet-saved project).
        # Still no full path or dirty marker -- those stay one click away via
        # Window > Project Information.
        if self._toml_path is not None:
            self.setWindowTitle(f"cloud2section — {self._toml_path.name}")
        else:
            self.setWindowTitle("cloud2section")

    def _write_current(self):
        """Write the project to the current `_toml_path` (assumed set)."""
        # Ensure project name is set so the FCMacro gets a proper filename
        proj = self._state.setdefault("project", _default_state()["project"])
        if not proj.get("name"):
            proj["name"] = self._toml_path.stem
        _write_toml(self._state, self._toml_path)
        self._dirty = False
        self._update_title()
        self._status.showMessage(f"Saved {self._toml_path.name}", 3000)
        # A first save unblocks the background queue (it needs a TOML folder).
        # Deferred so a save inside _run_generate can't spawn a batch that the
        # foreground run would immediately kill.
        QTimer.singleShot(0, self._bg_maybe_start)

    def _save(self):
        if self._toml_path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "Save project", _last_dir(), "TOML files (*.toml)"
            )
            if not path:
                return
            self._toml_path = _ensure_toml_suffix(path)
            _remember_dir(self._toml_path)
        self._write_current()

    def _save_as(self):
        """Save the project to a new location, keeping cloud links intact.

        Cloud paths are stored relative to the TOML folder, so they are resolved
        against the OLD location and re-stored relative to the NEW one — the
        clouds keep pointing at the same files after a Save As to another folder.
        """
        start = str(self._toml_path) if self._toml_path else _last_dir()
        path, _ = QFileDialog.getSaveFileName(
            self, "Save project as", start, "TOML files (*.toml)"
        )
        if not path:
            return
        abs_clouds = [self._resolve_cloud_path(c)
                      for c in self._state.get("clouds", [])]
        self._toml_path = _ensure_toml_suffix(path)
        _remember_dir(self._toml_path)
        for cloud, abs_p in zip(self._state.get("clouds", []), abs_clouds):
            cloud["path"] = self._store_cloud_path(abs_p)
        self._write_current()
        self._rebuild_cloud_panel()
        # The preview cache lives next to the old TOML's output_dir; the new
        # location doesn't have it yet, so re-render straight into the new spot.
        if self._state.get("clouds"):
            self._regenerate_preview()

    def _prompt_save_if_dirty(self) -> bool:
        """Offer to save pending edits. Returns False only if the user cancels."""
        if not self._dirty:
            return True
        r = QMessageBox.question(
            self, "Unsaved changes", "Save before opening?",
            QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
            QMessageBox.StandardButton.Cancel,
        )
        if r == QMessageBox.StandardButton.Save:
            self._save()
        elif r == QMessageBox.StandardButton.Cancel:
            return False
        return True

    def _open_project(self):
        if not self._prompt_save_if_dirty():
            return
        path, _ = QFileDialog.getOpenFileName(
            self, "Open project", _last_dir(), "TOML files (*.toml);;All files (*)"
        )
        if path:
            _remember_dir(Path(path))
            self._load_file(Path(path))

    def _reset_project_view(self, dirty: bool):
        """Rebuild the whole UI after `self._state` was replaced wholesale."""
        self._dirty = dirty
        self._selected_key = None
        self._canvas_items.clear()
        self._top_canvas.clear_items()
        self._side_canvas.clear_items()
        # The X-ray preview pixmap is a leftover from whatever project was
        # open before -- without this, a brand-new project (no clouds yet,
        # so nothing re-renders it) kept showing the previous project's
        # image indefinitely.
        self._top_canvas.clear_image()
        self._side_canvas.clear_image()
        self._props_stack.setCurrentIndex(0)
        self._gen_sel_act.setEnabled(False)
        self._populate_tree()
        self._rebuild_cloud_panel()
        self._update_title()
        self._reset_undo()

    def _load_file(self, path: Path):
        try:
            state = _load_state_from_toml(path)
        except Exception as e:
            QMessageBox.critical(self, "Error loading project", str(e))
            return
        self._bg_shutdown()
        self._toml_path = path
        self._state = state
        self._reset_project_view(dirty=False)

        # A TOML reordered outside the app self-heals here: rename cached
        # PNGs to the numbers the loaded order assigns (no re-render) before
        # the staleness check below, so those elements don't count as stale.
        self._renumber_metadata_only()

        # Queue a background render for any element whose PNG is missing or
        # out of date (name absent from sections.json / PNG file gone), so a
        # freshly opened project converges to fully-rendered without a manual
        # Process run. Elements already up to date enqueue nothing.
        for name in sorted(self._stale_export_names()):
            self._bg_enqueue(name)

        # Reopening a project: show the cached X-ray preview rather than
        # re-reading the (multi-GB) clouds. `_load_preview_cache` already
        # refuses a stale cache (cloud set/order changed since it was written —
        # see its docstring), so falling through to a fresh render below covers
        # both "never generated" and "out of date" without telling them apart.
        clouds = state.get("clouds", [])
        if not clouds:
            self._regen_act.setEnabled(False)
            self._align_act.setEnabled(False)
            return

        cloud_paths = self._cloud_paths()
        label = (cloud_paths[0].name if len(cloud_paths) == 1
                 else f"{len(cloud_paths)} clouds")
        missing = [p for p in cloud_paths if not p.exists()]
        if self._load_preview_cache():
            self._regen_act.setEnabled(True)
            self._align_act.setEnabled(True)
            self._status.showMessage(f"Loaded cached preview for {label}", 4000)
        elif not missing:
            # No usable cache (missing or stale) but every cloud file is present:
            # render it now instead of leaving a stale/blank preview on screen.
            self._regen_act.setEnabled(True)
            self._align_act.setEnabled(True)
            self._status.showMessage(f"No cached preview for {label} — rendering…")
            self._start_cloud_load(cloud_paths)
        else:
            self._regen_act.setEnabled(False)
            self._align_act.setEnabled(False)
            QMessageBox.warning(
                self, "Cloud not found",
                "These project clouds were not found:\n  "
                + "\n  ".join(str(p) for p in missing)
                + "\n\nRight-click a cloud in the Clouds panel and choose "
                  "Re-link… to locate them."
            )

    def _close_project(self):
        """Close the current project, prompting to save unsaved changes first."""
        if not self._prompt_save_if_dirty():
            return
        self._bg_shutdown()
        self._toml_path = None
        self._state = _default_state()
        self._point_count_cache.clear()
        self._regen_act.setEnabled(False)
        self._align_act.setEnabled(False)
        self._reset_project_view(dirty=False)
        self._status.showMessage("Project closed", 3000)

    def _new_project(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "New project", _last_dir(), "TOML files (*.toml)"
        )
        if not path:
            return
        self._bg_shutdown()
        self._toml_path = _ensure_toml_suffix(path)
        _remember_dir(self._toml_path)
        self._state = _default_state()
        self._state["project"]["name"] = self._toml_path.stem
        self._regen_act.setEnabled(False)
        self._align_act.setEnabled(False)
        self._reset_project_view(dirty=True)

    # ── drag-and-drop: a .toml opens the project, cloud files are added ─────────

    @staticmethod
    def _dropped_files(event) -> tuple[Optional[Path], list[Path]]:
        """(first local ``.toml``, all local cloud files) in a drag event."""
        toml: Optional[Path] = None
        clouds: list[Path] = []
        md = event.mimeData()
        if md.hasUrls():
            for url in md.urls():
                if not url.isLocalFile():
                    continue
                p = Path(url.toLocalFile())
                suffix = p.suffix.lower()
                if suffix == ".toml" and toml is None:
                    toml = p
                elif suffix in _CLOUD_SUFFIXES:
                    clouds.append(p)
        return toml, clouds

    def dragEnterEvent(self, event):
        toml, clouds = self._dropped_files(event)
        if toml is not None or clouds:
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        toml, clouds = self._dropped_files(event)
        if toml is not None:
            # A project file wins over any cloud files in the same drop:
            # opening it replaces the state the clouds would be added to.
            event.acceptProposedAction()
            if not self._prompt_save_if_dirty():
                return
            _remember_dir(toml)
            self._load_file(toml)
        elif clouds:
            event.acceptProposedAction()
            self._add_cloud_paths(clouds)
        else:
            event.ignore()

    def _is_rendering(self) -> bool:
        """True while a foreground generate/export or the background
        render queue has a subprocess actually running."""
        return ((self._proc is not None
                 and self._proc.state() != QProcess.ProcessState.NotRunning)
                or (self._export_proc is not None
                    and self._export_proc.state() != QProcess.ProcessState.NotRunning)
                or self._bg_running())

    def closeEvent(self, event):
        if self._is_rendering():
            r = QMessageBox.question(
                self, "Render in progress",
                "An image is still being generated. Quit anyway and interrupt it?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel,
            )
            if r != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
        if self._dirty:
            r = QMessageBox.question(
                self, "Unsaved changes", "Save before closing?",
                QMessageBox.StandardButton.Save | QMessageBox.StandardButton.Discard |
                QMessageBox.StandardButton.Cancel,
            )
            if r == QMessageBox.StandardButton.Save:
                self._save()
            elif r == QMessageBox.StandardButton.Cancel:
                event.ignore()
                return
        # The user already agreed above to interrupt a running render: stop
        # the foreground run/export too (whole process group, so --jobs 0's
        # forked workers don't keep rendering after the window is gone).
        # _bg_shutdown only covers the background queue.
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            self._cancel_generate()
        if (self._export_proc is not None
                and self._export_proc.state() != QProcess.ProcessState.NotRunning):
            self._cancel_export()
        self._bg_shutdown()
        # Remember the window size/position and sidebar layout for next launch.
        _settings().setValue("window_geometry", self.saveGeometry())
        _settings().setValue("h_split_state", self._h_split.saveState())
        _settings().setValue("side_split_state", self._side_split.saveState())
        event.accept()


# ── entry point ────────────────────────────────────────────────────────────────

def main():
    # Route file dialogs through xdg-desktop-portal → the modern GNOME (GTK4)
    # file chooser instead of Qt's own widget dialog.  Must be set before the
    # QApplication is created; respects an explicit user override.
    os.environ.setdefault("QT_QPA_PLATFORMTHEME", "xdgdesktopportal")
    # Qt's Wayland text-input plugin logs a harmless "Trying to disable ...
    # but ... is focused" line on nearly every focus change (a known Qt
    # bookkeeping quirk, not an app error) -- silence just that category so
    # real warnings stay visible in the terminal. An explicit user
    # QT_LOGGING_RULES still wins.
    os.environ.setdefault("QT_LOGGING_RULES", "qt.qpa.wayland.textinput=false")
    # Under Wayland, Qt's own default client-side decoration ("bradient") is
    # a plain flat titlebar with no drop shadow -- real user report: on
    # GNOME, next to other apps' shadowed windows, the main window was hard
    # to pick out on a similarly-coloured background. GNOME/Mutter doesn't
    # support server-side decoration, so Qt always draws its own here; the
    # "adwaita" decoration plugin (ships in both PyQt6's bundled Qt6 and the
    # system one) draws a native GNOME-style titlebar with a real shadow
    # instead. Harmless everywhere else: ignored outright on X11/other
    # platforms, and a no-op here if the plugin isn't present. Must be set
    # before the QApplication is created; respects an explicit user override.
    os.environ.setdefault("QT_WAYLAND_DECORATION", "adwaita")
    app = QApplication(sys.argv)
    app.setApplicationName("cloud2section")
    app.setOrganizationName("cloud2section")
    # Light/dark UI following GNOME/KDE's colour-scheme setting (live), or a
    # forced mode from Window > Appearance. Before MainWindow so it's built
    # in the right palette from the start.
    _set_theme_manager(ThemeManager(app, str(_settings().value("appearance", "auto"))))
    # Use "." as the decimal separator in all spin boxes (not the locale ",").
    QLocale.setDefault(QLocale.c())
    win = MainWindow()
    win.show()
    if len(sys.argv) > 1:
        p = Path(sys.argv[1])
        if p.exists() and p.suffix == ".toml":
            win._load_file(p)
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
