"""
Voxel-grid point-cloud cleaning: statistical outlier removal plus
opportunistic mirror/glass-reflection-artifact heuristics, for terrestrial
LiDAR (.e57) and photogrammetry (.las/.laz) point clouds.

Numpy-only, no scipy/KD-tree, for a load-bearing reason: a tree-based k-NN
search at hundreds-of-millions-of-points scale, times up to ~300 scan
stations in one project, risks a multi-day batch on a normal laptop. Bin
points into a 3D voxel grid instead (single O(N) pass, `np.bincount`) and
aggregate neighbor counts/sums from the surrounding voxel block via a
separable box filter -- the same class of technique `projection.py`'s voxel
accumulation already uses in this codebase, and the documented fast
alternative to full statistical/radius KNN outlier removal (see e.g. Open3D's
own docs on voxel-based outlier removal).

Four signals, combined by rejecting a point if ANY fires (each signal is
tuned conservatively/high-precision, so OR-combining independent specialists
catches structurally distinct artifact types -- isolated noise, mirror-ghost
clusters, edge mixed-pixels -- without needing relative-weight calibration
against labeled data that doesn't exist):

  1. General density outlier (always runs) -- the CloudCompare-SOR
     equivalent: a point in an abnormally sparse voxel neighborhood.
  2. Normal-consistency (only if normals are present -- E57 via a
     proprietary Leica Register 360 extension, or LAS 1.4 extra dimensions
     from photogrammetry software): a point whose normal disagrees with its
     neighborhood's average, or whose neighborhood disagrees with itself.
  3. Intensity-anomaly (only if intensity is present): a point whose
     intensity is a strong statistical outlier (unconditionally), or a
     weaker outlier that is ALSO spatially isolated -- typical of
     specular/multi-path returns off glass/mirror/chrome, which usually
     show up as a whole coherent cluster, not scattered noise.
  4. Row/column range-discontinuity (structured E57 scans only, per scan
     index): a sharp jump in range relative to a point's immediate raster
     neighbors -- the classic "mixed pixel"/edge multi-bounce signature.

All constants below are documented heuristics needing real-world tuning
against actual projects.
"""

import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .projection import _chunk_pts

# ── Tunable constants ──────────────────────────────────────────────────────

_CLEAN_VOXEL_SIZE_M = 0.05   # fixed neighbor-count voxel edge, independent of render cell_size
# Guard: the voxel edge auto-doubles past this (never hard-fails) -- see
# _auto_voxel_size. This is a MEMORY cap, not a statistical-quality knob:
# grid size is n_vox = extent_x/size * extent_y/size * extent_z/size, so it
# scales with a station's PHYSICAL EXTENT (how spread out it is), not its
# point count -- a wide/sparse scan (a long hallway, an outdoor courtyard)
# can blow the grid up even with a modest point count, while a compact
# room-sized station stays small regardless of density. A real crash traced
# to this: a 350-station batch OOM-killed the whole app; one real station
# (59.8 x 36.2 x 7.7 m, only 8.6M points -- unremarkable) built a 134.6M-
# voxel grid under the OLD 200M cap (1.08 GB for a single float64 array),
# and the pipeline builds several such grids (density, valid-normal-count,
# one per normal-consistency axis) -- verified empirically: that one
# station's fresh-process peak RSS was 4.2 GB (essentially the ENTIRE
# _RAM_GB_PER_JOB_CLEAN budget by itself, whose own budget comment only
# accounts for per-POINT array costs, not this). Lowering the cap here
# doubles the voxel edge much earlier for a spatially wide station (0.05 m
# -> 0.10 m here, an 8x smaller grid since it's cubic) -- confirmed the
# same real station then peaks at 1.78 GB, back in line with a normal
# compact-room station and comfortably inside budget. A typical room-sized
# station is unaffected either way (its grid was never anywhere near either
# cap). cloud_clean.py's own log(density)/MAD approach already tolerates a
# coarser grid for exactly this "unusually large station" case -- the
# auto-doubling escape hatch already existed, it just wasn't conservative
# enough to catch a REAL station's shape, only a pathological one.
_MAX_CLEAN_VOXELS = 25_000_000
_MAD_TO_SIGMA = 1.4826       # MAD-to-sigma consistency constant for a normal distribution

_MAD_K = 3.5                 # general density-outlier threshold (MAD units)
_NORMAL_ANGLE_DEG = 35.0     # normal-consistency: max deviation from a coherent local mean
_NORMAL_COHERENCE_MIN = 0.5  # mean-resultant-length of neighborhood normals below this ->
                              # the neighborhood itself is too scattered to trust any point in it
_INTENSITY_MAD_K_STRONG = 3.0  # unconditional intensity-anomaly threshold (MAD units, global) --
                                # fires regardless of isolation; see intensity_anomaly_mask
