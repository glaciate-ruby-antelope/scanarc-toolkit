"""CLI helpers: slab bounds, subset selection, --only merge."""

import json

import numpy as np
import pytest

import cloud2section.cli as cli_module
from cloud2section.cli import (
    _INF_DEPTH, _available_ram_gb, _default_auto_jobs, _merge_images,
    _process_plan, _select_subset, _vertical_bounds,
)
from cloud2section.project import PlanDef, PlanRegionDef, Project, SectionDef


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
        # Fixed, non-configurable (v0.18.0): section-line plane to full
        # depth behind, always -- regardless of any w_front/w_back set.
        w_min, w_max = _vertical_bounds(_sec(), _proj(), "facade")
        assert (w_min, w_max) == (-_INF_DEPTH, 0.0)

    def test_facade_w_front_w_back_are_ignored(self):
        """Explicit w_front/w_back on a facade have no effect -- the fixed
        depth model (v0.18.0) reads neither."""
        w_min, w_max = _vertical_bounds(
            _sec(w_front=0.5, w_back=3.0), _proj(), "facade")
        assert (w_min, w_max) == (-_INF_DEPTH, 0.0)

    def test_section_defaults(self):
        # 2 m in the direction of the cut (-w, the triangle side), nothing
        # behind the viewer (+w).
        w_min, w_max = _vertical_bounds(_sec(), _proj(), "section")
        assert (w_min, w_max) == (-2.0, 0.0)

    def test_explicit_values_override(self):
        w_min, w_max = _vertical_bounds(
            _sec(w_front=0.5, w_back=3.0), _proj(), "section")
        assert (w_min, w_max) == (-0.5, 3.0)

    def test_facade_slab_depth_is_ignored(self):
        """A facade's legacy slab_depth no longer maps to anything (v0.18.0)
        -- the fixed depth model reads neither slab_depth nor w_back for a
        facade. (Was test_legacy_slab_depth_maps_to_back, which asserted the
        pre-v0.18.0 mapping to (-2.5, 1.0).)"""
        w_min, w_max = _vertical_bounds(_sec(slab_depth=2.5), _proj(), "facade")
        assert (w_min, w_max) == (-_INF_DEPTH, 0.0)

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
            lambda clouds, **kwargs: (np.zeros((1, 3)), None,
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


class TestRunSurvivesOneBadJob:
    """A real, severe bug: run()'s per-job result collection only caught
    ValueError (projection.py's own "expected" failures, e.g. "No points
    found in slab"). Anything else a job raised -- most notably
    concurrent.futures.process.BrokenProcessPool (a RuntimeError) when a
    worker gets OOM-killed rendering an unbounded-depth surface-mode facade
    -- propagated uncaught and aborted run() before sections.json was ever
    written, silently discarding every OTHER element's already-rendered
    result too. One bad element must never take the whole batch down with
    it (see cli.py's run(), sequential and parallel paths)."""

    def _project(self, tmp_path, monkeypatch):
        import numpy as np
        import cloud2section.cli as cli
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n'
            'las_file = "fake.laz"\n\n'
            '[[facades]]\nname = "broken"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n\n'
            '[[facades]]\nname = "ok"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n',
            encoding="utf-8",
        )
        (tmp_path / "fake.laz").touch()
        monkeypatch.setattr(
            cli, "_load_all_clouds",
            lambda clouds, **kwargs: (np.zeros((1, 3)), None,
                            np.zeros(1, dtype=np.uint8), {"fake.laz": 0}))

        def _fake_job(kw):
            if kw["name"] == "broken":
                raise RuntimeError("simulated worker crash (e.g. OOM-killed)")
            return {"type": kw["sec_type"], "name": kw["name"],
                    "filepath": str(tmp_path / "sections" / "ok.png"),
                    "center_mm": [0.0, 0.0, 0.0], "xsize_mm": 1000.0,
                    "ysize_mm": 1000.0, "u_min_m": 0.0, "u_max_m": 1.0,
                    "v_min_m": 0.0, "v_max_m": 1.0,
                    "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0]}

        monkeypatch.setattr(cli, "_run_vertical_job", _fake_job)
        return toml

    def test_sequential_run_keeps_the_good_job(self, tmp_path, monkeypatch):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        toml = self._project(tmp_path, monkeypatch)

        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro", "--jobs", "1"])

        assert res.exit_code == 0, res.output
        assert "[WARNING] broken:" in res.output
        assert "simulated worker crash" in res.output
        meta = json.loads((tmp_path / "sections" / "sections.json").read_text())
        names = [im["name"] for im in meta["images"]]
        assert names == ["ok"]   # the broken job is skipped, not fatal to the batch


class TestProcessPlanRegions:
    """_process_plan dispatches to generate_xray_plan_regions only when the
    PlanDef actually carries regions -- a plan with none must still go
    through plain generate_xray unchanged (see cli.py's branch)."""

    def _two_room_cloud(self):
        rng = np.random.default_rng(0)
        n = 20000
        xa = rng.uniform(0, 5, n); ya = rng.uniform(0, 10, n); za = rng.uniform(0, 3, n)
        xb = rng.uniform(5, 10, n); yb = rng.uniform(0, 10, n); zb = rng.uniform(3, 4, n)
        return np.column_stack([np.r_[xa, xb], np.r_[ya, yb], np.r_[za, zb]])

    def test_plan_with_region_extends_render_to_cover_it(self, tmp_path):
        plan = PlanDef(
            name="EG", z_bottom=0.0, z_top=3.0,
            regions=[PlanRegionDef(name="wing_b", points=[[5.0, 0.0], [10.0, 10.0]],
                                    z_bottom=3.0, z_top=4.0)],
        )
        meta = _process_plan(
            plan=plan, cloud=self._two_room_cloud(), colors=None,
            cell_size=0.1, n_voxel_layers=32, render_mode="xray", point_size=1,
            output_dir=tmp_path,
        )
        assert meta["u_max_m"] > 9.0   # room B (only visible via its region) included
        assert (tmp_path / "EG.png").is_file()

    def test_plan_with_rotated_region_extends_render_to_cover_it(self, tmp_path):
        """Same as above but the region is rotated -- exercises cli.py's
        actual tuple-construction call site (r.points[0]/[1] + r.angle_deg
        passed straight through, no more min/max normalisation there)."""
        plan = PlanDef(
            name="EG", z_bottom=0.0, z_top=3.0,
            regions=[PlanRegionDef(name="wing_b", points=[[5.0, 0.0], [10.0, 10.0]],
                                    z_bottom=3.0, z_top=4.0, angle_deg=15.0)],
        )
        meta = _process_plan(
            plan=plan, cloud=self._two_room_cloud(), colors=None,
            cell_size=0.1, n_voxel_layers=32, render_mode="xray", point_size=1,
            output_dir=tmp_path,
        )
        assert meta["u_max_m"] > 9.0   # room B (only visible via its region) included
        assert (tmp_path / "EG.png").is_file()

    def test_plan_without_regions_excludes_the_unreachable_room(self, tmp_path):
        plan = PlanDef(name="EG", z_bottom=0.0, z_top=3.0)
        meta = _process_plan(
            plan=plan, cloud=self._two_room_cloud(), colors=None,
            cell_size=0.1, n_voxel_layers=32, render_mode="xray", point_size=1,
            output_dir=tmp_path,
        )
        assert meta["u_max_m"] < 6.0   # room B's points are all outside [0,3]


class TestNumberedFilenames:
    """PNG filenames carry the drawing number when page_template is set --
    100/200/300 for include_layout=True elements, a shared 900+ range for
    everything else (see project.compute_drawing_numbers). Filenames are
    unaffected when no page_template is configured (backward compatible)."""

    def _project(self, tmp_path, monkeypatch, *, with_template, facades="",
                 sections="", plans=""):
        import numpy as np
        import cloud2section.cli as cli
        toml = tmp_path / "T.toml"
        template_line = 'page_template = "tpl.svg"\n' if with_template else ""
        toml.write_text(
            f'[project]\nname = "T House"\noutput_dir = "sections"\n'
            f'las_file = "fake.laz"\n{template_line}\n'
            f'{facades}{sections}{plans}',
            encoding="utf-8",
        )
        (tmp_path / "fake.laz").touch()
        monkeypatch.setattr(
            cli, "_load_all_clouds",
            lambda clouds, **kwargs: (np.zeros((1, 3)), None,
                            np.zeros(1, dtype=np.uint8), {"fake.laz": 0}))
        seen: dict[str, dict] = {}

        def fake_vertical(kw):
            seen[kw["name"]] = kw
            return {"type": kw["sec_type"], "name": kw["name"],
                    "filepath": str(tmp_path / "sections" / f"{kw['name']}.png"),
                    "center_mm": [0.0, 0.0, 0.0], "xsize_mm": 1000.0,
                    "ysize_mm": 1000.0, "u_min_m": 0.0, "u_max_m": 1.0,
                    "v_min_m": 0.0, "v_max_m": 1.0,
                    "p1_xy": [0.0, 0.0], "p2_xy": [10.0, 0.0]}

        def fake_plan(kw):
            seen[kw["plan"].name] = kw
            return {"type": "plan", "name": kw["plan"].name,
                    "filepath": str(tmp_path / "sections" / f"{kw['plan'].name}.png"),
                    "center_mm": [0.0, 0.0, 0.0], "xsize_mm": 1000.0,
                    "ysize_mm": 1000.0, "u_min_m": 0.0, "u_max_m": 1.0,
                    "v_min_m": 0.0, "v_max_m": 1.0}

        monkeypatch.setattr(cli, "_run_vertical_job", fake_vertical)
        monkeypatch.setattr(cli, "_run_plan_job", fake_plan)
        return toml, seen

    def test_no_template_leaves_filenames_unnumbered(self, tmp_path, monkeypatch):
        toml, seen = self._project(
            tmp_path, monkeypatch, with_template=False,
            facades='[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n',
        )
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert seen["nord"]["file_stem"] is None

    def test_included_and_excluded_elements_get_distinct_ranges(self, tmp_path, monkeypatch):
        toml, seen = self._project(
            tmp_path, monkeypatch, with_template=True,
            facades=(
                '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n'
                'include_layout = true\n\n'
                '[[facades]]\nname = "sud"\npoints = [[0.0, 1.0], [10.0, 1.0]]\n'
            ),
            sections='[[sections]]\nname = "AA"\npoints = [[5.0, 0.0], [5.0, 5.0]]\n',
            plans='[[plans]]\nname = "EG"\nz_bottom = 0.0\nz_top = 1.0\n',
        )
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert seen["nord"]["file_stem"] == "200 nord"        # included -> 200+
        assert seen["sud"]["file_stem"] == "900 sud"           # excluded -> 900+ (facade order)
        assert seen["AA"]["file_stem"] == "901 AA"
        assert seen["EG"]["file_stem"] == "902 EG"

    def test_only_flag_still_numbers_correctly(self, tmp_path, monkeypatch):
        """A partial --only render recomputes the full number table from the
        current TOML, so the single re-rendered element still gets the number
        matching its current position -- not a stale/cached one."""
        toml, seen = self._project(
            tmp_path, monkeypatch, with_template=True,
            facades=(
                '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n'
                'include_layout = true\n\n'
                '[[facades]]\nname = "sud"\npoints = [[0.0, 1.0], [10.0, 1.0]]\n'
                'include_layout = true\n'
            ),
        )
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        res = CliRunner().invoke(
            cli_main, ["run", str(toml), "--no-macro", "--only", "sud"])
        assert res.exit_code == 0, res.output
        assert "nord" not in seen
        assert seen["sud"]["file_stem"] == "201 sud"


# ── adaptive --jobs default (cores + RAM budget, v0.16.0; surface-aware +
# MemAvailable + lower ceiling, v0.18.1 -- see the incident note in
# CLAUDE.md: the v0.16.0 flat MemTotal-based sizing OOM-crashed a real
# 20-core/64 GB machine at 15 concurrent workers rendering a batch that
# included surface-mode facades) ───────────────────────────────────────────

class TestDefaultAutoJobs:
    def test_falls_back_to_flat_cap_when_ram_unknown(self, monkeypatch):
        """No RAM info (non-Linux / unreadable /proc/meminfo) -> old behavior."""
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: None)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 20)
        assert _default_auto_jobs() == 4

    def test_ram_constrained_laptop_xray_only(self, monkeypatch):
        """8 cores / 32 GB, xray-only batch: cores bind below the ceiling."""
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: 32.0)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 8)
        # budget = 32 - 4 = 28; 28 // 3 = 9; min(8 cores, 9 ram, 8 ceiling) = 8
        assert _default_auto_jobs(has_surface=False) == 8

    def test_ram_constrained_laptop_with_surface(self, monkeypatch):
        """Same 8 cores / 32 GB machine, but with a surface-mode job in the
        batch: RAM becomes the binding constraint, far below cores."""
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: 32.0)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 8)
        # budget = 32 - 4 = 28; 28 // 10 = 2; min(8 cores, 2 ram, 8) = 2
        assert _default_auto_jobs(has_surface=True) == 2

    def test_reproduces_the_crash_scenario_now_safe(self, monkeypatch):
        """The exact machine/workload that OOM-crashed under v0.16.0's flat
        MemTotal-based sizing (20 cores, 64 GB, a batch including surface-
        mode facades -> 15 concurrent workers, OOM-killed by the kernel).
        Must now come back well under the old value."""
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: 64.0)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 20)
        # budget = 64 - 4 = 60; 60 // 10 = 6; min(20 cores, 6 ram, 8) = 6
        n = _default_auto_jobs(has_surface=True)
        assert n == 6
        assert n < 15   # the value that actually OOM-crashed

    def test_ram_generous_desktop_xray_only(self, monkeypatch):
        """20 cores / 64 GB, xray-only: the absolute ceiling binds, not the
        (now much larger) RAM budget -- xray alone never needs 15+ workers
        anyway on real projects."""
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: 64.0)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 20)
        # budget = 64 - 4 = 60; 60 // 3 = 20; min(20 cores, 20 ram, 8) = 8
        assert _default_auto_jobs(has_surface=False) == 8

    def test_low_ram_still_returns_at_least_one(self, monkeypatch):
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: 2.0)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 8)
        assert _default_auto_jobs(has_surface=True) >= 1

    def test_absolute_ceiling_caps_extreme_hardware(self, monkeypatch):
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: 1024.0)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 128)
        assert _default_auto_jobs(has_surface=False) == 8
        assert _default_auto_jobs(has_surface=True) == 8

    def test_no_cpu_count_falls_back_to_one_core(self, monkeypatch):
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: None)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: None)
        assert _default_auto_jobs() == 1


