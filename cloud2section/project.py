"""
Load and validate project TOML files.

TOML schema
-----------

[project]
name        = "MyHouse"
output_dir  = "output"            # relative to this TOML file (default: "output")
cell_size   = 0.005               # metres per pixel, default 5 mm
slab_depth  = 0.30                # metres, default 30 cm (facades/sections only)
n_voxel_layers = 64               # accumulation depth resolution

# Optional: TechDraw print page per element (see freecad_macro.py). Omit
# page_template entirely to skip page generation (default, fully backward compatible).
# All fields below are edited via the GUI's File > Title block info dialog.
page_template   = "template.svg"  # relative to this TOML; A3-landscape SVG w/ freecad:editable fields
project_code    = "MYH"           # 3-letter code; short Building BIM object label + plan-number prefix
project_title   = "My House"      # title-block "Project name" field (independent of `name` above)
building_name   = "My House"      # title-block "Building name" field
project_street  = "Bahnhofstrasse 1"
project_town    = "8000 Zürich"
owner_name      = "Jane Doe"
owner_address1  = "Seestrasse 2"
owner_address2  = "8001 Zürich"
plan_type       = "Gebäudeaufnahme"  # one of PLAN_TYPES
drawn_by        = "LC"
drawn_date      = "07/07/2026"      # DD/MM/YYYY, freeform display string
scale           = "1:100"           # one of SCALE_OPTIONS ("1:100", "1:50")

# One or more aligned point clouds. Every render uses ALL clouds merged unless it
# names a subset via `clouds = [...]`. The legacy single `las_file = "cloud.laz"`
# under [project] is still accepted and becomes one cloud named after its stem.
[[clouds]]
name = "lidar"
path = "cloud/lidar.laz"          # relative to this TOML file

[[clouds]]
name = "photo"
path = "cloud/photo.e57"

[[facades]]
name   = "nord"
points = [[0.0, 0.0], [10.0, 0.0]]   # 2 XY picks from CloudCompare
slab_depth  = 0.20                    # optional: override project default
cell_size   = 0.005                   # optional: override project default
include_layout = true                 # optional: give this facade a numbered TechDraw print page

[[sections]]
name   = "schnitt_A"
points = [[5.0, 0.0], [5.0, 12.0]]

[[plans]]
name     = "roof"
z_bottom = 3.00
z_top    = 6.00
render_mode = "surface"
clouds   = ["photo"]   # render from only the sparse photogrammetry cloud
"""

import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

# Title-block "type of plan" choices (SIA-style project phases), in dropdown
# order. First entry is the default -- this app's primary use case.
PLAN_TYPES = (
    "Gebäudeaufnahme", "Vorstudien", "Projektierung",
    "Ausschreibung", "Realisierung", "Bewirtschaftung",
)

# Print-page scale choices. First entry is the default. Drives both the
# title-block "Scale" text and the DraftView's numeric Scale (1/N).
SCALE_OPTIONS = ("1:100", "1:50")

# GUI dropdown presets (mm) for the project-wide `cell_size` (pixel size).
# `cell_size` itself stays a free float in the TOML/dataclass -- these are
# just the convenience choices offered in the Clouds panel; a hand-edited or
# legacy value that isn't one of these still loads and renders normally, the
# GUI just shows the closest preset for it (see gui.py's cell-size combo).
CELL_SIZE_OPTIONS_MM = (2, 3, 4, 5)


@dataclass
class CloudDef:
    """A named point cloud file (the name is the user-facing tag)."""
    name: str
    path: Path   # resolved absolute path