_INTENSITY_MAD_K_ISOLATED = 2.0  # weaker threshold, only combined with isolation (small/sparse
                                  # anomalous clusters that don't clear the unconditional bar)
_ISOLATION_MAX_NEIGHBORS = 3 # spatial-isolation companion condition for the intensity signal
_RANGE_JUMP_M = 0.15         # row/column range-discontinuity threshold, metres

_MAX_REMOVED_FRAC = 0.25     # guardrail: warn (never block) past this removed fraction
_CLEAN_ALGO_VERSION = 4      # bump on any constant/algorithm change -> invalidates all caches

_NORMAL_FIELD_CANDIDATES = [
    ("nor:normalX", "nor:normalY", "nor:normalZ"),
    ("normalX", "normalY", "normalZ"),
    ("nx", "ny", "nz"),
]
_LAS_NORMAL_FIELD_CANDIDATES = [
    ("normalx", "normaly", "normalz"),
    ("nx", "ny", "nz"),
]


@dataclass
class RawScanData:
    """One logical scan raster's worth of point data -- everything but xyz
    is optional and used opportunistically. For a multi-scan E57 file, the
    caller builds one RawScanData PER scan index (row/col/range_ are only
    meaningful within a single scan's own raster) and cleans each
    separately -- see cloud_clean's reader functions."""
    xyz: np.ndarray                       # (N,3) float64
    rgb: np.ndarray | None = None         # (N,3) uint8
    intensity: np.ndarray | None = None   # (N,) float32
    normals: np.ndarray | None = None     # (N,3) float32, unit vectors
    row: np.ndarray | None = None         # (N,) int32, structured-scan raster row
    col: np.ndarray | None = None         # (N,) int32, structured-scan raster column
    range_: np.ndarray | None = None      # (N,) float32, distance from scan_origin
    scan_origin: np.ndarray | None = None # (3,) float64


@dataclass
class CleanResult:
    keep_mask: np.ndarray          # (N,) bool, True = keep
    stats: dict                    # n_total/n_kept/n_general/n_normal/n_intensity/n_rangejump/pct_removed
    warnings: list[str] = field(default_factory=list)


# ── Voxel grid primitives ──────────────────────────────────────────────────

@dataclass
class _VoxelMeta:
    size: float
    mins: np.ndarray        # (3,)
    dims: np.ndarray        # (3,) int64 -- (nx, ny, nz)
    idx: np.ndarray         # (N,3) int64 -- per-point (ix, iy, iz)
    key: np.ndarray         # (N,) int64 -- flat voxel index
    n_vox: int


def _box_sum_3d(grid: np.ndarray, radius: int = 1) -> np.ndarray:
    """Sum of `grid` values within a (2r+1)^3 neighborhood, via `radius`
    sequential separable shift-and-add passes along each axis in turn --
    O(n_vox), cheap even at tens of millions of voxels.

    Adds shifted slices of `out` directly into `acc` in place, rather than
    building full zero-filled shifted copies first -- halves the number of
    full-size temporary arrays alive at once (2 -- `out`/`acc` -- instead of
    4), which matters here specifically because grid size scales with a
    station's physical extent, not point count, and can still reach tens of
    millions of cells even under `_MAX_CLEAN_VOXELS`'s own cap (see that
    constant's docstring for the real crash this was tuned against)."""
    out = grid.astype(np.float64, copy=True)
    for axis in range(3):
        acc = out.copy()
        for s in range(1, radius + 1):
            sl_dst = [slice(None)] * 3
            sl_src = [slice(None)] * 3
            sl_dst[axis] = slice(s, None)
            sl_src[axis] = slice(0, -s)
            acc[tuple(sl_dst)] += out[tuple(sl_src)]
            sl_dst[axis] = slice(0, -s)
            sl_src[axis] = slice(s, None)
            acc[tuple(sl_dst)] += out[tuple(sl_src)]
        out = acc
    return out


def _auto_voxel_size(xyz: np.ndarray, base_size: float, max_voxels: int):
    """Doubles the voxel edge until the grid fits under `max_voxels` --
    never raises; an unusually large/fine station just gets a coarser grid
    rather than failing an unattended batch."""
    size = base_size
    while True:
        mins = xyz.min(axis=0)
        maxs = xyz.max(axis=0)
        dims = np.maximum(1, np.ceil((maxs - mins) / size).astype(np.int64) + 1)
        n_vox = int(dims[0]) * int(dims[1]) * int(dims[2])
        if n_vox <= max_voxels:
            return size, mins, dims
        size *= 2.0


