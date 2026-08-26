"""
cloud2section CLI

Commands
--------
  cloud2section init <name> <las_file>   -- create a project TOML template
  cloud2section run <project.toml>       -- process all sections and generate macro
  cloud2section info <project.toml>      -- print project summary without processing
"""

import json
import multiprocessing as mp
import os
import shutil
import sys
from concurrent.futures import ProcessPoolExecutor, as_completed
from pathlib import Path

import click
import laspy
import numpy as np

from .freecad_macro import generate_macro
from .geometry import define_vertical_plane, facade_alpha_degrees
from .project import (
    CloudDef, Project, SectionDef, PlanDef, compute_drawing_numbers, load_project,
)
from .projection import generate_xray, generate_surface, overlay_section_cut
from .rooms import detect_rooms
from . import cloud_clean


# ── helpers ─────────────────────────────────────────────────────────────────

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
# Cleaning (cloud_clean.py) retains its whole per-point working set for one
# station at a time -- unlike rendering, there's no chunk-and-discard,
# since the full-station accept/reject mask has to span the whole file to
# write the cache. Budgeted from: XYZ f64 (24 B) + intensity f32 (4) +
# normals f32 (12) + row/col i32x2 (8) + range f32 (4) + voxel-grid working
# arrays (~8) ~= 60 B/point retained, rounded up with headroom for the
# voxel box-sum passes -- a 20M-point station is roughly 1.2-1.5 GB.
_RAM_GB_PER_JOB_CLEAN = 4.0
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


def _default_auto_jobs(has_surface: bool = False) -> int:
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
    silently reintroduce the OOM risk this function exists to prevent."""
    per_job = _RAM_GB_PER_JOB_SURFACE if has_surface else _RAM_GB_PER_JOB_XRAY
    return _auto_jobs_for_budget(per_job)


def _auto_jobs_for_budget(per_job_gb: float) -> int:
    """Shared core of _default_auto_jobs, parameterized on a per-job RAM
    budget -- also used by the cloud-cleaning batch job's own worker sizing
    (_RAM_GB_PER_JOB_CLEAN), which needs a different budget than either
    render mode."""
    cpu_n = os.cpu_count() or 1
    ram_gb = _available_ram_gb()
    if ram_gb is None:
        return min(cpu_n, 4)
    budget = max(0.0, ram_gb - _RAM_GB_RESERVED)
    ram_jobs = max(1, int(budget // per_job_gb))
    return max(1, min(cpu_n, ram_jobs, _AUTO_JOBS_CEILING))


def _default_auto_jobs_clean() -> int:
    """Worker count for the 'clean-clouds' batch job's `--jobs 0` (auto)."""
    return _auto_jobs_for_budget(_RAM_GB_PER_JOB_CLEAN)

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
    """Pool entry point for a facade/section (reads the forked cloud globals)."""
    sel = kw.pop("clouds")
    pts, col, src = _select_subset(
        _WORKER_POINTS, _WORKER_COLORS, _WORKER_SOURCE, _WORKER_NAME_TO_IDX, sel
    )
    return _process_vertical(
        cloud=pts, colors=col, source=src, name_to_idx=_WORKER_NAME_TO_IDX, **kw
    )


def _run_plan_job(kw: dict) -> dict:
    """Pool entry point for a plan (reads the forked cloud globals)."""
    sel = kw.pop("clouds")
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


def _load_points(las_file: Path) -> tuple[np.ndarray, np.ndarray | None]:
    """Load XYZ (and RGB if available) from a LAS/LAZ or E57 file.

    Returns:
        (xyz, rgb) where xyz is (N,3) float64 and rgb is (N,3) uint8 or None.
    """
    click.echo(f"  Loading {las_file.name} ...")
    suffix = las_file.suffix.lower()
    if suffix == ".e57":
        xyz, rgb = _load_e57(las_file)
    else:
        xyz, rgb = _load_las(las_file)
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


def _load_e57(path: Path) -> tuple[np.ndarray, np.ndarray | None]:
    import pye57
    e57 = pye57.E57(str(path))
    xyz_chunks: list[np.ndarray] = []
    rgb_chunks: list[np.ndarray] = []
    has_rgb = True
    for i in range(e57.scan_count):
        # transform=True (pye57 default) applies the per-scan pose automatically;
        # do not re-apply the rotation/translation manually.
        data = e57.read_scan(i, ignore_missing_fields=True, colors=True)
        x = data["cartesianX"].astype(np.float64)
        y = data["cartesianY"].astype(np.float64)
        z = data["cartesianZ"].astype(np.float64)
        xyz_chunks.append(np.vstack([x, y, z]).T)
        if has_rgb:
            try:
                # E57 colour channels can be float 0-1 or uint8 0-255 depending on scanner
                cr = np.asarray(data["colorRed"],   dtype=np.float32)
                cg = np.asarray(data["colorGreen"], dtype=np.float32)
                cb = np.asarray(data["colorBlue"],  dtype=np.float32)
                # Normalise to 0-255 if stored as 0-1 float
                if cr.max() <= 1.0:
                    cr, cg, cb = cr * 255, cg * 255, cb * 255
                rgb_chunks.append(np.stack(
                    [cr.astype(np.uint8), cg.astype(np.uint8), cb.astype(np.uint8)],
                    axis=1
                ))
            except (KeyError, Exception):
                has_rgb = False
    xyz = np.vstack(xyz_chunks)
    rgb = np.vstack(rgb_chunks) if has_rgb and rgb_chunks else None
    # Scanner without a camera exports all-zero colour channels.
    if rgb is not None and int(rgb.max()) < 5:
        rgb = None
    return xyz, rgb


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


