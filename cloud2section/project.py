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
# transparent_background = true   # PNG alpha instead of opaque background
# dark_background = false         # dark ink on light paper instead of light ink on dark paper;
                                    # combines with transparent_background (see projection.py).
                                    # Defaults to whatever transparent_background is (so a plain
                                    # opaque render stays the old dark-ink-on-white-paper default,
                                    # unaffected -- ONLY a transparent render defaults to light
                                    # ink, since that's the one polarity ScanArcLightDark.FCMacro's
                                    # live GPU re-tint (FreeCAD) can reliably brighten back to;
                                    # multiplicative texture modulation can only darken, never
                                    # brighten -- see that macro's docstring). Set explicitly to
                                    # override either way, e.g. `false` on a transparent render
                                    # meant for a light-background/non-FreeCAD CAD target (e.g.
                                    # Vectorworks) that has no live re-tint of its own.
# tile_big_png  = true             # default false: lossless 5x5m CAD tiling for oversized renders;
                                    # false = old single-image LANCZOS-downsampled sidecar

# Optional: TechDraw print page per element (see freecad_macro.py). Omit
# page_template entirely to skip page generation (default, fully backward compatible).
# All fields below are edited via the GUI's File > Project settings dialog.
page_template   = "<built-in>"    # any truthy value = pages on; always the bundled ScanArc
                                    # SVG template for `paper_size` below -- a custom template
                                    # path is no longer supported
paper_size      = "A3"            # one of PAPER_SIZE_OPTIONS ("A3", "A1")
project_code    = "MYH"           # 3-letter code; short Building BIM object label + plan-number prefix
project_title   = "My House"      # title-block "Project name" field (independent of `name` above)
building_name   = "My House"      # FreeCAD BIM Building object name (the print page uses each element's own `building`)
project_street  = "Bahnhofstrasse 1"
project_town    = "8000 Zürich"
owner_name      = "Jane Doe"
owner_address1  = "Seestrasse 2"
owner_address2  = "8001 Zürich"
plan_type       = "Gebäudeaufnahme"  # one of PLAN_TYPES
drawn_by        = "LC"
drawn_date      = "07/07/2026"      # DD/MM/YYYY, freeform display string
scale           = "1:100"           # one of SCALE_OPTIONS ("1:100", "1:50")

# Optional georeference of the project origin (Z=0 door threshold), CH1903+/LV95.
# Stored only -- feeds FreeCAD Site properties, IFC georeferencing, and the
# print-page north-sign rotation; never printed as text on the title block.
origin_e         = 2600000.0        # LV95 East (m)
origin_n         = 1200000.0        # LV95 North (m)
origin_elevation = 456.20           # m ü. M. of the project Z=0
north_deg        = 12.5             # true north, degrees CLOCKWISE from project +Y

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
building = "Haus A"                   # optional: title-block "Building" field ("" / absent = blank)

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

import math
import tomllib
from dataclasses import dataclass, field
from importlib import resources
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

# Title-block caption above the owner name/address block, in dropdown order.
# First entry is the default. The party who commissioned the plans isn't
# always the plot/building owner, so this is user-selectable rather than the
# static "Bauherr" text the template used to hardcode.
OWNER_LABEL_OPTIONS = (
    "Bauherr", "Bauherrschaft", "Auftraggeber", "Eigentümer", "Grundeigentümer",
)

# Print-page paper size choices. First entry is the default. Selects which
# bundled ScanArc title-block SVG `bundled_template_path()` resolves to, and
# (via freecad_macro.py) the "Grösse ISO <X>" text in the PlanNr field and
# the DraftView's centring on the page -- see
# freecad_macro.py's `_DRAFT_VIEW_XY_BY_PAPER_SIZE`.
PAPER_SIZE_OPTIONS = ("A3", "A1")