def _voxel_setup(xyz: np.ndarray, voxel_size: float, max_voxels: int) -> _VoxelMeta:
    size, mins, dims = _auto_voxel_size(xyz, voxel_size, max_voxels)
    idx = np.floor((xyz - mins) / size).astype(np.int64)
    idx = np.clip(idx, 0, dims - 1)
    nx, ny, _nz = dims
    key = (idx[:, 2] * ny + idx[:, 1]) * nx + idx[:, 0]
    n_vox = int(dims[0]) * int(dims[1]) * int(dims[2])
    return _VoxelMeta(size=size, mins=mins, dims=dims, idx=idx, key=key, n_vox=n_vox)


def _grid_shape(dims: np.ndarray) -> tuple[int, int, int]:
    return (int(dims[2]), int(dims[1]), int(dims[0]))   # (nz, ny, nx) -- matches the key formula


def _bincount_chunked(key: np.ndarray, weights: np.ndarray | None, n_vox: int) -> np.ndarray:
    """np.bincount over `key` (optionally weighted), chunked via the same
    RAM-adaptive `_chunk_pts()` projection.py already uses, to bound
    transient memory on a very large station."""
    n = len(key)
    chunk = _chunk_pts()
    acc = np.zeros(n_vox, dtype=np.float64)
    for s in range(0, n, chunk):
        e = s + chunk
        acc += np.bincount(
            key[s:e],
            weights=None if weights is None else weights[s:e],
            minlength=n_vox,
        )
    return acc


def _point_density(vm: _VoxelMeta) -> np.ndarray:
    """Per-point neighbor count: the number of points in the point's own
    voxel plus its 3x3x3 surrounding block (including itself)."""
    counts_flat = _bincount_chunked(vm.key, None, vm.n_vox)
    counts_grid = counts_flat.reshape(_grid_shape(vm.dims))
    density_grid = _box_sum_3d(counts_grid, radius=1)
    return density_grid[vm.idx[:, 2], vm.idx[:, 1], vm.idx[:, 0]]


def _point_local_mean(vm: _VoxelMeta, values: np.ndarray, density: np.ndarray) -> np.ndarray:
    """Per-point local mean of `values` over the same 3x3x3 voxel
    neighborhood `density` (= _point_density(vm), reused rather than
    recomputed) was already built from."""
    sum_flat = _bincount_chunked(vm.key, values, vm.n_vox)
    sum_grid = sum_flat.reshape(_grid_shape(vm.dims))
    sum_box = _box_sum_3d(sum_grid, radius=1)
    point_sum = sum_box[vm.idx[:, 2], vm.idx[:, 1], vm.idx[:, 0]]
    return np.where(density > 0, point_sum / np.maximum(density, 1), 0.0)


def _point_valid_count(vm: _VoxelMeta, valid_mask: np.ndarray) -> np.ndarray:
    """Per-point count of neighbors (3x3x3 block, including itself) for
    which `valid_mask` is True -- the denominator a local mean should use
    when not every point carries meaningful data for that value (e.g. a
    real non-zero normal; a scan commonly has some fraction of points where
    normal computation failed and the field is exported as all-zero). Using
    the RAW point density as the denominator there silently dilutes the
    mean toward zero in proportion to the invalid fraction, which is a
    different thing from genuine directional disagreement between valid
    normals -- found as a real bug via a real terrestrial scan (~15% of
    points carried an all-zero normal; diluting by the raw density alone
    inflated normal_consistency_mask's flagged fraction by roughly a
    quarter over the valid-only denominator, see normal_consistency_mask)."""
    counts_flat = _bincount_chunked(vm.key, valid_mask.astype(np.float64), vm.n_vox)
    counts_grid = counts_flat.reshape(_grid_shape(vm.dims))
    counts_box = _box_sum_3d(counts_grid, radius=1)
    return counts_box[vm.idx[:, 2], vm.idx[:, 1], vm.idx[:, 0]]


# ── Robust statistics ──────────────────────────────────────────────────────

def _mad(x: np.ndarray) -> float:
    med = float(np.median(x))
    return float(np.median(np.abs(x - med)))


def _mad_low_outlier_mask(x: np.ndarray, k: float) -> np.ndarray:
    """True where x[i] is abnormally LOW relative to the median (density/
    count-style outlier: a point in an unusually DENSE voxel is real detail,
    not noise -- only sparse/low values are ever flagged here). Uses
    median + MAD, not mean/std (which is itself skewed by the very outliers
    being detected) -- MAD's 50% breakdown point stays reliable even when a
    whole spatially-localized cluster, not just scattered points, is
    corrupted.

    Known limitation: this assumes a roughly unimodal "normal" population.
    A genuinely BIMODAL density distribution (a large minority of points
    forming their own coherent low-density mode, not just scattered noise
    -- found while testing this module against a deliberately extreme
    synthetic case) can inflate the MAD enough that the threshold goes
    negative, silently disabling this signal for that station entirely.
    The `_MAX_REMOVED_FRAC` guardrail catches the opposite failure (too
    aggressive) but not this one (too permissive); if a real project shows
    this, it needs a real fix (e.g. a local rather than whole-station MAD),
    not a workaround here."""
    med = float(np.median(x))
    mad = _mad(x)
    if mad <= 0:
        return np.zeros(len(x), dtype=bool)
    thresh = med - k * _MAD_TO_SIGMA * mad
    return x < thresh


