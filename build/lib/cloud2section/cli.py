"""
cloud2section CLI

Commands
--------
  cloud2section init <name> <las_file>   -- create a project TOML template
  cloud2section run <project.toml>       -- process all sections and generate macro
  cloud2section info <project.toml>      -- print project summary without processing
"""

import json
import math
import multiprocessing as mp
import os
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import click
import laspy
import numpy as np

from .freecad_macro import generate_macro
from .geometry import define_vertical_plane, facade_alpha_degrees
from .project import (
    CloudDef, Project, SectionDef, PlanDef, Transform, compute_drawing_numbers,
    is_georeferenced, load_project, project_duplicate_names, resolve_world_transform,
)
from . import projection as _projection
from .projection import (
    generate_xray, generate_surface, generate_xray_plan_regions, overlay_section_cut,
    generate_xray_streaming, generate_surface_streaming, _paint_cut_pixels,
    _MAX_GRID_CELLS,
)


# ── helpers ─────────────────────────────────────────────────────────────────

def _warn_duplicate_names(proj: Project) -> None:
    """Visible [WARNING] for facades/sections/plans sharing a name (see
    project.name_key) -- they share one PNG / FreeCAD object namespace, so
    only one of each colliding group would survive the render/import."""
    for group in project_duplicate_names(proj):
        listed = ", ".join(f"{kind} '{name}'" for kind, name in group)
        click.echo(
            f"    [WARNING] Duplicate element name: {listed} -- only one of "
            "these will be rendered/imported; rename them to be unique, or "
            "give them different `building` values.",
            err=True,
        )


_INF_DEPTH = 10_000.0  # practical "infinity" — further than any real building

# Rough per-worker RAM budget used to size the default `--jobs 0` (auto)
# worker pool -- see _default_auto_jobs(). Deliberately conservative: a
# worker's actual peak scales with the project's cell_size and cloud size,
# which isn't known before rendering starts -- but render_mode IS known (the
# full job list is built before worker count is picked), and surface mode is
# far more memory-hungry than xray (v0.18.0's sort-based rasterize retains
# the whole in-slab point set at once; a single real 222M-point facade at
# 2mm/px measured ~21.5 GB peak RSS run sequentially -- see CLAUDE.md's
# "RAM-bounded chunked projection" addendum). Xray's voxel accumulation is
# bounded by n_voxel_layers and stays much cheaper. `--jobs N` remains the
# explicit override for a user who knows their specific project needs more
# or fewer than this picks.
_RAM_GB_PER_JOB_XRAY = 3.0
_RAM_GB_PER_JOB_SURFACE = 10.0
# ...but those flat figures are only FLOORS now: a worker's real render-time
# cost grows with the cloud's point count, and a flat budget sized on a
# ~100M-point project OOM-killed a real 246M-point, 3-cloud project (64 GB
# desktop, `--jobs 0` picked 5 workers at 10 GB each; each surface facade
# actually needed ~17 GB on top of the shared cloud -> 57 GB scope peak,
# killed). Measured on that project, run alone (peak RSS minus the ~7 GB
# resident cloud): full-depth surface facade ~17 GB (~70 B/pt), xray
# plan-with-regions/section ~5.5 GB (~23 B/pt; mostly projection's
# chunk-sized transients). Rounded up. The per-job budget is
# max(flat floor, bytes/pt x that job's point count) -- see
# `_job_render_gb` -- so small projects keep their old worker counts.
_RAM_BYTES_PER_PT_RENDER_XRAY = 24
_RAM_BYTES_PER_PT_RENDER_SURFACE = 72
# Reserved for the OS, the GUI process itself, and everything else running,
# on top of _available_ram_gb() already excluding memory actively in use.
_RAM_GB_RESERVED = 4.0
# Absolute ceiling regardless of cores/RAM -- a real crash (OOM-killed by the
# kernel) was observed at 15 workers on a 20-core/64 GB machine rendering a
# project with several large surface-mode facades (v0.16.0's flat MemTotal-
# based sizing let RAM "budget" scale up unboundedly with machine size,
# ignoring that a single worker's actual cost is highly variable and
# genuinely can spike into double-digit GB -- see the incident note in
# CLAUDE.md). This ceiling is a hard backstop independent of the RAM/core
# math above, not a specific measured safe number.
_AUTO_JOBS_CEILING = 8


def _available_ram_gb() -> float | None:
    """Currently available system RAM in GiB (not total installed), or None
    if it can't be determined (non-Linux, or /proc/meminfo unreadable).
    Mirrors projection._chunk_pts()'s MemAvailable reading -- deliberately
    NOT MemTotal (a fixed machine property): sizing the worker pool off total
    capacity ignores whatever else is already using RAM (browser, IDE, other
    apps), which is exactly what contributed to a real OOM crash -- MemTotal
    said 64 GB was free to use, but a meaningful chunk was already spoken
    for. `MemAvailable` is a live snapshot at pool-sizing time; it doesn't
    account for memory the *render itself* will additionally need later
    (that's what `_RAM_GB_RESERVED` and the per-job budgets are for), or for
    other apps launched after the pool starts."""
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) / (1024 * 1024)
    except (OSError, ValueError, IndexError):
        pass
    return None


def _default_auto_jobs(has_surface: bool = False, per_job_gb: float = 0.0) -> int:
    """Worker count for `--jobs 0` (auto): the largest of (cores, a rough RAM
    budget) that still respects both, so the same default scales sensibly
    between e.g. a 32 GB laptop and a 64 GB desktop instead of a flat cap
    that ignores machine size entirely. Falls back to the old flat cap of 4
    when available RAM can't be determined (matches pre-v0.16 behavior).

    `has_surface`: True if any job in the batch is render_mode="surface" --
    when so, every worker is budgeted at the higher `_RAM_GB_PER_JOB_SURFACE`
    rate, since the pool's scheduler doesn't know in advance which worker
    will pull which job (any of them could land a large surface render), so
    sizing off the cheaper xray rate while surface jobs are in the mix would
    silently reintroduce the OOM risk this function exists to prevent.

    `per_job_gb`: the batch's largest point-count-based render estimate
    (`_job_render_gb`); the flat per-mode figure is only a floor under it.
    Must be called AFTER the shared cloud is loaded -- `MemAvailable` then
    already excludes it (fork shares it copy-on-write, so it's paid once,
    not per worker)."""
    per_job = _RAM_GB_PER_JOB_SURFACE if has_surface else _RAM_GB_PER_JOB_XRAY
    return _auto_jobs_for_budget(max(per_job, per_job_gb))