# Sentinel `page_template` value meaning "use the ScanArc title-block SVG
# shipped inside cloud2section itself". Alongside the `paper_size` field,
# a project-local custom template path is no longer supported --
# `page_template` is purely an on/off switch for print-page generation, and
# `load_project` resolves any truthy value (including a legacy custom path
# from an older TOML) to the bundled template for `paper_size`. The
# template's `freecad:editable` field names (see freecad_macro.py's "What
# ends up on the SVG template") are version-locked to this app's macro
# generation code, so bundling it removes an entire class of "someone linked
# a stale/wrong copy" bugs and needs no per-machine path-remap at all -- it
# resolves fresh from whatever cloud2section version is currently installed,
# every load.
BUILTIN_TEMPLATE_SENTINEL = "<built-in>"

# Bundled title-block SVG filename per paper size (cloud2section/resources/).
_BUNDLED_TEMPLATE_FILES = {
    "A3": "ScanArc_Template_A3.svg",
    "A1": "ScanArc_Template_A1.svg",
}


def bundled_template_path(paper_size: str = PAPER_SIZE_OPTIONS[0]) -> Path:
    """Absolute path to the ScanArc title-block SVG template shipped inside
    the installed cloud2section package, for the given paper size (falls
    back to A3 for an unrecognised value, same as the rest of this module's
    free-string option fields)."""
    filename = _BUNDLED_TEMPLATE_FILES.get(paper_size, _BUNDLED_TEMPLATE_FILES["A3"])
    return Path(str(resources.files("cloud2section") / "resources" / filename))

# GUI dropdown presets (mm) for the project-wide `cell_size` (pixel size).
# `cell_size` itself stays a free float in the TOML/dataclass -- these are
# just the convenience choices offered in the Clouds panel; a hand-edited or
# legacy value that isn't one of these still loads and renders normally, the
# GUI just shows the closest preset for it (see gui.py's cell-size combo).
CELL_SIZE_OPTIONS_MM = (2, 3, 4, 5, 7, 10)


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
    # Manual override for compute_drawing_numbers' auto-assigned number
    # (100+/200+/300+ sequential, or the 900+ shelf); None = auto. Lets a
    # project use its own numbering convention (e.g. per-floor blocks) --
    # the override is used verbatim, with no collision checking against
    # auto-assigned or other overridden numbers.
    drawing_number: Optional[int] = None
    # Title-block "Building" field (BuildingName) on this element's print
    # page; "" = left blank on the page. No render impact -- but it does
    # become part of the element's identity when two elements share a name
    # (see `qualified_names`).
    building: str = ""
    # The name exactly as written in the TOML / shown on the print page's
    # big "plan name" field. `name` is the unique IDENTITY (`qualified_names`:
    # "<building> <name>" when the bare name is shared with another element),
    # which is what PNG filenames, sections.json, `--only` and FreeCAD object
    # names key off. "" = same as `name` (a hand-built SectionDef).
    title: str = ""