# ── The four signals ───────────────────────────────────────────────────────

def normal_consistency_mask(vm: _VoxelMeta, normals: np.ndarray) -> np.ndarray:
    """Flags a point if EITHER its local neighborhood's normals disagree
    with each other (mean-resultant-length of the averaged unit normals is
    low -- a standard directional-concentration measure: 1.0 = perfectly
    aligned, 0.0 = pointing every which way) OR this point's own normal
    diverges sharply from an otherwise-coherent neighborhood mean.

    The local mean is averaged over neighbors with a VALID (non-zero)
    normal only (`_point_valid_count`), not over the neighborhood's raw
    point density -- a point whose own normal failed to compute (exported
    all-zero, common at edges/grazing incidence) contributes nothing to the
    sum either way, but dividing by the full point count instead of the
    valid count silently drags the mean length down in proportion to the
    invalid fraction, which is dilution, not genuine directional
    disagreement. A neighborhood with zero valid normals carries no
    information at all and is never flagged from lack of data."""
    own_len = np.linalg.norm(normals, axis=1)
    own_valid = own_len > 1e-6
    valid_count = _point_valid_count(vm, own_valid)
    mean = np.stack([
        _point_local_mean(vm, normals[:, c].astype(np.float64), valid_count)
        for c in range(3)
    ], axis=1)
    mean_len = np.linalg.norm(mean, axis=1)
    has_data = valid_count > 0
    incoherent = has_data & (mean_len < _NORMAL_COHERENCE_MIN)

    dot = np.sum(normals * mean, axis=1)
    denom = np.maximum(own_len * mean_len, 1e-9)
    cos_angle = np.where(own_valid & has_data & ~incoherent,
                          np.clip(dot / denom, -1.0, 1.0), 1.0)
    angle_deg = np.degrees(np.arccos(cos_angle))

    return incoherent | (angle_deg > _NORMAL_ANGLE_DEG)


def intensity_anomaly_mask(
    vm: _VoxelMeta, density: np.ndarray, intensity: np.ndarray,
) -> np.ndarray | None:
    """Flags a point whose intensity deviates from the station's GLOBAL
    median by more than a MAD-based threshold, in one of two ways:

      - unconditionally, past a STRONG threshold (`_INTENSITY_MAD_K_STRONG`);
      - past a weaker threshold (`_INTENSITY_MAD_K_ISOLATED`), but only if
        ALSO spatially isolated (few voxel neighbors).

    A prior version required isolation unconditionally -- reasonable for a
    handful of stray ghost points, but self-cancelling for exactly the case
    this signal exists to catch: a mirror/glass reflection or a specular
    multi-path return is usually a whole COHERENT cluster (a window's worth
    of ghost returns, a strip of retroreflective material), not scattered
    noise, so `density <= _ISOLATION_MAX_NEIGHBORS` was almost never true for
    it. Measured on a real terrestrial station: a `_ISOLATION_MAX_NEIGHBORS`-
    or-fewer neighborhood affected under 0.001% of points, while a real
    ~9%-of-scan
    intensity-saturation spike (consistent with retroreflective/specular
    returns) sat entirely above the unconditional threshold and was
    previously invisible to this signal end to end -- the AND-isolation gate
    was rejecting exactly the artifact class it was built for.

    Deliberately compared against the global median, not a local
    neighborhood mean -- a tight cluster of ghost/multi-path points (the
    exact case this signal targets) tends to share similarly anomalous
    intensity, so a local-mean comparison self-cancels: each point's
    "neighbors" are the other ghost points, making the cluster look
    internally consistent. Comparing against the whole station's typical
    intensity instead has no such blind spot.

    Returns None (whole signal disabled) if intensity carries no real
    signal at all (all-zero, same convention _load_las's RGB-all-zero
    check already uses)."""
    if len(intensity) == 0 or float(np.max(intensity)) <= 0:
        return None
    global_median = float(np.median(intensity))
    global_mad = _mad(intensity)
    if global_mad <= 0:
        return None
    deviation = np.abs(intensity.astype(np.float64) - global_median)
    strongly_anomalous = deviation > (_INTENSITY_MAD_K_STRONG * _MAD_TO_SIGMA * global_mad)
    weakly_anomalous = deviation > (_INTENSITY_MAD_K_ISOLATED * _MAD_TO_SIGMA * global_mad)
    isolated = density <= _ISOLATION_MAX_NEIGHBORS
    return strongly_anomalous | (weakly_anomalous & isolated)


