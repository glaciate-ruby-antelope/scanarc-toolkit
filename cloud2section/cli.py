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
import sys
from pathlib import Path

import click
import laspy
import numpy as np
from tqdm import tqdm

from .freecad_macro import generate_macro, generate_watcher_macro
from .geometry import define_vertical_plane, facade_alpha_degrees
from .project import Project, SectionDef, PlanDef, load_project
from .projection import generate_xray


# ── helpers ─────────────────────────────────────────────────────────────────

def _safe_fc_name(name: str) -> str:
    """Convert section name to a valid FreeCAD object name (alphanumeric + _)."""
    safe = "".join(c if c.isalnum() or c == "_" else "_" for c in name)
    return f"c2s_{safe}"


def _load_points(las_file: Path) -> np.ndarray:
    """Load XYZ from a LAS/LAZ or E57 file. Returns (N, 3) float64 array."""
    click.echo(f"  Loading {las_file.name} ...")
    suffix = las_file.suffix.lower()
    if suffix == ".e57":
        pts = _load_e57(las_file)
    else:
        pts = _load_las(las_file)
    click.echo(f"  {len(pts):,} points loaded")
    return pts


def _load_las(path: Path) -> np.ndarray:
    with laspy.open(path) as f:
        las = f.read()
    return las.xyz.astype(np.float64)  # las.xyz returns (N,3) numpy array


def _load_e57(path: Path) -> np.ndarray:
    import pye57
    e57 = pye57.E57(str(path))
    chunks = []
    for i in range(e57.scan_count):
        # transform=True (pye57 default) applies the per-scan pose automatically;
        # do not re-apply the rotation/translation manually.
        data = e57.read_scan(i, ignore_missing_fields=True)
        x = data["cartesianX"].astype(np.float64)
        y = data["cartesianY"].astype(np.float64)
        z = data["cartesianZ"].astype(np.float64)
        chunks.append(np.vstack([x, y, z]).T)
    return np.vstack(chunks)


def _process_vertical(
    name: str,
    sec_type: str,
    points_xy: list[list[float]],
    cloud: np.ndarray,
    cell_size: float,
    slab_depth: float,
    n_voxel_layers: int,
    output_dir: Path,
) -> dict:
    """
    Generate X-ray image for a vertical section (facade or cut).

    Returns metadata dict for sections.json.
    """
    origin, u_hat, v_hat, n_hat, _length = define_vertical_plane(
        points_xy[0], points_xy[1]
    )

    img, u_min, u_max, v_min, v_max = generate_xray(
        cloud,
        origin, u_hat, v_hat, n_hat,
        cell_size=cell_size,
        w_min=-slab_depth / 2.0,
        w_max=+slab_depth / 2.0,
        n_voxel_layers=n_voxel_layers,
    )

    png_path = output_dir / f"{name}.png"
    img.save(png_path, optimize=False)

    width_m  = u_max - u_min    # image width in metres
    height_m = v_max - v_min    # image height in metres

    # Centre of image in world space
    # P1 displaced by (u_min + width/2) along u_hat, plus (v_min + height/2) in Z
    cx = origin[0] + (u_min + width_m / 2) * u_hat[0]
    cy = origin[1] + (u_min + width_m / 2) * u_hat[1]
    cz = v_min + height_m / 2

    alpha = facade_alpha_degrees(u_hat)

    click.echo(
        f"    {name}: {img.width}×{img.height} px  |  "
        f"{width_m:.3f} × {height_m:.3f} m  |  "
        f"α={alpha:.1f}°  |  slab={slab_depth:.2f} m"
    )

    return {
        "type":      sec_type,
        "name":      name,
        "fc_name":   _safe_fc_name(name),
        "filepath":  str(png_path.resolve()),
        "center_mm": [cx * 1000, cy * 1000, cz * 1000],
        "xsize_mm":  width_m  * 1000,
        "ysize_mm":  height_m * 1000,
        "alpha_deg": alpha,
        "cell_size": cell_size,
        "slab_depth": slab_depth,
        # Raw extents (for reference / debugging)
        "u_min_m":   u_min,
        "u_max_m":   u_max,
        "v_min_m":   v_min,
        "v_max_m":   v_max,
        "p1_xy":     points_xy[0],
        "p2_xy":     points_xy[1],
    }