def _load_all_clouds(
    clouds: list[CloudDef],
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
        xyz, rgb = _load_points(clouds[0].path)
        return xyz, rgb, np.zeros(len(xyz), dtype=np.uint16), name_to_idx

    counts = [_cloud_point_count(c.path) for c in clouds]
    if any(c is None for c in counts):
        # Header counts unavailable for some cloud — fall back to load-then-concat.
        return _load_all_clouds_fallback(clouds, name_to_idx)

    n_total = sum(counts)
    points = np.empty((n_total, 3), dtype=np.float64)
    source = np.empty(n_total, dtype=np.uint16)
    colors: np.ndarray | None = None   # allocated lazily on the first RGB cloud

    off = 0
    for i, cd in enumerate(clouds):
        xyz, rgb = _load_points(cd.path)
        n = len(xyz)
        if off + n > n_total:
            # Header undercounted — bail to the safe path with what we know.
            return _load_all_clouds_fallback(clouds, name_to_idx)
        points[off:off + n] = xyz
        source[off:off + n] = i
        if rgb is not None and colors is None:
            colors = np.empty((n_total, 3), dtype=np.uint8)
            colors[:off] = 128                      # earlier (no-RGB) clouds → grey
        if colors is not None:
            colors[off:off + n] = rgb if rgb is not None else 128
        off += n

    if off != n_total:                              # header overcounted — trim
        points = points[:off]
        source = source[:off]
        if colors is not None:
            colors = colors[:off]
    return points, colors, source, name_to_idx


def _load_all_clouds_fallback(
    clouds: list[CloudDef], name_to_idx: dict[str, int],
) -> tuple[np.ndarray, np.ndarray | None, np.ndarray, dict[str, int]]:
    """Concatenation path when header point counts are unavailable."""
    xyz_parts: list[np.ndarray] = []
    rgb_parts: list[np.ndarray | None] = []
    src_parts: list[np.ndarray] = []
    any_rgb = False
    for i, cd in enumerate(clouds):
        xyz, rgb = _load_points(cd.path)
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
    cloud: np.ndarray,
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
) -> dict:
    """
    Generate section image for a vertical section (facade or cut).

    w_min/w_max are in the plane-normal (w) direction:
      positive w = outward (camera side), negative w = into building.

    `file_stem`, when given, names the PNG on disk instead of `name` (used to
    prefix the drawing number -- see `_numbered_stem` in `run()`); `name`
    itself is always the plain element identity used elsewhere in the
    metadata (sections.json `name`, GUI dirty-tracking, ...).

    Returns metadata dict for sections.json.
    """
    origin, u_hat, v_hat, n_hat, _length = define_vertical_plane(
        points_xy[0], points_xy[1]
    )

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
        img, u_min_m, u_max_m, v_min_m, v_max_m = generate_xray(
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
    cloud: np.ndarray,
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
) -> dict:
    """
    Generate section image for a horizontal plan section.

    `file_stem`, when given, names the PNG on disk instead of `plan.name`
    (see `_process_vertical`'s docstring for why this is separate from the
    element identity).

    Returns metadata dict for sections.json.
    """
    origin = np.zeros(3)
    u_hat  = np.array([1.0, 0.0, 0.0])   # world X (Easting)
    v_hat  = np.array([0.0, 1.0, 0.0])   # world Y (Northing)
    n_hat  = np.array([0.0, 0.0, 1.0])   # world Z (vertical)

    if render_mode == "surface":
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
    else:
        img, u_min, u_max, v_min, v_max = generate_xray(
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
    cx = (u_min + u_max) / 2
    cy = (v_min + v_max) / 2
    cz = plan.z_bottom  # plan sits at its floor elevation

    click.echo(
        f"    {plan.name}: {img.width}×{img.height} px  |  "
        f"{width_m:.3f} × {height_m:.3f} m  |  "
        f"Z {plan.z_bottom:.3f} → {plan.z_top:.3f} m  |  "
        f"{render_mode} @ {cell_size*1000:.1f} mm/px"
    )

    # Auto-detect room footprints + floor/ceiling heights from the same
    # point cloud (independent of render_mode -- see rooms.py). Runs for
    # every plan with no user input; skipped candidates (too small,
    # non-rectangular, no clear ceiling) are left for the user to handle by
    # hand in FreeCAD (CLAUDE.md's "generates with as little user input as
    # possible" design philosophy).
    room_results, room_warnings = detect_rooms(
        cloud, plan.z_bottom, plan.z_top, n_voxel_layers=n_voxel_layers,
    )
    for w in room_warnings:
        click.echo(f"    [WARNING] {plan.name}: {w}", err=True)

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
        "spaces": [
            {
                "key": r.key, "name": r.name,
                "cx_m": r.cx, "cy_m": r.cy,
                "width_m": r.width, "length_m": r.length,
                "angle_deg": r.angle_deg,
                "floor_z_m": r.floor_z_m, "height_m": r.height_m,
                "area_m2": r.area_m2,
            }
            for r in room_results
        ],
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

    # Filter by --only if given
    filter_names = set(only) if only else None

    def should_process(name: str) -> bool:
        return filter_names is None or name in filter_names

    # Load all clouds once (concatenated + source-tagged), then share with workers
    # via fork (see globals).  Per-render cloud selection masks this shared set.
    # Swap in each cloud's cached cleaned LAZ where cleaning is enabled and a
    # fresh cache exists (see cloud_clean.py) -- never triggers cleaning
    # itself, that's the explicit 'clean-clouds' command's job.
    effective_clouds, clean_warnings = cloud_clean.resolve_effective_clouds(proj)
    for w in clean_warnings:
        click.echo(f"  [WARNING] {w}", err=True)
    global _WORKER_POINTS, _WORKER_COLORS, _WORKER_SOURCE, _WORKER_NAME_TO_IDX
    points, colors, source, name_to_idx = _load_all_clouds(effective_clouds)
    _WORKER_POINTS, _WORKER_COLORS = points, colors
    _WORKER_SOURCE, _WORKER_NAME_TO_IDX = source, name_to_idx
    for cd in proj.clouds:
        n = int(np.count_nonzero(source == name_to_idx[cd.name]))
        click.echo(f"  {cd.name}: {n:,} points")
    if len(proj.clouds) > 1:
        click.echo(f"  total: {len(points):,} points"
                   + ("  (RGB)" if colors is not None else "  (no RGB)"))
    click.echo()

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
        ), plan.name))

    # ── Resolve worker count ──────────────────────────────────────────────────
    if jobs <= 0:
        has_surface = any(kw.get("render_mode") == "surface" for _, kw, _ in jobs_list)
        n_jobs = _default_auto_jobs(has_surface=has_surface)
    else:
        n_jobs = jobs
    n_jobs = max(1, min(n_jobs, len(jobs_list)))

    click.echo(
        f"Generating {len(jobs_list)} image(s)"
        + (f" with {n_jobs} parallel job(s):" if n_jobs > 1 else " (sequential):")
    )

    # ── Run (parallel via fork, or sequential) ────────────────────────────────
    if n_jobs > 1:
        try:
            ctx = mp.get_context("fork")
            with ProcessPoolExecutor(max_workers=n_jobs, mp_context=ctx) as ex:
                futures = [ex.submit(fn, kw) for fn, kw, _ in jobs_list]
                for (_, _, name), fut in zip(jobs_list, futures):
                    try:
                        metadata["images"].append(fut.result())
                    except ValueError as e:
                        click.echo(f"    [WARNING] {name}: {e}", err=True)
        except (OSError, ValueError) as e:
            click.echo(f"  [parallel pool unavailable: {e} — running sequentially]")
            # Drop any partial results so the sequential rerun can't duplicate them.
            metadata["images"] = []
            n_jobs = 1

    if n_jobs == 1:
        for fn, kw, name in jobs_list:
            # Start marker, flushed per job (click.echo flushes) -- the GUI's
            # background queue parses these lines for its status-bar progress.
            click.echo(f"  ▸ rendering {name} …")
            try:
                metadata["images"].append(fn(kw))
            except ValueError as e:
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


