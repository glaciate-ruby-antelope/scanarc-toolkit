"""Georeferenced-cloud auto-detection + the world->local transform baked
into raw cloud coordinates at load time (project.is_georeferenced /
resolve_world_transform, cli._apply_transform/_cloud_bbox), and the sign
identity tying the "Align to Building Axes" drag handle
(geometry.align_handle_angle_deg) to freecad_macro._north_symbol's
`-north_deg` arrow rotation and ifc_export._georeference's
`TrueNorth = (sin theta, cos theta)` formula -- see CLAUDE.md's
Georeference section and geometry.py's "Align to Building Axes handle"
section for the derivation this test suite pins."""

import math
from pathlib import Path

import numpy as np
import pytest

from cloud2section.geometry import align_handle_angle_deg, align_handle_offset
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

    def test_e57_posed_scan_uses_global_not_local_cartesian_bounds(self, tmp_path):
        """Regression test for a real reported bug (a genuine Cyclone
        Register 360 CH1903+/LV95 "geo" export, confirmed against the actual
        file): a POSED e57 scan's declared cartesianBounds is in the scan's
        own LOCAL sensor frame -- BEFORE header.rotation/translation are
        applied -- exactly like cartesianX/Y/Z themselves. A scan posed into
        LV95 (a real ~2.68e6/1.25e6 m translation) has a pre-pose local bbox
        of only a few dozen metres, which used to make an LV95-scale cloud
        look local-scale and silently skip the origin translation while
        STILL applying north_deg's rotation to the still-raw LV95-magnitude
        points -- corrupting the float32 preview/render (see
        _apply_transform's precision note). _cloud_bbox must run the
        declared bounds' 8 corners through the same to_global every actual
        point read goes through, not trust the raw header numbers.

        write_scan_raw's own default behaviour already applies to_global
        when writing cartesianBounds (unlike the real-world files that
        exposed this bug) -- passing an explicit `scan_header` with
        un-transformed xMinimum/etc. reproduces the LOCAL-bounds file shape
        actually seen in practice."""
        from types import SimpleNamespace
        from cloud2section.cli import _cloud_bbox
        import pye57

        n = 20
        x = np.linspace(-30.0, 30.0, n)
        y = np.linspace(-20.0, 20.0, n)
        z = np.zeros(n)
        rotation = np.array([1.0, 0.0, 0.0, 0.0])   # identity quaternion
        translation = np.array([2_683_400.0, 1_247_800.0, 450.0])
        local_bounds = SimpleNamespace(
            xMinimum=-30.0, xMaximum=30.0,
            yMinimum=-20.0, yMaximum=20.0,
            zMinimum=-2.0, zMaximum=5.0,
        )
        path = tmp_path / "posed_geo.e57"
        e57 = pye57.E57(str(path), mode="w")
        e57.write_scan_raw(
            {"cartesianX": x, "cartesianY": y, "cartesianZ": z},
            rotation=rotation, translation=translation, scan_header=local_bounds,
        )
        e57.close()

        bbox = _cloud_bbox(path)
        assert bbox is not None
        x_min, y_min, x_max, y_max = bbox
        # Must be the GLOBAL (post-pose) bbox, not the local -30..30/-20..20
        # one declared in the header.
        assert x_min == pytest.approx(2_683_370.0, abs=1.0)
        assert x_max == pytest.approx(2_683_430.0, abs=1.0)
        assert y_min == pytest.approx(1_247_780.0, abs=1.0)
        assert y_max == pytest.approx(1_247_820.0, abs=1.0)
        assert is_georeferenced(bbox) is True

    def test_e57_posed_scan_with_rotation_widens_bbox_correctly(self, tmp_path):
        """A pure translation (the test above) can't distinguish "transform
        the 8 corners through to_global" from a broken shortcut that just
        ADDS translation to the untouched local bbox -- both give the same
        answer when the pose has no rotation. A 90-degree pose rotation
        about Z swaps the local bbox's X/Y extents onto the global frame's
        Y/X (local X width 60 -> global Y width 60, local Y width 40 ->
        global X width 40), which only the real corner transform gets
        right; a translate-only shortcut would keep the pre-rotation 60x40
        shape and just be wrong. Expected numbers below are cross-checked
        directly against pye57.E57.to_global, independent of _cloud_bbox."""
        from types import SimpleNamespace
        from cloud2section.cli import _cloud_bbox
        import pye57
        import math

        n = 20
        x = np.linspace(-30.0, 30.0, n)
        y = np.linspace(-20.0, 20.0, n)
        z = np.zeros(n)
        theta = math.radians(90.0)
        rotation = np.array([math.cos(theta / 2), 0.0, 0.0, math.sin(theta / 2)])
        translation = np.array([1000.0, 2000.0, 0.0])
        local_bounds = SimpleNamespace(
            xMinimum=-30.0, xMaximum=30.0,
            yMinimum=-20.0, yMaximum=20.0,
            zMinimum=-2.0, zMaximum=5.0,
        )
        path = tmp_path / "posed_rotated.e57"
        e57 = pye57.E57(str(path), mode="w")
        e57.write_scan_raw(
            {"cartesianX": x, "cartesianY": y, "cartesianZ": z},
            rotation=rotation, translation=translation, scan_header=local_bounds,
        )
        e57.close()

        bbox = _cloud_bbox(path)
        assert bbox is not None
        x_min, y_min, x_max, y_max = bbox
        assert (x_min, x_max) == pytest.approx((980.0, 1020.0), abs=1.0)
        assert (y_min, y_max) == pytest.approx((1970.0, 2030.0), abs=1.0)


