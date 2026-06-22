"""
Load and validate project TOML files.

TOML schema
-----------

[project]
name        = "MyHouse"
las_file    = "cloud.laz"         # relative to this TOML file
output_dir  = "output"            # relative to this TOML file (default: "output")
cell_size   = 0.005               # metres per pixel, default 5 mm
slab_depth  = 0.30                # metres, default 30 cm (facades/sections only)
n_voxel_layers = 64               # accumulation depth resolution

[[facades]]
name   = "nord"
points = [[0.0, 0.0], [10.0, 0.0]]   # 2 XY picks from CloudCompare
slab_depth  = 0.20                    # optional: override project default
cell_size   = 0.005                   # optional: override project default

[[sections]]
name   = "schnitt_A"
points = [[5.0, 0.0], [5.0, 12.0]]

[[plans]]
name     = "EG"
z_bottom = -0.10
z_top    =  1.20
cell_size = 0.010   # optional: coarser resolution for large plans
"""

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Optional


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
    # Facade defaults: w_front=1.0m, w_back=∞  (camera-side cap + full depth behind)
    # Section defaults: w_front=2.0m, w_back=0.0m  (2 m slab in front of the cut)
    w_front:     Optional[float] = None   # metres in front of plane (toward camera)
    w_back:      Optional[float] = None   # metres behind plane (into building/wall)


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


@dataclass
class Project:
    name:           str
    las_file:       Path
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
        )

    cloud_path = (base / proj["las_file"]).resolve()
    if cloud_path.suffix.lower() not in {".las", ".laz", ".e57"}:
        raise ValueError(
            f"Unsupported point cloud format '{cloud_path.suffix}'. "
            "Use .laz, .las, or .e57."
        )

    return Project(
        name=proj["name"],
        las_file=cloud_path,
        output_dir=(base / proj.get("output_dir", "output")).resolve(),
        cell_size=float(proj.get("cell_size", 0.005)),
        slab_depth=float(proj.get("slab_depth", 0.30)),
        n_voxel_layers=int(proj.get("n_voxel_layers", 64)),
        facades=[parse_section(s) for s in data.get("facades", [])],
        sections=[parse_section(s) for s in data.get("sections", [])],
        plans=[parse_plan(p) for p in data.get("plans", [])],
        render_mode=proj.get("render_mode", "xray"),
        point_size=int(proj.get("point_size", 1)),
        padding=float(proj.get("padding", 0.5)),
    )