@dataclass
class SectionDef:
    """A vertical section (facade or cut) defined by 2 XY points."""
    name:        str
    points:      list[list[float]]   # [[x1, y1], [x2, y2]]
    slab_depth:  Optional[float] = None
    cell_size:   Optional[float] = None
    n_voxel_layers: Optional[int] = None
    render_mode: Optional[str] = None   # "xray" or "surface"; None = use project default
    point_size:  Optional[int] = None   # pixels per point for surface mode; None = use project default
    cut_point_size: Optional[int] = None  # pixel width of the bold cut line (cut sections); None = 3
    # Explicit slab bounds in the plane-normal (w) direction.
    # Positive w = outward (toward camera/scanner side of the plane).
    # Facades: inert (v0.18.0) -- always rendered from the plane (w=0) to
    #   full depth behind (-inf), unconditionally; see cli._vertical_bounds.
    #   Kept as fields only because sections (below) still use them.
    # Section defaults: w_front=2.0m, w_back=0.0m  (2 m slab in front of the cut)
    w_front:     Optional[float] = None   # metres in front of plane (toward camera); sections only
    w_back:      Optional[float] = None   # metres behind plane (into building/wall); sections only
    clouds:      Optional[list[str]] = None  # render from these cloud names; None = all
    cloud_point_sizes: Optional[dict[str, int]] = None  # {cloud_name: pixels}; absent cloud = auto
    # Opt-in: give this element its own TechDraw print page + a plan number
    # (see freecad_macro.py "Print pages"). Default off -- not every element
    # needs a printed layout.
    include_layout: bool = False


@dataclass
class PlanDef:
    """A horizontal plan section defined by a Z range."""
    name:        str
    z_bottom:    float
    z_top:       float
    cell_size:   Optional[float] = None
    n_voxel_layers: Optional[int] = None
    render_mode: Optional[str] = None
    point_size:  Optional[int] = None
    clouds:      Optional[list[str]] = None  # render from these cloud names; None = all
    cloud_point_sizes: Optional[dict[str, int]] = None  # {cloud_name: pixels}; absent cloud = auto
    include_layout: bool = False


@dataclass
class Project:
    name:           str
    clouds:         list[CloudDef]
    output_dir:     Path
    cell_size:      float
    slab_depth:     float
    n_voxel_layers: int
    facades:        list[SectionDef]
    sections:       list[SectionDef]
    plans:          list[PlanDef]
    render_mode:    str = "xray"   # project-level default: "xray" or "surface"
    point_size:     int = 1        # project-level default pixels per point
    padding:        float = 0.0    # extra absolute margin (m); on top of the 10% proportional margin
    page_template:   Optional[Path] = None   # SVG TechDraw title-block template, resolved absolute
    project_code:    str = ""              # 3-letter code; short Building BIM object label
    project_street:  str = ""
    project_town:    str = ""
    owner_name:      str = ""
    owner_address1:  str = ""
    owner_address2:  str = ""
    project_title:   str = ""              # title-block "Project name" field (independent of `name`)
    building_name:   str = ""              # title-block "Building name" field
    plan_type:       str = PLAN_TYPES[0]   # one of PLAN_TYPES; default "Gebäudeaufnahme"
    drawn_by:        str = ""
    drawn_date:      str = ""              # "DD/MM/YYYY", freeform display string
    scale:           str = SCALE_OPTIONS[0]  # one of SCALE_OPTIONS; default "1:100"

    @property
    def cloud_names(self) -> list[str]:
        return [c.name for c in self.clouds]


