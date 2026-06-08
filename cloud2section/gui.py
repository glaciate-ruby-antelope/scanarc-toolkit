"""
cloud2section GUI — PyQt6 desktop project editor.

Launch with:  cloud2section ui
          or: python -m cloud2section ui
"""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QProcess, pyqtSignal
from PyQt6.QtGui import QAction, QFont, QKeySequence
from PyQt6.QtWidgets import (
    QApplication, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout,
    QGroupBox, QHBoxLayout, QLabel, QLineEdit, QMainWindow, QMenu,
    QMessageBox, QPushButton, QScrollArea, QSizePolicy, QSpinBox,
    QSplitter, QStackedWidget, QStatusBar, QTextEdit, QToolButton,
    QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
)


# ── constants ────────────────────────────────────────────────────────────────

_RENDER_MODES = ["xray", "surface"]
_SECTION_TYPES = ("facade", "section", "plan")

# ── helpers ──────────────────────────────────────────────────────────────────

def _parse_clipboard_coord(text: str) -> tuple[float, float] | None:
    """Parse X, Y from a CloudCompare or plain coordinate string.

    Accepted formats (Z is ignored):
      Point #N added: (x, y, z)      ← CloudCompare console
      (x, y, z)  or  (x, y)
      x, y, z    or  x y z
    """
    # Strip label if present
    text = re.sub(r"^Point\s+#\d+\s+added\s*:\s*", "", text.strip(), flags=re.I)
    text = text.strip("() \t\n")
    # Split on comma or whitespace
    parts = re.split(r"[,\s]+", text)
    parts = [p.strip() for p in parts if p.strip()]
    if len(parts) < 2:
        return None
    try:
        return float(parts[0]), float(parts[1])
    except ValueError:
        return None


def _opt_float(widget: QDoubleSpinBox) -> Optional[float]:
    """Return widget value, or None if it equals the sentinel 'blank' value."""
    return None if widget.property("blank") else widget.value()


def _opt_int(widget: QSpinBox) -> Optional[int]:
    return None if widget.property("blank") else widget.value()


def _opt_str(widget: QComboBox) -> Optional[str]:
    t = widget.currentText()
    return None if t == "" else t


# ── TOML serialisation ───────────────────────────────────────────────────────

def _fmt_float(v: float, decimals: int = 4) -> str:
    return f"{v:.{decimals}f}"


def _write_toml(state: dict, path: Path) -> None:
    """Serialise project state dict to a clean TOML file."""
    p = state["project"]
    lines: list[str] = []

    lines += [
        "[project]",
        f'name           = {repr(p["name"])}',
        f'las_file       = {repr(p["las_file"])}',
        f'output_dir     = {repr(p["output_dir"])}',
        f"cell_size      = {_fmt_float(p['cell_size'], 4)}",
        f"slab_depth     = {_fmt_float(p['slab_depth'], 4)}",
        f"n_voxel_layers = {p['n_voxel_layers']}",
        f'render_mode    = {repr(p["render_mode"])}',
        f"point_size     = {p['point_size']}",
        "",
    ]

    for sec in state.get("facades", []):
        lines += _section_toml_lines(sec, "facades")

    for sec in state.get("sections", []):
        lines += _section_toml_lines(sec, "sections")

    for plan in state.get("plans", []):
        lines.append("[[plans]]")
        lines.append(f'name     = {repr(plan["name"])}')
        lines.append(f"z_bottom = {_fmt_float(plan['z_bottom'], 4)}")
        lines.append(f"z_top    = {_fmt_float(plan['z_top'], 4)}")
        if plan.get("cell_size") is not None:
            lines.append(f"cell_size      = {_fmt_float(plan['cell_size'], 4)}")
        if plan.get("n_voxel_layers") is not None:
            lines.append(f"n_voxel_layers = {plan['n_voxel_layers']}")
        if plan.get("render_mode") is not None:
            lines.append(f'render_mode    = {repr(plan["render_mode"])}')
        if plan.get("point_size") is not None:
            lines.append(f"point_size     = {plan['point_size']}")
        lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")


def _section_toml_lines(sec: dict, table: str) -> list[str]:
    lines = [f"[[{table}]]"]
    lines.append(f'name   = {repr(sec["name"])}')
    p1 = sec["p1"]
    p2 = sec["p2"]
    lines.append(
        f"points = [[{_fmt_float(p1[0])}, {_fmt_float(p1[1])}], "
        f"[{_fmt_float(p2[0])}, {_fmt_float(p2[1])}]]"
    )
    # Optional overrides — only write if set
    if sec.get("slab_depth") is not None:
        lines.append(f"slab_depth  = {_fmt_float(sec['slab_depth'], 4)}")
    if sec.get("w_front") is not None:
        lines.append(f"w_front     = {_fmt_float(sec['w_front'], 4)}")
    if sec.get("w_back") is not None:
        lines.append(f"w_back      = {_fmt_float(sec['w_back'], 4)}")
    if sec.get("cell_size") is not None:
        lines.append(f"cell_size   = {_fmt_float(sec['cell_size'], 4)}")
    if sec.get("n_voxel_layers") is not None:
        lines.append(f"n_voxel_layers = {sec['n_voxel_layers']}")
    if sec.get("render_mode") is not None:
        lines.append(f'render_mode = {repr(sec["render_mode"])}')
    if sec.get("point_size") is not None:
        lines.append(f"point_size  = {sec['point_size']}")
    lines.append("")
    return lines


