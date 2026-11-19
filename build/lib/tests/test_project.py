"""TOML project loading and validation."""

import pytest

from cloud2section.project import (
    BUILTIN_TEMPLATE_SENTINEL, PlanDef, Project, SectionDef,
    bundled_template_path, compute_drawing_numbers,
    compute_drawing_numbers_from_lists, load_project,
)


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


def test_transparent_background_defaults_false(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, BASIC))
    assert proj.transparent_background is False


def test_transparent_background_parses_true(tmp_path):
    _touch_cloud(tmp_path)
    body = BASIC.replace('name = "Test"', 'name = "Test"\ntransparent_background = true')
    proj = load_project(_write(tmp_path, body))
    assert proj.transparent_background is True


def test_dark_background_defaults_false_when_opaque(tmp_path):
    """No transparent_background key -> opaque -> dark_background's own
    default stays False too (old dark-ink-on-white-paper behaviour,
    unaffected by v0.55.0's transparent-only default flip)."""
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, BASIC))
    assert proj.dark_background is False


def test_dark_background_defaults_true_when_transparent(tmp_path):
    """transparent_background = true with no explicit dark_background key
    -> dark_background defaults True (v0.55.0): only a transparent render
    is ever live-retinted by ScanArcLightDark.FCMacro, and that macro can
    only brighten an already-white-baked image."""
    _touch_cloud(tmp_path)
    body = BASIC.replace('name = "Test"', 'name = "Test"\ntransparent_background = true')
    proj = load_project(_write(tmp_path, body))
    assert proj.dark_background is True


def test_dark_background_explicit_false_overrides_transparent_default(tmp_path):
    _touch_cloud(tmp_path)
    body = BASIC.replace(
        'name = "Test"',
        'name = "Test"\ntransparent_background = true\ndark_background = false',
    )
    proj = load_project(_write(tmp_path, body))
    assert proj.dark_background is False


def test_dark_background_explicit_true_overrides_opaque_default(tmp_path):
    _touch_cloud(tmp_path)
    body = BASIC.replace('name = "Test"', 'name = "Test"\ndark_background = true')
    proj = load_project(_write(tmp_path, body))
    assert proj.dark_background is True


def test_tile_big_png_defaults_false(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, BASIC))
    assert proj.tile_big_png is False


def test_tile_big_png_parses_true(tmp_path):
    _touch_cloud(tmp_path)
    body = BASIC.replace('name = "Test"', 'name = "Test"\ntile_big_png = true')
    proj = load_project(_write(tmp_path, body))
    assert proj.tile_big_png is True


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


def test_plan_region_roundtrips(tmp_path):
    proj = load_project(_write(tmp_path, """
[project]
name = "x"
[[clouds]]
name = "a"
path = "a.laz"
[[plans]]
name = "EG"
z_bottom = 0.0
z_top = 3.0

[[plans.regions]]
name = "wing_a"
points = [[1.0, 2.0], [5.0, 8.0]]
z_bottom = 0.0
z_top = 3.5
"""))
    plan = proj.plans[0]
    assert len(plan.regions) == 1
    r = plan.regions[0]
    assert r.name == "wing_a"
    assert r.points == [[1.0, 2.0], [5.0, 8.0]]
    assert (r.z_bottom, r.z_top) == (0.0, 3.5)
    assert r.angle_deg == 0.0   # absent from TOML -- defaults axis-aligned


def test_plan_region_angle_deg_roundtrips(tmp_path):
    proj = load_project(_write(tmp_path, """
[project]
name = "x"
[[clouds]]
name = "a"
path = "a.laz"
[[plans]]
name = "EG"
z_bottom = 0.0
z_top = 3.0

[[plans.regions]]
name = "wing_a"
points = [[1.0, 2.0], [5.0, 8.0]]
z_bottom = 0.0
z_top = 3.5
angle_deg = 15.5
"""))
    assert proj.plans[0].regions[0].angle_deg == pytest.approx(15.5)


def test_plan_without_regions_gets_empty_list(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, BASIC))
    assert proj.plans[0].regions == []


