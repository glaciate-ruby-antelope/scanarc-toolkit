"""
Generate a FreeCAD Python macro (.FCMacro) that imports all section images as
Image::ImagePlane objects inside a BIM (Arch) hierarchy, in a flat 2D drafting
layout at Z=-10cm.

BIM hierarchy
-------------
    Site
     └ Building (<project name>)
        ├ Plans     (group)
        │   └ <Level per plan>     : image + 2 datums
        ├ Facades   (group)
        │   └ <Level per facade>   : image + 2 datums + section line
        └ Sections  (group)
            └ <Level per section>  : image + 2 datums + section line

Each Level is an Arch ``BuildingPart``.  Double-clicking a Level activates it,
so any Draft/BIM geometry the user draws afterwards is filed inside that Level
automatically — this is the grouping benefit of the BIM workbench over Draft.
Plans are flagged as IFC "Building Storey"; facades/sections stay generic Levels.

The three intermediate groups (Plans / Facades / Sections) are plain
``App::DocumentObjectGroup`` containers, emitted only for the types present.

Flat layout (unchanged from the Draft version)
----------------------------------------------
All images are placed on the XY plane (top working plane) at Z=-100mm, in three
bands (top view, bottom -> top in Y):

Band 1 — Floor plans at their real-world XY centre, so the cloud origin (0,0)
maps to FreeCAD (0,0).  Multiple plans stack (toggle visibility).  Each plan
carries its two corner datums.

Band 2 — For every facade/section: its two datum crosses (the plan's corner
datums rigidly mapped into this element's frame) plus its section line (the
P1->P2 pick laid horizontal on a shared centreline = the section-plane level).

Band 3 — For every facade/section: the rendered image, sitting directly above
its band-2 column (same X), with floor (Z=0) at the bottom.  All images share
the same Z=0 level so the same Y is the same real-world height on every image.
A single black "Z0 Level" line marks Z=0 across the band.

Every Level contains exactly one image and two datum points (plans), plus a
section line (facades/sections).  A datum is a black cross (two 4 m lines
through the centre) with a single centre vertex as the snap target.  Because the
mapping that lays a section line horizontal is rigid, |A-B| is identical on the
plan and on the section, so the two datum pairs share separation and can be
overlaid by rotation.

Workflow — align a plan Level to a facade/section:
  1. Duplicate the plan Level (Ctrl+D).
  2. Draft Move: snap plan-copy "Datum A" onto the section's "Datum A".
  3. Draft Rotate around A: align plan-copy "Datum B" to the section's "Datum B".
  4. The plan copy lands exactly aligned to that section's plane.
"""

from pathlib import Path

from PIL import Image

# Layout math (band placement, scale, datum/section-line positions) lives in
# layout.py so the DXF/IFC exporters share it; the constants are re-exported
# here for back-compat.
from .layout import (          # noqa: F401  (re-exports)
    _Z_FLAT_MM, _CROSS_OFFSET_MM, _GAP_BETWEEN_MM, _GAP_PLAN_MM,
    _DATUM_ARM_MM, _REF_SIZE_MM, _MIN_SCALE,
    _ident, Layout, load_layout,
)
from .project import compute_drawing_numbers

# Our renders are large but trusted local files; PIL's decompression-bomb
# limit (~89 MP) is below a routine 2 mm/px facade render.
Image.MAX_IMAGE_PIXELS = None

# FreeCAD's Image workbench loads via the same Qt image machinery as QCAD/
# LibreCAD (see dxf_export._CAD_DECODE_BUDGET) and hits the same ~128 MB
# decoded-image allocation ceiling -- an oversized ImagePlane silently shows
# as a blank/white rectangle instead of erroring, which is what motivated
# this budget in the first place. Stay safely under it.
_CAD_DECODE_BUDGET = 96 * 1024 * 1024

