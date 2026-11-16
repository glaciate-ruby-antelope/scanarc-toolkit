"""GUI state <-> project TOML (write / load / default state).

Split out of gui.py (v0.65.0); gui.py re-exports these names.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import QDate

from .gui_common import _fmt_float
from .project import (
    BUILTIN_TEMPLATE_SENTINEL,
    OWNER_LABEL_OPTIONS,
    PAPER_SIZE_OPTIONS,
    PLAN_TYPES,
    SCALE_OPTIONS,
)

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
