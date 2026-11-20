"""Canvas overlay item behaviour (offscreen QApplication): zoom-invariant
sizing and plan-region rotation. See canvas.py's HandleItem/DirectionTriangle/
PlanRegionItem and CLAUDE.md's "Plan regions" section."""

import math
import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (      # noqa: E402
    QApplication, QGraphicsItem, QGraphicsRectItem,
)

from PyQt6.QtCore import Qt, QPointF, QRectF   # noqa: E402

from cloud2section.canvas import (        # noqa: E402
    AlignGridItem, AlignHandleItem, DirectionTriangle, FacadeItem,
    HandleItem, PlanBandItem, PlanRegionItem, TopViewCanvas, WorldTransform,
)
from cloud2section.geometry import (       # noqa: E402
    align_handle_offset, rotated_rect_center_half_extents,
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


# ── AlignHandleItem (Align to Building Axes drag handle) ──────────────────────
#
# The GUI test suite (test_gui_window.py) exercises the state machine
# (_toggle_align_mode/_on_align_handle_moved/_reset_align/_apply_align) by
# calling set_align_handle_angle/align_handle_angle directly, bypassing this
# item's own mouse handling entirely -- a real hit-test bug here (the handle
# not registering clicks, or registering them somewhere other than where it's
# drawn) would ship silently despite that suite being green. These tests
# cover that seam instead: _hit_handle's geometry, and mousePress/Move/
# Release wired end-to-end through a minimal fake event (no real QGraphicsScene
# needed -- same "call the handler directly" style used for PlanRegionItem's
# _move_rotate above).

class _FakeMouseEvent:
    """Minimal stand-in for QGraphicsSceneMouseEvent -- only what
    AlignHandleItem's handlers read (.pos()) or call (.accept()/.ignore())."""

    def __init__(self, x: float, y: float):
        self._pos = QPointF(x, y)
        self.accepted = None

    def pos(self) -> QPointF:
        return self._pos

    def accept(self):
        self.accepted = True

    def ignore(self):
        self.accepted = False


def test_align_handle_hit_test_covers_the_handle_not_the_cross(app):
    item = AlignHandleItem(on_move=lambda a: None)
    item.set_angle(0.0)   # handle points straight up, local (0, -RADIUS)
    hx, hy = align_handle_offset(0.0, item._RADIUS)

    assert item._hit_handle(QPointF(hx, hy)) is True
    assert item._hit_handle(QPointF(0.0, 0.0)) is False          # the cross itself
    assert item._hit_handle(QPointF(hx, hy * 0.5)) is False      # midway down the line


def test_align_handle_drag_updates_angle_and_calls_on_move(app):
    moved = []
    item = AlignHandleItem(on_move=lambda a: moved.append(a))
    item.set_angle(0.0)
    hx, hy = align_handle_offset(0.0, item._RADIUS)

    press = _FakeMouseEvent(hx, hy)
    item.mousePressEvent(press)
    assert press.accepted is True
    assert item._dragging is True

    # Drag the handle out to local (RADIUS, 0) -- due "right" on screen
    # (a clockwise sweep from straight up), which align_handle_angle_deg
    # now defines as +90 degrees -- so the live preview (Qt's clockwise-
    # positive setRotation(delta)) rotates the SAME direction the handle
    # just swept, rather than the opposite one (real user report).
    move = _FakeMouseEvent(item._RADIUS, 0.0)
    item.mouseMoveEvent(move)
    assert move.accepted is True
    assert item.angle() == pytest.approx(90.0)
    assert moved == [pytest.approx(90.0)]

    release = _FakeMouseEvent(item._RADIUS, 0.0)
    item.mouseReleaseEvent(release)
    assert item._dragging is False


def test_align_handle_press_off_handle_is_ignored_and_does_not_drag(app):
    moved = []
    item = AlignHandleItem(on_move=lambda a: moved.append(a))
    item.set_angle(0.0)

    press = _FakeMouseEvent(0.0, 0.0)   # dead center, on the cross
    item.mousePressEvent(press)
    assert press.accepted is False
    assert item._dragging is False

    # A move with no prior successful press must be a no-op (real Qt would
    # never deliver it either, since the press wasn't accepted).
    move = _FakeMouseEvent(item._RADIUS, 0.0)
    item.mouseMoveEvent(move)
    assert move.accepted is False
    assert moved == []
    assert item.angle() == pytest.approx(0.0)


# ── AlignGridItem (fixed reference grid during alignment) ─────────────────────

def test_align_grid_never_rotates_and_scales_with_zoom(app):
    """Contrasts with the zoom-invariant screen-pixel chrome (HandleItem,
    AlignHandleItem): the grid must scale with zoom like the preview image
    itself (a real 1m spacing has to stay a real 1m on screen), and must
    never carry a rotation regardless of what the sibling preview pixmap
    does (see canvas.TopViewCanvas.set_preview_rotation)."""
    item = AlignGridItem(_tf())
    assert not (item.flags() & IGNORES)
    assert item.rotation() == pytest.approx(0.0)
    item.set_transform(WorldTransform(0.0, 40.0, 0.0, 40.0, 800, 800))
    assert item.rotation() == pytest.approx(0.0)


def test_align_grid_bounding_rect_dwarfs_the_image_extent(app):
    """Must never be culled by Qt at any zoom/pan the view allows -- the
    grid has to keep covering the WHOLE VIEWPORT, well past the loaded
    preview's own (comparatively tiny) extent, once the user zooms out
    (real user report: it used to truncate at the preview's edge)."""
    tf = WorldTransform(0.0, 20.0, 0.0, 20.0, 400, 400)
    item = AlignGridItem(tf)
    rect = item.boundingRect()
    assert rect.width() > 400.0 * 100
    assert rect.height() > 400.0 * 100
    # ... and actually contains the loaded image's own extent.
    assert rect.contains(QRectF(0, 0, 400, 400))


def test_align_grid_is_not_interactive(app):
    item = AlignGridItem(_tf())
    assert item.acceptedMouseButtons() == Qt.MouseButton.NoButton


def test_align_grid_visible_bounds_follow_the_exposed_rect_not_the_image(app):
    """paint() must cover whatever region Qt actually asks it to redraw
    (option.exposedRect), not just the loaded image's own u/v extent --
    that's what lets the grid keep filling the window on zoom-out well
    past the preview's edge."""
    tf = WorldTransform(0.0, 20.0, 0.0, 20.0, 400, 400)
    # A viewport rect way outside the 400x400 image's own scene bounds.
    exposed = QRectF(-4000, -4000, 8000, 8000)
    u_min, u_max, v_min, v_max = AlignGridItem.visible_world_bounds(tf, exposed)
    assert u_min < -50 and u_max > 50
    assert v_min < -50 and v_max > 50


def test_align_grid_visible_bounds_match_a_tight_viewport(app):
    tf = WorldTransform(0.0, 20.0, 0.0, 20.0, 400, 400)
    # Exactly the image's own scene rect -> exactly its own world extent.
    u_min, u_max, v_min, v_max = AlignGridItem.visible_world_bounds(
        tf, QRectF(0, 0, 400, 400))
    assert (u_min, u_max) == pytest.approx((0.0, 20.0))
    assert (v_min, v_max) == pytest.approx((0.0, 20.0))


# ── Right-mouse pan / two-finger trackpad pan ──────────────────────────────────
# Real user request: pan used to be middle-mouse only (most trackpads have no
# reliable middle-click) and a plain two-finger trackpad scroll zoomed instead
# of panning. See canvas._CloudCanvas.mousePressEvent/mouseReleaseEvent and
# .wheelEvent.

def _canvas_with_image():
    from PIL import Image
    canvas = TopViewCanvas()
    canvas.resize(200, 200)
    canvas.set_image(Image.new("L", (100, 100)), WorldTransform(0, 20, 0, 20, 100, 100))
    return canvas


def _mouse_event(kind, x, y, button):
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtCore import QEvent
    return QMouseEvent(kind, QPointF(x, y), button, button,
                       Qt.KeyboardModifier.NoModifier)


def test_right_drag_pans_the_view(app):
    from PyQt6.QtCore import QEvent
    canvas = _canvas_with_image()
    h0 = canvas.horizontalScrollBar().value()
    v0 = canvas.verticalScrollBar().value()

    canvas.mousePressEvent(_mouse_event(
        QEvent.Type.MouseButtonPress, 100, 100, Qt.MouseButton.RightButton))
    assert canvas._pan_last is not None
    canvas.mouseMoveEvent(_mouse_event(
        QEvent.Type.MouseMove, 60, 70, Qt.MouseButton.NoButton))
    canvas.mouseReleaseEvent(_mouse_event(
        QEvent.Type.MouseButtonRelease, 60, 70, Qt.MouseButton.RightButton))

    assert canvas._pan_last is None
    assert (canvas.horizontalScrollBar().value(), canvas.verticalScrollBar().value()) \
        != (h0, v0)


def test_middle_drag_pans_too(app):
    """Right-drag stays the main pan; middle-drag (a mouse's wheel button)
    pans as well -- real report: "cannot move with the mouse"."""
    from PyQt6.QtCore import QEvent
    canvas = _canvas_with_image()
    h0, v0 = canvas.horizontalScrollBar().value(), canvas.verticalScrollBar().value()
    canvas.mousePressEvent(_mouse_event(
        QEvent.Type.MouseButtonPress, 100, 100, Qt.MouseButton.MiddleButton))
    assert canvas._pan_last is not None
    canvas.mouseMoveEvent(_mouse_event(QEvent.Type.MouseMove, 60, 70, Qt.MouseButton.NoButton))
    canvas.mouseReleaseEvent(_mouse_event(
        QEvent.Type.MouseButtonRelease, 60, 70, Qt.MouseButton.MiddleButton))
    assert canvas._pan_last is None
    assert (canvas.horizontalScrollBar().value(), canvas.verticalScrollBar().value()) != (h0, v0)


def _left(kind, x, y, buttons):
    from PyQt6.QtGui import QMouseEvent
    return QMouseEvent(kind, QPointF(x, y), Qt.MouseButton.LeftButton, buttons,
                       Qt.KeyboardModifier.NoModifier)


def test_left_drag_on_background_pans(app):
    from PyQt6.QtCore import QEvent
    canvas = _canvas_with_image()
    canvas.scale(4, 4)                         # zoomed in, so there is room to scroll
    h0, v0 = canvas.horizontalScrollBar().value(), canvas.verticalScrollBar().value()
    L = Qt.MouseButton.LeftButton
    canvas.mousePressEvent(_left(QEvent.Type.MouseButtonPress, 100, 100, L))
    assert canvas._pan_last is None            # a plain click doesn't pan yet
    canvas.mouseMoveEvent(_left(QEvent.Type.MouseMove, 60, 70, L))
    assert canvas._pan_last is not None
    canvas.mouseMoveEvent(_left(QEvent.Type.MouseMove, 40, 50, L))
    canvas.mouseReleaseEvent(_left(QEvent.Type.MouseButtonRelease, 40, 50, Qt.MouseButton.NoButton))
    assert canvas._pan_last is None
    assert (canvas.horizontalScrollBar().value(), canvas.verticalScrollBar().value()) != (h0, v0)


def test_left_click_without_moving_does_not_pan(app):
    from PyQt6.QtCore import QEvent
    canvas = _canvas_with_image()
    L = Qt.MouseButton.LeftButton
    canvas.mousePressEvent(_left(QEvent.Type.MouseButtonPress, 100, 100, L))
    canvas.mouseMoveEvent(_left(QEvent.Type.MouseMove, 101, 100, L))   # under drag distance
    assert canvas._pan_last is None
    canvas.mouseReleaseEvent(_left(QEvent.Type.MouseButtonRelease, 101, 100, Qt.MouseButton.NoButton))
    assert canvas._left_pan_from is None


def _wheel_event(dx, dy, modifiers=Qt.KeyboardModifier.NoModifier,
                 phase=Qt.ScrollPhase.ScrollUpdate):
    """A two-finger trackpad scroll by default: pixelDelta + a scroll
    phase (what Wayland/X11 report for a touchpad gesture)."""
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtCore import QPoint
    return QWheelEvent(
        QPointF(100, 100), QPointF(100, 100), QPoint(dx, dy), QPoint(0, 0),
        Qt.MouseButton.NoButton, modifiers, phase, False,
    )


def test_two_finger_trackpad_scroll_pans_not_zooms(app):
    canvas = _canvas_with_image()
    canvas.fit_view()
    canvas.scale(5.0, 5.0)   # zoom in past the viewport so there's scroll range
    scale0 = canvas.transform().m11()
    h0 = canvas.horizontalScrollBar().value()

    canvas.wheelEvent(_wheel_event(30, 0))   # trackpad scroll phase -> pan

    assert canvas.transform().m11() == pytest.approx(scale0)   # unchanged
    assert canvas.horizontalScrollBar().value() != h0


def test_ctrl_plus_trackpad_scroll_still_zooms(app):
    canvas = _canvas_with_image()
    canvas.fit_view()
    scale0 = canvas.transform().m11()

    canvas.wheelEvent(_wheel_event(0, 30, Qt.KeyboardModifier.ControlModifier))

    assert canvas.transform().m11() != pytest.approx(scale0)


def test_real_mouse_wheel_still_zooms(app):
    """angleDelta (no pixelDelta) is a real mouse wheel -- unaffected by
    the trackpad-pan change."""
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtCore import QPoint
    canvas = _canvas_with_image()
    canvas.fit_view()
    scale0 = canvas.transform().m11()

    event = QWheelEvent(
        QPointF(100, 100), QPointF(100, 100), QPoint(0, 0), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    )
    canvas.wheelEvent(event)

    assert canvas.transform().m11() != pytest.approx(scale0)


def test_hires_mouse_wheel_with_pixel_delta_zooms(app):
    """A high-resolution mouse wheel can carry a pixelDelta too (Wayland),
    but with NoScrollPhase -- it must zoom, not pan (the old "pixelDelta
    present = trackpad" rule would have panned)."""
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtCore import QPoint
    canvas = _canvas_with_image()
    canvas.fit_view()
    scale0 = canvas.transform().m11()

    event = QWheelEvent(
        QPointF(100, 100), QPointF(100, 100), QPoint(0, 15), QPoint(0, 120),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
        Qt.ScrollPhase.NoScrollPhase, False,
    )
    canvas.wheelEvent(event)

    assert canvas.transform().m11() == pytest.approx(scale0 * 1.15)


def _pinch_event(value, gesture=Qt.NativeGestureType.ZoomNativeGesture):
    from PyQt6.QtGui import QNativeGestureEvent, QPointingDevice
    return QNativeGestureEvent(
        gesture, QPointingDevice.primaryPointingDevice(),
        1, QPointF(100, 100), QPointF(100, 100), QPointF(100, 100),
        value, QPointF(0, 0),
    )


def test_trackpad_pinch_zooms(app):
    canvas = _canvas_with_image()
    canvas.fit_view()
    scale0 = canvas.transform().m11()

    assert canvas.viewportEvent(_pinch_event(0.0, Qt.NativeGestureType.BeginNativeGesture))
    assert canvas.viewportEvent(_pinch_event(0.2))     # pinch out -> zoom in
    assert canvas.transform().m11() == pytest.approx(scale0 * 1.2)
    assert canvas.viewportEvent(_pinch_event(-0.1))    # pinch in -> zoom out
    assert canvas.transform().m11() == pytest.approx(scale0 * 1.2 * 0.9)
    assert canvas.viewportEvent(_pinch_event(0.0, Qt.NativeGestureType.EndNativeGesture))


def test_trackpad_pinch_respects_zoom_clamp(app):
    canvas = _canvas_with_image()
    canvas.fit_view()
    fit = canvas.transform().m11()
    for _ in range(200):
        canvas.viewportEvent(_pinch_event(-0.5))
    assert canvas.transform().m11() == pytest.approx(fit * canvas._ZOOM_MIN_RATIO)


def _touchpad_device():
    from PyQt6.QtGui import QPointingDevice, QInputDevice
    return QPointingDevice(
        "touchpad", 9001, QInputDevice.DeviceType.TouchPad, QPointingDevice.PointerType.Finger,
        QInputDevice.Capability.Position | QInputDevice.Capability.Scroll, 5, 0)


def _logged_wheel(angle_y, pixel_y, phase, inverted=True):
    """A wheel event exactly as logged on the user's Wayland laptop
    (CLOUD2SECTION_DEBUG_INPUT=1): every event -- the mouse's too -- comes
    from the 'touchpad' device, with natural scrolling (inverted=True)."""
    from PyQt6.QtGui import QWheelEvent
    from PyQt6.QtCore import QPoint
    return QWheelEvent(
        QPointF(100, 100), QPointF(100, 100), QPoint(0, pixel_y), QPoint(0, angle_y),
        Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, phase, inverted,
        Qt.MouseEventSource.MouseEventNotSynthesized, _touchpad_device(),
    )


def test_logged_mouse_wheel_on_touchpad_device_zooms(app):
    """Real report v0.69.1: 'cannot zoom with the mouse'. The mouse wheel's
    events said device=TouchPad but phase=NoScrollPhase -- they must zoom."""
    canvas = _canvas_with_image()
    canvas.fit_view()
    s0 = canvas.transform().m11()
    h0, v0 = canvas.horizontalScrollBar().value(), canvas.verticalScrollBar().value()
    canvas.wheelEvent(_logged_wheel(24, 2, Qt.ScrollPhase.NoScrollPhase))
    assert canvas.transform().m11() > s0          # delivered delta as-is (user's choice,
    s1 = canvas.transform().m11()                 # same as panoViewer)
    canvas.wheelEvent(_logged_wheel(-24, -2, Qt.ScrollPhase.NoScrollPhase))
    assert canvas.transform().m11() < s1


def test_logged_trackpad_gesture_still_pans(app):
    canvas = _canvas_with_image()
    canvas.scale(4, 4)
    s0 = canvas.transform().m11()
    v0 = canvas.verticalScrollBar().value()
    canvas.wheelEvent(_logged_wheel(0, 0, Qt.ScrollPhase.ScrollBegin, inverted=False))
    for _ in range(5):
        canvas.wheelEvent(_logged_wheel(-37, -4, Qt.ScrollPhase.ScrollUpdate))
    assert canvas.transform().m11() == pytest.approx(s0)     # no zoom
    assert canvas.verticalScrollBar().value() != v0           # panned
