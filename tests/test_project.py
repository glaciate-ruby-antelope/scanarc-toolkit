"""TOML project loading and validation."""

import pytest

from cloud2section.project import load_project


def _write(tmp_path, body: str):
    p = tmp_path / "proj.toml"
    p.write_text(body, encoding="utf-8")
    return p


def _touch_cloud(tmp_path, name="scan.laz"):
    (tmp_path / "cloud").mkdir(exist_ok=True)
    f = tmp_path / "cloud" / name
    f.write_bytes(b"")
    return f


BASIC = """
[project]
name = "Test"

[[clouds]]
name = "lidar"
path = "cloud/scan.laz"

[[facades]]
name = "nord"
points = [[0.0, 0.0], [10.0, 0.0]]

[[sections]]
name = "AA"
points = [[5.0, 0.0], [5.0, 12.0]]
w_back = 0.1

[[plans]]
name = "EG"
z_bottom = -0.1
z_top = 1.2
clouds = ["lidar"]
"""


def test_load_basic_project(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, BASIC))
    assert proj.name == "Test"
    assert [c.name for c in proj.clouds] == ["lidar"]
    assert proj.clouds[0].path == tmp_path / "cloud" / "scan.laz"
    assert proj.facades[0].points == [[0.0, 0.0], [10.0, 0.0]]
    assert proj.sections[0].w_back == 0.1
    assert proj.plans[0].clouds == ["lidar"]
    # Absent cloud_point_sizes stays None (no overrides).
    assert proj.facades[0].cloud_point_sizes is None
    assert proj.plans[0].cloud_point_sizes is None
    # Documented defaults
    assert proj.cell_size == 0.005
    assert proj.n_voxel_layers == 64
    assert proj.padding == 0.0
    assert proj.render_mode == "xray"


def test_cloud_point_sizes_roundtrip(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, """
[project]
name = "Test"
[[clouds]]
name = "lidar"
path = "cloud/scan.laz"
[[facades]]
name = "nord"
points = [[0.0, 0.0], [10.0, 0.0]]
cloud_point_sizes = { lidar = 3 }
[[plans]]
name = "EG"
z_bottom = -0.1
z_top = 1.2
cloud_point_sizes = { lidar = 5 }
"""))
    assert proj.facades[0].cloud_point_sizes == {"lidar": 3}
    assert proj.plans[0].cloud_point_sizes == {"lidar": 5}


def test_cloud_point_sizes_unknown_cloud_raises(tmp_path):
    _touch_cloud(tmp_path)
    with pytest.raises(ValueError, match="cloud_point_sizes references unknown"):
        load_project(_write(tmp_path, """
[project]
name = "Test"
[[clouds]]
name = "lidar"
path = "cloud/scan.laz"
[[facades]]
name = "nord"
points = [[0.0, 0.0], [10.0, 0.0]]
cloud_point_sizes = { nope = 3 }
"""))


def test_cloud_point_sizes_empty_table_raises(tmp_path):
    _touch_cloud(tmp_path)
    with pytest.raises(ValueError, match="non-empty table"):
        load_project(_write(tmp_path, """
[project]
name = "Test"
[[clouds]]
name = "lidar"
path = "cloud/scan.laz"
[[facades]]
name = "nord"
points = [[0.0, 0.0], [10.0, 0.0]]
cloud_point_sizes = {}
"""))


def test_cloud_point_sizes_below_one_raises(tmp_path):
    _touch_cloud(tmp_path)
    with pytest.raises(ValueError, match=">= 1 px"):
        load_project(_write(tmp_path, """
[project]
name = "Test"
[[clouds]]
name = "lidar"
path = "cloud/scan.laz"
[[facades]]
name = "nord"
points = [[0.0, 0.0], [10.0, 0.0]]
cloud_point_sizes = { lidar = 0 }
"""))


def test_legacy_las_file_synthesizes_cloud(tmp_path):
    _touch_cloud(tmp_path, "old.e57")
    proj = load_project(_write(tmp_path, """
[project]
name = "Legacy"
las_file = "cloud/old.e57"
"""))
    # Auto-derived cloud names keep the extension (see CLAUDE.md).
    assert [c.name for c in proj.clouds] == ["old.e57"]


def test_no_clouds_raises(tmp_path):
    with pytest.raises(ValueError, match="no point clouds"):
        load_project(_write(tmp_path, '[project]\nname = "x"\n'))


def test_duplicate_cloud_names_raise(tmp_path):
    with pytest.raises(ValueError, match="Duplicate cloud names"):
        load_project(_write(tmp_path, """
[project]
name = "x"
[[clouds]]
name = "a"
path = "a.laz"
[[clouds]]
name = "a"
path = "b.laz"
"""))


def test_unknown_cloud_reference_raises(tmp_path):
    with pytest.raises(ValueError, match="unknown cloud"):
        load_project(_write(tmp_path, """
[project]
name = "x"
[[clouds]]
name = "a"
path = "a.laz"
[[plans]]
name = "p"
z_bottom = 0.0
z_top = 1.0
clouds = ["nope"]
"""))


def test_unsupported_cloud_format_raises(tmp_path):
    with pytest.raises(ValueError, match="unsupported point cloud format"):
        load_project(_write(tmp_path, """
[project]
name = "x"
[[clouds]]
name = "a"
path = "a.xyz"
"""))


def test_inverted_plan_z_raises(tmp_path):
    with pytest.raises(ValueError, match="z_bottom"):
        load_project(_write(tmp_path, """
[project]
name = "x"
[[clouds]]
name = "a"
path = "a.laz"
[[plans]]
name = "p"
z_bottom = 2.0
z_top = 1.0
"""))


def test_bad_section_points_raise(tmp_path):
    with pytest.raises(ValueError, match="exactly 2 points"):
        load_project(_write(tmp_path, """
[project]
name = "x"
[[clouds]]
name = "a"
path = "a.laz"
[[facades]]
name = "f"
points = [[0.0, 0.0]]
"""))