# ── TOML loading (thin wrapper around our existing load_project) ─────────────

def _load_state_from_toml(path: Path) -> dict:
    """Load project TOML and return a plain dict suitable for the UI."""
    import tomllib

    with open(path, "rb") as f:
        data = tomllib.load(f)

    proj = data["project"]

    def _sec(s: dict) -> dict:
        pts = s["points"]
        return {
            "name": s["name"],
            "p1": [float(pts[0][0]), float(pts[0][1])],
            "p2": [float(pts[1][0]), float(pts[1][1])],
            "slab_depth": s.get("slab_depth"),
            "w_front": s.get("w_front"),
            "w_back": s.get("w_back"),
            "cell_size": s.get("cell_size"),
            "n_voxel_layers": s.get("n_voxel_layers"),
            "render_mode": s.get("render_mode"),
            "point_size": s.get("point_size"),
        }

    def _plan(p: dict) -> dict:
        return {
            "name": p["name"],
            "z_bottom": float(p["z_bottom"]),
            "z_top": float(p["z_top"]),
            "cell_size": p.get("cell_size"),
            "n_voxel_layers": p.get("n_voxel_layers"),
            "render_mode": p.get("render_mode"),
            "point_size": p.get("point_size"),
        }

    return {
        "project": {
            "name": proj.get("name", ""),
            "las_file": proj.get("las_file", ""),
            "output_dir": proj.get("output_dir", "sections"),
            "cell_size": float(proj.get("cell_size", 0.005)),
            "slab_depth": float(proj.get("slab_depth", 0.10)),
            "n_voxel_layers": int(proj.get("n_voxel_layers", 64)),
            "render_mode": proj.get("render_mode", "xray"),
            "point_size": int(proj.get("point_size", 1)),
        },
        "facades":  [_sec(s) for s in data.get("facades", [])],
        "sections": [_sec(s) for s in data.get("sections", [])],
        "plans":    [_plan(p) for p in data.get("plans", [])],
    }


# ── Form widgets ─────────────────────────────────────────────────────────────

class _BlankableSpin(QDoubleSpinBox):
    """A QDoubleSpinBox that has a 'blank' (unset) state shown as empty text."""

    def __init__(self, suffix: str = "", parent=None):
        super().__init__(parent)
        self.setDecimals(4)
        self.setRange(-99999, 99999)
        self.setSingleStep(0.1)
        if suffix:
            self.setSuffix(f" {suffix}")
        self._blank = True
        self.valueChanged.connect(self._on_change)

    def _on_change(self, _):
        self._blank = False
        self.setProperty("blank", False)

    def set_value_or_blank(self, v: Optional[float]):
        if v is None:
            self._blank = True
            self.setProperty("blank", True)
            self.setSpecialValueText(" ")
            self.setValue(self.minimum())
        else:
            self._blank = False
            self.setProperty("blank", False)
            self.setSpecialValueText("")
            self.setValue(v)

    def get_optional(self) -> Optional[float]:
        return None if self._blank else self.value()

    def clear_to_blank(self):
        self._blank = True
        self.setProperty("blank", True)
        self.setSpecialValueText(" ")
        self.setValue(self.minimum())


class _BlankableSpin_Int(QSpinBox):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setRange(1, 9999)
        self._blank = True

    def set_value_or_blank(self, v: Optional[int]):
        if v is None:
            self._blank = True
            self.setSpecialValueText(" ")
            self.setValue(self.minimum())
        else:
            self._blank = False
            self.setSpecialValueText("")
            self.setValue(v)
        self.valueChanged.connect(lambda _: setattr(self, "_blank", False))

    def get_optional(self) -> Optional[int]:
        return None if self._blank else self.value()


class _OptCombo(QComboBox):
    """QComboBox with a blank/unset first option."""

    def __init__(self, choices: list[str], parent=None):
        super().__init__(parent)
        self.addItem("")  # blank = use project default
        for c in choices:
            self.addItem(c)

    def set_value_or_blank(self, v: Optional[str]):
        if v is None:
            self.setCurrentIndex(0)
        else:
            idx = self.findText(v)
            self.setCurrentIndex(idx if idx >= 0 else 0)

    def get_optional(self) -> Optional[str]:
        t = self.currentText()
        return None if t == "" else t