# Print scale for every TechDraw page comes from proj.scale (one of
# project.SCALE_OPTIONS, GUI: Title Block info > Scale) -- fixed per project,
# not estimated per element. Trying to guess a good starting value from the
# raw image size before any view exists was more confusing than useful, so
# that estimation logic was removed in v0.15.1. This is the fallback used
# only when proj is None / proj.scale is unset (matches SCALE_OPTIONS[0]).
_DEFAULT_SCALE = "1:100"


def _scale_denominator(scale: str) -> int:
    """Parse "1:N" -> N (the DraftView's numeric Scale is 1/N). Falls back to
    the project default's denominator if the string is somehow malformed."""
    try:
        return int(scale.split(":")[1])
    except (IndexError, ValueError):
        return int(_DEFAULT_SCALE.split(":")[1])


def _decoded_bytes(size: tuple[int, int], mode: str) -> int:
    """Estimate the decoded in-memory size FreeCAD's image loader will allocate."""
    w, h = size
    return w * h * (1 if mode in ("L", "1") else 4)


def _prepare_image(filepath: str, warnings: list[str], owner: str) -> str:
    """Path the macro should reference for this image.

    Returns `filepath` unchanged when it fits the decode budget, or is
    missing/unreadable (`_upsert_plane` already reports that case at macro-
    execution time, so nothing changes here). Otherwise writes (or reuses) a
    downsampled `<stem>_fcview.png` sidecar next to it and returns that path
    instead -- same convention as dxf_export's `_dxfview.png`. The full-
    resolution PNG is left untouched.
    """
    src = Path(filepath)
    try:
        with Image.open(src) as im:
            size, mode = im.size, im.mode
    except OSError:
        return filepath
    if _decoded_bytes(size, mode) <= _CAD_DECODE_BUDGET:
        return filepath
    scale = (_CAD_DECODE_BUDGET / _decoded_bytes(size, mode)) ** 0.5
    new_size = (max(1, int(size[0] * scale)), max(1, int(size[1] * scale)))
    sidecar = src.with_name(src.stem + "_fcview.png")
    if not sidecar.is_file() or sidecar.stat().st_mtime < src.stat().st_mtime:
        with Image.open(src) as im:
            im.resize(new_size, Image.Resampling.LANCZOS).save(sidecar)
    warnings.append(
        f"{owner}: {src.name} ({size[0]}x{size[1]}) exceeds what FreeCAD's "
        f"Image workbench can reliably display — macro references a "
        f"downsampled copy {sidecar.name} ({new_size[0]}x{new_size[1]}); the "
        "full-resolution PNG is unchanged."
    )
    return str(sidecar)




