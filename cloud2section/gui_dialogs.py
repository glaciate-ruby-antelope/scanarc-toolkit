"""Log window and the About / Project info / Project settings dialogs.

Split out of gui.py (v0.65.0); gui.py re-exports these names.
"""

from __future__ import annotations

from datetime import datetime
from time import monotonic

from PyQt6.QtCore import QDate, Qt
from PyQt6.QtGui import QFont, QTextCursor
from PyQt6.QtWidgets import (
    QHBoxLayout,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .gui_common import _parse_lv95_coords, _parse_meters
from .gui_toml import _today_ddmmyyyy
from .project import (
    BUILTIN_TEMPLATE_SENTINEL,
    CELL_SIZE_OPTIONS_MM,
    OWNER_LABEL_OPTIONS,
    PAPER_SIZE_OPTIONS,
    PLAN_TYPES,
    SCALE_OPTIONS,
)

# ── Log window ────────────────────────────────────────────────────────────────

def _fmt_elapsed(seconds: float) -> str:
    """Seconds (a `time.monotonic()` delta) -> "45s" / "2m 14s" / "1h 03m"
    -- whole seconds only (this times CLI subprocesses, not anything
    sub-second)."""
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}h {m:02d}m"
    if m:
        return f"{m}m {s:02d}s"
    return f"{s}s"


