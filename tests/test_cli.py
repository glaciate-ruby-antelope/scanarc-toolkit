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
        # 2 m in the direction of the cut (-w, the triangle side), nothing
        # behind the viewer (+w).
        w_min, w_max = _vertical_bounds(_sec(), _proj(), "section")
        assert (w_min, w_max) == (-2.0, 0.0)

    def test_explicit_values_override(self):
        w_min, w_max = _vertical_bounds(
            _sec(w_front=0.5, w_back=3.0), _proj(), "section")
        assert (w_min, w_max) == (-0.5, 3.0)

    def test_legacy_slab_depth_maps_to_back(self):
        w_min, w_max = _vertical_bounds(_sec(slab_depth=2.5), _proj(), "facade")
        assert (w_min, w_max) == (-2.5, 1.0)

    def test_explicit_w_back_beats_legacy(self):
        w_min, w_max = _vertical_bounds(
            _sec(slab_depth=2.5, w_back=4.0), _proj(), "section")
        assert w_max == 4.0


class TestCutPointSizeZeroDisablesOverlay:
    """cut_point_size=0 must skip the cut-line overlay, not fall back to the
    default of 3 -- 0 is a real, explicit "disabled" value, not "unset"."""

    def _cloud(self, tmp_path):
        import cloud2section.cli as cli_mod
        rng = np.random.default_rng(0)
        cloud = rng.uniform(-1, 1, size=(200, 3)).astype(np.float64)
        cloud[:, 0] = 0.0  # all points on the section plane (x=0)
        called = {"n": 0}
        orig = cli_mod.overlay_section_cut

        def spy(*a, **k):
            called["n"] += 1
            return orig(*a, **k)

        return cli_mod, cloud, called, spy

    def test_zero_skips_overlay(self, tmp_path, monkeypatch):
        cli_mod, cloud, called, spy = self._cloud(tmp_path)
        monkeypatch.setattr(cli_mod, "overlay_section_cut", spy)
        cli_mod._process_vertical(
            name="s", sec_type="section", points_xy=[[0, -1], [0, 1]],
            cloud=cloud, colors=None, cell_size=0.05, w_min=-2.0, w_max=0.0,
            n_voxel_layers=8, render_mode="xray", point_size=1,
            output_dir=tmp_path, apply_cut_overlay=True, cut_point_size=0,
        )
        assert called["n"] == 0

    def test_nonzero_calls_overlay(self, tmp_path, monkeypatch):
        cli_mod, cloud, called, spy = self._cloud(tmp_path)
        monkeypatch.setattr(cli_mod, "overlay_section_cut", spy)
        cli_mod._process_vertical(
            name="s", sec_type="section", points_xy=[[0, -1], [0, 1]],
            cloud=cloud, colors=None, cell_size=0.05, w_min=-2.0, w_max=0.0,
            n_voxel_layers=8, render_mode="xray", point_size=1,
            output_dir=tmp_path, apply_cut_overlay=True, cut_point_size=3,
        )
        assert called["n"] == 1