class TestAvailableRamGb:
    def test_reads_real_meminfo_on_linux(self):
        # Whatever this machine actually reports -- just confirm it parses to
        # a plausible positive float rather than erroring/returning None.
        ram = _available_ram_gb()
        assert ram is None or ram > 0

    def test_none_on_unreadable_meminfo(self, monkeypatch):
        def _boom(*a, **kw):
            raise OSError("no /proc/meminfo here")
        monkeypatch.setattr("builtins.open", _boom)
        assert _available_ram_gb() is None


class TestReconcileNumberedFilenames:
    """After a hand-edited TOML reorder, a `--only` run must rename the
    carried-over PNGs to their new drawing numbers instead of leaving
    sections.json pointing at stale-numbered files (see
    _reconcile_numbered_filenames)."""

    def _entries(self, tmp_path, stems_names):
        images = []
        for stem, name in stems_names:
            png = tmp_path / f"{stem}.png"
            png.write_bytes(b"\x89PNG")
            images.append({"type": "facade", "name": name,
                           "filepath": str(png)})
        return images

    def test_renames_stale_numbered_pngs(self, tmp_path):
        from pathlib import Path
        from cloud2section.cli import _reconcile_numbered_filenames
        proj = _proj(
            facades=[SectionDef(name="sud", points=[[0, 0], [1, 0]]),
                     SectionDef(name="nord", points=[[0, 0], [1, 0]])],
            page_template=Path("tpl.svg"),
        )
        # Rendered under the OLD order: nord=900, sud=901; new order swaps.
        images = self._entries(tmp_path, [("900 nord", "nord"),
                                          ("901 sud", "sud")])
        _reconcile_numbered_filenames(images, proj)
        assert (tmp_path / "900 sud.png").is_file()
        assert (tmp_path / "901 nord.png").is_file()
        assert images[0]["filepath"] == str(tmp_path / "901 nord.png")
        assert images[1]["filepath"] == str(tmp_path / "900 sud.png")

    def test_noop_without_template(self, tmp_path):
        from cloud2section.cli import _reconcile_numbered_filenames
        proj = _proj(facades=[SectionDef(name="nord", points=[[0, 0], [1, 0]])])
        images = self._entries(tmp_path, [("900 nord", "nord")])
        _reconcile_numbered_filenames(images, proj)
        assert (tmp_path / "900 nord.png").is_file()
        assert images[0]["filepath"] == str(tmp_path / "900 nord.png")

    def test_missing_png_keeps_old_path(self, tmp_path):
        from pathlib import Path
        from cloud2section.cli import _reconcile_numbered_filenames
        proj = _proj(
            facades=[SectionDef(name="sud", points=[[0, 0], [1, 0]]),
                     SectionDef(name="nord", points=[[0, 0], [1, 0]])],
            page_template=Path("tpl.svg"),
        )
        images = [{"type": "facade", "name": "nord",
                   "filepath": str(tmp_path / "900 nord.png")}]  # not on disk
        _reconcile_numbered_filenames(images, proj)
        assert images[0]["filepath"] == str(tmp_path / "900 nord.png")

    def test_rename_drops_old_stem_sidecars(self, tmp_path):
        from pathlib import Path
        from cloud2section.cli import _reconcile_numbered_filenames
        proj = _proj(
            facades=[SectionDef(name="nord", points=[[0, 0], [1, 0]],
                                include_layout=True)],
            page_template=Path("tpl.svg"),
        )
        images = self._entries(tmp_path, [("900 nord", "nord")])
        (tmp_path / "900 nord_cadview.png").write_bytes(b"\x89PNG")
        (tmp_path / "900 nord_fcview.png").write_bytes(b"\x89PNG")   # pre-merge legacy name
        (tmp_path / "900 nord_dxfview.png").write_bytes(b"\x89PNG")  # pre-merge legacy name
        (tmp_path / "900 nord_cadtile_r0_c0.png").write_bytes(b"\x89PNG")
        (tmp_path / "900 nord_cadtile_r0_c1.png").write_bytes(b"\x89PNG")
        _reconcile_numbered_filenames(images, proj)
        assert (tmp_path / "200 nord.png").is_file()
        assert not (tmp_path / "900 nord_cadview.png").exists()
        assert not (tmp_path / "900 nord_fcview.png").exists()
        assert not (tmp_path / "900 nord_dxfview.png").exists()
        assert not (tmp_path / "900 nord_cadtile_r0_c0.png").exists()
        assert not (tmp_path / "900 nord_cadtile_r0_c1.png").exists()