def _process_plan(
    plan: PlanDef,
    cloud: np.ndarray,
    cell_size: float,
    n_voxel_layers: int,
    output_dir: Path,
) -> dict:
    """
    Generate X-ray image for a horizontal plan section.

    Returns metadata dict for sections.json.
    """
    origin = np.zeros(3)
    u_hat  = np.array([1.0, 0.0, 0.0])   # world X (Easting)
    v_hat  = np.array([0.0, 1.0, 0.0])   # world Y (Northing)
    n_hat  = np.array([0.0, 0.0, 1.0])   # world Z (vertical)

    img, u_min, u_max, v_min, v_max = generate_xray(
        cloud,
        origin, u_hat, v_hat, n_hat,
        cell_size=cell_size,
        w_min=plan.z_bottom,
        w_max=plan.z_top,
        n_voxel_layers=n_voxel_layers,
    )

    png_path = output_dir / f"{plan.name}.png"
    img.save(png_path, optimize=False)

    width_m  = u_max - u_min
    height_m = v_max - v_min
    cx = (u_min + u_max) / 2
    cy = (v_min + v_max) / 2
    cz = plan.z_bottom  # plan sits at its floor elevation

    click.echo(
        f"    {plan.name}: {img.width}×{img.height} px  |  "
        f"{width_m:.3f} × {height_m:.3f} m  |  "
        f"Z {plan.z_bottom:.3f} → {plan.z_top:.3f} m"
    )

    return {
        "type":      "plan",
        "name":      plan.name,
        "fc_name":   _safe_fc_name(plan.name),
        "filepath":  str(png_path.resolve()),
        "center_mm": [cx * 1000, cy * 1000, cz * 1000],
        "xsize_mm":  width_m  * 1000,
        "ysize_mm":  height_m * 1000,
        "alpha_deg": 0.0,
        "cell_size": cell_size,
        "z_bottom":  plan.z_bottom,
        "z_top":     plan.z_top,
        "u_min_m":   u_min,
        "u_max_m":   u_max,
        "v_min_m":   v_min,
        "v_max_m":   v_max,
    }


# ── CLI ──────────────────────────────────────────────────────────────────────

@click.group()
def main():
    """cloud2section — X-ray orthographic sections from LiDAR, for FreeCAD."""


def _process_all(
    proj,
    project_file: Path,
    only: tuple[str, ...],
    cloud: np.ndarray,
) -> None:
    """Run all section projections and write outputs. Called from run and watch loop."""
    filter_names = set(only) if only else None

    def should_process(name: str) -> bool:
        return filter_names is None or name in filter_names

    metadata = {"project": proj.name, "images": []}

    if proj.facades:
        click.echo(f"Facades ({len(proj.facades)}):")
        for sec in proj.facades:
            if not should_process(sec.name):
                continue
            try:
                metadata["images"].append(_process_vertical(
                    name=sec.name, sec_type="facade",
                    points_xy=sec.points, cloud=cloud,
                    cell_size=sec.cell_size or proj.cell_size,
                    slab_depth=sec.slab_depth or proj.slab_depth,
                    n_voxel_layers=sec.n_voxel_layers or proj.n_voxel_layers,
                    output_dir=proj.output_dir,
                ))
            except ValueError as e:
                click.echo(f"    [WARNING] {sec.name}: {e}", err=True)

    if proj.sections:
        click.echo(f"\nSections ({len(proj.sections)}):")
        for sec in proj.sections:
            if not should_process(sec.name):
                continue
            try:
                metadata["images"].append(_process_vertical(
                    name=sec.name, sec_type="section",
                    points_xy=sec.points, cloud=cloud,
                    cell_size=sec.cell_size or proj.cell_size,
                    slab_depth=sec.slab_depth or proj.slab_depth,
                    n_voxel_layers=sec.n_voxel_layers or proj.n_voxel_layers,
                    output_dir=proj.output_dir,
                ))
            except ValueError as e:
                click.echo(f"    [WARNING] {sec.name}: {e}", err=True)

    if proj.plans:
        click.echo(f"\nPlans ({len(proj.plans)}):")
        for plan in proj.plans:
            if not should_process(plan.name):
                continue
            try:
                metadata["images"].append(_process_plan(
                    plan=plan, cloud=cloud,
                    cell_size=plan.cell_size or proj.cell_size,
                    n_voxel_layers=plan.n_voxel_layers or proj.n_voxel_layers,
                    output_dir=proj.output_dir,
                ))
            except ValueError as e:
                click.echo(f"    [WARNING] {plan.name}: {e}", err=True)

    click.echo()
    macro_name   = proj.name.replace(" ", "_")
    meta_path    = proj.output_dir / "sections.json"
    macro_path   = project_file.parent / f"{macro_name}.FCMacro"
    watcher_path = project_file.parent / f"{macro_name}_watch.FCMacro"

    with open(meta_path, "w", encoding="utf-8") as f:
        json.dump(metadata, f, indent=2, ensure_ascii=False)

    generate_macro(meta_path, macro_path)
    generate_watcher_macro(macro_path, watcher_path)

    n = len(metadata["images"])
    click.echo(f"✓  {n} image(s) → {proj.output_dir.name}/")
    click.echo(f"✓  {macro_path.name}  +  {watcher_path.name}")