def compute_drawing_numbers(proj: "Project") -> dict[str, dict[str, int]]:
    """Per-kind drawing numbers, in list order (= TOML/tree order).

    Elements with `include_layout=True` get sequential numbers from the
    kind's base (plans 100+, facades 200+, sections 300+) -- this half is
    exactly `freecad_macro.py`'s pre-existing layout numbering, so a
    consumer that only wants those numbers must filter on `include_layout`
    itself (see `render_macro`) rather than assume every entry here is a
    layout number.

    Every other element (`include_layout=False`) gets a number from a
    single shared 900+ range instead, walked in facade/section/plan order
    (matching `cli.py`'s render-job order) -- distinct and stable per
    element, but deliberately outside the 100/200/300 sequences so it can
    never collide with or shift a "real" layout number. This half exists so
    every rendered PNG gets a numbered filename, not just the ones with a
    printed page.

    Numbers are computed fresh every call, never persisted, so reordering
    or adding/removing elements is reflected on the next render/macro run
    with no migration step -- same property the old layout-only numbering
    already had.

    Returns `{"plan": {name: number}, "facade": {...}, "section": {...}}`.
    """
    kind_items = {"plan": proj.plans, "facade": proj.facades, "section": proj.sections}
    numbers: dict[str, dict[str, int]] = {"plan": {}, "facade": {}, "section": {}}
    bases = {"plan": 100, "facade": 200, "section": 300}
    for kind, items in kind_items.items():
        n = bases[kind]
        for it in items:
            if it.include_layout:
                numbers[kind][it.name] = n
                n += 1
    shelf = 900
    for kind in ("facade", "section", "plan"):
        for it in kind_items[kind]:
            if not it.include_layout:
                numbers[kind][it.name] = shelf
                shelf += 1
    return numbers