class TestCleanupReplacedPngs:
    """PNGs the previous sections.json referenced but the new image list no
    longer does (rename fallback, delete, renumber collision) must be deleted
    from the output folder, sidecars included — only the current version of
    each render may remain (see _cleanup_replaced_pngs)."""

    def _write_meta(self, meta_path, filepaths):
        import json
        meta_path.write_text(json.dumps(
            {"images": [{"type": "facade", "name": p.stem, "filepath": str(p)}
                        for p in filepaths]}))

    def test_deletes_no_longer_referenced_pngs_and_sidecars(self, tmp_path):
        from cloud2section.cli import _cleanup_replaced_pngs
        old_png = tmp_path / "204 nord.png"
        new_png = tmp_path / "204 north.png"
        for p in (old_png, new_png,
                  tmp_path / "204 nord_cadview.png",
                  tmp_path / "204 nord_fcview.png",   # pre-merge legacy name
                  tmp_path / "204 nord_dxfview.png",  # pre-merge legacy name
                  tmp_path / "204 nord_cadtile_r0_c0.png",
                  tmp_path / "204 nord_cadtile_r1_c0.png"):
            p.write_bytes(b"\x89PNG")
        meta = tmp_path / "sections.json"
        self._write_meta(meta, [old_png])
        new_images = [{"type": "facade", "name": "north",
                       "filepath": str(new_png)}]
        _cleanup_replaced_pngs(meta, new_images, tmp_path)
        assert not old_png.exists()
        assert not (tmp_path / "204 nord_cadview.png").exists()
        assert not (tmp_path / "204 nord_fcview.png").exists()
        assert not (tmp_path / "204 nord_dxfview.png").exists()
        assert not (tmp_path / "204 nord_cadtile_r0_c0.png").exists()
        assert not (tmp_path / "204 nord_cadtile_r1_c0.png").exists()
        assert new_png.is_file()

    def test_keeps_still_referenced_pngs(self, tmp_path):
        from cloud2section.cli import _cleanup_replaced_pngs
        png = tmp_path / "100 EG.png"
        png.write_bytes(b"\x89PNG")
        meta = tmp_path / "sections.json"
        self._write_meta(meta, [png])
        _cleanup_replaced_pngs(
            meta, [{"type": "plan", "name": "EG", "filepath": str(png)}],
            tmp_path)
        assert png.is_file()

    def test_never_touches_files_outside_output_dir(self, tmp_path):
        from cloud2section.cli import _cleanup_replaced_pngs
        out_dir = tmp_path / "sections"
        out_dir.mkdir()
        elsewhere = tmp_path / "user.png"
        elsewhere.write_bytes(b"\x89PNG")
        meta = out_dir / "sections.json"
        self._write_meta(meta, [elsewhere])
        _cleanup_replaced_pngs(meta, [], out_dir)
        assert elsewhere.is_file()

    def test_noop_without_previous_meta(self, tmp_path):
        from cloud2section.cli import _cleanup_replaced_pngs
        _cleanup_replaced_pngs(tmp_path / "sections.json", [], tmp_path)


