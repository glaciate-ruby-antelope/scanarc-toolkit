"""Plane-geometry conventions — the contract everything else builds on."""

import math

import numpy as np
import pytest

from cloud2section.geometry import (
    align_handle_angle_deg, align_handle_offset,
    define_vertical_plane, facade_alpha_degrees, project_to_plane,
    rotated_rect_aabb, rotated_rect_center_half_extents, rotated_rect_corners,
)


def test_vertical_plane_basis():
    origin, u_hat, v_hat, n_hat, length = define_vertical_plane([0, 0], [10, 0])
    assert np.allclose(origin, [0, 0, 0])
    assert np.allclose(u_hat, [1, 0, 0])
    assert np.allclose(v_hat, [0, 0, 1])
    assert length == pytest.approx(10.0)


def test_outward_normal_is_u_rotated_clockwise():
    # n_hat = u_hat × ẑ = (uy, -ux): for left-to-right picks made while facing
    # the facade from outside, +w points outward toward the camera.
    for p1, p2 in ([(0, 0), (10, 0)], [(0, 0), (0, 10)], [(1, 2), (4, 6)]):
        _, u_hat, _, n_hat, _ = define_vertical_plane(list(p1), list(p2))
        assert np.allclose(n_hat, [u_hat[1], -u_hat[0], 0.0])


def test_degenerate_picks_raise():
    with pytest.raises(ValueError):
        define_vertical_plane([1, 1], [1, 1])


def test_project_to_plane_matches_naive():
    rng = np.random.default_rng(42)
    points = rng.uniform(-50, 50, size=(1000, 3))
    origin, u_hat, v_hat, n_hat, _ = define_vertical_plane([3, -2], [8, 5])
    u, v, w = project_to_plane(points, origin, u_hat, v_hat, n_hat)
    d = points - origin
    assert np.allclose(u, d @ u_hat)
    assert np.allclose(v, d @ v_hat)
    assert np.allclose(w, d @ n_hat)


def test_points_on_plane_have_zero_w():
    origin, u_hat, v_hat, n_hat, _ = define_vertical_plane([0, 0], [10, 0])
    on_plane = np.array([[0.0, 0.0, 0.0], [5.0, 0.0, 3.0], [10.0, 0.0, -1.0]])
    _, _, w = project_to_plane(on_plane, origin, u_hat, v_hat, n_hat)
    assert np.allclose(w, 0.0)


def test_facade_alpha_degrees():
    assert facade_alpha_degrees(np.array([1.0, 0.0, 0.0])) == pytest.approx(0.0)
    assert facade_alpha_degrees(np.array([0.0, 1.0, 0.0])) == pytest.approx(90.0)


def test_canvas_normal_matches_cli_convention():
    """The GUI's front/back sides must be the sides the CLI actually renders."""
    pytest.importorskip("PyQt6")
    from cloud2section.canvas import FacadeItem

    class _Fake(FacadeItem):
        # Bypass Qt setup: _uvn only needs _p1/_p2.
        def __init__(self, p1, p2):
            self._p1, self._p2 = p1, p2

    for p1, p2 in ([(0, 0), (10, 0)], [(2, 1), (7, 9)], [(5, 5), (5, -5)]):
        _, u_hat, _, n_cli, _ = define_vertical_plane(list(p1), list(p2))
        _, n_canvas = _Fake(list(p1), list(p2))._uvn()
        assert np.allclose(n_canvas, n_cli[:2]), (
            f"canvas normal {n_canvas} != CLI normal {n_cli[:2]} for {p1}->{p2}"
        )


# ── rotated-rectangle helpers (plan-region rotation) ──────────────────────────

