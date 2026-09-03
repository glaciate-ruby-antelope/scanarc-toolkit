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


# ── Rotated-rectangle helpers (GUI-only: PlanRegionItem in canvas.py) ─────────
#
# A plan region rectangle is stored as two diagonally opposite corners
# (p1, p2) plus an orientation angle_deg (degrees, CCW from world +X, same
# convention as facade_alpha_degrees). Given those, p1/p2 are themselves two
# of the rectangle's four true corners: decomposing the diagonal d = p2 - p1
# onto the rectangle's own rotated axes e1 = (cos θ, sin θ), e2 = (-sin θ,
# cos θ) gives half-extents hw = |d·e1| / 2, hh = |d·e2| / 2, and
# p1 = c - hw·e1 - hh·e2 (c = midpoint) is exactly one of the four corners
# c ± hw·e1 ± hh·e2. This means dragging a corner freely (unchanged from the
# pre-rotation interaction) is already the correct "resize a rotated
# rectangle" gesture -- no separate local-frame projection is needed in the
# drag handler itself, only when deriving corners/bounds/handle positions
# for painting. At angle_deg == 0.0 every helper below reduces exactly to
# today's axis-aligned min()/max() formulas.

def _rotated_rect_center_half_extents(
    p1: list[float], p2: list[float], angle_deg: float,
) -> tuple[float, float, float, float]:
    cx, cy = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
    dx, dy = p2[0] - p1[0], p2[1] - p1[1]
    ca, sa = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
    hw = abs(dx * ca + dy * sa) / 2.0
    hh = abs(-dx * sa + dy * ca) / 2.0
    return cx, cy, hw, hh


def rotated_rect_center_half_extents(
    p1: list[float], p2: list[float], angle_deg: float,
) -> tuple[float, float, float, float]:
    """(cx, cy, hw, hh) -- used to position the rotate handle."""
    return _rotated_rect_center_half_extents(p1, p2, angle_deg)


def rotated_rect_corners(
    p1: list[float], p2: list[float], angle_deg: float,
) -> list[tuple[float, float]]:
    """The 4 actual corners of the rectangle, in order, for painting."""
    cx, cy, hw, hh = _rotated_rect_center_half_extents(p1, p2, angle_deg)
    ca, sa = math.cos(math.radians(angle_deg)), math.sin(math.radians(angle_deg))
    e1 = (ca, sa)
    e2 = (-sa, ca)
    return [
        (cx - hw * e1[0] - hh * e2[0], cy - hw * e1[1] - hh * e2[1]),
        (cx + hw * e1[0] - hh * e2[0], cy + hw * e1[1] - hh * e2[1]),
        (cx + hw * e1[0] + hh * e2[0], cy + hw * e1[1] + hh * e2[1]),
        (cx - hw * e1[0] + hh * e2[0], cy - hw * e1[1] + hh * e2[1]),
    ]


def rotated_rect_aabb(
    p1: list[float], p2: list[float], angle_deg: float,
) -> tuple[float, float, float, float]:
    """(x_min, y_min, x_max, y_max) bounding box of the rotated rectangle --
    for boundingRect()/the side-view band's world-X extent."""
    corners = rotated_rect_corners(p1, p2, angle_deg)
    xs = [c[0] for c in corners]
    ys = [c[1] for c in corners]
    return min(xs), min(ys), max(xs), max(ys)


# ── "Align to Building Axes" handle (GUI-only: AlignHandleItem in canvas.py) ──
#
# The handle lives at local zero (0, 0) in the top canvas's zoom-invariant
# screen-pixel space (+x right, +y DOWN -- Qt/scene convention, not world's
# +y-up), a fixed `radius` px from the cross. It visually points "up"
# (screen -y) when angle_deg == 0 -- the same "no rotation needed" default
# a compass-style tool intuitively suggests -- while the underlying
# angle_deg value uses the SAME degrees-CCW-from-world-+X convention as
# facade_alpha_degrees/north_deg, so a value read off the handle can be
# written to `north_deg` directly with no extra sign juggling: see
# gui.MainWindow._apply_align, which starts the handle at the CURRENT
# north_deg (not 0) precisely so the value it reads back already composes
# correctly with any prior alignment.
#
# The dx sign here (+local_dx, not -local_dx) is deliberate: it's what
# makes angle_deg increase for a CLOCKWISE drag of the handle around the
# cross, which in turn makes canvas.TopViewCanvas.set_preview_rotation's
# Qt setRotation(delta) (clockwise-positive) rotate the live preview in
# the SAME on-screen direction the handle itself just swept -- a real user
# report on the previous sign, where dragging the handle one way visibly
# spun the preview the other way, as if the two were geared rather than
# rigidly attached. This is purely about which screen direction a given
# angle_deg DRAWS the handle at; it has no bearing on how `north_deg` is
# consumed downstream (project.resolve_world_transform, freecad_macro,
# ifc_export) -- those only ever see the final angle_deg NUMBER the user
# settled on by eye, watching the live-rotating preview
# (canvas.TopViewCanvas.set_preview_rotation is proven correct against the
# real render pipeline independently of this sign -- see
# tests/test_georeference_transform.py's TestAlignHandleSignIdentity,
# which pins THAT relationship directly against cli._apply_transform and
# never calls into align_handle_angle_deg/align_handle_offset at all).

def align_handle_angle_deg(local_dx: float, local_dy: float) -> float:
    """The angle_deg for a drag handle at local pixel offset (dx, dy) from
    the cross. Inverse of align_handle_offset."""
    return math.degrees(math.atan2(local_dx, -local_dy))


def align_handle_offset(angle_deg: float, radius: float) -> tuple[float, float]:
    """The local pixel offset (dx, dy) for the drag handle at `angle_deg`,
    `radius` px from the cross. Inverse of align_handle_angle_deg."""
    rad = math.radians(angle_deg)
    return (radius * math.sin(rad), -radius * math.cos(rad))
