"""Stage 2 oracle test: CAD tile crops + the `_cadview` downsample in Rust
(`rust-cli/src/cadimage.rs`) against `layout.compute_image_tiles`. Bar:
identical decoded pixels + PIL mode (+ the `c2s-cadview` stamp), not PNG
bytes -- zlib encoders differ (follows the user's 2026-11-20 "same
content" decisions). Skipped when rust-cli isn't built."""

import json
import os
import shutil
import subprocess
from dataclasses import asdict
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from cloud2section import layout as L

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")


@pytest.mark.parametrize("mode", ["L", "LA", "RGB", "RGBA"])
def test_resize_matches_pillow(tmp_path, mode):
    rng = np.random.default_rng(len(mode))
    ch = len(mode)
    for trial in range(8):
        w, h = int(rng.integers(1, 260)), int(rng.integers(1, 260))
        arr = rng.integers(0, 256, (h, w, ch), dtype=np.uint8)
        if trial % 3 == 0:
            arr = (arr // 64 * 64).astype(np.uint8)          # few levels, like an X-ray
        if mode in ("LA", "RGBA") and trial % 2:
            arr[..., -1] = rng.choice([0, 7, 128, 255], (h, w))
        im = Image.fromarray(arr[..., 0] if ch == 1 else arr, mode)
        im.save(tmp_path / "in.png")
        nw, nh = max(1, int(w * rng.uniform(0.03, 1.3))), max(1, int(h * rng.uniform(0.03, 1.3)))
        for flt in ("box", "lanczos", "downsample"):
            want = (L._downsample(im, (nw, nh)) if flt == "downsample" else
                    im.resize((nw, nh), {"box": Image.Resampling.BOX, "lanczos": Image.Resampling.LANCZOS}[flt]))
            subprocess.run([str(BIN), "_resize", str(tmp_path / "in.png"), str(tmp_path / "out.png"),
                            str(nw), str(nh), flt], check=True)
            with Image.open(tmp_path / "out.png") as got:
                assert got.mode == want.mode
                assert np.array_equal(np.asarray(got), np.asarray(want)), (w, h, nw, nh, flt)


def _big(path, mode, w, h, seed):
    """An over-CAD-budget render: smooth structure (cheap to compress) plus
    sparse noise and transparent holes, so every filter path is exercised."""
    rng = np.random.default_rng(seed)
    yy, xx = np.mgrid[0:h, 0:w]
    base = ((xx // 37 + yy // 53) % 7 * 36).astype(np.uint8)
    chans = [base, ((xx * 3 + yy) % 251).astype(np.uint8), ((yy // 9) % 200).astype(np.uint8)]
    arr = np.stack(chans[:len(mode.rstrip("A"))], -1)
    if mode.endswith("A"):
        alpha = np.where((xx // 400 + yy // 300) % 4 == 0, 0, 255).astype(np.uint8)
        alpha[::97, ::89] = 77
        arr = np.concatenate([arr, alpha[..., None]], -1)
    idx = rng.integers(0, h * w, 20000)
    arr.reshape(-1, arr.shape[-1])[idx] = rng.integers(0, 256, (len(idx), arr.shape[-1]))
    Image.fromarray(arr[..., 0] if arr.shape[-1] == 1 else arr, mode).save(path, compress_level=1)
    return path


BIG = {  # mode, px w, h, mm xsize, ysize, centre
    "rgb_facade": ("RGB", 5200, 5000, 26000.0, 25000.0, (3100.0, 12345.6)),
    "la_plan": ("LA", 7200, 7100, 36000.0, 35500.0, (-1234.5, 777.0)),   # > 96 MiB at 2 B/px
    "rgba_small_extent": ("RGBA", 5100, 5000, 4000.0, 4500.0, (0.0, 0.0)),
}


@pytest.fixture(scope="module")
def big_pngs(tmp_path_factory):
    d = tmp_path_factory.mktemp("big")
    return {k: _big(d / f"{k}.png", v[0], v[1], v[2], i) for i, (k, v) in enumerate(BIG.items())}


def _placement(case, path):
    _m, _w, _h, xs, ys, (cx, cy) = BIG[case]
    return L.ImagePlacement(name="EGImage", label="EG Image", filepath=str(path),
                            cx=cx, cy=cy, cz=-100.0, xsize=xs, ysize=ys)


def _sidecars(d):
    return sorted(p.name for p in d.iterdir() if "_cad" in p.name)


@pytest.mark.parametrize("case", sorted(BIG))
@pytest.mark.parametrize("tile", [True, False])
def test_compute_image_tiles(tmp_path, big_pngs, case, tile):
    out = {}
    for side in ("py", "rs"):
        d = tmp_path / side
        d.mkdir()
        src = d / "203 EG.png"
        shutil.copy2(big_pngs[case], src)
        # stale sidecars from an earlier grid / the other mode must be swept
        (d / "203 EG_cadtile_r99_c99.png").write_bytes(b"old")
        (d / "203 EG_cadview.png").write_bytes(b"old")
        (d / "203 EGx_cadtile_r1_c1.png").write_bytes(b"other image, keep")
        img = _placement(case, src)
        if side == "py":
            warnings = []
            tiles = [asdict(t) for t in L.compute_image_tiles(img, warnings, tile=tile)]
        else:
            r = subprocess.run([str(BIN), "_cad-tiles"], input=json.dumps({"img": asdict(img), "tile": tile}),
                               capture_output=True, text=True)
            assert r.returncode == 0, r.stderr
            res = json.loads(r.stdout)
            tiles, warnings = res["tiles"], res["warnings"]
        for t in tiles:
            t["filepath"] = os.path.relpath(t["filepath"], d)
        out[side] = (tiles, warnings, _sidecars(d), d)
    (pt, pw, ps, pd), (rt, rw, rs, rd) = out["py"], out["rs"]
    assert rw == pw
    assert ps == rs
    assert [{k: v for k, v in t.items()} for t in rt] == pt
    assert (pd / "203 EGx_cadtile_r1_c1.png").read_bytes() == b"other image, keep"
    for name in ps:
        if (pd / name).read_bytes() == (rd / name).read_bytes():
            continue
        with Image.open(pd / name) as a, Image.open(rd / name) as b:
            assert a.mode == b.mode, name
            assert np.array_equal(np.asarray(a), np.asarray(b)), name
            assert a.text == b.text


def test_cadview_cache_and_method_stamp(tmp_path, big_pngs):
    """A fresh, correctly stamped sidecar is reused; a wrong stamp forces a
    rewrite -- same rule both sides."""
    d = tmp_path / "rs"
    d.mkdir()
    src = d / "a.png"
    shutil.copy2(big_pngs["la_plan"], src)
    q = json.dumps({"img": asdict(_placement("la_plan", src)), "tile": False})
    subprocess.run([str(BIN), "_cad-tiles"], input=q, text=True, check=True, capture_output=True)
    side = d / "a_cadview.png"
    with Image.open(side) as im:
        assert im.text.get("c2s-cadview") == L._CADVIEW_METHOD
        assert L._cadview_method(side) == L._CADVIEW_METHOD
    m0 = side.stat().st_mtime_ns
    subprocess.run([str(BIN), "_cad-tiles"], input=q, text=True, check=True, capture_output=True)
    assert side.stat().st_mtime_ns == m0                         # cached
    Image.new("L", (3, 3)).save(side)                            # unstamped, newer
    subprocess.run([str(BIN), "_cad-tiles"], input=q, text=True, check=True, capture_output=True)
    assert L._cadview_method(side) == L._CADVIEW_METHOD          # regenerated