@main.command("run")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
@click.option(
    "--only", "-o",
    default=None, multiple=True,
    help="Process only sections with these names (repeatable). Default: all.",
)
@click.option(
    "--watch", "-w", is_flag=True, default=False,
    help="Re-run automatically whenever the TOML is saved (Ctrl-C to stop).",
)
def run(project_file: Path, only: tuple[str, ...], watch: bool):
    """
    Process all sections in PROJECT_FILE and generate the FreeCAD macros.

    \b
    Normal workflow:
      1. Edit your project TOML (add facades, sections, plans with XY picks).
      2. Run:  cloud2section run myproject.toml
      3. In FreeCAD, run <Name>_watch.FCMacro once to enable live updates.
      4. Next time you run cloud2section, FreeCAD updates automatically.

    Live workflow (keeps cloud in memory, re-runs on TOML save):
      cloud2section run myproject.toml --watch
    """
    import time

    click.echo(f"\ncloud2section :: {project_file.name}")
    click.echo("─" * 52)

    proj = load_project(project_file)
    proj.output_dir.mkdir(parents=True, exist_ok=True)

    cloud = _load_points(proj.las_file)
    click.echo()
    _process_all(proj, project_file, only, cloud)

    if not watch:
        macro_name = proj.name.replace(" ", "_")
        watcher_name = f"{macro_name}_watch.FCMacro"
        click.echo()
        click.echo("Next steps in FreeCAD:")
        click.echo(f"  1. Run {macro_name}.FCMacro  (loads image planes)")
        click.echo(f"  2. Run {watcher_name} once   (enables live auto-update)")
        click.echo()
        return

    # ── Watch mode ────────────────────────────────────────────────────────────
    click.echo()
    click.echo(f"Watching {project_file.name} — save the TOML to trigger a re-run.")
    click.echo("Ctrl-C to stop.\n")

    last_toml_mtime = project_file.stat().st_mtime
    last_las_path   = proj.las_file

    while True:
        try:
            time.sleep(1)
        except KeyboardInterrupt:
            click.echo("\nStopped.")
            break

        try:
            mtime = project_file.stat().st_mtime
        except OSError:
            continue

        if mtime == last_toml_mtime:
            continue

        last_toml_mtime = mtime
        click.echo(f"\n── TOML changed — re-running ──")

        try:
            proj = load_project(project_file)
        except Exception as e:
            click.echo(f"  [ERROR] {e}", err=True)
            continue

        proj.output_dir.mkdir(parents=True, exist_ok=True)

        if proj.las_file != last_las_path:
            click.echo("  Point cloud changed — reloading...")
            cloud = _load_points(proj.las_file)
            last_las_path = proj.las_file

        click.echo()
        _process_all(proj, project_file, only, cloud)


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
las_file    = {repr(las_file)}
output_dir  = "sections"

# Pixel size in metres. 5 mm is good for detailed facades at 1:50.
# Use 0.010 (10 mm) for large facades or plans to keep file sizes manageable.
cell_size   = 0.005