class TestMergeCloudBboxes:
    """Regression test for a real reported bug: a multi-cloud project where
    ONE cloud's bbox couldn't be read used to silently void detection for
    the WHOLE project (falls back to "not georeferenced" -> no translation
    applied -> raw LV95-magnitude coordinates hit projection.py's float32
    cast -> vertical banding ("barcode") artifacts in the preview, with no
    error shown). A cloud whose bbox can't be read must be excluded from
    the merge, not treated as voiding it -- one confidently-read
    LV95-scale cloud is enough to detect the whole (aligned) project as
    georeferenced."""

    def test_one_unreadable_cloud_does_not_void_detection(self, tmp_path):
        from cloud2section.cli import _merge_cloud_bboxes
        import laspy
        las = laspy.create(point_format=0, file_version="1.2")
        las.x = np.array([2_683_400.0, 2_683_460.0])
        las.y = np.array([1_247_800.0, 1_247_850.0])
        las.z = np.array([450.0, 460.0])
        geo_path = tmp_path / "geo.laz"
        las.write(str(geo_path))

        missing_path = tmp_path / "does_not_exist.laz"   # _cloud_bbox -> None

        bbox = _merge_cloud_bboxes([geo_path, missing_path])
        assert bbox is not None
        assert is_georeferenced(bbox) is True

    def test_every_cloud_unreadable_returns_none(self, tmp_path):
        from cloud2section.cli import _merge_cloud_bboxes
        bbox = _merge_cloud_bboxes([
            tmp_path / "a.laz", tmp_path / "b.laz",
        ])
        assert bbox is None
        assert is_georeferenced(bbox) is False