class ProjectSettingsForm(QWidget):
    changed = pyqtSignal()

    def __init__(self, toml_dir: Path, parent=None):
        super().__init__(parent)
        self._toml_dir = toml_dir
        form = QFormLayout(self)
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.name_edit = QLineEdit()
        form.addRow("Project name:", self.name_edit)

        # LAS file row
        las_row = QWidget()
        las_lay = QHBoxLayout(las_row)
        las_lay.setContentsMargins(0, 0, 0, 0)
        self.las_edit = QLineEdit()
        las_btn = QPushButton("Browse…")
        las_btn.setFixedWidth(80)
        las_btn.clicked.connect(self._browse_las)
        las_lay.addWidget(self.las_edit)
        las_lay.addWidget(las_btn)
        form.addRow("Point cloud:", las_row)

        # Output dir row
        out_row = QWidget()
        out_lay = QHBoxLayout(out_row)
        out_lay.setContentsMargins(0, 0, 0, 0)
        self.output_edit = QLineEdit()
        out_btn = QPushButton("Browse…")
        out_btn.setFixedWidth(80)
        out_btn.clicked.connect(self._browse_output)
        out_lay.addWidget(self.output_edit)
        out_lay.addWidget(out_btn)
        form.addRow("Output dir:", out_row)

        self.cell_spin = QDoubleSpinBox()
        self.cell_spin.setRange(0.001, 1.0)
        self.cell_spin.setDecimals(3)
        self.cell_spin.setSingleStep(0.001)
        self.cell_spin.setSuffix(" m")
        form.addRow("Cell size:", self.cell_spin)

        self.slab_spin = QDoubleSpinBox()
        self.slab_spin.setRange(0.01, 100.0)
        self.slab_spin.setDecimals(3)
        self.slab_spin.setSingleStep(0.05)
        self.slab_spin.setSuffix(" m")
        form.addRow("Section slab depth:", self.slab_spin)

        self.layers_spin = QSpinBox()
        self.layers_spin.setRange(8, 512)
        form.addRow("Voxel layers:", self.layers_spin)

        self.render_combo = QComboBox()
        for m in _RENDER_MODES:
            self.render_combo.addItem(m)
        form.addRow("Render mode:", self.render_combo)

        self.psize_spin = QSpinBox()
        self.psize_spin.setRange(1, 10)
        self.psize_spin.setSuffix(" px")
        form.addRow("Point size:", self.psize_spin)

        for w in (self.name_edit, self.las_edit, self.output_edit):
            w.textChanged.connect(self.changed)
        for w in (self.cell_spin, self.slab_spin):
            w.valueChanged.connect(self.changed)
        for w in (self.layers_spin, self.psize_spin):
            w.valueChanged.connect(self.changed)
        self.render_combo.currentIndexChanged.connect(self.changed)

    def _browse_las(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select point cloud", str(self._toml_dir),
            "Point clouds (*.laz *.las *.e57);;All files (*)"
        )
        if path:
            try:
                self.las_edit.setText(str(Path(path).relative_to(self._toml_dir)))
            except ValueError:
                self.las_edit.setText(path)

    def _browse_output(self):
        path = QFileDialog.getExistingDirectory(
            self, "Select output directory", str(self._toml_dir)
        )
        if path:
            try:
                self.output_edit.setText(str(Path(path).relative_to(self._toml_dir)))
            except ValueError:
                self.output_edit.setText(path)

    def load(self, d: dict):
        self.name_edit.setText(d.get("name", ""))
        self.las_edit.setText(d.get("las_file", ""))
        self.output_edit.setText(d.get("output_dir", "sections"))
        self.cell_spin.setValue(d.get("cell_size", 0.005))
        self.slab_spin.setValue(d.get("slab_depth", 0.10))
        self.layers_spin.setValue(d.get("n_voxel_layers", 64))
        idx = self.render_combo.findText(d.get("render_mode", "xray"))
        self.render_combo.setCurrentIndex(max(0, idx))
        self.psize_spin.setValue(d.get("point_size", 1))

    def get_state(self) -> dict:
        return {
            "name": self.name_edit.text(),
            "las_file": self.las_edit.text(),
            "output_dir": self.output_edit.text(),
            "cell_size": self.cell_spin.value(),
            "slab_depth": self.slab_spin.value(),
            "n_voxel_layers": self.layers_spin.value(),
            "render_mode": self.render_combo.currentText(),
            "point_size": self.psize_spin.value(),
        }


