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

from .canvas import SideViewCanvas, TopViewCanvas, WorldTransform, preview_light_ink
from .geometry import rotated_rect_aabb
from .project import (
    BUILTIN_TEMPLATE_SENTINEL, CELL_SIZE_OPTIONS_MM, OWNER_LABEL_OPTIONS, PAPER_SIZE_OPTIONS,
    PLAN_TYPES, SCALE_OPTIONS, compute_drawing_numbers_from_lists, name_key,
)
from .layout import images_needing_tiles
from .projection import _DEFAULT_SURFACE_POINT_SIZE
from .theme import ThemeManager


# ── settings / path helpers ─────────────────────────────────────────────────

_THEME: Optional[ThemeManager] = None


def _theme_manager() -> Optional[ThemeManager]:
    """The app-wide light/dark ThemeManager, or None when MainWindow runs
    without gui.main() (tests)."""
    return _THEME


def _settings() -> QSettings:
    return QSettings("cloud2section", "cloud2section")


def _last_dir() -> str:
    """The folder last used in a file dialog (persists between sessions)."""
    return _settings().value("last_dir", str(Path.home()))


def _remember_dir(path: Path) -> None:
    """Store the folder of ``path`` as the last-used directory."""
    _settings().setValue("last_dir", str(Path(path).resolve().parent))


def _ensure_toml_suffix(path: str) -> Path:
    """Append .toml if the user (or the portal save dialog) didn't add it."""
    p = Path(path)
    if p.suffix.lower() != ".toml":
        p = p.with_name(p.name + ".toml")
    return p


def _same_cloud_files(cached: list[str], current: list[str],
                      base: Optional[Path]) -> bool:
    """True when two stored cloud-path lists reference the same files.

    Paths are compared *resolved against the TOML folder* (``base``), not as
    raw strings. Raw-string comparison invalidated the preview cache whenever
    the representation changed even though the files were identical — e.g. an
    absolute path re-saved as relative by v0.9, or the same relative path in a
    project opened from a different sync root (NAS mount vs Syncthing copy) —
    which forced a needless multi-GB cloud re-read to regenerate the preview.
    """
    def _norm(raw: str) -> str:
        p = Path(raw)
        if not p.is_absolute() and base is not None:
            p = base / p
        try:
            return str(p.resolve())
        except OSError:
            return str(p)

    return [_norm(r) for r in cached] == [_norm(r) for r in current]


def _section_letter_name(index: int) -> str:
    """0-based position -> "A - A", "B - B", ..., "Z - Z", "AA - AA", ...
    (spreadsheet-style column letters, so the sequence never runs out).

    Sections are auto-named this way by their position in the project's
    sections list (see MainWindow._relabel_sections_metadata_only) -- the
    literal "X - X" form is what freecad_macro._SECTION_LETTER_RE already
    matches to tag a section's letter on every floor plan, so this is the
    same convention users used to have to type by hand."""
    letters = ""
    n = index
    while True:
        n, rem = divmod(n, 26)
        letters = chr(65 + rem) + letters
        if n == 0:
            break
        n -= 1
    return f"{letters} - {letters}"


def _effective_slab(sec: dict, sec_type: str) -> tuple[float, float]:
    """Effective (w_front, w_back) for drawing a facade/section on the canvas.

    Facades: fixed display-only values matching the new (w=0 .. -inf) render
    model (v0.18.0) -- w_front/w_back/slab_depth on a facade are inert for
    rendering (see cli._vertical_bounds) and this function no longer reads
    them. Canvas.py's FacadeItem never actually draws a depth rectangle for
    sec_type=="facade" (only sections get one), so this return value has no
    visible effect today either way.
    Sections: unchanged -- 2 m front / 0 m behind by default, explicit
    values (including 0.0) honoured.
    """
    if sec_type == "facade":
        return 0.0, 0.0
    w_front = sec.get("w_front")
    if w_front is None:
        w_front = 2.0
    w_back = sec.get("w_back")
    if w_back is None:
        w_back = sec.get("slab_depth")
        w_back = w_back if w_back is not None else 0.0
    return float(w_front), float(w_back)


# ── subprocess spawning: killable process GROUPS, not just the direct child ────
#
# `cloud2section run --jobs 0` forks a ProcessPoolExecutor of worker processes
# (see cli.py) -- real OS children of the "python -m cloud2section run" process
# the GUI spawns via QProcess, NOT of the GUI itself. A plain QProcess.kill()
# only SIGKILLs that one direct child; any worker already mid-render at that
# moment is orphaned and keeps running to completion, writing its PNG to disk
# well after the user clicked Cancel (real report: "cancel doesn't really
# cancel, more images appear afterward"). By default a QProcess child shares
# the GUI's own process group (verified empirically -- it does NOT get a new
# one for free), so os.killpg() on that group would kill the GUI too.
#
# Fix: `_spawn_env()` sets an env var only GUI-launched subprocesses carry;
# `__main__.py` sees it and calls `os.setsid()` before running -- making that
# subprocess (and everything it later forks, since children inherit their
# parent's process group unless they change it themselves) the leader of a
# NEW process group, distinct from the GUI's own. `_kill_process_tree()` then
# targets that whole group. A plain terminal `python -m cloud2section run` is
# unaffected (env var unset -> no setsid), so interactive Ctrl+C still works
# exactly as before for direct CLI use.
_GUI_SUBPROCESS_ENV = "CLOUD2SECTION_GUI_SUBPROCESS"


def _spawn_env() -> QProcessEnvironment:
    env = QProcessEnvironment.systemEnvironment()
    env.insert(_GUI_SUBPROCESS_ENV, "1")
    return env


def _kill_process_tree(proc: QProcess) -> None:
    """Kill `proc` and, on POSIX, its whole process group (see above) --
    catches already-forked ProcessPoolExecutor workers a plain proc.kill()
    would orphan. Best-effort: a group that's already gone, or a platform
    without process groups, just falls back to the plain kill."""
    pid = proc.processId()
    if pid and hasattr(os, "killpg"):
        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass
    proc.kill()


_STREAM_PCT_RE = re.compile(r": streaming (\d+)%")


def _last_stream_percent(raw: str) -> int | None:
    """Extract the last `NAME: streaming NN%` line's percentage from one
    chunk of subprocess output (see `cli._stream_progress_echo`) -- shared
    by `_on_proc_output` (foreground generate) and `_bg_on_output`
    (background queue) to drive the status-bar activity bar determinately
    while a streaming render reports real progress. `None` if this chunk
    carries no such line (a fast in-memory job, or one that hasn't emitted
    a line yet)."""
    matches = _STREAM_PCT_RE.findall(raw)
    return int(matches[-1]) if matches else None


# ── TOML I/O ──────────────────────────────────────────────────────────────────

def _fmt_float(v: float, decimals: int = 4) -> str:
    return f"{v:.{decimals}f}"


# Point-cloud file types accepted by "Add point cloud" and window file drops.
_CLOUD_SUFFIXES = (".las", ".laz", ".e57")


def _unlink_render_artifacts(png_path: Path) -> None:
    """Best-effort delete of one render PNG plus its CAD-decode sidecars:
    `<stem>_cadtile_r*_c*.png` (see layout.compute_image_tiles, the lossless
    tile crops), plus the pre-tiling legacy `_cadview`/`_fcview`/`_dxfview`
    names so old sidecars don't become permanent orphans — deliberately
    duplicated from cli.py's copy (same policy as compute_image_tiles'
    budget constants)."""
    for victim in (png_path,
                   png_path.with_name(png_path.stem + "_cadview.png"),
                   png_path.with_name(png_path.stem + "_fcview.png"),
                   png_path.with_name(png_path.stem + "_dxfview.png")):
        try:
            victim.unlink(missing_ok=True)
        except OSError:
            pass
    try:
        for tile in png_path.parent.glob(f"{png_path.stem}_cadtile_r*_c*.png"):
            tile.unlink(missing_ok=True)
    except OSError:
        pass

# Apostrophe-style thousands separators seen in Swiss coordinate strings
# (map.geo.admin.ch uses U+2019, plain keyboards produce U+0027).
_THOUSANDS_SEP_RE = re.compile(r"['’`]")
_FLOAT_RE = re.compile(r"[-+]?\d+(?:\.\d+)?")


def _parse_lv95_coords(text: str):
    """Coordinates pasted/typed into one of the Site origin fields.

    Accepts one number, an "E N" pair, or an "E N altitude" triple in the
    common paste formats -- "2802006.9 1132282.5",
    "2'759'473.91, 1'190'848.12", "2753295.017,1179893.654,797.223" -- and
    returns (e, n, altitude) with None for anything it can't determine.
    Numbers are assigned by LV95 magnitude when unambiguous (E ≈ 2.4-2.9 M,
    N ≈ 1.0-1.4 M, any order; a leftover small number is the altitude), else
    positionally (E, N, altitude -- the conventional order)."""
    nums = [float(t) for t in _FLOAT_RE.findall(_THOUSANDS_SEP_RE.sub("", text))]
    if not nums:
        return None, None, None
    if len(nums) == 1:
        return nums[0], None, None

    def is_e(v):
        return 2_400_000.0 <= v <= 2_900_000.0

    def is_n(v):
        return 1_000_000.0 <= v <= 1_400_000.0

    e = n = alt = None
    rest = []
    for v in nums[:3]:
        if e is None and is_e(v):
            e = v
        elif n is None and is_n(v):
            n = v
        else:
            rest.append(v)
    if e is None and n is None:
        # Nothing LV95-shaped: fall back to positional assignment.
        e, n = nums[0], nums[1]
        alt = nums[2] if len(nums) > 2 else None
    elif rest:
        alt = rest[0]
    return e, n, alt


def _parse_meters(text: str):
    """A metres value with an optional unit suffix -- "593.4", "593.4m",
    "593.4 m ü. M." -- as float, or None when no number is present."""
    m = _FLOAT_RE.search(_THOUSANDS_SEP_RE.sub("", text))
    return float(m.group(0)) if m else None


