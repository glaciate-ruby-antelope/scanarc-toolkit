#!/usr/bin/env python3
"""Reference exports over the real TestProject scans.

  tools/reference.py make python|rust     render + export everything into
                                          reference/<engine>/<project>/
  tools/reference.py compare A B          e.g. `compare python rust`

`reference/` is not committed (large). Compared: PNG pixels, sections.json,
macro and SVG text (folder names normalised), DXF and IFC content as read back.
The big house scan runs under a memory cap so it can't take the machine down;
`make --no-house` skips it.
"""
import hashlib
import json
import platform
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
REF = ROOT / "reference"
TP = ROOT / "TestProject"
C2S = ROOT / "rust-cli" / "target" / "release" / "c2s"
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]

PAGES = '''page_template = "<built-in>"
project_code = "T-01"
project_title = "Testhaus Zürich"
project_street = "Dorfstrasse 1"
project_town = "8000 Zürich"
owner_name = "Muster AG"
drawn_by = "LC"
drawn_date = "23.11.2026"
'''

PROJECTS = {
    # photogrammetry roof: surface + X-ray, regions, cut line, A3 pages, tiles
    "roof": f'''[project]
name = "Roof Reference"
output_dir = "sections"
cell_size = 0.01
tile_big_png = true
transparent_background = true
{PAGES}
[[clouds]]
name = "roof"
path = "{TP}/Roof - Photogrammetry.laz"

[[facades]]
name = "Nord"
render_mode = "surface"
points = [[10.0, 14.0], [-10.4, 14.0]]
include_layout = true
building = "Haus"
cloud_point_sizes = {{ roof = 4 }}

[[sections]]
name = "A - A"
points = [[0.0, -9.4], [0.0, 13.9]]
w_front = 3.0
w_back = 0.5
cut_point_size = 3
include_layout = true

[[sections]]
name = "B - B"
points = [[-10.4, 2.0], [9.9, 3.5]]
include_layout = true
render_mode = "surface"

[[plans]]
name = "Dach"
z_bottom = 4.8
z_top = 11.0
render_mode = "surface"
include_layout = true

[[plans]]
name = "EG"
z_bottom = 5.0
z_top = 7.0
include_layout = true

[[plans.regions]]
name = "wing"
points = [[-4.0, -4.0], [4.0, 6.0]]
z_bottom = 7.0
z_top = 9.5
angle_deg = 20.0
''',
    # posed E57 scan: opaque paper, georeference annotations, A1 at 1:50
    "scan": f'''[project]
name = "Scan Reference"
output_dir = "sections"
cell_size = 0.005
paper_size = "A1"
scale = "1:50"
origin_e = 2683000.0
origin_n = 1247500.0
origin_elevation = 412.35
north_deg = 12.5
{PAGES}
[[clouds]]
name = "scan"
path = "{TP}/Scan data to keep.e57"

[[facades]]
name = "Süd"
render_mode = "surface"
points = [[110.5, -52.6], [118.9, -51.0]]
include_layout = true

[[sections]]
name = "A - A"
points = [[110.5, -50.0], [118.9, -49.0]]
include_layout = true

[[plans]]
name = "1. OG"
z_bottom = -10.0
z_top = 50.0
include_layout = true
''',
    # 222M-point LiDAR house + roof: the real thing
    "house": f'''[project]
name = "House Reference"
output_dir = "sections"
cell_size = 0.005
tile_big_png = true
transparent_background = true
{PAGES}
[[clouds]]
name = "house"
path = "{TP}/House - Lidar.laz"

[[sections]]
name = "A - A"
points = [[-1.0, -7.2], [-1.0, 19.3]]
include_layout = true

[[plans]]
name = "EG"
z_bottom = 0.9
z_top = 1.3
include_layout = true
''',
}
COMMANDS = [["run"], ["export", "macro"], ["export", "dxf"], ["export", "ifc"], ["export", "images"]]


def _sha(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(1 << 20):
            h.update(b)
    return h.hexdigest()


def make(engine: str, house: bool) -> int:
    cmd = {"python": [sys.executable, "-m", "cloud2section"], "rust": [str(C2S)]}[engine]
    base = REF / engine
    if base.exists():
        print(f"{base} already exists -- move or delete it first")
        return 1
    log = {}
    for name, toml in PROJECTS.items():
        if name == "house" and not house:
            continue
        d = base / name
        d.mkdir(parents=True)
        (d / "p.toml").write_text(toml, encoding="utf-8")
        for sub in COMMANDS:
            full = cmd + sub + ["p.toml"]
            if name == "house":
                full = ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=20G",
                        "-p", "MemorySwapMax=0", *full]
            r = subprocess.run(full, cwd=d, capture_output=True, text=True,
                               env={**__import__("os").environ, "PYTHONPATH": str(ROOT)})
            print(engine, name, " ".join(sub), "->", r.returncode)
            log[f"{name}: {' '.join(sub)}"] = r.stdout + r.stderr
            if r.returncode:
                print(r.stdout[-1500:], r.stderr[-1500:])
                return 1
    git = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    manifest = {"engine": engine, "git": git, "cpu": platform.processor() or platform.machine(),
                "files": {str(p.relative_to(base)): _sha(p) for p in sorted(base.rglob("*")) if p.is_file()},
                "output": log}
    (base / "manifest.json").write_text(json.dumps(manifest, indent=1, ensure_ascii=False), encoding="utf-8")
    print(f"{len(manifest['files'])} files in {base}")
    return 0


def compare(a: str, b: str) -> int:
    import numpy as np
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    from test_rust_cli_commands import _tree as svg
    from test_rust_cli_dxf import _content as dxf
    from test_rust_cli_ifc import _content as ifc, _findings
    A, B = REF / a, REF / b
    for m, base in ((a, A), (b, B)):
        files = json.loads((base / "manifest.json").read_text(encoding="utf-8"))["files"]
        bad = [f for f, h in files.items() if not (base / f).is_file() or _sha(base / f) != h]
        if bad:
            print(f"{m}: changed since it was made: {bad}")
            return 1
    fa, fb = ({p.relative_to(x) for p in x.rglob("*") if p.is_file()} - {Path("manifest.json")} for x in (A, B))
    diffs = [f"only in {a}: {x}" for x in sorted(fa - fb)] + [f"only in {b}: {x}" for x in sorted(fb - fa)]
    for rel in sorted(fa & fb):
        x, y = A / rel, B / rel
        if rel.suffix == ".png":
            with Image.open(x) as p, Image.open(y) as q:
                same = p.mode == q.mode and p.size == q.size and np.array_equal(np.asarray(p), np.asarray(q))
        elif rel.suffix == ".dxf":
            same = dxf(x) == dxf(y)
        elif rel.suffix == ".ifc":
            same = ifc(x) == ifc(y) and not _findings(y)
        elif rel.suffix == ".svg":
            same = svg(x) == svg(y)      # same parsed content (the agreed bar)
        else:
            same = (x.read_text(encoding="utf-8").replace(str(A), "@")
                    == y.read_text(encoding="utf-8").replace(str(B), "@"))
        if not same:
            diffs.append(f"differs: {rel}")
    print("\n".join(diffs) or f"identical: {len(fa & fb)} files")
    return 1 if diffs else 0


if __name__ == "__main__":
    av = sys.argv[1:]
    if av[:1] == ["make"] and len(av) >= 2:
        sys.exit(make(av[1], "--no-house" not in av))
    if av[:1] == ["compare"] and len(av) == 3:
        sys.exit(compare(av[1], av[2]))
    print(__doc__)
    sys.exit(2)
