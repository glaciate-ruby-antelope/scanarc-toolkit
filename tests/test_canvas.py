"""Canvas overlay item behaviour (offscreen QApplication): zoom-invariant
sizing and plan-region rotation. See canvas.py's HandleItem/DirectionTriangle/
PlanRegionItem and CLAUDE.md's "Plan regions" section."""

import math
import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtCore import Qt        # noqa: E402
from PyQt6.QtWidgets import (      # noqa: E402
    QApplication, QGraphicsItem, QGraphicsRectItem,
)

from cloud2section.canvas import (        # noqa: E402
    AlignAxisItem, DirectionTriangle, FacadeItem, HandleItem,
    OriginCrossItem, PlanBandItem, PlanRegionItem, TriangleHandleItem,
    WorldTransform,
)
from cloud2section.geometry import (       # noqa: E402
    align_handle_angle_deg, rotated_rect_center_half_extents,
)


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


def _tf():
    return WorldTransform(0.0, 20.0, 0.0, 20.0, 400, 400)


# ── zoom-invariant sizing (real user report: handles/arrows/labels shrink to
# unusable when zoomed out on a large project) ────────────────────────────────

IGNORES = QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations


def test_handle_item_ignores_view_transformations(app):
    parent = QGraphicsRectItem()
    handle = HandleItem(parent, lambda x, y: None)
    assert handle.flags() & IGNORES


def test_direction_triangle_ignores_view_transformations(app):
    parent = QGraphicsRectItem()
    tri = DirectionTriangle(parent, lambda: None)
    assert tri.flags() & IGNORES


def test_facade_label_ignores_view_transformations(app):
    item = FacadeItem([0.0, 0.0], [10.0, 0.0], 2.0, 0.0, "nord", "facade",
                       _tf(), lambda *a: None, lambda *a: None, lambda: None)
    assert item._label.flags() & IGNORES


def test_plan_band_label_ignores_view_transformations(app):
    item = PlanBandItem(0.0, 3.0, "EG", _tf(), lambda *a: None, lambda *a: None)
    assert item._label.flags() & IGNORES


def test_plan_region_label_ignores_view_transformations(app):
    item = PlanRegionItem([1.0, 1.0], [5.0, 5.0], "wing_a", _tf(),
                           lambda *a: None, lambda *a: None)
    assert item._label.flags() & IGNORES


# ── rotatable plan regions ─────────────────────────────────────────────────────

def test_plan_region_defaults_to_axis_aligned(app):
    item = PlanRegionItem([1.0, 1.0], [5.0, 5.0], "wing_a", _tf(),
                           lambda *a: None, lambda *a: None)
    assert item.angle_deg == 0.0
    assert item.world_x_range == pytest.approx((1.0, 5.0))


def test_plan_region_set_geometry_roundtrips_angle(app):
    item = PlanRegionItem([1.0, 1.0], [5.0, 5.0], "wing_a", _tf(),
                           lambda *a: None, lambda *a: None)
    item.set_geometry([1.0, 1.0], [5.0, 5.0], 30.0)
    assert item.angle_deg == pytest.approx(30.0)


def test_plan_region_corner_drag_reports_angle_unchanged(app):
    seen = []
    item = PlanRegionItem([0.0, 0.0], [4.0, 2.0], "wing_a", _tf(),
                           lambda p1, p2, angle: seen.append((p1, p2, angle)),
                           lambda *a: None, angle_deg=25.0)
    sx, sy = _tf().world_to_scene(6.0, 3.0).x(), _tf().world_to_scene(6.0, 3.0).y()
    item._move_p2(sx, sy)
    assert seen[-1][2] == pytest.approx(25.0)   # only p2 changes, angle untouched
    assert seen[-1][1] == pytest.approx([6.0, 3.0])


def _rect_area(item):
    _, _, hw, hh = rotated_rect_center_half_extents(item.p1, item.p2, item.angle_deg)
    return 4 * hw * hh


def test_plan_region_rotate_preserves_size_square(app):
    """Naively holding p1/p2 fixed while changing only angle_deg shears the
    rectangle instead of rotating it (hw/hh are derived from the diagonal
    decomposed AT the current angle) -- a square rotated to 45 degrees this
    way collapses to a zero-height sliver. The rotate handle must instead
    rebuild p1/p2 to preserve the rectangle's actual size."""
    tf = _tf()
    item = PlanRegionItem([0.0, 0.0], [10.0, 10.0], "wing_a", tf,
                          lambda *a: None, lambda *a: None)
    area0 = _rect_area(item)
    # Nudge the handle to a 45-degree-ish direction from center (5,5).
    p2 = tf.world_to_scene(5.0 + 3.0, 5.0 + 3.0)
    item._move_rotate(p2.x(), p2.y())
    assert item.angle_deg != pytest.approx(0.0)
    assert _rect_area(item) == pytest.approx(area0, rel=1e-6)