_MACRO_HEADER = '''\
#!/usr/bin/env python3
# cloud2section — FreeCAD BIM import macro
# Generated automatically — do not edit.
# Regenerate:  cloud2section run <project.toml>
#
# Builds a BIM (Arch) hierarchy:
#   Site
#    └ Building (<project>)
#       ├ Plans      (group) → one Level per plan      (image + 2 datums)
#       ├ Facades    (group) → one Level per facade    (image + 2 datums + line)
#       └ Sections   (group) → one Level per section   (image + 2 datums + line)
#
# Each Level is an Arch BuildingPart: double-click it to activate, then draw —
# your Draft/BIM lines land inside that Level automatically.
#
# Layout is unchanged from the Draft version: every image is flat on XY at
# Z=-100 mm, in three bands (plans / datums+section-lines / images), with the
# same real-world height on the same Y across all facades and sections.
# A black "Z0 Level" line marks Z=0 across the image band.
#
# Align a plan Level to a facade/section (datum crosses share |A-B|):
#   1. Duplicate the plan Level.  2. Draft Move: snap its Datum A -> section Datum A.
#   3. Draft Rotate around A: align Datum B -> section Datum B.

import json
import os
import Part
import FreeCAD
try:
    import FreeCADGui
except ImportError:                           # headless (freecadcmd)
    FreeCADGui = None

try:
    import Arch
except Exception as exc:                      # pragma: no cover - runs in FreeCAD
    Arch = None
    FreeCAD.Console.PrintError(
        "[cloud2section] Arch/BIM workbench not available: %s\\n"
        "  Enable the BIM workbench, then re-run this macro.\\n" % exc)

doc = FreeCAD.activeDocument()
if doc is None:
    doc = FreeCAD.newDocument("Sections")


def _find_by_key(key):
    """An existing Arch container (Site/Building/Level) tagged with this stable
    cloud2section identity key (C2SKey), if any. Arch objects carry an IfcType
    property; images/datums/lines do not — so a Level never collides with
    same-named geometry placed inside it. Keying off C2SKey (not Label) means
    a Level's displayed Label can carry a plan number that shifts on reorder
    without losing track of the object -- Arch.makeSite/makeBuilding/
    makeBuildingPart don't accept a controllable internal object Name, so
    Label was the only other option and would silently duplicate objects
    (orphaning any user content filed inside the old one) every time a
    numbered label changed."""
    for o in doc.Objects:
        if getattr(o, "C2SKey", None) == key and hasattr(o, "IfcType"):
            return o
    return None


def _find_by_label(label):
    """Migration fallback: match by exact Label, the lookup method used before
    C2SKey existed. Only consulted when no object has adopted `key` yet, so a
    document built by an older macro version is adopted in place (its C2SKey
    is then set) instead of duplicated."""
    for o in doc.Objects:
        if getattr(o, "Label", None) == label and hasattr(o, "IfcType"):
            return o
    return None


def _adopt_key(obj, key):
    if "C2SKey" not in obj.PropertiesList:
        obj.addProperty("App::PropertyString", "C2SKey", "cloud2section",
                         "Stable identity for idempotent macro re-runs -- do not edit.")
    obj.C2SKey = key


def _set_str_props(obj, values):
    """Set a batch of string metadata onto an object, preferring whatever
    property with that name already exists (e.g. Arch::Site's native Address/
    PostalCode/City, Arch::Building's native BuildingName) and only creating a
    new custom cloud2section-namespaced property when nothing already fits.
    Write-only decoration either way: cloud2section is still the source of
    truth, values are stamped from Python at generation time and never read
    back -- this just makes them inspectable in FreeCAD's own property editor,
    using the standard IFC/Arch field when one exists instead of a duplicate."""
    for pname, pval in values.items():
        if pname not in obj.PropertiesList:
            obj.addProperty("App::PropertyString", pname, "cloud2section",
                             "cloud2section metadata (reference only).")
        try:
            setattr(obj, pname, pval or "")
        except Exception:
            pass


def _upsert_site(label, info):
    key = "Site"
    obj = _find_by_key(key) or _find_by_label(label)
    if obj is None and Arch is not None:
        obj = Arch.makeSite()
    if obj is not None:
        obj.Label = label
        _adopt_key(obj, key)
        _set_str_props(obj, info)
    return obj


def _upsert_building(label, legacy_label, info):
    key = "Building"
    obj = _find_by_key(key) or _find_by_label(label) or _find_by_label(legacy_label)
    if obj is None and Arch is not None:
        obj = Arch.makeBuilding()
    if obj is not None:
        obj.Label = label
        _adopt_key(obj, key)
        _set_str_props(obj, info)
    return obj


def _upsert_level(key, label, legacy_label, storey=False, plan_number=None, plan_name=""):
    """Arch BuildingPart used as a grouping/drawing container (a BIM Level).
    Returns (obj, created) -- created is True only the first time this Level's
    key is seen, so callers can seed once-only content without resurrecting it
    after the user deletes it."""
    obj = _find_by_key(key)
    created = obj is None
    if obj is None:
        obj = _find_by_label(label) or _find_by_label(legacy_label)
    if obj is None and Arch is not None:
        obj = Arch.makeBuildingPart()
    if obj is not None:
        obj.Label = label
        _adopt_key(obj, key)
        if storey:
            try:
                obj.IfcType = "Building Storey"
            except Exception:
                pass
        _set_str_props(obj, {"PlanName": plan_name})
        if "PlanNumber" not in obj.PropertiesList:
            obj.addProperty("App::PropertyInteger", "PlanNumber", "cloud2section",
                             "cloud2section metadata (reference only).")
        try:
            obj.PlanNumber = plan_number or 0
        except Exception:
            pass
    return obj, created


def _upsert_group(name, label):
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("App::DocumentObjectGroup", name)
    obj.Label = label
    return obj


_PATH_REMAP_FILE = os.path.join(
    os.path.expanduser("~"), ".config", "cloud2section", "path_remap.json")

_path_remap_rules = None   # cached on first use, per macro run


def _load_path_remap():
    """Machine-local file-path substitution rules, read once per macro run
    from ~/.config/cloud2section/path_remap.json -- NOT part of the project,
    so the same generated macro can resolve its embedded absolute paths
    (element images, and the print-page title-block template SVG -- see
    _resolve_path's callers) correctly on a machine where the project folder
    is reached under a different root than the one baked in at generation
    time (e.g. a server share at the office vs. a Syncthing copy or an
    external drive elsewhere -- or the same machine after the project folder
    was renamed/moved). Missing/unreadable/malformed file -> no rules, same
    behaviour as before this existed. Format: a JSON list of {"from": "<old
    prefix>", "to": "<new prefix>"} objects, tried in order -- put more
    specific rules (e.g. one project whose folder name differs beyond the
    mount root) before more general ones."""
    global _path_remap_rules
    if _path_remap_rules is None:
        rules = []
        try:
            with open(_PATH_REMAP_FILE, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            for rule in data:
                frm, to = rule.get("from"), rule.get("to")
                if frm and to:
                    rules.append((frm, to))
        except (OSError, ValueError, AttributeError, TypeError):
            pass
        _path_remap_rules = rules
    return _path_remap_rules


def _resolve_path(filepath):
    """`filepath` unchanged if it already exists; otherwise the first
    path_remap prefix substitution (see _load_path_remap) whose result exists
    on disk. Falls back to the original (still-missing) path when no rule
    applies, so callers' existing missing-file handling is unaffected when
    path_remap.json is absent or none of its rules match. Used for both
    element image paths (_upsert_plane) and the print-page title-block
    template path (_upsert_page)."""
    if os.path.isfile(filepath):
        return filepath
    for frm, to in _load_path_remap():
        if filepath.startswith(frm):
            candidate = to + filepath[len(frm):]
            if os.path.isfile(candidate):
                return candidate
    return filepath


def _upsert_plane(name, label, filepath, cx_mm, cy_mm, cz_mm,
                  xsize_mm, ysize_mm, alpha_deg=0.0):
    filepath = _resolve_path(filepath)
    if not os.path.isfile(filepath):
        FreeCAD.Console.PrintError(f"[cloud2section] Image not found: {filepath}\\n")
        return None
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Image::ImagePlane", name)
    obj.Label     = label
    obj.ImageFile = filepath
    obj.XSize     = xsize_mm
    obj.YSize     = ysize_mm
    rot = FreeCAD.Rotation(FreeCAD.Vector(0, 0, 1), alpha_deg)
    obj.Placement = FreeCAD.Placement(FreeCAD.Vector(cx_mm, cy_mm, cz_mm), rot)
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.Transparency = 0
            obj.ViewObject.Selectable   = False
        except Exception:
            pass
    return obj


def _upsert_line(name, label, x1, y1, x2, y2, cz_mm,
                 color=(0.0, 0.0, 0.0), width=2.0):
    """Coloured line between two XY positions."""
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.makeLine(
        FreeCAD.Vector(x1, y1, cz_mm),
        FreeCAD.Vector(x2, y2, cz_mm))
    obj.Label = label
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.LineColor = color
            obj.ViewObject.LineWidth = width
        except Exception:
            pass
    return obj


def _upsert_datum_pair(name, label, ax_mm, ay_mm, bx_mm, by_mm, cz_mm, arm_mm={datum_r}):
    """Both datum crosses (Datum A + Datum B) as ONE object -- two black crosses
    (each one horizontal + one vertical line through its centre), each with its
    own centre vertex as an independently snappable point. Each line is
    2*arm_mm long. Snap to a centre via endpoint snap (its vertex) or the
    lines' intersection. Kept as two full crosses (not just two points) so the
    Move-A/Rotate-B alignment workflow and the |A-B| separation guarantee are
    unaffected by merging what used to be two separate objects."""
    def _cross(cx, cy):
        c = FreeCAD.Vector(cx, cy, cz_mm)
        hx = FreeCAD.Vector(arm_mm, 0, 0)
        vy = FreeCAD.Vector(0, arm_mm, 0)
        return [Part.makeLine(c.sub(hx), c.add(hx)),
                Part.makeLine(c.sub(vy), c.add(vy)),
                Part.Vertex(c)]
    obj = doc.getObject(name)
    if obj is None:
        obj = doc.addObject("Part::Feature", name)
    obj.Shape = Part.Compound(_cross(ax_mm, ay_mm) + _cross(bx_mm, by_mm))
    obj.Label = label
    if getattr(obj, "ViewObject", None):      # None when headless (freecadcmd)
        try:
            obj.ViewObject.LineColor  = (0.0, 0.0, 0.0)
            obj.ViewObject.LineWidth  = 2.0
            obj.ViewObject.PointColor = (0.0, 0.0, 0.0)
            obj.ViewObject.PointSize  = 6.0
        except Exception:
            pass
    return obj


def _upsert_page(name, label, template_path, editable_texts):
    """Get-or-create a TechDraw page bound to an SVG title-block template,
    refreshing its editable text fields (see freecad:editable in the SVG).
    Starts with no Views -- the user assembles the actual drawing by hand."""
    template_path = _resolve_path(template_path)
    tmpl_name = name + "Template"
    tmpl = doc.getObject(tmpl_name)
    if tmpl is None:
        tmpl = doc.addObject("TechDraw::DrawSVGTemplate", tmpl_name)
    tmpl.Template = template_path
    tmpl.Label = label + " Template"
    page = doc.getObject(name)
    if page is None:
        page = doc.addObject("TechDraw::DrawPage", name)
    page.Template = tmpl
    page.Label = label
    try:
        current = dict(tmpl.EditableTexts)
        current.update(editable_texts)
        tmpl.EditableTexts = current
    except Exception as exc:
        FreeCAD.Console.PrintError(
            f"[cloud2section] Could not set template fields on {label}: {exc}\\n")
    return page


def _upsert_draft_view(name, page, source_group, scale):
    """Live view of the element's (initially empty) "To print" group on its
    TechDraw page, at the default print scale. The user's own hand-drafted
    content, filed into that group afterward, then shows up on the page
    without any further setup.

    Source is a SINGLE App::PropertyLink (not a list) -- passing [source_group]
    here previously raised a silently-swallowed TypeError, which is why Scale
    and page.addView() (both after it in the same try) never ran either: the
    view object was created but left with Source empty and off the page,
    stranded at the document root instead of nested under it.

    X is nudged left of centre by half the title block's ~6cm width (it sits
    on the page's right edge, rotated), so the drawing reads as centred in
    the remaining (negative) space rather than centred on the full page --
    vertical (Y) needs no such adjustment, the title block doesn't affect it."""
    view = doc.getObject(name)
    try:
        if view is None:
            view = doc.addObject("TechDraw::DrawViewDraft", name)
        view.Source = source_group
        view.Scale = scale
        view.X = -30.0
        if page is not None and view not in getattr(page, "Views", []):
            page.addView(view)
    except Exception as exc:
        FreeCAD.Console.PrintError(
            f"[cloud2section] Could not add print view {name}: {exc}\\n")
    return view


def _nest(parent, *children):
    """File children into a group-like parent (Site / Building / group / Level)."""
    if parent is None:
        return
    for c in children:
        if c is None:
            continue
        try:
            if c not in parent.Group:
                parent.addObject(c)
        except Exception:
            try:
                Arch.addComponents(c, parent)
            except Exception:
                pass

'''