class TestCloudPointSizeMetadata:
    """cloud_point_sizes/name_to_idx threading from _process_vertical down to
    generate_surface, and back up as cloud_point_sizes_auto metadata."""

    def _cloud(self):
        rng = np.random.default_rng(3)
        a = rng.uniform(-1, 1, size=(300, 3)).astype(np.float64)
        a[:, 0] = 0.0   # on the section plane
        b = a.copy()
        b[:, 2] += 0.5  # offset in z so "b" is a distinct, identifiable group
        cloud = np.vstack([a, b])
        colors = np.full((len(cloud), 3), 150, dtype=np.uint8)
        source = np.concatenate(
            [np.zeros(len(a), dtype=np.uint8), np.ones(len(b), dtype=np.uint8)]
        )
        return cloud, colors, source

    def test_reports_auto_sizes_for_every_cloud(self, tmp_path):
        import cloud2section.cli as cli_mod
        cloud, colors, source = self._cloud()
        meta = cli_mod._process_vertical(
            name="s", sec_type="facade", points_xy=[[0, -1], [0, 1]],
            cloud=cloud, colors=colors, source=source,
            cell_size=0.05, w_min=-1.0, w_max=1.0,
            n_voxel_layers=8, render_mode="surface", point_size=1,
            output_dir=tmp_path,
            cloud_point_sizes={"b": 5}, name_to_idx={"a": 0, "b": 1},
        )
        assert set(meta["cloud_point_sizes_auto"]) == {"a", "b"}
        assert all(isinstance(v, int) for v in meta["cloud_point_sizes_auto"].values())

    def test_no_metadata_key_without_name_to_idx(self, tmp_path):
        """Direct callers that don't pass name_to_idx (e.g. no cloud selection
        concept in play) simply don't get the key -- no crash."""
        import cloud2section.cli as cli_mod
        cloud, colors, source = self._cloud()
        meta = cli_mod._process_vertical(
            name="s", sec_type="facade", points_xy=[[0, -1], [0, 1]],
            cloud=cloud, colors=colors, source=source,
            cell_size=0.05, w_min=-1.0, w_max=1.0,
            n_voxel_layers=8, render_mode="surface", point_size=1,
            output_dir=tmp_path,
        )
        assert "cloud_point_sizes_auto" not in meta


class TestSelectSubset:
    def setup_method(self):
        self.points = np.arange(12, dtype=float).reshape(4, 3)
        self.colors = np.arange(12, dtype=np.uint8).reshape(4, 3)
        self.source = np.array([0, 0, 1, 1], dtype=np.uint8)
        self.idx = {"a": 0, "b": 1}

    def test_none_returns_arrays_uncopied(self):
        pts, col, src = _select_subset(self.points, self.colors, self.source, self.idx, None)
        assert pts is self.points and col is self.colors and src is self.source

    def test_subset_masks_by_source(self):
        pts, col, src = _select_subset(self.points, self.colors, self.source, self.idx, ["b"])
        assert np.array_equal(pts, self.points[2:])
        assert np.array_equal(col, self.colors[2:])
        assert np.array_equal(src, self.source[2:])

    def test_no_colors(self):
        _, col, _ = _select_subset(self.points, None, self.source, self.idx, ["a"])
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


class TestRunNoMacro:
    """`run --no-macro` writes sections.json but skips the .FCMacro."""

    @pytest.fixture
    def project(self, tmp_path, monkeypatch):
        import numpy as np
        import cloud2section.cli as cli
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n'
            'las_file = "fake.laz"\n\n'
            '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n',
            encoding="utf-8",
        )
        (tmp_path / "fake.laz").touch()
        monkeypatch.setattr(
            cli, "_load_all_clouds",
            lambda clouds: (np.zeros((1, 3)), None,
                            np.zeros(1, dtype=np.uint8), {"fake.laz": 0}))
        monkeypatch.setattr(
            cli, "_run_vertical_job",
            lambda kw: {"type": kw["sec_type"], "name": kw["name"],
                        "filepath": str(tmp_path / "sections" / "nord.png"),
                        "center_mm": [0.0, 0.0, 0.0], "xsize_mm": 1000.0,
                        "ysize_mm": 1000.0, "u_min_m": 0.0, "u_max_m": 1.0,
                        "v_min_m": 0.0, "v_max_m": 1.0,
                        "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0]})
        return toml

    def test_no_macro_skips_fcmacro(self, project):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        res = CliRunner().invoke(cli_main, ["run", str(project), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert (project.parent / "sections" / "sections.json").is_file()
        assert not (project.parent / "T_House.FCMacro").exists()

    def test_default_still_writes_macro(self, project):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        res = CliRunner().invoke(cli_main, ["run", str(project)])
        assert res.exit_code == 0, res.output
        assert (project.parent / "T_House.FCMacro").is_file()