class FacadeSectionForm(QWidget):
    """Form for both facades and cut sections (sec_type distinguishes label text)."""
    changed = pyqtSignal()

    def __init__(self, sec_type: str, parent=None):
        super().__init__(parent)
        self._sec_type = sec_type
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.name_edit = QLineEdit()
        form.addRow("Name:", self.name_edit)
        layout.addLayout(form)

        # P1 / P2 pick rows
        for attr, label in (("_p1", "P1"), ("_p2", "P2")):
            row = QWidget()
            row_lay = QHBoxLayout(row)
            row_lay.setContentsMargins(0, 0, 0, 0)
            x = QDoubleSpinBox()
            x.setRange(-99999, 99999)
            x.setDecimals(4)
            x.setSingleStep(0.1)
            x.setPrefix("X ")
            y = QDoubleSpinBox()
            y.setRange(-99999, 99999)
            y.setDecimals(4)
            y.setSingleStep(0.1)
            y.setPrefix("Y ")
            btn = QPushButton(f"Paste {label}")
            btn.setFixedWidth(85)
            btn.clicked.connect(lambda _, _x=x, _y=y, _lbl=label: self._paste(_x, _y, _lbl))
            row_lay.addWidget(x)
            row_lay.addWidget(y)
            row_lay.addWidget(btn)
            form2 = QFormLayout()
            form2.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
            form2.addRow(f"{label} (X, Y):", row)
            layout.addLayout(form2)
            setattr(self, attr + "_x", x)
            setattr(self, attr + "_y", y)

        # Overrides group
        grp = QGroupBox("Overrides (blank = project default)")
        grp_form = QFormLayout(grp)
        grp_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        if sec_type == "facade":
            self.w_front_spin = _BlankableSpin("m")
            self.w_front_spin.setToolTip("Distance in front of plane toward camera (default: 1.0 m)")
            grp_form.addRow("w_front:", self.w_front_spin)
            self.w_back_spin = _BlankableSpin("m")
            self.w_back_spin.setToolTip("Distance behind plane into building (default: ∞)")
            grp_form.addRow("w_back:", self.w_back_spin)
            self.slab_spin = None
        else:
            self.slab_spin = _BlankableSpin("m")
            self.slab_spin.setToolTip("Slab depth behind cut plane (default: project slab_depth)")
            grp_form.addRow("slab_depth:", self.slab_spin)
            self.w_front_spin = _BlankableSpin("m")
            self.w_front_spin.setToolTip("Thin layer in front of cut (default: 0)")
            grp_form.addRow("w_front:", self.w_front_spin)
            self.w_back_spin = None

        self.cell_spin = _BlankableSpin("m")
        self.cell_spin.setRange(0.001, 1.0)
        grp_form.addRow("cell_size:", self.cell_spin)

        self.layers_spin = _BlankableSpin_Int()
        grp_form.addRow("n_voxel_layers:", self.layers_spin)

        self.render_combo = _OptCombo(_RENDER_MODES)
        grp_form.addRow("render_mode:", self.render_combo)

        self.psize_spin = _BlankableSpin_Int()
        grp_form.addRow("point_size:", self.psize_spin)

        layout.addWidget(grp)

        # Connect change signals
        self.name_edit.textChanged.connect(self.changed)
        for spin in (self._p1_x, self._p1_y, self._p2_x, self._p2_y):
            spin.valueChanged.connect(self.changed)

    def _paste(self, x_spin: QDoubleSpinBox, y_spin: QDoubleSpinBox, label: str):
        text = QApplication.clipboard().text()
        result = _parse_clipboard_coord(text)
        if result is None:
            QApplication.instance().statusBar_ref.showMessage(
                f"Could not parse coordinates from clipboard: {text[:60]}", 4000
            )
            return
        x_spin.setValue(result[0])
        y_spin.setValue(result[1])
        QApplication.instance().statusBar_ref.showMessage(
            f"{label} set: X={result[0]:.4f}, Y={result[1]:.4f}", 3000
        )
        self.changed.emit()

    def load(self, d: dict):
        self.name_edit.setText(d.get("name", ""))
        p1 = d.get("p1", [0.0, 0.0])
        p2 = d.get("p2", [0.0, 0.0])
        self._p1_x.setValue(p1[0])
        self._p1_y.setValue(p1[1])
        self._p2_x.setValue(p2[0])
        self._p2_y.setValue(p2[1])
        if self.slab_spin:
            self.slab_spin.set_value_or_blank(d.get("slab_depth"))
        if self.w_front_spin:
            self.w_front_spin.set_value_or_blank(d.get("w_front"))
        if self.w_back_spin:
            self.w_back_spin.set_value_or_blank(d.get("w_back"))
        self.cell_spin.set_value_or_blank(d.get("cell_size"))
        self.layers_spin.set_value_or_blank(d.get("n_voxel_layers"))
        self.render_combo.set_value_or_blank(d.get("render_mode"))
        self.psize_spin.set_value_or_blank(d.get("point_size"))

    def get_state(self) -> dict:
        d: dict = {
            "name": self.name_edit.text(),
            "p1": [self._p1_x.value(), self._p1_y.value()],
            "p2": [self._p2_x.value(), self._p2_y.value()],
            "slab_depth": self.slab_spin.get_optional() if self.slab_spin else None,
            "w_front": self.w_front_spin.get_optional() if self.w_front_spin else None,
            "w_back": self.w_back_spin.get_optional() if self.w_back_spin else None,
            "cell_size": self.cell_spin.get_optional(),
            "n_voxel_layers": self.layers_spin.get_optional(),
            "render_mode": self.render_combo.get_optional(),
            "point_size": self.psize_spin.get_optional(),
        }
        return d


class PlanForm(QWidget):
    changed = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignmentFlag.AlignTop)
        form = QFormLayout()
        form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.name_edit = QLineEdit()
        form.addRow("Name:", self.name_edit)

        self.z_bottom = QDoubleSpinBox()
        self.z_bottom.setRange(-999, 999)
        self.z_bottom.setDecimals(3)
        self.z_bottom.setSingleStep(0.1)
        self.z_bottom.setSuffix(" m")
        form.addRow("z_bottom:", self.z_bottom)

        self.z_top = QDoubleSpinBox()
        self.z_top.setRange(-999, 999)
        self.z_top.setDecimals(3)
        self.z_top.setSingleStep(0.1)
        self.z_top.setSuffix(" m")
        form.addRow("z_top:", self.z_top)

        layout.addLayout(form)

        grp = QGroupBox("Overrides (blank = project default)")
        grp_form = QFormLayout(grp)
        grp_form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)

        self.cell_spin = _BlankableSpin("m")
        self.cell_spin.setRange(0.001, 1.0)
        grp_form.addRow("cell_size:", self.cell_spin)

        self.layers_spin = _BlankableSpin_Int()
        grp_form.addRow("n_voxel_layers:", self.layers_spin)

        self.render_combo = _OptCombo(_RENDER_MODES)
        grp_form.addRow("render_mode:", self.render_combo)

        self.psize_spin = _BlankableSpin_Int()
        grp_form.addRow("point_size:", self.psize_spin)

        layout.addWidget(grp)

        self.name_edit.textChanged.connect(self.changed)
        self.z_bottom.valueChanged.connect(self.changed)
        self.z_top.valueChanged.connect(self.changed)

    def load(self, d: dict):
        self.name_edit.setText(d.get("name", ""))
        self.z_bottom.setValue(d.get("z_bottom", 0.0))
        self.z_top.setValue(d.get("z_top", 1.0))
        self.cell_spin.set_value_or_blank(d.get("cell_size"))
        self.layers_spin.set_value_or_blank(d.get("n_voxel_layers"))
        self.render_combo.set_value_or_blank(d.get("render_mode"))
        self.psize_spin.set_value_or_blank(d.get("point_size"))

    def get_state(self) -> dict:
        return {
            "name": self.name_edit.text(),
            "z_bottom": self.z_bottom.value(),
            "z_top": self.z_top.value(),
            "cell_size": self.cell_spin.get_optional(),
            "n_voxel_layers": self.layers_spin.get_optional(),
            "render_mode": self.render_combo.get_optional(),
            "point_size": self.psize_spin.get_optional(),
        }