_MACRO_FOOTER = '''\

doc.recompute()
if FreeCAD.GuiUp and FreeCADGui is not None:
    try:
        FreeCADGui.activeDocument().activeView().viewTop()
        FreeCADGui.SendMsgToActiveView("ViewFit")
    except Exception:
        pass
FreeCAD.Console.PrintMessage(
    "[cloud2section] Done — {n} image(s) loaded into Site > Building.\\n"
    "  Plans / Facades / Sections groups, each holding Level objects (BuildingParts).\\n"
    "  Double-click a Level to activate it, then draw — your lines land inside it.\\n"
    "  Z0 Level line = Z=0 across the image band.\\n"
    "  Align plan to section: duplicate plan Level -> Move Datum A -> Rotate Datum B.\\n"
)
'''


def generate_macro(metadata_path: Path, macro_path: Path, proj=None) -> list[str]:
    """Read sections.json and write a FreeCAD BIM macro to macro_path.

    Returns any oversized-image sidecar warnings (see `_prepare_image`).
    `proj` (a `project.Project`), if given and has `page_template` set, adds a
    TechDraw print page + an empty "To print" group per element.
    """
    layout = load_layout(metadata_path)
    warnings: list[str] = []
    macro_path.write_text(render_macro(layout, warnings, proj), encoding="utf-8")
    return warnings