def test_plan_region_rotate_preserves_size_non_square(app):
    tf = _tf()
    item = PlanRegionItem([0.0, 0.0], [6.0, 2.0], "wing_a", tf,
                          lambda *a: None, lambda *a: None)
    area0 = _rect_area(item)
    for world_pt in [(5.0, 12.0), (12.0, 3.0), (-4.0, 5.0), (3.0, -6.0)]:
        p = tf.world_to_scene(*world_pt)
        item._move_rotate(p.x(), p.y())
        assert _rect_area(item) == pytest.approx(area0, rel=1e-6)


def test_plan_region_rotate_drag_holds_snapshot_fixed_across_moves(app):
    """_rotate_drag_start snapshots (hw, hh) once; _move_rotate must reuse
    that exact snapshot on every subsequent move in the same drag, never
    re-deriving it from the corners the previous move just rebuilt (both
    give the same numeric result here, since p1/p2/angle_deg stay mutually
    consistent -- the snapshot is the more robust design regardless, since
    it doesn't depend on that consistency holding across a whole gesture)."""
    tf = _tf()
    item = PlanRegionItem([0.0, 0.0], [6.0, 2.0], "wing_a", tf,
                          lambda *a: None, lambda *a: None)
    _cx, _cy, hw0, hh0 = rotated_rect_center_half_extents(
        item.p1, item.p2, item.angle_deg)

    item._rotate_drag_start()
    assert (item._rotate_start_hw, item._rotate_start_hh) == pytest.approx((hw0, hh0))
    for i in range(50):
        theta = math.radians(i * 7.2)
        p = tf.world_to_scene(3.0 + 20.0 * math.cos(theta), 1.0 + 20.0 * math.sin(theta))
        item._move_rotate(p.x(), p.y())
        assert (item._rotate_start_hw, item._rotate_start_hh) == pytest.approx((hw0, hh0))
    item._rotate_drag_end()
    assert item._rotate_start_hw is None and item._rotate_start_hh is None


def test_plan_region_set_angle_preserves_size(app):
    item = PlanRegionItem([0.0, 0.0], [6.0, 2.0], "wing_a", _tf(),
                           lambda *a: None, lambda *a: None)
    area0 = _rect_area(item)
    item.set_angle(37.0)
    assert item.angle_deg == pytest.approx(37.0)
    assert _rect_area(item) == pytest.approx(area0, rel=1e-6)


def test_plan_region_set_geometry_without_angle_keeps_current_angle(app):
    item = PlanRegionItem([0.0, 0.0], [6.0, 2.0], "wing_a", _tf(),
                           lambda *a: None, lambda *a: None, angle_deg=20.0)
    item.set_geometry([1.0, 1.0], [7.0, 3.0])   # angle_deg omitted
    assert item.angle_deg == pytest.approx(20.0)


def test_plan_region_rotate_handle_cardinal_directions(app):
    """Dragging the rotate handle due north/east/west of the rectangle's
    center must produce angle 0 / -90 / +90 respectively -- the world-space
    e2=(-sin theta, cos theta) convention verified by hand in the plan."""
    tf = _tf()
    item = PlanRegionItem([0.0, 0.0], [4.0, 4.0], "wing_a", tf,
                          lambda *a: None, lambda *a: None)

    def drag_to(world_x, world_y):
        p = tf.world_to_scene(world_x, world_y)
        item._move_rotate(p.x(), p.y())
        return item.angle_deg

    assert drag_to(2.0, 10.0) == pytest.approx(0.0, abs=1e-6)    # due north
    assert drag_to(10.0, 2.0) == pytest.approx(-90.0, abs=1e-6)  # due east
    assert drag_to(-6.0, 2.0) == pytest.approx(90.0, abs=1e-6)   # due west


def test_plan_region_bounding_rect_encloses_rotate_handle(app):
    item = PlanRegionItem([0.0, 0.0], [4.0, 4.0], "wing_a", _tf(),
                           lambda *a: None, lambda *a: None, angle_deg=40.0)
    item.set_selected(True)
    br = item.boundingRect()
    handle_pos = item._h_rotate.pos()
    assert br.contains(handle_pos)


def test_plan_region_world_x_range_uses_rotated_aabb(app):
    """Once rotated, the side-view band's X-extent must come from the
    rectangle's true bounding box, not just p1/p2's raw X values -- here
    p1/p2 sit at x=0 (the diamond's top/bottom tips), but the rectangle's
    other two corners reach out to +-sqrt(2), which the AABB must include."""
    item = PlanRegionItem([0.0, -1.4142135], [0.0, 1.4142135], "wing_a", _tf(),
                           lambda *a: None, lambda *a: None, angle_deg=45.0)
    x_min, x_max = item.world_x_range
    assert x_min == pytest.approx(-1.4142135, abs=1e-4)
    assert x_max == pytest.approx(1.4142135, abs=1e-4)