# ── Tree panel ────────────────────────────────────────────────────────────────

_ROOT_KEYS = {"project": "Project settings", "facade": "Facades", "section": "Sections", "plan": "Plans"}

class ProjectTree(QTreeWidget):
    item_selected = pyqtSignal(str, int)   # (sec_type, index) or ("project", -1)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setHeaderHidden(True)
        self.setMinimumWidth(160)
        self.setMaximumWidth(240)
        self._roots: dict[str, QTreeWidgetItem] = {}
        self._build_roots()
        self.currentItemChanged.connect(self._on_change)

    def _build_roots(self):
        self.clear()
        self._roots = {}
        proj_item = QTreeWidgetItem(self, ["Project settings"])
        proj_item.setData(0, Qt.ItemDataRole.UserRole, ("project", -1))
        f = proj_item.font(0)
        f.setBold(True)
        proj_item.setFont(0, f)

        for key, label in (("facade", "Facades"), ("section", "Sections"), ("plan", "Plans")):
            item = QTreeWidgetItem(self, [label])
            item.setData(0, Qt.ItemDataRole.UserRole, (key + "_root", -1))
            item.setExpanded(True)
            self._roots[key] = item

    def populate(self, state: dict):
        self._build_roots()
        for i, sec in enumerate(state.get("facades", [])):
            child = QTreeWidgetItem(self._roots["facade"], [sec["name"] or f"facade_{i+1}"])
            child.setData(0, Qt.ItemDataRole.UserRole, ("facade", i))
        for i, sec in enumerate(state.get("sections", [])):
            child = QTreeWidgetItem(self._roots["section"], [sec["name"] or f"section_{i+1}"])
            child.setData(0, Qt.ItemDataRole.UserRole, ("section", i))
        for i, plan in enumerate(state.get("plans", [])):
            child = QTreeWidgetItem(self._roots["plan"], [plan["name"] or f"plan_{i+1}"])
            child.setData(0, Qt.ItemDataRole.UserRole, ("plan", i))
        self._update_counts(state)
        self.expandAll()

    def _update_counts(self, state: dict):
        self._roots["facade"].setText(0, f"Facades ({len(state.get('facades', []))})")
        self._roots["section"].setText(0, f"Sections ({len(state.get('sections', []))})")
        self._roots["plan"].setText(0, f"Plans ({len(state.get('plans', []))})")

    def update_item_name(self, sec_type: str, index: int, name: str):
        if sec_type in self._roots:
            root = self._roots[sec_type]
            if 0 <= index < root.childCount():
                root.child(index).setText(0, name or f"{sec_type}_{index+1}")

    def _on_change(self, current, _previous):
        if current is None:
            return
        data = current.data(0, Qt.ItemDataRole.UserRole)
        if data and not data[0].endswith("_root"):
            self.item_selected.emit(data[0], data[1])

    def selected_leaf(self) -> tuple[str, int] | None:
        item = self.currentItem()
        if item is None:
            return None
        data = item.data(0, Qt.ItemDataRole.UserRole)
        if data and not data[0].endswith("_root"):
            return data
        return None


# ── Run panel ─────────────────────────────────────────────────────────────────