class TestE57ChunkedLoad:
    """`_load_e57` was rewritten to read in bounded chunks via the low-level
    libe57 reader instead of pye57.read_scan's whole-scan buffer allocation
    (a real 944M-point single-scan E57 export OOM-killed the process on
    that path -- see docs/known-issues.md). These tests build a small
    synthetic 2-scan E57 (one posed + coloured + one invalid point, one
    identity-pose + colourless) with pye57's own writer, so a regression in
    the chunked reader's pose/invalid-point/colour handling shows up as a
    mismatch against pye57's own `read_scan`, not just "no crash"."""

    @staticmethod
    def _write_synthetic_e57(path):
        import pye57
        e57 = pye57.E57(str(path), mode="w")
        n0 = 10
        x0 = np.arange(n0, dtype=np.float64)
        y0 = np.zeros(n0, dtype=np.float64)
        z0 = np.zeros(n0, dtype=np.float64)
        invalid0 = np.zeros(n0, dtype=np.int8)
        invalid0[3] = 1   # one point dropped by both the old and new readers
        cr = np.arange(n0, dtype=np.uint8)
        cg = (np.arange(n0, dtype=np.uint8) * 2)
        cb = (np.arange(n0, dtype=np.uint8) * 3)
        rotation = np.array([np.cos(np.pi / 4), 0, 0, np.sin(np.pi / 4)])  # 90 deg about Z
        translation = np.array([10.0, 20.0, 30.0])
        e57.write_scan_raw(
            {
                "cartesianX": x0, "cartesianY": y0, "cartesianZ": z0,
                "cartesianInvalidState": invalid0,
                "colorRed": cr, "colorGreen": cg, "colorBlue": cb,
            },
            rotation=rotation, translation=translation,
        )
        n1 = 7
        x1 = np.arange(n1, dtype=np.float64) + 100
        y1 = np.arange(n1, dtype=np.float64) + 200
        z1 = np.zeros(n1, dtype=np.float64)
        e57.write_scan_raw({"cartesianX": x1, "cartesianY": y1, "cartesianZ": z1})
        e57.close()

    def _baseline_xyz(self, path):
        """What pye57's own (unmodified) read_scan produces, pose applied,
        invalid points dropped -- the ground truth the chunked reader must
        reproduce exactly."""
        import pye57
        e57 = pye57.E57(str(path))
        parts = []
        for i in range(e57.scan_count):
            data = e57.read_scan(i, ignore_missing_fields=True)
            parts.append(np.stack([data["cartesianX"], data["cartesianY"], data["cartesianZ"]], axis=1))
        e57.close()
        return np.vstack(parts)

    def test_load_e57_matches_pose_and_invalid_filtering(self, tmp_path):
        from cloud2section.cli import _load_e57
        path = tmp_path / "synthetic.e57"
        self._write_synthetic_e57(path)

        xyz, rgb = _load_e57(path)
        expected = self._baseline_xyz(path)

        assert xyz.shape == expected.shape == (16, 3)   # 10 - 1 invalid + 7
        assert np.allclose(xyz, expected)
        # Pose actually applied (90 deg about Z + translation), not skipped:
        # scan 0's point index 1 (x=1,y=0,z=0 local) must land at (10,21,30).
        assert np.allclose(xyz[1], [10.0, 21.0, 30.0])
        # Colour is dropped for the WHOLE cloud once any scan lacks it (scan 1 has none).
        assert rgb is None

    def test_chunk_count_exact_multiple_no_off_by_one(self, tmp_path):
        """chunk_pts dividing point_count evenly is the risky boundary: the
        last real `read()` call fills the buffer completely, so whether one
        more `read()` (returning 0) is needed to end the scan determines
        whether the chunk count the reader expects matches what the
        generator actually yields. An off-by-one here means
        `CloudUnitReader` closes a reader early and a later call opens
        a fresh one mid-scan, silently restarting instead of continuing."""
        import pye57
        from cloud2section.cli import _iter_e57_scan_chunks

        path = tmp_path / "exact.e57"
        e57w = pye57.E57(str(path), mode="w")
        n = 10
        x = np.arange(n, dtype=np.float64)
        e57w.write_scan_raw({"cartesianX": x, "cartesianY": np.zeros(n), "cartesianZ": np.zeros(n)})
        e57w.close()

        e57 = pye57.E57(str(path))
        chunks = list(_iter_e57_scan_chunks(e57, 0, colors=False, chunk_pts=5))
        e57.close()

        assert len(chunks) == 2   # ceil(10 / 5), exact multiple
        assert [len(c) for c, _ in chunks] == [5, 5]
        assert np.array_equal(np.concatenate([c[:, 0] for c, _ in chunks]), x)

    def test_preview_chunks_reconstruct_same_points_two_passes(self, tmp_path, monkeypatch):
        """Drives `_stream_units` + `CloudUnitReader` exactly the
        way `render_top_and_side_streaming` does: build the unit list once,
        then read every unit in order, TWICE (one per pass) -- since
        libE57Format's `CompressedVectorReader.seek()` isn't implemented in
        this build, a regression here would mean the second pass silently
        returns stale/wrong data instead of raising."""
        import cloud2section.cli as cli
        path = tmp_path / "synthetic.e57"
        self._write_synthetic_e57(path)
        monkeypatch.setattr(cli, "_STREAM_E57_CHUNK_PTS", 3)   # force multiple chunks per scan

        units = cli._stream_units([path])
        assert all(u[0] == "e57chunk" for u in units)
        assert len(units) > 2   # actually split, not one unit per scan

        expected = self._baseline_xyz(path)
        for _pass in range(2):
            reader = cli.CloudUnitReader(chunk_pts=3)
            got = np.vstack([
                reader.read_chunk(p, scan_idx, n_chunks)
                for (_, p, scan_idx, n_chunks) in units
            ])
            reader.close()
            assert np.allclose(got, expected)