@dataclass
class PlanRegionDef:
    """A rectangular XY sub-area of a parent plan with its OWN z_bottom/
    z_top, overriding the plan's global range just within that rectangle --
    lets one floor-plan render span mixed ceiling/floor heights (e.g. a
    split-level building, or two wings built at different storey heights)
    as a single composed image. `points` are 2 diagonally opposite corners
    (like a facade/section pick pair but interpreted as a rectangle, not a
    line); `angle_deg` rotates that rectangle about its own center (degrees,
    CCW from world +X, same convention as geometry.facade_alpha_degrees).
    Default 0.0 is axis-aligned, matching every pre-rotation project --
    see projection.generate_xray_plan_regions/_region_mask, which derive the
    rotated half-extents straight from `points` + `angle_deg` (NOT a
    pre-normalised min/max box -- independently normalising per-axis only
    gives the right corner pairing when angle_deg == 0.0). A point inside
    more than one region uses whichever region is LAST in the parent plan's
    `regions` list (regions are conceptually stacked back-to-front)."""
    name:      str
    points:    list[list[float]]   # [[x1, y1], [x2, y2]] -- 2 opposite corners
    z_bottom:  float
    z_top:     float
    angle_deg: float = 0.0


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
    drawing_number: Optional[int] = None  # manual override; None = auto (see SectionDef)
    building:    str = ""   # title-block "Building" field; "" = blank (see SectionDef)
    title:       str = ""   # bare display name; `name` is the identity (see SectionDef)
    # Rectangular XY sub-areas with their own Z range -- see PlanRegionDef.
    # Only affects xray rendering (projection.generate_xray_plan_regions);
    # a plan with no regions renders exactly as before this feature existed.
    regions:     list["PlanRegionDef"] = field(default_factory=list)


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
    transparent_background: bool = False   # PNG alpha instead of opaque background
    dark_background: bool = False  # light ink on dark paper instead of dark ink on light paper --
                                    # from_toml's own default actually tracks transparent_background
                                    # (see this class's module docstring); this bare field default
                                    # only applies to a Project built without going through from_toml
    tile_big_png:    bool = False  # lossless 5x5m CAD tiling for oversized renders (off = old single-image LANCZOS downsample)
    page_template:   Optional[Path] = None   # SVG TechDraw title-block template, resolved absolute
    project_code:    str = ""              # 3-letter code; short Building BIM object label
    project_street:  str = ""
    project_town:    str = ""
    owner_name:      str = ""
    owner_address1:  str = ""
    owner_address2:  str = ""
    owner_label:     str = OWNER_LABEL_OPTIONS[0]  # one of OWNER_LABEL_OPTIONS; default "Bauherr"
                                    # -- title-block caption above owner_name/address; the
                                    # commissioning party isn't always the plot/building owner
    project_title:   str = ""              # title-block "Project name" field (independent of `name`)
    building_name:   str = ""              # Arch Building BuildingName (pages use per-element `building`)
    plan_type:       str = PLAN_TYPES[0]   # one of PLAN_TYPES; default "Gebäudeaufnahme"
    drawn_by:        str = ""
    drawn_date:      str = ""              # "DD/MM/YYYY", freeform display string
    scale:           str = SCALE_OPTIONS[0]  # one of SCALE_OPTIONS; default "1:100"
    paper_size:      str = PAPER_SIZE_OPTIONS[0]  # one of PAPER_SIZE_OPTIONS; default "A3"
    # Georeference of the project origin (the Z=0 door threshold), CH1903+/LV95.
    # Stored only (Title block dialog + TOML) -- never printed on the page.
    origin_e:         Optional[float] = None  # LV95 East (m), e.g. 2600000.0
    origin_n:         Optional[float] = None  # LV95 North (m), e.g. 1200000.0
    origin_elevation: Optional[float] = None  # m ü. M. of project Z=0
    # Azimuth of true north, degrees CLOCKWISE from project +Y.
    north_deg:        float = 0.0

    @property
    def cloud_names(self) -> list[str]:
        return [c.name for c in self.clouds]


def name_key(name: str) -> str:
    """The identity an element name collides on: FreeCAD object names keep
    only alphanumerics (layout._ident), so "EG 1" and "EG_1" end up as the
    same objects -- and plans/facades/sections share that one namespace
    (and the output PNG folder), so the comparison is across all kinds."""
    return "".join(ch for ch in name if ch.isalnum()) or "Item"


def duplicate_names(named: "list[tuple[str, str]]") -> list[list[tuple[str, str]]]:
    """Groups of colliding elements from `(kind, name)` pairs (kind =
    "facade"/"section"/"plan"), each group 2+ long, in input order. Two
    elements colliding means only one of them ends up rendered/imported."""
    groups: dict[str, list[tuple[str, str]]] = {}
    for kind, name in named:
        groups.setdefault(name_key(name), []).append((kind, name))
    return [g for g in groups.values() if len(g) > 1]


def qualified_names(elems: "list[tuple[str, str]]") -> list[str]:
    """Unique identities for `(name, building)` pairs, in input order (pass
    facades + sections + plans together -- they share one namespace).

    A name used by only one element IS its identity, unchanged -- so every
    project without repeated names behaves exactly as before. When two or
    more elements share a name (per `name_key`), each of them that has a
    `building` set becomes "<building> <name>" instead: a "North" facade on
    building "house" and another on "barn" render to separate PNGs and get
    separate FreeCAD objects ("house North" / "barn North"), while both
    still print plain "North" on their page. Members with no building keep
    the bare name; whatever still collides afterwards (same building + same
    name, or several with no building) is a real duplicate -- run
    `duplicate_names` on the result.

    Shared by `load_project` and the GUI so both always agree on the
    identity of every element."""
    counts: dict[str, int] = {}
    for name, _b in elems:
        counts[name_key(name)] = counts.get(name_key(name), 0) + 1
    out = []
    for name, building in elems:
        b = (building or "").strip()
        out.append(f"{b} {name}" if b and name and counts[name_key(name)] > 1 else name)
    return out


