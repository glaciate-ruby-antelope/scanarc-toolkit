"""RAM budgeting scales with the cloud's point count (real OOM report: a
246M-point, 3-cloud project on a 64 GB desktop -- `--jobs 0` picked 5
workers on the old flat 10 GB/surface-worker budget while each surface
facade really needed ~17 GB on top of the shared cloud; and on a 32 GB
laptop even one such facade run resident is ~24 GB)."""
from __future__ import annotations

import numpy as np
import pytest
from click.testing import CliRunner

import cloud2section.cli as cli


class TestAutoJobsScalesWithPoints:
    def test_flat_floor_unchanged_for_small_projects(self, monkeypatch):
        monkeypatch.setattr(cli, "_available_ram_gb", lambda: 64.0)
        monkeypatch.setattr(cli.os, "cpu_count", lambda: 20)
        small = cli._job_render_gb("surface", 5_000_000)
        assert small < cli._RAM_GB_PER_JOB_SURFACE
        assert (cli._default_auto_jobs(has_surface=True, per_job_gb=small)
                == cli._default_auto_jobs(has_surface=True))

    def test_reported_desktop_case_gets_fewer_workers(self, monkeypatch):
        # ~49 GB still available after the ~7 GB shared cloud is loaded.
        monkeypatch.setattr(cli, "_available_ram_gb", lambda: 49.0)
        monkeypatch.setattr(cli.os, "cpu_count", lambda: 20)
        per_job = cli._job_render_gb("surface", 255_652_064)
        assert per_job == pytest.approx(17.1, abs=0.3)
        n = cli._default_auto_jobs(has_surface=True, per_job_gb=per_job)
        assert n == 2
        # The resulting worst case fits: n workers x per-job <= budget.
        assert n * per_job <= 49.0 - cli._RAM_GB_RESERVED


def _write_rgb_e57(path, n=20000):
    import pye57
    rng = np.random.default_rng(0)
    c = rng.integers(0, 256, n, dtype=np.uint8)
    e57 = pye57.E57(str(path), mode="w")
    e57.write_scan_raw({
        "cartesianX": rng.uniform(0, 10, n), "cartesianY": rng.uniform(0, 10, n),
        "cartesianZ": rng.uniform(0, 3, n),
        "colorRed": c, "colorGreen": c, "colorBlue": c,
    })
    e57.close()


@pytest.fixture
def project(tmp_path):
    _write_rgb_e57(tmp_path / "scan.e57")
    toml = tmp_path / "T.toml"
    toml.write_text(
        '[project]\nname = "T"\noutput_dir = "sections"\n\n'
        '[[clouds]]\nname = "c1"\npath = "scan.e57"\n\n'
        '[[facades]]\nname = "Nord"\npoints = [[10.0, 10.0], [0.0, 10.0]]\n'
        'render_mode = "surface"\n\n'
        '[[plans]]\nname = "EG"\nz_bottom = 0.0\nz_top = 3.0\n',
        encoding="utf-8",
    )
    return toml


@pytest.mark.parametrize("avail_gb, facade_streams, plan_streams", [
    (26.0, True, False),    # 32 GB laptop: surface facade's real peak won't fit
    (56.0, False, False),   # 64 GB desktop: everything fits resident
])
def test_streaming_decision_counts_render_cost(
    project, monkeypatch, avail_gb, facade_streams, plan_streams,
):
    """The header says 246M points (the real reported cloud); only the
    streaming DECISION sees that -- the actual render is the tiny fixture."""
    monkeypatch.setattr(cli, "_available_ram_gb", lambda: avail_gb)
    monkeypatch.setattr(cli, "_job_point_count", lambda cds: 245_808_498)
    res = CliRunner().invoke(cli.main, ["run", str(project), "--no-macro"])
    assert res.exit_code == 0, res.output
    assert ("Nord: streaming (" in res.output) == facade_streams
    assert ("EG: streaming (" in res.output) == plan_streams
    assert (project.parent / "sections" / "Nord.png").exists()
    assert (project.parent / "sections" / "EG.png").exists()