class TestRunStreamsWhenTooBigForRam:
    """cli.run()'s per-job streaming decision (see `_job_can_stream`/
    `_estimate_job_gb`): when a job's clouds would exceed available RAM,
    an xray-mode job with only .e57 clouds renders via
    projection.generate_xray_streaming instead of the shared resident
    `_load_all_clouds` array -- so a huge cloud is never fully materialized
    for that job. These tests use small, real synthetic E57/LAS files (not
    mocks) so the actual `_stream_units`/`CloudUnitReader`/
    `generate_xray_streaming` machinery runs end to end; only
    `_available_ram_gb` is monkeypatched, to simulate a cloud that "looks"
    too big for RAM without needing an actual multi-GB fixture file."""

    @staticmethod
    def _write_dense_e57(path, seed=0, n=20000):
        """A dense, uniform box of points -- no sparse/outlier structure --
        so the streaming path's exact-histogram bounds and the in-memory
        path's percentile/connected-range bounds converge closely (see
        test_streaming_bounds_include_sparse_connected_chimney in
        test_projection.py for the case where they deliberately don't, with
        its own explicit tolerance)."""
        import pye57
        rng = np.random.default_rng(seed)
        x = rng.uniform(0.0, 10.0, n)
        y = rng.uniform(0.0, 10.0, n)
        z = rng.uniform(0.0, 3.0, n)
        e57 = pye57.E57(str(path), mode="w")
        e57.write_scan_raw({"cartesianX": x, "cartesianY": y, "cartesianZ": z})
        e57.close()

    @staticmethod
    def _write_dense_e57_rgb(path, seed=0, n=20000):
        """Same dense uniform box as `_write_dense_e57`, plus non-degenerate
        colour fields -- for surface-mode streaming tests (`_e57_has_rgb`'s
        header check needs `colorRed` present; real, varied colour data
        avoids tripping the "camera-less scanner" all-zero heuristic on the
        in-memory side)."""
        import pye57
        rng = np.random.default_rng(seed)
        x = rng.uniform(0.0, 10.0, n)
        y = rng.uniform(0.0, 10.0, n)
        z = rng.uniform(0.0, 3.0, n)
        color = rng.integers(0, 256, n, dtype=np.uint8)
        e57 = pye57.E57(str(path), mode="w")
        e57.write_scan_raw({
            "cartesianX": x, "cartesianY": y, "cartesianZ": z,
            "colorRed": color, "colorGreen": color, "colorBlue": color,
        })
        e57.close()

    @staticmethod
    def _write_las(path, seed=1, n=2000):
        import laspy
        rng = np.random.default_rng(seed)
        las = laspy.create(point_format=0, file_version="1.2")
        las.x = rng.uniform(0.0, 10.0, n)
        las.y = rng.uniform(-1.0, 1.0, n)
        las.z = rng.uniform(0.0, 3.0, n)
        las.write(str(path))

    def _plan_toml(self, tmp_path, cloud_path, plan_name="EG"):
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n\n'
            f'[[clouds]]\nname = "c1"\npath = "{cloud_path.name}"\n\n'
            f'[[plans]]\nname = "{plan_name}"\nz_bottom = 0.0\nz_top = 3.0\n',
            encoding="utf-8",
        )
        return toml

    def test_small_e57_project_streams_under_low_ram_and_matches_in_memory(
        self, tmp_path, monkeypatch,
    ):
        import cloud2section.cli as cli
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        from PIL import Image

        cloud_path = tmp_path / "scan.e57"
        self._write_dense_e57(cloud_path)
        toml = self._plan_toml(tmp_path, cloud_path)

        # Baseline: unconstrained RAM -> today's in-memory path.
        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        meta_mem = json.loads((tmp_path / "sections" / "sections.json").read_text())["images"][0]
        img_mem = Image.open(tmp_path / "sections" / "EG.png")
        size_mem = img_mem.size
        img_mem.close()

        # Force streaming: make every cloud "look" far too big for RAM.
        monkeypatch.setattr(cli, "_available_ram_gb", lambda: 1e-6)

        def _boom(clouds):
            raise AssertionError(
                "_load_all_clouds must not be called when every selected "
                "job streams"
            )
        monkeypatch.setattr(cli, "_load_all_clouds", _boom)

        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert "streaming (" in res.output
        meta_stream = json.loads((tmp_path / "sections" / "sections.json").read_text())["images"][0]
        img_stream = Image.open(tmp_path / "sections" / "EG.png")
        size_stream = img_stream.size
        img_stream.close()

        assert size_stream == size_mem
        # Bounds needn't be bit-identical (see the histogram-vs-percentile
        # note on generate_xray_streaming) but must agree closely for a
        # dense, outlier-free cloud like this one.
        for key in ("u_min_m", "u_max_m", "v_min_m", "v_max_m"):
            assert meta_stream[key] == pytest.approx(meta_mem[key], abs=0.05)

    def test_mixed_batch_streams_e57_job_loads_las_job_forces_sequential(
        self, tmp_path, monkeypatch,
    ):
        """One xray/E57 plan job is eligible to stream; one xray/LAS facade
        job is not (no chunked LAS reader yet -- see `_job_can_stream`).
        Both look too big for RAM. The LAS job must still go through
        `_load_all_clouds` (scoped to just its own cloud), and `--jobs 0`
        must be overridden to sequential because a streaming job is present
        in the batch."""
        import cloud2section.cli as cli
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main

        e57_path = tmp_path / "scan.e57"
        self._write_dense_e57(e57_path)
        las_path = tmp_path / "scan.laz"
        self._write_las(las_path)

        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n\n'
            '[[clouds]]\nname = "e57cloud"\npath = "scan.e57"\n\n'
            '[[clouds]]\nname = "lascloud"\npath = "scan.laz"\n\n'
            '[[facades]]\nname = "f1"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n'
            'render_mode = "xray"\nclouds = ["lascloud"]\n\n'
            '[[plans]]\nname = "p1"\nz_bottom = 0.0\nz_top = 3.0\n'
            'clouds = ["e57cloud"]\n',
            encoding="utf-8",
        )

        monkeypatch.setattr(cli, "_available_ram_gb", lambda: 1e-6)
        real_load_all_clouds = cli._load_all_clouds
        calls = []

        def _spy_load_all_clouds(clouds, **kwargs):
            calls.append([cd.name for cd in clouds])
            return real_load_all_clouds(clouds, **kwargs)
        monkeypatch.setattr(cli, "_load_all_clouds", _spy_load_all_clouds)

        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro", "--jobs", "0"])
        assert res.exit_code == 0, res.output

        assert calls == [["lascloud"]]   # _load_all_clouds scoped to the non-streaming job only
        assert "p1: streaming (" in res.output
        assert "[WARNING] f1:" in res.output and "non-E57 cloud" in res.output
        assert "forcing sequential execution" in res.output

        meta = json.loads((tmp_path / "sections" / "sections.json").read_text())
        names = {im["name"] for im in meta["images"]}
        assert names == {"f1", "p1"}   # both jobs still completed

    def test_las_only_job_never_streams_even_under_low_ram(self, tmp_path, monkeypatch):
        """Confirms the E57-only gate in `_job_can_stream`: an xray job whose
        cloud is LAS/LAZ falls back to the in-memory path (with a residual
        warning) instead of silently pretending to stream."""
        import cloud2section.cli as cli
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main

        las_path = tmp_path / "scan.laz"
        self._write_las(las_path)
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n\n'
            '[[clouds]]\nname = "c1"\npath = "scan.laz"\n\n'
            '[[plans]]\nname = "p1"\nz_bottom = 0.0\nz_top = 3.0\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(cli, "_available_ram_gb", lambda: 1e-6)

        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert "streaming (" not in res.output
        assert "[WARNING] p1:" in res.output and "non-E57 cloud" in res.output
        assert (tmp_path / "sections" / "p1.png").is_file()

    def test_surface_e57_plan_streams_under_low_ram_and_matches_in_memory(
        self, tmp_path, monkeypatch,
    ):
        """Surface mode is eligible to stream too (see `_job_can_stream`) --
        mirrors the xray test above, but for `generate_surface_streaming`."""
        import cloud2section.cli as cli
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        from PIL import Image

        cloud_path = tmp_path / "scan.e57"
        self._write_dense_e57_rgb(cloud_path)
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n\n'
            '[[clouds]]\nname = "c1"\npath = "scan.e57"\n\n'
            '[[plans]]\nname = "EG"\nz_bottom = 0.0\nz_top = 3.0\n'
            'render_mode = "surface"\n',
            encoding="utf-8",
        )

        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        meta_mem = json.loads((tmp_path / "sections" / "sections.json").read_text())["images"][0]
        img_mem = Image.open(tmp_path / "sections" / "EG.png")
        mode_mem = img_mem.mode
        img_mem.close()

        monkeypatch.setattr(cli, "_available_ram_gb", lambda: 1e-6)

        def _boom(clouds):
            raise AssertionError(
                "_load_all_clouds must not be called when every selected "
                "job streams"
            )
        monkeypatch.setattr(cli, "_load_all_clouds", _boom)

        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert "streaming (" in res.output
        meta_stream = json.loads((tmp_path / "sections" / "sections.json").read_text())["images"][0]
        img_stream = Image.open(tmp_path / "sections" / "EG.png")
        mode_stream = img_stream.mode
        img_stream.close()

        # Same bounds-approximation caveat as the xray test above (default
        # clip_percentile, histogram vs percentile trim) -- can also shift
        # auto_cell's effective grid size by a rounding pixel here, so this
        # compares bounds/cell_size with tolerance rather than exact PNG
        # dimensions.
        assert meta_stream["cell_size"] == pytest.approx(meta_mem["cell_size"], rel=0.05)
        for key in ("u_min_m", "u_max_m", "v_min_m", "v_max_m"):
            assert meta_stream[key] == pytest.approx(meta_mem[key], abs=0.05)
        assert mode_stream == mode_mem == "RGB"

    def test_surface_streaming_routes_cloud_point_sizes_override(
        self, tmp_path, monkeypatch,
    ):
        """Two E57 clouds, one facade with a `cloud_point_sizes` override on
        one of them, forced to stream -- exercises `_stream_units_by_cloud`'s
        job-local name->id routing end to end (a mismatch there would raise
        a KeyError or silently apply the override to the wrong cloud)."""
        import cloud2section.cli as cli
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main

        e57_a = tmp_path / "a.e57"
        e57_b = tmp_path / "b.e57"
        self._write_dense_e57_rgb(e57_a, seed=1)
        self._write_dense_e57_rgb(e57_b, seed=2)
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n\n'
            '[[clouds]]\nname = "a"\npath = "a.e57"\n\n'
            '[[clouds]]\nname = "b"\npath = "b.e57"\n\n'
            '[[facades]]\nname = "f1"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n'
            'render_mode = "surface"\n'
            'cloud_point_sizes = { b = 6 }\n',
            encoding="utf-8",
        )
        monkeypatch.setattr(cli, "_available_ram_gb", lambda: 1e-6)

        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert "streaming (" in res.output
        assert (tmp_path / "sections" / "f1.png").is_file()