# ── AlignAxisItem / OriginCrossItem (Align to Building Axes line) ─────────────
#
# The GUI test suite (test_gui_window.py) exercises the state machine
# (_toggle_align_mode/_on_align_axis_moved/_reset_align/_apply_align/
# _commit_align) by calling set_align_axis_geometry/align_axis_angle
# directly, bypassing real Qt mouse-event dispatch entirely -- same as
# PlanRegionItem's rotate handle and FacadeItem's own p1/p2 handles
# (see their _move_rotate/_move_p1 tests above), whose actual
# QGraphicsItem.ItemIsMovable dragging is trusted rather than unit-tested
# at the Qt-event level (a real fake QGraphicsSceneMouseEvent can't be
# constructed from Python -- PyQt refuses to instantiate/subclass it).
# These tests cover the callback/geometry seam instead: _move_p1/_move_p2
# update world state and fire on_move, and angle() reads back the
# direction correctly regardless of where the line sits.

def test_origin_cross_ignores_view_transformations_and_is_not_interactive(app):
    item = OriginCrossItem()
    assert item.flags() & IGNORES
    assert item.acceptedMouseButtons() == Qt.MouseButton.NoButton
    assert not (item.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable)


def test_triangle_handle_ignores_view_transformations(app):
    parent = QGraphicsRectItem()
    handle = TriangleHandleItem(parent, lambda x, y: None)
    assert handle.flags() & IGNORES
    assert handle.flags() & QGraphicsItem.GraphicsItemFlag.ItemIsMovable


def test_align_axis_default_geometry_round_trips_through_angle(app):
    # p1 at the origin, p2 straight "up" (world +Y) -- angle_deg == 0, the
    # same "no rotation needed" convention align_handle_angle_deg defines.
    item = AlignAxisItem([0.0, 0.0], [0.0, 5.0], _tf(), on_move=lambda p1, p2: None)
    assert item.angle() == pytest.approx(0.0)


@pytest.mark.parametrize("p2,expected_deg", [
    ([0.0, 5.0], 0.0),      # world +Y ("up") -> angle 0
    ([5.0, 0.0], -90.0),    # world +X ("right") -> angle -90
    ([-5.0, 0.0], 90.0),    # world -X ("left") -> angle 90
])
def test_align_axis_angle_matches_world_direction_convention(app, p2, expected_deg):
    item = AlignAxisItem([0.0, 0.0], p2, _tf(), on_move=lambda p1, p2: None)
    assert item.angle() == pytest.approx(expected_deg)


def test_align_axis_angle_depends_only_on_direction_not_position(app):
    # Both ends dragged far from the origin, same direction as the default
    # -- the angle fed to north_deg must be unchanged (the actual rotation
    # always pivots about the true world origin, see the class docstring).
    item = AlignAxisItem([100.0, 40.0], [100.0, 45.0], _tf(), on_move=lambda p1, p2: None)
    assert item.angle() == pytest.approx(0.0)


def test_align_axis_move_p1_and_p2_update_world_points_and_call_on_move(app):
    moved = []
    item = AlignAxisItem([0.0, 0.0], [0.0, 5.0], _tf(),
                          on_move=lambda p1, p2: moved.append((list(p1), list(p2))))

    # Drag p1 (the round handle) to scene (200, 200) -- world (10, 10).
    item._move_p1(200.0, 200.0)
    assert item.geometry()[0] == pytest.approx([10.0, 10.0])
    assert moved[-1][0] == pytest.approx([10.0, 10.0])

    # Drag p2 (the triangle handle) to scene (300, 100) -- world (15, 15).
    item._move_p2(300.0, 100.0)
    assert item.geometry()[1] == pytest.approx([15.0, 15.0])
    assert moved[-1][1] == pytest.approx([15.0, 15.0])


def test_align_axis_set_geometry_is_an_external_update_not_a_drag(app):
    item = AlignAxisItem([0.0, 0.0], [0.0, 5.0], _tf(), on_move=lambda p1, p2: None)
    item.set_geometry([1.0, 1.0], [5.0, 1.0])
    assert item.geometry() == ([1.0, 1.0], [5.0, 1.0])
    assert item.angle() == pytest.approx(-90.0)


def test_align_axis_angle_matches_align_handle_angle_deg_with_y_flip(app):
    """Pins the exact conversion AlignAxisItem.angle() relies on (see its
    docstring): world (dx, dy) maps to the same value
    align_handle_angle_deg gives for screen (dx, -dy)."""
    for dx, dy in [(3.0, 4.0), (-2.0, 5.0), (7.0, -1.0)]:
        item = AlignAxisItem([0.0, 0.0], [dx, dy], _tf(), on_move=lambda p1, p2: None)
        assert item.angle() == pytest.approx(align_handle_angle_deg(dx, -dy))