# Slab depth: how thick a "slice" to project for facades and sections.
# 0.20-0.50 m works well for exterior facades. Increase for interior sections
# where you want to show more depth (e.g. 1.0 m to see both wall faces).
slab_depth  = 0.30

# Number of voxel depth layers. Higher = smoother X-ray gradient but slower.
# 64 is fine for facades; use 128+ for tall plans with large Z ranges.
n_voxel_layers = 64


# ────────────────────────────────────────────────────────────────────────────
# FACADES
# Points picked in CloudCompare (Shift+P). Only X and Y matter.
# Convention: pick left-to-right when standing outside facing the facade.
# ────────────────────────────────────────────────────────────────────────────

[[facades]]
name   = "nord"
# Replace with your actual picks:
points = [[0.0, 0.0], [10.0, 0.0]]
# slab_depth  = 0.20   # override project default for this facade
# cell_size   = 0.005  # override project default for this facade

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
# name   = "schnitt_AA"
# points = [[5.0, 0.0], [5.0, 12.0]]
# slab_depth = 0.10  # thin slice for a crisp cut section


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

    cloud = _load_points(proj.las_file)

    origin, u_hat, v_hat, n_hat, pick_length = define_vertical_plane(
        sec.points[0], sec.points[1]
    )
    from .geometry import project_to_plane
    _, _, w = project_to_plane(cloud, origin, u_hat, v_hat, n_hat)

    slab_depth = sec.slab_depth or proj.slab_depth

    click.echo(f"\nProbe: {sec_type} '{section_name}'")
    click.echo(f"  P1 = ({sec.points[0][0]:.4f}, {sec.points[0][1]:.4f})")
    click.echo(f"  P2 = ({sec.points[1][0]:.4f}, {sec.points[1][1]:.4f})")
    click.echo(f"  u_hat (along facade) : ({u_hat[0]:.3f}, {u_hat[1]:.3f})")
    click.echo(f"  n_hat (depth normal) : ({n_hat[0]:.3f}, {n_hat[1]:.3f})")
    click.echo(f"  slab_depth : ±{slab_depth/2:.3f} m  ({slab_depth:.3f} m total)")

    click.echo(f"  Cloud X : {cloud[:,0].min():.3f} → {cloud[:,0].max():.3f} m")
    click.echo(f"  Cloud Y : {cloud[:,1].min():.3f} → {cloud[:,1].max():.3f} m")
    click.echo(f"  Cloud Z : {cloud[:,2].min():.3f} → {cloud[:,2].max():.3f} m")

    n_in_slab = int(np.sum(np.abs(w) <= slab_depth / 2))
    click.echo(f"  Points in slab : {n_in_slab:,} / {len(w):,}")

    # Histogram of signed w in 0.25 m bins, capped at ±15 m
    click.echo(f"\nSigned distance from plane (w), 0.25 m bins:")
    w_clip = np.clip(w, -15.0, 15.0)
    bins = np.arange(-15.0, 15.25, 0.25)
    counts, edges = np.histogram(w_clip, bins=bins)
    max_count = counts.max() if counts.max() > 0 else 1
    bar_width = 36
    threshold = slab_depth / 2
    for i, count in enumerate(counts):
        if count == 0:
            continue
        lo, hi = edges[i], edges[i + 1]
        bar = "█" * max(1, int(count / max_count * bar_width))
        in_slab = "◄ IN SLAB" if abs((lo + hi) / 2) <= threshold else ""
        click.echo(f"  {lo:+6.2f} → {hi:+6.2f} m  {bar:<38} {in_slab}")

    click.echo()
    click.echo("If all bars are far from 0, the plane normal points the wrong way")
    click.echo("or the picks are not on the facade surface.")
    click.echo("Tip: positive w = on the n_hat side of the plane.")
    click.echo()


@main.command("info")
@click.argument("project_file", type=click.Path(exists=True, path_type=Path))
def info(project_file: Path):
    """Print a summary of the project without processing."""
    proj = load_project(project_file)
    click.echo(f"\nProject : {proj.name}")
    click.echo(f"LAS file: {proj.las_file}")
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
