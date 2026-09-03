"""Georeferenced-cloud auto-detection + the world->local transform baked
into raw cloud coordinates at load time (project.is_georeferenced /
resolve_world_transform, cli._apply_transform/_cloud_bbox), and the sign
identity tying geometry.alignment_angle_deg's "Align to building axes"
pick to freecad_macro._north_symbol's `-north_deg` arrow rotation and
ifc_export._georeference's `TrueNorth = (sin theta, cos theta)` formula --
see CLAUDE.md's Georeference section and geometry.alignment_angle_deg's
docstring for the derivation this test suite pins."""

import math

import numpy as np
import pytest

from cloud2section.geometry import alignment_angle_deg, define_vertical_plane
from cloud2section.project import Transform, is_georeferenced, resolve_world_transform


# ── is_georeferenced ─────────────────────────────────────────────────────────

class TestIsGeoreferenced:
    def test_bbox_containing_origin_is_not_georeferenced(self):
        # A door-threshold-origin project: cloud spans roughly -10..10 in
        # both axes, comfortably containing (0, 0).
        assert is_georeferenced((-10.0, -10.0, 10.0, 10.0)) is False

    def test_lv95_scale_bbox_is_georeferenced(self):
        # Real CH1903+/LV95 magnitudes: E ~2.6e6, N ~1.2e6 -- nowhere near
        # the origin.
        assert is_georeferenced((2_683_400.0, 1_247_800.0, 2_683_460.0, 1_247_850.0)) is True

    def test_bbox_just_outside_tolerance_is_georeferenced(self):
        assert is_georeferenced((2000.0, 2000.0, 3000.0, 3000.0), tol_m=1000.0) is True

    def test_bbox_within_tolerance_is_not_georeferenced(self):
        assert is_georeferenced((500.0, 500.0, 900.0, 900.0), tol_m=1000.0) is False

    def test_none_bbox_is_not_georeferenced(self):
        # Safe default: never silently mis-translate a cloud whose bbox
        # couldn't be determined (see _cloud_bbox's best-effort contract).
        assert is_georeferenced(None) is False


# ── resolve_world_transform ──────────────────────────────────────────────────

class _FakeProj:
    def __init__(self, origin_e=None, origin_n=None, origin_elevation=None, north_deg=0.0):
        self.origin_e = origin_e
        self.origin_n = origin_n
        self.origin_elevation = origin_elevation
        self.north_deg = north_deg


class TestResolveWorldTransform:
    def test_not_georeferenced_never_translates_even_with_origin_set(self):
        # Backward compat: a door-threshold project that also happens to
        # carry origin_e/n as pure annotation (today's existing use) must
        # get translate=(0,0,0) regardless of those values.
        proj = _FakeProj(origin_e=2_683_400.0, origin_n=1_247_800.0, origin_elevation=456.2)
        t = resolve_world_transform(proj, georeferenced=False)
        assert t.translate == (0.0, 0.0, 0.0)

    def test_georeferenced_translates_by_negated_origin(self):
        proj = _FakeProj(origin_e=2_683_400.0, origin_n=1_247_800.0, origin_elevation=456.2)
        t = resolve_world_transform(proj, georeferenced=True)
        assert t.translate == (-2_683_400.0, -1_247_800.0, -456.2)

    def test_georeferenced_with_missing_fields_defaults_to_zero(self):
        proj = _FakeProj(origin_e=100.0, origin_n=None, origin_elevation=None)
        t = resolve_world_transform(proj, georeferenced=True)
        assert t.translate == (-100.0, 0.0, 0.0)

    def test_rotation_applies_in_both_cases(self):
        for georeferenced in (True, False):
            proj = _FakeProj(north_deg=12.5)
            t = resolve_world_transform(proj, georeferenced=georeferenced)
            assert t.rotate_ccw_deg == pytest.approx(-12.5)

    def test_zero_north_deg_is_identity_rotation(self):
        proj = _FakeProj()
        t = resolve_world_transform(proj, georeferenced=False)
        assert t.is_identity


# ── cli._apply_transform ─────────────────────────────────────────────────────

