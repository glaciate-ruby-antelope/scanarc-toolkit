"""GUI TOML round-trip (pure functions; no QApplication needed)."""

import pytest

pytest.importorskip("PyQt6")

from cloud2section.gui import (
    _default_state, _load_state_from_toml, _same_cloud_files, _write_toml,
)


def _roundtrip(state, tmp_path):
    p = tmp_path / "t.toml"
    _write_toml(state, p)
    return _load_state_from_toml(p)


def test_default_state_roundtrips(tmp_path):
    state = _default_state()
    state["project"]["name"] = "My House"
    out = _roundtrip(state, tmp_path)
    assert out["project"] == state["project"]
    assert out["clouds"] == []
    assert out["facades"] == out["sections"] == out["plans"] == []


def test_full_project_roundtrips(tmp_path):
    state = _default_state()
    state["project"].update(name="X", padding=0.25)
    state["clouds"] = [
        {"name": "lidar", "path": "cloud/scan.laz"},
        {"name": "photo", "path": "../photo.e57"},
    ]
    state["facades"] = [{
        "name": "nord", "p1": [0.0, 0.0], "p2": [10.0, 0.0],
        "w_front": 1.0, "w_back": None, "slab_depth": None,
        "cell_size": None, "n_voxel_layers": None,
        "render_mode": "surface", "point_size": 2,
        "cut_point_size": None, "clouds": None,
        "cloud_point_sizes": {"lidar": 3, "photo": 6},
    }]
    state["sections"] = [{
        "name": "AA", "p1": [5.0, 0.0], "p2": [5.0, 12.0],
        "w_front": 2.0, "w_back": 0.1, "slab_depth": None,
        "cell_size": None, "n_voxel_layers": None,
        "render_mode": None, "point_size": None,
        "cut_point_size": 5, "clouds": ["lidar"],
        "cloud_point_sizes": None,
    }]
    state["plans"] = [{
        "name": "roof", "z_bottom": 3.0, "z_top": 6.0,
        "cell_size": None, "n_voxel_layers": None,
        "render_mode": "surface", "point_size": None, "clouds": ["photo"],
        "cloud_point_sizes": {"photo": 4},
    }]
    out = _roundtrip(state, tmp_path)

    assert out["project"]["padding"] == 0.25
    assert out["clouds"] == state["clouds"]
    f = out["facades"][0]
    assert (f["name"], f["p1"], f["p2"]) == ("nord", [0.0, 0.0], [10.0, 0.0])
    assert f["render_mode"] == "surface" and f["point_size"] == 2
    assert f["cloud_point_sizes"] == {"lidar": 3, "photo": 6}
    s = out["sections"][0]
    assert s["w_back"] == 0.1 and s["cut_point_size"] == 5
    assert s["clouds"] == ["lidar"]
    assert s["cloud_point_sizes"] is None
    p = out["plans"][0]
    assert (p["z_bottom"], p["z_top"]) == (3.0, 6.0)
    assert p["clouds"] == ["photo"]
    assert p["cloud_point_sizes"] == {"photo": 4}


def test_facade_w_back_stripped_on_load(tmp_path):
    """Old GUI versions wrote w_back on facades; it must not survive a load."""
    p = tmp_path / "t.toml"
    p.write_text("""
[project]
name = "x"
[[facades]]
name = "f"
points = [[0.0, 0.0], [1.0, 0.0]]
w_back = 0.3
[[sections]]
name = "s"
points = [[0.0, 0.0], [1.0, 0.0]]
w_back = 0.3
""", encoding="utf-8")
    out = _load_state_from_toml(p)
    assert out["facades"][0]["w_back"] is None      # stripped (facade)
    assert out["sections"][0]["w_back"] == 0.3      # kept (section)


class TestSameCloudFiles:
    """Preview-cache key: compare cloud paths as files, not raw strings."""

    def test_identical_relative_paths_match_any_root(self, tmp_path):
        # NAS mount vs Syncthing copy: same relative strings, different roots.
        assert _same_cloud_files(["cloud/scan.laz"], ["cloud/scan.laz"], tmp_path)

    def test_absolute_vs_relative_same_file_match(self, tmp_path):
        # v0.9 migrated an absolute stored path to relative on re-save; the
        # cache must survive that representation change.
        abs_p = str(tmp_path / "cloud" / "scan.laz")
        assert _same_cloud_files([abs_p], ["cloud/scan.laz"], tmp_path)

    def test_different_files_do_not_match(self, tmp_path):
        assert not _same_cloud_files(["cloud/a.laz"], ["cloud/b.laz"], tmp_path)

    def test_order_matters(self, tmp_path):
        assert not _same_cloud_files(["a.laz", "b.laz"], ["b.laz", "a.laz"], tmp_path)

    def test_added_cloud_invalidates(self, tmp_path):
        assert not _same_cloud_files(["a.laz"], ["a.laz", "b.laz"], tmp_path)


def test_legacy_las_file_becomes_cloud(tmp_path):
    p = tmp_path / "t.toml"
    p.write_text("""
[project]
name = "x"
las_file = "cloud/scan.e57"
""", encoding="utf-8")
    out = _load_state_from_toml(p)
    assert out["clouds"] == [{"name": "scan.e57", "path": "cloud/scan.e57"}]


def test_cell_size_change_survives_the_full_write_and_cli_load_path(tmp_path):
    """The Cell size combo (gui.py) only ever edits state["project"]["cell_size"]
    in memory -- this asserts that value actually reaches disk via _write_toml
    and is read back correctly by cli.py's own loader (project.load_project),
    which is what `cloud2section run` uses at render time. Without this, a
    laptop-side resolution change could silently re-render at the old size."""
    from cloud2section.project import load_project
    state = _default_state()
    state["project"].update(name="X")
    state["clouds"] = [{"name": "lidar", "path": "cloud/scan.laz"}]
    (tmp_path / "cloud").mkdir()
    (tmp_path / "cloud" / "scan.laz").touch()

    state["project"]["cell_size"] = 0.002   # simulates picking "2 mm"
    toml_path = tmp_path / "t.toml"
    _write_toml(state, toml_path)

    # GUI's own reader
    assert _load_state_from_toml(toml_path)["project"]["cell_size"] == 0.002
    # cli.py's reader -- what `cloud2section run` actually uses
    assert load_project(toml_path).cell_size == 0.002
