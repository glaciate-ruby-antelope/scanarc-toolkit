"""
Plane geometry for vertical sections (facades/cuts) and horizontal plans.

All coordinates in metres. Coordinate system matches your Cyclone Register 360
local setup (0.0 = main door threshold, Z up, roughly north-aligned).
"""

import math
import numpy as np


def define_vertical_plane(
    p1_xy: list[float], p2_xy: list[float]
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, float]:
    """
    Define a vertical section plane from two XY picks.

    The plane is always vertical (contains the Z axis direction).
    The two points define the horizontal extent and orientation of the section.

    Pick points in CloudCompare: Shift+P (Point Picking tool), then read
    X and Y from the console. Z value is ignored.

    Returns:
        origin  : (3,) ndarray -- P1 as 3D origin (z=0)
        u_hat   : (3,) unit vector along section, from P1 toward P2
        v_hat   : (3,) = (0, 0, 1), always vertical (up)
        n_hat   : (3,) normal to section plane (horizontal, right-hand rule)
        length  : float, distance P1 -> P2 in XY
    """
    p1 = np.array([float(p1_xy[0]), float(p1_xy[1]), 0.0])
    p2 = np.array([float(p2_xy[0]), float(p2_xy[1]), 0.0])

    d = p2 - p1
    length = float(np.linalg.norm(d))
    if length < 1e-6:
        raise ValueError(
            f"Points are too close together: {p1_xy}, {p2_xy} (distance {length:.6f} m)"
        )

    u_hat = d / length                          # along section, horizontal
    v_hat = np.array([0.0, 0.0, 1.0])          # up, always
    n_hat = np.cross(u_hat, v_hat)             # normal: right of u when looking in u direction
    # n_hat = (u_hat[1], -u_hat[0], 0) -- u_hat rotated 90° clockwise in XY
    # (viewed from above). With picks made left-to-right while facing the
    # facade from outside, n_hat points outward, toward the camera (+w side).

    return p1, u_hat, v_hat, n_hat, length


def project_to_plane(
    points: np.ndarray,
    origin: np.ndarray,
    u_hat: np.ndarray,
    v_hat: np.ndarray,
    n_hat: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """
    Project 3D points onto a plane.

    Args:
        points : (N, 3) float64 array
        origin : (3,) plane origin
        u_hat  : (3,) horizontal axis on plane
        v_hat  : (3,) vertical axis on plane
        n_hat  : (3,) plane normal (depth direction)

    Returns:
        u, v : on-plane coordinates (N,) -- u along facade, v upward
        w    : signed distance from plane (N,) -- used for slab filtering
    """
    # (points - origin) @ axis == points @ axis - (origin @ axis).  Computing it
    # this way avoids materialising the (N, 3) `points - origin` copy, which for a
    # 200M-point cloud is several GB of transient memory per call.
    u = points @ u_hat;  u -= float(origin @ u_hat)
    v = points @ v_hat;  v -= float(origin @ v_hat)
    w = points @ n_hat;  w -= float(origin @ n_hat)
    return u, v, w


def facade_alpha_degrees(u_hat: np.ndarray) -> float:
    """
    Return the angle (degrees) of the facade direction from world +X axis.
    Used to build the FreeCAD rotation.
    """
    return math.degrees(math.atan2(float(u_hat[1]), float(u_hat[0])))