class TestApplyTransform:
    def test_identity_or_none_is_a_true_noop(self):
        from cloud2section.cli import _apply_transform
        xyz = np.array([[1.0, 2.0, 3.0]])
        assert _apply_transform(xyz, None) is xyz
        assert _apply_transform(xyz, Transform()) is xyz

    def test_translate_only(self):
        from cloud2section.cli import _apply_transform
        xyz = np.array([[2_683_400.0, 1_247_800.0, 456.2]])
        t = Transform(translate=(-2_683_400.0, -1_247_800.0, -456.2), rotate_ccw_deg=0.0)
        out = _apply_transform(xyz.copy(), t)
        assert np.allclose(out, [[0.0, 0.0, 0.0]])

    def test_translate_then_rotate_90ccw(self):
        from cloud2section.cli import _apply_transform
        # A point at local +X after translation, rotated 90 deg CCW, lands
        # on +Y -- translate happens BEFORE rotate (see Transform's docstring).
        xyz = np.array([[11.0, 0.0, 0.0]])
        t = Transform(translate=(-1.0, 0.0, 0.0), rotate_ccw_deg=90.0)
        out = _apply_transform(xyz, t)
        assert np.allclose(out, [[0.0, 10.0, 0.0]], atol=1e-9)


# ── cli._cloud_bbox ───────────────────────────────────────────────────────────

class TestCloudBbox:
    def test_las_header_bbox(self, tmp_path):
        from cloud2section.cli import _cloud_bbox
        import laspy
        las = laspy.create(point_format=0, file_version="1.2")
        las.x = np.array([2_683_400.0, 2_683_460.0])
        las.y = np.array([1_247_800.0, 1_247_850.0])
        las.z = np.array([450.0, 460.0])
        path = tmp_path / "geo.laz"
        las.write(str(path))

        bbox = _cloud_bbox(path)
        assert bbox is not None
        x_min, y_min, x_max, y_max = bbox
        assert x_min == pytest.approx(2_683_400.0, abs=0.5)
        assert x_max == pytest.approx(2_683_460.0, abs=0.5)
        assert y_min == pytest.approx(1_247_800.0, abs=0.5)
        assert y_max == pytest.approx(1_247_850.0, abs=0.5)

    def test_las_local_scale_bbox_not_georeferenced(self, tmp_path):
        from cloud2section.cli import _cloud_bbox
        import laspy
        las = laspy.create(point_format=0, file_version="1.2")
        las.x = np.array([-5.0, 5.0])
        las.y = np.array([-5.0, 5.0])
        las.z = np.array([0.0, 3.0])
        path = tmp_path / "local.laz"
        las.write(str(path))

        bbox = _cloud_bbox(path)
        assert is_georeferenced(bbox) is False

    def test_e57_without_cartesian_bounds_falls_back_to_chunk_sample(self, tmp_path):
        """write_scan_raw (used by the E57 synthetic-file tests elsewhere in
        this suite) doesn't populate the optional cartesianBounds header
        element -- _cloud_bbox must fall back to sampling the first chunk
        rather than returning None (see its docstring)."""
        from cloud2section.cli import _cloud_bbox
        import pye57
        e57 = pye57.E57(str(tmp_path / "geo.e57"), mode="w")
        n = 20
        x = np.linspace(2_683_400.0, 2_683_460.0, n)
        y = np.linspace(1_247_800.0, 1_247_850.0, n)
        z = np.zeros(n)
        e57.write_scan_raw({"cartesianX": x, "cartesianY": y, "cartesianZ": z})
        e57.close()

        bbox = _cloud_bbox(tmp_path / "geo.e57")
        assert bbox is not None
        assert is_georeferenced(bbox) is True


# ── geometry.alignment_angle_deg + the north_deg sign identity ──────────────

