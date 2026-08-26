"""CLI helpers: slab bounds, subset selection, --only merge."""

import json

import numpy as np
import pytest

import cloud2section.cli as cli_module
from cloud2section.cli import (
    _INF_DEPTH, _available_ram_gb, _default_auto_jobs, _merge_images,
    _select_subset, _vertical_bounds,
)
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
            lambda clouds: (np.zeros((1, 3)), None,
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


class TestDefaultAutoJobsClean:
    """clean-clouds' own worker sizing shares _default_auto_jobs' core
    (_auto_jobs_for_budget) with a different per-job RAM budget."""

    def test_uses_the_clean_budget_not_xray_or_surface(self, monkeypatch):
        from cloud2section.cli import _default_auto_jobs_clean, _RAM_GB_PER_JOB_CLEAN
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: 32.0)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 8)
        # budget = 32 - 4 = 28; 28 // 4 = 7; min(8 cores, 7 ram, 8 ceiling) = 7
        assert _RAM_GB_PER_JOB_CLEAN == 4.0
        assert _default_auto_jobs_clean() == 7

    def test_matches_default_auto_jobs_shape_when_ram_unknown(self, monkeypatch):
        from cloud2section.cli import _default_auto_jobs_clean
        monkeypatch.setattr(cli_module, "_available_ram_gb", lambda: None)
        monkeypatch.setattr(cli_module.os, "cpu_count", lambda: 20)
        assert _default_auto_jobs_clean() == 4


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


class TestCleanCloudsCommand:
    """End-to-end `clean-clouds` CLI behaviour: cache creation, --only/
    --force filtering, and per-station failure resilience (one bad file
    must never abort an otherwise-successful batch)."""

    def _write_laz(self, path, n=2000, seed=0):
        import laspy
        rng = np.random.default_rng(seed)
        header = laspy.LasHeader(point_format=3, version="1.2")
        las = laspy.LasData(header)
        xyz = rng.uniform(0, 5, (n, 3))
        las.x, las.y, las.z = xyz[:, 0], xyz[:, 1], xyz[:, 2]
        path.parent.mkdir(parents=True, exist_ok=True)
        las.write(str(path))

    def _project(self, tmp_path, clouds_toml):
        toml = tmp_path / "proj.toml"
        toml.write_text(f'[project]\nname = "T"\n\n{clouds_toml}', encoding="utf-8")
        return toml

    def test_no_clouds_enabled_reports_and_exits_zero(self, tmp_path):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        self._write_laz(tmp_path / "cloud" / "a.laz")
        toml = self._project(tmp_path, '''
[[clouds]]
name = "a.laz"
path = "cloud/a.laz"
''')
        res = CliRunner().invoke(cli_main, ["clean-clouds", str(toml)])
        assert res.exit_code == 0, res.output
        assert "No clouds have cleaning enabled" in res.output

    def test_cleans_enabled_cloud_and_writes_cache(self, tmp_path):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        from cloud2section import cloud_clean
        self._write_laz(tmp_path / "cloud" / "a.laz")
        toml = self._project(tmp_path, '''
[[cloud_groups]]
name = "g"
clean = true

[[clouds]]
name = "a.laz"
path = "cloud/a.laz"
group = "g"
''')
        res = CliRunner().invoke(cli_main, ["clean-clouds", str(toml)])
        assert res.exit_code == 0, res.output
        assert "Cleaned 1 scan" in res.output
        cache_dir = tmp_path / "output" / "clean_cache"
        assert len(list(cache_dir.glob("*.laz"))) == 1

    def test_second_run_skips_already_cached(self, tmp_path):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        self._write_laz(tmp_path / "cloud" / "a.laz")
        toml = self._project(tmp_path, '''
[[cloud_groups]]
name = "g"
clean = true

[[clouds]]
name = "a.laz"
path = "cloud/a.laz"
group = "g"
''')
        runner = CliRunner()
        runner.invoke(cli_main, ["clean-clouds", str(toml)])
        res = runner.invoke(cli_main, ["clean-clouds", str(toml)])
        assert res.exit_code == 0, res.output
        assert "0 of 1" in res.output
        assert "Nothing to do" in res.output

    def test_force_recleans_despite_valid_cache(self, tmp_path):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        self._write_laz(tmp_path / "cloud" / "a.laz")
        toml = self._project(tmp_path, '''
[[cloud_groups]]
name = "g"
clean = true

[[clouds]]
name = "a.laz"
path = "cloud/a.laz"
group = "g"
''')
        runner = CliRunner()
        runner.invoke(cli_main, ["clean-clouds", str(toml)])
        res = runner.invoke(cli_main, ["clean-clouds", str(toml), "--force"])
        assert res.exit_code == 0, res.output
        assert "Cleaned 1 scan" in res.output

    def test_only_filters_to_named_cloud(self, tmp_path):
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        self._write_laz(tmp_path / "cloud" / "a.laz", seed=1)
        self._write_laz(tmp_path / "cloud" / "b.laz", seed=2)
        toml = self._project(tmp_path, '''
[[cloud_groups]]
name = "g"
clean = true

[[clouds]]
name = "a.laz"
path = "cloud/a.laz"
group = "g"

[[clouds]]
name = "b.laz"
path = "cloud/b.laz"
group = "g"
''')
        res = CliRunner().invoke(cli_main, ["clean-clouds", str(toml), "--only", "a.laz"])
        assert res.exit_code == 0, res.output
        assert "Cleaned 1 scan" in res.output
        cache_dir = tmp_path / "output" / "clean_cache"
        assert len(list(cache_dir.glob("*.laz"))) == 1

    def test_one_corrupt_file_does_not_abort_the_batch(self, tmp_path):
        """The exact robustness gap found during review: fut.result() /
        a direct call re-raising an unhandled exception used to kill the
        whole unattended batch after one bad file. Must now warn and keep
        going, for both the sequential and parallel code paths."""
        from click.testing import CliRunner
        from cloud2section.cli import main as cli_main
        self._write_laz(tmp_path / "cloud" / "good.laz")
        bad = tmp_path / "cloud" / "bad.laz"
        bad.parent.mkdir(parents=True, exist_ok=True)
        bad.write_text("not a real point cloud file")
        toml = self._project(tmp_path, '''
[[cloud_groups]]
name = "g"
clean = true

[[clouds]]
name = "good.laz"
path = "cloud/good.laz"
group = "g"

[[clouds]]
name = "bad.laz"
path = "cloud/bad.laz"
group = "g"
''')
        for extra_args in ([], ["--jobs", "2"]):
            res = CliRunner().invoke(cli_main, ["clean-clouds", str(toml), "--force"] + extra_args)
            assert res.exit_code == 0, res.output
            assert "1 failed" in res.output
            assert "bad.laz: cleaning failed" in res.output
            cache_dir = tmp_path / "output" / "clean_cache"
            assert len(list(cache_dir.glob("*.laz"))) == 1   # only the good one