def project_duplicate_names(proj: "Project") -> list[list[tuple[str, str]]]:
    return duplicate_names(
        [("facade", f.name) for f in proj.facades]
        + [("section", s.name) for s in proj.sections]
        + [("plan", p.name) for p in proj.plans]
    )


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

    An element's own `drawing_number` (if set) overrides the auto-assigned
    value verbatim, for projects using a custom numbering convention -- see
    `compute_drawing_numbers_from_lists`.

    Returns `{"plan": {name: number}, "facade": {...}, "section": {...}}`.
    """
    return compute_drawing_numbers_from_lists(
        plans=[(it.name, it.include_layout, it.drawing_number) for it in proj.plans],
        facades=[(it.name, it.include_layout, it.drawing_number) for it in proj.facades],
        sections=[(it.name, it.include_layout, it.drawing_number) for it in proj.sections],
    )


def compute_drawing_numbers_from_lists(
    plans: list[tuple[str, bool, Optional[int]]],
    facades: list[tuple[str, bool, Optional[int]]],
    sections: list[tuple[str, bool, Optional[int]]],
) -> dict[str, dict[str, int]]:
    """Core of `compute_drawing_numbers`, on plain `(name, include_layout,
    drawing_number)` sequences so the GUI can call it with its dict-based
    state (no `Project` round-trip needed for the metadata-only renumber
    after a reorder).

    `drawing_number`, when not None, is used as-is instead of the next
    auto-assigned value (the 100/200/300 sequence for `include_layout=True`,
    or the shared 900+ shelf otherwise) -- the auto sequence/shelf counters
    only advance for elements left on auto, so an override never shifts any
    other element's number. Overrides are used verbatim, with no collision
    checking against auto-assigned or other overridden numbers -- that's the
    caller's responsibility, same as choosing a sensible custom scheme."""
    kind_items = {"plan": plans, "facade": facades, "section": sections}
    numbers: dict[str, dict[str, int]] = {"plan": {}, "facade": {}, "section": {}}
    bases = {"plan": 100, "facade": 200, "section": 300}
    for kind, items in kind_items.items():
        n = bases[kind]
        for name, include, override in items:
            if include:
                if override is not None:
                    numbers[kind][name] = override
                else:
                    numbers[kind][name] = n
                    n += 1
    shelf = 900
    for kind in ("facade", "section", "plan"):
        for name, include, override in kind_items[kind]:
            if not include:
                if override is not None:
                    numbers[kind][name] = override
                else:
                    numbers[kind][name] = shelf
                    shelf += 1
    return numbers


@dataclass
class Transform:
    """World -> local coordinate transform applied to raw cloud points at
    load time (see cli._apply_transform), resolved from the project's
    origin_e/n/elevation/north_deg by resolve_world_transform. `translate`
    is applied first, in the untranslated raw frame (still north-aligned
    for a georeferenced cloud, since translation doesn't rotate); then
    `rotate_ccw_deg` about the translated origin (0, 0)."""
    translate: tuple[float, float, float] = (0.0, 0.0, 0.0)
    rotate_ccw_deg: float = 0.0

    @property
    def is_identity(self) -> bool:
        return self.translate == (0.0, 0.0, 0.0) and self.rotate_ccw_deg == 0.0


def is_georeferenced(
    bbox_xy: Optional[tuple[float, float, float, float]], tol_m: float = 1000.0
) -> bool:
    """True when a cloud's raw XY bounding box (x_min, y_min, x_max, y_max)
    does NOT contain the origin within `tol_m` -- i.e. its coordinates are
    LV95-scale (millions of metres), not already centred on a sensible
    local zero (e.g. a door-threshold-origin project). LV95 magnitudes are
    always in the millions, so this heuristic is unambiguous. `bbox_xy is
    None` (no header bounds available at all) is treated as NOT
    georeferenced -- today's behaviour, and the safe default (never
    silently mis-translate a cloud we couldn't inspect)."""
    if bbox_xy is None:
        return False
    x_min, y_min, x_max, y_max = bbox_xy
    return not (x_min - tol_m <= 0.0 <= x_max + tol_m
                and y_min - tol_m <= 0.0 <= y_max + tol_m)