class TestGeoreferencedRefusesWithoutOrigin:
    """A project whose cloud is auto-detected as georeferenced (its bbox is
    nowhere near the origin -- see project.is_georeferenced) but has no
    origin_e/origin_n set must refuse to render/probe rather than silently
    corrupt every plan/preview render with LV95-scale coordinates hitting
    the float32 cast in projection.py (see cli._apply_transform)."""

    @staticmethod
    def _write_geo_las(path):
        import laspy
        las = laspy.create(point_format=0, file_version="1.2")
        n = 50
        rng = np.random.default_rng(0)
        las.x = 2_683_400.0 + rng.uniform(0, 20, n)
        las.y = 1_247_800.0 + rng.uniform(0, 20, n)
        las.z = 450.0 + rng.uniform(0, 3, n)
        las.write(str(path))

    def test_run_fails_fast_without_origin(self, tmp_path):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        self._write_geo_las(tmp_path / "geo.laz")
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n'
            'las_file = "geo.laz"\n\n'
            '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n',
            encoding="utf-8",
        )
        res = CliRunner().invoke(cli_main, ["run", str(toml)])
        assert res.exit_code != 0
        assert "georeferenced" in res.output.lower()
        assert not (tmp_path / "sections" / "nord.png").exists()

    def test_run_succeeds_once_origin_is_set(self, tmp_path):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        self._write_geo_las(tmp_path / "geo.laz")
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n'
            'las_file = "geo.laz"\n'
            'origin_e = 2683400.0\norigin_n = 1247800.0\norigin_elevation = 450.0\n\n'
            '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n',
            encoding="utf-8",
        )
        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert (tmp_path / "sections" / "nord.png").is_file()

    def test_not_georeferenced_project_is_unaffected(self, tmp_path):
        """A door-threshold-origin cloud (bbox contains the origin) never
        hits the refuse-to-render check, with or without origin_e/n set --
        the backward-compat guarantee (see project.is_georeferenced)."""
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        import laspy
        las = laspy.create(point_format=0, file_version="1.2")
        las.x = np.array([-5.0, 5.0]); las.y = np.array([-5.0, 5.0]); las.z = np.array([0.0, 3.0])
        las.write(str(tmp_path / "local.laz"))
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n'
            'las_file = "local.laz"\n\n'
            '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [1.0, 0.0]]\n',
            encoding="utf-8",
        )
        res = CliRunner().invoke(cli_main, ["run", str(toml), "--no-macro"])
        assert res.exit_code == 0, res.output
        assert (tmp_path / "sections" / "nord.png").is_file()

    def test_probe_also_fails_fast_without_origin(self, tmp_path):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        self._write_geo_las(tmp_path / "geo.laz")
        toml = tmp_path / "T.toml"
        toml.write_text(
            '[project]\nname = "T House"\noutput_dir = "sections"\n'
            'las_file = "geo.laz"\n\n'
            '[[facades]]\nname = "nord"\npoints = [[0.0, 0.0], [10.0, 0.0]]\n',
            encoding="utf-8",
        )
        res = CliRunner().invoke(cli_main, ["probe", str(toml), "nord"])
        assert res.exit_code != 0
        assert "georeferenced" in res.output.lower()


