"""CLI helpers: slab bounds, subset selection, --only merge."""

import json

import numpy as np
import pytest

from cloud2section.cli import _INF_DEPTH, _merge_images, _select_subset, _vertical_bounds
from cloud2section.project import Project, SectionDef


def _proj(**over):
    base = dict(
        name="t", clouds=[], output_dir=None, cell_size=0.005,
        slab_depth=0.30, n_voxel_layers=64,
        facades=over.pop("facades", []), sections=over.pop("sections", []),
        plans=[],
    )
    base.update(over)
    return Project(**base)


def _sec(**kw):
    return SectionDef(name="s", points=[[0, 0], [1, 0]], **kw)


class TestVerticalBounds:
    def test_facade_defaults(self):
        w_min, w_max = _vertical_bounds(_sec(), _proj(), "facade")
        assert w_max == 1.0                 # 1 m cap toward camera
        assert w_min == -_INF_DEPTH         # full depth behind

    def test_section_defaults(self):
        w_min, w_max = _vertical_bounds(_sec(), _proj(), "section")
        assert (w_min, w_max) == (0.0, 2.0)  # 2 m in front, nothing behind

    def test_explicit_values_override(self):
        w_min, w_max = _vertical_bounds(
            _sec(w_front=0.5, w_back=3.0), _proj(), "section")
        assert (w_min, w_max) == (-3.0, 0.5)

    def test_legacy_slab_depth_maps_to_back(self):
        w_min, w_max = _vertical_bounds(_sec(slab_depth=2.5), _proj(), "facade")
        assert (w_min, w_max) == (-2.5, 1.0)

    def test_explicit_w_back_beats_legacy(self):
        w_min, _ = _vertical_bounds(
            _sec(slab_depth=2.5, w_back=4.0), _proj(), "section")
        assert w_min == -4.0


class TestSelectSubset:
    def setup_method(self):
        self.points = np.arange(12, dtype=float).reshape(4, 3)
        self.colors = np.arange(12, dtype=np.uint8).reshape(4, 3)
        self.source = np.array([0, 0, 1, 1], dtype=np.uint8)
        self.idx = {"a": 0, "b": 1}

    def test_none_returns_arrays_uncopied(self):
        pts, col = _select_subset(self.points, self.colors, self.source, self.idx, None)
        assert pts is self.points and col is self.colors

    def test_subset_masks_by_source(self):
        pts, col = _select_subset(self.points, self.colors, self.source, self.idx, ["b"])
        assert np.array_equal(pts, self.points[2:])
        assert np.array_equal(col, self.colors[2:])

    def test_no_colors(self):
        _, col = _select_subset(self.points, None, self.source, self.idx, ["a"])
        assert col is None


class TestMergeImages:
    def test_only_merge_keeps_previous_placement(self, tmp_path):
        proj = _proj(
            facades=[_sec(), SectionDef(name="f2", points=[[0, 0], [1, 0]])],
        )
        meta = tmp_path / "sections.json"
        meta.write_text(json.dumps({"images": [
            {"type": "facade", "name": "s",  "v": "old"},
            {"type": "facade", "name": "f2", "v": "old"},
        ]}))
        fresh = [{"type": "facade", "name": "f2", "v": "new"}]
        merged = _merge_images(fresh, meta, proj)
        assert [(m["name"], m["v"]) for m in merged] == [("s", "old"), ("f2", "new")]

    def test_images_dropped_from_toml_are_dropped(self, tmp_path):
        proj = _proj(facades=[_sec()])
        meta = tmp_path / "sections.json"
        meta.write_text(json.dumps({"images": [
            {"type": "facade", "name": "s",       "v": "old"},
            {"type": "facade", "name": "deleted", "v": "old"},
        ]}))
        merged = _merge_images([], meta, proj)
        assert [m["name"] for m in merged] == ["s"]

    def test_missing_previous_json(self, tmp_path):
        proj = _proj(facades=[_sec()])
        fresh = [{"type": "facade", "name": "s", "v": "new"}]
        merged = _merge_images(fresh, tmp_path / "none.json", proj)
        assert merged == fresh