class LogWindow(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Log")
        self.resize(640, 320)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        self._text = QTextEdit()
        self._text.setReadOnly(True)
        mono = QFont("Monospace"); mono.setStyleHint(QFont.StyleHint.TypeWriter); mono.setPointSize(9)
        self._text.setFont(mono)
        layout.addWidget(self._text)
        # activity key -> (wall-clock time for display, time.monotonic() for elapsed)
        self._starts: dict[str, tuple[datetime, float]] = {}

    def append(self, text: str):
        # Insert through a cursor bound to the DOCUMENT, not the widget's own
        # (`self._text.textCursor()`) -- QTextEdit stays read-only for typing
        # but a click still repositions its cursor for selection/copy, and
        # `QTextEdit.insertPlainText` inserts AT THAT CURSOR, not necessarily
        # the end. Clicking into the log to select/copy earlier output (a
        # completely normal thing to do while reading a live-updating log)
        # used to silently redirect every later append to that click point
        # instead of the end -- new output got spliced into the middle of
        # old, which reads exactly like a graphical glitch ("old lines stuck
        # at the bottom that won't go away") when the content itself just
        # became out of order. `self._text.setTextCursor(...)` would fix the
        # ordering but ALSO clear whatever the user just selected -- on every
        # chunk while a render streams, i.e. copy-from-the-log would stop
        # working during a render. A document-local QTextCursor inserts at
        # the end without touching the widget's visible cursor/selection.
        #
        # Autoscroll-to-bottom is decided from the scrollbar's position
        # BEFORE this insert (only follow if the view was already pinned to
        # the bottom of what was there -- a user scrolled up to read earlier
        # output shouldn't get yanked back down on every incoming chunk).
        sb = self._text.verticalScrollBar()
        at_bottom = sb.value() >= sb.maximum() - 4

        cursor = QTextCursor(self._text.document())
        cursor.movePosition(QTextCursor.MoveOperation.End)
        cursor.insertText(text)

        if at_bottom:
            # `sb.setValue(sb.maximum())` here would use a STALE maximum --
            # QAbstractScrollArea's range recalculation after an insert is
            # deferred, not synchronous, so immediately after insertText()
            # the scrollbar's own maximum() still reflects the position
            # BEFORE this text landed; pinning to it undershoots by one
            # append every time, and over many appends drifts arbitrarily
            # far from the true bottom (verified empirically -- reading
            # maximum() right after insertText() lags the real content size
            # by a full append). `ensureCursorVisible()` is Qt's own,
            # correctly-synchronous way to scroll to a position, but it
            # follows the WIDGET's cursor (wherever the user last clicked),
            # not this insert's document-local one -- so point it at the
            # true end via the widget's cursor, then restore whatever the
            # user had selected, all before yielding back to the event loop
            # (no repaint happens in between, so the user's selection is
            # never visibly disturbed).
            saved = self._text.textCursor()
            end_cursor = QTextCursor(self._text.document())
            end_cursor.movePosition(QTextCursor.MoveOperation.End)
            self._text.setTextCursor(end_cursor)
            self._text.ensureCursorVisible()
            self._text.setTextCursor(saved)

    def milestone_start(self, key: str, text: str):
        """Append a timestamped "started" line and remember when, under
        `key` (e.g. "generate"/"background"/"export") -- `milestone_end`
        with the same key reports how long that stretch took. Elapsed time
        is measured off `time.monotonic()`, not the wall clock used for the
        printed [HH:MM:SS] -- a render that happens to straddle an NTP step
        or a DST change must not report a duration that jumped (or, twice a
        year here, ran an hour "backwards")."""
        self._starts[key] = (datetime.now(), monotonic())
        self.append(f"\n[{self._starts[key][0]:%H:%M:%S}] {text}\n")

    def milestone_end(self, key: str, text: str):
        """Append a timestamped "finished" line, with the elapsed time since
        the matching `milestone_start(key, ...)` appended if there was one
        (there always should be, but a dropped/never-seen start is a log
        cosmetic, not worth guarding harder than a plain lookup)."""
        now_wall, now_mono = datetime.now(), monotonic()
        start = self._starts.pop(key, None)
        suffix = f" ({_fmt_elapsed(now_mono - start[1])})" if start is not None else ""
        self.append(f"\n[{now_wall:%H:%M:%S}] {text}{suffix}\n")


# ── About dialog ──────────────────────────────────────────────────────────────

class AboutDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("About cloud2section")
        self.setFixedSize(380, 280)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 16)
        layout.setSpacing(6)

        from cloud2section import __version__

        title = QLabel("cloud2section")
        f = title.font(); f.setPointSize(16); f.setBold(True); title.setFont(f)
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(title)

        ver = QLabel(f"Version {__version__}")
        ver.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(ver)

        layout.addSpacing(8)

        desc = QLabel(
            "X-ray orthographic section generator\n"
            "from LiDAR point clouds, for FreeCAD.\n\n"
            "Coordinate system: metres, Z-up."
        )
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(desc)

        lic = QLabel(
            "Free software, licensed under the\n"
            "GNU Affero General Public License v3.0 or later.\n"
            "Built on open-source libraries — see the list below."
        )
        lic.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(lic)

        layout.addStretch()

        row = QHBoxLayout()
        third_btn = QPushButton("Third-party licences…")
        third_btn.clicked.connect(self._show_third_party)
        row.addWidget(third_btn)
        row.addStretch()
        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        row.addWidget(close_btn)
        layout.addLayout(row)

    def _show_third_party(self):
        """The bundled THIRD_PARTY_LICENSES.md (generated from
        requirements.lock by tools/gen_licenses.py), rendered read-only."""
        from importlib import resources
        from PyQt6.QtWidgets import QTextBrowser
        try:
            text = (resources.files("cloud2section") / "resources"
                    / "THIRD_PARTY_LICENSES.md").read_text(encoding="utf-8")
        except OSError:
            text = "The third-party licence list is missing from this install."
        dlg = QDialog(self)
        dlg.setWindowTitle("Third-party licences")
        dlg.resize(760, 520)
        lay = QVBoxLayout(dlg)
        view = QTextBrowser()
        view.setOpenExternalLinks(True)
        view.setMarkdown(text)
        lay.addWidget(view)
        btn = QPushButton("Close")
        btn.clicked.connect(dlg.accept)
        lay.addWidget(btn, alignment=Qt.AlignmentFlag.AlignRight)
        dlg.exec()


# ── Project Information dialog ──────────────────────────────────────────────

