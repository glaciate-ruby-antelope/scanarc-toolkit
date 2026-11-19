"""Stage 2 oracle test: the Rust CLI's `layout.rs` (`c2s dump-layout`,
`c2s tile-geometry`) must reproduce `cloud2section.layout` exactly -- the
sheet layout incl. sticky anchors, bit-for-bit floats, and the CAD tile
grid. Skipped when rust-cli isn't built (see test_rust_cli_project.py)."""

import json
import math
import random
import subprocess
from dataclasses import asdict
from pathlib import Path

import pytest

from cloud2section import layout as L

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")

from test_rust_cli_project import _strict_equal  # noqa: E402


def _py_layout(meta):
    lay = L.compute_layout(meta)
    d = asdict(lay)
    for e in d["elements"]:
        for k in ("p1_xy_mm", "p2_xy_mm"):
            if e[k] is not None:
                e[k] = list(e[k])
        if e["section_line"] is not None:
            e["section_line"]["color"] = list(e["section_line"]["color"])
    if d["z0_line"] is not None:
        d["z0_line"]["color"] = list(d["z0_line"]["color"])
    return json.loads(json.dumps(d))   # same JSON round trip as the Rust side


def _rs_layout(path):
    out = subprocess.run([str(BIN), "dump-layout", str(path)], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _check(tmp_path, meta):
    p = tmp_path / "sections.json"
    p.write_text(json.dumps(meta))
    _strict_equal(_py_layout(meta), _rs_layout(p))


def _rand_meta(seed):
    r = random.Random(seed)
    images = []
    kinds = r.choices(["plan", "facade", "section"], k=r.randint(0, 9))
    for i, k in enumerate(kinds):
        name = r.choice(["EG", "1. OG", "Nord", "A - A", "B - B", "Süd fassade", "x"]) + (str(i) if r.random() < 0.7 else "")
        num = (lambda a, b: round(r.uniform(a, b), r.choice([0, 3, 6]))) if r.random() < 0.8 else (lambda a, b: r.randint(int(a), int(b)))
        img = {"name": name, "type": k, "filepath": f"sections/{i} {name}.png",
               "center_mm": [num(-40000, 40000), num(-40000, 40000), num(0, 9000)],
               "xsize_mm": num(500, 60000), "ysize_mm": num(500, 30000)}
        if k != "plan":
            p1 = [round(r.uniform(-40, 40), 4), round(r.uniform(-40, 40), 4)]
            p2 = p1 if r.random() < 0.05 else [round(r.uniform(-40, 40), 4), round(r.uniform(-40, 40), 4)]
            u0 = r.uniform(-5, 1)
            img.update(p1_xy=p1, p2_xy=p2, u_min_m=u0, u_max_m=u0 + r.uniform(1, 50),
                       v_min_m=r.uniform(-3, 1), v_max_m=r.uniform(2, 15))
        images.append(img)
    meta = {"project": r.choice(["", "  ", "My House", None]), "images": images}
    if meta["project"] is None:
        del meta["project"]
    if r.random() < 0.5 and images:
        first = _py_layout({"images": images[: max(1, len(images) // 2)], "project": "x"})["anchors"]
        if r.random() < 0.3:
            first["columns"] = {**first.get("columns", {}), "facade:Deleted": {"x": 123.5, "right": 9999.25}}
        if r.random() < 0.2:
            first["scale"] = True        # bool counts as a number in Python
        if r.random() < 0.2:
            first["plan_datums"] = [1, 2, 3]   # malformed -> recomputed
        meta["layout"] = first
    return meta


@pytest.mark.parametrize("seed", range(150))
def test_random_layouts(tmp_path, seed):
    _check(tmp_path, _rand_meta(seed))


def test_real_sections_json(tmp_path):
    """The shape `cloud2section run` actually writes (all three kinds)."""
    meta = {"project": "E2E", "images": [
        {"name": "EG", "type": "plan", "filepath": "sections/100 EG.png",
         "center_mm": [121000.0, -23856.25, 0.0], "xsize_mm": 11685.0, "ysize_mm": 13290.0,
         "u_min_m": 115.15, "u_max_m": 126.835, "v_min_m": -30.5, "v_max_m": -17.21},
        {"name": "Roof Nord", "type": "facade", "filepath": "sections/200 Roof Nord.png",
         "center_mm": [1500.0, -1000.0, 3803.5], "xsize_mm": 19319.4, "ysize_mm": 7607.0,
         "p1_xy": [-6.0, -1.0], "p2_xy": [10.0, -1.0], "u_min_m": -7.1, "u_max_m": 12.2194,
         "v_min_m": 4.1, "v_max_m": 11.707},
        {"name": "A - A", "type": "section", "filepath": "sections/300 A - A.png",
         "center_mm": [121500.0, -24000.0, 5650.0], "xsize_mm": 12071.0, "ysize_mm": 3302.0,
         "p1_xy": [118.0, -24.0], "p2_xy": [125.0, -24.0], "u_min_m": -2.5, "u_max_m": 9.571,
         "v_min_m": 4.0, "v_max_m": 7.302},
    ]}
    _check(tmp_path, meta)
    lay = _py_layout(meta)
    meta["layout"] = lay["anchors"]
    meta["images"][1]["ysize_mm"] = 9000.0          # re-render grew: anchors must hold
    _check(tmp_path, meta)


# ── CAD tile grid ─────────────────────────────────────────────────────────

class _FakeImg:
    def __init__(self, size, mode):
        self.size, self.mode = size, mode
        self.text = {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def crop(self, box):
        return _FakeImg((box[2] - box[0], box[3] - box[1]), self.mode)

    def save(self, *a, **k):
        pass

    def resize(self, size, *a, **k):
        return _FakeImg(size, self.mode)


def _py_tiles(monkeypatch, tmp_path, image, w, h, mode, tile):
    src = tmp_path / "render.png"
    src.write_bytes(b"x")
    monkeypatch.setattr(L.Image, "open", lambda *a, **k: _FakeImg((w, h), mode))
    monkeypatch.setattr(L, "_downsample", lambda im, size: _FakeImg(size, im.mode))
    img = L.ImagePlacement(filepath=str(src), **image)
    warnings = []
    tiles = L.compute_image_tiles(img, warnings, tile=tile)
    return tiles, warnings


@pytest.mark.parametrize("seed", range(120))
def test_tile_geometry(monkeypatch, tmp_path, seed):
    r = random.Random(seed)
    mode = r.choice(["L", "LA", "RGB", "RGBA"])
    w, h = r.choice([(500, 400), (9000, 3000), (12000, 9000), (30000, 2500), (8001, 8000), (4000, 30000)])
    image = {"name": "NordImage", "label": "Nord Image", "cx": r.uniform(-60000, 60000),
             "cy": r.uniform(-60000, 60000), "cz": -100.0,
             "xsize": r.choice([w * 5.0, w * 2.0, 4999.0, w * r.uniform(1, 10)]),
             "ysize": r.choice([h * 5.0, h * 2.0, 5000.0, h * r.uniform(1, 10)])}
    tile = r.random() < 0.75
    tiles, warnings = _py_tiles(monkeypatch, tmp_path, image, w, h, mode, tile)
    q = json.dumps({"image": image, "w": w, "h": h, "mode": mode, "tile": tile})
    rs = json.loads(subprocess.run([str(BIN), "tile-geometry"], input=q, capture_output=True, text=True).stdout)
    if rs["mode"] == "downsample":
        assert len(tiles) == 1 and [tiles[0].px_w, tiles[0].px_h] == rs["new_size"]
        assert tiles[0].filepath.endswith("_cadview.png")
        return
    got = [{k: t[k] for k in ("name", "label", "cx", "cy", "cz", "xsize", "ysize", "px_w", "px_h")} for t in rs["tiles"]]
    want = [{k: getattr(t, k) for k in ("name", "label", "cx", "cy", "cz", "xsize", "ysize", "px_w", "px_h")} for t in tiles]
    _strict_equal(want, got)
    assert warnings == rs["warnings"]
    for t, rt in zip(tiles, rs["tiles"]):
        if rt["crop"] is not None:
            assert Path(t.filepath).name == "render" + rt["file_suffix"]