def _split_postal_city(project_town: str) -> tuple[str, str]:
    """Split a "8000 Zürich"-style project_town string into (postal_code,
    city) for Arch::Site's native PostalCode/City properties. The leading
    whitespace-delimited token is the postal code ONLY if it contains a
    digit (a real postal code always does); otherwise the whole string is
    just a city name with no code ("Beta town" must not split into postal
    code "Beta" + city "town") and goes entirely into city."""
    parts = project_town.strip().split(None, 1)
    if len(parts) == 2 and any(ch.isdigit() for ch in parts[0]):
        return parts[0], parts[1]
    return "", project_town.strip()


def render_macro(layout: Layout, warnings: list[str] | None = None, proj=None) -> str:
    """Emit the macro text for a computed Layout (pure string builder).

    Appends any oversized-image sidecar notices to `warnings` if given (see
    `_prepare_image`) -- the macro then references the downsampled sidecar
    instead of the full-resolution PNG for that element.

    `proj`, if given and has a truthy `page_template`, additionally emits (per
    element with `include_layout=True`) a TechDraw page bound to that SVG
    template with its title-block fields filled from `proj` + the element's
    own name, plus an empty "To print" group + a live DraftView of it, for the
    user's own hand-drafted content. `proj=None` (the default) leaves the
    per-element output byte-identical to before this feature existed.
    """
    if warnings is None:
        warnings = []
    page_template = str(proj.page_template) if proj and proj.page_template else None
    header = _MACRO_HEADER.replace("{datum_r}", f"{layout.arm:.1f}")
    lines  = [header]

    # Drawing numbers (100+/200+/300+) and per-element include_layout, looked
    # up by name -- ElementLayout itself carries no such flag, so this reads
    # straight from the Project's own facade/section/plan lists, whose order
    # is the tree-view order. Only computed when there's a template to print
    # onto at all (an unset page_template makes numbering moot).
    if page_template and proj:
        # compute_drawing_numbers also assigns a 900+ filename-only number to
        # excluded elements (see cli.py); render_macro must only ever surface
        # the include_layout=True half below -- gated per-element via
        # include_by_name, not by filtering this dict itself.
        numbers = compute_drawing_numbers(proj)
        include_by_name = {
            "plan":    {p.name: p.include_layout for p in proj.plans},
            "facade":  {f.name: f.include_layout for f in proj.facades},
            "section": {s.name: s.include_layout for s in proj.sections},
        }
        scale = getattr(proj, "scale", None) or _DEFAULT_SCALE
    else:
        numbers = {"plan": {}, "facade": {}, "section": {}}
        include_by_name = {"plan": {}, "facade": {}, "section": {}}
        scale = _DEFAULT_SCALE
    scale_denom = _scale_denominator(scale)

    # ── BIM hierarchy: Site > Building > type groups ──────────────────────────
    postal_code, city = _split_postal_city(proj.project_town if proj else "")
    site_info = {
        "Address":    proj.project_street if proj else "",
        "PostalCode": postal_code,
        "City":       city,
    }
    lines.append("# ── Site > Building")
    lines.append(f"_site = _upsert_site('Site', {site_info!r})")
    building_label = (proj.project_code if proj and proj.project_code else layout.project)
    building_info = {
        "ProjectCode":   proj.project_code if proj else "",
        "ProjectTitle":  proj.project_title if proj else "",
        "BuildingName":  proj.building_name if proj else "",
        "OwnerName":     proj.owner_name if proj else "",
        "OwnerAddress1": proj.owner_address1 if proj else "",
        "OwnerAddress2": proj.owner_address2 if proj else "",
        "PlanType":      proj.plan_type if proj else "",
        "DrawnBy":       proj.drawn_by if proj else "",
        "DrawnDate":     proj.drawn_date if proj else "",
    }
    lines.append(
        f"_building = _upsert_building({repr(building_label)}, {repr(layout.project)}, "
        f"{building_info!r})"
    )
    lines.append("_nest(_site, _building)")
    lines.append("")

    # Plans / Facades / Sections groups under the Building; each Level (one per
    # image) is filed under the group matching its type. Only emit folders present.
    _FOLDERS = {
        "plan":    ("FolderPlans",    "Plans",    "_folder_plans"),
        "facade":  ("FolderFacades",  "Facades",  "_folder_facades"),
        "section": ("FolderSections", "Sections", "_folder_sections"),
    }
    present_types = {el.kind for el in layout.elements}
    lines.append("# ── Type groups under the Building (Plans / Facades / Sections)")
    for t in ("plan", "facade", "section"):
        if t in present_types:
            gname, glabel, gvar = _FOLDERS[t]
            lines.append(f"{gvar} = _upsert_group({repr(gname)}, {repr(glabel)})")
            lines.append(f"_nest(_building, {gvar})")
    lines.append("")

    # A single "Layout" group holds every element's Page (+ its Template and
    # DraftView, both auto-claimed as tree children of the Page) -- Pages no
    # longer nest inside their element's Level. Created here so `_layout` is
    # available to the per-element loop below, but only actually filed under
    # the Building at the very end (after Z0Line), so it sits at the bottom
    # of Building's children regardless of when its content was added.
    if page_template:
        lines.append("_layout = _upsert_group('Layout', 'Layout')")
        lines.append("")

    for el in layout.elements:
        img, da, db, sl = el.image, el.datum_a, el.datum_b, el.section_line
        base = _ident(el.name)
        include_layout = include_by_name[el.kind].get(el.name, False)
        # Only the include_layout=True half of `numbers` is a layout number
        # -- an excluded element's 900+ filename number must never appear in
        # its Level label or PlanNr field (see compute_drawing_numbers).
        number = numbers[el.kind].get(el.name) if include_layout else None
        level_label = f"{number} {el.name}" if number is not None else el.name

        lines.append(f"# ── {el.name}")
        # The Level (BuildingPart) is the per-element container the user draws
        # into. Keyed by `base` (stable across reorders) rather than by the
        # displayed label, which may carry a plan number that shifts.
        lines.append(
            f"_level, _level_created = _upsert_level({repr(base)}, {repr(level_label)}, "
            f"{repr(el.name)}, storey={el.kind == 'plan'}, "
            f"plan_number={number!r}, plan_name={repr(el.name)})"
        )
        macro_filepath = _prepare_image(img.filepath, warnings, el.name)
        lines.append(
            f"_img = _upsert_plane({repr(img.name)}, {repr(img.label)}, "
            f"{repr(macro_filepath)}, "
            f"{img.cx:.3f}, {img.cy:.3f}, {img.cz:.1f}, "
            f"{img.xsize:.3f}, {img.ysize:.3f})"
        )
        lines.append(
            f"_datum = _upsert_datum_pair({repr(base + 'Datum')}, {repr(el.name + ' Datum')}, "
            f"{da.cx:.3f}, {da.cy:.3f}, {db.cx:.3f}, {db.cy:.3f}, {da.cz:.1f})"
        )
        if sl is None:
            lines.append(f"_nest(_level, _img, _datum)")
        else:
            lines.append(
                f"_sl = _upsert_line({repr(sl.name)}, {repr(sl.label)}, "
                f"{sl.x1:.3f}, {sl.y1:.3f}, {sl.x2:.3f}, {sl.y2:.3f}, "
                f"{sl.z:.1f}, {sl.color!r}, {sl.width})"
            )
            lines.append(f"_nest(_level, _img, _datum, _sl)")

        if page_template and include_layout:
            toprint_name = base + "ToPrint"
            page_name = base + "Page"
            # ":" is invalid/unwelcome in exported PDF filenames -- this
            # string is also the Page's Label (drives the suggested PDF
            # filename), so the scale's ":" becomes "-" here specifically.
            # The standalone "Scale" field below keeps the normal ":" form.
            plan_nr = f"{proj.project_code} {number} {el.name} A3 {scale}".strip()
            plan_nr = plan_nr.replace(":", "-")
            editable_texts = {
                "ProjectName":    proj.project_title,
                "ProjectStreet":  proj.project_street,
                "ProjectTown":    proj.project_town,
                "OwnerName":      proj.owner_name,
                "OwnerAddress1":  proj.owner_address1,
                "OwnerAddress2":  proj.owner_address2,
                "BuildingName":   proj.building_name,
                "PlanName":       el.name,
                "PlanType":       proj.plan_type,
                "DrawnInfo":      f"Gezeichnet von {proj.drawn_by} {proj.drawn_date}".strip(),
                "Scale":          scale,
                "PlanNr":         plan_nr,
            }
            lines.append(
                f"_toprint = _upsert_group({repr(toprint_name)}, {repr(el.name + ' To print')})"
            )
            lines.append("_nest(_level, _toprint)")
            lines.append(
                f"_page = _upsert_page({repr(page_name)}, {repr(plan_nr)}, "
                f"{repr(page_template)}, {editable_texts!r})"
            )
            lines.append("_nest(_layout, _page)")
            lines.append(
                f"_upsert_draft_view({repr(base + 'DraftView')}, _page, _toprint, "
                f"{1.0 / scale_denom!r})"
            )

        # File this Level under its type group.
        _parent_var = _FOLDERS[el.kind][2]
        lines.append(f"_nest({_parent_var}, _level)")
        lines.append("")

    # Global Z=0 reference line — filed under the Building (spans all sections).
    if layout.z0_line is not None:
        z0 = layout.z0_line
        lines.append("# ── Z0 Level: global Z=0 reference line (runs across the image band)")
        lines.append(
            f"_z0 = _upsert_line('Z0Line', 'Z0 Level', "
            f"{z0.x1:.3f}, {z0.y1:.3f}, {z0.x2:.3f}, {z0.y2:.3f}, "
            f"{z0.z:.1f})"
        )
        lines.append("_nest(_building, _z0)")
        lines.append("")

    # Layout group is filed last, so it sits at the bottom of Building's
    # children regardless of when its Pages were added to it above.
    if page_template:
        lines.append("_nest(_building, _layout)")
        lines.append("")

    lines.append(_MACRO_FOOTER.format(n=len(layout.elements)))
    return "\n".join(lines)