class TestAlignmentAngleSignIdentity:
    """Pins the identity documented in geometry.alignment_angle_deg's
    docstring: the SAME angle that (a) alignment_angle_deg returns from a
    raw-frame facade pick, and that (b) becomes north_deg, and that (c) is
    the rotation cli._apply_transform actually applies to the cloud (as
    -north_deg, via project.resolve_world_transform) -- must simultaneously
    make the picked edge axis-parallel AND keep the true-north arrow
    formulas (freecad_macro._north_symbol's `-north_deg` CCW rotation,
    ifc_export._georeference's `TrueNorth = (sin theta, cos theta)`)
    pointing at the same real-world direction as before the rotation.

    A future edit that flips a sign in alignment_angle_deg or
    resolve_world_transform breaks this test even though the picked edge
    might still LOOK axis-aligned on screen -- see the "off-by-sign... would
    still look orthogonal" warning in CLAUDE.md/the design plan.

    Each test below cross-checks alignment_angle_deg's output against a
    value derived a DIFFERENT way (independent trigonometry, or the
    production cli._apply_transform applied to real coordinates) -- never
    against a hand-rolled reimplementation of the same rotation formula the
    function under test already uses, which would pass even if BOTH sides
    were wrong the same way (e.g. `alignment_angle_deg` returning the
    negated angle)."""

    @pytest.mark.parametrize("bearing_deg", [0.0, 30.0, 60.0, 120.0, -40.0, 179.0])
    def test_known_bearing_produces_the_expected_angle(self, bearing_deg):
        """Independent derivation, no cli/geometry rotation code involved:
        in the raw frame, +Y is true north, so a wall at compass bearing
        `bearing_deg` (clockwise from north) points along
        (sin(bearing), cos(bearing)) by the textbook bearing formula.
        `facade_alpha_degrees`'s CCW-from-+X convention gives
        atan2(cos(bearing), sin(bearing)) == 90 - bearing for that same
        vector (a fixed trig identity, not something either function
        computes) -- so alignment_angle_deg must return exactly that,
        independent of how it's implemented internally."""
        rad = math.radians(bearing_deg)
        p1 = [0.0, 0.0]
        p2 = [10.0 * math.sin(rad), 10.0 * math.cos(rad)]
        angle = alignment_angle_deg(p1, p2)
        expected = 90.0 - bearing_deg
        # Compare via sin/cos, not the raw degree value, so the line's
        # direction-independent +/-180 ambiguity (p1->p2 vs p2->p1, which
        # alignment_angle_deg does NOT resolve on its own) doesn't fail an
        # otherwise-correct result.
        assert math.cos(math.radians(angle - expected)) == pytest.approx(1.0, abs=1e-9)

    @pytest.mark.parametrize("angle_deg", [0.0, 12.5, 37.0, -25.0, 90.0, 179.9])
    def test_true_north_vector_survives_apply_transform_matching_ifc_formula(self, angle_deg):
        """Different code path than the arrow/IFC formula: run the ACTUAL
        production cli._apply_transform on the real raw true-north vector
        (0, 1) with the transform resolve_world_transform derives from this
        north_deg, and check the result against ifc_export._georeference's
        independently-defined TrueNorth = (sin(theta), cos(theta)) formula.
        A sign error in resolve_world_transform's `-proj.north_deg` (not
        alignment_angle_deg -- that's not involved here at all) would show
        up here even though it's invisible to a test that only checks "some
        axis got aligned"."""
        from cloud2section.cli import _apply_transform
        t = resolve_world_transform(_FakeProj(north_deg=angle_deg), georeferenced=False)
        true_north_local = _apply_transform(
            np.array([[0.0, 1.0, 0.0]]), t,
        )[0, :2]

        theta = math.radians(angle_deg)
        expected = (math.sin(theta), math.cos(theta))   # ifc_export._georeference's formula
        assert tuple(true_north_local) == pytest.approx(expected, abs=1e-9)

    @pytest.mark.parametrize("bearing_deg", [10.0, 55.0, -70.0, 150.0])
    def test_end_to_end_wall_lands_on_the_correct_signed_axis(self, bearing_deg):
        """The full chain, using only production functions: a wall at a
        known compass bearing -> alignment_angle_deg -> resolve_world_transform
        -> cli._apply_transform on the wall's own raw endpoints. Must land
        with p2 in the SAME signed direction as p1->p2 originally pointed
        (a specific axis+sign, not just "some axis" -- a mirrored/negated
        rotation would also produce an axis-parallel result and pass a
        weaker check)."""
        from cloud2section.cli import _apply_transform
        rad = math.radians(bearing_deg)
        p1_raw = np.array([0.0, 0.0, 0.0])
        p2_raw = np.array([10.0 * math.sin(rad), 10.0 * math.cos(rad), 0.0])

        angle = alignment_angle_deg(list(p1_raw[:2]), list(p2_raw[:2]))
        t = resolve_world_transform(_FakeProj(north_deg=angle), georeferenced=False)
        pts_local = _apply_transform(np.stack([p1_raw, p2_raw]), t)
        direction = pts_local[1] - pts_local[0]

        # The pre-transform bearing vector (sin, cos, 0) rotated by
        # t.rotate_ccw_deg CCW about +Z lands on the SAME signed local axis
        # every time (never the mirror image) -- assert against that
        # directly computed expectation, independent of alignment_angle_deg.
        rho = math.radians(t.rotate_ccw_deg)
        c, s = math.cos(rho), math.sin(rho)
        expected_dir = np.array([
            c * p2_raw[0] - s * p2_raw[1], s * p2_raw[0] + c * p2_raw[1], 0.0,
        ])
        assert np.allclose(direction, expected_dir, atol=1e-9)
        assert min(abs(direction[0]), abs(direction[1])) == pytest.approx(0.0, abs=1e-7)


