"""
cloud2section panel — PyQt5 dock widget for CloudCompare.

Self-contained: does not import from the cloud2section package,
because the plugin runs inside CloudCompare's own Python environment.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import Optional

from PyQt5.QtCore import Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QDockWidget, QFileDialog, QFormLayout, QGroupBox, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QPushButton, QSizePolicy,
    QTextEdit, QTreeWidget, QTreeWidgetItem, QVBoxLayout, QWidget,
    QDoubleSpinBox,
)
from PyQt5.QtGui import QFont

try:
    import pycc
except ImportError:
    pycc = None

# ── constants ─────────────────────────────────────────────────────────────────

_SETTINGS_FILE = Path.home() / ".config" / "cloud2section_cc_plugin.json"
_IN_FLATPAK = Path("/.flatpak-info").exists()

# ── settings ──────────────────────────────────────────────────────────────────

def _load_settings() -> dict:
    if _SETTINGS_FILE.exists():
        try:
            return json.loads(_SETTINGS_FILE.read_text())
        except Exception:
            pass
    return {}


def _save_settings(d: dict):
    _SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SETTINGS_FILE.write_text(json.dumps(d, indent=2))


def _detect_c2s() -> str:
    """Try to find the cloud2section executable."""
    import shutil
    found = shutil.which("cloud2section")
    if found:
        return found
    # Common install locations
    candidates = [
        Path.home() / ".local/bin/cloud2section",
        Path.home() / ".venv/bin/cloud2section",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return ""


# ── picking ───────────────────────────────────────────────────────────────────

_pick_listener_ref = None  # module-level reference prevents GC

if pycc is not None:
    class _PickListenerBase(pycc.ccPickingListener):
        pass
else:
    class _PickListenerBase:
        pass


class _PickListener(_PickListenerBase):
    """Accumulates 2 picks then calls callback(pick_n, x, y) and auto-stops."""

    def __init__(self, on_pick):
        super().__init__()
        self._on_pick = on_pick
        self._count = 0

    def onItemPicked(self, item):
        self._count += 1
        p = item.P3D
        self._on_pick(self._count, p.x, p.y)
        if self._count >= 2:
            self.stop()

    def start(self):
        global _pick_listener_ref
        if pycc is None:
            return
        pycc.GetInstance().pickingHub().addListener(
            self,
            exclusive=False,
            autoStartPicking=True,
            mode=pycc.ccGLWindowInterface.POINT_OR_TRIANGLE_PICKING,
        )
        _pick_listener_ref = self

    def stop(self):
        global _pick_listener_ref
        if pycc is None:
            return
        try:
            pycc.GetInstance().pickingHub().removeListener(self)
        except Exception:
            pass
        _pick_listener_ref = None


# ── subprocess runner ─────────────────────────────────────────────────────────

class _RunWorker(QThread):
    line_ready = pyqtSignal(str)
    done = pyqtSignal(int)

    def __init__(self, cmd: list[str]):
        super().__init__()
        self._cmd = cmd
        self._proc = None

    def run(self):
        try:
            self._proc = subprocess.Popen(
                self._cmd,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1,
            )
            for line in self._proc.stdout:
                self.line_ready.emit(line.rstrip("\n"))
            self._proc.wait()
            self.done.emit(self._proc.returncode)
        except FileNotFoundError:
            self.line_ready.emit(f"Error: command not found: {self._cmd[0]}")
            self.done.emit(-1)
        except Exception as e:
            self.line_ready.emit(f"Error: {e}")
            self.done.emit(-1)

    def kill(self):
        if self._proc and self._proc.poll() is None:
            self._proc.kill()


# ── TOML I/O ──────────────────────────────────────────────────────────────────

def _load_project(toml_path: Path) -> dict:
    """Load TOML and return a plain dict with facades, sections, plans."""
    with open(toml_path, "rb") as f:
        data = tomllib.load(f)

    def _sec(s: dict) -> dict:
        pts = s.get("points", [[0, 0], [1, 0]])
        return {
            "name": s.get("name", ""),
            "p1": [float(pts[0][0]), float(pts[0][1])],
            "p2": [float(pts[1][0]), float(pts[1][1])],
            "_raw": s,
        }

    def _plan(p: dict) -> dict:
        return {
            "name": p.get("name", ""),
            "z_bottom": float(p.get("z_bottom", 0.0)),
            "z_top": float(p.get("z_top", 1.0)),
            "_raw": p,
        }

    return {
        "project": data.get("project", {}),
        "facades": [_sec(s) for s in data.get("facades", [])],
        "sections": [_sec(s) for s in data.get("sections", [])],
        "plans": [_plan(p) for p in data.get("plans", [])],
        "_raw": data,
    }


def _fmt(v: float) -> str:
    return f"{v:.6f}"


def _write_toml(state: dict, path: Path):
    """Serialise project state back to TOML (comments not preserved)."""
    raw = state["_raw"]
    p = raw.get("project", {})
    lines: list[str] = ["[project]"]
    for key, val in p.items():
        if isinstance(val, str):
            lines.append(f'{key} = {repr(val)}')
        else:
            lines.append(f'{key} = {val}')
    lines.append("")

    for sec_type in ("facades", "sections"):
        for item in state.get(sec_type, []):
            table = sec_type
            lines.append(f"[[{table}]]")
            r = item["_raw"]
            for key, val in r.items():
                if key == "points":
                    p1, p2 = item["p1"], item["p2"]
                    lines.append(
                        f"points = [[{_fmt(p1[0])}, {_fmt(p1[1])}], "
                        f"[{_fmt(p2[0])}, {_fmt(p2[1])}]]"
                    )
                elif isinstance(val, str):
                    lines.append(f'{key} = {repr(val)}')
                elif isinstance(val, float):
                    lines.append(f'{key} = {_fmt(val)}')
                else:
                    lines.append(f'{key} = {val}')
            lines.append("")

    for plan in state.get("plans", []):
        lines.append("[[plans]]")
        r = plan["_raw"]
        for key, val in r.items():
            if isinstance(val, str):
                lines.append(f'{key} = {repr(val)}')
            elif isinstance(val, float):
                lines.append(f'{key} = {_fmt(val)}')
            else:
                lines.append(f'{key} = {val}')
        lines.append("")

    path.write_text("\n".join(lines), encoding="utf-8")


# ── panel widget ──────────────────────────────────────────────────────────────

class C2SPanel(QDockWidget):
    def __init__(self, parent=None):
        super().__init__("cloud2section", parent)
        self.setAllowedAreas(
            Qt.LeftDockWidgetArea | Qt.RightDockWidgetArea
        )
        self.setFeatures(
            QDockWidget.DockWidgetMovable |
            QDockWidget.DockWidgetFloatable |
            QDockWidget.DockWidgetClosable
        )

        self._state: Optional[dict] = None
        self._toml_path: Optional[Path] = None
        self._settings = _load_settings()
        self._runner: Optional[_RunWorker] = None
        self._picker: Optional[_PickListener] = None
        self._picking_item: Optional[QTreeWidgetItem] = None
        self._dirty = False

        root = QWidget()
        self.setWidget(root)
        main_lay = QVBoxLayout(root)
        main_lay.setContentsMargins(4, 4, 4, 4)
        main_lay.setSpacing(4)

        # ── project row ───────────────────────────────────────────────────────
        proj_row = QHBoxLayout()
        self._proj_edit = QLineEdit()
        self._proj_edit.setPlaceholderText("project.toml")
        self._proj_edit.setReadOnly(True)
        browse_btn = QPushButton("Browse")
        browse_btn.setFixedWidth(60)
        browse_btn.clicked.connect(self._browse)
        load_btn = QPushButton("Load")
        load_btn.setFixedWidth(50)
        load_btn.clicked.connect(self._load)
        proj_row.addWidget(QLabel("Project:"))
        proj_row.addWidget(self._proj_edit, stretch=1)
        proj_row.addWidget(browse_btn)
        proj_row.addWidget(load_btn)
        main_lay.addLayout(proj_row)

        # ── section tree ──────────────────────────────────────────────────────
        self._tree = QTreeWidget()
        self._tree.setHeaderHidden(True)
        self._tree.setMinimumHeight(120)
        self._tree.currentItemChanged.connect(self._on_tree_change)
        main_lay.addWidget(self._tree, stretch=1)

        # ── coords group ──────────────────────────────────────────────────────
        self._coords_grp = QGroupBox("Coordinates")
        coords_lay = QVBoxLayout(self._coords_grp)
        coords_lay.setSpacing(2)

        p1_row = QHBoxLayout()
        self._p1_x = self._make_coord_spin()
        self._p1_y = self._make_coord_spin()
        p1_row.addWidget(QLabel("P1  X:"))
        p1_row.addWidget(self._p1_x)
        p1_row.addWidget(QLabel("Y:"))
        p1_row.addWidget(self._p1_y)
        coords_lay.addLayout(p1_row)

        p2_row = QHBoxLayout()
        self._p2_x = self._make_coord_spin()
        self._p2_y = self._make_coord_spin()
        p2_row.addWidget(QLabel("P2  X:"))
        p2_row.addWidget(self._p2_x)
        p2_row.addWidget(QLabel("Y:"))
        p2_row.addWidget(self._p2_y)
        coords_lay.addLayout(p2_row)

        pick_save_row = QHBoxLayout()
        self._pick_btn = QPushButton("Pick P1/P2 in 3D view")
        self._pick_btn.setCheckable(True)
        self._pick_btn.clicked.connect(self._toggle_pick)
        self._save_btn = QPushButton("Save")
        self._save_btn.setFixedWidth(55)
        self._save_btn.clicked.connect(self._save_coords)
        pick_save_row.addWidget(self._pick_btn, stretch=1)
        pick_save_row.addWidget(self._save_btn)
        coords_lay.addLayout(pick_save_row)

        self._pick_status = QLabel("")
        self._pick_status.setStyleSheet("color: #888;")
        coords_lay.addWidget(self._pick_status)

        self._coords_grp.setVisible(False)
        main_lay.addWidget(self._coords_grp)

        # ── run buttons ───────────────────────────────────────────────────────
        run_row = QHBoxLayout()
        self._run_all_btn = QPushButton("Run All")
        self._run_all_btn.clicked.connect(self._run_all)
        self._run_sel_btn = QPushButton("Run Selected")
        self._run_sel_btn.setEnabled(False)
        self._run_sel_btn.clicked.connect(self._run_selected)
        self._stop_btn = QPushButton("Stop")
        self._stop_btn.setEnabled(False)
        self._stop_btn.clicked.connect(self._stop_run)
        run_row.addWidget(self._run_all_btn)
        run_row.addWidget(self._run_sel_btn)
        run_row.addWidget(self._stop_btn)
        main_lay.addLayout(run_row)

        # ── log ───────────────────────────────────────────────────────────────
        self._log = QTextEdit()
        self._log.setReadOnly(True)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.TypeWriter)
        mono.setPointSize(8)
        self._log.setFont(mono)
        self._log.setMaximumHeight(150)
        main_lay.addWidget(self._log)

        # ── settings row ──────────────────────────────────────────────────────
        settings_grp = QGroupBox("Settings")
        settings_grp.setCheckable(True)
        settings_grp.setChecked(False)
        settings_lay = QHBoxLayout(settings_grp)
        self._cmd_edit = QLineEdit()
        self._cmd_edit.setPlaceholderText("/path/to/cloud2section")
        self._cmd_edit.setText(self._settings.get("cloud2section_cmd", _detect_c2s()))
        cmd_browse = QPushButton("…")
        cmd_browse.setFixedWidth(28)
        cmd_browse.clicked.connect(self._browse_cmd)
        save_settings_btn = QPushButton("Save")
        save_settings_btn.setFixedWidth(50)
        save_settings_btn.clicked.connect(self._save_settings_action)
        settings_lay.addWidget(QLabel("cloud2section:"))
        settings_lay.addWidget(self._cmd_edit, stretch=1)
        settings_lay.addWidget(cmd_browse)
        settings_lay.addWidget(save_settings_btn)
        main_lay.addWidget(settings_grp)

    # ── helpers ───────────────────────────────────────────────────────────────

    @staticmethod
    def _make_coord_spin() -> QDoubleSpinBox:
        s = QDoubleSpinBox()
        s.setRange(-99999, 99999)
        s.setDecimals(4)
        s.setSingleStep(0.01)
        s.setMinimumWidth(80)
        return s

    def _log_line(self, text: str):
        self._log.append(text)
        self._log.ensureCursorVisible()

    # ── project load ──────────────────────────────────────────────────────────

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open project", str(Path.home()),
            "TOML files (*.toml);;All files (*)"
        )
        if path:
            self._proj_edit.setText(path)
            self._do_load(Path(path))

    def _load(self):
        text = self._proj_edit.text().strip()
        if text:
            self._do_load(Path(text))

    def _do_load(self, path: Path):
        try:
            self._state = _load_project(path)
        except Exception as e:
            QMessageBox.critical(self, "Load error", str(e))
            return
        self._toml_path = path
        self._proj_edit.setText(str(path))
        self._populate_tree()
        self._log_line(f"Loaded {path.name}")
        self._settings["last_project"] = str(path)
        _save_settings(self._settings)

    def _populate_tree(self):
        if self._state is None:
            return
        self._tree.clear()
        self._coords_grp.setVisible(False)

        roots = {
            "facade":  QTreeWidgetItem(self._tree, [f"Facades ({len(self._state['facades'])})"]),
            "section": QTreeWidgetItem(self._tree, [f"Sections ({len(self._state['sections'])})"]),
            "plan":    QTreeWidgetItem(self._tree, [f"Plans ({len(self._state['plans'])})"]),
        }
        for r in roots.values():
            r.setExpanded(True)
            f = r.font(0)
            f.setBold(True)
            r.setFont(0, f)

        for i, sec in enumerate(self._state["facades"]):
            item = QTreeWidgetItem(roots["facade"], [sec["name"] or f"facade_{i}"])
            item.setData(0, Qt.UserRole, ("facade", i))

        for i, sec in enumerate(self._state["sections"]):
            item = QTreeWidgetItem(roots["section"], [sec["name"] or f"section_{i}"])
            item.setData(0, Qt.UserRole, ("section", i))

        for i, plan in enumerate(self._state["plans"]):
            item = QTreeWidgetItem(roots["plan"], [plan["name"] or f"plan_{i}"])
            item.setData(0, Qt.UserRole, ("plan", i))

    # ── tree selection ────────────────────────────────────────────────────────

    def _on_tree_change(self, current, _prev):
        if current is None:
            self._coords_grp.setVisible(False)
            self._run_sel_btn.setEnabled(False)
            return

        data = current.data(0, Qt.UserRole)
        if data is None:
            self._coords_grp.setVisible(False)
            self._run_sel_btn.setEnabled(False)
            return

        sec_type, idx = data
        self._run_sel_btn.setEnabled(True)

        if sec_type in ("facade", "section"):
            items = self._state[sec_type + "s"]
            if 0 <= idx < len(items):
                sec = items[idx]
                self._p1_x.setValue(sec["p1"][0])
                self._p1_y.setValue(sec["p1"][1])
                self._p2_x.setValue(sec["p2"][0])
                self._p2_y.setValue(sec["p2"][1])
            self._coords_grp.setVisible(True)
            self._pick_status.setText("")
            name = items[idx]["name"] if 0 <= idx < len(items) else ""
            self._run_sel_btn.setText(f"Run  {name}" if name else "Run Selected")
        else:
            self._coords_grp.setVisible(False)
            plans = self._state["plans"]
            name = plans[idx]["name"] if 0 <= idx < len(plans) else ""
            self._run_sel_btn.setText(f"Run  {name}" if name else "Run Selected")

    def _current_selection(self) -> Optional[tuple]:
        item = self._tree.currentItem()
        if item is None:
            return None
        return item.data(0, Qt.UserRole)

    # ── picking ───────────────────────────────────────────────────────────────

    def _toggle_pick(self, checked: bool):
        if checked:
            self._start_pick()
        else:
            self._cancel_pick()

    def _start_pick(self):
        if pycc is None:
            self._pick_status.setText("pycc not available outside CloudCompare")
            self._pick_btn.setChecked(False)
            return
        sel = self._current_selection()
        if sel is None or sel[0] not in ("facade", "section"):
            self._pick_btn.setChecked(False)
            return

        self._picking_item = self._tree.currentItem()
        self._pick_btn.setText("Cancel Pick")
        self._pick_status.setText("→ Click P1 in the 3D view…")
        self._p1_x.setStyleSheet("background: #fffacd;")
        self._p1_y.setStyleSheet("background: #fffacd;")
        self._p2_x.setStyleSheet("")
        self._p2_y.setStyleSheet("")

        self._picker = _PickListener(self._on_pick)
        self._picker.start()

    def _on_pick(self, n: int, x: float, y: float):
        if n == 1:
            self._p1_x.setValue(x)
            self._p1_y.setValue(y)
            self._p1_x.setStyleSheet("")
            self._p1_y.setStyleSheet("")
            self._p2_x.setStyleSheet("background: #fffacd;")
            self._p2_y.setStyleSheet("background: #fffacd;")
            self._pick_status.setText(
                f"P1 set: X={x:.4f}, Y={y:.4f}  →  Click P2 in the 3D view…"
            )
        elif n >= 2:
            self._p2_x.setValue(x)
            self._p2_y.setValue(y)
            self._p2_x.setStyleSheet("")
            self._p2_y.setStyleSheet("")
            self._pick_btn.setChecked(False)
            self._pick_btn.setText("Pick P1/P2 in 3D view")
            self._pick_status.setText(
                f"P2 set: X={x:.4f}, Y={y:.4f}  ✓  Click Save to write to TOML"
            )

    def _cancel_pick(self):
        if self._picker is not None:
            self._picker.stop()
            self._picker = None
        self._pick_btn.setText("Pick P1/P2 in 3D view")
        self._pick_status.setText("Pick cancelled.")
        for w in (self._p1_x, self._p1_y, self._p2_x, self._p2_y):
            w.setStyleSheet("")

    # ── save coords ───────────────────────────────────────────────────────────

    def _save_coords(self):
        if self._state is None or self._toml_path is None:
            return
        sel = self._current_selection()
        if sel is None or sel[0] not in ("facade", "section"):
            return
        sec_type, idx = sel
        items = self._state[sec_type + "s"]
        if not (0 <= idx < len(items)):
            return

        items[idx]["p1"] = [self._p1_x.value(), self._p1_y.value()]
        items[idx]["p2"] = [self._p2_x.value(), self._p2_y.value()]

        try:
            _write_toml(self._state, self._toml_path)
            self._pick_status.setText(
                f"Saved {items[idx]['name']}  →  {self._toml_path.name}"
            )
            self._log_line(f"Saved {items[idx]['name']} to {self._toml_path.name}")
        except Exception as e:
            QMessageBox.critical(self, "Save error", str(e))

    # ── run ───────────────────────────────────────────────────────────────────

    def _c2s_cmd(self) -> str:
        return self._cmd_edit.text().strip() or self._settings.get("cloud2section_cmd", "")

    def _build_subprocess_cmd(self, extra: list[str]) -> list[str]:
        c2s = self._c2s_cmd()
        if not c2s:
            return []
        base = ["cloud2section", "run", str(self._toml_path)] + extra
        if _IN_FLATPAK:
            return ["flatpak-spawn", "--host", c2s] + base[1:]
        return [c2s, "run", str(self._toml_path)] + extra

    def _run_all(self):
        self._launch([])

    def _run_selected(self):
        sel = self._current_selection()
        if sel is None:
            return
        sec_type, idx = sel
        key = sec_type + "s"
        items = self._state.get(key, [])
        if 0 <= idx < len(items):
            name = items[idx]["name"]
            self._launch(["--only", name])

    def _launch(self, extra: list[str]):
        if self._state is None or self._toml_path is None:
            self._log_line("No project loaded.")
            return
        if self._runner is not None and self._runner.isRunning():
            return

        cmd = self._build_subprocess_cmd(extra)
        if not cmd:
            self._log_line("cloud2section command not configured. Set it in Settings below.")
            return

        self._log_line(f"\n▶ {' '.join(cmd)}")
        self._runner = _RunWorker(cmd)
        self._runner.line_ready.connect(self._log_line)
        self._runner.done.connect(self._on_run_done)
        self._runner.start()

        self._run_all_btn.setEnabled(False)
        self._run_sel_btn.setEnabled(False)
        self._stop_btn.setEnabled(True)

    def _on_run_done(self, code: int):
        self._log_line(f"\n{'✓ Done' if code == 0 else f'✗ Exited with code {code}'}\n")
        self._run_all_btn.setEnabled(True)
        sel = self._current_selection()
        self._run_sel_btn.setEnabled(sel is not None)
        self._stop_btn.setEnabled(False)

    def _stop_run(self):
        if self._runner:
            self._runner.kill()

    # ── settings ──────────────────────────────────────────────────────────────

    def _browse_cmd(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select cloud2section executable",
            str(Path.home()), "Executables (*)"
        )
        if path:
            self._cmd_edit.setText(path)

    def _save_settings_action(self):
        self._settings["cloud2section_cmd"] = self._cmd_edit.text().strip()
        _save_settings(self._settings)
        self._log_line("Settings saved.")

    # ── restore last project on show ──────────────────────────────────────────

    def showEvent(self, event):
        super().showEvent(event)
        if self._state is None and self._settings.get("last_project"):
            p = Path(self._settings["last_project"])
            if p.exists():
                self._do_load(p)