class TestCloudFrameMismatch:
    """_cloud_frame_mismatch: catches a real user report -- importing one
    already-georeferenced (LV95) cloud alongside one plain local
    (door-threshold) cloud in the same project. `_merge_cloud_bboxes`
    unions bboxes before `is_georeferenced` ever runs, and a near-zero
    local bbox unioned with an LV95 one always CONTAINS the origin, so the
    union reads as NOT georeferenced and translation silently no-ops for
    every cloud -- surfaced only much later as projection.py's "Grid too
    large" once a reload hit the resulting LV95-to-local extent. This
    check runs BEFORE that union forms, comparing each cloud's OWN
    `is_georeferenced` verdict independently -- NOT an inter-cloud
    distance, which would false-positive on two real same-frame scans that
    simply sit far apart (a scanner's local frame can put its origin
    anywhere; see test_same_frame_clouds_far_apart_are_not_flagged and
    test_real_testproject_clouds_are_not_flagged below, the two cases an
    earlier distance-threshold version of this check got wrong)."""

    @staticmethod
    def _write_laz(path, xs, ys):
        import laspy
        las = laspy.create(point_format=0, file_version="1.2")
        las.x = np.array(xs)
        las.y = np.array(ys)
        las.z = np.zeros(len(xs))
        las.write(str(path))

    def test_mixed_georeferenced_and_local_cloud_is_flagged(self, tmp_path):
        from cloud2section.cli import _cloud_frame_mismatch
        geo_path = tmp_path / "geo.laz"
        local_path = tmp_path / "local.laz"
        self._write_laz(geo_path, [2_683_400.0, 2_683_460.0], [1_247_800.0, 1_247_850.0])
        self._write_laz(local_path, [-10.0, 10.0], [-5.0, 8.0])

        mismatch, bboxes = _cloud_frame_mismatch([geo_path, local_path])
        assert mismatch is not None
        assert "geo.laz" in mismatch and "local.laz" in mismatch
        assert str(geo_path) in bboxes and str(local_path) in bboxes

    def test_same_site_clouds_are_not_flagged(self, tmp_path):
        from cloud2section.cli import _cloud_frame_mismatch
        a_path = tmp_path / "a.laz"
        b_path = tmp_path / "b.laz"
        self._write_laz(a_path, [0.0, 20.0], [0.0, 15.0])
        self._write_laz(b_path, [5.0, 25.0], [5.0, 20.0])   # same site, offset scan

        mismatch, bboxes = _cloud_frame_mismatch([a_path, b_path])
        assert mismatch is None
        assert len(bboxes) == 2

    def test_same_frame_clouds_far_apart_are_not_flagged(self, tmp_path):
        """Two clouds can legitimately sit far apart in the SAME local
        frame (a scanner's own local zero can be anywhere) -- a distance
        threshold would wrongly flag this. Only a per-cloud georeferenced/
        not-georeferenced DISAGREEMENT should ever be flagged."""
        from cloud2section.cli import _cloud_frame_mismatch
        a_path = tmp_path / "a.laz"
        b_path = tmp_path / "b.laz"
        self._write_laz(a_path, [-13.0, 19.4], [-7.3, 19.4])   # near zero
        self._write_laz(b_path, [102.8, 128.9], [-52.1, -17.9])  # ~150 m out

        mismatch, bboxes = _cloud_frame_mismatch([a_path, b_path])
        assert mismatch is None
        assert len(bboxes) == 2

    def test_real_testproject_clouds_are_not_flagged(self):
        """Regression pin against this repo's own TestProject fixture
        clouds: all four are non-georeferenced but sit 100+ m apart in raw
        coordinates (confirmed via _cloud_bbox) -- exactly the shape an
        inter-cloud-distance check would have wrongly flagged."""
        from cloud2section.cli import _cloud_frame_mismatch
        project_dir = Path(__file__).resolve().parent.parent / "TestProject"
        paths = [
            project_dir / "House - Lidar.laz",
            project_dir / "Residual reflection and through glass.e57",
            project_dir / "Roof - Photogrammetry.laz",
            project_dir / "Scan data to keep.e57",
        ]
        if not all(p.exists() for p in paths):
            pytest.skip("TestProject fixture clouds not present in this checkout")

        mismatch, bboxes = _cloud_frame_mismatch(paths)
        assert mismatch is None
        assert len(bboxes) == 4

    def test_single_cloud_is_never_flagged(self, tmp_path):
        from cloud2section.cli import _cloud_frame_mismatch
        path = tmp_path / "only.laz"
        self._write_laz(path, [2_683_400.0, 2_683_460.0], [1_247_800.0, 1_247_850.0])

        mismatch, bboxes = _cloud_frame_mismatch([path])
        assert mismatch is None
        assert str(path) in bboxes

    def test_merge_cloud_bboxes_accepts_precomputed_bboxes(self, tmp_path):
        """The `bboxes` map _cloud_frame_mismatch returns must be directly
        reusable by _merge_cloud_bboxes -- gui._resolve_cloud_transform
        depends on this to avoid a second full pass over the same headers."""
        from cloud2section.cli import _cloud_frame_mismatch, _merge_cloud_bboxes
        a_path = tmp_path / "a.laz"
        b_path = tmp_path / "b.laz"
        self._write_laz(a_path, [0.0, 20.0], [0.0, 15.0])
        self._write_laz(b_path, [5.0, 25.0], [5.0, 20.0])

        _mismatch, bboxes = _cloud_frame_mismatch([a_path, b_path])
        merged_reused = _merge_cloud_bboxes([a_path, b_path], bboxes)
        merged_fresh = _merge_cloud_bboxes([a_path, b_path])
        assert merged_reused == merged_fresh

# ── "Align to Building Axes" handle: the north_deg sign identity ────────────