class TestInvertTransformXY:
    """project.invert_transform_xy is the one piece of new math with no
    coverage anywhere else -- gui.MainWindow._on_orientation_drawn uses it
    to convert an "Align to Building Axes" pick (made on the currently
    displayed, already-transformed preview) back to the raw frame
    alignment_angle_deg expects, and a bug here breaks re-alignment
    silently (the picked edge would still look fine on screen)."""

    def test_round_trip_with_nonzero_translate_and_rotation(self):
        from cloud2section.cli import _apply_transform
        from cloud2section.project import invert_transform_xy
        t = Transform(translate=(-2_683_400.0, -1_247_800.0, -450.0), rotate_ccw_deg=37.0)
        raw = np.array([[2_683_410.0, 1_247_815.0, 452.0]])
        local = _apply_transform(raw.copy(), t)

        back = invert_transform_xy(list(local[0, :2]), t)
        assert back == pytest.approx([raw[0, 0], raw[0, 1]], abs=1e-6)

    def test_identity_transform_is_a_noop(self):
        from cloud2section.project import invert_transform_xy
        t = Transform()
        assert invert_transform_xy([3.0, -4.0], t) == pytest.approx([3.0, -4.0])


class TestRealignmentIsIdempotent:
    """Picking the SAME (now axis-aligned) wall a second time, after a first
    "Align to Building Axes" pass, must reproduce the same north_deg -- this
    is what the compose-through-invert_transform_xy design (rather than
    "only works once from a fresh load") is FOR. Exercises the exact chain
    gui.MainWindow._on_orientation_drawn runs, without Qt: invert_transform_xy
    then alignment_angle_deg, against a transform built from the previous
    pick's own output."""

    @pytest.mark.parametrize("bearing_deg", [15.0, 48.0, -62.0])
    def test_second_pick_on_the_aligned_wall_reproduces_north_deg(self, bearing_deg):
        from cloud2section.cli import _apply_transform
        from cloud2section.project import invert_transform_xy

        rad = math.radians(bearing_deg)
        p1_raw = [0.0, 0.0]
        p2_raw = [10.0 * math.sin(rad), 10.0 * math.cos(rad)]

        # First pick: current transform is identity (fresh load).
        angle_1 = alignment_angle_deg(
            invert_transform_xy(p1_raw, Transform()),
            invert_transform_xy(p2_raw, Transform()),
        )
        t1 = resolve_world_transform(_FakeProj(north_deg=angle_1), georeferenced=False)

        # The same wall, as it now appears in the rotated local frame.
        pts_local = _apply_transform(
            np.array([[p1_raw[0], p1_raw[1], 0.0], [p2_raw[0], p2_raw[1], 0.0]]), t1,
        )

        # Second pick, on that local-frame wall, composed through t1.
        angle_2 = alignment_angle_deg(
            invert_transform_xy(list(pts_local[0, :2]), t1),
            invert_transform_xy(list(pts_local[1, :2]), t1),
        )

        assert angle_2 == pytest.approx(angle_1, abs=1e-7)