def test_stream_progress_echo_throttles_to_percent_changes(capsys):
    from cloud2section.cli import _stream_progress_echo

    cb = _stream_progress_echo("elem")
    for done in range(0, 201, 1):   # 0..100% in half-percent steps
        cb(done, 200)
    out = capsys.readouterr().out
    lines = [l for l in out.splitlines() if "elem: streaming" in l]
    # 0..100 inclusive, one line per whole percent, not per call.
    assert len(lines) == 101
    assert lines[0] == "    elem: streaming 0%"
    assert lines[-1] == "    elem: streaming 100%"




def test_warn_if_coarsened_only_for_grid_limit(capsys):
    """[WARNING] only when the grid limit forced the coarser cell -- not for
    a surface render's routine density-based auto_cell coarsening."""
    from cloud2section.cli import _warn_if_coarsened
    # Real report's EG plan extent: 5 mm doesn't fit, 6.5 mm does.
    w, h = 30647 * 0.005, 21992 * 0.005
    _warn_if_coarsened("EG", 0.005, 0.0065, w, h)
    err = capsys.readouterr().err
    assert "[WARNING] EG" in err and "auto-coarsened to 6.5 mm/px" in err
    # Small extent coarsened by auto_cell only: silent.
    _warn_if_coarsened("Nord", 0.005, 0.009, 20.0, 10.0)
    assert capsys.readouterr().err == ""
    # Huge sparse surface render density-coarsened to 100 mm: fits at the
    # used cell; must warn (grid limit was hit at 5 mm) but never raise,
    # even though 5 mm -> fit would exceed fit_cell_size's ceiling.
    _warn_if_coarsened("site", 0.005, 0.10, 1200.0, 1200.0)
    assert "[WARNING] site" in capsys.readouterr().err