def resolve_world_transform(proj: "Project", georeferenced: bool) -> Transform:
    """The actual translate+rotate to apply to raw cloud points -- from the
    same four fields origin_text_lines/_north_symbol/_georeference already
    read as annotation. Translation only applies when `georeferenced` (see
    is_georeferenced): a non-georeferenced project (the door-threshold
    case) keeps origin_e/n/elevation purely annotation-only, exactly as
    before this feature existed -- zero effect on geometry, zero effect on
    z_bottom/z_top.

    Rotation applies in BOTH cases, whenever north_deg is set: incoming
    clouds are north-aligned on import, so rotating by -north_deg CCW here
    is what keeps `freecad_macro._north_symbol`'s existing `-north_deg` CCW
    arrow rotation and `ifc_export._georeference`'s existing
    `TrueNorth=(sin θ, cos θ)` correct for the now-rotated geometry, with no
    changes needed in either consumer -- see geometry.py's "Align to
    Building Axes handle" section for the sign derivation this relies on."""
    if georeferenced:
        translate = (
            -(proj.origin_e or 0.0),
            -(proj.origin_n or 0.0),
            -(proj.origin_elevation or 0.0),
        )
    else:
        translate = (0.0, 0.0, 0.0)
    return Transform(translate=translate, rotate_ccw_deg=-proj.north_deg)


def lv95_to_wgs84(e: float, n: float) -> tuple[float, float]:
    """Approximate CH1903+/LV95 -> WGS84 (lat, lon) in decimal degrees.

    swisstopo's published approximation formulas ("Näherungsformeln"),
    accurate to ~1 m -- plenty for the FreeCAD Site Latitude/Longitude and
    IfcSite RefLatitude/RefLongitude reference fields fed from it."""
    y = (e - 2_600_000.0) / 1_000_000.0
    x = (n - 1_200_000.0) / 1_000_000.0
    lon = (2.6779094 + 4.728982 * y + 0.791484 * y * x
           + 0.1306 * y * x * x - 0.0436 * y ** 3)
    lat = (16.9023892 + 3.238272 * x - 0.270978 * y * y
           - 0.002528 * x * x - 0.0447 * y * y * x - 0.0140 * x ** 3)
    return lat * 100.0 / 36.0, lon * 100.0 / 36.0


def _fmt_lv95(v: float) -> str:
    """Swiss thousands-separated coordinate, e.g. 2753295.017 -> "2'753'295.02"."""
    return f"{v:,.2f}".replace(",", "'")


def _fmt_elevation(v: float) -> str:
    """Altitude with up to 3 decimals, trailing zeros stripped ("600",
    "600.54", "600.543") — a real third decimal is kept, padding zeros are
    not."""
    return f"{v:.3f}".rstrip("0").rstrip(".")


def origin_text_lines(proj) -> list[str]:
    """The CH1903+/LV95 origin annotation placed next to each plan's north
    symbol: E and N each on their own line, altitude on the third as
    "+/- 0.00 = <elevation> m ü. M." (same format as z0_altitude_text's Z0
    Level annotation, so the two read consistently). Only the fields
    actually set contribute a line; [] when none are set (no text object is
    emitted/exported then). Single source for the FreeCAD macro's
    Draft::Text and dxf_export's MTEXT — the two can't drift."""
    lines: list[str] = []
    e = getattr(proj, "origin_e", None)
    n = getattr(proj, "origin_n", None)
    alt = getattr(proj, "origin_elevation", None)
    if e is not None:
        lines.append(f"E {_fmt_lv95(e)}")
    if n is not None:
        lines.append(f"N {_fmt_lv95(n)}")
    if alt is not None:
        lines.append(f"+/- 0.00 = {_fmt_elevation(alt)} m ü. M.")
    return lines