class RunPanel(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._proc: QProcess | None = None
        self._toml_path: Path | None = None
        self._selected: tuple[str, int] | None = None

        outer = QVBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 4)

        btn_row = QHBoxLayout()
        self.run_all_btn = QPushButton("Run All")
        self.run_all_btn.setFixedHeight(28)
        self.run_all_btn.clicked.connect(self._run_all)
        btn_row.addWidget(self.run_all_btn)

        self.run_sel_btn = QPushButton("Run Selected")
        self.run_sel_btn.setFixedHeight(28)
        self.run_sel_btn.setEnabled(False)
        self.run_sel_btn.clicked.connect(self._run_selected)
        btn_row.addWidget(self.run_sel_btn)

        self.stop_btn = QPushButton("Stop")
        self.stop_btn.setFixedHeight(28)
        self.stop_btn.setEnabled(False)
        self.stop_btn.clicked.connect(self._stop)
        btn_row.addWidget(self.stop_btn)

        btn_row.addStretch()
        outer.addLayout(btn_row)

        self.log = QTextEdit()
        self.log.setReadOnly(True)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.TypeWriter)
        mono.setPointSize(9)
        self.log.setFont(mono)
        self.log.setMinimumHeight(120)
        outer.addWidget(self.log)

    def set_toml_path(self, path: Path):
        self._toml_path = path

    def set_selection(self, sec_type: str, index: int, name: str):
        self._selected = (sec_type, index, name)
        label = f"Run  {name}" if name else "Run Selected"
        self.run_sel_btn.setText(label)
        self.run_sel_btn.setEnabled(True)

    def clear_selection(self):
        self._selected = None
        self.run_sel_btn.setText("Run Selected")
        self.run_sel_btn.setEnabled(False)

    def _run_all(self):
        self._launch([])

    def _run_selected(self):
        if self._selected:
            self._launch(["--only", self._selected[2]])

    def _launch(self, extra_args: list[str]):
        if self._toml_path is None:
            return
        if self._proc is not None and self._proc.state() != QProcess.ProcessState.NotRunning:
            return
        self.log.append(f"\n▶ cloud2section run {self._toml_path.name} {' '.join(extra_args)}")
        self._proc = QProcess()
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._proc.readyReadStandardOutput.connect(self._on_output)
        self._proc.finished.connect(self._on_finished)
        args = ["-m", "cloud2section", "run", str(self._toml_path)] + extra_args
        self._proc.start(sys.executable, args)
        self.run_all_btn.setEnabled(False)
        self.run_sel_btn.setEnabled(False)
        self.stop_btn.setEnabled(True)

    def _on_output(self):
        raw = bytes(self._proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self.log.insertPlainText(raw)
        self.log.ensureCursorVisible()

    def _on_finished(self, exit_code: int, _status):
        self.log.append(f"\n{'✓ Done' if exit_code == 0 else f'✗ Exited with code {exit_code}'}\n")
        self.run_all_btn.setEnabled(True)
        if self._selected:
            self.run_sel_btn.setEnabled(True)
        self.stop_btn.setEnabled(False)

    def _stop(self):
        if self._proc:
            self._proc.kill()


# ── Main window ───────────────────────────────────────────────────────────────

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self._toml_path: Path | None = None
        self._state: dict = {}
        self._dirty = False

        self.setWindowTitle("cloud2section")
        self.resize(900, 680)

        self._build_menu()
        self._build_ui()
        self._status = QStatusBar()
        self.setStatusBar(self._status)
        QApplication.instance().statusBar_ref = self._status

    # ── menu ──────────────────────────────────────────────────────────────────

    def _build_menu(self):
        mb = self.menuBar()
        file_menu = mb.addMenu("File")

        act_new = QAction("New project…", self)
        act_new.setShortcut(QKeySequence.StandardKey.New)
        act_new.triggered.connect(self._new_project)
        file_menu.addAction(act_new)

        act_open = QAction("Open project…", self)
        act_open.setShortcut(QKeySequence.StandardKey.Open)
        act_open.triggered.connect(self._open_project)
        file_menu.addAction(act_open)

        act_save = QAction("Save", self)
        act_save.setShortcut(QKeySequence.StandardKey.Save)
        act_save.triggered.connect(self._save)
        file_menu.addAction(act_save)

        file_menu.addSeparator()
        act_quit = QAction("Quit", self)
        act_quit.setShortcut(QKeySequence.StandardKey.Quit)
        act_quit.triggered.connect(self.close)
        file_menu.addAction(act_quit)

    # ── UI layout ─────────────────────────────────────────────────────────────

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(4, 4, 4, 4)

        # Top splitter: tree | form
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # --- Left: tree + add/del buttons ---
        left = QWidget()
        left_lay = QVBoxLayout(left)
        left_lay.setContentsMargins(0, 0, 0, 0)
        self._tree = ProjectTree()
        self._tree.item_selected.connect(self._on_tree_select)
        left_lay.addWidget(self._tree)

        btn_row = QHBoxLayout()
        self._add_btn = QToolButton()
        self._add_btn.setText("+ Add")
        self._add_btn.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        add_menu = QMenu(self._add_btn)
        add_menu.addAction("Add Facade",  lambda: self._add_item("facade"))
        add_menu.addAction("Add Section", lambda: self._add_item("section"))
        add_menu.addAction("Add Plan",    lambda: self._add_item("plan"))
        self._add_btn.setMenu(add_menu)
        btn_row.addWidget(self._add_btn)

        self._del_btn = QPushButton("− Delete")
        self._del_btn.setEnabled(False)
        self._del_btn.clicked.connect(self._delete_item)
        btn_row.addWidget(self._del_btn)
        left_lay.addLayout(btn_row)

        splitter.addWidget(left)

        # --- Right: stacked form ---
        right_scroll = QScrollArea()
        right_scroll.setWidgetResizable(True)
        right_scroll.setFrameShape(QScrollArea.Shape.NoFrame)

        self._stack = QStackedWidget()
        right_scroll.setWidget(self._stack)

        # Page 0: placeholder
        placeholder = QLabel("Open a project or create a new one.\n\nFile → Open project…")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        placeholder.setStyleSheet("color: grey;")
        self._stack.addWidget(placeholder)                             # index 0

        # Page 1: project settings
        self._proj_form = ProjectSettingsForm(Path("."))
        self._proj_form.changed.connect(self._mark_dirty)
        scroll_proj = QScrollArea()
        scroll_proj.setWidgetResizable(True)
        scroll_proj.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_proj.setWidget(self._proj_form)
        self._stack.addWidget(scroll_proj)                             # index 1

        # Pages 2, 3, 4: facade / section / plan forms (created once, reused)
        self._facade_form = FacadeSectionForm("facade")
        self._facade_form.changed.connect(self._on_form_change)
        scroll_fac = QScrollArea()
        scroll_fac.setWidgetResizable(True)
        scroll_fac.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_fac.setWidget(self._facade_form)
        self._stack.addWidget(scroll_fac)                              # index 2

        self._section_form = FacadeSectionForm("section")
        self._section_form.changed.connect(self._on_form_change)
        scroll_sec = QScrollArea()
        scroll_sec.setWidgetResizable(True)
        scroll_sec.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_sec.setWidget(self._section_form)
        self._stack.addWidget(scroll_sec)                              # index 3

        self._plan_form = PlanForm()
        self._plan_form.changed.connect(self._on_form_change)
        scroll_pln = QScrollArea()
        scroll_pln.setWidgetResizable(True)
        scroll_pln.setFrameShape(QScrollArea.Shape.NoFrame)
        scroll_pln.setWidget(self._plan_form)
        self._stack.addWidget(scroll_pln)                              # index 4

        splitter.addWidget(right_scroll)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([200, 680])

        main_layout.addWidget(splitter, stretch=1)

        # Bottom: run panel
        self._run_panel = RunPanel()
        main_layout.addWidget(self._run_panel)

        self._current_sel: tuple[str, int] | None = None

    # ── tree interaction ──────────────────────────────────────────────────────

    def _on_tree_select(self, sec_type: str, index: int):
        # Flush current form data before switching
        self._flush_form()
        self._current_sel = (sec_type, index)

        if sec_type == "project":
            self._proj_form.load(self._state.get("project", {}))
            self._stack.setCurrentIndex(1)
            self._del_btn.setEnabled(False)
            self._run_panel.clear_selection()
            return

        self._del_btn.setEnabled(True)
        if sec_type == "facade":
            items = self._state.get("facades", [])
            if 0 <= index < len(items):
                self._facade_form.load(items[index])
            self._stack.setCurrentIndex(2)
            name = items[index]["name"] if 0 <= index < len(items) else ""
            self._run_panel.set_selection(sec_type, index, name)
        elif sec_type == "section":
            items = self._state.get("sections", [])
            if 0 <= index < len(items):
                self._section_form.load(items[index])
            self._stack.setCurrentIndex(3)
            name = items[index]["name"] if 0 <= index < len(items) else ""
            self._run_panel.set_selection(sec_type, index, name)
        elif sec_type == "plan":
            items = self._state.get("plans", [])
            if 0 <= index < len(items):
                self._plan_form.load(items[index])
            self._stack.setCurrentIndex(4)
            name = items[index]["name"] if 0 <= index < len(items) else ""
            self._run_panel.set_selection(sec_type, index, name)

    def _flush_form(self):
        """Write current form state back into _state before switching."""
        if self._current_sel is None:
            # Flush project form
            if self._state.get("project") is not None:
                self._state["project"] = self._proj_form.get_state()
            return
        sec_type, index = self._current_sel
        if sec_type == "project":
            self._state["project"] = self._proj_form.get_state()
        elif sec_type == "facade":
            items = self._state.setdefault("facades", [])
            if 0 <= index < len(items):
                items[index] = self._facade_form.get_state()
        elif sec_type == "section":
            items = self._state.setdefault("sections", [])
            if 0 <= index < len(items):
                items[index] = self._section_form.get_state()
        elif sec_type == "plan":
            items = self._state.setdefault("plans", [])
            if 0 <= index < len(items):
                items[index] = self._plan_form.get_state()

    def _on_form_change(self):
        """Called when any field in the active form changes."""
        self._mark_dirty()
        # Live-update tree item label if name changed
        if self._current_sel is None:
            return
        sec_type, index = self._current_sel
        if sec_type == "facade":
            name = self._facade_form.name_edit.text()
        elif sec_type == "section":
            name = self._section_form.name_edit.text()
        elif sec_type == "plan":
            name = self._plan_form.name_edit.text()
        else:
            return
        self._tree.update_item_name(sec_type, index, name)

    # ── add / delete ──────────────────────────────────────────────────────────

    def _add_item(self, sec_type: str):
        self._flush_form()
        if sec_type in ("facade", "section"):
            new_item = {
                "name": f"new_{sec_type}",
                "p1": [0.0, 0.0], "p2": [1.0, 0.0],
                "slab_depth": None, "w_front": None, "w_back": None,
                "cell_size": None, "n_voxel_layers": None,
                "render_mode": None, "point_size": None,
            }
            key = sec_type + "s"
            self._state.setdefault(key, []).append(new_item)
            index = len(self._state[key]) - 1
        else:
            new_item = {
                "name": "new_plan", "z_bottom": 0.0, "z_top": 1.0,
                "cell_size": None, "n_voxel_layers": None,
                "render_mode": None, "point_size": None,
            }
            self._state.setdefault("plans", []).append(new_item)
            index = len(self._state["plans"]) - 1

        self._tree.populate(self._state)
        self._mark_dirty()

        # Select the new item
        root = self._tree._roots[sec_type]
        child = root.child(index)
        self._tree.setCurrentItem(child)

    def _delete_item(self):
        sel = self._tree.selected_leaf()
        if sel is None:
            return
        sec_type, index = sel
        key = sec_type + "s"
        items = self._state.get(key, [])
        if 0 <= index < len(items):
            name = items[index].get("name", "item")
            reply = QMessageBox.question(
                self, "Delete", f"Delete '{name}'?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
            )
            if reply == QMessageBox.StandardButton.Yes:
                items.pop(index)
                self._current_sel = None
                self._stack.setCurrentIndex(0)
                self._del_btn.setEnabled(False)
                self._run_panel.clear_selection()
                self._tree.populate(self._state)
                self._mark_dirty()

    # ── dirty / save ──────────────────────────────────────────────────────────

    def _mark_dirty(self):
        if not self._dirty:
            self._dirty = True
            self._update_title()

    def _update_title(self):
        name = self._state.get("project", {}).get("name", "Untitled")
        path = f" — {self._toml_path}" if self._toml_path else ""
        dirty = " *" if self._dirty else ""
        self.setWindowTitle(f"cloud2section — {name}{path}{dirty}")

    def _save(self):
        self._flush_form()
        if self._toml_path is None:
            path, _ = QFileDialog.getSaveFileName(
                self, "Save project", str(Path.home()), "TOML files (*.toml)"
            )
            if not path:
                return
            self._toml_path = Path(path)
        _write_toml(self._state, self._toml_path)
        self._run_panel.set_toml_path(self._toml_path)
        self._dirty = False
        self._update_title()
        self._status.showMessage(f"Saved {self._toml_path.name}", 3000)

    # ── open / new project ────────────────────────────────────────────────────

    def _open_project(self):
        if self._dirty:
            r = QMessageBox.question(
                self, "Unsaved changes", "Save before opening another project?",
                QMessageBox.StandardButton.Save |
                QMessageBox.StandardButton.Discard |
                QMessageBox.StandardButton.Cancel,
            )
            if r == QMessageBox.StandardButton.Save:
                self._save()
            elif r == QMessageBox.StandardButton.Cancel:
                return

        path, _ = QFileDialog.getOpenFileName(
            self, "Open project", str(Path.home()), "TOML files (*.toml);;All files (*)"
        )
        if path:
            self._load_file(Path(path))

    def _load_file(self, path: Path):
        try:
            state = _load_state_from_toml(path)
        except Exception as e:
            QMessageBox.critical(self, "Error loading project", str(e))
            return
        self._toml_path = path
        self._state = state
        self._dirty = False
        self._current_sel = None

        # Update proj form's toml_dir for relative path resolution
        self._proj_form._toml_dir = path.parent

        self._tree.populate(state)
        self._stack.setCurrentIndex(0)
        self._run_panel.set_toml_path(path)
        self._update_title()
        self._status.showMessage(f"Opened {path.name}", 3000)

        # Select project settings automatically
        proj_item = self._tree.topLevelItem(0)
        if proj_item:
            self._tree.setCurrentItem(proj_item)
            self._proj_form.load(self._state.get("project", {}))
            self._stack.setCurrentIndex(1)

    def _new_project(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "New project", str(Path.home()), "TOML files (*.toml)"
        )
        if not path:
            return
        toml_path = Path(path)
        self._toml_path = toml_path
        self._state = {
            "project": {
                "name": toml_path.stem,
                "las_file": "cloud/scan.e57",
                "output_dir": "sections",
                "cell_size": 0.005,
                "slab_depth": 0.10,
                "n_voxel_layers": 64,
                "render_mode": "xray",
                "point_size": 1,
            },
            "facades": [],
            "sections": [],
            "plans": [],
        }
        self._dirty = True
        self._current_sel = None
        self._proj_form._toml_dir = toml_path.parent
        self._tree.populate(self._state)
        self._stack.setCurrentIndex(0)
        self._run_panel.set_toml_path(toml_path)
        self._update_title()

        proj_item = self._tree.topLevelItem(0)
        if proj_item:
            self._tree.setCurrentItem(proj_item)
            self._proj_form.load(self._state["project"])
            self._stack.setCurrentIndex(1)

    # ── close event ───────────────────────────────────────────────────────────

    def closeEvent(self, event):
        if self._dirty:
            r = QMessageBox.question(
                self, "Unsaved changes", "Save before closing?",
                QMessageBox.StandardButton.Save |
                QMessageBox.StandardButton.Discard |
                QMessageBox.StandardButton.Cancel,
            )
            if r == QMessageBox.StandardButton.Save:
                self._save()
                event.accept()
            elif r == QMessageBox.StandardButton.Discard:
                event.accept()
            else:
                event.ignore()
        else:
            event.accept()


# ── entry point ───────────────────────────────────────────────────────────────

def main():
    app = QApplication(sys.argv)
    app.setApplicationName("cloud2section")
    app.statusBar_ref = None  # will be set by MainWindow

    win = MainWindow()
    win.show()

    # If a TOML path was passed on the command line, open it
    if len(sys.argv) > 1:
        p = Path(sys.argv[1])
        if p.exists() and p.suffix == ".toml":
            win._load_file(p)

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