def _auto_jobs_for_budget(per_job_gb: float) -> int:
    """Shared core of _default_auto_jobs, parameterized on a per-job RAM
    budget."""
    cpu_n = os.cpu_count() or 1
    ram_gb = _available_ram_gb()
    if ram_gb is None:
        return min(cpu_n, 4)
    budget = max(0.0, ram_gb - _RAM_GB_RESERVED)
    ram_jobs = max(1, int(budget // per_job_gb))
    return max(1, min(cpu_n, ram_jobs, _AUTO_JOBS_CEILING))

# Worker-process globals.  On Linux the pool uses the "fork" start method, so
# child processes inherit the parent's loaded cloud copy-on-write — no pickling
# of the (potentially multi-GB) arrays.  Set these BEFORE the pool is created.
#
# All project clouds are concatenated into ONE resident array set plus a parallel
# `source` tag (which cloud each point came from).  A render that uses every cloud
# passes the arrays through with no copy; a render that disables clouds masks by
# `source` and copies only the (typically small) enabled subset.
_WORKER_POINTS: np.ndarray | None = None
_WORKER_COLORS: np.ndarray | None = None
_WORKER_SOURCE: np.ndarray | None = None
_WORKER_NAME_TO_IDX: dict[str, int] | None = None


def _select_subset(
    points: np.ndarray,
    colors: np.ndarray | None,
    source: np.ndarray,
    name_to_idx: dict[str, int],
    clouds: list[str] | None,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray]:
    """Pick the points belonging to the selected clouds.

    ``clouds is None`` → all clouds: return the arrays unchanged (no copy).
    Otherwise build a boolean mask over ``source`` and slice — copying only the
    enabled subset. ``source`` is always returned too (sliced the same way) so
    surface renders can size each cloud's splat footprint independently — see
    generate_surface's per-cloud auto point size.
    """
    if clouds is None:
        return points, colors, source
    idx = np.array([name_to_idx[n] for n in clouds], dtype=source.dtype)
    mask = np.isin(source, idx)
    sub_pts = points[mask]
    sub_col = colors[mask] if colors is not None else None
    return sub_pts, sub_col, source[mask]


def _run_vertical_job(kw: dict) -> dict:
    """Pool entry point for a facade/section. `stream_clouds`, when set (see
    `run()`'s per-job streaming decision), skips the forked cloud globals
    entirely -- the job streams its own clouds from disk instead."""
    sel = kw.pop("clouds")
    kw.pop("_n_points", None)   # run()'s RAM-budget bookkeeping only
    stream_clouds = kw.pop("stream_clouds", None)
    if stream_clouds is not None:
        return _process_vertical(
            cloud=None, colors=None, source=None, name_to_idx=None,
            stream_clouds=stream_clouds, **kw
        )
    pts, col, src = _select_subset(
        _WORKER_POINTS, _WORKER_COLORS, _WORKER_SOURCE, _WORKER_NAME_TO_IDX, sel
    )
    return _process_vertical(
        cloud=pts, colors=col, source=src, name_to_idx=_WORKER_NAME_TO_IDX, **kw
    )


def _run_plan_job(kw: dict) -> dict:
    """Pool entry point for a plan. `stream_clouds`, when set (see `run()`'s
    per-job streaming decision), skips the forked cloud globals entirely --
    the job streams its own clouds from disk instead."""
    sel = kw.pop("clouds")
    kw.pop("_n_points", None)   # run()'s RAM-budget bookkeeping only
    stream_clouds = kw.pop("stream_clouds", None)
    if stream_clouds is not None:
        return _process_plan(
            cloud=None, colors=None, source=None, name_to_idx=None,
            stream_clouds=stream_clouds, **kw
        )
    pts, col, src = _select_subset(
        _WORKER_POINTS, _WORKER_COLORS, _WORKER_SOURCE, _WORKER_NAME_TO_IDX, sel
    )
    return _process_plan(
        cloud=pts, colors=col, source=src, name_to_idx=_WORKER_NAME_TO_IDX, **kw
    )


def _vertical_bounds(sec: SectionDef, proj: Project, sec_type: str) -> tuple[float, float]:
    """Return (w_min, w_max) for a vertical section.

    Positive w = outward (camera/scanner side of the plane). The GUI's
    direction triangle points the other way, at -w (see canvas.py) -- it
    points into the cut/view direction, not out toward the camera.

    Facades: fixed, non-configurable (v0.18.0) -- always the section-line
             plane (w=0) to full depth behind (-w, unbounded). `w_front`/
             `w_back`/`slab_depth` on a SectionDef are read nowhere in this
             branch; they're kept as dataclass fields only because sections
             (below) still use them -- inert for facades.
    Sections: unlike facades, the "front" slab (w_front, default 2 m) is what
             you're looking AT when following the direction triangle, so it
             sits on the -w side; "behind" (w_back, default 0 m) is behind
             the viewer, on the +w/camera side.
             [w_back, +w, behind viewer] → plane → [w_front slab, -w, matches
             the triangle].
    """
    if sec_type == "facade":
        return (-_INF_DEPTH, 0.0)
    else:  # cut section
        # Default: show 2 m in the direction of the cut (the -w/triangle
        # side), 0 m behind the viewer (+w). Legacy explicit slab_depth still
        # maps to the "behind" (+w) bound, as before.
        w_front = sec.w_front if sec.w_front is not None else 2.0
        if sec.w_back is not None:
            w_back = sec.w_back
        elif sec.slab_depth is not None:
            w_back = sec.slab_depth
        else:
            w_back = 0.0
        return (-w_front, +w_back)


def _merge_images(fresh_images: list[dict], meta_path: Path, proj) -> list[dict]:
    """Merge freshly rendered images with the previous sections.json.

    Used when only a subset was processed (``--only``). The FreeCAD macro layout
    (X positions, y_zero, datum mapping) is computed from ALL images present, so
    regenerating from a single image would reposition it. We rebuild the full
    image list in project-definition order, taking the freshly rendered metadata
    where available and falling back to the previous sections.json otherwise —
    so every untouched image keeps its exact placement and only the selected
    PNG(s) are refreshed. Images no longer in the TOML are dropped.
    """
    fresh = {(img["type"], img["name"]): img for img in fresh_images}
    old: dict = {}
    if meta_path.exists():
        try:
            with open(meta_path, encoding="utf-8") as f:
                for img in json.load(f).get("images", []):
                    old[(img["type"], img["name"])] = img
        except (OSError, ValueError, KeyError):
            old = {}
    ordered_keys = (
        [("facade", s.name)  for s in proj.facades]
        + [("section", s.name) for s in proj.sections]
        + [("plan", p.name)    for p in proj.plans]
    )
    merged = []
    for key in ordered_keys:
        if key in fresh:
            merged.append(fresh[key])
        elif key in old:
            merged.append(old[key])
    return merged


def _unlink_render_artifacts(png_path: Path) -> None:
    """Best-effort delete of one render PNG plus its CAD-decode sidecars:
    `<stem>_cadtile_r*_c*.png` (see layout.compute_image_tiles, the lossless
    tile crops shared by freecad_macro/dxf_export/ifc_export); `_cadview`/
    `_fcview`/`_dxfview` are pre-tiling legacy names, still swept here so
    pre-existing sidecars from older cloud2section versions don't become
    permanent orphans."""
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


def _cleanup_replaced_pngs(meta_path: Path, images: list[dict], out_dir: Path) -> None:
    """Delete output PNGs the previous sections.json referenced but the new
    image list no longer does (element renamed, deleted, or renumbered since
    the last run), plus their CAD sidecars — so the sections folder only ever
    holds the current version of each render. Must run BEFORE the new
    sections.json is written (it reads the old one). Only ``.png`` files
    directly inside ``out_dir`` are ever touched; anything else (a hand-moved
    file, an output_dir change between runs) is left alone."""
    if not meta_path.exists():
        return
    try:
        with open(meta_path, encoding="utf-8") as f:
            old_images = json.load(f).get("images", [])
    except (OSError, ValueError):
        return
    keep = {Path(img["filepath"]).resolve()
            for img in images if img.get("filepath")}
    out_res = out_dir.resolve()
    for img in old_images:
        fp = img.get("filepath")
        if not fp:
            continue
        p = Path(fp).resolve()
        if p in keep or p.parent != out_res or p.suffix.lower() != ".png":
            continue
        _unlink_render_artifacts(p)


def _reconcile_numbered_filenames(images: list[dict], proj) -> None:
    """Rename carried-over PNGs whose numbered filename no longer matches the
    drawing number the current TOML order assigns (elements reordered or
    include_layout toggled since they were last rendered — a ``--only`` run
    only refreshes the selected elements' filenames, see `_merge_images`).

    A number change never changes pixels, so this is a pure disk rename plus
    a `filepath` patch, mutating entries in place. Best-effort: an entry
    whose PNG is missing or whose target name is taken keeps its old path
    (the GUI's staleness check treats that as stale and re-renders it).
    """
    if not proj.page_template:
        return  # filenames are unnumbered plain names; nothing can drift
    numbers = compute_drawing_numbers(proj)
    for img in images:
        n = numbers.get(img.get("type"), {}).get(img.get("name"))
        if n is None or not img.get("filepath"):
            continue
        old_path = Path(img["filepath"])
        expected = f"{n} {img['name']}"
        if old_path.stem == expected:
            continue
        new_path = old_path.with_name(expected + old_path.suffix)
        if not old_path.is_file() or new_path.exists():
            continue
        try:
            old_path.rename(new_path)
        except OSError:
            continue
        # The base PNG just moved; its CAD sidecars still carry the old stem
        # and would be orphaned (exports regenerate them on demand).
        _unlink_render_artifacts(old_path)
        img["filepath"] = str(new_path)


def _apply_transform(xyz: np.ndarray, transform: Transform | None) -> np.ndarray:
    """Apply a project.Transform to a raw (N,3) float64 xyz array, in
    place: translate first, then rotate about +Z (CCW, degrees) -- see
    project.resolve_world_transform for how the two are derived, and
    geometry.py's "Align to Building Axes handle" section for the
    rotation's sign convention. Must run on a float64 array, before any
    float32 downcast downstream -- at LV95 magnitude (~2.68e6) float32
    resolution is ~0.25 m, worse than the
    5 mm default cell_size (see projection.py's plan/preview rasterizer).
    No-op for transform=None or an identity transform, so every existing
    call site that doesn't pass one behaves exactly as before this
    feature."""
    if transform is None or transform.is_identity:
        return xyz
    tx, ty, tz = transform.translate
    if tx or ty or tz:
        xyz[:, 0] += tx
        xyz[:, 1] += ty
        xyz[:, 2] += tz
    rot = transform.rotate_ccw_deg
    if rot:
        rad = math.radians(rot)
        c, s = math.cos(rad), math.sin(rad)
        x = xyz[:, 0].copy()
        y = xyz[:, 1].copy()
        xyz[:, 0] = c * x - s * y
        xyz[:, 1] = s * x + c * y
    return xyz


def _cloud_bbox(path: Path) -> tuple[float, float, float, float] | None:
    """Best-effort raw XY bounding box (x_min, y_min, x_max, y_max) from the
    file header alone (no point data read) -- feeds project.is_georeferenced
    to decide whether this cloud's coordinates are LV95-scale (millions of
    metres) or already local-scale. Mirrors _cloud_point_count's
    header-only, best-effort style: returns None (treated as "not
    georeferenced", the safe default) rather than raising, on any failure
    or when a header doesn't declare bounds."""
    try:
        if path.suffix.lower() == ".e57":
            import pye57
            e57 = pye57.E57(str(path))
            try:
                x_min = y_min = x_max = y_max = None
                for i in range(e57.scan_count):
                    header = e57.get_header(i)
                    if not header.point_count:
                        continue
                    try:
                        b = header.cartesianBounds
                        bx0, bx1 = b["xMinimum"].value(), b["xMaximum"].value()
                        by0, by1 = b["yMinimum"].value(), b["yMaximum"].value()
                        bz0, bz1 = b["zMinimum"].value(), b["zMaximum"].value()
                        if header.has_pose():
                            # cartesianBounds is declared in the scan's OWN
                            # local sensor frame, BEFORE its pose (rotation +
                            # translation) is applied -- exactly like
                            # cartesianX/Y/Z themselves (see
                            # _iter_e57_scan_chunks' to_global call, which
                            # every actual point read goes through). A real
                            # station scan's pose translation is usually tens
                            # of metres, so trusting the header's bounds
                            # as-is was accidentally close enough -- but a
                            # scan POSED INTO CH1903+/LV95 (a real ~2.8e6/
                            # 1.1e6 m translation, e.g. a Cyclone Register 360
                            # "geo" export) has a pre-pose local bbox of just
                            # a few dozen metres, making an LV95-scale cloud
                            # look like a local-scale one and silently
                            # skipping the origin translation entirely (real
                            # bug: rotation-only got applied to still-raw
                            # LV95-magnitude coordinates, corrupting the
                            # float32 preview/render -- see
                            # _apply_transform's precision note). Transform
                            # the 8 bbox corners through the same to_global
                            # every point goes through instead of trusting
                            # the raw header numbers.
                            corners = np.array(
                                [[x, y, z]
                                 for x in (bx0, bx1)
                                 for y in (by0, by1)
                                 for z in (bz0, bz1)],
                                dtype=np.float64,
                            )
                            corners = pye57.E57.to_global(
                                corners, header.rotation, header.translation)
                            bx0, bx1 = float(corners[:, 0].min()), float(corners[:, 0].max())
                            by0, by1 = float(corners[:, 1].min()), float(corners[:, 1].max())
                    except Exception:
                        # Header doesn't declare cartesianBounds (or a field
                        # of it, e.g. missing Z, raised above) -- sample the
                        # first chunk instead, which is correct by
                        # construction (it goes through the exact same
                        # to_global as every other point read). LV95-vs-local
                        # is a million-metre-scale distinction, so an
                        # approximate bbox from one chunk is plenty for this
                        # binary decision.
                        try:
                            xyz, _rgb = next(_iter_e57_scan_chunks(
                                e57, i, colors=False, chunk_pts=200_000,
                            ))
                        except StopIteration:
                            continue
                        if len(xyz) == 0:
                            continue
                        bx0, bx1 = float(xyz[:, 0].min()), float(xyz[:, 0].max())
                        by0, by1 = float(xyz[:, 1].min()), float(xyz[:, 1].max())
                    x_min = bx0 if x_min is None else min(x_min, bx0)
                    x_max = bx1 if x_max is None else max(x_max, bx1)
                    y_min = by0 if y_min is None else min(y_min, by0)
                    y_max = by1 if y_max is None else max(y_max, by1)
                if x_min is None:
                    return None
                return (x_min, y_min, x_max, y_max)
            finally:
                e57.close()
        with laspy.open(path) as f:
            h = f.header
            return (float(h.mins[0]), float(h.mins[1]), float(h.maxs[0]), float(h.maxs[1]))
    except Exception:
        return None


def _cloud_bboxes(paths: list[Path]) -> dict[str, tuple[float, float, float, float]]:
    """{str(path): raw XY bbox} for every path whose header bbox could be
    read (see _cloud_bbox) -- a path that couldn't be read is simply
    absent, not an error. Split out from `_merge_cloud_bboxes` so a caller
    needing both the per-cloud bboxes (`_cloud_frame_mismatch`) and the
    merged one (`_merge_cloud_bboxes`) can read every header exactly once
    and pass the map through, rather than paying for two full passes --
    E57 header XML parsing is not free (see gui._PointCountWorker's own
    off-GUI-thread treatment of the same cost)."""
    out: dict[str, tuple[float, float, float, float]] = {}
    for p in paths:
        b = _cloud_bbox(p)
        if b is not None:
            out[str(p)] = b
    return out


def _merge_cloud_bboxes(
    paths: list[Path],
    bboxes: dict[str, tuple[float, float, float, float]] | None = None,
) -> tuple[float, float, float, float] | None:
    """Merged raw XY bbox across a set of cloud files (see _cloud_bbox) --
    a path whose bbox couldn't be read is simply excluded from the merge,
    NOT treated as voiding the whole result. Aligned project clouds share
    one coordinate system (see CLAUDE.md), so one confidently-read cloud is
    enough to decide is_georeferenced for the whole set -- letting one
    flaky/unreadable cloud silently fall back to "not georeferenced" would
    skip translation for EVERY cloud, including ones that are obviously
    LV95-scale, with no error shown (this was a real bug: raw
    million-magnitude coordinates then hit projection.py's float32 cast and
    rendered as vertical banding -- "barcode" artifacts -- in the preview).
    None only when EVERY path's bbox is undeterminable (the safe fallback:
    never silently mis-translate a set of clouds we couldn't inspect at
    all). Shared by `_project_bbox` (cli.run()/probe()) and
    `gui.MainWindow._resolve_cloud_transform` (the live preview) so both
    apply the exact same detection.

    `bboxes`, if given, is a pre-read `_cloud_bboxes(paths)` map -- pass the
    one `_cloud_frame_mismatch` already built (its caller needs both
    results from the same header reads) instead of leaving this to re-read
    every header a second time."""
    if bboxes is None:
        bboxes = _cloud_bboxes(paths)
    x_min = y_min = x_max = y_max = None
    for p in paths:
        b = bboxes.get(str(p))
        if b is None:
            continue
        bx0, by0, bx1, by1 = b
        x_min = bx0 if x_min is None else min(x_min, bx0)
        x_max = bx1 if x_max is None else max(x_max, bx1)
        y_min = by0 if y_min is None else min(y_min, by0)
        y_max = by1 if y_max is None else max(y_max, by1)
    if x_min is None:
        return None
    return (x_min, y_min, x_max, y_max)


def _project_bbox(
    proj: "Project",
    bboxes: dict[str, tuple[float, float, float, float]] | None = None,
) -> tuple[float, float, float, float] | None:
    """Merged raw XY bbox across every project cloud -- see
    _merge_cloud_bboxes. `bboxes`, if given, is passed straight through
    (see _merge_cloud_bboxes's own doc for why)."""
    return _merge_cloud_bboxes([cd.path for cd in proj.clouds], bboxes)


def _cloud_frame_mismatch(
    paths: list[Path],
) -> tuple[str | None, dict[str, tuple[float, float, float, float]]]:
    """(message, bboxes): `message` is None when every cloud whose header
    bbox could be read agrees on `is_georeferenced` -- either all real
    CH1903+/LV95 exports, or all local/door-threshold clouds -- otherwise a
    message naming one georeferenced and one local cloud, with their raw
    bbox centres. `bboxes` is the `_cloud_bboxes(paths)` map this function
    read while checking; a caller that also needs `_merge_cloud_bboxes`'s
    merged result (e.g. gui._resolve_cloud_transform, right after this
    check) should pass it straight through as that function's `bboxes`
    argument instead of re-reading every header.

    Exists because `_merge_cloud_bboxes` UNIONS bboxes before
    `is_georeferenced` ever sees them: a georeferenced (LV95, millions of
    metres) cloud merged with a local (near-zero) one always yields a union
    that CONTAINS the origin, so `is_georeferenced` reads the whole set as
    NOT georeferenced and every cloud's translation silently stays a no-op
    -- the LV95 cloud's raw coordinates then reach the renderer unchanged.
    Previously that surfaced only much later, and confusingly, as
    projection.py's "Grid too large" once the merged extent spanned the
    LV95-to-local gap (real user report: mixing one georeferenced and one
    non-georeferenced cloud in the same project). Callers should run this
    BEFORE `is_georeferenced`/`resolve_world_transform`, so a mismatch is
    reported in terms a user can act on instead.

    Deciding per-cloud (via `is_georeferenced` on each cloud's OWN bbox)
    rather than by inter-cloud distance is deliberate: two clouds in the
    SAME (local) frame can legitimately sit however far apart a real site
    survey needs -- a scanner's own local frame can put its origin anywhere,
    so nothing bounds "same site" at a fixed distance without false-
    positiving on real projects (e.g. two real scans of one project sitting
    ~100 m apart, neither anywhere near world zero). What actually
    distinguishes a mismatch is DIFFERENT FRAMES, and `is_georeferenced`'s
    existing millions-of-metres-from-origin heuristic already answers that
    unambiguously per cloud, with no new magic distance constant."""
    bboxes = _cloud_bboxes(paths)
    flags: dict[str, tuple[bool, tuple[float, float, float, float]]] = {}
    for p in paths:
        b = bboxes.get(str(p))
        if b is not None:
            flags[p.name] = (is_georeferenced(b), b)
    if len(flags) < 2:
        return None, bboxes
    geo = [(name, b) for name, (g, b) in flags.items() if g]
    local = [(name, b) for name, (g, b) in flags.items() if not g]
    if not geo or not local:
        return None, bboxes
    a_name, a_bbox = geo[0]
    b_name, b_bbox = local[0]
    ax, ay = (a_bbox[0] + a_bbox[2]) / 2.0, (a_bbox[1] + a_bbox[3]) / 2.0
    bx, by = (b_bbox[0] + b_bbox[2]) / 2.0, (b_bbox[1] + b_bbox[3]) / 2.0
    return (
        f"'{a_name}' looks georeferenced (CH1903+/LV95 -- raw XY centre "
        f"({ax:,.0f}, {ay:,.0f})) but '{b_name}' does not (local centre "
        f"({bx:,.0f}, {by:,.0f})) -- mixing a georeferenced cloud with a "
        "local one in the same project silently skips translation for BOTH "
        "(is_georeferenced reads their UNION as not georeferenced), "
        "corrupting every render",
        bboxes,
    )


def _load_points(
    las_file: Path, quiet: bool = False, transform: Transform | None = None,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Load XYZ (and RGB if available) from a LAS/LAZ or E57 file.

    `quiet=True` suppresses the two progress lines below -- used by
    `CloudUnitReader.load_xyz` for a `("whole", path)` unit, since a
    streaming render loads that same unit TWICE (once per pass); without
    this a scan-group project's `run()` output would otherwise double up
    "Loading .../points loaded" noise relative to a non-streaming run.

    `transform`, when given, is applied once here (in float64, right after
    the raw read) via _apply_transform -- the single choke point every
    non-streaming load and every "whole"-unit streaming load passes
    through.

    Returns:
        (xyz, rgb) where xyz is (N,3) float64 and rgb is (N,3) uint8 or None.
    """
    if not quiet:
        click.echo(f"  Loading {las_file.name} ...")
    suffix = las_file.suffix.lower()
    if suffix == ".e57":
        xyz, rgb = _load_e57(las_file)
    else:
        xyz, rgb = _load_las(las_file)
    xyz = _apply_transform(xyz, transform)
    if not quiet:
        click.echo(f"  {len(xyz):,} points loaded" +
                   ("  (RGB)" if rgb is not None else "  (no RGB)"))
    return xyz, rgb


def _load_las(path: Path) -> tuple[np.ndarray, np.ndarray | None]:
    with laspy.open(path) as f:
        las = f.read()
    # las.xyz already builds a fresh float64 array; asarray avoids the second
    # full-size copy that .astype() made (a multi-GB transient on big clouds).
    xyz = np.asarray(las.xyz, dtype=np.float64)
    try:
        # laspy returns 16-bit colour; scale to 8-bit
        r = (np.asarray(las.red,   dtype=np.float32) / 256).astype(np.uint8)
        g = (np.asarray(las.green, dtype=np.float32) / 256).astype(np.uint8)
        b = (np.asarray(las.blue,  dtype=np.float32) / 256).astype(np.uint8)
        rgb = np.stack([r, g, b], axis=1)
        # Scanner without a camera exports all-zero colour channels.
        # Surface mode on zero-RGB data produces an all-black useless image.
        if int(rgb.max()) < 5:
            rgb = None
    except Exception:
        rgb = None
    return xyz, rgb


# Points per low-level E57 read call. pye57's own read_scan() allocates one
# buffer sized to the WHOLE scan's point count -- fine for a normal station
# scan, but a pre-merged/"unified" single-scan export (Cyclone Register 360
# can write one combined scan for a whole project) can hold 900M+ points,
# and read_scan's xyz astype+vstack then doubles that as a transient. Both
# together OOM-killed the whole process on a real 944M-point, 28 GB single-
# scan file on a 30 GB machine (reported as "crashes on preview generation").
# Reading in bounded chunks via the low-level libe57 reader keeps any one
# resident buffer to ~180 MB regardless of total scan size.
_E57_READ_CHUNK_PTS = 8_000_000


def _e57_scan_fields(header, colors: bool):
    """(coordinate_system, field list, invalid-state field name or None) for
    one E57 scan header -- the same field selection `pye57.E57.read_scan`
    does, factored out so the chunked reader below can mirror it exactly."""
    from pye57.e57 import (
        COORDINATE_SYSTEMS, SUPPORTED_CARTESIAN_POINT_FIELDS, SUPPORTED_SPHERICAL_POINT_FIELDS,
    )
    coordinate_system = header.get_coordinate_system(COORDINATE_SYSTEMS)
    if coordinate_system is COORDINATE_SYSTEMS.CARTESIAN:
        fields = list(SUPPORTED_CARTESIAN_POINT_FIELDS.keys())
        valid_field = "cartesianInvalidState"
    else:
        fields = list(SUPPORTED_SPHERICAL_POINT_FIELDS.keys())
        valid_field = "sphericalInvalidState"
    if colors:
        fields += ["colorRed", "colorGreen", "colorBlue"]
    fields = [f for f in fields if f in header.point_fields]
    if valid_field not in header.point_fields:
        valid_field = None
    else:
        fields.append(valid_field)
    return coordinate_system, fields, valid_field


def _iter_e57_scan_chunks(
    e57, scan_index: int, colors: bool, chunk_pts: int = _E57_READ_CHUNK_PTS,
    transform: Transform | None = None,
):
    """Yield (xyz_chunk, rgb_chunk_or_None) for one scan in bounded-size
    pieces, applying the same per-scan pose transform and invalid-point
    filtering `pye57.E57.read_scan` does -- just per chunk instead of once
    over a whole-scan buffer. `transform=True` is pye57's default and the
    behaviour CLAUDE.md warns not to redo manually for `read_scan`; this
    bypasses `read_scan` entirely, so it must (and does, below) apply the
    pose itself via the same `E57.to_global`.

    `transform` (project.Transform), when given, is applied per chunk right
    after that pose transform -- the world->local translate+rotate (see
    project.resolve_world_transform), in float64, before any float32
    downcast downstream."""
    import pye57
    from pye57.e57 import COORDINATE_SYSTEMS
    from pye57.utils import convert_spherical_to_cartesian

    header = e57.get_header(scan_index)
    n_points = int(header.point_count)
    if n_points == 0:
        return
    coordinate_system, fields, valid_field = _e57_scan_fields(header, colors)
    cap = min(chunk_pts, n_points)
    data, buffers = e57.make_buffers(fields, cap)
    reader = header.points.reader(buffers)
    has_pose = header.has_pose()
    rotation = header.rotation if has_pose else None
    translation = header.translation if has_pose else None
    try:
        while True:
            n = reader.read()
            if n <= 0:
                break
            if coordinate_system is COORDINATE_SYSTEMS.CARTESIAN:
                xyz = np.stack(
                    [data["cartesianX"][:n], data["cartesianY"][:n], data["cartesianZ"][:n]],
                    axis=1,
                ).astype(np.float64, copy=True)
            else:
                rae = np.stack(
                    [data["sphericalRange"][:n], data["sphericalAzimuth"][:n], data["sphericalElevation"][:n]],
                    axis=1,
                )
                xyz = convert_spherical_to_cartesian(rae)
            valid = None
            if valid_field is not None:
                valid = ~data[valid_field][:n].astype(bool)
                xyz = xyz[valid]
            if has_pose:
                xyz = pye57.E57.to_global(xyz, rotation, translation)
            xyz = _apply_transform(xyz, transform)
            rgb = None
            if colors and "colorRed" in data:
                cr = np.asarray(data["colorRed"][:n],   dtype=np.float32)
                cg = np.asarray(data["colorGreen"][:n], dtype=np.float32)
                cb = np.asarray(data["colorBlue"][:n],  dtype=np.float32)
                if valid is not None:
                    cr, cg, cb = cr[valid], cg[valid], cb[valid]
                # E57 colour channels can be float 0-1 or uint8 0-255 depending on scanner
                if cr.size and cr.max() <= 1.0:
                    cr, cg, cb = cr * 255, cg * 255, cb * 255
                rgb = np.stack([cr, cg, cb], axis=1).astype(np.uint8)
            yield xyz, rgb
    finally:
        reader.close()


def _load_e57(path: Path) -> tuple[np.ndarray, np.ndarray | None]:
    import pye57
    e57 = pye57.E57(str(path))
    try:
        counts = [int(e57.get_header(i).point_count) for i in range(e57.scan_count)]
        # Upper bound before invalid-point filtering -- preallocate once and
        # trim (a free view, not a copy, since it's a leading slice) instead
        # of the old per-scan list + np.vstack, which briefly doubled peak
        # memory on the read.
        n_max = sum(counts)
        xyz = np.empty((n_max, 3), dtype=np.float64)
        rgb: np.ndarray | None = None
        has_rgb = True
        off = 0
        for i in range(e57.scan_count):
            for xyz_chunk, rgb_chunk in _iter_e57_scan_chunks(e57, i, colors=has_rgb):
                n = len(xyz_chunk)
                if n == 0:
                    continue
                xyz[off:off + n] = xyz_chunk
                if has_rgb:
                    if rgb_chunk is not None:
                        if rgb is None:
                            rgb = np.empty((n_max, 3), dtype=np.uint8)
                        rgb[off:off + n] = rgb_chunk
                    else:
                        # Scan lacks colour fields entirely -- matches the old
                        # behaviour of dropping colour for the WHOLE cloud.
                        has_rgb = False
                        rgb = None
                off += n
        # A leading-slice view is free but keeps the WHOLE over-allocated
        # buffer alive (n_max is an upper bound before invalid-point
        # filtering) -- only worth it when little was trimmed. If a large
        # fraction of points were invalid, copy down to `off` instead so the
        # oversized tail is actually released.
        if off < n_max * 0.9:
            xyz = xyz[:off].copy()
            rgb = rgb[:off].copy() if rgb is not None else None
        else:
            xyz = xyz[:off]
            rgb = rgb[:off] if rgb is not None else None
        # Scanner without a camera exports all-zero colour channels.
        if rgb is not None and rgb.size and int(rgb.max()) < 5:
            rgb = None
        return xyz, rgb
    finally:
        e57.close()


class _BufferOverflow(Exception):
    """A cloud delivered more points than its header declared (see
    `_fill_e57_into`) -- the caller falls back to load-then-concatenate."""


def _fill_e57_into(
    path: Path, xyz_out: np.ndarray, rgb_out: np.ndarray,
    transform: Transform | None = None,
) -> tuple[int, bool]:
    """Read an E57 straight into caller-owned buffers (leading rows of
    `xyz_out` (M,3) float64 / `rgb_out` (M,3) uint8), chunk by chunk, with no
    per-cloud intermediate array -- `_load_all_clouds`'s multi-cloud path,
    which used to hold the whole cloud twice (its own array + the shared
    concatenation buffer). Same points, pose, invalid-point filtering,
    `transform` and colour rules as `_load_points` -> `_load_e57` (bit-
    identical: every step is per-point, so chunking can't change a value).

    Returns (n_points_written, has_rgb). `has_rgb` False means the caller
    must treat this cloud as colourless (a scan without colour fields, or
    all-zero colour = scanner without a camera, exactly like `_load_e57`);
    `rgb_out[:n]` then holds garbage. Raises `_BufferOverflow` if the file
    holds more points than the buffer (header undercount)."""
    import pye57
    click.echo(f"  Loading {path.name} ...")
    e57 = pye57.E57(str(path))
    off = 0
    has_rgb = True
    cap = len(xyz_out)
    try:
        for i in range(e57.scan_count):
            for xyz_chunk, rgb_chunk in _iter_e57_scan_chunks(
                e57, i, colors=has_rgb, transform=transform,
            ):
                n = len(xyz_chunk)
                if n == 0:
                    continue
                if off + n > cap:
                    raise _BufferOverflow(path)
                xyz_out[off:off + n] = xyz_chunk
                if has_rgb:
                    if rgb_chunk is not None:
                        rgb_out[off:off + n] = rgb_chunk
                    else:
                        has_rgb = False
                off += n
    finally:
        e57.close()
    if has_rgb and (off == 0 or int(rgb_out[:off].max()) < 5):
        has_rgb = False
    click.echo(f"  {off:,} points loaded" + ("  (RGB)" if has_rgb else "  (no RGB)"))
    return off, has_rgb


def _cloud_point_count(path: Path) -> int | None:
    """Best-effort point count from the file header (no point data read)."""
    try:
        if path.suffix.lower() == ".e57":
            import pye57
            e57 = pye57.E57(str(path))
            return sum(int(e57.get_header(i).point_count) for i in range(e57.scan_count))
        with laspy.open(path) as f:
            return int(f.header.point_count)
    except Exception:
        return None


# Bytes/point used to estimate a job's resident-memory footprint from a
# header-only point count -- same upper-bound estimate (24 B xyz float64 +
# 3 B rgb uint8) `run()`'s own preflight check has always used.
_BYTES_PER_POINT_ESTIMATE = 27
# Same "would this exceed available RAM" threshold `run()`'s preflight
# warning has always used -- reused here to decide per-job streaming instead
# of just warning.
_STREAM_RAM_FRACTION = 0.8


def _resolve_job_clouds(
    clouds: list[str] | None, proj_clouds: list[CloudDef],
) -> list[CloudDef]:
    """The `CloudDef`s a job actually needs: `clouds is None` -> every
    project cloud (in project order); otherwise just the named subset, in
    project order. Mirrors `_select_subset`'s `clouds` semantics, but
    resolved to `CloudDef`s (for their `.path`) instead of a `source` mask,
    since a streaming job never touches the resident `source` array at all."""
    if clouds is None:
        return list(proj_clouds)
    names = set(clouds)
    return [cd for cd in proj_clouds if cd.name in names]


def _warn_if_coarsened(name: str, requested: float, used: float,
                       width_m: float, height_m: float) -> None:
    """Print a visible [WARNING] when this render's grid hit
    projection._MAX_GRID_CELLS at the requested cell size and was
    auto-coarsened (see projection.fit_cell_size). Re-derives the condition
    from the final (margined) extent the image was rendered at, so a
    surface render coarsened only by its density-based `auto_cell` -- an
    expected, silent adjustment -- never triggers it."""
    # Test the limit directly -- NOT via fit_cell_size, which raises past
    # its ceiling: a sparse surface render density-coarsened to e.g. 100 mm
    # over a huge extent would otherwise raise here, after img.save(),
    # dropping an already-successful element from sections.json.
    if used <= requested:
        return
    n_cols = max(1, int(np.ceil(width_m / requested)))
    n_rows = max(1, int(np.ceil(height_m / requested)))
    if n_cols * n_rows <= _MAX_GRID_CELLS:
        return
    click.echo(
        f"    [WARNING] {name}: {width_m:.1f} x {height_m:.1f} m at "
        f"{requested * 1000:.1f} mm/px exceeds the "
        f"{_MAX_GRID_CELLS // 1_000_000}M-pixel limit -- auto-coarsened to "
        f"{used * 1000:.1f} mm/px. Choose a coarser cell size (e.g. 7 or "
        "10 mm) to silence this.",
        err=True,
    )


def _job_can_stream(render_mode: str, cloud_defs: list[CloudDef]) -> bool:
    """Whether a job is even eligible for the streaming render path --
    xray or surface mode (both have a streaming implementation --
    projection.generate_xray_streaming / generate_surface_streaming; plan
    regions are xray-only regardless of streaming, same as in-memory) and
    every one of its clouds must be `.e57` (LAS/LAZ has no chunked reader
    yet -- laspy.open(path).read() always materializes the whole file; see
    docs/known-issues.md)."""
    return render_mode in ("xray", "surface") and bool(cloud_defs) and all(
        cd.path.suffix.lower() == ".e57" for cd in cloud_defs
    )


def _estimate_job_gb(cloud_defs: list[CloudDef]) -> float | None:
    """Header-only resident-size estimate (see `_BYTES_PER_POINT_ESTIMATE`)
    for just the clouds one job needs -- the per-job analogue of `run()`'s
    former whole-project preflight estimate. `None` if any cloud's header
    count can't be read (caller treats that as 'can't tell, don't switch
    modes')."""
    n = _job_point_count(cloud_defs)
    if n is None:
        return None
    return n * _BYTES_PER_POINT_ESTIMATE / (1024 ** 3)


def _job_point_count(cloud_defs: list[CloudDef]) -> int | None:
    """Header-only total point count of a job's clouds, or None if any
    header can't be read."""
    counts = [_cloud_point_count(cd.path) for cd in cloud_defs]
    if any(n is None for n in counts):
        return None
    return sum(counts)


def _job_render_gb(render_mode: str, n_points: int) -> float:
    """Estimated RENDER-time memory of one job ON TOP of the resident cloud
    (`_estimate_job_gb`), from its clouds' point count -- see
    `_RAM_BYTES_PER_PT_RENDER_*`. Pure per-point estimate, no floor (the
    `--jobs 0` worker budget applies the old flat figures as a floor
    itself, see `_default_auto_jobs`)."""
    bpp = (_RAM_BYTES_PER_PT_RENDER_SURFACE if render_mode == "surface"
           else _RAM_BYTES_PER_PT_RENDER_XRAY)
    return n_points * bpp / (1024 ** 3)


# Target chunk size (points) for a large E57 scan's streaming units -- see
# `_stream_units`/`CloudUnitReader`, used by both the GUI's non-modal preview
# AND cli.run()'s full-resolution streaming render. Smaller than
# `_E57_READ_CHUNK_PTS` (xyz-only, no colour, no full-scan resident array to
# average against) so one unit's resident array stays a comfortable fraction
# of a GB even on a scan with a billion points.
_STREAM_E57_CHUNK_PTS = 20_000_000


def _stream_units(paths: list[Path]) -> list[tuple]:
    """Expand each cloud path into one or more streaming units for a
    per-unit streaming render (the GUI's non-modal top/side preview, via
    gui.CloudLoader; and cli.run()'s full-resolution streaming render, via
    projection.generate_xray_streaming). Every non-E57 file, and any E57
    scan small enough to fit in one chunk, becomes a `("whole", path)` unit
    read the normal way via `_load_points`. A large E57 scan is split into
    `n_chunks` `("e57chunk", path, scan_index, n_chunks)` units instead, all
    four fields identical across the group -- `CloudUnitReader` tracks
    progress through the scan itself (see its docstring for why: this
    libE57Format build's `CompressedVectorReader.seek()` raises
    ErrorNotImplemented, so a chunk can't be addressed by byte/record offset
    on demand -- only read forward, in order).

    This is what lets a pre-merged, single-scan E57 export (one real FILE,
    `scan_count == 1`, but hundreds of millions of points -- e.g. a Cyclone
    Register 360 "unified" project export) stream through a per-*file* loop
    (`projection.render_top_and_side_streaming` for the preview,
    `projection.generate_xray_streaming` for a full-resolution render) in
    bounded pieces. Those loops already bound memory across many small files
    (a scan-group import); without this split they'd read a whole-scan
    buffer in one `_load_points` call regardless of file count, which is a
    no-op memory bound when the whole project is one huge scan -- the crash
    this fixes (see CLAUDE.md known issues)."""
    units: list[tuple] = []
    for p in paths:
        if p.suffix.lower() != ".e57":
            units.append(("whole", p))
            continue
        try:
            import pye57
            e57 = pye57.E57(str(p))
            try:
                scan_counts = [int(e57.get_header(i).point_count) for i in range(e57.scan_count)]
            finally:
                e57.close()
        except Exception:
            units.append(("whole", p))
            continue
        for scan_idx, n in enumerate(scan_counts):
            if n == 0:
                continue
            n_chunks = max(1, -(-n // _STREAM_E57_CHUNK_PTS))   # ceil div
            units.extend([("e57chunk", p, scan_idx, n_chunks)] * n_chunks)
    return units


def _stream_units_by_cloud(
    cloud_defs: list[CloudDef],
) -> tuple[list[tuple], list[int], dict[str, int]]:
    """Like `_stream_units`, but also returns a parallel per-unit cloud id
    (index into `cloud_defs`) and the job-local name->id map -- needed by a
    surface-mode streaming render to route each unit's points to the right
    per-cloud raw depth/rgb accumulator (see
    projection.generate_surface_streaming's grouping). xray streaming has no
    such grouping and keeps calling plain `_stream_units`."""
    units: list[tuple] = []
    unit_cloud_id: list[int] = []
    for i, cd in enumerate(cloud_defs):
        u = _stream_units([cd.path])
        units += u
        unit_cloud_id += [i] * len(u)
    name_to_idx = {cd.name: i for i, cd in enumerate(cloud_defs)}
    return units, unit_cloud_id, name_to_idx


def _e57_has_rgb(path: Path) -> bool:
    """Header-only check: does any scan in this E57 declare colour fields?
    Used by a streaming surface job to decide up front whether to fall back
    to xray -- mirrors `_load_points`' data-level RGB fallback
    (`_load_e57`'s "all-zero colour -> no camera" check), but from schema
    alone since streaming never loads a whole cloud to check `rgb.max()`.
    A real camera-equipped scan is unaffected; a scan that declares colour
    fields but exports all-zero data is a known, accepted gap (documented
    in known-issues.md) -- it renders a black surface instead of falling
    back."""
    try:
        import pye57
        e57 = pye57.E57(str(path))
        try:
            for i in range(e57.scan_count):
                header = e57.get_header(i)
                if header.point_count and "colorRed" in header.point_fields:
                    return True
            return False
        finally:
            e57.close()
    except Exception:
        return False


def _stream_progress_echo(name: str):
    """`progress_cb` factory for a streaming render: echoes
    `f"    {name}: streaming {pct}%"` only when the integer percentage
    changes -- a scan split into thousands of small chunks must not flood
    the log (and the GUI's parsed status-bar progress, see gui.py) with one
    line per chunk."""
    last = -1

    def _cb(done: int, total: int) -> None:
        nonlocal last
        pct = int(done * 100 / total) if total else 100
        if pct != last:
            last = pct
            click.echo(f"    {name}: streaming {pct}%")

    return _cb


class CloudUnitReader:
    """Delivers streaming units (see `_stream_units`) as `(N,3)` xyz arrays
    (`load_xyz`) or `(xyz, rgb|None)` pairs (`load_xyzrgb`) to any per-unit
    streaming render -- the GUI's non-modal preview
    (`projection.render_top_and_side_streaming`), cli.run()'s full-
    resolution xray streaming render (`projection.generate_xray_streaming`,
    xyz only), and its surface streaming render
    (`projection.generate_surface_streaming`, xyz for its bounds pass via
    `load_xyz`, xyz+rgb for its accumulate pass via `load_xyzrgb`) all use
    this class as their loader.

    A `("whole", path)` unit is loaded normally via `_load_points`. An
    `("e57chunk", path, scan_idx, n_chunks)` unit is delivered from one open
    forward-only reader per `(path, scan_idx)`, handing out its next chunk on
    each call and closing/forgetting it once `n_chunks` chunks have been
    delivered -- callers each call `load_xyz`/`load_xyzrgb(unit)`
    independently for every unit, twice (once per pass); normally that would
    mean re-reading a chunk by position, but this libE57Format build's
    `CompressedVectorReader.seek()` is not implemented, so a scan can only be
    read forward from its start.

    `load_xyz`/`read_chunk` and `load_xyzrgb`/`read_chunk_rgb` track their
    own forward position independently (`_state` vs `_state_rgb`), so a
    surface job can use the cheaper no-colour reader for its bounds pass and
    the colour reader for its accumulate pass on the SAME reader instance,
    each doing its own full forward traversal of a scan without interfering
    with the other.

    HARD CONTRACT: every pass must read every unit, in order, with no
    skipping -- even a unit with zero in-slab points must still be read. A
    caller that skips a unit (e.g. "no in-slab points, don't bother") leaves
    that `(path, scan_idx)`'s reader mid-scan; the NEXT unit sharing that key
    then desyncs and silently returns the wrong chunk -- no exception, wrong
    data. The second pass revisiting the same units, in the same order, then
    opens a fresh reader per key and starts over -- each scan is still read
    exactly twice in total (per loader used), matching the non-chunked
    per-file design's I/O cost."""

    def __init__(
        self, chunk_pts: int = _STREAM_E57_CHUNK_PTS, quiet: bool = False,
        transform: Transform | None = None,
    ):
        self._chunk_pts = chunk_pts
        self._quiet = quiet
        self._transform = transform
        self._state: dict[tuple, list] = {}       # (path, scan_idx) -> [e57, gen, chunks_left]
        self._state_rgb: dict[tuple, list] = {}    # same, for the colour reader

    def load_xyz(self, unit: tuple) -> np.ndarray:
        """Resolve one `_stream_units` unit to its `(N,3)` float64 xyz array
        -- the shared `load_fn` xray streaming and the preview expect."""
        if unit[0] == "whole":
            xyz, _rgb = _load_points(unit[1], quiet=self._quiet, transform=self._transform)
            return xyz
        _, p, scan_idx, n_chunks = unit
        return self.read_chunk(p, scan_idx, n_chunks)

    def load_xyzrgb(self, unit: tuple) -> tuple[np.ndarray, np.ndarray | None]:
        """Resolve one unit to its `(xyz, rgb|None)` pair -- surface
        streaming's `load_xyzrgb_fn`."""
        if unit[0] == "whole":
            return _load_points(unit[1], quiet=self._quiet, transform=self._transform)
        _, p, scan_idx, n_chunks = unit
        return self.read_chunk_rgb(p, scan_idx, n_chunks)

    def read_chunk(self, path: Path, scan_idx: int, n_chunks: int) -> np.ndarray:
        xyz, _rgb = self._read_chunk(self._state, path, scan_idx, n_chunks, colors=False)
        return xyz

    def read_chunk_rgb(
        self, path: Path, scan_idx: int, n_chunks: int,
    ) -> tuple[np.ndarray, np.ndarray | None]:
        return self._read_chunk(self._state_rgb, path, scan_idx, n_chunks, colors=True)

    def _read_chunk(
        self, state: dict[tuple, list], path: Path, scan_idx: int, n_chunks: int,
        colors: bool,
    ) -> tuple[np.ndarray, np.ndarray | None]:
        key = (str(path), scan_idx)
        st = state.get(key)
        if st is None:
            import pye57
            e57 = pye57.E57(str(path))
            gen = _iter_e57_scan_chunks(
                e57, scan_idx, colors=colors, chunk_pts=self._chunk_pts,
                transform=self._transform,
            )
            st = [e57, gen, n_chunks]
        e57, gen, chunks_left = st
        try:
            xyz, rgb = next(gen)
        except StopIteration:
            # Header count and the actual stream disagreed -- treat as exhausted.
            e57.close()
            state.pop(key, None)
            return np.empty((0, 3), dtype=np.float64), None
        chunks_left -= 1
        if chunks_left <= 0:
            e57.close()
            state.pop(key, None)
        else:
            st[2] = chunks_left
            state[key] = st
        return xyz, rgb

    def close(self):
        """Release any reader left open by a cancelled/errored load."""
        for state in (self._state, self._state_rgb):
            for e57, _gen, _n in state.values():
                e57.close()
            state.clear()


def _load_all_clouds(
    clouds: list[CloudDef], transform: Transform | None = None,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray, dict[str, int]]:
    """Load and concatenate all project clouds into one resident array set.

    Returns (points, colors, source, name_to_idx):
      points (N,3) float64, colors (N,3) uint8 or None (None only if NO cloud has
      RGB), source (N,) uint16 = which cloud each point came from (uint16, not
      uint8 -- a scan-group import can carry up to ~300 clouds, and uint8
      silently wraps at 256, misattributing points to the wrong cloud), and the
      name→source-id map.  Concatenation is done into preallocated arrays sized
      from the file headers, so peak memory stays near one resident set plus the
      single largest cloud's transient read buffer (avoids the ~2× np.vstack
      spike on the full undecimated scans).
    """
    name_to_idx = {c.name: i for i, c in enumerate(clouds)}

    if len(clouds) == 1:
        # Single cloud (the common case): use the loaded arrays directly —
        # no concatenation buffer, no full-size copy.
        xyz, rgb = _load_points(clouds[0].path, transform=transform)
        return xyz, rgb, np.zeros(len(xyz), dtype=np.uint16), name_to_idx

    counts = [_cloud_point_count(c.path) for c in clouds]
    if any(c is None for c in counts):
        # Header counts unavailable for some cloud — fall back to load-then-concat.
        return _load_all_clouds_fallback(clouds, name_to_idx, transform=transform)

    n_total = sum(counts)
    points = np.empty((n_total, 3), dtype=np.float64)
    source = np.empty(n_total, dtype=np.uint16)
    colors: np.ndarray | None = None   # allocated lazily on the first RGB cloud

    rgb_lazy = False
    off = 0
    for i, cd in enumerate(clouds):
        if cd.path.suffix.lower() == ".e57":
            # Stream an E57 straight into the shared buffers, chunk by chunk
            # -- the old "load the cloud into its own arrays, then copy them
            # in" briefly held every cloud TWICE, which on a real 246M-point
            # multi-cloud project put a plain xray plan/section at 16 GB
            # peak RSS just for loading (see _fill_e57_into).
            if colors is None:
                colors = np.empty((n_total, 3), dtype=np.uint8)
                colors[:off] = 128                  # earlier (no-RGB) clouds → grey
                rgb_lazy = True                     # nothing real in it yet
            try:
                n, has_rgb = _fill_e57_into(
                    cd.path, points[off:], colors[off:], transform=transform,
                )
            except _BufferOverflow:
                return _load_all_clouds_fallback(clouds, name_to_idx, transform=transform)
            source[off:off + n] = i
            if has_rgb:
                rgb_lazy = False
            else:
                colors[off:off + n] = 128
            off += n
            continue
        xyz, rgb = _load_points(cd.path, transform=transform)
        n = len(xyz)
        if off + n > n_total:
            # Header undercounted — bail to the safe path with what we know.
            return _load_all_clouds_fallback(clouds, name_to_idx, transform=transform)
        points[off:off + n] = xyz
        source[off:off + n] = i
        if rgb is not None and colors is None:
            colors = np.empty((n_total, 3), dtype=np.uint8)
            colors[:off] = 128                      # earlier (no-RGB) clouds → grey
        if colors is not None:
            colors[off:off + n] = rgb if rgb is not None else 128
            if rgb is not None:
                rgb_lazy = False
        off += n
        del xyz, rgb

    if colors is not None and rgb_lazy:
        # Only allocated eagerly for an E57 read -- no cloud actually had
        # usable colour, so match the old "no RGB anywhere -> None".
        colors = None

    if off != n_total:                              # header overcounted — trim
        points = points[:off]
        source = source[:off]
        if colors is not None:
            colors = colors[:off]
    return points, colors, source, name_to_idx


def _load_all_clouds_fallback(
    clouds: list[CloudDef], name_to_idx: dict[str, int],
    transform: Transform | None = None,
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray, dict[str, int]]:
    """Concatenation path when header point counts are unavailable."""
    xyz_parts: list[np.ndarray] = []
    rgb_parts: list[np.ndarray | None] = []
    src_parts: list[np.ndarray] = []
    any_rgb = False
    for i, cd in enumerate(clouds):
        xyz, rgb = _load_points(cd.path, transform=transform)
        xyz_parts.append(xyz)
        rgb_parts.append(rgb)
        src_parts.append(np.full(len(xyz), i, dtype=np.uint16))
        any_rgb = any_rgb or rgb is not None
    points = np.concatenate(xyz_parts, axis=0)
    source = np.concatenate(src_parts, axis=0)
    colors = None
    if any_rgb:
        colors = np.concatenate(
            [r if r is not None else np.full((len(x), 3), 128, np.uint8)
             for r, x in zip(rgb_parts, xyz_parts)],
            axis=0,
        )
    return points, colors, source, name_to_idx


def _process_vertical(
    name: str,
    sec_type: str,
    points_xy: list[list[float]],
    cloud: np.ndarray | None,
    colors: np.ndarray | None,
    cell_size: float,
    w_min: float,
    w_max: float,
    n_voxel_layers: int,
    render_mode: str,
    point_size: int,
    output_dir: Path,
    padding_m: float = 0.0,
    apply_cut_overlay: bool = False,
    cut_point_size: int = 1,
    source: np.ndarray | None = None,
    cloud_point_sizes: dict[str, int] | None = None,
    name_to_idx: dict[str, int] | None = None,
    file_stem: str | None = None,
    transparent: bool = False,
    dark_background: bool = False,
    stream_clouds: list[CloudDef] | None = None,
    transform: Transform | None = None,
) -> dict:
    """
    Generate section image for a vertical section (facade or cut).

    w_min/w_max are in the plane-normal (w) direction:
      positive w = outward (camera side), negative w = into building.

    `file_stem`, when given, names the PNG on disk instead of `name` (used to
    prefix the drawing number -- see `_numbered_stem` in `run()`); `name`
    itself is always the plain element identity used elsewhere in the
    metadata (sections.json `name`, GUI dirty-tracking, ...).

    `stream_clouds`, when given (see `run()`'s per-job streaming decision),
    renders via `projection.generate_xray_streaming`/
    `generate_surface_streaming` instead of the in-memory
    `generate_xray`/`generate_surface`/`overlay_section_cut`, streaming this
    job's own clouds directly from disk -- `cloud`/`colors`/`source`/
    `name_to_idx` are unused in that case (see `_job_can_stream`).

    Returns metadata dict for sections.json.
    """
    origin, u_hat, v_hat, n_hat, _length = define_vertical_plane(
        points_xy[0], points_xy[1]
    )
    requested_cell = cell_size

    if stream_clouds is not None:
        assert render_mode in ("xray", "surface"), \
            "streaming only supports xray/surface (see _job_can_stream)"
        cut_half_width = 0.05 if apply_cut_overlay and cut_point_size > 0 else None
        if render_mode == "surface" and not any(_e57_has_rgb(cd.path) for cd in stream_clouds):
            click.echo(f"    {name}: no RGB data — using xray")
            render_mode = "xray"
        reader = CloudUnitReader(transform=transform)
        try:
            if render_mode == "surface":
                units, unit_cloud_id, local_idx = _stream_units_by_cloud(stream_clouds)
                overrides = None
                if point_size == 1 and cloud_point_sizes:
                    overrides = {
                        local_idx[n]: v for n, v in cloud_point_sizes.items() if n in local_idx
                    }
                img, u_min_m, u_max_m, v_min_m, v_max_m, cell_size, cut_pixels = \
                    generate_surface_streaming(
                        reader.load_xyz, reader.load_xyzrgb, units, unit_cloud_id,
                        origin, u_hat, v_hat, n_hat,
                        cell_size=cell_size,
                        w_min=w_min,
                        w_max=w_max,
                        point_size=point_size,
                        padding_m=padding_m,
                        auto_cell=True,
                        point_size_overrides=overrides,
                        cut_half_width=cut_half_width,
                        transparent=transparent,
                        dark_background=dark_background,
                        progress_cb=_stream_progress_echo(name),
                    )
            else:
                units = _stream_units([cd.path for cd in stream_clouds])
                img, u_min_m, u_max_m, v_min_m, v_max_m, cell_size, cut_pixels = \
                    generate_xray_streaming(
                    reader.load_xyz, units, origin, u_hat, v_hat, n_hat,
                    cell_size=cell_size,
                    w_min=w_min,
                    w_max=w_max,
                    n_voxel_layers=n_voxel_layers,
                    padding_m=padding_m,
                    cut_half_width=cut_half_width,
                    transparent=transparent,
                    dark_background=dark_background,
                    progress_cb=_stream_progress_echo(name),
                )
        finally:
            reader.close()
        if cut_half_width is not None:
            img = _paint_cut_pixels(img, cut_pixels, img.width, cut_point_size, dark_background)
    else:
        if render_mode == "surface" and colors is None:
            click.echo(f"    {name}: no RGB data — using xray")
            render_mode = "xray"

        if render_mode == "surface":
            overrides = None
            if cloud_point_sizes and name_to_idx:
                overrides = {
                    name_to_idx[n]: v for n, v in cloud_point_sizes.items() if n in name_to_idx
                }
            img, u_min_m, u_max_m, v_min_m, v_max_m, cell_size = generate_surface(
                cloud, colors,
                origin, u_hat, v_hat, n_hat,
                cell_size=cell_size,
                w_min=w_min,
                w_max=w_max,
                point_size=point_size,
                padding_m=padding_m,
                auto_cell=True,
                source=source,
                point_size_overrides=overrides,
                transparent=transparent,
                dark_background=dark_background,
            )
        else:
            img, u_min_m, u_max_m, v_min_m, v_max_m, cell_size = generate_xray(
                cloud,
                origin, u_hat, v_hat, n_hat,
                cell_size=cell_size,
                w_min=w_min,
                w_max=w_max,
                n_voxel_layers=n_voxel_layers,
                padding_m=padding_m,
                transparent=transparent,
                dark_background=dark_background,
            )

        if apply_cut_overlay and cut_point_size > 0:
            img = overlay_section_cut(
                img, cloud, origin, u_hat, v_hat, n_hat,
                u_min_m, v_min_m, cell_size,
                cut_half_width=0.05, point_size=cut_point_size,
                dark_background=dark_background,
            )

    png_path = output_dir / f"{file_stem or name}.png"
    img.save(png_path, optimize=False)

    width_m  = u_max_m - u_min_m
    height_m = v_max_m - v_min_m
    _warn_if_coarsened(name, requested_cell, cell_size, width_m, height_m)

    cx = origin[0] + (u_min_m + width_m / 2) * u_hat[0]
    cy = origin[1] + (u_min_m + width_m / 2) * u_hat[1]
    cz = v_min_m + height_m / 2

    alpha = facade_alpha_degrees(u_hat)

    # Slab summary for display: clip infinity to avoid ugly output
    w_back_disp  = f"{-w_min:.2f}"  if w_min  > -_INF_DEPTH / 2 else "∞"
    w_front_disp = f"{+w_max:.2f}" if w_max  <  _INF_DEPTH / 2 else "∞"
    click.echo(
        f"    {name}: {img.width}×{img.height} px  |  "
        f"{width_m:.3f} × {height_m:.3f} m  |  "
        f"α={alpha:.1f}°  |  w=[{'-'+w_back_disp}…+{w_front_disp}] m  |  "
        f"{render_mode} @ {cell_size*1000:.1f} mm/px"
    )

    meta = {
        "type":        sec_type,
        "name":        name,
        "filepath":    str(png_path.resolve()),
        "center_mm":   [cx * 1000, cy * 1000, cz * 1000],
        "xsize_mm":    width_m  * 1000,
        "ysize_mm":    height_m * 1000,
        "alpha_deg":   alpha,
        "cell_size":   cell_size,
        "w_min_m":     w_min,
        "w_max_m":     w_max,
        "render_mode": render_mode,
        "u_min_m":     u_min_m,
        "u_max_m":     u_max_m,
        "v_min_m":     v_min_m,
        "v_max_m":     v_max_m,
        "p1_xy":       points_xy[0],
        "p2_xy":       points_xy[1],
    }
    return meta


def _process_plan(
    plan: PlanDef,
    cloud: np.ndarray | None,
    colors: np.ndarray | None,
    cell_size: float,
    n_voxel_layers: int,
    render_mode: str,
    point_size: int,
    output_dir: Path,
    padding_m: float = 0.0,
    source: np.ndarray | None = None,
    name_to_idx: dict[str, int] | None = None,
    file_stem: str | None = None,
    transparent: bool = False,
    dark_background: bool = False,
    stream_clouds: list[CloudDef] | None = None,
    transform: Transform | None = None,
) -> dict:
    """
    Generate section image for a horizontal plan section.

    `file_stem`, when given, names the PNG on disk instead of `plan.name`
    (see `_process_vertical`'s docstring for why this is separate from the
    element identity).

    `stream_clouds`, when given (see `run()`'s per-job streaming decision),
    renders via `projection.generate_xray_streaming`/
    `generate_surface_streaming` instead of the in-memory
    `generate_xray`/`generate_xray_plan_regions`/`generate_surface`,
    streaming this job's own clouds directly from disk -- `cloud`/`colors`/
    `source`/`name_to_idx` are unused in that case (see `_job_can_stream`).

    Returns metadata dict for sections.json.
    """
    requested_cell = cell_size
    origin = np.zeros(3)
    u_hat  = np.array([1.0, 0.0, 0.0])   # world X (Easting)
    v_hat  = np.array([0.0, 1.0, 0.0])   # world Y (Northing)
    n_hat  = np.array([0.0, 0.0, 1.0])   # world Z (vertical)

    if stream_clouds is not None:
        assert render_mode in ("xray", "surface"), \
            "streaming only supports xray/surface (see _job_can_stream)"
        if render_mode == "surface":
            if plan.regions:
                # Same xray-only restriction as the non-streaming branch
                # below -- see its comment.
                click.echo(
                    f"    [WARNING] {plan.name}: regions are only supported for "
                    "xray plans, ignored for this surface-mode render", err=True,
                )
            if not any(_e57_has_rgb(cd.path) for cd in stream_clouds):
                click.echo(f"    {plan.name}: no RGB data — using xray")
                render_mode = "xray"
        reader = CloudUnitReader(transform=transform)
        try:
            if render_mode == "surface":
                units, unit_cloud_id, local_idx = _stream_units_by_cloud(stream_clouds)
                overrides = None
                if point_size == 1 and plan.cloud_point_sizes:
                    overrides = {
                        local_idx[n]: v for n, v in plan.cloud_point_sizes.items()
                        if n in local_idx
                    }
                img, u_min, u_max, v_min, v_max, cell_size, _cut_pixels = \
                    generate_surface_streaming(
                        reader.load_xyz, reader.load_xyzrgb, units, unit_cloud_id,
                        origin, u_hat, v_hat, n_hat,
                        cell_size=cell_size,
                        w_min=plan.z_bottom,
                        w_max=plan.z_top,
                        point_size=point_size,
                        padding_m=padding_m,
                        auto_cell=True,
                        point_size_overrides=overrides,
                        transparent=transparent,
                        dark_background=dark_background,
                        progress_cb=_stream_progress_echo(plan.name),
                    )
            else:
                regions = [
                    (
                        r.points[0][0], r.points[0][1],
                        r.points[1][0], r.points[1][1],
                        r.angle_deg, r.z_bottom, r.z_top,
                    )
                    for r in plan.regions
                ] if plan.regions else None
                units = _stream_units([cd.path for cd in stream_clouds])
                img, u_min, u_max, v_min, v_max, cell_size, _cut_pixels = \
                    generate_xray_streaming(
                    reader.load_xyz, units, origin, u_hat, v_hat, n_hat,
                    cell_size=cell_size,
                    w_min=plan.z_bottom,
                    w_max=plan.z_top,
                    n_voxel_layers=n_voxel_layers,
                    padding_m=padding_m,
                    regions=regions,
                    transparent=transparent,
                    dark_background=dark_background,
                    progress_cb=_stream_progress_echo(plan.name),
                )
        finally:
            reader.close()
    elif render_mode == "surface":
        if plan.regions:
            # Regions are an xray-only feature for now (see
            # generate_xray_plan_regions's docstring) -- surface mode's
            # depth-buffer rasterize is a different algorithm this hasn't
            # been extended to. Warn rather than silently ignore, so a
            # region drawn on a surface-mode plan doesn't look like a bug.
            click.echo(
                f"    [WARNING] {plan.name}: regions are only supported for "
                "xray plans, ignored for this surface-mode render", err=True,
            )
        overrides = None
        if plan.cloud_point_sizes and name_to_idx:
            overrides = {
                name_to_idx[n]: v for n, v in plan.cloud_point_sizes.items()
                if n in name_to_idx
            }
        img, u_min, u_max, v_min, v_max, cell_size = generate_surface(
            cloud, colors,
            origin, u_hat, v_hat, n_hat,
            cell_size=cell_size,
            w_min=plan.z_bottom,
            w_max=plan.z_top,
            point_size=point_size,
            padding_m=padding_m,
            auto_cell=True,
            source=source,
            point_size_overrides=overrides,
            transparent=transparent,
            dark_background=dark_background,
        )
    elif plan.regions:
        img, u_min, u_max, v_min, v_max, cell_size = generate_xray_plan_regions(
            cloud,
            z_bottom=plan.z_bottom,
            z_top=plan.z_top,
            regions=[
                (
                    r.points[0][0], r.points[0][1],
                    r.points[1][0], r.points[1][1],
                    r.angle_deg, r.z_bottom, r.z_top,
                )
                for r in plan.regions
            ],
            cell_size=cell_size,
            n_voxel_layers=n_voxel_layers,
            padding_m=padding_m,
            transparent=transparent,
            dark_background=dark_background,
        )
    else:
        img, u_min, u_max, v_min, v_max, cell_size = generate_xray(
            cloud,
            origin, u_hat, v_hat, n_hat,
            cell_size=cell_size,
            w_min=plan.z_bottom,
            w_max=plan.z_top,
            n_voxel_layers=n_voxel_layers,
            padding_m=padding_m,
            transparent=transparent,
            dark_background=dark_background,
        )

    png_path = output_dir / f"{file_stem or plan.name}.png"
    img.save(png_path, optimize=False)

    width_m  = u_max - u_min
    height_m = v_max - v_min
    _warn_if_coarsened(plan.name, requested_cell, cell_size, width_m, height_m)
    cx = (u_min + u_max) / 2
    cy = (v_min + v_max) / 2
    cz = plan.z_bottom  # plan sits at its floor elevation

    click.echo(
        f"    {plan.name}: {img.width}×{img.height} px  |  "
        f"{width_m:.3f} × {height_m:.3f} m  |  "
        f"Z {plan.z_bottom:.3f} → {plan.z_top:.3f} m  |  "
        f"{render_mode} @ {cell_size*1000:.1f} mm/px"
    )

    meta = {
        "type":        "plan",
        "name":        plan.name,
        "filepath":    str(png_path.resolve()),
        "center_mm":   [cx * 1000, cy * 1000, cz * 1000],
        "xsize_mm":    width_m  * 1000,
        "ysize_mm":    height_m * 1000,
        "alpha_deg":   0.0,
        "cell_size":   cell_size,
        "render_mode": render_mode,
        "z_bottom":    plan.z_bottom,
        "z_top":       plan.z_top,
        "u_min_m":     u_min,
        "u_max_m":     u_max,
        "v_min_m":     v_min,
        "v_max_m":     v_max,
    }
    return meta


# ── CLI ──────────────────────────────────────────────────────────────────────

@click.group()
def main():
    """cloud2section — X-ray orthographic sections from LiDAR, for FreeCAD."""


@main.command("run")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--only", "-o",
    default=None, multiple=True,
    help="Process only sections with these names (repeatable). Default: all.",
)
@click.option(
    "--jobs", "-j",
    type=int, default=1,
    help="Parallel worker processes for image generation "
         "(1 = sequential, the default; 0 = auto, sized from CPU cores and "
         "available RAM -- see _default_auto_jobs(); N = N workers). "
         "Each worker holds its own multi-GB intermediate arrays, so parallel "
         "generation multiplies peak memory — the auto default is a rough "
         "estimate, not a guarantee (surface-mode renders in particular can "
         "spike into double-digit GB per worker); pass an explicit N if you "
         "know your project needs more or fewer workers than it picks.",
)
@click.option(
    "--no-macro", is_flag=True, default=False,
    help="Skip regenerating the .FCMacro (sections.json is still written). "
         "Used by the GUI's background render queue so exports never reflect "
         "unsaved state.",
)
def run(project_file: Path, only: tuple[str, ...], jobs: int, no_macro: bool):
    """
    Process all sections in PROJECT_FILE and generate the FreeCAD macro.

    \b
    Workflow:
      1. Edit your project TOML (add facades, sections, plans with XY picks).
      2. Run:  cloud2section run myproject.toml
      3. Open FreeCAD, run the generated .FCMacro.
      4. Use the Draft workbench to trace over the positioned image planes.

    To add a section later:
      1. Add it to the TOML.
      2. Re-run this command.
      3. Re-run the macro in FreeCAD -- only new/changed planes are affected.
    """
    click.echo(f"\ncloud2section :: {project_file.name}")
    click.echo("─" * 52)

    proj = load_project(project_file)
    proj.output_dir.mkdir(parents=True, exist_ok=True)
    _warn_duplicate_names(proj)

    # Georeference detection + the resulting world->local transform (see
    # project.is_georeferenced/resolve_world_transform): a project whose
    # clouds' raw bbox doesn't contain the origin is treated as a real
    # CH1903+/LV95 export and its origin_e/n/elevation become an actual
    # translation, not just annotation -- refuse to render rather than
    # silently corrupt every plan/preview with LV95-scale coordinates (see
    # _apply_transform's float32 precision note) if the local zero hasn't
    # been set yet.
    mismatch, _bboxes = _cloud_frame_mismatch([cd.path for cd in proj.clouds])
    if mismatch:
        raise click.ClickException(
            f"Cloud coordinate mismatch: {mismatch} -- remove one of the "
            "mismatched [[clouds]] entries from the project TOML before "
            "rendering."
        )
    project_bbox = _project_bbox(proj, _bboxes)
    georeferenced = is_georeferenced(project_bbox)
    if georeferenced and (proj.origin_e is None or proj.origin_n is None):
        raise click.ClickException(
            "This project's point cloud(s) look georeferenced (CH1903+/LV95 "
            "-- their bounding box is nowhere near the origin), but no local "
            "zero is set. Set origin_e/origin_n (and usually origin_elevation) "
            "under [project] before rendering."
        )
    transform = resolve_world_transform(proj, georeferenced)

    # Filter by --only if given
    filter_names = set(only) if only else None
    if filter_names:
        # `--only North` also selects elements whose identity got a building
        # prefix ("house North", see project.qualified_names) by their bare
        # TOML name -- unless that exact identity exists too.
        _all = proj.facades + proj.sections + proj.plans
        _ids = {e.name for e in _all}
        for _n in [n for n in filter_names if n not in _ids]:
            filter_names |= {e.name for e in _all if e.title == _n}

    def should_process(name: str) -> bool:
        return filter_names is None or name in filter_names

    metadata = {"project": proj.name, "images": []}

    # PNG filenames only carry a drawing number when there's a print template
    # to number them for at all -- same "moot without a template" gating
    # freecad_macro.py already applies to the Level-label/PlanNr numbers.
    # compute_drawing_numbers assigns every element a number either way (100+/
    # 200+/300+ for include_layout=True, a shared 900+ range otherwise), so
    # excluded elements still get a stable, distinct filename number without
    # joining the "real" layout sequence.
    numbers = compute_drawing_numbers(proj) if proj.page_template else None

    def _numbered_stem(kind: str, name: str) -> str | None:
        if numbers is None:
            return None
        n = numbers[kind].get(name)
        return f"{n} {name}" if n is not None else None

    # ── Build the job list (grouped: facades, then sections, then plans) ───────
    # Each job is (worker_fn, kwargs, name) where kwargs excludes the big cloud.
    # Built BEFORE any cloud is loaded (see the per-job streaming decision
    # right below): whether the render below even NEEDS a resident cloud at
    # all now depends on what's in this list, not the other way around.
    jobs_list: list[tuple] = []

    for sec_type, secs in (("facade", proj.facades), ("section", proj.sections)):
        for sec in secs:
            if not should_process(sec.name):
                continue
            w_min, w_max = _vertical_bounds(sec, proj, sec_type)
            kw = dict(
                name           = sec.name,
                sec_type       = sec_type,
                points_xy      = sec.points,
                cell_size      = sec.cell_size      or proj.cell_size,
                w_min          = w_min,
                w_max          = w_max,
                n_voxel_layers = sec.n_voxel_layers or proj.n_voxel_layers,
                render_mode    = sec.render_mode    or proj.render_mode,
                point_size     = sec.point_size     or proj.point_size,
                output_dir     = proj.output_dir,
                padding_m      = proj.padding,
                clouds         = sec.clouds,
                cloud_point_sizes = sec.cloud_point_sizes,
                file_stem      = _numbered_stem(sec_type, sec.name),
                transparent    = proj.transparent_background,
                dark_background = proj.dark_background,
                transform      = transform,
            )
            if sec_type == "section":
                kw["apply_cut_overlay"] = True
                # Explicit 0 disables the cut overlay entirely -- must not
                # fall back to the default the way `or` would (0 is falsy).
                kw["cut_point_size"] = (
                    sec.cut_point_size if sec.cut_point_size is not None else 1
                )
            jobs_list.append((_run_vertical_job, kw, sec.name))

    for plan in proj.plans:
        if not should_process(plan.name):
            continue
        jobs_list.append((_run_plan_job, dict(
            plan           = plan,
            cell_size      = plan.cell_size      or proj.cell_size,
            n_voxel_layers = plan.n_voxel_layers or proj.n_voxel_layers,
            render_mode    = plan.render_mode    or proj.render_mode,
            point_size     = plan.point_size     or proj.point_size,
            output_dir     = proj.output_dir,
            padding_m      = proj.padding,
            clouds         = plan.clouds,
            file_stem      = _numbered_stem("plan", plan.name),
            transparent    = proj.transparent_background,
            dark_background = proj.dark_background,
            transform      = transform,
        ), plan.name))

    # ── Per-job streaming decision ──────────────────────────────────────────
    # A header-only point count (near-free, no point data read) per job's own
    # clouds lets us decide -- BEFORE spending minutes loading anything --
    # whether that job's clouds would exceed available RAM, and if so, render
    # it via projection.generate_xray_streaming/generate_surface_streaming
    # (reading its clouds directly from disk, in bounded chunks) instead of
    # the shared resident array this loop otherwise falls back to. xray- and
    # surface-mode jobs whose clouds are all E57 are eligible
    # (`_job_can_stream`); any LAS/LAZ cloud still needs a chunked reader
    # (known-issues.md), so it keeps the old behaviour: a residual warning if
    # it still looks too big, same as this preflight check has always given
    # (the crash it's meant to give a user a chance to avoid: a real
    # 944M-point single-scan E57 needs ~24 GB just for its resident xyz+rgb
    # arrays).
    avail_gb = _available_ram_gb()
    for _fn, kw, name in jobs_list:
        cloud_defs = _resolve_job_clouds(kw["clouds"], proj.clouds)
        n_pts = _job_point_count(cloud_defs)
        if n_pts is None:
            continue
        kw["_n_points"] = n_pts
        if avail_gb is None:
            continue
        # Resident cloud PLUS this job's own render-time cost: comparing the
        # resident size alone let a 246M-point surface facade (~7 GB cloud,
        # ~24 GB real peak) run resident on a 32 GB laptop and get
        # OOM-killed even sequentially.
        est_gb = (n_pts * _BYTES_PER_POINT_ESTIMATE / (1024 ** 3)
                  + _job_render_gb(kw["render_mode"], n_pts))
        if est_gb <= _STREAM_RAM_FRACTION * avail_gb:
            continue
        if _job_can_stream(kw["render_mode"], cloud_defs):
            kw["stream_clouds"] = cloud_defs
            click.echo(
                f"  {name}: streaming ({est_gb:.1f} GB > {avail_gb:.1f} GB "
                "available RAM)"
            )
        else:
            click.echo(
                f"  [WARNING] {name}: {est_gb:.1f} GB ~= its clouds vs "
                f"{avail_gb:.1f} GB available RAM -- a non-E57 cloud can't "
                "stream yet, loading may swap heavily or be killed by the "
                "OOM manager. Consider decimating the cloud or freeing RAM "
                "before continuing."
            )

    # Load only the clouds a NON-streaming job actually needs once
    # (concatenated + source-tagged), then share with workers via fork (see
    # globals) -- skipped entirely when every selected job streams, which is
    # the actual point of the decision above: the huge cloud this preflight
    # used to warn about and load anyway is now never resident at all.
    global _WORKER_POINTS, _WORKER_COLORS, _WORKER_SOURCE, _WORKER_NAME_TO_IDX
    non_streaming_kws = [kw for _, kw, _ in jobs_list if "stream_clouds" not in kw]
    if non_streaming_kws:
        if any(kw["clouds"] is None for kw in non_streaming_kws):
            resident_clouds = list(proj.clouds)
        else:
            wanted = {n for kw in non_streaming_kws for n in kw["clouds"]}
            resident_clouds = [cd for cd in proj.clouds if cd.name in wanted]
        points, colors, source, name_to_idx = _load_all_clouds(resident_clouds, transform=transform)
        _WORKER_POINTS, _WORKER_COLORS = points, colors
        _WORKER_SOURCE, _WORKER_NAME_TO_IDX = source, name_to_idx
        for cd in resident_clouds:
            n = int(np.count_nonzero(source == name_to_idx[cd.name]))
            click.echo(f"  {cd.name}: {n:,} points")
        if len(resident_clouds) > 1:
            click.echo(f"  total: {len(points):,} points"
                       + ("  (RGB)" if colors is not None else "  (no RGB)"))
    else:
        # Every selected job streams -- echo header-only counts so the
        # summary output isn't silently empty.
        for cd in proj.clouds:
            n = _cloud_point_count(cd.path)
            click.echo(f"  {cd.name}: {n:,} points (streaming)" if n is not None
                       else f"  {cd.name}: streaming")
    click.echo()

    # ── Resolve worker count ──────────────────────────────────────────────────
    any_streaming = any("stream_clouds" in kw for _, kw, _ in jobs_list)
    if any_streaming:
        # A streaming job re-reads its own (potentially huge) cloud file(s)
        # directly from disk -- running more than one at once would mean N
        # workers concurrently re-reading the same file, thrashing disk I/O
        # for no benefit. Forcing sequential BEFORE any pool is ever created
        # means a streaming job never runs inside ProcessPoolExecutor at all
        # -- no concurrent-access case to reason about. (Today's default
        # `--jobs 1` already means this only changes behaviour for
        # `--jobs 0`/explicit N>1 "Process all" runs.)
        n_jobs = 1
        if jobs == 0 or jobs > 1:
            click.echo(
                "  [note] streaming render(s) in this batch -- forcing "
                "sequential execution (ignoring --jobs)"
            )
    elif jobs <= 0:
        has_surface = any(kw.get("render_mode") == "surface" for _, kw, _ in jobs_list)
        per_job_gb = max(
            (_job_render_gb(kw["render_mode"], kw["_n_points"])
             for _, kw, _ in jobs_list if "_n_points" in kw),
            default=0.0,
        )
        n_jobs = _default_auto_jobs(has_surface=has_surface, per_job_gb=per_job_gb)
    else:
        n_jobs = jobs
    n_jobs = max(1, min(n_jobs, len(jobs_list)))

    click.echo(
        f"Generating {len(jobs_list)} image(s)"
        + (f" with {n_jobs} parallel job(s):" if n_jobs > 1 else " (sequential):")
    )

    # ── Run (parallel via fork, or sequential) ────────────────────────────────
    # Every per-job try/except below catches Exception, not just ValueError
    # (the "expected" case, e.g. projection.py's "No points found in slab").
    # A too-narrow catch here was a real, severe bug: an element that raised
    # anything else -- most notably concurrent.futures.process.
    # BrokenProcessPool, a RuntimeError, when a worker rendering an
    # unbounded-depth surface-mode facade got OOM-killed by the OS -- fell
    # through uncaught and aborted run() before "Write outputs" ever ran,
    # silently discarding every OTHER already-rendered element's result too
    # (nothing gets written to sections.json, not even elements that
    # finished successfully earlier in the same batch). One bad element
    # must never take the whole batch down with it.
    if n_jobs > 1:
        # Share the cores between the forked workers' native (Rust) render
        # threads instead of each worker using all of them.
        _projection._rust_threads = max(1, (os.cpu_count() or 1) // n_jobs)
        try:
            ctx = mp.get_context("fork")
            with ProcessPoolExecutor(max_workers=n_jobs, mp_context=ctx) as ex:
                futures = [ex.submit(fn, kw) for fn, kw, _ in jobs_list]
                for (_, _, name), fut in zip(jobs_list, futures):
                    try:
                        metadata["images"].append(fut.result())
                    except Exception as e:
                        click.echo(f"    [WARNING] {name}: {e}", err=True)
        except (OSError, ValueError) as e:
            click.echo(f"  [parallel pool unavailable: {e} — running sequentially]")
            # Drop any partial results so the sequential rerun can't duplicate them.
            metadata["images"] = []
            n_jobs = 1
        finally:
            _projection._rust_threads = 0

    if n_jobs == 1:
        for fn, kw, name in jobs_list:
            # Start marker, flushed per job (click.echo flushes) -- the GUI's
            # background queue parses these lines for its status-bar progress.
            click.echo(f"  ▸ rendering {name} …")
            try:
                metadata["images"].append(fn(kw))
            except Exception as e:
                click.echo(f"    [WARNING] {name}: {e}", err=True)

    # ── Write outputs ─────────────────────────────────────────────────────────
    click.echo()

    meta_path  = proj.output_dir / "sections.json"
    macro_name = proj.name.replace(" ", "_")
    # Macro lives at project root (next to the TOML), not inside sections/
    macro_path = project_file.parent / f"{macro_name}.FCMacro"

    # When only a subset was processed (--only), merge the freshly rendered images
    # into the existing sections.json instead of replacing it (see _merge_images).
    n_fresh = len(metadata["images"])
    if filter_names is not None:
        metadata["images"] = _merge_images(metadata["images"], meta_path, proj)
        _reconcile_numbered_filenames(metadata["images"], proj)

    # Renames/deletes/renumbers since the last run leave outdated PNGs behind;
    # drop everything the previous sections.json referenced that the new one
    # no longer does (must happen before the new file replaces the old).
    _cleanup_replaced_pngs(meta_path, metadata["images"], proj.output_dir)

    # Carry over the pinned flat-layout anchors (top-level "layout" key, see
    # layout.compute_layout) -- a render rewrites this file wholesale, but the
    # anchors keep an already-built FreeCAD document's placement stable and
    # must survive every rewrite.
    if meta_path.exists():
        try:
            with open(meta_path, encoding="utf-8") as f:
                prev_anchors = json.load(f).get("layout")
        except (OSError, ValueError):
            prev_anchors = None
        if isinstance(prev_anchors, dict):
            metadata["layout"] = prev_anchors

    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)

    if not no_macro:
        macro_warnings = generate_macro(meta_path, macro_path, proj=proj,
                                        persist_anchors=True)
        for w in macro_warnings:
            click.echo(f"  [WARNING] {w}", err=True)

    n = len(metadata["images"])
    if filter_names is not None:
        click.echo(
            f"✓  {n_fresh} image(s) re-rendered, {n} total in macro "
            f"→ {proj.output_dir.name}/"
        )
    else:
        click.echo(f"✓  {n} image(s) → {proj.output_dir.name}/")
    if not no_macro:
        click.echo(f"✓  FreeCAD macro → {macro_path.name}  (project root)")
        click.echo()
        click.echo("Next step in FreeCAD:")
        click.echo(f"  Macro > Macros... > {macro_path.name} > Execute")
    click.echo()


# ── export commands ──────────────────────────────────────────────────────────
# All exports are pure transforms of the already-rendered images + sections.json
# (no cloud access): DXF and IFC next to the TOML, like the .FCMacro.


def _export_paths(project_file: Path) -> tuple[Project, Path, str]:
    """(proj, sections.json path, base output name) shared by export commands."""
    proj = load_project(project_file)
    meta_path = proj.output_dir / "sections.json"
    if not meta_path.is_file():
        raise click.ClickException(
            f"no {meta_path.name} in {proj.output_dir.name}/ — render the images "
            f"first:  cloud2section run {project_file.name}"
        )
    base_name = proj.name.replace(" ", "_")
    return proj, meta_path, base_name


@main.group("export")
def export():
    """Export the flat section layout from already-rendered images."""


@export.command("dxf")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--output", "-o",
    type=click.Path(path_type=Path), default=None,
    help="Combined-sheet DXF path (default: <Project>.dxf next to the TOML).",
)
@click.option(
    "--split/--no-split", "split", default=True,
    help="Also write one DXF per element next to the PNGs (default: on).",
)
def export_dxf(project_file: Path, output: Path | None, split: bool):
    """
    Write the section layout as DXF (images, datums, section lines, Z0).

    Two outputs: a combined sheet at the project root (PNGs referenced as
    sections/<name>.png relative to the DXF), plus — unless --no-split — one
    DXF per element inside the sections folder, with the image referenced by
    basename and verticals in element-local coordinates (P1 at X=0, Z=0 at
    Y=0).  Images too large for most CADs to display are automatically
    referenced through a downsampled <name>_cadview.png sidecar.  Unlike the
    FreeCAD macro, DXF exports are one-shot snapshots: re-export after
    changing sections.
    """
    from .dxf_export import write_dxf, write_dxf_split
    from .layout import load_layout

    proj, meta_path, base_name = _export_paths(project_file)
    dxf_path = output or project_file.parent / f"{base_name}.dxf"
    layout = load_layout(meta_path, persist=True)
    warnings = write_dxf(layout, dxf_path, proj=proj)
    if split:
        written, w2 = write_dxf_split(layout, proj.output_dir, proj=proj)
        warnings += [w for w in w2 if w not in warnings]
    for w in warnings:
        click.echo(f"  [WARNING] {w}", err=True)
    click.echo(f"✓  DXF sheet → {dxf_path}")
    if split:
        click.echo(f"✓  {len(written)} per-element DXF(s) → "
                   f"{proj.output_dir.name}/")


@export.command("ifc")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--output", "-o",
    type=click.Path(path_type=Path), default=None,
    help="Output IFC path (default: <Project>.ifc next to the TOML).",
)
def export_ifc(project_file: Path, output: Path | None):
    """
    Write the section layout as an IFC4 file (Site > Building > Storeys).

    Each plan/facade/section becomes an IfcBuildingStorey holding a textured
    image quad, its datum crosses and (verticals) its section line; the Z0
    line sits at building level.  Image textures reference the PNGs relative
    to the IFC file; viewers that don't render IFC textures still get the
    quad plus an IfcDocumentReference to the PNG.  One-shot snapshot —
    re-export after changing sections.
    """
    from .ifc_export import write_ifc
    from .layout import load_layout

    proj, meta_path, base_name = _export_paths(project_file)
    ifc_path = output or project_file.parent / f"{base_name}.ifc"
    warnings = write_ifc(load_layout(meta_path, persist=True), ifc_path, proj=proj)
    for w in warnings:
        click.echo(f"  [WARNING] {w}", err=True)
    click.echo(f"✓  IFC → {ifc_path}")


@export.command("macro")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--output", "-o",
    type=click.Path(path_type=Path), default=None,
    help="Output macro path (default: <Project>.FCMacro next to the TOML).",
)
def export_macro(project_file: Path, output: Path | None):
    """Regenerate the .FCMacro from existing images (no rendering)."""
    proj, meta_path, base_name = _export_paths(project_file)
    macro_path = output or project_file.parent / f"{base_name}.FCMacro"
    warnings = generate_macro(meta_path, macro_path, proj=proj,
                              persist_anchors=True)
    for w in warnings:
        click.echo(f"  [WARNING] {w}", err=True)
    click.echo(f"✓  FreeCAD macro → {macro_path}")


@export.command("images")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--output", "-o",
    type=click.Path(path_type=Path), default=None,
    help="Destination folder (default: <Project>_images next to the TOML).",
)
def export_images(project_file: Path, output: Path | None):
    """
    Copy every rendered full-resolution PNG as-is -- no DXF, no macro, no
    tiling/placement.  For a workflow that just wants the raw renders
    themselves (e.g. handing them to a tool that does its own placement),
    untouched at full resolution -- unlike the DXF/macro/IFC exports, which
    reference (and, for an oversized render, lossless-tile) these same files.
    """
    proj, meta_path, base_name = _export_paths(project_file)
    with open(meta_path, encoding="utf-8") as f:
        images = json.load(f).get("images", [])
    out_dir = output or project_file.parent / f"{base_name}_images"
    out_dir.mkdir(parents=True, exist_ok=True)
    written = 0
    for img in images:
        src = Path(img.get("filepath", ""))
        if not src.is_file():
            click.echo(f"  [WARNING] {img.get('name', '?')}: image not found, "
                      f"skipped: {src}", err=True)
            continue
        shutil.copy2(src, out_dir / src.name)
        written += 1
    click.echo(f"✓  {written} image(s) → {out_dir}/")


@main.command("init")
@click.argument("project_name")
@click.argument("las_file")
@click.option(
    "--output", "-o",
    default=None,
    help="Output file name (default: <project_name>.toml)",
)
def init(project_name: str, las_file: str, output: str | None):
    """
    Create a project TOML template.

    \b
    Example:
      cloud2section init "Haus Müller" cloud.laz

    Then edit the TOML to add your picks from CloudCompare.

    Picking coordinates in CloudCompare:
      1. Select the point cloud.
      2. Press Shift+P (Point Picking tool).
      3. Click a point on the facade.
      4. Read X, Y from the CloudCompare console (Z is ignored for facades).
      5. Repeat for the second point.
    """
    out_path = Path(output) if output else Path(f"{project_name.replace(' ', '_')}.toml")

    content = f'''\
# Recommended project layout:
#
#   {project_name.replace(' ', '_')}/        ← project root (keep everything here)
#   ├── {out_path.name}   ← this file
#   ├── {project_name.replace(' ', '_')}.FCMacro  ← generated macro (run in FreeCAD)
#   ├── {project_name.replace(' ', '_')}.FCStd     ← your FreeCAD file
#   ├── cloud/                       ← point cloud(s)
#   │   └── scan.e57
#   └── sections/                    ← generated images (output_dir below)
#       ├── EG.png
#       ├── sud.png
#       └── sections.json
#
# Move the whole folder and nothing breaks — all paths are relative.

[project]
name        = {repr(project_name)}
output_dir  = "sections"

# One or more aligned point clouds. Every render uses ALL clouds merged unless it
# names a subset with `clouds = [...]` (see the roof plan example below). Add more
# [[clouds]] tables to merge e.g. a sparse photogrammetry roof onto a LiDAR scan.
[[clouds]]
name = {repr(Path(las_file).name)}
path = {repr(las_file)}

# Pixel size in metres. 5 mm is good for detailed facades at 1:50.
# Use 0.010 (10 mm) for large facades or plans to keep file sizes manageable.
cell_size   = 0.005

# slab_depth is used by cut sections (measured behind the cut plane).
# Facades use w_front/w_back instead (see below).
slab_depth  = 0.10

# Number of voxel depth layers. Higher = smoother X-ray gradient but slower.
# 64 is fine for facades; use 128+ for tall plans with large Z ranges.
n_voxel_layers = 64


# ────────────────────────────────────────────────────────────────────────────
# FACADES
# Points picked in CloudCompare (Shift+P). Only X and Y matter.
# Convention: pick left-to-right when standing outside facing the facade.
#
# Slab model: w_front = distance in front of plane (toward camera, default 1.0 m)
#             w_back  = distance behind plane (into building, default = all)
# This means: camera → [1 m cap] → facade plane → [full building depth rendered]
# ────────────────────────────────────────────────────────────────────────────

[[facades]]
name   = "nord"
# Replace with your actual picks:
points = [[0.0, 0.0], [10.0, 0.0]]
# w_front = 1.0   # metres in front of plane toward camera (default: 1.0)
# w_back  = 20.0  # metres behind plane into building (default: all)
# cell_size = 0.005  # override pixel size for this facade

# [[facades]]
# name   = "sud"
# points = [[10.0, 12.0], [0.0, 12.0]]  # right-to-left = correct "outside" view

# [[facades]]
# name   = "est"
# points = [[10.0, 0.0], [10.0, 12.0]]

# [[facades]]
# name   = "ouest"
# points = [[0.0, 12.0], [0.0, 0.0]]


# ────────────────────────────────────────────────────────────────────────────
# SECTIONS (vertical cuts, same geometry as facades)
# ────────────────────────────────────────────────────────────────────────────

# [[sections]]
# name       = "schnitt_AA"
# points     = [[5.0, 0.0], [5.0, 12.0]]
# slab_depth = 0.10   # depth behind the cut plane (default: project slab_depth)
# w_front    = 0.02   # optional: show a thin layer in front of the cut too


# ────────────────────────────────────────────────────────────────────────────
# PLANS (horizontal sections)
# z_bottom and z_top in your coordinate system.
# 0.00 = main door threshold. Positive Z = above, negative Z = below.
#
# Tips:
#   - EG plan: z_bottom slightly below floor slab, z_top at window-sill height
#   - For Strickbau / Blockbau: set z_top just below the log course above
#     to see the full log pattern without the floor above cutting through
#   - Use more n_voxel_layers for large Z ranges to keep accumulation quality
# ────────────────────────────────────────────────────────────────────────────

[[plans]]
name     = "EG"
z_bottom = -0.10
z_top    =  1.20
# cell_size = 0.010      # 10 mm is often enough for plans
# n_voxel_layers = 128   # more layers for large Z range

# [[plans]]
# name     = "OG"
# z_bottom =  2.80
# z_top    =  4.00
'''

    out_path.write_text(content, encoding="utf-8")
    click.echo(f"Project template created: {out_path}")
    click.echo()
    click.echo("Next steps:")
    click.echo(f"  1. Edit {out_path} -- replace placeholder points with your CloudCompare picks")
    click.echo(f"  2. Run: cloud2section run {out_path}")


@main.command("probe")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
@click.argument("section_name")
def probe(project_file: Path, section_name: str):
    """
    Diagnose a facade/section by showing where cloud points fall relative to its plane.

    \b
    Use this when a section produces a "No points found in slab" warning.
    The histogram shows the signed distance (w) from the plane for all points,
    so you can see whether the plane is in the wrong place or facing the wrong way.

    \b
    Example:
      cloud2section probe myproject.toml ouest
    """
    proj = load_project(project_file)

    all_secs = [(s, "facade") for s in proj.facades] + \
               [(s, "section") for s in proj.sections]
    match = (next(((s, t) for s, t in all_secs if s.name == section_name), None)
             or next(((s, t) for s, t in all_secs if s.title == section_name), None))
    if match is None:
        raise click.ClickException(
            f"No facade or section named '{section_name}'. "
            f"Available: {[s.name for s, _ in all_secs]}"
        )
    sec, sec_type = match

    # Same georeference detection/transform as `run()` -- the printed bbox/
    # histogram below must be in the same (local) frame the picks are made
    # in, or the diagnostic becomes misleading.
    mismatch, _bboxes = _cloud_frame_mismatch([cd.path for cd in proj.clouds])
    if mismatch:
        raise click.ClickException(
            f"Cloud coordinate mismatch: {mismatch} -- remove one of the "
            "mismatched [[clouds]] entries from the project TOML before "
            "probing."
        )
    project_bbox = _project_bbox(proj, _bboxes)
    georeferenced = is_georeferenced(project_bbox)
    if georeferenced and (proj.origin_e is None or proj.origin_n is None):
        raise click.ClickException(
            "This project's point cloud(s) look georeferenced (CH1903+/LV95 "
            "-- their bounding box is nowhere near the origin), but no local "
            "zero is set. Set origin_e/origin_n (and usually origin_elevation) "
            "under [project] before probing."
        )
    transform = resolve_world_transform(proj, georeferenced)
    if not transform.is_identity:
        click.echo(
            "  [NOTE] project origin/rotation set -- coordinates below are "
            "in the LOCAL frame (post-transform), not raw LV95/scanner "
            "coordinates (see CLAUDE.md's Georeference section)."
        )

    points, _colors, source, name_to_idx = _load_all_clouds(proj.clouds, transform=transform)
    cloud, _, _ = _select_subset(points, None, source, name_to_idx, sec.clouds)
    if sec.clouds:
        click.echo(f"  (clouds: {', '.join(sec.clouds)})")

    origin, u_hat, v_hat, n_hat, pick_length = define_vertical_plane(
        sec.points[0], sec.points[1]
    )
    from .geometry import project_to_plane
    _, _, w = project_to_plane(cloud, origin, u_hat, v_hat, n_hat)

    w_min, w_max = _vertical_bounds(sec, proj, sec_type)

    w_back_disp  = f"{-w_min:.2f} m" if w_min  > -_INF_DEPTH / 2 else "∞"
    w_front_disp = f"{+w_max:.2f} m" if w_max  <  _INF_DEPTH / 2 else "∞"

    click.echo(f"\nProbe: {sec_type} '{section_name}'")
    click.echo(f"  P1 = ({sec.points[0][0]:.4f}, {sec.points[0][1]:.4f})")
    click.echo(f"  P2 = ({sec.points[1][0]:.4f}, {sec.points[1][1]:.4f})")
    click.echo(f"  u_hat (along facade) : ({u_hat[0]:.3f}, {u_hat[1]:.3f})")
    click.echo(f"  n_hat (outward normal): ({n_hat[0]:.3f}, {n_hat[1]:.3f})")
    click.echo(f"  slab: +{w_front_disp} in front (camera side) / {w_back_disp} behind")
    click.echo(f"  w range: [{w_min:.3f}, {w_max:.3f}] m")

    click.echo(f"  Cloud X : {cloud[:,0].min():.3f} → {cloud[:,0].max():.3f} m")
    click.echo(f"  Cloud Y : {cloud[:,1].min():.3f} → {cloud[:,1].max():.3f} m")
    click.echo(f"  Cloud Z : {cloud[:,2].min():.3f} → {cloud[:,2].max():.3f} m")

    n_in_slab = int(np.sum((w >= w_min) & (w <= w_max)))
    click.echo(f"  Points in slab : {n_in_slab:,} / {len(w):,}")

    # Histogram of signed w in 0.25 m bins, capped at ±15 m
    click.echo(f"\nSigned distance from plane (w), 0.25 m bins:")
    click.echo(f"  (+) = camera side / outward      (−) = into building")
    w_clip = np.clip(w, -15.0, 15.0)
    bins = np.arange(-15.0, 15.25, 0.25)
    counts, edges = np.histogram(w_clip, bins=bins)
    max_count = counts.max() if counts.max() > 0 else 1
    bar_width = 36
    for i, count in enumerate(counts):
        if count == 0:
            continue
        lo, hi = edges[i], edges[i + 1]
        mid = (lo + hi) / 2
        bar = "█" * max(1, int(count / max_count * bar_width))
        in_slab = "◄ IN SLAB" if w_min <= mid <= w_max else ""
        click.echo(f"  {lo:+6.2f} → {hi:+6.2f} m  {bar:<38} {in_slab}")

    click.echo()
    click.echo("If all bars are far from 0, the plane normal points the wrong way")
    click.echo("or the picks are not on the facade surface.")
    click.echo("Tip: positive w = outward (camera/scanner side of the plane).")
    click.echo()


@main.command("info")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
def info(project_file: Path):
    """Print a summary of the project without processing."""
    proj = load_project(project_file)
    click.echo(f"\nProject : {proj.name}")
    click.echo(f"Clouds  ({len(proj.clouds)}):")
    for c in proj.clouds:
        click.echo(f"  {c.name}: {c.path}")
    click.echo(f"Output  : {proj.output_dir}")
    click.echo(f"Defaults: cell_size={proj.cell_size*1000:.0f} mm, "
               f"slab_depth={proj.slab_depth:.2f} m, "
               f"n_voxel_layers={proj.n_voxel_layers}")
    total = len(proj.facades) + len(proj.sections) + len(proj.plans)
    click.echo(f"\nSections: {total} total")
    if proj.facades:
        click.echo(f"  Facades  ({len(proj.facades)}): " +
                   ", ".join(f.name for f in proj.facades))
    if proj.sections:
        click.echo(f"  Sections ({len(proj.sections)}): " +
                   ", ".join(s.name for s in proj.sections))
    if proj.plans:
        click.echo(f"  Plans    ({len(proj.plans)}): " +
                   ", ".join(f"{p.name} (Z {p.z_bottom:.2f}→{p.z_top:.2f})" for p in proj.plans))
    click.echo()


@main.command("ui")
@click.argument("project_file", type=click.Path(path_type=Path), required=False, default=None)
def ui(project_file: Path | None):
    """Launch the graphical project editor."""
    try:
        from .gui import main as gui_main
    except ImportError:
        click.echo("PyQt6 is required for the GUI. Install it with:")
        click.echo("  pip install 'cloud2section[gui]'")
        raise SystemExit(1)
    args = [str(project_file)] if project_file else []
    sys.argv = [sys.argv[0]] + args
    gui_main()