def _write_toml(state: dict, path: Path) -> None:
    p = state.get("project") or {}
    lines: list[str] = [
        "[project]",
        f'name           = {repr(p.get("name", ""))}',
        f'output_dir     = {repr(p.get("output_dir", "sections"))}',
        f"cell_size      = {_fmt_float(p.get('cell_size', 0.005), 4)}",
        f"slab_depth     = {_fmt_float(p.get('slab_depth', 0.30), 4)}",
        f"n_voxel_layers = {p.get('n_voxel_layers', 64)}",
        f'render_mode    = {repr(p.get("render_mode", "xray"))}',
        f"point_size     = {p.get('point_size', 1)}",
    ]
    # padding has no GUI control; preserve a hand-edited value across saves.
    if p.get("padding"):
        lines.append(f"padding        = {_fmt_float(p['padding'], 4)}")
    # Transparent background (Project settings > Settings, v0.28.0 --
    # renamed "Generate transparent PNG" and moved from the Clouds panel in
    # v0.34.0): only emitted when set, so untouched projects gain no new
    # key, same as padding above.
    is_transparent = bool(p.get("transparent_background"))
    if is_transparent:
        lines.append("transparent_background = true")
    # Generate PNG for dark background (Project settings > Settings,
    # v0.35.0). Since v0.55.0, its own default TRACKS transparent_background
    # (see project.py's dark_background comment: an opaque render stays
    # dark-ink-on-white-paper, unaffected; only a transparent render
    # defaults to light ink, since that's the one polarity the live GPU
    # re-tint macro can reliably brighten) -- so only emitted when it
    # diverges from that implicit default, same minimal-diff principle as
    # transparent_background above. Omitting it when it MATCHES is safe
    # across a transparent_background flip too: on reload, from_toml
    # recomputes the same implicit default from whatever
    # transparent_background was just written, so a value that only ever
    # matched its own implicit default round-trips correctly either way.
    dark_out = bool(p.get("dark_background", is_transparent))
    if dark_out != is_transparent:
        lines.append(f"dark_background = {'true' if dark_out else 'false'}")
    # Create tiles for PNG (Project settings > Settings, v0.34.0, renamed +
    # default flipped to off in v0.35.0): only emitted when explicitly
    # turned ON, so an untouched/new project (which defaults to the old
    # single-image downsample) gains no new key.
    if p.get("tile_big_png"):
        lines.append("tile_big_png = true")
    # Print-page template + title-block fields: only emitted when set
    # (File > Project settings), so untouched projects gain no new keys.
    if p.get("page_template"):
        lines.append(f'page_template  = {repr(p["page_template"])}')
    if p.get("paper_size"):
        lines.append(f'paper_size     = {repr(p["paper_size"])}')
    if p.get("project_code"):
        lines.append(f'project_code   = {repr(p["project_code"])}')
    if p.get("project_title"):
        lines.append(f'project_title  = {repr(p["project_title"])}')
    if p.get("building_name"):
        lines.append(f'building_name  = {repr(p["building_name"])}')
    if p.get("project_street"):
        lines.append(f'project_street = {repr(p["project_street"])}')
    if p.get("project_town"):
        lines.append(f'project_town   = {repr(p["project_town"])}')
    if p.get("owner_name"):
        lines.append(f'owner_name     = {repr(p["owner_name"])}')
    if p.get("owner_address1"):
        lines.append(f'owner_address1 = {repr(p["owner_address1"])}')
    if p.get("owner_address2"):
        lines.append(f'owner_address2 = {repr(p["owner_address2"])}')
    if p.get("owner_label"):
        lines.append(f'owner_label    = {repr(p["owner_label"])}')
    if p.get("plan_type"):
        lines.append(f'plan_type      = {repr(p["plan_type"])}')
    if p.get("drawn_by"):
        lines.append(f'drawn_by       = {repr(p["drawn_by"])}')
    if p.get("drawn_date"):
        lines.append(f'drawn_date     = {repr(p["drawn_date"])}')
    if p.get("scale"):
        lines.append(f'scale          = {repr(p["scale"])}')
    # LV95 georeference of the project origin (Project settings > Site).
    if p.get("origin_e") is not None:
        lines.append(f"origin_e       = {_fmt_float(p['origin_e'], 3)}")
    if p.get("origin_n") is not None:
        lines.append(f"origin_n       = {_fmt_float(p['origin_n'], 3)}")
    if p.get("origin_elevation") is not None:
        lines.append(f"origin_elevation = {_fmt_float(p['origin_elevation'], 3)}")
    if p.get("north_deg"):
        lines.append(f"north_deg      = {_fmt_float(p['north_deg'], 2)}")
    lines.append("")
    for cloud in state.get("clouds", []):
        lines.append("[[clouds]]")
        lines.append(f'name = {repr(cloud.get("name", ""))}')
        lines.append(f'path = {repr(cloud.get("path", ""))}')
        lines.append("")
    for sec in state.get("facades", []):
        lines += _sec_lines(sec, "facades")
    for sec in state.get("sections", []):
        lines += _sec_lines(sec, "sections")
    for plan in state.get("plans", []):
        lines.append("[[plans]]")
        lines.append(f'name     = {repr(plan["name"])}')
        lines.append(f"z_bottom = {_fmt_float(plan['z_bottom'], 4)}")
        lines.append(f"z_top    = {_fmt_float(plan['z_top'], 4)}")
        for key in ("cell_size", "n_voxel_layers", "render_mode", "point_size"):
            if plan.get(key) is not None:
                v = plan[key]
                lines.append(f"{key:14s} = {repr(v) if isinstance(v, str) else v}")
        if plan.get("include_layout"):
            lines.append("include_layout = true")
        if plan.get("drawing_number") is not None:
            lines.append(f"drawing_number = {int(plan['drawing_number'])}")
        if plan.get("building"):
            lines.append(f"building       = {repr(plan['building'])}")
        lines += _clouds_line(plan.get("clouds"))
        lines += _cloud_point_sizes_line(plan.get("cloud_point_sizes"))
        lines.append("")
        for region in plan.get("regions", []):
            lines.append("[[plans.regions]]")
            lines.append(f'name     = {repr(region["name"])}')
            p1, p2 = region["points"]
            lines.append(f"points   = [[{_fmt_float(p1[0], 4)}, {_fmt_float(p1[1], 4)}], "
                          f"[{_fmt_float(p2[0], 4)}, {_fmt_float(p2[1], 4)}]]")
            lines.append(f"z_bottom = {_fmt_float(region['z_bottom'], 4)}")
            lines.append(f"z_top    = {_fmt_float(region['z_top'], 4)}")
            if region.get("angle_deg", 0.0):
                lines.append(f"angle_deg = {_fmt_float(region['angle_deg'], 4)}")
            lines.append("")
    path.write_text("\n".join(lines), encoding="utf-8")


def _clouds_line(clouds) -> list[str]:
    """Emit a `clouds = [...]` line for a per-section selection, or nothing for None."""
    if not clouds:
        return []
    return [f'clouds         = [{", ".join(repr(c) for c in clouds)}]']


def _cloud_point_sizes_line(sizes) -> list[str]:
    """Emit a `cloud_point_sizes = { name = px, ... }` line, or nothing if empty."""
    if not sizes:
        return []
    body = ", ".join(f"{k!r} = {v}" for k, v in sizes.items())
    return [f"cloud_point_sizes = {{ {body} }}"]


def _sec_lines(sec: dict, table: str) -> list[str]:
    lines = [f"[[{table}]]"]
    lines.append(f'name   = {repr(sec["name"])}')
    p1, p2 = sec["p1"], sec["p2"]
    lines.append(
        f"points = [[{_fmt_float(p1[0])}, {_fmt_float(p1[1])}], "
        f"[{_fmt_float(p2[0])}, {_fmt_float(p2[1])}]]"
    )
    for key, fmt_d in (("w_front", 4), ("w_back", 4), ("slab_depth", 4), ("cell_size", 4)):
        if sec.get(key) is not None:
            lines.append(f"{key:14s} = {_fmt_float(sec[key], fmt_d)}")
    for key in ("n_voxel_layers", "render_mode", "point_size", "cut_point_size"):
        if sec.get(key) is not None:
            v = sec[key]
            lines.append(f"{key:14s} = {repr(v) if isinstance(v, str) else v}")
    if sec.get("include_layout"):
        lines.append("include_layout = true")
    if sec.get("drawing_number") is not None:
        lines.append(f"drawing_number = {int(sec['drawing_number'])}")
    if sec.get("building"):
        lines.append(f"building       = {repr(sec['building'])}")
    lines += _clouds_line(sec.get("clouds"))
    lines += _cloud_point_sizes_line(sec.get("cloud_point_sizes"))
    lines.append("")
    return lines


def _load_state_from_toml(path: Path) -> dict:
    import tomllib
    with open(path, "rb") as f:
        data = tomllib.load(f)
    proj = data["project"]

    def _clouds(d: dict):
        sel = d.get("clouds")
        return [str(c) for c in sel] if sel else None

    def _cloud_point_sizes(d: dict):
        raw = d.get("cloud_point_sizes")
        return {str(k): int(v) for k, v in raw.items()} if raw else None

    def _sec(s: dict, strip_w_back: bool = False) -> dict:
        pts = s["points"]
        return {
            "name":           s["name"],
            "p1":             [float(pts[0][0]), float(pts[0][1])],
            "p2":             [float(pts[1][0]), float(pts[1][1])],
            "w_front":        s.get("w_front"),
            # Facades: old GUI versions wrote w_back on body-drag (now fixed).
            # Strip it on load so the CLI uses infinite depth by default.
            # Users who need explicit w_back can set it in the props form.
            "w_back":         None if strip_w_back else s.get("w_back"),
            "slab_depth":     s.get("slab_depth"),
            "cell_size":      s.get("cell_size"),
            "n_voxel_layers": s.get("n_voxel_layers"),
            "render_mode":    s.get("render_mode"),
            "point_size":     s.get("point_size"),
            "cut_point_size": s.get("cut_point_size"),
            "clouds":         _clouds(s),
            "cloud_point_sizes": _cloud_point_sizes(s),
            "include_layout": bool(s.get("include_layout", False)),
            "drawing_number": (int(s["drawing_number"]) if "drawing_number" in s else None),
            "building":       str(s.get("building", "")),
        }

    def _regions(p: dict) -> list:
        return [
            {
                "name":      str(r["name"]),
                "points":    [list(r["points"][0]), list(r["points"][1])],
                "z_bottom":  float(r["z_bottom"]),
                "z_top":     float(r["z_top"]),
                "angle_deg": float(r.get("angle_deg", 0.0)),
            }
            for r in p.get("regions", [])
        ]

    def _plan(p: dict) -> dict:
        return {
            "name":           p["name"],
            "z_bottom":       float(p["z_bottom"]),
            "z_top":          float(p["z_top"]),
            "cell_size":      p.get("cell_size"),
            "n_voxel_layers": p.get("n_voxel_layers"),
            "render_mode":    p.get("render_mode"),
            "point_size":     p.get("point_size"),
            "clouds":         _clouds(p),
            "cloud_point_sizes": _cloud_point_sizes(p),
            "include_layout": bool(p.get("include_layout", False)),
            "drawing_number": (int(p["drawing_number"]) if "drawing_number" in p else None),
            "building":       str(p.get("building", "")),
            "regions":        _regions(p),
        }

    # Clouds: new [[clouds]] tables, or a synthesized entry from legacy las_file.
    raw_clouds = data.get("clouds")
    if raw_clouds:
        clouds = [
            {"name": str(c["name"]), "path": str(c["path"])}
            for c in raw_clouds
        ]
    elif proj.get("las_file"):
        las = str(proj["las_file"])
        clouds = [{"name": Path(las).name, "path": las}]
    else:
        clouds = []

    # dark_background's own default tracks transparent_background when not
    # given explicitly -- see project.py's from_toml for the rationale
    # (only a transparent render's ink is ever live-retinted in FreeCAD).
    _transparent = bool(proj.get("transparent_background", False))
    return {
        "project": {
            "name":           proj.get("name", ""),
            "output_dir":     proj.get("output_dir", "sections"),
            "cell_size":      float(proj.get("cell_size", 0.005)),
            "slab_depth":     float(proj.get("slab_depth", 0.30)),
            "n_voxel_layers": int(proj.get("n_voxel_layers", 64)),
            "render_mode":    proj.get("render_mode", "xray"),
            "point_size":     int(proj.get("point_size", 1)),
            "padding":        float(proj.get("padding", 0.0)),
            "transparent_background": _transparent,
            "dark_background": bool(proj.get("dark_background", _transparent)),
            "tile_big_png":   bool(proj.get("tile_big_png", False)),
            "page_template":  proj.get("page_template", ""),
            "paper_size":     proj.get("paper_size", PAPER_SIZE_OPTIONS[0]),
            "project_code":   proj.get("project_code", ""),
            "project_street": proj.get("project_street", ""),
            "project_town":   proj.get("project_town", ""),
            "owner_name":     proj.get("owner_name", ""),
            "owner_address1": proj.get("owner_address1", ""),
            "owner_address2": proj.get("owner_address2", ""),
            "owner_label":    proj.get("owner_label", OWNER_LABEL_OPTIONS[0]),
            "project_title":  proj.get("project_title", ""),
            "building_name":  proj.get("building_name", ""),
            "plan_type":      proj.get("plan_type", PLAN_TYPES[0]),
            "drawn_by":       proj.get("drawn_by", ""),
            "drawn_date":     proj.get("drawn_date") or _today_ddmmyyyy(),
            "scale":          proj.get("scale", SCALE_OPTIONS[0]),
            "origin_e":       (float(proj["origin_e"])
                               if proj.get("origin_e") is not None else None),
            "origin_n":       (float(proj["origin_n"])
                               if proj.get("origin_n") is not None else None),
            "origin_elevation": (float(proj["origin_elevation"])
                                 if proj.get("origin_elevation") is not None else None),
            "north_deg":      float(proj.get("north_deg", 0.0)),
        },
        "clouds":   clouds,
        "facades":  [_sec(s, strip_w_back=True) for s in data.get("facades", [])],
        "sections": [_sec(s) for s in data.get("sections", [])],
        "plans":    [_plan(p) for p in data.get("plans", [])],
    }


def _today_ddmmyyyy() -> str:
    return QDate.currentDate().toString("dd/MM/yyyy")


def _default_state() -> dict:
    return {
        "project": {
            "name": "", "output_dir": "sections",
            "cell_size": 0.005, "slab_depth": 0.30, "n_voxel_layers": 64,
            "render_mode": "xray", "point_size": 1, "padding": 0.0,
            # transparent_background defaults ON for a brand-new GUI project
            # (Project settings > Settings tab) -- a deliberate divergence
            # from project.py's own False default, which stays untouched for
            # CLI-created/hand-edited TOMLs without the key. dark_background
            # is set explicitly True here too, matching (not diverging from)
            # from_toml's own transparent-implies-dark default rule (see
            # project.py) -- since transparent_background is True above,
            # dark_background would resolve to True anyway even if omitted;
            # tile_big_png matches its own universal default (False)
            # everywhere.
            "transparent_background": True,
            "dark_background": True,
            "tile_big_png": False,
            # Built-in ScanArc title-block template by default (see
            # project.BUILTIN_TEMPLATE_SENTINEL) -- a brand-new project gets
            # print pages ready to go without a trip to the Project Settings
            # dialog's "Use built-in" button. Per-element include_layout
            # still defaults False, so nothing prints until the user opts an
            # element in.
            "page_template": BUILTIN_TEMPLATE_SENTINEL,
            "paper_size": PAPER_SIZE_OPTIONS[0],
            "project_code": "", "project_street": "", "project_town": "",
            "owner_name": "", "owner_address1": "", "owner_address2": "",
            "owner_label": OWNER_LABEL_OPTIONS[0],
            "project_title": "", "building_name": "", "plan_type": PLAN_TYPES[0],
            "drawn_by": "", "drawn_date": _today_ddmmyyyy(), "scale": SCALE_OPTIONS[0],
            "origin_e": None, "origin_n": None, "origin_elevation": None,
            "north_deg": 0.0,
        },
        "clouds": [],
        "facades": [], "sections": [], "plans": [],
    }


# ── Cloud loader thread ────────────────────────────────────────────────────────

class _LoadInterrupted(Exception):
    """Cooperative-cancel sentinel for CloudLoader.run() -- deliberately NOT
    a subclass of InterruptedError (an OSError subclass): a real file-read
    failure inside the loop must still surface as an error, not be silently
    swallowed as "the user cancelled"."""