class TestAlignHandleSignIdentity:
    """Pins the identity documented in geometry.py's "Align to Building
    Axes handle" section: the drag handle's angle_deg (as read directly off
    a mouse drag via align_handle_angle_deg) can be written to `north_deg`
    with NO extra conversion, because the handle starts each align session
    at the CURRENT north_deg rather than 0 (see gui.MainWindow._apply_align
    -- `_align_start_angle`).

    The cross-check below never re-derives the claim by hand-rolling the
    same rotation formula the code under test already uses -- that would
    pass even if BOTH sides were wrong the same way. Instead it calls
    project.resolve_world_transform + cli._apply_transform TWICE, once for
    the align session's starting north_deg and once for the candidate
    handle_angle, and checks the two results agree with what
    canvas.TopViewCanvas.set_preview_rotation's live feedback claims will
    happen -- see its docstring for the same derivation, duplicated there
    only as a comment, never as a second implementation."""

    @pytest.mark.parametrize("start_deg,handle_deg", [
        (0.0, 0.0), (0.0, 30.0), (0.0, -40.0),
        (12.5, 12.5), (12.5, 47.0), (-60.0, 10.0), (170.0, -170.0),
    ])
    def test_rotating_the_old_local_content_by_delta_reproduces_the_new_transform(
        self, start_deg, handle_deg,
    ):
        from cloud2section.cli import _apply_transform

        raw = np.array([[3.0, -2.0, 0.0], [1.0, 5.0, 0.0]])   # 2 arbitrary points

        old_local = _apply_transform(
            raw.copy(),
            resolve_world_transform(_FakeProj(north_deg=start_deg), georeferenced=False),
        )
        new_local_actual = _apply_transform(
            raw.copy(),
            resolve_world_transform(_FakeProj(north_deg=handle_deg), georeferenced=False),
        )

        # canvas.TopViewCanvas.set_preview_rotation's claim: Qt
        # setRotation(delta) on the OLD pixmap, delta = handle_deg -
        # start_deg, visually reproduces the NEW local frame. That Qt
        # rotation corresponds to a WORLD CCW rotation of -delta applied to
        # the old local content (see its docstring) -- reproduce that here
        # with a plain rotation matrix, independent of both
        # _apply_transform and canvas.py.
        delta = handle_deg - start_deg
        rad = math.radians(-delta)
        c, s = math.cos(rad), math.sin(rad)
        rot = np.array([[c, -s], [s, c]])
        new_local_predicted = old_local.copy()
        new_local_predicted[:, :2] = old_local[:, :2] @ rot.T

        assert np.allclose(new_local_actual, new_local_predicted, atol=1e-9)

    @pytest.mark.parametrize("angle_deg", [0.0, 12.5, 37.0, -25.0, 90.0, 179.9])
    def test_handle_angle_matches_ifc_true_north_formula(self, angle_deg):
        """Different code path than the arrow/IFC formula: run the ACTUAL
        production cli._apply_transform on the real raw true-north vector
        (0, 1) with the transform resolve_world_transform derives from
        north_deg == angle_deg (i.e. a handle dragged straight to that
        angle_deg and applied), and check the result against
        ifc_export._georeference's independently-defined
        TrueNorth = (sin(theta), cos(theta)) formula."""
        from cloud2section.cli import _apply_transform
        t = resolve_world_transform(_FakeProj(north_deg=angle_deg), georeferenced=False)
        true_north_local = _apply_transform(np.array([[0.0, 1.0, 0.0]]), t)[0, :2]

        theta = math.radians(angle_deg)
        expected = (math.sin(theta), math.cos(theta))   # ifc_export._georeference's formula
        assert tuple(true_north_local) == pytest.approx(expected, abs=1e-9)


class TestSecondAlignSessionIsIdempotent:
    """Re-entering align mode after a committed alignment, and applying
    with NO drag (handle stays at the session's starting angle -- see
    gui.MainWindow._toggle_align_mode's `_align_start_angle`), must leave
    north_deg unchanged. Trivial by construction (the handle starts AT
    north_deg and align_handle_angle_deg/align_handle_offset are exact
    inverses -- see test_geometry.py), but worth pinning explicitly since
    this exact property is what replaced the old 2-point-pick design's
    "convert back to the raw frame" step."""

    @pytest.mark.parametrize("north_deg", [0.0, 15.0, -85.0, 179.0])
    def test_no_drag_reproduces_the_same_angle(self, north_deg):
        dx, dy = align_handle_offset(north_deg, radius=70.0)
        angle_read_back = align_handle_angle_deg(dx, dy)
        assert angle_read_back == pytest.approx(north_deg)