def load_project(toml_path: Path) -> Project:
    """
    Load a project TOML file.

    All file paths in the TOML are resolved relative to the TOML file's
    parent directory.
    """
    with open(toml_path, "rb") as f:
        data = tomllib.load(f)

    proj = data["project"]
    base = toml_path.parent

    def _resolve_cloud(raw_path: str, label: str) -> Path:
        p = (base / raw_path).resolve()
        if p.suffix.lower() not in {".las", ".laz", ".e57"}:
            raise ValueError(
                f"{label}: unsupported point cloud format '{p.suffix}'. "
                "Use .laz, .las, or .e57."
            )
        return p

    def parse_clouds_field(d: dict, label: str) -> Optional[list[str]]:
        """Per-section/plan cloud selection: non-empty list of names, or None = all."""
        sel = d.get("clouds")
        if sel is None:
            return None
        if not isinstance(sel, list) or len(sel) == 0:
            raise ValueError(
                f"{label}: 'clouds' must be a non-empty list of cloud names "
                "(omit it entirely to render from all clouds)."
            )
        return [str(c) for c in sel]

    def parse_cloud_point_sizes(d: dict, label: str) -> Optional[dict[str, int]]:
        """Per-cloud point-size override table: {cloud_name: pixels}, or None."""
        raw = d.get("cloud_point_sizes")
        if raw is None:
            return None
        if not isinstance(raw, dict) or len(raw) == 0:
            raise ValueError(
                f"{label}: 'cloud_point_sizes' must be a non-empty table of "
                "{cloud_name = pixels} (omit it entirely for no overrides)."
            )
        out = {str(k): int(v) for k, v in raw.items()}
        bad = {k: v for k, v in out.items() if v < 1}
        if bad:
            raise ValueError(
                f"{label}: cloud_point_sizes values must be >= 1 px, got {bad}"
            )
        return out

    def parse_section(s: dict) -> SectionDef:
        pts = s["points"]
        if len(pts) != 2 or any(len(p) < 2 for p in pts):
            raise ValueError(
                f"Section '{s['name']}' must have exactly 2 points, "
                f"each with at least [x, y]. Got: {pts}"
            )
        return SectionDef(
            name=s["name"],
            points=[[float(p[0]), float(p[1])] for p in pts],
            slab_depth=s.get("slab_depth"),
            cell_size=s.get("cell_size"),
            n_voxel_layers=s.get("n_voxel_layers"),
            render_mode=s.get("render_mode"),
            point_size=s.get("point_size"),
            cut_point_size=s.get("cut_point_size"),
            w_front=s.get("w_front"),
            w_back=s.get("w_back"),
            clouds=parse_clouds_field(s, f"Section '{s['name']}'"),
            cloud_point_sizes=parse_cloud_point_sizes(s, f"Section '{s['name']}'"),
            include_layout=bool(s.get("include_layout", False)),
        )

    def parse_plan(p: dict) -> PlanDef:
        if p["z_bottom"] >= p["z_top"]:
            raise ValueError(
                f"Plan '{p['name']}': z_bottom ({p['z_bottom']}) "
                f"must be less than z_top ({p['z_top']})"
            )
        return PlanDef(
            name=p["name"],
            z_bottom=float(p["z_bottom"]),
            z_top=float(p["z_top"]),
            cell_size=p.get("cell_size"),
            n_voxel_layers=p.get("n_voxel_layers"),
            render_mode=p.get("render_mode"),
            point_size=p.get("point_size"),
            clouds=parse_clouds_field(p, f"Plan '{p['name']}'"),
            cloud_point_sizes=parse_cloud_point_sizes(p, f"Plan '{p['name']}'"),
            include_layout=bool(p.get("include_layout", False)),
        )

    # ── Clouds: new [[clouds]] list, or legacy single las_file ────────────────
    raw_clouds = data.get("clouds")
    if raw_clouds:
        clouds = [
            CloudDef(name=str(c["name"]), path=_resolve_cloud(c["path"], f"Cloud '{c.get('name')}'"))
            for c in raw_clouds
        ]
    elif "las_file" in proj:
        legacy = _resolve_cloud(proj["las_file"], "Project las_file")
        clouds = [CloudDef(name=legacy.name, path=legacy)]
    else:
        raise ValueError(
            "Project has no point clouds. Add one or more [[clouds]] tables "
            "(name + path), or a legacy 'las_file' under [project]."
        )

    names = [c.name for c in clouds]
    if len(set(names)) != len(names):
        raise ValueError(f"Duplicate cloud names: {names}. Cloud names must be unique.")

    facades = [parse_section(s) for s in data.get("facades", [])]
    sections = [parse_section(s) for s in data.get("sections", [])]
    plans = [parse_plan(p) for p in data.get("plans", [])]

    known = set(names)
    for item in (*facades, *sections, *plans):
        if item.clouds:
            unknown = [n for n in item.clouds if n not in known]
            if unknown:
                raise ValueError(
                    f"'{item.name}' references unknown cloud(s) {unknown}. "
                    f"Known clouds: {sorted(known)}"
                )
        if item.cloud_point_sizes:
            unknown = [n for n in item.cloud_point_sizes if n not in known]
            if unknown:
                raise ValueError(
                    f"'{item.name}' cloud_point_sizes references unknown cloud(s) "
                    f"{unknown}. Known clouds: {sorted(known)}"
                )

    return Project(
        name=proj["name"],
        clouds=clouds,
        output_dir=(base / proj.get("output_dir", "output")).resolve(),
        cell_size=float(proj.get("cell_size", 0.005)),
        slab_depth=float(proj.get("slab_depth", 0.30)),
        n_voxel_layers=int(proj.get("n_voxel_layers", 64)),
        facades=facades,
        sections=sections,
        plans=plans,
        render_mode=proj.get("render_mode", "xray"),
        point_size=int(proj.get("point_size", 1)),
        padding=float(proj.get("padding", 0.0)),
        page_template=(base / proj["page_template"]).resolve() if proj.get("page_template") else None,
        project_code=proj.get("project_code", ""),
        project_street=proj.get("project_street", ""),
        project_town=proj.get("project_town", ""),
        owner_name=proj.get("owner_name", ""),
        owner_address1=proj.get("owner_address1", ""),
        owner_address2=proj.get("owner_address2", ""),
        project_title=proj.get("project_title", ""),
        building_name=proj.get("building_name", ""),
        plan_type=proj.get("plan_type", PLAN_TYPES[0]),
        drawn_by=proj.get("drawn_by", ""),
        drawn_date=proj.get("drawn_date", ""),
        scale=proj.get("scale", SCALE_OPTIONS[0]),
    )