def test_inverted_plan_region_z_raises(tmp_path):
    with pytest.raises(ValueError, match="wing_a.*z_bottom"):
        load_project(_write(tmp_path, """
[project]
name = "x"
[[clouds]]
name = "a"
path = "a.laz"
[[plans]]
name = "EG"
z_bottom = 0.0
z_top = 3.0

[[plans.regions]]
name = "wing_a"
points = [[1.0, 2.0], [5.0, 8.0]]
z_bottom = 3.5
z_top = 0.0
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


# ── compute_drawing_numbers ─────────────────────────────────────────────────

def _proj(facades=(), sections=(), plans=()):
    return Project(
        name="P", clouds=[], output_dir=None,
        cell_size=0.005, slab_depth=0.3, n_voxel_layers=64,
        facades=list(facades), sections=list(sections), plans=list(plans),
    )


def _sec(name, included, number=None):
    return SectionDef(name=name, points=[[0.0, 0.0], [1.0, 0.0]],
                       include_layout=included, drawing_number=number)


def _plan(name, included, number=None):
    return PlanDef(name=name, z_bottom=0.0, z_top=1.0,
                    include_layout=included, drawing_number=number)


def test_included_elements_get_sequential_100_200_300():
    proj = _proj(
        facades=[_sec("f1", True), _sec("f2", True)],
        sections=[_sec("s1", True)],
        plans=[_plan("p1", True)],
    )
    numbers = compute_drawing_numbers(proj)
    assert numbers["plan"]["p1"] == 100
    assert numbers["facade"]["f1"] == 200 and numbers["facade"]["f2"] == 201
    assert numbers["section"]["s1"] == 300


def test_excluded_elements_share_a_900_range_in_render_order():
    proj = _proj(
        facades=[_sec("f1", False), _sec("f2", True)],
        sections=[_sec("s1", False)],
        plans=[_plan("p1", False)],
    )
    numbers = compute_drawing_numbers(proj)
    assert numbers["facade"]["f2"] == 200          # included, unaffected by excluded siblings
    # 900+ range walked in facade -> section -> plan order (cli.py's job order)
    assert numbers["facade"]["f1"] == 900
    assert numbers["section"]["s1"] == 901
    assert numbers["plan"]["p1"] == 902


def test_excluded_numbers_never_collide_with_included_ranges():
    proj = _proj(
        facades=[_sec(f"f{i}", True) for i in range(5)] + [_sec("fx", False)],
    )
    numbers = compute_drawing_numbers(proj)
    assert numbers["facade"]["fx"] == 900
    assert set(numbers["facade"].values()) == {200, 201, 202, 203, 204, 900}


def test_reorder_changes_numbers_deterministically():
    proj_a = _proj(facades=[_sec("f1", True), _sec("f2", True)])
    proj_b = _proj(facades=[_sec("f2", True), _sec("f1", True)])   # reordered
    assert compute_drawing_numbers(proj_a)["facade"] == {"f1": 200, "f2": 201}
    assert compute_drawing_numbers(proj_b)["facade"] == {"f2": 200, "f1": 201}


def test_from_lists_matches_project_version():
    proj = _proj(
        facades=[_sec("f1", True), _sec("f2", False)],
        sections=[_sec("s1", True)],
        plans=[_plan("p1", False)],
    )
    assert compute_drawing_numbers_from_lists(
        plans=[("p1", False, None)],
        facades=[("f1", True, None), ("f2", False, None)],
        sections=[("s1", True, None)],
    ) == compute_drawing_numbers(proj)


def test_explicit_drawing_number_overrides_auto_assignment():
    proj = _proj(
        facades=[_sec("f1", True, number=210), _sec("f2", True), _sec("f3", True)],
    )
    numbers = compute_drawing_numbers(proj)
    # f1's override is used verbatim; f2/f3 still get the next auto values --
    # the auto counter only advances for elements left on auto, so f2/f3 are
    # unaffected by f1's override even though it isn't in their range.
    assert numbers["facade"] == {"f1": 210, "f2": 200, "f3": 201}


def test_explicit_drawing_number_overrides_the_900_shelf_too():
    proj = _proj(
        facades=[_sec("f1", False, number=250), _sec("f2", False)],
    )
    numbers = compute_drawing_numbers(proj)
    assert numbers["facade"] == {"f1": 250, "f2": 900}


# ── page_template / built-in template sentinel ──────────────────────────────

def test_page_template_unset_stays_none(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, BASIC))
    assert proj.page_template is None


def test_page_template_legacy_custom_path_resolves_to_bundled(tmp_path):
    """A project-local custom template path is no longer supported --
    ANY truthy page_template, including a legacy custom path from an
    older TOML, is just an on/off switch now; the actual template always
    comes from bundled_template_path(paper_size), never the stored path's
    content."""
    _touch_cloud(tmp_path)
    (tmp_path / "tpl.svg").write_text("<svg/>", encoding="utf-8")
    body = BASIC.replace('name = "Test"', 'name = "Test"\npage_template = "tpl.svg"')
    proj = load_project(_write(tmp_path, body))
    assert proj.page_template == bundled_template_path()
    assert proj.page_template != (tmp_path / "tpl.svg").resolve()


def test_page_template_builtin_sentinel_resolves_to_bundled_resource(tmp_path):
    _touch_cloud(tmp_path)
    body = BASIC.replace(
        'name = "Test"', f'name = "Test"\npage_template = "{BUILTIN_TEMPLATE_SENTINEL}"'
    )
    proj = load_project(_write(tmp_path, body))
    assert proj.page_template == bundled_template_path()
    assert proj.page_template.is_file()


def test_paper_size_defaults_to_a3(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, BASIC))
    assert proj.paper_size == "A3"


def test_paper_size_a1_selects_bundled_a1_template(tmp_path):
    _touch_cloud(tmp_path)
    body = BASIC.replace(
        'name = "Test"',
        f'name = "Test"\npage_template = "{BUILTIN_TEMPLATE_SENTINEL}"\npaper_size = "A1"',
    )
    proj = load_project(_write(tmp_path, body))
    assert proj.paper_size == "A1"
    assert proj.page_template == bundled_template_path("A1")
    assert proj.page_template != bundled_template_path("A3")
    assert proj.page_template.is_file()


# ── LV95 origin / elevation / north fields ──────────────────────────────────

def test_georeference_fields_default_unset(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, BASIC))
    assert proj.origin_e is None and proj.origin_n is None
    assert proj.origin_elevation is None
    assert proj.north_deg == 0.0


def test_georeference_fields_parse(tmp_path):
    _touch_cloud(tmp_path)
    proj = load_project(_write(tmp_path, """
[project]
name = "Test"
origin_e = 2600123.5
origin_n = 1200456.25
origin_elevation = 456.2
north_deg = 12.5

[[clouds]]
name = "lidar"
path = "cloud/scan.laz"
"""))
    assert proj.origin_e == pytest.approx(2600123.5)
    assert proj.origin_n == pytest.approx(1200456.25)
    assert proj.origin_elevation == pytest.approx(456.2)
    assert proj.north_deg == pytest.approx(12.5)


def test_origin_text_lines_formatting():
    from types import SimpleNamespace
    from cloud2section.project import origin_text_lines, z0_altitude_text

    proj = SimpleNamespace(origin_e=2753295.017, origin_n=1179893.654,
                           origin_elevation=597.223)
    assert origin_text_lines(proj) == [
        "E 2'753'295.02", "N 1'179'893.65", "+/- 0.00 = 597.223 m ü. M.",
    ]
    # up to 3 decimals; only trailing zeros are stripped
    for alt, expected in ((600.0, "600"), (600.540, "600.54"),
                          (600.543, "600.543"), (600.5, "600.5")):
        proj = SimpleNamespace(origin_e=None, origin_n=None,
                               origin_elevation=alt)
        assert origin_text_lines(proj) == [f"+/- 0.00 = {expected} m ü. M."]
        assert z0_altitude_text(proj) == f"+/- 0.00 = {expected} m ü. M."
    # nothing set -> no annotation at all
    empty = SimpleNamespace(origin_e=None, origin_n=None, origin_elevation=None)
    assert origin_text_lines(empty) == []
    assert z0_altitude_text(empty) is None


def test_duplicate_names_across_kinds_and_ident_collisions():
    from cloud2section.project import duplicate_names
    groups = duplicate_names([
        ("facade", "nord"), ("plan", "EG"), ("section", "EG"),
        ("plan", "1. OG"), ("plan", "1 OG"), ("facade", "sud"),
    ])
    # Same name across kinds collides (shared PNG/FreeCAD namespace), and
    # names equal after FreeCAD's alphanumerics-only sanitising do too.
    assert groups == [[("plan", "EG"), ("section", "EG")],
                      [("plan", "1. OG"), ("plan", "1 OG")]]
    assert duplicate_names([("facade", "a"), ("plan", "b")]) == []


def test_building_field_loads_per_element(tmp_path):
    _touch_cloud(tmp_path)
    body = BASIC.replace('name = "nord"\n', 'name = "nord"\nbuilding = "Haus A"\n')
    proj = load_project(_write(tmp_path, body))
    assert proj.facades[0].building == "Haus A"
    assert proj.sections[0].building == ""