class CloudLoader(QThread):
    progress = pyqtSignal(int, str)
    ready    = pyqtSignal(object, tuple, object, tuple)
    error    = pyqtSignal(str)

    def __init__(self, las_files: list[Path], transform=None):
        super().__init__()
        # Accept a single Path for back-compat, but normally a list of clouds.
        self._las_files = [las_files] if isinstance(las_files, Path) else list(las_files)
        # project.Transform (or None) -- the world->local translate+rotate
        # resolved by MainWindow._resolve_cloud_transform, applied to every
        # streamed unit exactly like cli.run()'s render path (see
        # cli.CloudUnitReader).
        self._transform = transform

    def run(self):
        chunk_reader = None
        try:
            from .cli import _stream_units, CloudUnitReader
            from .projection import render_top_and_side_streaming

            chunk_reader = CloudUnitReader(transform=self._transform)

            # Streaming render: reads each unit once per pass (2 reads/unit
            # total for BOTH views together) and never holds more than one
            # unit's points resident at a time, so a very large project
            # doesn't need the whole cloud concatenated in memory (see
            # projection.render_top_and_side_streaming). More I/O than the
            # old whole-cloud-resident version, but bounded memory instead
            # of an OOM crash on a huge single cloud.
            #
            # A "unit" is usually one whole file, but `_stream_units`
            # splits a single huge E57 scan (a pre-merged/"unified" export --
            # one FILE, but hundreds of millions of points) into several
            # bounded chunks first: file-level streaming alone is a no-op
            # bound when the whole project IS one huge scan, which is what
            # OOM-killed the process on a real 944M-point single-scan file
            # (see CLAUDE.md known issues).
            #
            # This callback also doubles as the cooperative-cancel
            # checkpoint (see _cancel_load): render_top_and_side_streaming
            # calls it once per unit in both passes, so raising here bounds
            # the delay before this thread actually stops to roughly one
            # unit's read+process time -- NOT QThread.terminate(), which was
            # the real bug (forcibly killing a thread mid numpy/pye57 C call
            # can leave the GIL or an allocator lock held forever, hanging
            # the whole process -- not just this thread -- until it's force-
            # quit; this was reported as "interrupting an in-flight 350-scan
            # load freezes the app and it never recovers").
            def _progress(done, total):
                if self.isInterruptionRequested():
                    raise _LoadInterrupted()
                self.progress.emit(5 + int(90 * done / max(1, total)), "Rendering preview…")
            units = _stream_units(self._las_files)
            top_img, top_bounds, side_img, side_bounds = render_top_and_side_streaming(
                chunk_reader.load_xyz, units, cell_size=0.02, n_voxel_layers=64,
                progress_cb=_progress,
            )
            xu_min, xu_max, xv_min, xv_max = top_bounds
            su_min, su_max, sv_min, sv_max = side_bounds
            # Canonical "light" preview (white ink, density in alpha -- for a
            # dark background); that's also what gets cached. The canvas
            # tints it dark for the light theme (canvas.pil_to_pixmap).
            top_img = preview_light_ink(top_img)
            side_img = preview_light_ink(side_img)

            self.progress.emit(100, "Done.")
            self.ready.emit(
                top_img,  (xu_min, xu_max, xv_min, xv_max),
                side_img, (su_min, su_max, sv_min, sv_max),
            )
        except _LoadInterrupted:
            return   # cancelled cooperatively -- no ready/error, nothing to report
        except Exception as exc:
            self.error.emit(str(exc))
        finally:
            # A cancelled/errored load can leave one E57 reader open mid-scan.
            if chunk_reader is not None:
                chunk_reader.close()


class _PointCountWorker(QThread):
    """Background header-only point-count fetch for the Clouds panel (see
    MainWindow._point_count_label / _maybe_start_count_fetch). Reading a
    file header (E57 header XML parsing is not free) synchronously on the
    GUI thread for every cloud in the project would otherwise freeze the
    app for a moment each time the panel refreshes. This offloads that
    work; the panel shows '…' for a pending count until it resolves.

    Writes an entry (possibly None, for a header that failed to read) for
    EVERY path it's given -- a path left absent from the result dict would
    look identical to "never queried" and get silently re-queued forever."""
    done = pyqtSignal(dict)

    def __init__(self, paths: list[Path]):
        super().__init__()
        self._paths = list(paths)

    def run(self):
        from .cli import _cloud_point_count
        result: dict[str, Optional[int]] = {}
        for p in self._paths:
            if self.isInterruptionRequested():
                break
            result[str(p)] = _cloud_point_count(p) if p.exists() else None
        self.done.emit(result)


# ── Optional spin helpers ──────────────────────────────────────────────────────

_SPIN_DECIMALS = 2   # GUI display precision for metre fields


def _std_field(w):
    """Uniform field sizing so all inputs match width and align on both sides."""
    w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    w.setMinimumWidth(70)
    return w


def _add_clear_button(spin):
    """Add a small 'X' inside a spin box that resets it to blank (= default)."""
    icon = spin.style().standardIcon(QStyle.StandardPixmap.SP_LineEditClearButton)
    act = spin.lineEdit().addAction(icon, QLineEdit.ActionPosition.TrailingPosition)
    act.setToolTip("Clear this override → use the project default")
    act.triggered.connect(spin.reset_to_blank)


class _OptBlankMixin:
    """Shared blank-value handling for the optional spin boxes.

    The range minimum doubles as the blank sentinel: it sits below every valid
    value. A user edit that lands on the sentinel re-blanks the field, so the
    visual state and the stored state (None = project default) can never
    diverge — the failure mode of the old implementation, where e.g. typing 1
    into a spin whose minimum was 1 fired no valueChanged and silently stayed
    blank.

    While blank AND unfocused, the field shows the effective project-default
    value (set via `set_default_hint`) in grey, placeholder-style, instead of
    an empty box — so you can see what value actually applies without having
    to remember it. Clicking into the field blanks the display (ready to
    type); leaving it blank on focus-out brings the grey hint back. It is
    never a real, selectable value — only `get_optional()` -> None while it's
    showing.
    """

    def _init_blank(self, suffix: str):
        self._blank = True
        self._suffix = suffix
        self._default_hint = ""
        self._default_value = None
        self.setValue(self.minimum())
        if suffix:
            self.setSuffix(f" {suffix}")
        self.valueChanged.connect(self._on_value_changed)
        _add_clear_button(self)
        self._refresh_display()
        # A widget with its own palette (the ghost one) does NOT re-resolve
        # it on an app-wide palette change -- re-apply on every light/dark
        # switch instead.
        if _THEME is not None:
            _THEME.changed.connect(self._on_theme_changed)

    def _on_value_changed(self, v):
        self._blank = v == self.minimum()
        self._refresh_display()

    def _refresh_display(self):
        if self._blank and not self.hasFocus():
            # Unfocused & blank: grey placeholder showing the effective default.
            self.setSpecialValueText(self._default_hint)
            self._set_ghost(True)
        elif self._blank:
            # Focused & blank: a single space, not "" -- an empty
            # specialValueText falls through to displaying the raw sentinel
            # number (e.g. "-99999.00"), which is not what a blank field
            # should show while being typed into.
            self.setSpecialValueText(" ")
            self._set_ghost(False)
        else:
            self.setSpecialValueText("")
            self._set_ghost(False)

    def _on_theme_changed(self, _dark: bool):
        self._refresh_display()

    def _set_ghost(self, ghost: bool):
        # Built from the application's CURRENT palette each time (not one
        # captured at construction) so a live light/dark switch (theme.py)
        # never leaves a field stuck on the old scheme's colours. An empty
        # QPalette() resolves nothing, i.e. fully inherits again.
        if not ghost:
            self.setPalette(QPalette())
            return
        pal = QPalette()
        pal.setColor(QPalette.ColorRole.Text,
                     QApplication.palette().color(QPalette.ColorRole.PlaceholderText))
        self.setPalette(pal)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._refresh_display()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._refresh_display()

    def stepBy(self, steps):
        # Blank fields sit at the sentinel (self.minimum()), well below any
        # real value, so an arrow-key/spin-button press while blank used to
        # step from there (effectively a no-op going down, or landing far
        # from anything sensible going up) instead of from the default value
        # actually shown. Seed the real value first so the step lands right
        # next to the displayed default, same as if the user had typed it.
        if self._blank and self._default_value is not None:
            self.setValue(self._coerce(self._default_value))
        super().stepBy(steps)

    def stepEnabled(self):
        # Qt's default stepEnabled() disables the down arrow/key whenever
        # value() == minimum() -- which is exactly the blank state (the
        # sentinel IS the minimum), so a blank field could only ever be
        # stepped UP, never down, until something else (typing) unblanked it.
        # Force down-enabled while blank so stepBy above actually gets a
        # chance to run and seed the real value.
        flags = QAbstractSpinBox.StepEnabledFlag.StepNone
        if self.value() < self.maximum():
            flags |= QAbstractSpinBox.StepEnabledFlag.StepUpEnabled
        if self._blank or self.value() > self.minimum():
            flags |= QAbstractSpinBox.StepEnabledFlag.StepDownEnabled
        return flags

    def set_default_hint(self, text: str, value=None):
        """Update the placeholder text (and, for stepBy, the raw default
        value) shown while blank & unfocused."""
        self._default_hint = text
        self._default_value = value
        self._refresh_display()

    def set_value_or_blank(self, v):
        # Programmatic load: no valueChanged → the parent form's `changed`
        # signal stays quiet (loads must never mark the project dirty).
        self.blockSignals(True)
        self._blank = v is None
        self.setValue(self.minimum() if v is None else self._coerce(v))
        self.blockSignals(False)
        self._refresh_display()

    def reset_to_blank(self):
        """Clear the override → revert to the project default (blank field)."""
        self.set_value_or_blank(None)
        # The clear button is a user edit: propagate it to the parent form.
        self.valueChanged.emit(self.value())

    def get_optional(self):
        return None if self._blank else self.value()


class _OptSpin(_OptBlankMixin, QDoubleSpinBox):
    _coerce = staticmethod(float)

    def __init__(self, suffix="", parent=None):
        super().__init__(parent)
        self.setDecimals(_SPIN_DECIMALS); self.setRange(-99999, 99999); self.setSingleStep(0.1)
        self._init_blank(suffix)


class _OptSpinInt(_OptBlankMixin, QSpinBox):
    _coerce = staticmethod(int)

    def __init__(self, suffix="", parent=None, minimum=1):
        super().__init__(parent)
        # `minimum - 1` is the blank sentinel, so `minimum` itself (`_floor`)
        # is always a real, enterable value (e.g. cut_point_size needs 0 to be
        # real, to mean "disabled", so it's constructed with minimum=0 ->
        # sentinel -1). `_floor` is the lowest value a *user-driven* step can
        # ever reach; only `set_value_or_blank(None)` (the "X" clear button)
        # can put the field at the sentinel.
        self._floor = minimum
        self.setRange(minimum - 1, 9999)
        self._init_blank(suffix)

    def stepBy(self, steps):
        super().stepBy(steps)   # _OptBlankMixin: seeds from the default if blank
        if self.value() < self._floor:
            # Never let stepping walk past the floor into the sentinel -- e.g.
            # pressing down at 0 must stay at 0, not silently re-blank the field.
            self.setValue(self._floor)

    def stepEnabled(self):
        # Overrides _OptBlankMixin's version to gate on _floor instead of
        # minimum() -- minimum() is the sentinel (_floor - 1), which must stay
        # reachable only via the "X" clear button, never via stepping down.
        flags = QAbstractSpinBox.StepEnabledFlag.StepNone
        if self.value() < self.maximum():
            flags |= QAbstractSpinBox.StepEnabledFlag.StepUpEnabled
        if self._blank or self.value() > self._floor:
            flags |= QAbstractSpinBox.StepEnabledFlag.StepDownEnabled
        return flags


class _ReqCombo(QComboBox):
    """Combo with no blank row — always shows a concrete choice.

    `set_value(None, default)` (a legacy TOML entry without the key) falls
    back to the effective default the caller passes, so the combo always
    displays what will actually render; the next save then writes that
    choice out explicitly.
    """
    def __init__(self, choices, parent=None):
        super().__init__(parent)
        for c in choices:
            self.addItem(c)

    def set_value(self, v, default: str):
        self.setCurrentIndex(max(0, self.findText(v if v is not None else default)))


_RENDER_MODES = ["xray", "surface"]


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
        self.setFixedSize(360, 200)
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

        layout.addStretch()

        close_btn = QPushButton("Close")
        close_btn.clicked.connect(self.accept)
        layout.addWidget(close_btn, alignment=Qt.AlignmentFlag.AlignRight)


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
            "layout page (TOML: building). Leave empty to print nothing there.")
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
                + " — only one of them will be rendered/imported.")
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