def range_jump_mask(row: np.ndarray, col: np.ndarray, range_: np.ndarray) -> np.ndarray:
    """Flags a point whose range jumps by more than _RANGE_JUMP_M relative
    to any of its 4 immediate structured-scan raster neighbors -- the
    classic mixed-pixel/edge multi-bounce artifact signature. Pure 2D array
    indexing, no voxel grid -- the cheapest signal of all."""
    n_rows = int(row.max()) + 1
    n_cols = int(col.max()) + 1
    grid = np.full((n_rows, n_cols), np.nan, dtype=np.float64)
    grid[row, col] = range_

    def neighbor_diff(shift: int, axis: int) -> np.ndarray:
        shifted = np.full_like(grid, np.nan)
        if axis == 0:
            if shift > 0:
                shifted[shift:, :] = grid[:-shift, :]
            else:
                shifted[:shift, :] = grid[-shift:, :]
        else:
            if shift > 0:
                shifted[:, shift:] = grid[:, :-shift]
            else:
                shifted[:, :shift] = grid[:, -shift:]
        return np.abs(grid - shifted)

    diffs = np.stack([
        neighbor_diff(1, 0), neighbor_diff(-1, 0),
        neighbor_diff(1, 1), neighbor_diff(-1, 1),
    ])
    with np.errstate(invalid="ignore"):
        max_diff = np.nanmax(diffs, axis=0)
    flagged_grid = np.nan_to_num(max_diff, nan=0.0) > _RANGE_JUMP_M
    return flagged_grid[row, col]


# ── Orchestration ──────────────────────────────────────────────────────────

def clean_cloud(data: RawScanData) -> CleanResult:
    """Run all applicable signals and combine by rejecting a point if ANY
    fires. `data.xyz` is required; every other field is used opportunistically
    when present."""
    n = len(data.xyz)
    if n == 0:
        return CleanResult(keep_mask=np.zeros(0, dtype=bool),
                            stats={"n_total": 0, "n_kept": 0, "n_general": 0,
                                   "n_normal": 0, "n_intensity": 0,
                                   "n_rangejump": 0, "n_removed": 0, "pct_removed": 0.0})

    vm = _voxel_setup(data.xyz, _CLEAN_VOXEL_SIZE_M, _MAX_CLEAN_VOXELS)
    density = _point_density(vm)
    # log-space, not raw density: real scan density varies MULTIPLICATIVELY
    # across a surface (distance-squared falloff, angle of incidence,
    # reflectivity), even for entirely valid points -- confirmed against a
    # real building scan, raw-density MAD was so wide the threshold went
    # far below zero and never fired at all (0% flagged on genuinely dense
    # data). Density is always >= 1 (a point always includes itself in its
    # own neighborhood count), so log() is always defined here.
    general_flag = _mad_low_outlier_mask(np.log(density), _MAD_K)

    normal_flag = np.zeros(n, dtype=bool)
    if data.normals is not None:
        normal_flag = normal_consistency_mask(vm, data.normals)

    intensity_flag = np.zeros(n, dtype=bool)
    if data.intensity is not None:
        m = intensity_anomaly_mask(vm, density, data.intensity)
        if m is not None:
            intensity_flag = m

    range_flag = np.zeros(n, dtype=bool)
    if data.row is not None and data.col is not None and data.range_ is not None:
        range_flag = range_jump_mask(data.row, data.col, data.range_)

    reject = general_flag | normal_flag | intensity_flag | range_flag
    keep = ~reject

    n_removed = int(reject.sum())
    pct_removed = n_removed / n
    stats = {
        "n_total": n,
        "n_kept": int(keep.sum()),
        "n_general": int(general_flag.sum()),
        "n_normal": int(normal_flag.sum()),
        "n_intensity": int(intensity_flag.sum()),
        "n_rangejump": int(range_flag.sum()),
        "n_removed": n_removed,
        "pct_removed": pct_removed,
    }
    warnings: list[str] = []
    if pct_removed > _MAX_REMOVED_FRAC:
        warnings.append(
            f"cleaning removed {pct_removed*100:.0f}% of points "
            f"(exceeds the {_MAX_REMOVED_FRAC*100:.0f}% guardrail) -- "
            "inspect the result / re-tune thresholds"
        )
    return CleanResult(keep_mask=keep, stats=stats, warnings=warnings)


# ── Readers ─────────────────────────────────────────────────────────────────

def _e57_candidate_normal_fields(point_fields: list) -> tuple | None:
    """Return the first plausible normal-field-name triple that's actually
    present in this scan, or None. Leica Register 360 can export normals in
    .e57 via a proprietary extension not part of the base ASTM E57 spec --
    the literal field name is UNVERIFIED (no sample file available at
    implementation time). See read_e57_station's docstring for what happens
    when nothing matches."""
    present = set(point_fields)
    for candidate in _NORMAL_FIELD_CANDIDATES:
        if all(f in present for f in candidate):
            return candidate
    return None


