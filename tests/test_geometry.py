"""Plane-geometry conventions — the contract everything else builds on."""

import numpy as np
import pytest

from cloud2section.geometry import (
    define_vertical_plane, facade_alpha_degrees, project_to_plane,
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