class ProjectInfoDialog(QDialog):
    """Read-only summary of the current project: file name, file paths,
    render defaults, clouds and element counts. Non-modal (like the Log
    window) so it can stay open for reference while editing; call
    `refresh()` before showing to pick up the latest state.

    Title-block / print-template fields (v0.14.0) moved out to their own
    `ProjectSettingsDialog` (File > Project settings) in v0.14.1 -- this
    dialog is purely informational again."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Project Information")
        self.setMinimumSize(480, 340)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(8)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._fields: dict[str, QLineEdit] = {}
        for key, label in (
            ("name",        "File name:"),
            ("toml",        "Project file:"),
            ("output",      "Output folder:"),
            ("cell_size",   "Cell size:"),
            ("render_mode", "Render mode:"),
            ("counts",      "Elements:"),
        ):
            edit = QLineEdit()
            edit.setReadOnly(True)
            form.addRow(label, edit)
            self._fields[key] = edit
        layout.addLayout(form)

        layout.addWidget(QLabel("Clouds:"))
        self._clouds_view = QTextEdit()
        self._clouds_view.setReadOnly(True)
        layout.addWidget(self._clouds_view)

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.close)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)

    def refresh(self, state: dict, toml_path, output_dir):
        proj = state.get("project", {})
        self._fields["name"].setText(proj.get("name") or "(untitled)")
        self._fields["toml"].setText(str(toml_path) if toml_path else "(not saved yet)")
        self._fields["output"].setText(str(output_dir) if output_dir else "—")
        self._fields["cell_size"].setText(f"{proj.get('cell_size', 0.005) * 1000:.2f} mm")
        self._fields["render_mode"].setText(proj.get("render_mode", "xray"))
        n_facades  = len(state.get("facades", []))
        n_sections = len(state.get("sections", []))
        n_plans    = len(state.get("plans", []))
        self._fields["counts"].setText(
            f"{n_facades} facade(s), {n_sections} section(s), {n_plans} plan(s)"
        )
        for f in self._fields.values():
            f.setCursorPosition(0)   # show the start of a long path, not the end

        clouds = state.get("clouds", [])
        if clouds:
            text = "\n".join(f"{c.get('name', '?')}  —  {c.get('path', '?')}"
                             for c in clouds)
        else:
            text = "(none)"
        self._clouds_view.setPlainText(text)


# ── Project settings dialog (v0.14.1; renamed from "Title Block Info" and
# given a Settings tab in v0.34.0) ───────────────────────────────────────────

class ProjectSettingsDialog(QDialog):
    """Editable project-wide settings: title-block/print-template fields used
    by the generated TechDraw print pages (see "Print pages" in CLAUDE.md /
    freecad_macro.py) -- project title, building name, project/owner address,
    date, drawn-by, type of plan, the SVG template path -- plus (Settings
    tab, v0.34.0) the rendering-wide options that used to live in the Clouds
    panel: cell size, transparent-PNG generation, and CAD tiling. Non-modal,
    like the other reference dialogs; call `refresh()` before showing.

    Edits are staged in `self._pending` (a local copy of state["project"])
    and only written into the main window's state by the Save button;
    Cancel (or closing the dialog any other way -- X button, Escape) discards
    them. `refresh()` resets `_pending` from the current state every time the
    dialog is (re)opened, so a previous session's cancelled edits never leak
    into the next one."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Project Settings")
        self.setMinimumSize(420, 340)
        self.resize(560, 420)
        self._pending: dict = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 12)
        layout.setSpacing(8)

        # One tab per topic instead of four stacked group boxes -- the
        # stacked layout had grown taller than a comfortable dialog.
        tabs = QTabWidget()
        layout.addWidget(tabs)

        def _tab(title: str) -> QFormLayout:
            page = QWidget()
            form = QFormLayout(page)
            form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
            tabs.addTab(page, title)
            return form

        self._fields: dict[str, QLineEdit] = {}

        def _text_field(form: QFormLayout, key: str, label: str):
            edit = QLineEdit()
            if key == "project_code":
                edit.setMaxLength(3)
            edit.editingFinished.connect(lambda k=key, e=edit: self._on_field_changed(k, e))
            form.addRow(label, edit)
            self._fields[key] = edit

        # Project: the project's own identity + where it is.
        project_form = _tab("Project")
        for key, label in (
            ("project_code",   "Project code:"),
            ("project_title",  "Project title:"),
            ("building_name",  "Building name:"),
            ("project_street", "Project street:"),
            ("project_town",   "Project town:"),
        ):
            _text_field(project_form, key, label)
        # v0.64.0: the print page's Building field is per element now
        # (Parameters panel); this one only names the FreeCAD BIM Building.
        self._fields["building_name"].setToolTip(
            "Name stored on the FreeCAD BIM Building object (TOML: building_name).\n"
            "Not printed on layout pages -- the title block's Building field is\n"
            "set per facade/section/plan in the Parameters panel (\"Building:\").")

        # Owner: the client's name + address (may differ from the project's).
        owner_form = _tab("Owner")
        self._owner_label_combo = QComboBox()
        self._owner_label_combo.addItems(OWNER_LABEL_OPTIONS)
        self._owner_label_combo.setToolTip(
            "Title-block caption above the name/address below -- the party "
            "who ordered the plans isn't always the plot/building owner.")
        self._owner_label_combo.currentTextChanged.connect(self._on_owner_label_changed)
        owner_form.addRow("Caption:", self._owner_label_combo)
        for key, label in (
            ("owner_name",     "Owner name:"),
            ("owner_address1", "Owner address 1:"),
            ("owner_address2", "Owner address 2:"),
        ):
            _text_field(owner_form, key, label)

        # Site: georeference of the project origin (the Z=0 door threshold)
        # in CH1903+/LV95. Stored only -- feeds FreeCAD Site properties, IFC
        # georeferencing and the plan pages' north-sign rotation; never
        # printed as text on the title block. No validator on the line
        # edits: the commit handler parses pasted text itself
        # ("2'759'473.91, 1'190'848.12", "593.4m"), which a digits-only
        # validator would reject at the keystroke level.
        #
        # No "North" field here any more: incoming clouds are north-aligned
        # on import, so `north_deg` is fully derived from the main window's
        # "Align to Building Axes" drag handle (see MainWindow._apply_align)
        # instead of hand-typed -- see project.resolve_world_transform and
        # geometry.py's "Align to Building Axes handle" section for why
        # that alone is enough to keep the printed north arrow correct.
        site_form = _tab("Site")
        self._origin_edits: dict[str, QLineEdit] = {}
        for key, label in (
            ("origin_e",         "E (LV95):"),
            ("origin_n",         "N (LV95):"),
            ("origin_elevation", "Elevation (m ü. M.):"),
        ):
            edit = QLineEdit()
            edit.setPlaceholderText(
                "not set" if key != "origin_e" else "not set — paste \"E N alt\" here")
            edit.editingFinished.connect(
                lambda k=key, e=edit: self._on_origin_changed(k, e))
            site_form.addRow(label, edit)
            self._origin_edits[key] = edit

        # Drawing: everything about producing/tracking the print itself.
        drawing_form = _tab("Drawing")
        _text_field(drawing_form, "drawn_by", "Drawn by:")

        self._date_edit = QDateEdit()
        self._date_edit.setDisplayFormat("dd/MM/yyyy")
        self._date_edit.setCalendarPopup(True)
        self._date_edit.dateChanged.connect(self._on_date_changed)
        drawing_form.addRow("Date:", self._date_edit)

        self._plan_type_combo = QComboBox()
        self._plan_type_combo.addItems(PLAN_TYPES)
        self._plan_type_combo.currentTextChanged.connect(self._on_plan_type_changed)
        drawing_form.addRow("Type of plan:", self._plan_type_combo)

        self._scale_combo = QComboBox()
        self._scale_combo.addItems(SCALE_OPTIONS)
        self._scale_combo.currentTextChanged.connect(self._on_scale_changed)
        drawing_form.addRow("Scale:", self._scale_combo)

        self._paper_size_combo = QComboBox()
        self._paper_size_combo.addItems(PAPER_SIZE_OPTIONS)
        self._paper_size_combo.setToolTip(
            "Print-page paper size (bundled ScanArc title-block template, "
            "A3 or A1). Changing this and re-running the macro (or Process "
            "all / export macro) swaps every page's title block and page "
            "size -- no other setup needed."
        )
        self._paper_size_combo.currentTextChanged.connect(self._on_paper_size_changed)
        drawing_form.addRow("Paper size:", self._paper_size_combo)

        # Settings: project-wide rendering options (moved here from the
        # Clouds panel, v0.34.0, where they used to apply live/instantly --
        # here they're staged like every other field, taking effect on Save).
        settings_form = _tab("Settings")

        self._cell_size_combo = QComboBox()
        self._cell_size_combo.addItems([f"{mm} mm" for mm in CELL_SIZE_OPTIONS_MM])
        self._cell_size_combo.setToolTip(
            "Project-wide pixel size for every rendered image. Smaller = "
            "sharper but slower to render and heavier PNGs/FreeCAD documents; "
            "larger = coarser, faster, and lighter. Changing this marks every "
            "facade/section/plan for re-render -- run Process all, then "
            "re-export the macro to sync an already-open FreeCAD document."
        )
        self._cell_size_combo.currentTextChanged.connect(self._on_cell_size_changed)
        settings_form.addRow("Cell size:", self._cell_size_combo)

        self._transparent_bg_cb = QCheckBox("Generate transparent PNG")
        self._transparent_bg_cb.setToolTip(
            "Render every PNG with a real alpha channel instead of an "
            "opaque background. Combines with \"Generate PNG for dark "
            "background\" below to pick the ink colour. FreeCAD's Shape "
            "Appearance can also re-tint a transparent render's ink live "
            "(see the bundled ScanArcLightDark macro). Changing this marks "
            "every facade/section/plan for re-render."
        )
        self._transparent_bg_cb.toggled.connect(self._on_transparent_bg_changed)
        settings_form.addRow(self._transparent_bg_cb)

        self._dark_bg_cb = QCheckBox("Generate PNG for dark background")
        self._dark_bg_cb.setToolTip(
            "Checked (default): light/white ink on a dark background (or, "
            "with transparency on, light ink with density as alpha) -- "
            "matches FreeCAD's dark viewport, and the only ink polarity the "
            "bundled ScanArcLightDark macro's live GPU re-tint can reliably "
            "brighten back to (it can only darken a texture, never "
            "brighten one). Unchecked: dark/black ink on a light background "
            "(or dark ink with transparency on) -- for a light-background "
            "CAD target with no live re-tint of its own (e.g. Vectorworks), "
            "or a light FreeCAD theme. Changing this marks every "
            "facade/section/plan for re-render."
        )
        self._dark_bg_cb.toggled.connect(self._on_dark_bg_changed)
        settings_form.addRow(self._dark_bg_cb)

        self._tile_big_png_cb = QCheckBox("Create tiles for PNG")
        self._tile_big_png_cb.setToolTip(
            "Unchecked (default): an image too large for most CAD software "
            "to display is downsampled (lossy) into one smaller image. "
            "Checked: it's split into several lossless 5x5 m tiles instead "
            "-- full resolution (confirmed working in FreeCAD, QCAD and "
            "LibreCAD), at the cost of more objects that are somewhat "
            "slower to drag around in the CAD viewport. Takes effect at the "
            "next export (DXF/IFC/macro) -- no re-render needed."
        )
        self._tile_big_png_cb.toggled.connect(self._on_tile_big_png_changed)
        settings_form.addRow(self._tile_big_png_cb)

        btn_box = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        btn_box.accepted.connect(self._on_save)
        btn_box.rejected.connect(self._on_cancel)
        layout.addWidget(btn_box)

    def _on_field_changed(self, key: str, edit: QLineEdit):
        value = edit.text().strip()
        if key == "project_code":
            value = value.upper()[:3]
            edit.setText(value)
        self._pending[key] = value

    @staticmethod
    def _fmt_origin(v) -> str:
        # Plain decimal, trimmed -- "%g" would show a 7-digit LV95
        # coordinate in scientific notation.
        return "" if v is None else f"{v:.3f}".rstrip("0").rstrip(".")

    def _show_origin(self, key: str):
        edit = self._origin_edits[key]
        edit.setText(self._fmt_origin(self._pending.get(key)))
        edit.setCursorPosition(0)

    def _on_origin_changed(self, key: str, edit: QLineEdit):
        text = edit.text().strip()
        if not text:
            self._pending[key] = None
            return
        e, n, alt = _parse_lv95_coords(text)
        if key == "origin_elevation":
            # A full "E N [altitude]" paste fills every field it carries;
            # anything less (a plain number, possibly with a unit suffix)
            # stays elevation-only.
            if e is None or n is None:
                self._pending[key] = _parse_meters(text)
                self._show_origin(key)
                return
        elif key == "origin_n" and n is None and alt is None:
            # A single number stays in the field it was typed into.
            e, n = None, e
        if e is None and n is None and alt is None:
            self._pending[key] = None       # unparseable -> unset, as before
            self._show_origin(key)
            return
        if e is not None:
            self._pending["origin_e"] = e
            self._show_origin("origin_e")
        if n is not None:
            self._pending["origin_n"] = n
            self._show_origin("origin_n")
        if alt is not None:
            self._pending["origin_elevation"] = alt
            self._show_origin("origin_elevation")
        if key == "origin_elevation" and alt is None:
            self._show_origin(key)          # paste had E/N but no altitude

    def _on_date_changed(self, date: QDate):
        self._pending["drawn_date"] = date.toString("dd/MM/yyyy")

    def _on_plan_type_changed(self, text: str):
        self._pending["plan_type"] = text

    def _on_owner_label_changed(self, text: str):
        self._pending["owner_label"] = text

    def _on_scale_changed(self, text: str):
        self._pending["scale"] = text

    def _on_paper_size_changed(self, text: str):
        self._pending["paper_size"] = text

    def _on_cell_size_changed(self, text: str):
        try:
            mm = float(text.replace("mm", "").strip())
        except ValueError:
            return
        self._pending["cell_size"] = mm / 1000.0

    def _on_transparent_bg_changed(self, checked: bool):
        self._pending["transparent_background"] = checked

    def _on_dark_bg_changed(self, checked: bool):
        self._pending["dark_background"] = checked

    def _on_tile_big_png_changed(self, checked: bool):
        self._pending["tile_big_png"] = checked

    def _on_save(self):
        main = self.parent()
        if main is not None:
            proj = main._state.setdefault("project", {})
            # Cell size / transparent background / dark background change
            # what a render's pixels actually are -- every already-rendered
            # image needs redoing when any of them changes (same treatment
            # the old live Clouds-panel controls gave them). tile_big_png
            # only affects how an export references/tiles an already-
            # rendered PNG, so it needs no re-render, just the ordinary
            # _mark_dirty() below.
            old_cell = float(proj.get("cell_size", 0.005))
            old_transparent = bool(proj.get("transparent_background", False))
            old_dark = bool(proj.get("dark_background", old_transparent))
            old_origin = main._origin_key()
            # Removing the Template SVG picker (built-in template only, see
            # PAPER_SIZE_OPTIONS) took away this dialog's only control for
            # turning print pages on for a project that doesn't already have
            # page_template set (e.g. one from CLI `init`, or predating this
            # feature). Enable it here instead -- but ONLY the first time
            # (page_template was falsy before this save), not on every save:
            # page_template's presence is also what switches every rendered
            # PNG's filename from plain ("EG.png") to numbered ("100
            # EG.png") -- see cli.py's compute_drawing_numbers gating -- so
            # silently flipping it on every unrelated save (changing the
            # date, say) would unexpectedly rename every PNG on the next
            # render. Per-element `include_layout` still gates whether any
            # given element actually gets a page either way.
            if not proj.get("page_template"):
                self._pending["page_template"] = BUILTIN_TEMPLATE_SENTINEL
                main._status.showMessage(
                    "Print pages enabled (built-in template) -- "
                    "rendered PNGs will be renamed with drawing numbers "
                    "on the next render.", 6000)
            proj.update(self._pending)
            main._mark_dirty()
            new_cell = float(proj.get("cell_size", 0.005))
            new_transparent = bool(proj.get("transparent_background", False))
            new_dark = bool(proj.get("dark_background", new_transparent))
            new_origin = main._origin_key()
            origin_changed = new_origin != old_origin
            if (abs(new_cell - old_cell) > 1e-9
                    or new_transparent != old_transparent
                    or new_dark != old_dark
                    or origin_changed):
                for name in main._element_names():
                    main._bg_enqueue(name)
            if origin_changed:
                # The local origin/rotation IS the coordinate frame every
                # facade/section/plan pick is expressed in (see
                # project.resolve_world_transform) -- changing it doesn't
                # move those stored points, so they're now stale. Warn
                # rather than silently re-mapping them (see CLAUDE.md
                # decision: warn-only, re-pick by hand).
                if main._element_names():
                    main._status.showMessage(
                        "Local origin/orientation changed -- existing facade/"
                        "section/plan picks may no longer be in the right "
                        "place. Re-pick as needed.", 8000)
                # _load_preview_cache's own origin-staleness check (see
                # _origin_key) would refuse the now-stale on-disk cache
                # anyway; render fresh right away instead of leaving a wrong
                # preview on screen until the next reload. The fresh render
                # overwrites the on-disk cache too, via _save_preview_cache.
                # Skip silently (no modal) if a cloud file is missing --
                # this fires from a Save click, not an explicit "load the
                # cloud" action, so it must never pop _ensure_clouds_present's
                # blocking dialog; the next explicit "Regenerate Preview"
                # still offers to re-link as usual.
                if main._state.get("clouds") and not main._missing_clouds():
                    main._start_cloud_load(main._cloud_paths())
        self.accept()

    def _on_cancel(self):
        # Pending edits are simply dropped -- refresh() rebuilds _pending from
        # the (untouched) main state next time the dialog is opened.
        self.reject()

    def refresh(self, state: dict):
        proj = state.get("project", {})
        self._pending = dict(proj)
        for key, edit in self._fields.items():
            edit.setText(proj.get(key, ""))
            edit.setCursorPosition(0)

        for key, edit in self._origin_edits.items():
            edit.setText(self._fmt_origin(proj.get(key)))
            edit.setCursorPosition(0)
        # north_deg has no widget in this dialog any more (see the Site tab
        # comment above) -- it rides along in self._pending via the
        # dict(proj) copy above, untouched here, and is only ever changed by
        # MainWindow._apply_align's "Align to Building Axes" drag handle.

        date_str = proj.get("drawn_date") or _today_ddmmyyyy()
        date = QDate.fromString(date_str, "dd/MM/yyyy")
        self._date_edit.blockSignals(True)
        self._date_edit.setDate(date if date.isValid() else QDate.currentDate())
        self._date_edit.blockSignals(False)
        self._pending["drawn_date"] = self._date_edit.date().toString("dd/MM/yyyy")

        self._plan_type_combo.blockSignals(True)
        plan_type = proj.get("plan_type") or PLAN_TYPES[0]
        idx = self._plan_type_combo.findText(plan_type)
        self._plan_type_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._plan_type_combo.blockSignals(False)
        self._pending["plan_type"] = self._plan_type_combo.currentText()

        self._owner_label_combo.blockSignals(True)
        owner_label = proj.get("owner_label") or OWNER_LABEL_OPTIONS[0]
        idx = self._owner_label_combo.findText(owner_label)
        self._owner_label_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._owner_label_combo.blockSignals(False)
        self._pending["owner_label"] = self._owner_label_combo.currentText()

        self._scale_combo.blockSignals(True)
        scale = proj.get("scale") or SCALE_OPTIONS[0]
        idx = self._scale_combo.findText(scale)
        self._scale_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._scale_combo.blockSignals(False)
        self._pending["scale"] = self._scale_combo.currentText()

        self._paper_size_combo.blockSignals(True)
        paper_size = proj.get("paper_size") or PAPER_SIZE_OPTIONS[0]
        idx = self._paper_size_combo.findText(paper_size)
        self._paper_size_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._paper_size_combo.blockSignals(False)
        self._pending["paper_size"] = self._paper_size_combo.currentText()

        # Cell size: display only the CLOSEST preset (see CELL_SIZE_OPTIONS_MM)
        # -- deliberately NOT written back into _pending, unlike every combo
        # above, so a hand-edited/legacy non-preset value is never silently
        # rewritten to the nearest preset merely by opening this dialog;
        # _pending already carries the exact original from `dict(proj)`
        # above, and only actually changes via _on_cell_size_changed if the
        # user interacts with the combo.
        cur_mm = float(proj.get("cell_size", 0.005)) * 1000.0
        closest = min(CELL_SIZE_OPTIONS_MM, key=lambda mm: abs(mm - cur_mm))
        self._cell_size_combo.blockSignals(True)
        idx = self._cell_size_combo.findText(f"{closest} mm")
        self._cell_size_combo.setCurrentIndex(idx if idx >= 0 else 0)
        self._cell_size_combo.blockSignals(False)

        self._transparent_bg_cb.blockSignals(True)
        self._transparent_bg_cb.setChecked(bool(proj.get("transparent_background", False)))
        self._transparent_bg_cb.blockSignals(False)
        self._pending["transparent_background"] = self._transparent_bg_cb.isChecked()

        self._dark_bg_cb.blockSignals(True)
        self._dark_bg_cb.setChecked(bool(proj.get(
            "dark_background", self._transparent_bg_cb.isChecked())))
        self._dark_bg_cb.blockSignals(False)
        self._pending["dark_background"] = self._dark_bg_cb.isChecked()

        self._tile_big_png_cb.blockSignals(True)
        self._tile_big_png_cb.setChecked(bool(proj.get("tile_big_png", False)))
        self._tile_big_png_cb.blockSignals(False)
        self._pending["tile_big_png"] = self._tile_big_png_cb.isChecked()