@main.command("clean-clouds")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--only", "-o",
    default=None, multiple=True,
    help="Clean only these cloud names (repeatable). Default: every cloud "
         "with cleaning effectively enabled (see [[cloud_groups]]/`clean`).",
)
@click.option(
    "--jobs", "-j",
    type=int, default=0,
    help="Parallel worker processes (0 = auto, sized from CPU cores and "
         "available RAM -- see _default_auto_jobs_clean(); N = N workers). "
         "Each worker cleans one station independently -- no shared state, "
         "unlike 'run's render jobs.",
)
@click.option(
    "--force", is_flag=True, default=False,
    help="Re-clean even if a fresh cache already exists.",
)
def clean_clouds_cmd(project_file: Path, only: tuple[str, ...], jobs: int, force: bool):
    """
    Clean point clouds (noise/reflection-artifact removal, see cloud_clean.py)
    for every cloud with cleaning effectively enabled, writing a cached
    cleaned LAZ that 'run'/'probe' pick up automatically. Cleaning is opt-in
    per [[cloud_groups]] (default off), with per-cloud overrides -- this
    command never renders anything and never touches sections.json.

    \b
    Example:
      cloud2section clean-clouds myproject.toml
      cloud2section clean-clouds myproject.toml --only "Scan_001.e57" --force
    """
    proj = load_project(project_file)
    filter_names = set(only) if only else None

    targets = [
        cd for cd in proj.clouds
        if proj.effective_clean(cd) and (filter_names is None or cd.name in filter_names)
    ]
    if not targets:
        click.echo("No clouds have cleaning enabled" +
                   (" among --only selection." if filter_names else "."))
        return

    jobs_list = targets if force else [
        cd for cd in targets if not cloud_clean.is_cache_valid(cd, proj)
    ]
    n_cached = len(targets) - len(jobs_list)
    click.echo(f"\ncloud2section clean-clouds :: {project_file.name}")
    click.echo("─" * 52)
    click.echo(f"Cleaning {len(jobs_list)} of {len(targets)} scan(s) "
               f"({n_cached} already cached)")
    if not jobs_list:
        click.echo("✓  Nothing to do.")
        return

    n_jobs = _default_auto_jobs_clean() if jobs <= 0 else max(1, jobs)
    n_jobs = min(n_jobs, len(jobs_list))
    click.echo(f"  ({n_jobs} parallel worker(s))")

    def _report(r: dict) -> None:
        stats = r["stats"]
        click.echo(
            f"    {r['name']}: {stats['n_kept']:,}/{stats['n_total']:,} kept "
            f"({stats['pct_removed']*100:.1f}% removed -- "
            f"general {stats['n_general']}, normal {stats['n_normal']}, "
            f"intensity {stats['n_intensity']}, range-jump {stats['n_rangejump']})"
        )
        for w in r["warnings"]:
            click.echo(f"    [WARNING] {r['name']}: {w}", err=True)

    # One bad file (corrupt/unreadable) must never abort an otherwise-
    # successful unattended batch of up to ~300 -- same "warn and keep
    # going" posture run()'s own per-job try/except already applies to
    # render jobs, just against the wider set of exceptions a raw point-
    # cloud file read can raise (OSError, pye57/laspy-specific errors, …).
    n_done = 0
    n_failed = 0
    if n_jobs == 1:
        for cd in jobs_list:
            # Flushed marker per station -- the GUI's determinate progress
            # bar parses this same convention run()'s sequential path uses.
            click.echo(f"  ▸ cleaning {cd.name} …")
            try:
                _report(cloud_clean.clean_and_write_cache(cd.path, proj.output_dir))
            except Exception as e:
                click.echo(f"    [WARNING] {cd.name}: cleaning failed: {e}", err=True)
                n_failed += 1
            n_done += 1
    else:
        with ProcessPoolExecutor(max_workers=n_jobs) as ex:
            futures = {
                ex.submit(cloud_clean.clean_and_write_cache, cd.path, proj.output_dir): cd
                for cd in jobs_list
            }
            # Report in COMPLETION order (as_completed), not submission order --
            # markers must reflect real progress for the GUI's determinate bar,
            # not fire all at once at submission time.
            for fut in as_completed(futures):
                cd = futures[fut]
                n_done += 1
                click.echo(f"  ▸ cleaning {cd.name} … ({n_done}/{len(jobs_list)})")
                try:
                    _report(fut.result())
                except Exception as e:
                    click.echo(f"    [WARNING] {cd.name}: cleaning failed: {e}", err=True)
                    n_failed += 1
    if n_failed:
        click.echo(f"✓  Cleaned {len(jobs_list) - n_failed} of {len(jobs_list)} scan(s) "
                   f"({n_failed} failed -- see warnings above).")
    else:
        click.echo(f"✓  Cleaned {len(jobs_list)} scan(s).")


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
    match = next(((s, t) for s, t in all_secs if s.name == section_name), None)
    if match is None:
        raise click.ClickException(
            f"No facade or section named '{section_name}'. "
            f"Available: {[s.name for s, _ in all_secs]}"
        )
    sec, sec_type = match

    effective_clouds, clean_warnings = cloud_clean.resolve_effective_clouds(proj)
    for w in clean_warnings:
        click.echo(f"  [WARNING] {w}", err=True)
    points, _colors, source, name_to_idx = _load_all_clouds(effective_clouds)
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


