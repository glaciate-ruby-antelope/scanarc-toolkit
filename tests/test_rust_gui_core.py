"""The Rust GUI's UI-free core (rust-cli/src/{state,session,preview}.rs) against
the Python GUI: loading + saving a project TOML, random edit sequences
(rename, building, reorder, delete, include layout, moves) with their effect on
PNG files, sections.json and the render queue, and the top/side preview.
Skipped when rust-cli isn't built."""

import json
import os
import random
import shutil
import subprocess
import tomllib
from pathlib import Path

import numpy as np
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PyQt6")
from PIL import Image                                                    # noqa: E402
from PyQt6.QtWidgets import QApplication, QMessageBox                    # noqa: E402

from cloud2section import cli, projection                                # noqa: E402
from cloud2section.gui import MainWindow                                 # noqa: E402
from cloud2section.gui_toml import _load_state_from_toml, _write_toml    # noqa: E402
from cloud2section.canvas import preview_light_ink                       # noqa: E402
from test_rust_cli_macro import PROJECTS                                 # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
BIN = ROOT / "rust-cli" / "target" / "release" / "c2s"
pytestmark = pytest.mark.skipif(not BIN.exists(), reason="rust-cli not built")


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _rust_session(toml, ops):
    r = subprocess.run([str(BIN), "_session", str(toml)], input=json.dumps(ops), capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


# ── TOML ────────────────────────────────────────────────────────────────────

EXTRA = '''
[project]
name = "Süd's Haus"
output_dir = "out"
cell_size = 0.0035
slab_depth = 1
padding = 0.25
transparent_background = true
dark_background = false
tile_big_png = true
las_file = "cloud/scan one.e57"
page_template = "<built-in>"
origin_e = 2683000
origin_n = 1247500.1234
origin_elevation = 412.35
north_deg = -12.345
drawn_date = "01/02/2026"

[[facades]]
name = "N"
points = [[1, 2], [3.00005, 4.99995]]
w_back = 3.0
render_mode = "surface"
building = "Haus A"
cloud_point_sizes = { "a b.laz" = 4 }
clouds = ["a b.laz"]
include_layout = true
drawing_number = 250

[[sections]]
name = "A - A"
points = [[1.5, 2.25], [3, 4]]
w_front = 1
w_back = 0
slab_depth = 0.3
cell_size = 0.002
n_voxel_layers = 32
point_size = 3
cut_point_size = 0

[[plans]]
name = "EG"
z_bottom = 0
z_top = 2.5
cell_size = 0.01
n_voxel_layers = 16
point_size = 2
[[plans.regions]]
name = "w"
points = [[0, 0], [1.23456, 2]]
z_bottom = 1
z_top = 2
angle_deg = 33.3
'''


@pytest.mark.parametrize("case", sorted(PROJECTS) + ["extra", "minimal", "init"])
def test_toml_load_and_save(tmp_path, case):
    src = tmp_path / "p.toml"
    if case == "init":
        subprocess.run([str(BIN), "init", "My House", "cloud/scan.e57", "-o", str(src)], check=True, capture_output=True)
    else:
        src.write_text({"extra": EXTRA, "minimal": "[project]\nname = 'x'\ndrawn_date = '01/01/2026'\n"}.get(case)
                       or PROJECTS[case])
    py_out = tmp_path / "py.toml"
    state = _load_state_from_toml(src)
    if not tomllib.loads(src.read_text())["project"].get("drawn_date"):
        state["project"]["drawn_date"] = "01/01/2026"      # both fill in "today"
    _write_toml(state, py_out)
    got, want = _rust_session(src, [])["toml"], py_out.read_text()
    if case in ("extra", "no_pages_georef_only"):
        # same content; only the quoting differs (Python wrote Python literals,
        # and a bare number for a hand-edited project_code = 42)
        got, want = tomllib.loads(got), tomllib.loads(want)
        for t in (got, want):
            t["project"] = {k: str(v) if k == "project_code" else v for k, v in t["project"].items()}
    assert got == want


def test_both_quotes_in_a_name_survive(tmp_path):
    """Python saved this one as a file it could not read back."""
    src = tmp_path / "p.toml"
    src.write_text('[project]\nname = "Süd\'s \\"Haus\\""\n')
    assert tomllib.loads(_rust_session(src, [])["toml"])["project"]["name"] == "Süd's \"Haus\""


@pytest.mark.parametrize("bad", ["", "[project]\nname = 'x'\n[[plans]]\nname = 'EG'\n", "[project\n",
                                 "[project]\nname='x'\n[[facades]]\nname='N'\npoints=[[1]]\n"])
def test_broken_toml_is_refused(tmp_path, bad):
    p = tmp_path / "p.toml"
    p.write_text(bad)
    with pytest.raises(Exception):
        _load_state_from_toml(p)
    assert subprocess.run([str(BIN), "_session", str(p)], input="[]", capture_output=True, text=True).returncode != 0


# ── edit sequences ──────────────────────────────────────────────────────────

NAMES = ["North", "South", "EG", "E G"]
BUILDINGS = ["", "House", "Barn"]


def _make_project(d: Path, rng: random.Random, pages: bool):
    lines = ["[project]", 'name = "P"', 'output_dir = "sections"', 'drawn_date = "01/01/2026"']
    if pages:
        lines.append('page_template = "<built-in>"')
    lines += ["", "[[clouds]]", 'name = "c.laz"', 'path = "c.laz"', ""]
    (d / "c.laz").touch()
    for kind, n in (("facades", rng.randint(0, 3)), ("sections", rng.randint(0, 4)), ("plans", rng.randint(0, 3))):
        for i in range(n):
            name = (rng.choice(["A - A", "B - B", "C - C", "odd"]) if kind == "sections" else rng.choice(NAMES))
            lines += [f"[[{kind}]]", f'name = "{name}"']
            lines += (["z_bottom = 0.0", "z_top = 2.5"] if kind == "plans" else
                      [f"points = [[{i}.25, 0.5], [{i + 4}.75, 1.0]]"])
            if b := rng.choice(BUILDINGS):
                lines.append(f'building = "{b}"')
            if rng.random() < 0.7:
                lines.append("include_layout = true")
            if rng.random() < 0.15:
                lines.append("drawing_number = 777")
            lines.append("")
    (d / "p.toml").write_text("\n".join(lines))


def _window(d: Path):
    w = MainWindow()
    w._toml_path = d / "p.toml"
    w._state = _load_state_from_toml(w._toml_path)
    w._bg_spawn = lambda argv: None
    w._populate_tree()
    w._rebuild_canvas_items()
    return w


def _renders(w, d: Path, rng: random.Random):
    """sections.json + fake PNGs for (most of) the project's identities."""
    out = d / "sections"
    out.mkdir()
    numbers = w._state_numbering()
    images, seen = [], set()
    for (kind, e), uid in zip(w._elements(), w._render_ids()):
        if uid in seen or rng.random() < 0.15:
            continue
        seen.add(uid)
        n = numbers[kind][uid] if numbers and rng.random() < 0.8 else None
        png = out / (f"{n} {uid}.png" if n else f"{uid}.png")
        if png.exists():
            continue
        if rng.random() < 0.92:
            png.write_text(f"pixels of {kind} {uid}")
            if rng.random() < 0.3:
                (out / f"{png.stem}_cadtile_r0_c1.png").write_text("tile")
                (out / f"{png.stem}_cadview.png").write_text("view")
        entry = {"type": kind, "name": uid, "filepath": str(png), "xsize_mm": 12.5}
        entry.update({"z_bottom": 0.0, "z_top": 2.5} if kind == "plan" else {"p1_xy": e["p1"], "p2_xy": e["p2"]})
        images.append(entry)
    rng.shuffle(images)
    meta = {"project": "P", "images": images}
    if rng.random() < 0.6:
        meta["layout"] = {"scale": 1.0, "columns": {f"{i['type']}:{i['name']}": {"x": 1.0, "right": 2.0} for i in images}}
    if rng.random() < 0.9:
        (out / "sections.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))


def _random_ops(state, rng: random.Random):
    count = {k: len(state[k + "s"]) for k in ("facade", "section", "plan")}
    ops = [{"op": "load"}] if rng.random() < 0.8 else []
    for _ in range(rng.randint(1, 6)):
        kinds = [k for k in count if count[k]]
        if not kinds:
            break
        kind = rng.choice(kinds)
        op = rng.choice(["rename", "building", "name_field", "include", "move", "reorder", "delete"])
        o = {"op": op, "kind": kind, "index": rng.randrange(count[kind])}
        if op in ("rename", "name_field"):
            if kind == "section":
                continue                       # auto-named
            o["text"] = rng.choice(NAMES + [""] * (op == "name_field"))
        elif op == "building":
            o["text"] = rng.choice(BUILDINGS + ["  Barn "])
        elif op == "include":
            o["value"] = rng.random() < 0.5
        elif op == "reorder":
            o["to"] = rng.choice([rng.randrange(count[kind] + 1), 1 << 30])
            if o["to"] in (o["index"], o["index"] + 1):
                continue                       # the tree never sends these
        elif op == "delete":
            items = [[k, i] for k in count for i in range(count[k]) if rng.random() < 0.3]
            if not items:
                continue
            o = {"op": "delete", "items": items}
            for k, _i in items:
                count[k] -= 1
        ops.append(o)
    return ops


def _python_op(w, o):
    op, kind, i = o["op"], o.get("kind"), o.get("index")
    if op == "load":
        w._renumber_metadata_only()
        for n in sorted(w._stale_export_names()):
            w._bg_enqueue(n)
        return
    if op == "delete":
        keys = [tuple(x) for x in o["items"]]
        w._selected_tree_keys = lambda: keys
        w._delete_selected_items()
        del w._selected_tree_keys
        return
    if op == "reorder":
        w._on_tree_reordered(kind, i, o["to"])
        return
    if op == "rename":
        w._rename_item(kind, i, o["text"])
        return
    w._select_item(kind, i)
    props = w._props_for(kind)[0]
    if op == "building":
        props.building_edit.setText(o["text"])
    elif op == "name_field":
        props.name_edit.setText(o["text"])
    elif op == "include":
        props.include_layout_cb.setChecked(o["value"])
    elif op == "move":
        spin = props.z_top if kind == "plan" else props.p1_x
        spin.setValue(spin.value() + 1.0)


def _tree_of(d: Path):
    return {str(p.relative_to(d)): p.read_bytes().replace(str(d).encode(), b"@")
            for p in sorted(d.rglob("*")) if p.is_file() and p.suffix != ".toml"}


@pytest.mark.parametrize("seed", range(300))
def test_edit_sequences(app, tmp_path, monkeypatch, seed):
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **k: QMessageBox.StandardButton.Yes)
    rng = random.Random(seed)
    py, rs = tmp_path / "py", tmp_path / "rs"
    py.mkdir()
    _make_project(py, rng, pages=rng.random() < 0.6)
    w = _window(py)
    try:
        _renders(w, py, rng)
        shutil.copytree(py, rs)
        meta = rs / "sections" / "sections.json"
        if meta.exists():
            meta.write_text(meta.read_text().replace(str(py), str(rs)))
        ops = _random_ops(w._state, rng)
        got = _rust_session(rs / "p.toml", ops)
        for o in ops:
            _python_op(w, o)
        assert got["ids"] == w._render_ids(), ops
        assert _tree_of(rs) == _tree_of(py), ops
        assert set(got["stale"]) == w._stale_export_names(), ops
        valid = set(w._element_names())        # names of gone elements are never rendered
        assert set(got["dirty"]) & valid == w._bg_dirty & valid, ops
    finally:
        w._bg_shutdown()
        w._dirty = False
        w.close()


# ── preview ─────────────────────────────────────────────────────────────────

def _preview_both(tmp_path, paths):
    r = subprocess.run([str(BIN), "_preview", str(tmp_path), *map(str, paths)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    b = json.loads(r.stdout)
    reader = cli.CloudUnitReader(quiet=True)
    top, tb, side, sb = projection.render_top_and_side_streaming(
        reader.load_xyz, cli._stream_units(paths), cell_size=0.02, n_voxel_layers=64)
    assert b["top"] == [float(x) for x in tb] and b["side"] == [float(x) for x in sb]
    for name, want in (("top", top), ("side", side)):
        with Image.open(tmp_path / f"{name}.png") as im:
            want = preview_light_ink(want)
            assert im.mode == want.mode == "LA"
            assert np.array_equal(np.asarray(im), np.asarray(want)), name


def _real(*names):
    paths = [ROOT / "TestProject" / n for n in names]
    if not all(p.exists() for p in paths):
        pytest.skip("TestProject not present")
    return paths


@pytest.mark.parametrize("names", [["Roof - Photogrammetry.laz"], ["Scan data to keep.e57"],
                                   ["Residual reflection and through glass.e57", "Scan data to keep.e57"]])
def test_preview(tmp_path, names):
    _preview_both(tmp_path, _real(*names))


def test_preview_chunked_e57(tmp_path, monkeypatch):
    """A scan split into several units (the huge-merged-scan case)."""
    monkeypatch.setenv("C2S_STREAM_CHUNK_PTS", "300000")
    monkeypatch.setattr(cli, "_STREAM_E57_CHUNK_PTS", 300_000)
    d = list(cli.CloudUnitReader.__init__.__defaults__)
    monkeypatch.setattr(cli.CloudUnitReader.__init__, "__defaults__", (300_000, *d[1:]))
    _preview_both(tmp_path, _real("Scan data to keep.e57"))