def test_rotated_rect_zero_angle_matches_axis_aligned_bounds():
    p1, p2 = [1.0, 2.0], [5.0, 8.0]
    cx, cy, hw, hh = rotated_rect_center_half_extents(p1, p2, 0.0)
    assert (cx, cy) == pytest.approx((3.0, 5.0))
    assert (hw, hh) == pytest.approx((2.0, 3.0))
    assert rotated_rect_aabb(p1, p2, 0.0) == pytest.approx((1.0, 2.0, 5.0, 8.0))
    corners = rotated_rect_corners(p1, p2, 0.0)
    assert corners[0] == pytest.approx((1.0, 2.0))
    assert corners[2] == pytest.approx((5.0, 8.0))


def test_rotated_rect_90_degrees_swaps_half_extents():
    p1, p2 = [0.0, 0.0], [4.0, 2.0]
    _, _, hw0, hh0 = rotated_rect_center_half_extents(p1, p2, 0.0)
    _, _, hw90, hh90 = rotated_rect_center_half_extents(p1, p2, 90.0)
    assert (hw90, hh90) == pytest.approx((hh0, hw0))


def test_rotated_rect_diagonal_corners_survive_45_degrees():
    """A square whose diagonal corners are p1/p2 must not degenerate to a
    zero-width box under naive axis min/max -- the numeric case that
    motivated storing p1/p2 as literal rotated corners rather than
    pre-normalising them (see geometry.py's module docstring)."""
    p1, p2 = [0.0, -math.sqrt(2)], [0.0, math.sqrt(2)]
    cx, cy, hw, hh = rotated_rect_center_half_extents(p1, p2, 45.0)
    assert (cx, cy) == pytest.approx((0.0, 0.0), abs=1e-9)
    assert hw == pytest.approx(1.0)
    assert hh == pytest.approx(1.0)


def test_rotated_rect_corners_reproduce_p1_p2():
    """p1/p2 must literally be two of the four returned corners (the
    property that lets corner-dragging stay a free, unmodified resize)."""
    p1, p2, angle = [2.0, -1.0], [9.0, 4.0], 33.0
    corners = rotated_rect_corners(p1, p2, angle)
    assert any(c == pytest.approx(tuple(p1), abs=1e-9) for c in corners)
    assert any(c == pytest.approx(tuple(p2), abs=1e-9) for c in corners)


def test_rotated_rect_aabb_encloses_corners():
    p1, p2, angle = [0.0, 0.0], [4.0, 1.0], 20.0
    x_min, y_min, x_max, y_max = rotated_rect_aabb(p1, p2, angle)
    for cx, cy in rotated_rect_corners(p1, p2, angle):
        assert x_min - 1e-9 <= cx <= x_max + 1e-9
        assert y_min - 1e-9 <= cy <= y_max + 1e-9


# ── align_handle_angle_deg / align_handle_offset ─────────────────────────────

def test_handle_pointing_up_on_screen_is_angle_zero():
    # Screen -y is "up" (Qt/scene y-down convention) -- the handle's default,
    # no-rotation-needed position.
    assert align_handle_angle_deg(0.0, -50.0) == pytest.approx(0.0)


def test_handle_pointing_right_on_screen_is_plus_90():
    # A clockwise drag (12 o'clock -> 3 o'clock) increases angle_deg, so
    # that the live preview's Qt setRotation(delta) (clockwise-positive)
    # rotates the SAME on-screen direction the handle just swept -- real
    # user report on the previous (inverted) sign.
    assert align_handle_angle_deg(50.0, 0.0) == pytest.approx(90.0)


def test_handle_pointing_left_on_screen_is_minus_90():
    assert align_handle_angle_deg(-50.0, 0.0) == pytest.approx(-90.0)


@pytest.mark.parametrize("angle_deg", [0.0, 30.0, -45.0, 90.0, 179.0, -179.0])
def test_offset_and_angle_are_inverses(angle_deg):
    dx, dy = align_handle_offset(angle_deg, 70.0)
    assert align_handle_angle_deg(dx, dy) == pytest.approx(angle_deg)


def test_offset_has_fixed_radius():
    for angle_deg in (0.0, 37.0, -80.0, 150.0):
        dx, dy = align_handle_offset(angle_deg, 42.0)
        assert math.hypot(dx, dy) == pytest.approx(42.0)