class MainWindow(QMainWindow):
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
        if _THEME is not None:
            for canvas in (self._top_canvas, self._side_canvas):
                canvas.set_dark(_THEME.dark)
                _THEME.changed.connect(canvas.set_dark)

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

    def _populate_tree(self):
        self._block_tree_signals = True
        self._build_tree_roots()
        for i, sec in enumerate(self._state.get("facades", [])):
            ch = QTreeWidgetItem(self._tree_roots["facade"], [sec["name"] or f"facade_{i+1}"])
            ch.setData(0, Qt.ItemDataRole.UserRole, ("facade", i))
        for i, sec in enumerate(self._state.get("sections", [])):
            ch = QTreeWidgetItem(self._tree_roots["section"], [sec["name"] or f"section_{i+1}"])
            ch.setData(0, Qt.ItemDataRole.UserRole, ("section", i))
        for i, plan in enumerate(self._state.get("plans", [])):
            ch = QTreeWidgetItem(self._tree_roots["plan"], [plan["name"] or f"plan_{i+1}"])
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
        old_name = items[index].get("name", "")
        items[index]["name"] = new_name
        if old_name and old_name != new_name:
            if not self._try_rename_metadata_only(sec_type, old_name, new_name):
                # Full re-render path: the old name's PNG is now outdated —
                # drop it (entry + file) instead of leaving an orphan behind.
                self._drop_render_metadata(sec_type, old_name)
                self._bg_discard(old_name)
                self._bg_enqueue(new_name)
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
            return [(d.get("name", ""), bool(d.get("include_layout")), d.get("drawing_number"))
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
            [("facade", d.get("name")) for d in self._state.get("facades", [])]
            + [("section", d.get("name")) for d in self._state.get("sections", [])]
            + [("plan", d.get("name")) for d in self._state.get("plans", [])]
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
        self._bg_enqueue(plans[plan_index].get("name", ""))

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
        self._bg_enqueue(plans[plan_index].get("name", ""))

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

    def _name_conflicts(self, sec_type: str, index: int, name: str) -> list[str]:
        """Other facades/sections/plans whose name collides with `name`
        (project.name_key -- shared PNG / FreeCAD object namespace across
        all three kinds), as "facade 'nord'"-style descriptions."""
        if not name:
            return []
        key = name_key(name)
        out = []
        for kind in ("facade", "section", "plan"):
            for i, it in enumerate(self._state.get(kind + "s", [])):
                if (kind, i) == (sec_type, index):
                    continue
                other = it.get("name", "")
                if other and name_key(other) == key:
                    out.append(f"{self._KIND_LABEL[kind]} '{other}'")
        return out

    def _name_in_use_elsewhere(self, sec_type: str, index: int, name: str) -> bool:
        return bool(self._name_conflicts(sec_type, index, name))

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
            + ("The element was not renamed." if refused
               else "Please give this element a unique name."))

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
        self._bg_enqueue(plans[plan_index].get("name", ""))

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
        self._bg_enqueue(sec.get("name", ""))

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
        self._bg_enqueue(items[index].get("name", ""))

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
        self._bg_enqueue(plans[index].get("name", ""))

    # ── properties callbacks ──────────────────────────────────────────────────

    def _on_building_changed(self, sec_type: str):
        """Title-block Building field edited: pure print-page annotation,
        read from the TOML at macro-export time -- store it, no re-render."""
        if self._block_prop_signals or self._selected_key is None:
            return
        sel_type, index = self._selected_key
        items = self._state.get(sec_type + "s", [])
        if sel_type != sec_type or not (0 <= index < len(items)):
            return
        items[index]["building"] = self._props_for(sec_type)[0].building_edit.text().strip()
        self._mark_dirty()

    def _on_props_changed(self, sec_type: str):
        if self._block_prop_signals or self._selected_key is None:
            return
        sel_type, index = self._selected_key
        if sel_type != sec_type:
            return
        old_name = ""
        old_include = False
        if sec_type in ("facade", "section"):
            items = self._state.get(sec_type + "s", [])
            if not (0 <= index < len(items)):
                return
            old_name = items[index].get("name", "")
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
            old_name = plans[index].get("name", "")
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
        if old_name and old_name != new_name:
            # Renamed: old PNG name is obsolete -- unless another element
            # still carries that name (renaming one of a duplicate pair).
            if not self._name_in_use_elsewhere(sec_type, index, old_name):
                self._bg_discard(old_name)
        # Never render under a name another element already owns: the PNG
        # (and its sections.json entry) would overwrite that element's.
        if not self._name_in_use_elsewhere(sec_type, index, new_name):
            self._bg_enqueue(new_name)
        # Toggling include_layout shifts the drawing numbers of every element
        # after this one (and the 900+ shelf) — reconcile their cached PNG
        # filenames without re-rendering them (same bug class as a reorder;
        # the toggled element itself was just enqueued above anyway).
        if bool(d.get("include_layout")) != old_include:
            self._renumber_metadata_only()

    def _update_tree_label(self, sec_type: str, index: int, name: str):
        root = self._tree_roots.get(sec_type)
        if root and 0 <= index < root.childCount():
            self._block_tree_signals = True
            root.child(index).setText(0, name or f"{sec_type}_{index+1}")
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
            self._bg_enqueue(plans[plan_index].get("name", ""))

        # Group by type and delete each type's indices in descending order so
        # removing one doesn't shift the meaning of the others still queued.
        by_type: dict[str, list[int]] = {}
        for sec_type, index in other_keys:
            by_type.setdefault(sec_type, []).append(index)

        for sec_type, indices in by_type.items():
            items = self._state.get(sec_type + "s", [])
            canvas = self._top_canvas if sec_type != "plan" else self._side_canvas
            for index in sorted(set(indices), reverse=True):
                if not (0 <= index < len(items)):
                    continue
                name = items[index].get("name", "")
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
        self._bg_enqueue(new_item["name"])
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
        self._bg_enqueue(new_plan["name"])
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
        self._bg_enqueue(plan.get("name", ""))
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

    # ── cloud loading ──────────────────────────────────────────────────────────

    # ── preview cache (top/side X-ray PNGs in the sections folder) ──────────────

    def _output_dir(self) -> Optional[Path]:
        """Resolve the project's output (sections) folder, or None if unsaved."""
        if self._toml_path is None:
            return None
        out = self._state.get("project", {}).get("output_dir", "sections") or "sections"
        d = Path(out)
        if not d.is_absolute():
            d = self._toml_path.parent / d
        return d

    def _preview_cache_paths(self):
        """(top_png, side_png, meta_json) inside the sections folder, or None."""
        d = self._output_dir()
        if d is None:
            return None
        return d / "preview_top.png", d / "preview_side.png", d / "preview_meta.json"

    def _resolve_cloud_path(self, cloud: dict) -> Path:
        """Absolute path of one cloud, resolving a TOML-relative path."""
        base = self._toml_path.parent if self._toml_path else None
        p = Path(cloud.get("path", ""))
        if not p.is_absolute() and base is not None:
            p = base / p
        return p

    def _store_cloud_path(self, abs_path: Path) -> str:
        """Path string to persist for a cloud, relative to the TOML's folder.

        Uses ``..`` segments to reach clouds that live outside the TOML folder
        (the real layout keeps clouds in a sibling of the Cloud2Section folder,
        e.g. ``ProjectFolder/LidarAndDrawings/cloud/scan.laz`` while the TOML is
        under ``…/LidarAndDrawings/Cloud2SectionFolder/``). A *relative* path
        keeps the project portable: the same ProjectFolder synced to a different
        absolute root (NAS vs Syncthing on the laptop) still resolves its clouds
        as long as the internal folder structure is unchanged. Falls back to an
        absolute path only when no relative path exists (no TOML yet, or a
        different Windows drive).
        """
        if self._toml_path is None:
            return str(abs_path)
        try:
            return os.path.relpath(abs_path, self._toml_path.parent)
        except (ValueError, OSError):
            return str(abs_path)

    def _cloud_paths(self) -> list[Path]:
        """Resolved paths of every project cloud (relative to the TOML)."""
        return [self._resolve_cloud_path(c) for c in self._state.get("clouds", [])]

    def _missing_clouds(self) -> list[dict]:
        """Cloud entries whose resolved file does not exist on disk."""
        return [c for c in self._state.get("clouds", [])
                if not self._resolve_cloud_path(c).exists()]

    def _cloud_key(self) -> list[str]:
        """Ordered list of cloud path strings used to key the preview cache."""
        return [c.get("path", "") for c in self._state.get("clouds", [])]

    def _origin_key(self) -> list:
        """origin_e/n/elevation/north_deg, in one comparable list -- the
        other half of the preview cache's staleness key (see _cloud_key):
        a cloud set unchanged but a changed local origin/alignment rotation
        still means every cached preview pixel is wrong (see
        project.resolve_world_transform)."""
        proj = self._state.get("project", {})
        return [proj.get("origin_e"), proj.get("origin_n"),
                proj.get("origin_elevation"), float(proj.get("north_deg", 0.0))]

    def _save_preview_cache(self, top_img, top_bounds, side_img, side_bounds):
        paths = self._preview_cache_paths()
        if paths is None:
            return
        top_p, side_p, meta_p = paths
        try:
            meta_p.parent.mkdir(parents=True, exist_ok=True)
            top_img.save(top_p)
            side_img.save(side_p)
            meta = {
                "clouds":      self._cloud_key(),
                "origin":      self._origin_key(),
                "top_bounds":  [float(b) for b in top_bounds],
                "side_bounds": [float(b) for b in side_bounds],
            }
            meta_p.write_text(json.dumps(meta, indent=2))
            self._status.showMessage(f"Preview cached in {top_p.parent.name}/", 3000)
        except Exception as e:
            self._status.showMessage(f"Could not cache preview: {e}", 5000)

    def _load_preview_cache(self) -> bool:
        """Load the cached top/side preview into the canvases. True on success."""
        paths = self._preview_cache_paths()
        if paths is None:
            return False
        top_p, side_p, meta_p = paths
        if not (top_p.exists() and side_p.exists() and meta_p.exists()):
            return False
        try:
            from PIL import Image
            meta = json.loads(meta_p.read_text())
            # Stale cache (cloud set/order changed) → force a regenerate instead.
            # Compared as files resolved against the TOML folder, not as raw
            # strings, so opening the project from a different root (NAS vs
            # Syncthing) or migrating absolute → relative paths keeps the cache.
            cur = self._cloud_key()
            cached = meta.get("clouds")
            if cached is None and meta.get("las_file"):     # legacy single-cloud meta
                cached = [meta["las_file"]]
            base = self._toml_path.parent if self._toml_path else None
            if cached is not None and cur and not _same_cloud_files(cached, cur, base):
                return False
            # "origin" is absent in a cache written before this feature --
            # treat that as matching (no origin/rotation was ever in play),
            # same backward-compat stance as the cloud-key check above.
            cached_origin = meta.get("origin")
            if cached_origin is not None and cached_origin != self._origin_key():
                return False
            top_img = Image.open(top_p);  top_img.load()
            side_img = Image.open(side_p); side_img.load()
            tb, sb = meta["top_bounds"], meta["side_bounds"]
            top_tf  = WorldTransform(tb[0], tb[1], tb[2], tb[3], top_img.width,  top_img.height)
            side_tf = WorldTransform(sb[0], sb[1], sb[2], sb[3], side_img.width, side_img.height)
            self._top_canvas.set_image(top_img,  top_tf)
            self._side_canvas.set_image(side_img, side_tf)
            self._rebuild_canvas_items()
            return True
        except Exception as e:
            self._status.showMessage(f"Could not load cached preview: {e}", 5000)
            return False

    def _ensure_saved_location(self) -> bool:
        """Make sure the project has a TOML path, prompting for one if needed.

        Returns False if the user cancels.  Needed before generating a preview so
        the cache can be written into the project's sections folder.
        """
        if self._toml_path is not None:
            return True
        path, _ = QFileDialog.getSaveFileName(
            self, "Save project as…", _last_dir(), "TOML files (*.toml)"
        )
        if not path:
            return False
        self._toml_path = _ensure_toml_suffix(path)
        _remember_dir(self._toml_path)
        proj = self._state.setdefault("project", _default_state()["project"])
        if not proj.get("name"):
            proj["name"] = self._toml_path.stem
        self._update_title()
        return True

    # ── clouds panel ────────────────────────────────────────────────────────────

    def _point_count_label(self, cloud: dict) -> str:
        """'2.5 Mio.' point count from the file header (cached); '…' while a
        background fetch for it is pending/in-flight (see
        _maybe_start_count_fetch); '' if unknown (header read failed on an
        existing file). NEVER reads the file header itself on this (GUI)
        thread -- a cache miss is queued and returns a placeholder instead."""
        p = self._resolve_cloud_path(cloud)
        if not p.exists():
            return "missing"
        key = str(p)
        if key not in self._point_count_cache:
            self._point_count_pending.add(key)
            self._maybe_start_count_fetch()
            return "…"
        n = self._point_count_cache[key]
        if n is None:
            return ""
        return f"{n / 1e6:.1f} Mio.".replace(".0 ", " ")

    def _maybe_start_count_fetch(self):
        """Kick off a background header-read batch for whatever's queued in
        _point_count_pending, unless one is already running (its completion
        handler re-checks the pending set and starts another round if
        needed -- see _on_point_counts_ready)."""
        if not self._point_count_pending:
            return
        if self._count_worker_running():
            return
        paths = [Path(k) for k in self._point_count_pending]
        self._point_count_pending.clear()
        worker = _PointCountWorker(paths)
        self._count_worker = worker
        worker.done.connect(lambda counts, _w=worker: self._on_point_counts_ready(counts, _w))
        worker.finished.connect(worker.deleteLater)
        worker.start()

    def _on_point_counts_ready(self, counts: dict, worker):
        if worker is not self._count_worker:
            return   # stale batch (shouldn't happen -- only one runs at a time)
        self._count_worker = None
        self._point_count_cache.update(counts)
        self._refresh_cloud_point_count_labels(counts.keys())
        self._maybe_start_count_fetch()   # more may have queued while this batch ran

    def _refresh_cloud_point_count_labels(self, keys):
        """Update column 1 (point count) text in place for tree rows whose
        resolved path is in `keys`, WITHOUT a full _rebuild_cloud_panel() --
        a rebuild wipes the current selection, which would yank a cloud out
        from under a user mid right-click on it the moment a background
        count batch happens to land."""
        keys = set(keys)
        tree = self._cloud_tree
        for i in range(tree.topLevelItemCount()):
            item = tree.topLevelItem(i)
            data = item.data(0, Qt.ItemDataRole.UserRole)
            if not data or data[0] != "cloud":
                continue
            cloud = next((c for c in self._state.get("clouds", [])
                          if c.get("name") == data[1]), None)
            if cloud is not None and str(self._resolve_cloud_path(cloud)) in keys:
                item.setText(1, self._point_count_label(cloud))

    def _make_cloud_item(self, cloud: dict) -> QTreeWidgetItem:
        missing = not self._resolve_cloud_path(cloud).exists()
        it = QTreeWidgetItem([cloud.get("name", ""), self._point_count_label(cloud)])
        it.setData(0, Qt.ItemDataRole.UserRole, ("cloud", cloud.get("name")))
        it.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        color = QColor("#c0392b") if missing else QColor("#888888")
        it.setForeground(1, color)
        if missing:
            it.setForeground(0, color)
            it.setToolTip(0, f"File not found:\n{self._resolve_cloud_path(cloud)}")
        return it

    def _rebuild_cloud_panel(self):
        """Repopulate the clouds tree from state: one flat top-level leaf
        per project cloud."""
        tree = self._cloud_tree
        tree.blockSignals(True)
        tree.clear()
        for cloud in self._state.get("clouds", []):
            tree.addTopLevelItem(self._make_cloud_item(cloud))
        tree.blockSignals(False)
        self._refresh_props_clouds()
        # Cell size / transparent-background / tile-big-PNG sync now lives
        # in ProjectSettingsDialog.refresh() (v0.34.0) -- nothing to do here,
        # those controls no longer live in this panel.

    # ── clouds context menu (right-click: Re-link / Remove) ────────────────
    # Single individual cloud, a whole group (applies to every member), or
    # any multi-selection of either -- see _on_cloud_tree_context_menu.

    def _rows_to_clouds(self, rows: list[tuple[str, str]]) -> list[dict]:
        """Expand a (kind, name) tree selection to the underlying cloud
        dicts, de-duplicated, in project order."""
        out, seen = [], set()
        for _kind, name in rows:
            c = next((c for c in self._state.get("clouds", [])
                      if c.get("name") == name), None)
            if c is not None and id(c) not in seen:
                seen.add(id(c)); out.append(c)
        return out

    def _on_cloud_tree_context_menu(self, pos):
        tree = self._cloud_tree
        item = tree.itemAt(pos)
        if item is None:
            return
        if item not in tree.selectedItems():
            tree.clearSelection()
            item.setSelected(True)
            tree.setCurrentItem(item)
        rows = [it.data(0, Qt.ItemDataRole.UserRole) for it in tree.selectedItems()]
        rows = [r for r in rows if r]
        if not rows:
            return
        menu = QMenu(self)
        relink_act = menu.addAction("Re-link…")
        menu.addSeparator()
        remove_act = menu.addAction("Remove")
        chosen = menu.exec(tree.viewport().mapToGlobal(pos))
        if chosen is relink_act:
            self._relink_selection(rows)
        elif chosen is remove_act:
            self._remove_selection(rows)

    def _remove_selection(self, rows: list[tuple[str, str]]):
        affected_names = {name for _kind, name in rows}
        if not affected_names:
            return
        resp = QMessageBox.question(
            self, "Remove",
            f"Remove {len(affected_names)} cloud(s)?\n\n"
            "This only removes them from the project — the source files "
            "themselves are untouched.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return
        self._bg_cancel(requeue=True)   # in-flight renders used the old cloud set
        clouds = self._state.get("clouds", [])
        self._state["clouds"] = [c for c in clouds if c.get("name") not in affected_names]
        for grp in ("facades", "sections", "plans"):
            for item in self._state.get(grp, []):
                sel = item.get("clouds")
                if sel:
                    sel = [n for n in sel if n not in affected_names]
                    item["clouds"] = sel or None
        self._rebuild_cloud_panel()
        self._mark_dirty()
        if self._state.get("clouds"):
            self._save()
            # The cached preview may still show a removed cloud's data — refresh it.
            self._regenerate_preview()
        else:
            self._top_canvas.clear_image()
            self._side_canvas.clear_image()
            self._status.showMessage("No clouds", 3000)

    def _relink_selection(self, rows: list[tuple[str, str]]):
        """Re-link a single cloud (one-to-one file picker), or a multi-
        selection: pick the new location of the FIRST cloud, then re-link
        every other selected cloud to `<that folder>/<its own filename>`
        where a matching file exists -- so several relocated clouds can be
        re-pointed in one dialog instead of one at a time."""
        if len(rows) == 1 and rows[0][0] == "cloud":
            self._relink_cloud_dialog(rows[0][1])
            return
        clouds = self._rows_to_clouds(rows)
        if not clouds:
            return
        first = clouds[0]
        cur = self._resolve_cloud_path(first)
        start_dir = (str(cur.parent) if cur.parent.exists()
                     else (str(self._toml_path.parent) if self._toml_path else _last_dir()))
        path, _ = QFileDialog.getOpenFileName(
            self, f"Re-link '{first.get('name')}' — the chosen folder is reused for the rest",
            start_dir, "Point clouds (*.laz *.las *.e57);;All files (*)",
        )
        if not path:
            return
        chosen_path = Path(path)
        new_dir = chosen_path.parent
        _remember_dir(chosen_path)
        self._bg_cancel(requeue=True)   # in-flight renders used the old paths
        relinked, missing = 0, []
        for c in clouds:
            candidate = chosen_path if c is first else new_dir / self._resolve_cloud_path(c).name
            if candidate.exists():
                self._point_count_cache.pop(str(self._resolve_cloud_path(c)), None)
                c["path"] = self._store_cloud_path(candidate)
                self._point_count_cache.pop(str(candidate), None)
                relinked += 1
            else:
                missing.append(c.get("name", ""))
        self._rebuild_cloud_panel()
        self._mark_dirty()
        self._save()
        self._status.showMessage(f"Re-linked {relinked}/{len(clouds)} scan(s) to {new_dir}", 5000)
        if missing:
            shown = missing[:20]
            more = f"\n… and {len(missing) - 20} more" if len(missing) > 20 else ""
            QMessageBox.warning(
                self, "Some files not found",
                f"Re-linked {relinked}/{len(clouds)} scan(s).\n\n"
                "No matching file found in that folder for:\n"
                + "\n".join(f"• {n}" for n in shown) + more,
            )
        self._regenerate_preview()

    def _refresh_props_clouds(self):
        """Sync each props widget's 'Render from' rows to the cloud list --
        one row per project cloud (see _render_from_rows)."""
        rows = _render_from_rows(self._state)
        for w in (self._facade_props, self._section_props, self._plan_props):
            w.set_clouds(rows)
        self._reload_current_props()

    def _reload_current_props(self):
        """Re-load the selected item into its props form (restores checkbox state)."""
        if self._selected_key is None:
            return
        sec_type, index = self._selected_key
        items = self._state.get(sec_type + "s", [])
        if 0 <= index < len(items):
            self._load_props(sec_type, items[index])

    def _relink_cloud(self, name: str) -> bool:
        """Point the cloud called `name` at a new file (keeping its name).

        Opens a file picker; updates the cloud's stored path (relative to the TOML
        when possible) and invalidates the cached point count. Returns True if a new
        file was chosen, False if the picker was cancelled. Does not save or rebuild
        the panel — the caller does that once for a batch of re-links.
        """
        cloud = next((c for c in self._state.get("clouds", [])
                      if c.get("name") == name), None)
        if cloud is None:
            return False
        cur = self._resolve_cloud_path(cloud)
        start_dir = (str(cur.parent) if cur.parent.exists()
                     else (str(self._toml_path.parent) if self._toml_path
                           else _last_dir()))
        path, _ = QFileDialog.getOpenFileName(
            self, f"Re-link cloud '{name}'", start_dir,
            "Point clouds (*.laz *.las *.e57);;All files (*)",
        )
        if not path:
            return False
        new_path = Path(path)
        _remember_dir(new_path)
        self._bg_cancel(requeue=True)   # in-flight renders used the old path
        # Drop the stale point-count cache entry for the old location.
        self._point_count_cache.pop(str(cur), None)
        cloud["path"] = self._store_cloud_path(new_path)
        self._point_count_cache.pop(str(self._resolve_cloud_path(cloud)), None)
        return True

    def _relink_cloud_dialog(self, name: str):
        """Cogwheel-button handler: re-link a single cloud, then save."""
        if not self._relink_cloud(name):
            return
        self._rebuild_cloud_panel()
        self._mark_dirty()
        self._save()
        self._status.showMessage(f"Re-linked cloud '{name}' — rendering preview…")
        # The re-linked file's data may differ from what the cache shows.
        self._regenerate_preview()

    def _ensure_clouds_present(self) -> bool:
        """Verify every cloud file exists, offering to re-link any that are missing.

        Returns True if all clouds are present (possibly after re-linking), or
        False if the user declined or some remained missing — the caller should
        abort preview/image generation in that case.
        """
        missing = self._missing_clouds()
        if not missing:
            return True
        detail = "\n".join(f"• {c.get('name')}: {self._resolve_cloud_path(c)}"
                           for c in missing)
        resp = QMessageBox.question(
            self, "Point cloud(s) not found",
            "These point cloud files could not be found:\n\n" + detail +
            "\n\nWould you like to re-link them now?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if resp != QMessageBox.StandardButton.Yes:
            return False
        relinked_any = False
        for cloud in missing:
            if self._relink_cloud(cloud.get("name", "")):
                relinked_any = True
        if relinked_any:
            self._rebuild_cloud_panel()
            self._mark_dirty()
            self._save()
        still = self._missing_clouds()
        if still:
            QMessageBox.warning(
                self, "Still missing",
                "These clouds are still missing and cannot be processed:\n\n"
                + "\n".join(f"• {c.get('name')}" for c in still),
            )
            return False
        return True

    def _regenerate_preview(self):
        """Re-read all clouds and rebuild + re-cache the merged top/side preview."""
        if not self._state.get("clouds"):
            QMessageBox.information(
                self, "No cloud", "Add a point cloud first (the + button)."
            )
            return
        if not self._ensure_saved_location():
            return
        if not self._ensure_clouds_present():
            return
        self._save()
        self._start_cloud_load(self._cloud_paths())

    def _open_cloud_file(self):
        """Add cloud(s) to the project (the panel's 'Add point cloud' action)."""
        start_dir = str(self._toml_path.parent) if self._toml_path else _last_dir()
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Add point cloud", start_dir,
            "Point clouds (*.laz *.las *.e57);;All files (*)",
        )
        if not paths:
            return
        self._add_cloud_paths([Path(p) for p in paths])

    def _add_cloud_paths(self, las_paths: list[Path]):
        """Add cloud files to the project (file-picker or window file drop)."""
        if not las_paths:
            return
        _remember_dir(las_paths[0])

        # First add with no project yet: ask where to save the TOML so the preview
        # can be cached in its sections folder and paths can be made relative.
        if not self._ensure_saved_location():
            return

        # Check the mismatch BEFORE anything is appended/saved: catching it
        # only later, inside _regenerate_preview's _start_cloud_load call,
        # would still have written the offending cloud to the TOML by then
        # (self._save() below runs unconditionally) -- reopening the
        # project would hit the same wall again before the user ever reads
        # the warning. Declining the add here instead keeps the project in
        # its last-good state.
        from .cli import _cloud_frame_mismatch
        mismatch, _bboxes = _cloud_frame_mismatch(self._cloud_paths() + las_paths)
        if mismatch:
            QMessageBox.warning(
                self, "Cloud coordinate mismatch",
                f"{mismatch}. This cloud was NOT added.")
            return

        clouds = self._state.setdefault("clouds", [])
        added: list[str] = []
        for las_path in las_paths:
            stored = self._store_cloud_path(las_path)
            if any(Path(c.get("path", "")).name == las_path.name
                   and c.get("path") == stored for c in clouds):
                continue  # already present
            clouds.append({"name": self._unique_item_name("clouds", las_path.name),
                           "path": stored})
            added.append(clouds[-1]["name"])
        if not added:
            return
        self._bg_cancel(requeue=True)   # renders should now include the new clouds
        self._rebuild_cloud_panel()
        self._mark_dirty()
        self._save()
        label = f"'{added[0]}'" if len(added) == 1 else f"{len(added)} clouds"
        self._status.showMessage(f"Added cloud {label} — rendering preview…")
        # Adding a cloud makes the cached preview stale; there is no more manual
        # "Generate preview" button, so re-render it now.
        self._regenerate_preview()

    def _loader_running(self) -> bool:
        """True if self._loader is a live, running CloudLoader.

        Self-heals a stale reference: `_on_load_ready`/`_on_load_error`/
        `_cancel_load` all clear `self._loader` on their own paths, but this
        is deliberate defense in depth for this specific attribute -- an
        uncaught RuntimeError here ("wrapped C/C++ object of type
        CloudLoader has been deleted", raised when the underlying QThread
        was already destroyed via its own `finished -> deleteLater`) was a
        real reported crash: it surfaced inside `_bg_maybe_start`'s
        independent debounce-timer callback, unrelated to whatever the user
        was doing at the time, and took the whole app down with it (a
        Qt-level segfault immediately followed the Python exception)."""
        if self._loader is None:
            return False
        try:
            return self._loader.isRunning()
        except RuntimeError:
            self._loader = None
            return False

    def _count_worker_running(self) -> bool:
        """Same self-healing shape as `_loader_running`, for `_count_worker`
        (_PointCountWorker). Its own done-handler (`_on_point_counts_ready`)
        already clears the reference before `finished -> deleteLater` runs,
        so this shouldn't currently be reachable in the deleted state -- kept
        as defense in depth so a future edit to that handler doesn't
        reintroduce the exact crash class fixed for `_loader_running`."""
        if self._count_worker is None:
            return False
        try:
            return self._count_worker.isRunning()
        except RuntimeError:
            self._count_worker = None
            return False

    def _resolve_cloud_transform(self, las_paths: list[Path], bboxes=None):
        """(georeferenced, transform) for the current project + cloud
        paths -- mirrors cli.run()'s own georeference detection
        (project.is_georeferenced/resolve_world_transform) so the live
        preview renders in the same local frame the real render will use.
        `transform` is still returned (as the identity/rotation-only
        transform) even when `georeferenced` and no local zero is set yet
        -- callers must check `georeferenced` themselves and refuse to
        render in that case (see _start_cloud_load). `bboxes`, if given, is
        the `{str(path): bbox}` map `_start_cloud_load`'s own
        `_cloud_frame_mismatch` call already read -- reused here instead of
        re-reading every cloud header a second time (E57 header XML
        parsing is not free)."""
        from types import SimpleNamespace
        from .cli import _merge_cloud_bboxes
        from .project import is_georeferenced, resolve_world_transform
        bbox = _merge_cloud_bboxes(las_paths, bboxes)
        georeferenced = is_georeferenced(bbox)
        proj = self._state.get("project", {})
        ns = SimpleNamespace(
            origin_e=proj.get("origin_e"), origin_n=proj.get("origin_n"),
            origin_elevation=proj.get("origin_elevation"),
            north_deg=float(proj.get("north_deg", 0.0)),
        )
        return georeferenced, resolve_world_transform(ns, georeferenced)

    def _start_cloud_load(self, las_paths):
        # Non-modal (unlike Process all/selected): preview generation runs in
        # the background, same as the section-render queue -- the rest of the
        # GUI (drawing, editing, the tree) stays fully usable while it loads.
        # Progress shows ONLY in the status bar (_load_progress_bar/
        # _load_cancel_btn), never a popup dialog -- unlike a modal-ish
        # window sitting in front of everything, this can never get in the
        # way of editing Project settings mid-load (real user request).
        # A running loader is still a valid guard elsewhere (_run_generate,
        # _bg_maybe_start), so this can't race a foreground/queued render; the
        # check below just stops a second preview load from stacking.
        if self._loader_running():
            self._status.showMessage("A preview is already loading…", 3000)
            return
        if isinstance(las_paths, Path):
            las_paths = [las_paths]
        missing = [p for p in las_paths if not p.exists()]
        if missing:
            QMessageBox.warning(self, "File not found",
                                "\n".join(str(p) for p in missing))
            # No fresh render is coming -- see the identical comment on the
            # mismatch bail below, and _commit_align's own pre-existing
            # instance of this same drop.
            self._top_canvas.reset_preview_rotation()
            return
        from .cli import _cloud_frame_mismatch
        mismatch, bboxes = _cloud_frame_mismatch(las_paths)
        if mismatch:
            # Catches a mismatched-frame import (e.g. one georeferenced +
            # one local cloud) BEFORE it reaches _resolve_cloud_transform:
            # is_georeferenced() reads the UNION of a georeferenced and a
            # local cloud's bbox as "not georeferenced" (the union always
            # contains the origin), so translation silently no-ops and the
            # georeferenced cloud's raw millions-of-metres coordinates hit
            # the renderer unchanged -- a real user report, previously
            # surfaced only much later, and confusingly, as
            # projection.py's "Grid too large" once the merged extent
            # spanned the LV95-to-local gap.
            QMessageBox.warning(
                self, "Cloud coordinate mismatch",
                f"{mismatch}. In the Clouds panel, right-click whichever of "
                "the two doesn't belong in this project and choose Remove.")
            # A caller that just committed a rotation (_commit_align) left
            # the pixmap live-rotated as a stand-in for the fresh render
            # this bail just prevented -- dropping it here (rather than
            # only in _commit_align's own "no clouds" branch) means EVERY
            # caller of _start_cloud_load is covered, not just that one.
            self._top_canvas.reset_preview_rotation()
            return
        georeferenced, transform = self._resolve_cloud_transform(las_paths, bboxes)
        proj = self._state.get("project", {})
        if georeferenced and (proj.get("origin_e") is None or proj.get("origin_n") is None):
            # Refuse to render rather than preview garbage: a georeferenced
            # (CH1903+/LV95) cloud's raw coordinates are millions of metres
            # from the origin -- see project.is_georeferenced and
            # cli._apply_transform's float32-precision note.
            self._status.showMessage(
                "Georeferenced point cloud detected (CH1903+/LV95) -- enter "
                "a local zero in Project settings → Site before this cloud "
                "can be previewed.", 8000)
            return
        label = (las_paths[0].name if len(las_paths) == 1
                 else f"{len(las_paths)} clouds")
        self._status.showMessage(f"Loading {label}…")
        loader = CloudLoader(las_paths, transform=transform)
        self._loader = loader
        # Every slot below takes the emitting `loader` and checks it's still
        # `self._loader` before touching anything -- a cancelled/interrupted
        # loader (see _cancel_load) keeps running until its next per-file
        # checkpoint and can still emit one more signal after being detached;
        # without this guard a stale signal from it could stomp state a
        # newer load (or "Loading cancelled") already established.
        loader.progress.connect(lambda pct, msg, _ldr=loader:
                                 self._on_load_progress(pct, msg, _ldr))
        loader.ready.connect(lambda ti, tb, si, sb, _lbl=label, _ldr=loader:
                              self._on_load_ready(ti, tb, si, sb, _lbl, _ldr))
        loader.error.connect(lambda msg, _lbl=label, _ldr=loader:
                              self._on_load_error(msg, _lbl, _ldr))
        loader.finished.connect(loader.deleteLater)
        loader.start()

        # Progress shows only in the status bar (no popup dialog) -- unlike
        # Process (generate), a preview load must never get in the way of
        # editing Project settings or anything else while a large scan
        # group loads (real user request).
        self._load_progress_bar.setValue(0)
        self._load_progress_bar.setVisible(True)
        self._load_cancel_btn.setVisible(True)

    def _on_load_cancel_clicked(self):
        reply = QMessageBox.question(
            self, "Cancel", "Cancel the current load?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply == QMessageBox.StandardButton.Yes:
            self._cancel_load()

    def _cancel_load(self):
        if self._loader_running():
            # Cooperative cancel ONLY -- do NOT QThread.terminate()+wait()
            # here. Forcibly killing a thread mid numpy/pye57 C call is
            # unsafe: the interpreter can lose track of a lock (the GIL
            # itself, or a heap allocator lock) that thread happened to be
            # holding, hanging the WHOLE process forever (not just this
            # thread) until force-quit -- a real reported bug ("interrupting
            # an in-flight 350-scan load freezes the app and it never
            # recovers") -- and in a harsher case can instead corrupt
            # interpreter state and crash later on an unrelated repaint.
            # requestInterruption() is checked once per file in both of
            # CloudLoader's passes (see its _progress callback), so this
            # thread stops on its own within roughly one file's read+process
            # time. We don't block waiting for that: detach immediately so
            # the GUI stays responsive, and its `ready`/`error`/`progress`
            # signals are ignored once detached (see the loader-identity
            # check in each handler below) since a few more per-file
            # checkpoints can still elapse before it actually exits.
            self._loader.requestInterruption()
            self._loader = None
        self._load_progress_bar.setVisible(False)
        self._load_cancel_btn.setVisible(False)
        self._status.showMessage("Loading cancelled", 3000)

    def _on_load_progress(self, pct: int, msg: str, loader: "CloudLoader" = None):
        if loader is not None and loader is not self._loader:
            return   # stale tick from a cancelled/replaced loader
        self._load_progress_bar.setValue(pct)
        # The bar itself already shows the percentage (Qt's default "%p%"
        # overlay) -- the status text only needs the stage description, or
        # the two ends of the bar were showing the same number twice.
        self._status.showMessage(msg)

    def _on_load_ready(self, top_img, top_bounds, side_img, side_bounds,
                        label: str, loader: "CloudLoader" = None):
        if loader is not None and loader is not self._loader:
            return   # stale result from a cancelled/replaced loader
        # This loader is about to finish (ready/error are its last signals --
        # see CloudLoader.run()), which fires its own `finished ->
        # deleteLater` connection (_start_cloud_load) and schedules the
        # underlying C++ QThread for destruction. `self._loader` must be
        # cleared here too, or a later _bg_maybe_start() (the background
        # render queue's debounce timer, run independently of any user
        # action) touches `self._loader.isRunning()` on an already-deleted
        # object -- a real reported crash: "RuntimeError: wrapped C/C++
        # object of type CloudLoader has been deleted" raised from inside a
        # Qt timer callback, immediately followed by a hard segfault in Qt
        # itself. _cancel_load already clears it on the cancel path; this is
        # the missing normal-completion path.
        self._loader = None
        self._load_progress_bar.setVisible(False)
        self._load_cancel_btn.setVisible(False)
        xu_min, xu_max, xv_min, xv_max = top_bounds
        su_min, su_max, sv_min, sv_max = side_bounds
        top_tf  = WorldTransform(xu_min, xu_max, xv_min, xv_max, top_img.width,  top_img.height)
        side_tf = WorldTransform(su_min, su_max, sv_min, sv_max, side_img.width, side_img.height)
        self._top_canvas.set_image(top_img,  top_tf)
        self._side_canvas.set_image(side_img, side_tf)
        self._rebuild_canvas_items()
        self._regen_act.setEnabled(True)
        self._align_act.setEnabled(True)
        self._status.showMessage(f"Preview ready: {label}", 4000)
        # Cache the rendered preview into the sections folder for fast reopen.
        self._save_preview_cache(top_img, top_bounds, side_img, side_bounds)
        # A running loader blocks the background render queue -- elements
        # drawn/edited during the (possibly minutes-long, non-modal) preview
        # load sat in _bg_dirty with nothing retrying once the loader was
        # done. Kick the queue now that it's unblocked.
        self._bg_maybe_start()

    def _on_load_error(self, msg: str, label: str, loader: "CloudLoader" = None):
        if loader is not None and loader is not self._loader:
            return   # stale error from a cancelled/replaced loader
        # See _on_load_ready's comment: this loader is finishing too (its
        # last signal), so clear the reference here as well.
        self._loader = None
        self._load_progress_bar.setVisible(False)
        self._load_cancel_btn.setVisible(False)
        self._status.showMessage(f"Error loading {label}", 5000)
        QMessageBox.critical(self, "Cloud load error", msg)
        self._bg_maybe_start()      # same unblock as _on_load_ready

    # ── generate ──────────────────────────────────────────────────────────────

    def _set_generating(self, generating: bool):
        """Disable starting another render/export while one (foreground
        "Process all/selected") is already running -- NOT the editing
        surface. Rendering is a background system (real user request): the
        canvas/parameters panel/tree stay fully live during a foreground
        generate, exactly like they already do during the background
        auto-render queue (which never calls this at all). This is safe,
        not just cosmetic -- `_on_proc_done`'s `_run_launch_dirty`
        reconciliation already exists specifically to handle "a name edited
        again while this run was still in flight" correctly."""
        self._gen_all_act.setEnabled(not generating)
        self._gen_sel_act.setEnabled(not generating and self._selected_key is not None)
        has_cloud = bool(self._state.get("clouds"))
        self._regen_act.setEnabled(not generating and has_cloud)
        self._align_act.setEnabled(not generating and has_cloud)
        self._set_exporting(generating)

    def _generate_all(self):
        # "Process all" is the natural place for parallel rendering: it's the
        # slow, whole-project run, and jobs=0 (auto, capped at 4 -- see
        # cli.run's --jobs) is the CLI's own conservative default for exactly
        # this. "Process selected" stays sequential -- usually 1-2 items,
        # where parallelism buys little and the background queue (which also
        # stays sequential, being far less time-constrained) already covers
        # the common single-item case.
        self._run_generate(["--jobs", "0"])

    def _generate_selected(self):
        if self._selected_key is None:
            return
        st, idx = self._selected_key
        items = self._state.get(st + "s", [])
        if 0 <= idx < len(items):
            name = items[idx].get("name", "")
            if name:
                self._run_generate(["--only", name])

    def _run_generate(self, extra: list[str]):
        if self._toml_path is None:
            QMessageBox.warning(self, "No project", "Save the project first.")
            return
        if self._loader_running():
            QMessageBox.warning(self, "Loading", "Wait for the cloud to finish loading.")
            return
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            return
        if not self._ensure_clouds_present():
            return
        # Foreground wins: kill any background batch (its names requeue and are
        # cleared again in _on_proc_done for whatever this run covers).
        self._bg_cancel(requeue=True)
        self._save()
        # Snapshot exactly what's dirty as of the state _save() just wrote --
        # this run's render can only possibly reflect edits up to this point.
        # _on_proc_done uses this to avoid clearing the dirty flag for a name
        # edited again while this run was still in flight (that edit's PNG
        # was never rendered by this run, so it must stay dirty afterward).
        self._run_launch_dirty = set(self._bg_dirty)
        self._log_win.milestone_start(
            "generate", f"▶ cloud2section run {self._toml_path.name} {' '.join(extra)}")
        self._proc = QProcess()
        self._proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._proc.setProcessEnvironment(_spawn_env())   # see _kill_process_tree
        self._proc.readyReadStandardOutput.connect(self._on_proc_output)
        self._proc.finished.connect(self._on_proc_done)
        self._proc.errorOccurred.connect(self._on_proc_error)
        # Run the CLI via the current interpreter (`python -m cloud2section`).
        # sys.executable always exists and can import the package; the console-
        # script path is install-specific (/app/bin in Flatpak, .venv/bin in dev)
        # and starting a missing binary fails *without* a finished() signal,
        # which silently hung the progress dialog forever.
        # --no-macro: Process (all/selected) only renders PNGs now -- the macro
        # is regenerated on demand via Export > Export FreeCAD Macro, same as
        # the background render queue already does.
        self._proc.start(sys.executable,
                         ["-m", "cloud2section", "run", str(self._toml_path),
                          "--no-macro"] + extra)
        self._set_generating(True)

        label = extra[extra.index("--only") + 1] if "--only" in extra else "all sections"
        self._status.showMessage(f"Generating {label}…")
        self._activity_progress_bar.setRange(0, 0)   # indeterminate until a
        self._activity_progress_bar.setVisible(True)  # streaming job reports %
        self._activity_cancel_btn.setVisible(True)

    def _on_activity_cancel_clicked(self):
        """Click target for `_activity_cancel_btn`, shared by the three
        activities that use it (foreground generate, background queue,
        export) -- dispatches to whichever is actually running. Same
        confirm-then-cancel pattern as the loading pair's
        `_on_load_cancel_clicked`."""
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            what = "generate"
        elif self._bg_running():
            what = "background render"
        elif self._export_proc and self._export_proc.state() != QProcess.ProcessState.NotRunning:
            what = "export"
        else:
            return
        reply = QMessageBox.question(
            self, "Cancel", f"Cancel the current {what}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        if what == "generate":
            self._cancel_generate()
        elif what == "background render":
            self._bg_cancel(requeue=True)   # hides the activity pair itself
        else:
            self._cancel_export()

    def _hide_activity_bar(self):
        self._activity_progress_bar.setVisible(False)
        self._activity_cancel_btn.setVisible(False)

    def _cancel_generate(self):
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            # Disconnect first (same as _bg_cancel) -- otherwise the kill's
            # eventual finished()/errorOccurred() still fires _on_proc_done
            # with a nonzero exit code, misreporting this deliberate cancel
            # as "Exited N" and running its cleanup a second time.
            for sig in (self._proc.finished, self._proc.errorOccurred,
                        self._proc.readyReadStandardOutput):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            _kill_process_tree(self._proc)
        self._hide_activity_bar()
        self._set_generating(False)
        self._log_win.milestone_end("generate", "✗ Cancelled")

    def _on_proc_output(self):
        raw = bytes(self._proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        self._log_win.append(raw)
        pct = _last_stream_percent(raw)
        if pct is not None:
            self._activity_progress_bar.setRange(0, 100)
            self._activity_progress_bar.setValue(pct)

    def _on_proc_done(self, code: int, _):
        self._log_win.milestone_end("generate", '✓ Done' if code == 0 else f'✗ Exited {code}')
        self._set_generating(False)
        self._hide_activity_bar()
        # A successful render brings the rendered names up to date for the
        # background queue: --only names, or everything when none were given.
        # Only clear names that were ALREADY dirty when this run launched
        # (_run_launch_dirty) -- a name edited again (re-enqueued) while the
        # run was still in flight was not reflected in this run's output (the
        # subprocess reads the TOML as of the _save() at launch time), so it
        # must stay dirty for the background queue to pick up afterward.
        # Clearing it unconditionally here was the bug: an edit made during a
        # long "Process all" run used to be silently lost -- marked dirty,
        # then wiped the moment the run finished, with no re-render ever
        # happening for it.
        if code == 0 and self._proc is not None:
            args = self._proc.arguments()
            only_names = {args[i + 1] for i, a in enumerate(args)
                          if a == "--only" and i + 1 < len(args)}
            covered = (only_names & self._run_launch_dirty) if only_names \
                else self._run_launch_dirty
            self._bg_dirty -= covered
            self._bg_failed -= covered
            # Same deferred reconcile as _bg_on_done: a reorder made during
            # this run was skipped by _renumber_metadata_only.
            self._renumber_metadata_only()
        # Chain into the export the user asked for before rendering.
        pending, self._pending_export = self._pending_export, None
        if pending is not None and code == 0:
            self._run_export(pending, precheck_done=True)
        elif code == 0 and self._maybe_offer_tiling():
            # This run already wrote the .FCMacro without tiles -- rewrite
            # it now that tiling is on (pure sections.json transform, fast).
            self._run_export("macro", precheck_done=True)
        # Resume the background queue for anything still dirty.
        if self._bg_dirty:
            self._bg_maybe_start()

    def _on_proc_error(self, err):
        # FailedToStart is the only error not followed by finished(), so it is
        # the one that would otherwise leave the status-bar bar stuck forever.
        # Other errors (crash, etc.) still emit finished() and are cleaned up
        # there.
        if err != QProcess.ProcessError.FailedToStart:
            return
        self._log_win.milestone_end("generate", "✗ Could not start the cloud2section CLI.")
        self._set_generating(False)
        self._hide_activity_bar()
        QMessageBox.critical(
            self, "Generation failed",
            "Could not start the cloud2section CLI subprocess.\n\n"
            f"Command: {sys.executable} -m cloud2section run …",
        )

    # ── background render queue ───────────────────────────────────────────────
    # A few seconds after a facade/section/plan is drawn or edited, its PNG is
    # re-rendered by a background `run --no-macro --only …` subprocess, so the
    # images are (mostly) ready by the time the user exports.  The batch runs
    # from a hidden shadow TOML snapshot (same folder → relative output_dir and
    # cloud paths resolve identically), so the user's project file is only ever
    # written on explicit save, and --no-macro keeps every export artifact
    # untouched by unsaved state.  The UI stays fully live (no _set_generating);
    # a foreground Process run always wins (_bg_cancel with requeue).

    def _bg_enqueue(self, name: str):
        """Mark one element's PNG out of date and (re)arm the debounce timer."""
        if not name:
            return
        self._bg_dirty.add(name)
        self._bg_failed.discard(name)      # an edit re-arms a held name
        self._bg_timer.start()

    def _bg_discard(self, name: str):
        self._bg_dirty.discard(name)
        self._bg_failed.discard(name)

    def _bg_running(self) -> bool:
        return bool(self._bg_proc and
                    self._bg_proc.state() != QProcess.ProcessState.NotRunning)

    def _bg_maybe_start(self):
        """Start a background batch if nothing blocks it. Silent on every
        guard (never a dialog from a timer); the dirty set survives skips.

        Transient guards (loader / foreground / export / batch still running)
        re-arm the debounce timer so the queue retries by itself once the
        blocker ends -- the completion handlers (_on_load_ready,
        _on_proc_done, _bg_on_done, _on_export_done) also kick it directly.
        Before this, a skip while the non-modal preview loader ran was never
        retried at all: elements drawn during a long cloud load just sat
        dirty forever (reported as "auto render not working for new
        elements"). Persistent guards (no TOML / no clouds) do NOT re-arm --
        they only clear via a user action, which retries anyway."""
        if (self._bg_running()
                or self._loader_running()
                or (self._proc and
                    self._proc.state() != QProcess.ProcessState.NotRunning)
                or (self._export_proc and
                    self._export_proc.state() != QProcess.ProcessState.NotRunning)):
            if self._bg_dirty:
                self._bg_timer.start()
            return
        if self._toml_path is None:
            return
        if not self._state.get("clouds") or self._missing_clouds():
            return
        valid = set(self._element_names())
        names = sorted((self._bg_dirty - self._bg_failed) & valid)
        if not names:
            return

        shadow = self._toml_path.parent / f".{self._toml_path.stem}.autogen.toml"
        try:
            _write_toml(self._state, shadow)
        except OSError:
            return
        self._bg_shadow = shadow

        argv = ["-m", "cloud2section", "run", str(shadow), "--no-macro"]
        for n in names:
            argv += ["--only", n]
        self._bg_inflight = set(names)
        self._bg_dirty -= self._bg_inflight
        self._bg_progress = 0          # per-batch "(i/N)" status-bar counter
        self._log_win.milestone_start(
            "background",
            f"▶ (background) cloud2section run --no-macro "
            f"--only {' --only '.join(names)}")
        self._status.showMessage(
            f"Rendering in background: {', '.join(names)}…")
        self._activity_progress_bar.setRange(0, 0)   # indeterminate until a
        self._activity_progress_bar.setVisible(True)  # streaming job reports %
        self._activity_cancel_btn.setVisible(True)
        self._bg_proc = self._bg_spawn(argv)

    def _bg_spawn(self, argv: list[str]) -> QProcess:
        """Create and start the queue's QProcess (overridable for tests)."""
        proc = QProcess()
        proc.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        proc.setProcessEnvironment(_spawn_env())   # see _kill_process_tree
        proc.readyReadStandardOutput.connect(self._bg_on_output)
        proc.finished.connect(self._bg_on_done)
        proc.errorOccurred.connect(self._bg_on_error)
        proc.start(sys.executable, argv)
        return proc

    def _bg_on_output(self):
        if self._bg_proc is None:
            return
        raw = bytes(self._bg_proc.readAllStandardOutput()
                    ).decode("utf-8", errors="replace")
        self._log_win.append(raw)
        # The CLI's sequential loop echoes "  ▸ rendering <name> …" as each
        # job starts (flushed per line) -- surface that in the status bar so
        # the user can see what the queue is doing without opening the Log.
        total = len(self._bg_inflight)
        for m in re.finditer(r"▸ rendering (.+?) …", raw):
            self._bg_progress += 1
            self._status.showMessage(
                f"Background render: {m.group(1)} "
                f"({min(self._bg_progress, total)}/{total})…")
            self._activity_progress_bar.setRange(0, 0)   # reset to "busy"
        pct = _last_stream_percent(raw)
        if pct is not None:
            self._activity_progress_bar.setRange(0, 100)
            self._activity_progress_bar.setValue(pct)

    def _bg_on_done(self, code: int, _status=None):
        # Hide unconditionally, not just when nothing is left dirty:
        # _bg_maybe_start() below can no-op (no TOML, missing clouds, or the
        # remaining dirty names no longer valid) without spawning anything,
        # which would otherwise leave the bar stuck visible with nothing
        # running. _bg_maybe_start re-shows it itself the moment it actually
        # spawns a next batch.
        self._hide_activity_bar()
        names, self._bg_inflight = self._bg_inflight, set()
        if code == 0:
            self._log_win.milestone_end("background", "✓ Background render done")
            self._status.showMessage(
                f"Background render done ({len(names)} image(s))", 5000)
            # A reorder/include_layout toggle that landed while this batch
            # ran was skipped by _renumber_metadata_only (unsafe to race the
            # batch's own sections.json write) — reconcile now that it's over.
            self._renumber_metadata_only()
            if self._bg_dirty:
                self._bg_maybe_start()     # next batch (guards re-checked)
        else:
            # Hold the failed names: no auto-retry (avoids render loops) until
            # one of them is edited again (_bg_enqueue clears the hold).
            self._bg_failed |= names
            self._log_win.milestone_end("background", f"✗ Background render exited {code}")
            self._status.showMessage(
                "Background render failed — see Log (Ctrl+L)", 8000)

    def _bg_on_error(self, err):
        if err != QProcess.ProcessError.FailedToStart:
            return                          # others still emit finished()
        # _bg_on_done(-1) below logs its own "exited -1" line right after
        # this one -- redundant but harmless (pre-existing, not this fix's
        # concern); only the first of the two carries the elapsed time,
        # since it's the one that pops the "background" start.
        self._log_win.milestone_end("background", "✗ Background render could not start")
        self._bg_on_done(-1)

    def _bg_cancel(self, requeue: bool = True):
        """Stop the timer and kill any running batch (silently — a deliberate
        cancel must not mark names as failed)."""
        self._bg_timer.stop()
        if self._bg_running():
            for sig in (self._bg_proc.finished,
                        self._bg_proc.errorOccurred,
                        self._bg_proc.readyReadStandardOutput):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            _kill_process_tree(self._bg_proc)
            self._hide_activity_bar()
            self._log_win.milestone_end("background", "✗ Cancelled")
        self._bg_proc = None
        if requeue:
            self._bg_dirty |= self._bg_inflight
        self._bg_inflight.clear()

    def _bg_shutdown(self):
        """Full reset on project close/open/new and app quit."""
        self._bg_cancel(requeue=False)
        self._bg_dirty.clear()
        self._bg_failed.clear()
        if self._bg_shadow is not None:
            try:
                self._bg_shadow.unlink(missing_ok=True)
            except OSError:
                pass
            self._bg_shadow = None
        # A still-running preview loader is never interrupted by anything
        # else on this path (project close/open/new, or app quit) -- give it
        # a cooperative interruption request plus a short bounded wait so
        # the QThread has a real chance to actually stop before its Python
        # wrapper object is torn down with the rest of this window; letting
        # a QThread outlive its C++/Python object is its own crash risk
        # ("QThread: Destroyed while thread is still running"), independent
        # of the interactive-cancel path in _cancel_load (which doesn't wait
        # at all, since there nothing is being torn down underneath it).
        if self._loader_running():
            self._loader.requestInterruption()
            self._loader.wait(2000)
            self._loader = None
        # Same reasoning for a still-running point-count fetch (see
        # _PointCountWorker) -- much shorter-lived in practice (header reads
        # only), but the same teardown hazard applies in principle.
        if self._count_worker_running():
            self._count_worker.requestInterruption()
            self._count_worker.wait(2000)
            self._count_worker = None

    # ── export (DXF / IFC / macro) ────────────────────────────────────────────

    _EXPORT_KINDS = {
        # kind: (menu label for messages, output suffix)
        "dxf":    ("DXF",             ".dxf"),
        "ifc":    ("IFC",             ".ifc"),
        "macro":  ("FreeCAD macro",   ".FCMacro"),
        "images": ("Images",          "_images"),
    }

    def _element_names(self) -> list[str]:
        return [d.get("name", "")
                for key in ("facades", "sections", "plans")
                for d in self._state.get(key, [])
                if d.get("name")]

    @staticmethod
    def _geometry_matches(item: dict, sec_type: str, img: dict) -> bool:
        """True if the rendered image's recorded geometry still matches the
        element definition (drag/edit detection across sessions).

        Tolerance 1e-4 m (0.1 mm), NOT tighter: renders read their geometry
        from the TOML, which _write_toml stores at 4 decimals, while a
        freshly drawn/dragged element keeps full precision in memory -- up
        to 5e-5 apart. The old 1e-6 made every canvas-drawn element
        permanently "stale" (re-rendering could never fix it), so each
        export prompted a pointless full re-render. Any deliberate edit is
        orders of magnitude bigger than 0.1 mm."""
        def close(a, b):
            try:
                return abs(float(a) - float(b)) < 1e-4
            except (TypeError, ValueError):
                return False

        if sec_type == "plan":
            return (close(item.get("z_bottom"), img.get("z_bottom"))
                    and close(item.get("z_top"), img.get("z_top")))
        p1, p2 = item.get("p1"), item.get("p2")
        j1, j2 = img.get("p1_xy"), img.get("p2_xy")
        if not (p1 and p2 and j1 and j2):
            return False
        return all(close(a, b) for a, b in
                   zip(list(p1) + list(p2), list(j1) + list(j2)))

    def _stale_export_names(self) -> set[str]:
        """Element names whose PNG is missing or not up to date (absent from
        sections.json, PNG file gone, geometry changed since the render, or
        the numbered filename no longer matching the element's drawing
        number — the reorder case `_renumber_metadata_only` couldn't fix)."""
        names = set(self._element_names())
        stale = set(self._bg_dirty) | set(self._bg_inflight)
        out_dir = self._output_dir()
        meta_path = out_dir / "sections.json" if out_dir else None
        if meta_path is None or not meta_path.is_file():
            return names
        try:
            with open(meta_path, encoding="utf-8") as f:
                images = {i.get("name"): i for i in json.load(f).get("images", [])}
        except (OSError, json.JSONDecodeError):
            return names
        numbers = self._state_numbering()
        for key, sec_type in (("facades", "facade"), ("sections", "section"),
                              ("plans", "plan")):
            for item in self._state.get(key, []):
                n = item.get("name")
                if not n:
                    continue
                img = images.get(n)
                if (img is None
                        or not Path(img.get("filepath", "")).is_file()
                        or not self._geometry_matches(item, sec_type, img)):
                    stale.add(n)
                    continue
                if numbers is not None:
                    num = numbers.get(sec_type, {}).get(n)
                    if (num is not None
                            and Path(img.get("filepath", "")).stem != f"{num} {n}"):
                        stale.add(n)
        return stale & names

    def _ensure_ready_for_export(self, kind: str) -> bool:
        """Save the project and make sure every image is rendered.

        Returns True when the export can proceed now. When images need
        rendering first, starts a foreground generate with the export chained
        behind it (via _pending_export) and returns False."""
        if not self._element_names():
            QMessageBox.information(
                self, "Nothing to export",
                "Draw at least one facade, section or plan first.")
            return False
        if self._toml_path is None or self._dirty:
            self._save()
        if self._toml_path is None:      # user cancelled the save dialog
            return False
        stale = self._stale_export_names()
        if not stale:
            return True
        r = QMessageBox.question(
            self, "Render images first?",
            f"{len(stale)} image(s) are missing or out of date.\n"
            "Render them now, then export?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
        )
        if r != QMessageBox.StandardButton.Yes:
            return False
        extra: list[str] = []
        if stale != set(self._element_names()):
            for n in sorted(stale):
                extra += ["--only", n]
        self._pending_export = kind
        self._run_generate(extra)
        return False

    def _maybe_offer_tiling(self) -> bool:
        """If any rendered image is too big for CAD while "Create tiles for
        PNG" (`tile_big_png`) is off, explain the problem and ask whether to
        turn tiling on. Without it those images are exported as one LOSSY
        downsampled `_cadview` copy (see layout.py's module note); with it
        they're split into lossless 5x5 m tiles.

        On Yes: sets `tile_big_png`, saves the TOML (the export subprocess
        reads it from disk) and returns True. Returns False when nothing is
        oversized, tiling is already on, or the user declines -- a decline is
        remembered per image (`_tiling_declined`), so only a newly oversized
        image asks again."""
        proj = self._state.get("project", {})
        if proj.get("tile_big_png") or self._toml_path is None:
            return False
        out_dir = self._output_dir()
        meta_path = out_dir / "sections.json" if out_dir else None
        if meta_path is None or not meta_path.is_file():
            return False
        try:
            with open(meta_path, encoding="utf-8") as f:
                images = json.load(f).get("images", [])
        except (OSError, json.JSONDecodeError):
            return False
        key = str(self._toml_path)
        big = [n for n in images_needing_tiles(images)
               if (key, n) not in self._tiling_declined]
        if not big:
            return False
        listed = "\n".join(f"  • {n}" for n in big[:8])
        if len(big) > 8:
            listed += f"\n  … and {len(big) - 8} more"
        r = QMessageBox.question(
            self, "Images too big for CAD",
            f"{len(big)} rendered image(s) are too large for FreeCAD and most "
            f"CAD programs to display reliably:\n\n{listed}\n\n"
            "With \"Create tiles for PNG\" off, each is exported as one "
            "downsampled copy, which loses detail. With it on, they are "
            "split into lossless 5 x 5 m tiles instead.\n\n"
            "Enable \"Create tiles for PNG\" for this project? (You can "
            "change it later in Project settings > Settings.)",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if r != QMessageBox.StandardButton.Yes:
            self._tiling_declined.update((key, n) for n in big)
            return False
        proj = self._state.setdefault("project", {})
        proj["tile_big_png"] = True
        self._mark_dirty()
        self._save()
        # An open Project settings dialog would otherwise re-save its stale
        # unchecked box over this on its own Save; setChecked also stages it
        # in the dialog's _pending, without discarding any other edit there.
        self._settings_dlg._tile_big_png_cb.setChecked(True)
        self._status.showMessage(
            "\"Create tiles for PNG\" enabled -- oversized images will be "
            "exported as lossless 5 x 5 m tiles.", 6000)
        return True

    def _run_export(self, kind: str, precheck_done: bool = False):
        if self._export_proc and \
                self._export_proc.state() != QProcess.ProcessState.NotRunning:
            return
        if self._proc and self._proc.state() != QProcess.ProcessState.NotRunning:
            return
        if not precheck_done and not self._ensure_ready_for_export(kind):
            return
        if self._toml_path is None:
            return

        # Raw PNG dump copies the originals as-is -- tiling never applies.
        if kind != "images":
            self._maybe_offer_tiling()

        label, suffix = self._EXPORT_KINDS[kind]
        proj_name = (self._state.get("project", {}).get("name")
                     or self._toml_path.stem)
        target = self._toml_path.parent / (proj_name.replace(" ", "_") + suffix)

        # Overwrite confirmation — the DXF/IFC may have downstream edits; the
        # macro is always safe to regenerate (status quo of every run), and
        # an images export only ever adds/overwrites individual files inside
        # the folder, never destructive to anything else already there.
        if kind not in ("macro", "images") and target.exists():
            r = QMessageBox.question(
                self, "Overwrite?", f"{target.name} already exists.\nOverwrite?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            if r != QMessageBox.StandardButton.Yes:
                return

        args = ["-m", "cloud2section", "export", kind, str(self._toml_path)]
        self._log_win.milestone_start(
            "export", f"▶ cloud2section export {kind} {self._toml_path.name}")
        self._export_proc = QProcess()
        self._export_proc.setProcessChannelMode(
            QProcess.ProcessChannelMode.MergedChannels)
        self._export_proc.setProcessEnvironment(_spawn_env())
        self._export_proc.readyReadStandardOutput.connect(self._on_export_output)
        self._export_proc.finished.connect(
            lambda code, _st, k=kind, t=target: self._on_export_done(code, k, t))
        self._export_proc.errorOccurred.connect(self._on_export_error)
        self._export_proc.start(sys.executable, args)
        self._set_exporting(True)
        self._status.showMessage(f"Exporting {label}…")
        # Export never streams progress (a pure sections.json transform) --
        # indeterminate, same non-modal status-bar pair the render queue and
        # foreground generate use.
        self._activity_progress_bar.setRange(0, 0)
        self._activity_progress_bar.setVisible(True)
        self._activity_cancel_btn.setVisible(True)

    def _cancel_export(self):
        if self._export_proc and self._export_proc.state() != QProcess.ProcessState.NotRunning:
            # Disconnect first (same as _bg_cancel/_cancel_generate) -- the
            # kill's eventual finished()/errorOccurred() would otherwise
            # still fire _on_export_done with a nonzero code, misreporting
            # this deliberate cancel as "Export failed".
            for sig in (self._export_proc.finished, self._export_proc.errorOccurred,
                        self._export_proc.readyReadStandardOutput):
                try:
                    sig.disconnect()
                except TypeError:
                    pass
            _kill_process_tree(self._export_proc)
        self._set_exporting(False)
        self._hide_activity_bar()
        self._log_win.milestone_end("export", "✗ Cancelled")

    def _set_exporting(self, exporting: bool):
        for act in (self._export_dxf_act, self._export_ifc_act,
                    self._export_macro_act, self._export_images_act):
            act.setEnabled(not exporting)

    def _on_export_output(self):
        raw = bytes(self._export_proc.readAllStandardOutput()
                    ).decode("utf-8", errors="replace")
        self._log_win.append(raw)

    def _on_export_done(self, code: int, kind: str, target: Path):
        label, _ = self._EXPORT_KINDS[kind]
        self._set_exporting(False)
        self._hide_activity_bar()
        if code == 0:
            self._log_win.milestone_end("export", "✓ Export done")
            self._status.showMessage(f"Exported {label} → {target.name}", 8000)
        else:
            self._log_win.milestone_end("export", f"✗ Export exited {code}")
            self._status.showMessage(
                f"Export failed — see Log (Ctrl+L)", 8000)
        # A running export blocks the background queue -- resume it.
        self._bg_maybe_start()

    def _on_export_error(self, err):
        # Same FailedToStart contract as _on_proc_error: it never emits
        # finished(), so clean up here or the UI stays stuck.
        if err != QProcess.ProcessError.FailedToStart:
            return
        self._log_win.milestone_end("export", "✗ Could not start the cloud2section CLI.")
        self._set_exporting(False)
        self._hide_activity_bar()
        QMessageBox.critical(
            self, "Export failed",
            "Could not start the cloud2section CLI subprocess.\n\n"
            f"Command: {sys.executable} -m cloud2section export …",
        )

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
    global _THEME
    _THEME = ThemeManager(app, str(_settings().value("appearance", "auto")))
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