def read_e57_station(path: Path, warnings: list | None = None) -> list:
    """Read every scan in an E57 file as a list of RawScanData -- usually
    one (a Register-360-exported station file is normally a single scan),
    but e57.scan_count can be >1; row/col range-jump cleaning must stay
    scoped to a single scan's own raster, so this returns one RawScanData
    PER SCAN rather than concatenating -- callers clean (and, for the
    row/col signal, MUST clean) each entry separately.

    Bypasses pye57's public read_scan() entirely: it only exposes fixed
    intensity/colors/row_column kwargs, no way to request an extra field
    like normals. Uses the lower-level E57.make_buffers() instead so every
    requested field (including normals, once discovered) shares exactly one
    cartesianInvalidState mask -- avoids the alignment risk of reconciling
    two independent reads.
    """
    import pye57
    if warnings is None:
        warnings = []
    e57 = pye57.E57(str(path))
    results = []
    for i in range(e57.scan_count):
        header = e57.get_header(i)
        present = list(header.point_fields)
        present_set = set(present)

        fields = ["cartesianX", "cartesianY", "cartesianZ"]
        has_valid_state = "cartesianInvalidState" in present_set
        if has_valid_state:
            fields.append("cartesianInvalidState")
        has_intensity = "intensity" in present_set
        if has_intensity:
            fields.append("intensity")
        has_rgb = all(f in present_set for f in ("colorRed", "colorGreen", "colorBlue"))
        if has_rgb:
            fields += ["colorRed", "colorGreen", "colorBlue"]
        has_rowcol = "rowIndex" in present_set and "columnIndex" in present_set
        if has_rowcol:
            fields += ["rowIndex", "columnIndex"]

        normal_fields = _e57_candidate_normal_fields(present)
        if normal_fields is not None:
            for f in normal_fields:
                pye57.e57.SUPPORTED_POINT_FIELDS.setdefault(f, "f")
            fields += list(normal_fields)
        else:
            # Self-diagnosing fallback: surface exactly which non-standard
            # fields ARE present, so the true naming convention becomes
            # obvious on the user's first real Leica-normals-exported file,
            # instead of silently having no normals signal.
            unknown_extra = [f for f in present if f not in pye57.e57.SUPPORTED_POINT_FIELDS]
            if unknown_extra:
                warnings.append(
                    f"{path.name} (scan {i}): normals not recognized -- "
                    f"unhandled field(s) present: {unknown_extra}"
                )

        data, buffers = e57.make_buffers(fields, header.point_count)
        header.points.reader(buffers).read()

        if has_valid_state:
            valid = ~np.asarray(data["cartesianInvalidState"]).astype(bool)
            for f in fields:
                if f != "cartesianInvalidState":
                    data[f] = data[f][valid]

        xyz = np.column_stack(
            [data["cartesianX"], data["cartesianY"], data["cartesianZ"]]
        ).astype(np.float64)
        if header.has_pose():
            xyz = e57.to_global(xyz, header.rotation, header.translation)

        rgb = None
        if has_rgb:
            cr = np.asarray(data["colorRed"], dtype=np.float32)
            cg = np.asarray(data["colorGreen"], dtype=np.float32)
            cb = np.asarray(data["colorBlue"], dtype=np.float32)
            if len(cr) and cr.max() <= 1.0:
                cr, cg, cb = cr * 255, cg * 255, cb * 255
            rgb = np.stack([cr, cg, cb], axis=1).astype(np.uint8)
            if len(rgb) == 0 or int(rgb.max()) < 5:
                rgb = None

        intensity = np.asarray(data["intensity"], dtype=np.float32) if has_intensity else None

        normals = None
        if normal_fields is not None:
            n = np.column_stack([
                np.asarray(data[normal_fields[0]], dtype=np.float64),
                np.asarray(data[normal_fields[1]], dtype=np.float64),
                np.asarray(data[normal_fields[2]], dtype=np.float64),
            ])
            if header.has_pose():
                # Normals are DIRECTION vectors, not positions -- rotate
                # only, NEVER translate. Reusing to_global (which adds
                # translation) here would silently corrupt every rotated
                # station's normal field.
                n = (header.rotation_matrix @ n.T).T
            normals = n.astype(np.float32)

        row = col = scan_origin = range_ = None
        if has_rowcol:
            row = np.asarray(data["rowIndex"], dtype=np.int32)
            col = np.asarray(data["columnIndex"], dtype=np.int32)
            scan_origin = np.asarray(e57.scan_position(i)[0], dtype=np.float64)
            range_ = np.linalg.norm(xyz - scan_origin, axis=1).astype(np.float32)

        results.append(RawScanData(
            xyz=xyz, rgb=rgb, intensity=intensity, normals=normals,
            row=row, col=col, range_=range_, scan_origin=scan_origin,
        ))
    return results