def z0_altitude_text(proj) -> str | None:
    """The altitude annotation above the Z0 Level line, e.g.
    "+/- 0.00 = 600 m ü. M."; None when origin_elevation is unset."""
    alt = getattr(proj, "origin_elevation", None)
    if alt is None:
        return None
    return f"+/- 0.00 = {_fmt_elevation(alt)} m ü. M."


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
            drawing_number=(int(s["drawing_number"]) if "drawing_number" in s else None),
            building=str(s.get("building", "")),
        )

    def parse_plan_region(r: dict, plan_name: str) -> PlanRegionDef:
        if r["z_bottom"] >= r["z_top"]:
            raise ValueError(
                f"Plan '{plan_name}' region '{r['name']}': z_bottom "
                f"({r['z_bottom']}) must be less than z_top ({r['z_top']})"
            )
        return PlanRegionDef(
            name=r["name"],
            points=[list(r["points"][0]), list(r["points"][1])],
            z_bottom=float(r["z_bottom"]),
            z_top=float(r["z_top"]),
            angle_deg=float(r.get("angle_deg", 0.0)),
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
            drawing_number=(int(p["drawing_number"]) if "drawing_number" in p else None),
            building=str(p.get("building", "")),
            regions=[parse_plan_region(r, p["name"]) for r in p.get("regions", [])],
        )

    # ── Clouds: new [[clouds]] list, or legacy single las_file ────────────────
    raw_clouds = data.get("clouds")
    if raw_clouds:
        clouds = [
            CloudDef(
                name=str(c["name"]),
                path=_resolve_cloud(c["path"], f"Cloud '{c.get('name')}'"),
            )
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
    # Identity pass: keep the TOML name as `title`, make `name` unique by
    # folding in the building where a bare name repeats (qualified_names).
    _elems = facades + sections + plans
    for _el, _uid in zip(_elems, qualified_names([(e.name, e.building) for e in _elems])):
        _el.title = _el.name
        _el.name = _uid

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

    # dark_background's own default tracks transparent_background when not
    # given explicitly: an opaque render stays dark-ink-on-white-paper (the
    # old, unaffected default); only a transparent render defaults to light
    # ink, since that's the one polarity FreeCAD's live GPU re-tint macro
    # (ScanArcLightDark.FCMacro) can reliably brighten back to -- see this
    # module's docstring and that macro's own docstring.
    transparent_background = bool(proj.get("transparent_background", False))
    dark_background = bool(proj.get("dark_background", transparent_background))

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
        transparent_background=transparent_background,
        dark_background=dark_background,
        tile_big_png=bool(proj.get("tile_big_png", False)),
        # A custom project-local template path is no longer supported (see
        # BUILTIN_TEMPLATE_SENTINEL's docstring) -- ANY truthy `page_template`
        # (the sentinel, or a legacy custom path from an older TOML) means
        # "print pages on", always resolved to the bundled SVG matching
        # `paper_size`, never a stored path's actual content.
        page_template=(
            bundled_template_path(proj.get("paper_size", PAPER_SIZE_OPTIONS[0]))
            if proj.get("page_template") else None
        ),
        project_code=proj.get("project_code", ""),
        project_street=proj.get("project_street", ""),
        project_town=proj.get("project_town", ""),
        owner_name=proj.get("owner_name", ""),
        owner_address1=proj.get("owner_address1", ""),
        owner_address2=proj.get("owner_address2", ""),
        owner_label=proj.get("owner_label", OWNER_LABEL_OPTIONS[0]),
        project_title=proj.get("project_title", ""),
        building_name=proj.get("building_name", ""),
        plan_type=proj.get("plan_type", PLAN_TYPES[0]),
        drawn_by=proj.get("drawn_by", ""),
        drawn_date=proj.get("drawn_date", ""),
        scale=proj.get("scale", SCALE_OPTIONS[0]),
        paper_size=proj.get("paper_size", PAPER_SIZE_OPTIONS[0]),
        origin_e=float(proj["origin_e"]) if proj.get("origin_e") is not None else None,
        origin_n=float(proj["origin_n"]) if proj.get("origin_n") is not None else None,
        origin_elevation=(
            float(proj["origin_elevation"]) if proj.get("origin_elevation") is not None else None
        ),
        north_deg=float(proj.get("north_deg", 0.0)),
    )
