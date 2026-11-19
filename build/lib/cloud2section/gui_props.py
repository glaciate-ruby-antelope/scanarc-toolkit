"""Parameters-panel forms for facades, sections, plans and plan regions.

Split out of gui.py (v0.65.0); gui.py re-exports these names.
"""

from __future__ import annotations


from PyQt6.QtCore import Qt, pyqtSignal
from PyQt6.QtWidgets import (
    QCheckBox,
    QDoubleSpinBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from .gui_widgets import (
    _OptSpin,
    _OptSpinInt,
    _RENDER_MODES,
    _ReqCombo,
    _SPIN_DECIMALS,
    _std_field,
)
from .projection import _DEFAULT_SURFACE_POINT_SIZE

# ── Properties widgets (no Delete button — handled by toolbar "-") ─────────────

class _PropsBase(QWidget):
    """Shared base: fixed-width left-aligned labels so every field column starts
    at the same x and (with expanding fields) ends at the same x — fields match
    visually across both the main form and the Overrides group.

    The fixed width itself is finalized *across* all props widgets (facade,
    section, plan), not per instance -- see `_finalize_labels_shared` -- so
    input fields start at the same x whichever page is showing, not just
    within one page's own two forms.
    """
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._row_labels: list[QLabel] = []

    # Emitted when the user finishes editing the Name field (Enter / focus
    # out) -- MainWindow checks it for a duplicate then, not per keystroke.
    name_committed = pyqtSignal()
    # Building is print-page annotation only: its own signal (not `changed`)
    # so MainWindow can store it without enqueuing a re-render.
    building_changed = pyqtSignal()

    def _mk_label(self, text: str) -> QLabel:
        lbl = QLabel(text)
        lbl.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self._row_labels.append(lbl)
        return lbl

    def _add_building_name_rows(self, form: QFormLayout):
        """Building + Name rows (Building above Name, matching the title
        block) plus the hidden inline duplicate-name warning under Name."""
        self.building_edit = _std_field(QLineEdit())
        self.building_edit.setPlaceholderText("(blank on print page)")
        self.building_edit.setToolTip(
            "Printed in the title block's \"Building\" field on this element's\n"
            "layout page (TOML: building). Leave empty to print nothing there.\n"
            "Two elements may share a name (e.g. \"North\") if their "
            "buildings differ.")
        form.addRow(self._mk_label("Building:"), self.building_edit)
        self.name_edit = _std_field(QLineEdit())
        form.addRow(self._mk_label("Name:"), self.name_edit)
        self.name_warn = QLabel()
        self.name_warn.setWordWrap(True)
        self.name_warn.setStyleSheet("color: #d32f2f;")
        self.name_warn.hide()
        form.addRow(self.name_warn)
        self.building_edit.textChanged.connect(self.building_changed)
        self.name_edit.textChanged.connect(self.changed)
        self.name_edit.editingFinished.connect(self.name_committed)

    def _load_building_name(self, d: dict):
        for w, key in ((self.name_edit, "name"), (self.building_edit, "building")):
            w.blockSignals(True)
            w.setText(d.get(key, "") or "")
            w.blockSignals(False)

    def set_name_conflict(self, others: "list[str]"):
        """Show/hide the inline duplicate warning; `others` = descriptions of
        the elements this name collides with (empty = no conflict)."""
        if others:
            self.name_warn.setText(
                "⚠ Name already used by " + ", ".join(others)
                + " — only one of them will be rendered/imported. "
                "Rename it, or give each its own Building.")
            self.name_warn.show()
        else:
            self.name_warn.hide()


def _finalize_labels_shared(widgets: "list[_PropsBase]"):
    """Fix every label in every given props widget to one shared column width
    (the widest label text across all of them), so switching between the
    facade/section/plan pages never shifts where the input fields start."""
    fm = widgets[0].fontMetrics()
    labels = [l for w in widgets for l in w._row_labels]
    width = max((fm.horizontalAdvance(l.text()) for l in labels), default=0) + 8
    for l in labels:
        l.setFixedWidth(width)


def _make_form() -> QFormLayout:
    f = QFormLayout()
    f.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
    f.setRowWrapPolicy(QFormLayout.RowWrapPolicy.DontWrapRows)
    return f


def _render_from_rows(state: dict) -> list[tuple[str, str, list[str]]]:
    """(row_key, label, member_cloud_names) for the 'Render from' panel --
    one row per project cloud, in state['clouds'] order. member_cloud_names
    is always a single-element list; the list shape is kept so
    _CloudRenderRow's row/member model doesn't need to change."""
    return [(c.get("name", ""), c.get("name", ""), [c.get("name", "")])
            for c in state.get("clouds", [])]


class _CloudRenderRow(QGroupBox):
    """'Render from' group: one [checkbox, point-size] row per project
    cloud (see _render_from_rows).

    All checked = render from every cloud (stored as None). Unchecking a row
    excludes every cloud it represents from this render (e.g. disable LiDAR
    on the roof plan) and disables (greys) its point-size field, since an
    override is moot for a cloud that isn't rendered here at all — but does
    NOT clear a stored value, so re-checking restores it. Never lets the
    user uncheck the last remaining box.

    The point-size field is the per-cloud splat-size override (TOML:
    cloud_point_sizes): a plain spin box, labelled "Point size" so it reads
    correctly in isolation, defaulting to `_DEFAULT_SURFACE_POINT_SIZE`
    (2 px, the render default as of v0.16.0); any value other than that
    default is stored as an override -- including 1, which now means
    "smaller than default" rather than "no override". Point size only
    affects surface renders (it's the splat footprint), so the owning props
    widget hides the size column via `set_sizes_visible` while render mode
    is xray.

    Each row is two lines stacked (checkbox + point-size control on top,
    the cloud's name wrapped on its own line below) rather than one long
    line -- a long cloud name used to widen the checkbox label and shove
    the point-size spin box off the right edge of the panel, behind a
    horizontal scrollbar (real user report). Keeping the checkbox/size row
    short and fixed means the point-size control stays visible and
    left-aligned no matter how long the name is, the same way the "Points"
    column in the "Clouds" panel above never gets pushed out by a long
    name. The checkbox itself carries no text; the name label below it is
    the only place the name is shown. With a single row (one lone cloud)
    the checkbox stays visible and its name label still shows (real user
    report: it used to disappear, leaving a bare unlabelled spin box) but
    the checkbox is disabled, since there's no real render-from choice to
    make with only one cloud; the whole group box disappears when neither
    column has anything to show.
    """
    def __init__(self, on_changed, parent=None):
        super().__init__("Render from", parent)
        self._on_changed = on_changed
        self._lay = QVBoxLayout(self)
        self._lay.setContentsMargins(6, 4, 6, 4)
        self._lay.setSpacing(2)
        self._rows: dict[str, tuple[QCheckBox, QSpinBox, QLabel, QLabel, list[str]]] = {}
        self._single = False
        self._sizes_visible = True

    def set_clouds(self, rows: list[tuple[str, str, list[str]]]):
        """Rebuild the row set from (row_key, label, member_names) tuples --
        see _render_from_rows. All checked, size defaulted to
        _DEFAULT_SURFACE_POINT_SIZE."""
        for cb, spin, size_label, name_label, _members in self._rows.values():
            cb.setParent(None); cb.deleteLater()
            size_label.setParent(None); size_label.deleteLater()
            spin.setParent(None); spin.deleteLater()
            name_label.setParent(None); name_label.deleteLater()
        self._rows.clear()
        self._single = len(rows) <= 1
        for key, label, members in rows:
            row = QWidget()
            vl = QVBoxLayout(row)
            vl.setContentsMargins(0, 0, 0, 0)
            vl.setSpacing(0)

            top = QWidget()
            hl = QHBoxLayout(top)
            hl.setContentsMargins(0, 0, 0, 0)
            hl.setSpacing(4)
            cb = QCheckBox()
            cb.setChecked(True)
            cb.setToolTip(label)
            cb.toggled.connect(self._on_toggle)
            size_label = QLabel("Point size:")
            spin = QSpinBox()
            spin.setRange(1, 9999)
            spin.setSuffix(" px")
            spin.setValue(_DEFAULT_SURFACE_POINT_SIZE)
            spin.setFixedWidth(120)
            tip = (
                "Point size for this cloud in surface renders.\n"
                f"{_DEFAULT_SURFACE_POINT_SIZE} px is the default; raise it if this\n"
                "cloud renders too sparse / see-through here, or lower it (down to\n"
                "1 px, true native size) for a finer footprint "
                "(TOML: cloud_point_sizes)."
            )
            if len(members) > 1:
                tip += f"\nApplies to all {len(members)} scans in this group at once."
            size_label.setToolTip(tip)
            spin.setToolTip(tip)
            cb.toggled.connect(spin.setEnabled)
            spin.valueChanged.connect(lambda _v: self._on_changed())
            hl.addWidget(cb)
            hl.addWidget(size_label)
            hl.addWidget(spin)
            hl.addStretch(1)
            vl.addWidget(top)

            name_label = QLabel(label)
            name_label.setWordWrap(True)
            name_label.setContentsMargins(20, 0, 0, 3)
            cb.toggled.connect(name_label.setEnabled)
            vl.addWidget(name_label)

            self._lay.addWidget(row)
            self._rows[key] = (cb, spin, size_label, name_label, members)
        self._apply_visibility()

    def set_sizes_visible(self, visible: bool):
        """Show/hide the point-size column (hidden for xray render mode)."""
        self._sizes_visible = visible
        self._apply_visibility()

    def _apply_visibility(self):
        for cb, spin, size_label, _name_label, _members in self._rows.values():
            cb.setVisible(True)
            # No real render-from choice to make with only one cloud -- but
            # keep the checkbox visible (rather than hidden, the old
            # behaviour) so the cloud's name still shows instead of leaving
            # a bare, unlabelled point-size field (real user report).
            cb.setEnabled(not self._single)
            spin.setVisible(self._sizes_visible)
            size_label.setVisible(self._sizes_visible)
        self.setVisible(bool(self._rows)
                        and (self._sizes_visible or not self._single))

    def _on_toggle(self, _checked: bool):
        # Never allow zero checked — re-check the box the user just cleared.
        if self._rows and not any(cb.isChecked() for cb, _, _, _, _ in self._rows.values()):
            s = self.sender()
            if isinstance(s, QCheckBox):
                s.blockSignals(True); s.setChecked(True); s.blockSignals(False)
            return
        self._on_changed()

    def load(self, sel, sizes: dict | None = None):
        sizes = sizes or {}
        for cb, spin, _size_label, name_label, members in self._rows.values():
            checked = sel is None or all(m in sel for m in members)
            cb.blockSignals(True)
            cb.setChecked(checked)
            cb.blockSignals(False)
            spin.blockSignals(True)
            spin.setValue(sizes.get(members[0], _DEFAULT_SURFACE_POINT_SIZE))
            spin.blockSignals(False)
            spin.setEnabled(checked)
            name_label.setEnabled(checked)

    def get_optional(self):
        all_members = [m for _, _, _, _, members in self._rows.values() for m in members]
        checked_members = [m for cb, _, _, _, members in self._rows.values()
                            if cb.isChecked() for m in members]
        if not self._rows or len(checked_members) == len(all_members):
            return None          # all (or none defined) → omit = all clouds
        return checked_members

    def get_point_sizes(self):
        # _DEFAULT_SURFACE_POINT_SIZE is the render-time default; only a
        # value that actually differs from it is a real override worth
        # storing -- applied to every member of the row (all of a group's
        # scans at once, or the single cloud for an ungrouped row).
        out: dict[str, int] = {}
        for _, spin, _size_label, _name_label, members in self._rows.values():
            if spin.value() != _DEFAULT_SURFACE_POINT_SIZE:
                for m in members:
                    out[m] = spin.value()
        return out or None


class FacadePropsWidget(_PropsBase):
    def __init__(self, sec_type: str, parent=None):
        super().__init__(parent)
        self._sec_type = sec_type
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(4, 4, 4, 4)

        form = _make_form()
        self._add_building_name_rows(form)

        for attr, prefix in (("p1_x","X"), ("p1_y","Y"), ("p2_x","X"), ("p2_y","Y")):
            w = QDoubleSpinBox(); w.setRange(-99999, 99999)
            w.setDecimals(_SPIN_DECIMALS); w.setPrefix(f"{prefix} "); _std_field(w)
            setattr(self, attr, w)

        p1_row = QWidget(); hl = QHBoxLayout(p1_row); hl.setContentsMargins(0,0,0,0); hl.setSpacing(4)
        hl.addWidget(self.p1_x); hl.addWidget(self.p1_y)
        p1_row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        p2_row = QWidget(); hl2 = QHBoxLayout(p2_row); hl2.setContentsMargins(0,0,0,0); hl2.setSpacing(4)
        hl2.addWidget(self.p2_x); hl2.addWidget(self.p2_y)
        p2_row.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        form.addRow(self._mk_label("P1:"), p1_row)
        form.addRow(self._mk_label("P2:"), p2_row)

        grp = QGroupBox()
        gf = _make_form(); grp.setLayout(gf)
        self.w_front_spin = _std_field(_OptSpin("m"))
        self.w_back_spin  = _std_field(_OptSpin("m"))
        self.render_combo = _std_field(_ReqCombo(_RENDER_MODES))
        # minimum=0 so 0 is itself a real, enterable value (disables the cut
        # overlay) rather than being the blank sentinel -- see cli._process_vertical.
        self.cutsize_spin = _std_field(_OptSpinInt("px", minimum=0))

        # "Depth in front"/"Depth behind" match the direction triangle: front is
        # the -w side the triangle points into (the cut), behind is the +w side,
        # toward the scanner/camera, behind the viewer (see canvas.py._corners_scene
        # and cli._vertical_bounds).
        self.w_front_spin.setToolTip(
            "Depth rendered in the direction of the cut -- the side the\n"
            "direction triangle points into (TOML: w_front).\n"
            "Section default 2 m.")
        self.w_back_spin.setToolTip(
            "Depth rendered BEHIND the viewer, toward the scanner/camera --\n"
            "the opposite side from the direction triangle (TOML: w_back).\n"
            "Blank = 0 m.")
        self.render_combo.setToolTip(
            "xray = greyscale depth accumulation; "
            "surface = outermost RGB surface (TOML: render_mode).")
        self.cutsize_spin.setToolTip(
            "Point size of the bold black cut line — pixel width of each point\n"
            "that intersects the cutting plane (TOML: cut_point_size).\n"
            "Blank = default 1. Set to 0 to disable the cut-line overlay.")

        self.include_layout_cb = QCheckBox()
        self.include_layout_cb.setToolTip(
            "Give this element its own numbered TechDraw print page\n"
            "(TOML: include_layout). On for newly drawn elements;\n"
            "untick the ones that need no printed layout.")

        if sec_type == "section":
            self.w_front_spin.set_default_hint("2.00 m", value=2.0)
            self.w_back_spin.set_default_hint("0.00 m", value=0.0)
        self.cutsize_spin.set_default_hint("1 px", value=1)

        # Facades render with the default depth slab (1 m front / full depth
        # behind) — only sections expose the front/behind depth controls and the
        # cut-line point size. Surface-render point size lives per cloud in the
        # "Render from" rows below (default _DEFAULT_SURFACE_POINT_SIZE).
        if sec_type == "section":
            gf.addRow(self._mk_label("Depth in front:"), self.w_front_spin)
            gf.addRow(self._mk_label("Depth behind:"),   self.w_back_spin)
        gf.addRow(self._mk_label("Render mode:"), self.render_combo)
        if sec_type == "section":
            gf.addRow(self._mk_label("Point size cut:"), self.cutsize_spin)
        gf.addRow(self._mk_label("Include layout:"), self.include_layout_cb)
        # Label column width is finalized once, across all props widgets --
        # see _finalize_labels_shared, called from MainWindow._build_ui.

        self.cloud_row = _CloudRenderRow(self.changed.emit)

        layout.addLayout(form)
        layout.addWidget(grp)
        layout.addWidget(self.cloud_row)

        for w in (self.p1_x, self.p1_y, self.p2_x, self.p2_y,
                  self.w_front_spin, self.w_back_spin, self.cutsize_spin):
            w.valueChanged.connect(self.changed)
        self.render_combo.currentIndexChanged.connect(self.changed)
        self.include_layout_cb.stateChanged.connect(self.changed)
        # Point size is a surface-render concept (splat footprint); hide the
        # per-cloud size column while this element renders in xray mode.
        self.render_combo.currentTextChanged.connect(self._sync_sizes_visible)
        self._sync_sizes_visible()

    def _sync_sizes_visible(self, _text: str = ""):
        self.cloud_row.set_sizes_visible(self.render_combo.currentText() == "surface")

    def set_clouds(self, rows: list[tuple[str, str, list[str]]]):
        self.cloud_row.set_clouds(rows)
        self._sync_sizes_visible()

    def load(self, d: dict, render_default: str = "xray"):
        self._load_building_name(d)
        p1 = d.get("p1", [0.0, 0.0]); p2 = d.get("p2", [0.0, 0.0])
        self.p1_x.setValue(p1[0]); self.p1_y.setValue(p1[1])
        self.p2_x.setValue(p2[0]); self.p2_y.setValue(p2[1])
        self.w_front_spin.set_value_or_blank(d.get("w_front"))
        # Legacy slab_depth migrates into w_back (same back-of-plane depth).
        w_back = d.get("w_back")
        if w_back is None:
            w_back = d.get("slab_depth")
        self.w_back_spin.set_value_or_blank(w_back)
        self.render_combo.set_value(d.get("render_mode"), render_default)
        self.cutsize_spin.set_value_or_blank(d.get("cut_point_size"))
        self.include_layout_cb.setChecked(bool(d.get("include_layout", False)))
        self.cloud_row.load(d.get("clouds"), d.get("cloud_point_sizes"))

    def get_state(self) -> dict:
        return {
            "name":           self.name_edit.text(),
            "building":       self.building_edit.text().strip(),
            "p1":             [self.p1_x.value(), self.p1_y.value()],
            "p2":             [self.p2_x.value(), self.p2_y.value()],
            "w_front":        self.w_front_spin.get_optional(),
            "w_back":         self.w_back_spin.get_optional(),
            # Cut-line point size (sections only; blank for facades → None).
            "cut_point_size": self.cutsize_spin.get_optional(),
            # Removed from the UI; cleared so the project defaults apply. Legacy
            # slab_depth is migrated into w_back on load (see load()). The
            # uniform point_size scalar is no longer user-editable -- every
            # cloud renders at the default splat size unless nudged per cloud via
            # cloud_point_sizes below -- so point_size is always cleared here;
            # an existing TOML with an explicit non-default value is untouched
            # by the loader and still honoured by the CLI.
            "slab_depth":     None,
            "cell_size":      None,
            "n_voxel_layers": None,
            "render_mode":    self.render_combo.currentText(),
            "point_size":     None,
            "clouds":         self.cloud_row.get_optional(),
            "cloud_point_sizes": self.cloud_row.get_point_sizes(),
            "include_layout": self.include_layout_cb.isChecked(),
        }


class PlanPropsWidget(_PropsBase):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(4, 4, 4, 4)

        form = _make_form()
        self._add_building_name_rows(form)
        self.z_bottom = _std_field(QDoubleSpinBox())
        self.z_bottom.setRange(-999, 999); self.z_bottom.setDecimals(_SPIN_DECIMALS); self.z_bottom.setSuffix(" m")
        self.z_bottom.setToolTip("Floor elevation of the plan slice in metres (TOML: z_bottom).")
        self.z_top    = _std_field(QDoubleSpinBox())
        self.z_top.setRange(-999, 999);    self.z_top.setDecimals(_SPIN_DECIMALS);    self.z_top.setSuffix(" m")
        self.z_top.setToolTip("Ceiling elevation of the plan slice in metres (TOML: z_top).")
        form.addRow(self._mk_label("Floor Z:"),   self.z_bottom)
        form.addRow(self._mk_label("Ceiling Z:"), self.z_top)

        grp = QGroupBox()
        gf = _make_form(); grp.setLayout(gf)
        self.render_combo = _std_field(_ReqCombo(_RENDER_MODES))
        self.render_combo.setToolTip(
            "xray = greyscale depth accumulation; "
            "surface = outermost RGB surface (TOML: render_mode).")
        gf.addRow(self._mk_label("Render mode:"), self.render_combo)
        self.include_layout_cb = QCheckBox()
        self.include_layout_cb.setToolTip(
            "Give this element its own numbered TechDraw print page\n"
            "(TOML: include_layout). On for newly drawn elements;\n"
            "untick the ones that need no printed layout.")
        gf.addRow(self._mk_label("Include layout:"), self.include_layout_cb)
        # Surface-render point size lives per cloud in the "Render from" rows
        # below (default 1 px = native size).
        # Label column width is finalized once, across all props widgets --
        # see _finalize_labels_shared, called from MainWindow._build_ui.

        self.cloud_row = _CloudRenderRow(self.changed.emit)

        layout.addLayout(form)
        layout.addWidget(grp)
        layout.addWidget(self.cloud_row)

        self.z_bottom.valueChanged.connect(self.changed)
        self.z_top.valueChanged.connect(self.changed)
        # Without this, switching a plan's render mode never marked the project
        # dirty, so the change was silently lost on save/reopen.
        self.render_combo.currentIndexChanged.connect(self.changed)
        self.include_layout_cb.stateChanged.connect(self.changed)
        # Point size is a surface-render concept (splat footprint); hide the
        # per-cloud size column while this plan renders in xray mode.
        self.render_combo.currentTextChanged.connect(self._sync_sizes_visible)
        self._sync_sizes_visible()

    def _sync_sizes_visible(self, _text: str = ""):
        self.cloud_row.set_sizes_visible(self.render_combo.currentText() == "surface")

    def set_clouds(self, rows: list[tuple[str, str, list[str]]]):
        self.cloud_row.set_clouds(rows)
        self._sync_sizes_visible()

    def load(self, d: dict, render_default: str = "xray"):
        self._load_building_name(d)
        self.z_bottom.setValue(d.get("z_bottom", 0.0))
        self.z_top.setValue(d.get("z_top", 1.0))
        self.render_combo.set_value(d.get("render_mode"), render_default)
        self.include_layout_cb.setChecked(bool(d.get("include_layout", False)))
        self.cloud_row.load(d.get("clouds"), d.get("cloud_point_sizes"))

    def get_state(self) -> dict:
        return {
            "name":           self.name_edit.text(),
            "building":       self.building_edit.text().strip(),
            "z_bottom":       self.z_bottom.value(),
            "z_top":          self.z_top.value(),
            # Removed from the UI; cleared so the project default applies.
            # point_size: every cloud renders at the default splat size unless
            # nudged per cloud via cloud_point_sizes below (see FacadePropsWidget).
            "cell_size":      None,
            "n_voxel_layers": None,
            "render_mode":    self.render_combo.currentText(),
            "point_size":     None,
            "clouds":         self.cloud_row.get_optional(),
            "cloud_point_sizes": self.cloud_row.get_point_sizes(),
            "include_layout": self.include_layout_cb.isChecked(),
        }


class PlanRegionPropsWidget(_PropsBase):
    """Minimal props form for a plan region (see PlanRegionDef): Name + its
    own Z range. Deliberately no render_mode/clouds/point-size fields -- a
    region always inherits the parent plan's rendering settings, only its
    rectangle (edited on the top-view canvas) and Z range (here, or dragged
    on the side-view canvas) are its own."""
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        layout.setContentsMargins(4, 4, 4, 4)

        form = _make_form()
        self.name_edit = _std_field(QLineEdit())
        form.addRow(self._mk_label("Name:"), self.name_edit)
        self.z_bottom = _std_field(QDoubleSpinBox())
        self.z_bottom.setRange(-999, 999); self.z_bottom.setDecimals(_SPIN_DECIMALS); self.z_bottom.setSuffix(" m")
        self.z_bottom.setToolTip(
            "Floor elevation of this region, overriding the parent plan's\n"
            "own Z range just within this rectangle (TOML: z_bottom).")
        self.z_top = _std_field(QDoubleSpinBox())
        self.z_top.setRange(-999, 999); self.z_top.setDecimals(_SPIN_DECIMALS); self.z_top.setSuffix(" m")
        self.z_top.setToolTip(
            "Ceiling elevation of this region, overriding the parent plan's\n"
            "own Z range just within this rectangle (TOML: z_top).")
        form.addRow(self._mk_label("Floor Z:"),   self.z_bottom)
        form.addRow(self._mk_label("Ceiling Z:"), self.z_top)
        self.angle_deg = _std_field(QDoubleSpinBox())
        self.angle_deg.setRange(-360, 360); self.angle_deg.setDecimals(1)
        self.angle_deg.setSuffix(" °")
        self.angle_deg.setToolTip(
            "Rotation of this region's rectangle about its own center,\n"
            "degrees CCW from world +X (TOML: angle_deg). Also settable by\n"
            "dragging the round handle on the canvas -- this field is for\n"
            "an exact value the drag can't easily hit.")
        form.addRow(self._mk_label("Angle:"), self.angle_deg)
        layout.addLayout(form)
        layout.addStretch(1)

        self.name_edit.textChanged.connect(self.changed)
        self.z_bottom.valueChanged.connect(self.changed)
        self.z_top.valueChanged.connect(self.changed)
        self.angle_deg.valueChanged.connect(self.changed)

    def load(self, d: dict):
        self.name_edit.blockSignals(True)
        self.name_edit.setText(d.get("name", ""))
        self.name_edit.blockSignals(False)
        self.z_bottom.setValue(d.get("z_bottom", 0.0))
        self.z_top.setValue(d.get("z_top", 1.0))
        self.angle_deg.setValue(d.get("angle_deg", 0.0))

    def get_state(self) -> dict:
        return {
            "name":      self.name_edit.text(),
            "z_bottom":  self.z_bottom.value(),
            "z_top":     self.z_top.value(),
            "angle_deg": self.angle_deg.value(),
        }