def read_las_station(path: Path, warnings: list | None = None) -> RawScanData:
    """Read one LAS/LAZ file's worth of point data. Unstructured (no
    row/column raster -- the range-jump signal never applies here);
    intensity via laspy's native `intensity` attribute (present in every
    point format, just never read by this app before this feature);
    normals via LAS 1.4 "extra dimensions" (a de facto convention some
    photogrammetry tools, e.g. Metashape/RealityCapture, use to carry
    per-point normals -- checked case-insensitively against a short
    candidate list)."""
    import laspy
    if warnings is None:
        warnings = []
    with laspy.open(path) as f:
        las = f.read()

    xyz = np.column_stack([
        np.asarray(las.x, dtype=np.float64),
        np.asarray(las.y, dtype=np.float64),
        np.asarray(las.z, dtype=np.float64),
    ])

    rgb = None
    if hasattr(las, "red"):
        cr = (np.asarray(las.red, dtype=np.float32) / 256.0)
        cg = (np.asarray(las.green, dtype=np.float32) / 256.0)
        cb = (np.asarray(las.blue, dtype=np.float32) / 256.0)
        rgb = np.stack([cr, cg, cb], axis=1).astype(np.uint8)
        if len(rgb) == 0 or int(rgb.max()) < 5:
            rgb = None

    # All-zero intensity (a scanner with no calibrated intensity channel) is
    # left for intensity_anomaly_mask's own check to catch -- same single
    # place that check lives for the E57 reader, rather than duplicating it
    # here too.
    intensity = np.asarray(las.intensity, dtype=np.float32) if hasattr(las, "intensity") else None

    normals = None
    try:
        extra_names = {n.lower(): n for n in las.point_format.extra_dimension_names}
    except Exception:
        extra_names = {}
    for candidate in _LAS_NORMAL_FIELD_CANDIDATES:
        if all(c in extra_names for c in candidate):
            nx = np.asarray(las[extra_names[candidate[0]]], dtype=np.float64)
            ny = np.asarray(las[extra_names[candidate[1]]], dtype=np.float64)
            nz = np.asarray(las[extra_names[candidate[2]]], dtype=np.float64)
            normals = np.column_stack([nx, ny, nz]).astype(np.float32)
            break
    else:
        if extra_names:
            warnings.append(
                f"{path.name}: normals not recognized -- "
                f"unhandled extra dimension(s) present: {sorted(set(extra_names.values()))}"
            )

    return RawScanData(xyz=xyz, rgb=rgb, intensity=intensity, normals=normals)


# ── Caching ─────────────────────────────────────────────────────────────────

def _cache_key(resolved_path: Path) -> str:
    return hashlib.sha1(str(resolved_path).encode("utf-8")).hexdigest()[:16]


def cache_paths(resolved_source_path: Path, output_dir: Path) -> tuple:
    """(laz_path, json_path) for a cloud's cache entry. Keyed by the
    resolved ABSOLUTE source path (not basename) -- a scan-group import can
    carry many same-named files in sibling folders (e.g. 300 stations each
    literally named "Scan_001.e57" ... "Scan_300.e57" is not realistic, but
    duplicate basenames across subfolders genuinely are)."""
    key = _cache_key(resolved_source_path)
    cache_dir = output_dir / "clean_cache"
    return cache_dir / f"{key}.laz", cache_dir / f"{key}.json"


def is_cache_valid(cd, proj) -> bool:
    """True if a fresh cleaned cache exists for this cloud: both files
    present, metadata's source path/mtime/size match a fresh stat, and the
    algorithm version matches (bumping _CLEAN_ALGO_VERSION invalidates
    every existing cache in one step)."""
    laz_path, json_path = cache_paths(cd.path, proj.output_dir)
    if not laz_path.exists() or not json_path.exists():
        return False
    try:
        meta = json.loads(json_path.read_text(encoding="utf-8"))
        st = cd.path.stat()
        return (
            meta.get("source_path") == str(cd.path)
            and meta.get("source_mtime_ns") == st.st_mtime_ns
            and meta.get("source_size") == st.st_size
            and meta.get("algo_version") == _CLEAN_ALGO_VERSION
        )
    except (OSError, ValueError, json.JSONDecodeError):
        return False


def write_cache(
    source_path: Path, output_dir: Path,
    xyz: np.ndarray, rgb: np.ndarray | None, stats: dict,
) -> tuple:
    """Write cleaned XYZ(+RGB) to a LAZ cache (laspy point format 3 --
    confirmed the minimal format that still carries RGB; format 6 does
    not) plus a metadata JSON used by is_cache_valid. Only XYZ+RGB are
    persisted -- intensity/normals/row-col were transient algorithm inputs
    with no downstream consumer in this app today."""
    import laspy
    laz_path, json_path = cache_paths(source_path, output_dir)
    laz_path.parent.mkdir(parents=True, exist_ok=True)

    header = laspy.LasHeader(point_format=3, version="1.2")
    header.offsets = xyz.min(axis=0) if len(xyz) else np.zeros(3)
    header.scales = [1e-4, 1e-4, 1e-4]   # 0.1 mm -- below this pipeline's own
                                          # float32 (~0.01 mm) precision floor
    las = laspy.LasData(header)
    las.x = xyz[:, 0]
    las.y = xyz[:, 1]
    las.z = xyz[:, 2]
    if rgb is not None:
        # LAS RGB is 16-bit; _load_las reads it back down by /256, so scale
        # this app's 8-bit convention up by the matching x256 on write.
        las.red = rgb[:, 0].astype(np.uint16) * 256
        las.green = rgb[:, 1].astype(np.uint16) * 256
        las.blue = rgb[:, 2].astype(np.uint16) * 256
    las.write(str(laz_path))

    st = source_path.stat()
    meta = {
        "source_path": str(source_path),
        "source_mtime_ns": st.st_mtime_ns,
        "source_size": st.st_size,
        "algo_version": _CLEAN_ALGO_VERSION,
        "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "stats": stats,
    }
    json_path.write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return laz_path, json_path


def resolve_effective_clouds(proj) -> tuple:
    """For each project cloud, swap in its cached cleaned LAZ when cleaning
    is enabled AND a valid cache exists; otherwise return the cloud
    unchanged. Never triggers cleaning itself -- that is the explicit
    'clean-clouds' batch job's responsibility. Pure function, no printing
    (mirrors the warnings-list convention write_dxf/write_ifc/generate_macro
    already use). Returns (clouds, warnings)."""
    from dataclasses import replace
    out = []
    warnings: list[str] = []
    for cd in proj.clouds:
        if proj.effective_clean(cd):
            if is_cache_valid(cd, proj):
                laz_path, _ = cache_paths(cd.path, proj.output_dir)
                out.append(replace(cd, path=laz_path))
                continue
            warnings.append(
                f"{cd.name}: cleaning enabled but no valid cache -- run "
                "'cloud2section clean-clouds' first (rendering from raw data for now)"
            )
        out.append(cd)
    return out, warnings


def clean_and_write_cache(path: Path, output_dir: Path) -> dict:
    """Read, clean, and cache one cloud file (E57 or LAS/LAZ) -- the unit of
    work for the 'clean-clouds' batch job. Picklable / no shared state, so
    it can run directly in a ProcessPoolExecutor worker -- each worker opens
    its own file independently."""
    warnings: list[str] = []
    suffix = path.suffix.lower()
    if suffix == ".e57":
        scans = read_e57_station(path, warnings)
    elif suffix in (".las", ".laz"):
        scans = [read_las_station(path, warnings)]
    else:
        raise ValueError(f"Unsupported point cloud format for cleaning: {path.suffix}")

    kept_xyz = []
    kept_rgb = []
    any_rgb = False
    agg_stats = {"n_total": 0, "n_kept": 0, "n_general": 0, "n_normal": 0,
                 "n_intensity": 0, "n_rangejump": 0, "n_removed": 0}
    for scan in scans:
        result = clean_cloud(scan)
        warnings.extend(result.warnings)
        for k in agg_stats:
            agg_stats[k] += result.stats.get(k, 0)
        kept_xyz.append(scan.xyz[result.keep_mask])
        if scan.rgb is not None:
            any_rgb = True
            kept_rgb.append(scan.rgb[result.keep_mask])
        else:
            kept_rgb.append(None)

    xyz = np.concatenate(kept_xyz, axis=0) if kept_xyz else np.empty((0, 3))
    rgb = None
    if any_rgb:
        # Mid-grey (128), not black, for a scan (within a multi-scan E57)
        # that had no colour of its own -- matches cli._load_all_clouds'
        # own "earlier (no-RGB) clouds -> grey" convention for the same
        # mixed-colour-availability situation.
        rgb = np.concatenate(
            [r if r is not None else np.full((len(x), 3), 128, dtype=np.uint8)
             for r, x in zip(kept_rgb, kept_xyz)],
            axis=0,
        )
    agg_stats["pct_removed"] = (
        agg_stats["n_removed"] / agg_stats["n_total"] if agg_stats["n_total"] else 0.0
    )

    write_cache(path, output_dir, xyz, rgb, agg_stats)
    return {"name": path.name, "stats": agg_stats, "warnings": warnings}
