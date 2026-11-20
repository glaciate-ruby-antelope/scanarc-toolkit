"""
Interactive QGraphicsView canvases for cloud2section.

TopViewCanvas  — XY plan view; hosts FacadeItem (line-only) and SectionItem rectangles.
SideViewCanvas — XZ elevation view; hosts PlanBandItem horizontal bands.
"""

from __future__ import annotations

import math
import os
import sys
from typing import Callable

import numpy as np
from PIL import Image
from PyQt6.QtCore import QEvent, Qt, QPoint, QPointF, QRectF, pyqtSignal
from PyQt6.QtGui import (
    QInputDevice,
    QBrush, QColor, QCursor, QFont, QPainter, QPen, QPixmap,
    QPolygonF, QImage,
)
from PyQt6.QtWidgets import (
    QApplication,
    QGraphicsEllipseItem, QGraphicsItem, QGraphicsPixmapItem,
    QGraphicsPolygonItem, QGraphicsRectItem,
    QGraphicsScene, QGraphicsView, QGraphicsTextItem,
)

from . import geometry


# ── colour palette ────────────────────────────────────────────────────────────

_FACADE_LINE   = QColor(60, 140, 255, 230)
_FACADE_SEL    = QColor(100, 180, 255, 255)
_SECTION_FILL  = QColor(220, 80, 30, 50)
_SECTION_SEL   = QColor(220, 80, 30, 110)
_SECTION_LINE  = QColor(220, 80, 30, 230)
_PLAN_FILL     = QColor(30, 180, 80, 45)
_PLAN_SEL      = QColor(30, 180, 80, 100)
_PLAN_LINE     = QColor(30, 180, 80, 220)
_REGION_FILL   = QColor(190, 70, 220, 60)
_REGION_SEL    = QColor(190, 70, 220, 130)
_REGION_LINE   = QColor(190, 70, 220, 230)
_HANDLE_FILL   = QColor(255, 255, 255, 230)
_HANDLE_BORDER = QColor(50, 50, 50, 220)
_LABEL_COLOR   = QColor(10, 10, 10)
_LABEL_COLOR_DARK = QColor(235, 235, 235)   # labels on the dark-theme canvas
# Canvas backdrop / preview "paper" in the dark UI theme (see set_dark).
_DARK_PAPER    = 30
_ALIGN_LINE    = QColor(255, 140, 0, 240)   # "Align to Building Axes" cross/line/handle
_ALIGN_GRID    = QColor(0, 160, 255, 90)    # fixed reference grid during alignment

_HANDLE_SIZE = 10  # px


# ── PIL Image → QPixmap ───────────────────────────────────────────────────────

# Caps the actual pixmap texture handed to Qt/the compositor for the live
# preview canvas -- an oversized single QPixmap risks the same class of
# renderer instability this project already guards against for FreeCAD/
# QCAD/LibreCAD via CAD tiling (see layout.py's _CAD_TEXTURE_PIXEL_BUDGET /
# _CAD_DECODE_BUDGET), but the interactive canvas had no equivalent guard --
# a merged preview across a large scan-group project (wide combined extent
# at a fixed 0.02 m/px, see CloudLoader) can plausibly exceed it. This only
# ever downsamples the on-screen orientation preview, never a rendered
# export -- see pil_to_pixmap's returned scale factor, applied via
# QGraphicsPixmapItem.setScale() so the ORIGINAL pixel footprint (and every
# world<->scene coordinate mapping built from it) is completely unaffected.
_MAX_PREVIEW_PX = 8000


def preview_light_ink(img: Image.Image) -> Image.Image:
    """The top/side X-ray preview in its canonical "light" form: white ink,
    density carried by alpha (an "LA" image) -- i.e. rendered for a DARK
    background, like the default `dark_background = true` renders.

    The streaming preview renderer (and any preview_*.png cached before
    this existed) produces the opaque light-background form instead: dark
    ink on white paper ("L", density = 255 - grey). That converts exactly:
    alpha = 255 - grey. Anything else (already "LA", or a real-colour
    image) is returned unchanged."""
    if img.mode != "L":
        return img
    alpha = Image.eval(img, lambda v: 255 - v)
    return Image.merge("LA", (Image.new("L", img.size, 255), alpha))


def pil_to_pixmap(img: Image.Image, dark: bool = False) -> tuple[QPixmap, float]:
    """Returns (pixmap, scale): `scale` is how much the caller must
    QGraphicsPixmapItem.setScale() the result by to fill `img`'s original
    (pre-downsample) pixel footprint -- 1.0 when no downsampling occurred.

    A white-ink "LA" preview (see preview_light_ink) is themed here, the
    same trick ScanArcLightDark.FCMacro plays on FreeCAD's image planes:
    the white ink is multiplied by the ink tint -- white (x1) on the dark
    theme, black (x0) on the light one -- then laid over that theme's paper,
    giving an opaque 8-bit greyscale pixmap (a quarter of an RGBA one's
    memory). The light result is pixel-identical to the old dark-on-white
    preview."""
    scale = 1.0
    longest = max(img.width, img.height)
    if longest > _MAX_PREVIEW_PX:
        scale = longest / _MAX_PREVIEW_PX
        new_size = (max(1, round(img.width / scale)), max(1, round(img.height / scale)))
        img = img.resize(new_size, Image.Resampling.LANCZOS)
    if img.mode == "LA":
        grey, alpha = (np.asarray(b, dtype=np.float32) for b in img.split())
        ink = grey * (1.0 if dark else 0.0)            # multiply-tint
        paper = float(_DARK_PAPER if dark else 255)
        out = np.ascontiguousarray(
            (paper + (ink - paper) * (alpha / 255.0)).round().astype(np.uint8))
        qimg = QImage(out.data, out.shape[1], out.shape[0], out.shape[1],
                      QImage.Format.Format_Grayscale8).copy()
        return QPixmap.fromImage(qimg), scale
    if img.mode != "RGB":
        img = img.convert("RGB")
    data = img.tobytes("raw", "RGB")
    # .copy() forces an owned deep copy of the pixel data into the QImage
    # immediately -- without it, the QImage (and Qt's documented caveat
    # about implicit sharing extending to any un-detached copy derived from
    # it) can end up referencing `data` after this function returns and the
    # Python bytes object is garbage-collected. QPixmap.fromImage() below
    # should itself perform an owning conversion regardless, but this is
    # the standard, zero-cost-relative-to-the-alternative defensive pattern
    # for this exact QImage(buffer, w, h, stride, format) constructor.
    qimg = QImage(data, img.width, img.height, img.width * 3,
                  QImage.Format.Format_RGB888).copy()
    return QPixmap.fromImage(qimg), scale


# ── World ↔ scene coordinate transform ───────────────────────────────────────

class WorldTransform:
    """Maps world metres ↔ scene pixels for one canvas axis pair."""

    def __init__(
        self,
        u_min: float, u_max: float,
        v_min: float, v_max: float,
        img_w: int, img_h: int,
    ):
        self.u_min = u_min
        self.v_min = v_min
        self.u_range = max(u_max - u_min, 1e-9)
        self.v_range = max(v_max - v_min, 1e-9)
        self.img_w = img_w
        self.img_h = img_h
        self.px_per_m_u = img_w / self.u_range
        self.px_per_m_v = img_h / self.v_range

    def world_to_scene(self, u: float, v: float) -> QPointF:
        sx = (u - self.u_min) * self.px_per_m_u
        sy = self.img_h - (v - self.v_min) * self.px_per_m_v
        return QPointF(sx, sy)

    def scene_to_world(self, sx: float, sy: float) -> tuple[float, float]:
        u = self.u_min + sx / self.px_per_m_u
        v = self.v_min + (self.img_h - sy) / self.px_per_m_v
        return u, v

    def metres_to_px(self, metres: float) -> float:
        return metres * self.px_per_m_u


# ── Handle item ───────────────────────────────────────────────────────────────

class HandleItem(QGraphicsRectItem):
    """Small draggable square handle. Calls on_move(scene_x, scene_y) on user drag."""

    def __init__(self, parent: QGraphicsItem, on_move: Callable[[float, float], None]):
        s = _HANDLE_SIZE
        super().__init__(-s / 2, -s / 2, s, s, parent)
        self._on_move = on_move
        self.setPen(QPen(_HANDLE_BORDER, 1.5))
        self.setBrush(QBrush(_HANDLE_FILL))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        # Keep a constant, legible on-screen size regardless of the view's
        # zoom -- a handle isn't world geometry, it's a control, and at
        # zoom-out on a large project it used to shrink to unclickable
        # (real user report). Position still tracks its parent normally;
        # only the view's own scale/rotation is ignored. Safe here because
        # FacadeItem/PlanBandItem/PlanRegionItem never transform themselves
        # (they position children via already-scene-space coordinates), so
        # there's no parent transform for this flag to fight.
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
        self.setZValue(10)
        self.setVisible(False)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        p = self.pos()
        self._on_move(p.x(), p.y())


# ── Rotate handle ─────────────────────────────────────────────────────────────

class RotateHandleItem(QGraphicsEllipseItem):
    """Small draggable circular handle -- visually distinct from the square
    resize `HandleItem`s -- used by PlanRegionItem to set its rotation
    angle. Calls on_move(scene_x, scene_y) on user drag, same shape as
    HandleItem's callback, plus on_press()/on_release() bracketing the
    whole drag gesture (a plain mouse click with no move still fires both,
    with no on_move in between) -- PlanRegionItem uses these to snapshot
    the rectangle's half-extents ONCE at drag start and hold that fixed
    for the whole gesture, rather than re-deriving them on every
    mouse-move event from state (p1/p2/angle_deg) the previous move just
    wrote -- simpler to reason about, and doesn't depend on those three
    fields staying in perfect lockstep across the whole drag."""

    def __init__(
        self, parent: QGraphicsItem, on_move: Callable[[float, float], None],
        on_press: Callable[[], None] | None = None,
        on_release: Callable[[], None] | None = None,
    ):
        s = _HANDLE_SIZE
        super().__init__(-s / 2, -s / 2, s, s, parent)
        self._on_move = on_move
        self._on_press = on_press
        self._on_release = on_release
        self.setPen(QPen(_HANDLE_BORDER, 1.5))
        self.setBrush(QBrush(_HANDLE_FILL))
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        # Same zoom-invariant-size rationale as HandleItem.
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setZValue(11)   # above the square resize handles
        self.setVisible(False)

    def mousePressEvent(self, event):
        if self._on_press:
            self._on_press()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        p = self.pos()
        self._on_move(p.x(), p.y())

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self._on_release:
            self._on_release()


class AlignGridItem(QGraphicsItem):
    """Fixed reference grid shown alongside AlignHandleItem while "Align to
    Building Axes" is active: 1 m x 1 m world-space lines covering the
    whole VISIBLE VIEWPORT, not just the loaded preview's own extent --
    zooming out past the preview must keep the grid filling the window
    rather than truncating at the preview's edge (real user request).
    Deliberately NEVER rotates -- unlike the preview pixmap, which
    TopViewCanvas.set_preview_rotation spins live during a drag -- so it
    stays a stable, screen-orthogonal reference the user can align the
    visibly-rotating building against; simply never calling setRotation on
    this item is enough; it's a plain sibling of the pixmap item, not a
    child, so the pixmap's own rotation never propagates to it. Drawn
    directly in world_to_scene coordinates (scales with zoom, same as the
    preview image itself), unlike the zoom-invariant screen-pixel chrome
    AlignHandleItem/HandleItem use -- a real 1 m spacing needs to stay a
    real 1 m on screen at any zoom level.

    boundingRect() is a huge, effectively unbounded square purely so Qt
    never culls this item at any zoom/pan the view allows (see
    _CloudCanvas._ZOOM_MIN_RATIO); paint() only ever draws the lines
    actually covering `option.exposedRect` -- the real (much smaller,
    viewport-sized) region Qt is asking to be repainted -- so cost stays
    proportional to what's on screen, not to the nominal bounding box."""

    _SPACING_M = 1.0
    _BIG = 1_000_000.0   # px, boundingRect half-size

    def __init__(self, tf: WorldTransform):
        super().__init__()
        self._tf = tf
        self.setZValue(25)   # above the preview image (0), below the handle (30)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)

    def set_transform(self, tf: WorldTransform):
        self.prepareGeometryChange()
        self._tf = tf
        self.update()

    def boundingRect(self) -> QRectF:
        b = self._BIG
        return QRectF(-b, -b, 2 * b, 2 * b)

    @staticmethod
    def visible_world_bounds(
        tf: WorldTransform, exposed_rect: QRectF,
    ) -> tuple[float, float, float, float]:
        """(u_min, u_max, v_min, v_max) of the world-space area covering
        `exposed_rect` (scene/item coordinates -- see paint()'s
        `option.exposedRect`), regardless of whether it lies within `tf`'s
        own image extent. Pulled out of paint() as a plain function so the
        "cover whatever's actually visible, not just the loaded image"
        behaviour is unit-testable without a real QPainter."""
        corners = [
            tf.scene_to_world(exposed_rect.left(), exposed_rect.top()),
            tf.scene_to_world(exposed_rect.right(), exposed_rect.top()),
            tf.scene_to_world(exposed_rect.left(), exposed_rect.bottom()),
            tf.scene_to_world(exposed_rect.right(), exposed_rect.bottom()),
        ]
        u_min = min(c[0] for c in corners)
        u_max = max(c[0] for c in corners)
        v_min = min(c[1] for c in corners)
        v_max = max(c[1] for c in corners)
        return u_min, u_max, v_min, v_max

    def paint(self, painter: QPainter, option, widget=None):
        tf = self._tf
        s = self._SPACING_M
        u_min, u_max, v_min, v_max = self.visible_world_bounds(tf, option.exposedRect)

        painter.setPen(QPen(_ALIGN_GRID, 1.0))
        u = math.floor(u_min / s) * s
        while u <= u_max:
            painter.drawLine(tf.world_to_scene(u, v_min), tf.world_to_scene(u, v_max))
            u += s
        v = math.floor(v_min / s) * s
        while v <= v_max:
            painter.drawLine(tf.world_to_scene(u_min, v), tf.world_to_scene(u_max, v))
            v += s


class AlignHandleItem(QGraphicsItem):
    """"Align to Building Axes" rotation tool: a cross at local zero (world
    0, 0), a fixed-radius line out to a round draggable handle -- same
    visual language as PlanRegionItem's RotateHandleItem, but everything
    here (cross, line, handle) is drawn directly in this ONE item's own
    zoom-invariant screen-pixel space (ItemIgnoresTransformations on the
    item itself, rather than nesting a second ignore-transform child
    inside it) so the whole tool stays a constant, comfortably-draggable
    size at any zoom level -- there's no "region size" here to scale the
    handle offset by the way PlanRegionItem does.

    angle_deg uses the SAME degrees-CCW-from-world-+X convention as
    facade_alpha_degrees/north_deg, so a value read off the handle can be
    written to `north_deg` directly with no extra sign juggling -- see
    geometry.align_handle_angle_deg/align_handle_offset for the exact
    conversion. That conversion is deliberately chosen so the HANDLE
    itself visually sweeps in the SAME on-screen rotational sense as the
    live preview it drives (canvas.TopViewCanvas.set_preview_rotation,
    Qt's clockwise-positive setRotation): dragging the handle clockwise
    around the cross rotates the preview clockwise too, as if the two
    were mechanically attached -- a real user report on the previous sign
    (drag one way, preview visibly spins the other). This is purely a
    "which screen direction does a given angle_deg draw the handle at"
    choice, independent of how `north_deg` itself is consumed elsewhere
    (project.resolve_world_transform, freecad_macro, ifc_export) -- see
    geometry.py's "Align to Building Axes handle" section."""

    _RADIUS = 280       # px, cross-to-handle distance -- longer lever arm
                         # means more screen-pixels of drag per degree of
                         # rotation, for finer control (real user request)
    _HANDLE_R = 7       # px, draggable circle radius
    _CROSS_R = 9        # px, cross arm half-length
    _GRAB_R = 14        # px, generous hit-test radius around the handle

    def __init__(
        self, on_move: Callable[[float], None],
        on_press: Callable[[], None] | None = None,
        on_release: Callable[[], None] | None = None,
    ):
        super().__init__()
        self._angle_deg = 0.0
        self._on_move = on_move
        self._on_press = on_press
        self._on_release = on_release
        self._dragging = False
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setZValue(30)   # above every other canvas item/handle
        self.setAcceptedMouseButtons(Qt.MouseButton.LeftButton)
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    def set_angle(self, angle_deg: float):
        """External update (Reset, or initial show) -- not a drag."""
        self._angle_deg = angle_deg
        self.prepareGeometryChange()
        self.update()

    def angle(self) -> float:
        return self._angle_deg

    def _handle_local(self) -> QPointF:
        dx, dy = geometry.align_handle_offset(self._angle_deg, self._RADIUS)
        return QPointF(dx, dy)

    def boundingRect(self) -> QRectF:
        pad = self._HANDLE_R + 4
        r = self._RADIUS + pad
        return QRectF(-r, -r, 2 * r, 2 * r)

    def paint(self, painter: QPainter, option, widget=None):
        painter.setPen(QPen(_ALIGN_LINE, 2.0))
        painter.drawLine(QPointF(-self._CROSS_R, 0), QPointF(self._CROSS_R, 0))
        painter.drawLine(QPointF(0, -self._CROSS_R), QPointF(0, self._CROSS_R))
        h = self._handle_local()
        painter.drawLine(QPointF(0, 0), h)
        painter.setBrush(QBrush(_HANDLE_FILL))
        painter.setPen(QPen(_ALIGN_LINE, 1.5))
        painter.drawEllipse(h, self._HANDLE_R, self._HANDLE_R)

    def _hit_handle(self, pos: QPointF) -> bool:
        h = self._handle_local()
        return math.hypot(pos.x() - h.x(), pos.y() - h.y()) <= self._GRAB_R

    def mousePressEvent(self, event):
        if self._hit_handle(event.pos()):
            self._dragging = True
            if self._on_press:
                self._on_press()
            event.accept()
            return
        event.ignore()

    def mouseMoveEvent(self, event):
        if not self._dragging:
            event.ignore()
            return
        p = event.pos()
        self._angle_deg = geometry.align_handle_angle_deg(p.x(), p.y())
        self.prepareGeometryChange()
        self.update()
        self._on_move(self._angle_deg)
        event.accept()

    def mouseReleaseEvent(self, event):
        if not self._dragging:
            event.ignore()
            return
        self._dragging = False
        if self._on_release:
            self._on_release()
        event.accept()


# ── Direction triangle ────────────────────────────────────────────────────────

class DirectionTriangle(QGraphicsPolygonItem):
    """
    Triangle at facade/section midpoint indicating the viewing/cut direction.
    Click to reverse P1/P2 (flips the direction).

    Points toward -n (opposite of FacadeItem._uvn's n, the CLI's +w/outward
    side) -- i.e. into the cut, the way you're looking when you view the
    render. This is purely a display rotation: the front/back rectangle,
    handles, and the actual CLI render all still key off +n unchanged, so
    flipping this arrow never changes what gets rendered, only which way the
    icon points.
    """
    _SIZE = 22  # half-size in scene pixels

    def __init__(self, parent: QGraphicsItem, on_reverse: Callable):
        super().__init__(parent)
        self._on_reverse = on_reverse
        s = self._SIZE
        self.setPolygon(QPolygonF([
            QPointF(s,       0),
            QPointF(-s * 0.6,  s * 0.7),
            QPointF(-s * 0.6, -s * 0.7),
        ]))
        self.setBrush(QBrush(QColor(255, 165, 0, 210)))
        self.setPen(QPen(QColor(180, 80, 0, 200), 1.5))
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setAcceptHoverEvents(True)
        # Same zoom-invariant-size rationale as HandleItem above. Its own
        # setRotation() call (see _rebuild) is unaffected -- this flag only
        # ignores INHERITED transforms (the view's zoom), not the item's own
        # explicit rotation, so the direction arrow keeps pointing correctly.
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)
        self.setZValue(12)  # above handles (z=10) so it's always clickable
        self.setToolTip(
            "Points in the direction of the cut/view.\n"
            "Click to flip P1/P2 if it points the wrong way."
        )

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._on_reverse()
            event.accept()
        else:
            super().mousePressEvent(event)

    def hoverEnterEvent(self, event):
        self.setBrush(QBrush(QColor(255, 220, 0, 255)))
        super().hoverEnterEvent(event)

    def hoverLeaveEvent(self, event):
        self.setBrush(QBrush(QColor(255, 165, 0, 210)))
        super().hoverLeaveEvent(event)


# ── Facade / Section item (top view) ─────────────────────────────────────────

class FacadeItem(QGraphicsItem):
    """
    Facades: drawn as a single thick line with direction triangle.
    Sections: drawn as a rectangle with depth (w_front/w_back handles).
    """

    def __init__(
        self,
        p1: list[float],
        p2: list[float],
        w_front: float,
        w_back: float,
        name: str,
        sec_type: str,   # "facade" or "section"
        tf: WorldTransform,
        on_geometry_changed: Callable,
        on_selected: Callable,
        on_reverse: Callable,
    ):
        super().__init__()
        self._p1 = list(p1)
        self._p2 = list(p2)
        self._w_front = w_front
        self._w_back  = w_back
        self._name    = name
        self._sec_type = sec_type
        self._tf      = tf
        self._on_geom = on_geometry_changed
        self._on_sel  = on_selected
        self._selected = False

        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(2)

        font = QFont("Sans", 9)
        font.setBold(True)
        self._label = QGraphicsTextItem(self)
        self._label.setFont(font)
        self._label.setDefaultTextColor(_LABEL_COLOR)
        # Same zoom-invariant-size rationale as HandleItem -- a name label
        # shrinking to unreadable at zoom-out is the same complaint as a
        # handle shrinking to unclickable.
        self._label.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)

        self._h_dir = DirectionTriangle(self, on_reverse)

        self._h_p1  = HandleItem(self, self._move_p1)
        self._h_p2  = HandleItem(self, self._move_p2)

        if sec_type == "section":
            self._h_front = HandleItem(self, self._move_front)
            self._h_back  = HandleItem(self, self._move_back)
        else:
            self._h_front = None
            self._h_back  = None

        self._drag_origin_world: tuple[float, float] | None = None
        self._drag_p1_start: list[float] | None = None
        self._drag_p2_start: list[float] | None = None

        self._rebuild()

    # ── geometry helpers ──────────────────────────────────────────────────────

    def _uvn(self):
        p1 = np.array(self._p1)
        p2 = np.array(self._p2)
        d  = p2 - p1
        length = np.linalg.norm(d)
        if length < 1e-9:
            length = 1e-9
        u = d / length
        # Outward normal = u_hat × ẑ = (uy, -ux), matching
        # geometry.define_vertical_plane: positive w (w_front, camera side)
        # is on THIS side of the line, so the rectangle and triangle show
        # exactly the slab the CLI renders.
        n = np.array([u[1], -u[0]])
        return u, n

    def _corners_scene(self):
        # Sections only (facades have no rectangle). w_front extends along
        # -n -- the direction the triangle points, matching cli._vertical_bounds
        # -- and w_back along +n (behind the viewer), matching it too.
        tf = self._tf
        p1 = np.array(self._p1)
        p2 = np.array(self._p2)
        _, n = self._uvn()
        front_p1 = p1 - n * self._w_front
        front_p2 = p2 - n * self._w_front
        back_p1  = p1 + n * self._w_back
        back_p2  = p2 + n * self._w_back
        return [
            tf.world_to_scene(front_p1[0], front_p1[1]),
            tf.world_to_scene(front_p2[0], front_p2[1]),
            tf.world_to_scene(back_p2[0],  back_p2[1]),
            tf.world_to_scene(back_p1[0],  back_p1[1]),
        ]

    def _rebuild(self):
        tf = self._tf
        p1s = tf.world_to_scene(self._p1[0], self._p1[1])
        p2s = tf.world_to_scene(self._p2[0], self._p2[1])
        _, n = self._uvn()

        self._h_p1.setPos(p1s)
        self._h_p2.setPos(p2s)

        mid_world = [(self._p1[0] + self._p2[0]) / 2,
                     (self._p1[1] + self._p2[1]) / 2]

        if self._sec_type == "section" and self._h_front is not None:
            # Matches _corners_scene: front along -n (the triangle side),
            # back along +n (behind the viewer).
            front_mid = tf.world_to_scene(
                mid_world[0] - n[0] * self._w_front,
                mid_world[1] - n[1] * self._w_front,
            )
            back_mid = tf.world_to_scene(
                mid_world[0] + n[0] * self._w_back,
                mid_world[1] + n[1] * self._w_back,
            )
            self._h_front.setPos(front_mid)
            self._h_back.setPos(back_mid)

        # Direction triangle: points toward -n, i.e. into the cut/view
        # direction (opposite of the CLI's +w/outward n -- see
        # DirectionTriangle's docstring). The rectangle/handles above still
        # use +n unchanged, so this is a display-only rotation.
        mid_scene = tf.world_to_scene(mid_world[0], mid_world[1])
        n_tip_scene = tf.world_to_scene(
            mid_world[0] - float(n[0]),
            mid_world[1] - float(n[1]),
        )
        dx = n_tip_scene.x() - mid_scene.x()
        dy = n_tip_scene.y() - mid_scene.y()
        dist = math.sqrt(dx * dx + dy * dy)
        tri_angle = math.degrees(math.atan2(dy, dx)) if dist > 0.01 else 0.0
        self._h_dir.setPos(mid_scene)
        self._h_dir.setRotation(tri_angle)

        # Label: offset slightly toward where the shape actually sits -- for
        # a section that's -n (the w_front/triangle side); for a facade
        # (no rectangle to stay near) it's +n as before.
        if self._sec_type == "section":
            off = -max(self._w_front * 0.3, 0.2)
        else:
            off = 0.5
        lbl_scene = tf.world_to_scene(
            self._p1[0] + float(n[0]) * off,
            self._p1[1] + float(n[1]) * off,
        )
        self._label.setPlainText(self._name)
        self._label.setPos(lbl_scene)

        self.prepareGeometryChange()

    def boundingRect(self) -> QRectF:
        tf = self._tf
        if self._sec_type == "facade":
            p1s = tf.world_to_scene(self._p1[0], self._p1[1])
            p2s = tf.world_to_scene(self._p2[0], self._p2[1])
            xs  = [p1s.x(), p2s.x()]
            ys  = [p1s.y(), p2s.y()]
            pad = max(_HANDLE_SIZE, DirectionTriangle._SIZE) + 4
            return QRectF(
                min(xs) - pad, min(ys) - pad,
                max(xs) - min(xs) + 2 * pad,
                max(ys) - min(ys) + 2 * pad,
            )
        else:
            corners = self._corners_scene()
            xs = [c.x() for c in corners]
            ys = [c.y() for c in corners]
            pad = _HANDLE_SIZE + 4
            return QRectF(
                min(xs) - pad, min(ys) - pad,
                max(xs) - min(xs) + 2 * pad,
                max(ys) - min(ys) + 2 * pad,
            )

    def paint(self, painter: QPainter, option, widget=None):
        tf = self._tf
        p1s = tf.world_to_scene(self._p1[0], self._p1[1])
        p2s = tf.world_to_scene(self._p2[0], self._p2[1])

        if self._sec_type == "facade":
            color = _FACADE_SEL if self._selected else _FACADE_LINE
            painter.setPen(QPen(color, 3.5 if self._selected else 2.5))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawLine(p1s, p2s)
        else:
            corners = self._corners_scene()
            fill = _SECTION_SEL if self._selected else _SECTION_FILL
            poly = QPolygonF(corners)

            painter.setBrush(QBrush(fill))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawPolygon(poly)

            border_pen = QPen(_SECTION_LINE, 1.8)
            border_pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(border_pen)
            painter.drawPolygon(poly)

            pen = QPen(_SECTION_LINE, 3.5 if self._selected else 2.5)
            painter.setPen(pen)
            painter.drawLine(p1s, p2s)

    # ── handle callbacks ──────────────────────────────────────────────────────

    def _move_p1(self, sx: float, sy: float):
        u, v = self._tf.scene_to_world(sx, sy)
        self._p1 = _lock_to_line([u, v], anchor=self._p2, moving=self._p1)
        self._rebuild()
        self._on_geom(self._p1, self._p2, self._w_front, self._w_back)

    def _move_p2(self, sx: float, sy: float):
        u, v = self._tf.scene_to_world(sx, sy)
        self._p2 = _lock_to_line([u, v], anchor=self._p1, moving=self._p2)
        self._rebuild()
        self._on_geom(self._p1, self._p2, self._w_front, self._w_back)

    def _move_front(self, sx: float, sy: float):
        # Front handle extends along -n (the triangle side, matches
        # _corners_scene / cli._vertical_bounds).
        u_world, v_world = self._tf.scene_to_world(sx, sy)
        _, n = self._uvn()
        mid = [(self._p1[0] + self._p2[0]) / 2, (self._p1[1] + self._p2[1]) / 2]
        dp = [u_world - mid[0], v_world - mid[1]]
        dist = -(dp[0] * n[0] + dp[1] * n[1])
        self._w_front = max(0.01, dist)
        self._rebuild()
        self._on_geom(self._p1, self._p2, self._w_front, self._w_back)

    def _move_back(self, sx: float, sy: float):
        # Back handle extends along +n (behind the viewer).
        u_world, v_world = self._tf.scene_to_world(sx, sy)
        _, n = self._uvn()
        mid = [(self._p1[0] + self._p2[0]) / 2, (self._p1[1] + self._p2[1]) / 2]
        dp = [u_world - mid[0], v_world - mid[1]]
        dist = dp[0] * n[0] + dp[1] * n[1]
        self._w_back = max(0.01, dist)
        self._rebuild()
        self._on_geom(self._p1, self._p2, self._w_front, self._w_back)

    # ── public API ────────────────────────────────────────────────────────────

    def set_selected(self, selected: bool):
        self._selected = selected
        self.setZValue(20 if selected else 2)
        self._h_p1.setVisible(selected)
        self._h_p2.setVisible(selected)
        if self._h_front is not None:
            self._h_front.setVisible(selected)
        if self._h_back is not None:
            self._h_back.setVisible(selected)
        self.update()

    def set_geometry(self, p1, p2, w_front, w_back):
        self._p1 = list(p1)
        self._p2 = list(p2)
        self._w_front = w_front
        self._w_back  = w_back
        self._rebuild()
        self.update()

    def set_name(self, name: str):
        self._name = name
        self._label.setPlainText(name)
        self.update()

    def set_transform(self, tf: WorldTransform):
        self._tf = tf
        self._rebuild()
        self.update()

    @property
    def p1(self): return list(self._p1)
    @property
    def p2(self): return list(self._p2)
    @property
    def w_front(self): return self._w_front
    @property
    def w_back(self): return self._w_back
    @property
    def name(self): return self._name
    @property
    def sec_type(self): return self._sec_type

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            u, v = self._tf.scene_to_world(event.scenePos().x(), event.scenePos().y())
            self._drag_origin_world = (u, v)
            self._drag_p1_start = list(self._p1)
            self._drag_p2_start = list(self._p2)
        self._on_sel(self)
        event.accept()

    def mouseMoveEvent(self, event):
        if (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_origin_world:
            u, v = self._tf.scene_to_world(event.scenePos().x(), event.scenePos().y())
            du = u - self._drag_origin_world[0]
            dv = v - self._drag_origin_world[1]
            self._p1 = [self._drag_p1_start[0] + du, self._drag_p1_start[1] + dv]
            self._p2 = [self._drag_p2_start[0] + du, self._drag_p2_start[1] + dv]
            self._rebuild()
            self._on_geom(self._p1, self._p2, self._w_front, self._w_back)
        event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_origin_world = None
        event.accept()


# ── Plan band item (side view) ────────────────────────────────────────────────

class PlanBandItem(QGraphicsItem):
    """
    Horizontal band in the side-view canvas representing a floor plan slice
    (or, with `x_range` set, one plan REGION's own z_bottom/z_top -- see
    PlanRegionItem in the top-view canvas, which owns that XY footprint).
    Top/bottom edges are draggable handles; a plan's own band always spans
    the full canvas width, a region's band is restricted to its rectangle's
    world-X extent -- "same width [in the side view] as [its] rectangle"
    (in the top view), read-only here (only Z is edited from this side).
    """

    def __init__(
        self,
        z_bottom: float,
        z_top: float,
        name: str,
        tf: WorldTransform,
        on_geometry_changed: Callable,
        on_selected: Callable,
        x_range: tuple[float, float] | None = None,
        is_region: bool = False,
    ):
        super().__init__()
        self._z_bottom = z_bottom
        self._z_top    = z_top
        self._name     = name
        self._tf       = tf
        self._on_geom  = on_geometry_changed
        self._on_sel   = on_selected
        self._selected = False
        self._x_range  = x_range   # world (x_min, x_max); None = full width
        self._is_region = is_region

        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(3 if is_region else 2)

        font = QFont("Sans", 9)
        font.setBold(True)
        self._label = QGraphicsTextItem(self)
        self._label.setFont(font)
        self._label.setDefaultTextColor(_LABEL_COLOR)
        # Same zoom-invariant-size rationale as HandleItem -- a name label
        # shrinking to unreadable at zoom-out is the same complaint as a
        # handle shrinking to unclickable.
        self._label.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)

        self._h_top    = HandleItem(self, self._move_top)
        self._h_bottom = HandleItem(self, self._move_bottom)

        self._rebuild()

    def _scene_x_range(self) -> tuple[float, float]:
        """(sx_left, sx_right) in scene px for this band's horizontal extent."""
        if self._x_range is None:
            return 0.0, float(self._tf.img_w)
        x_min, x_max = self._x_range
        sx0 = self._tf.world_to_scene(x_min, 0).x()
        sx1 = self._tf.world_to_scene(x_max, 0).x()
        return (sx0, sx1) if sx0 <= sx1 else (sx1, sx0)

    def _rebuild(self):
        tf = self._tf
        sx0, sx1 = self._scene_x_range()
        sy_top    = tf.world_to_scene(0, self._z_top).y()
        sy_bottom = tf.world_to_scene(0, self._z_bottom).y()

        mid_x = (sx0 + sx1) / 2
        self._h_top.setPos(QPointF(mid_x, sy_top))
        self._h_bottom.setPos(QPointF(mid_x, sy_bottom))

        lbl_y = (sy_top + sy_bottom) / 2 - 8
        self._label.setPlainText(self._name)
        self._label.setPos(QPointF(sx0 + 8.0, lbl_y))

        self.prepareGeometryChange()

    def boundingRect(self) -> QRectF:
        tf = self._tf
        sx0, sx1 = self._scene_x_range()
        sy_top    = tf.world_to_scene(0, self._z_top).y()
        sy_bottom = tf.world_to_scene(0, self._z_bottom).y()
        y0 = min(sy_top, sy_bottom) - _HANDLE_SIZE
        h  = abs(sy_bottom - sy_top) + 2 * _HANDLE_SIZE
        return QRectF(sx0 - _HANDLE_SIZE, y0, (sx1 - sx0) + 2 * _HANDLE_SIZE, h)

    def paint(self, painter: QPainter, option, widget=None):
        tf = self._tf
        sx0, sx1 = self._scene_x_range()
        sy_top    = tf.world_to_scene(0, self._z_top).y()
        sy_bottom = tf.world_to_scene(0, self._z_bottom).y()
        y0 = min(sy_top, sy_bottom)
        h  = abs(sy_bottom - sy_top)

        fill_sel, fill_default, line = (
            (_REGION_SEL, _REGION_FILL, _REGION_LINE) if self._is_region
            else (_PLAN_SEL, _PLAN_FILL, _PLAN_LINE)
        )
        fill = fill_sel if self._selected else fill_default
        painter.setBrush(QBrush(fill))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRect(QRectF(sx0, y0, sx1 - sx0, h))

        lw = 2.5 if self._selected else 1.8
        border = QPen(line, lw)
        painter.setPen(border)
        painter.drawLine(QPointF(sx0, sy_top),    QPointF(sx1, sy_top))
        painter.drawLine(QPointF(sx0, sy_bottom), QPointF(sx1, sy_bottom))
        if self._is_region:
            # Side edges too -- a region band doesn't span the full canvas
            # width like a plan band does, so its horizontal extent needs
            # to read clearly as a bounded slice, not an accidental crop.
            painter.drawLine(QPointF(sx0, sy_top), QPointF(sx0, sy_bottom))
            painter.drawLine(QPointF(sx1, sy_top), QPointF(sx1, sy_bottom))

    def _move_top(self, _sx: float, sy: float):
        _, z = self._tf.scene_to_world(0, sy)
        self._z_top = max(self._z_bottom + 0.01, z)
        self._rebuild()
        self._on_geom(self._z_bottom, self._z_top)

    def _move_bottom(self, _sx: float, sy: float):
        _, z = self._tf.scene_to_world(0, sy)
        self._z_bottom = min(self._z_top - 0.01, z)
        self._rebuild()
        self._on_geom(self._z_bottom, self._z_top)

    def set_selected(self, selected: bool):
        self._selected = selected
        self.setZValue((21 if self._is_region else 20) if selected else
                       (3 if self._is_region else 2))
        self._h_top.setVisible(selected)
        self._h_bottom.setVisible(selected)
        self.update()

    def set_geometry(self, z_bottom: float, z_top: float):
        self._z_bottom = z_bottom
        self._z_top    = z_top
        self._rebuild()
        self.update()

    def set_x_range(self, x_range: tuple[float, float] | None):
        """Update a region band's horizontal extent (called when its
        rectangle is moved/resized in the top-view canvas)."""
        self._x_range = x_range
        self._rebuild()
        self.update()

    def set_name(self, name: str):
        self._name = name
        self._label.setPlainText(name)
        self.update()

    def set_transform(self, tf: WorldTransform):
        self._tf = tf
        self._rebuild()
        self.update()

    @property
    def z_bottom(self): return self._z_bottom
    @property
    def z_top(self):    return self._z_top
    @property
    def name(self):     return self._name

    def mousePressEvent(self, event):
        self._on_sel(self)
        event.accept()


# ── Plan region item (top view) ───────────────────────────────────────────────

class PlanRegionItem(QGraphicsItem):
    """
    Rectangle in the top-view canvas: one plan REGION's XY footprint (see
    PlanDef.regions / PlanRegionDef). `p1`/`p2` are two diagonally opposite
    corners and `angle_deg` rotates the rectangle about their midpoint
    (degrees, CCW from world +X) -- see geometry.py's rotated-rectangle
    helpers for the math. Given the diagonal and an angle, `p1`/`p2` are
    themselves exactly two of the rectangle's four true corners, so the
    existing free corner-drag (`_move_p1`/`_move_p2`) is ALREADY the
    correct "resize a rotated rectangle" interaction with no logic change
    -- only painting/bounds/the rotate handle's position need the actual
    4-corner reconstruction. Two corner handles resize, one circular handle
    (above the top edge, in the rectangle's own rotated frame) sets the
    angle, and dragging the body moves both corners together -- same
    interaction shape as FacadeItem's own p1/p2 + body-drag, deliberately
    mirrored so the two drawing tools feel alike.

    The corresponding side-view PlanBandItem (this region's Z range) reads
    its horizontal extent from this item's world-space AABB (NOT simply
    p1/p2's X range once rotated) via `on_geometry_changed` -- see
    MainWindow._canvas_region_changed.
    """

    def __init__(
        self,
        p1: list[float],
        p2: list[float],
        name: str,
        tf: WorldTransform,
        on_geometry_changed: Callable,
        on_selected: Callable,
        angle_deg: float = 0.0,
    ):
        super().__init__()
        self._p1 = list(p1)
        self._p2 = list(p2)
        self._angle_deg = angle_deg
        self._name = name
        self._tf = tf
        self._on_geom = on_geometry_changed
        self._on_sel = on_selected
        self._selected = False

        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(3)

        font = QFont("Sans", 9)
        font.setBold(True)
        self._label = QGraphicsTextItem(self)
        self._label.setFont(font)
        self._label.setDefaultTextColor(_LABEL_COLOR)
        # Same zoom-invariant-size rationale as HandleItem -- a name label
        # shrinking to unreadable at zoom-out is the same complaint as a
        # handle shrinking to unclickable.
        self._label.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIgnoresTransformations, True)

        self._h_p1 = HandleItem(self, self._move_p1)
        self._h_p2 = HandleItem(self, self._move_p2)
        self._h_rotate = RotateHandleItem(
            self, self._move_rotate,
            on_press=self._rotate_drag_start, on_release=self._rotate_drag_end,
        )

        self._drag_origin_world: tuple[float, float] | None = None
        self._drag_p1_start: list[float] | None = None
        self._drag_p2_start: list[float] | None = None
        # Snapshot of (hw, hh) taken ONCE at rotate-drag start (see
        # RotateHandleItem's docstring) -- None outside a drag, in which
        # case _resized_corners_for_angle falls back to a live recompute
        # (used by set_angle and by tests calling _move_rotate directly).
        self._rotate_start_hw: float | None = None
        self._rotate_start_hh: float | None = None

        self._rebuild()

    # ── geometry helpers ──────────────────────────────────────────────────────

    def _corners_world(self) -> list[tuple[float, float]]:
        return geometry.rotated_rect_corners(self._p1, self._p2, self._angle_deg)

    def _world_aabb(self) -> tuple[float, float, float, float]:
        """(x_min, y_min, x_max, y_max) of the rotated rectangle."""
        return geometry.rotated_rect_aabb(self._p1, self._p2, self._angle_deg)

    def _rotate_handle_world(self) -> tuple[float, float]:
        """World position of the rotate handle: above the rectangle's own
        top edge (its local +v axis), offset proportionally to its own
        half-height so it scales with the rectangle instead of needing a
        fixed pixel/zoom-dependent offset (there's no zoom-changed signal
        to keep such an offset in sync)."""
        cx, cy, _hw, hh = geometry.rotated_rect_center_half_extents(
            self._p1, self._p2, self._angle_deg,
        )
        rad = math.radians(self._angle_deg)
        e2 = (-math.sin(rad), math.cos(rad))
        offset = max(hh, 0.2) * 1.25
        return cx + e2[0] * offset, cy + e2[1] * offset

    def _corners_scene(self):
        tf = self._tf
        return [tf.world_to_scene(x, y) for x, y in self._corners_world()]

    def _rebuild(self):
        tf = self._tf
        self._h_p1.setPos(tf.world_to_scene(*self._p1))
        self._h_p2.setPos(tf.world_to_scene(*self._p2))
        self._h_rotate.setPos(tf.world_to_scene(*self._rotate_handle_world()))
        corners = self._corners_scene()
        top_left = min(corners, key=lambda pt: pt.y())
        self._label.setPlainText(self._name)
        self._label.setPos(QPointF(min(c.x() for c in corners) + 4.0,
                                    top_left.y() - 20.0))
        self.prepareGeometryChange()

    def boundingRect(self) -> QRectF:
        corners = self._corners_scene()
        rot_scene = self._h_rotate.pos()
        xs = [c.x() for c in corners] + [rot_scene.x()]
        ys = [c.y() for c in corners] + [rot_scene.y()]
        pad = _HANDLE_SIZE + 22   # extra headroom for the label above
        return QRectF(min(xs) - pad, min(ys) - pad,
                      (max(xs) - min(xs)) + 2 * pad, (max(ys) - min(ys)) + 2 * pad)

    def paint(self, painter: QPainter, option, widget=None):
        corners = self._corners_scene()
        poly = QPolygonF(corners)
        fill = _REGION_SEL if self._selected else _REGION_FILL
        painter.setBrush(QBrush(fill))
        painter.setPen(QPen(_REGION_LINE, 2.5 if self._selected else 1.8))
        painter.drawPolygon(poly)
        if self._selected:
            # A thin line from the top edge's midpoint to the rotate handle
            # makes the handle read as "attached to this edge", not floating.
            cx, cy, _hw, hh = geometry.rotated_rect_center_half_extents(
                self._p1, self._p2, self._angle_deg,
            )
            rad = math.radians(self._angle_deg)
            e2 = (-math.sin(rad), math.cos(rad))
            edge_scene = self._tf.world_to_scene(cx + e2[0] * hh, cy + e2[1] * hh)
            painter.setPen(QPen(_REGION_LINE, 1.2, Qt.PenStyle.DashLine))
            painter.drawLine(edge_scene, self._h_rotate.pos())

    # ── handle callbacks ──────────────────────────────────────────────────────

    def _move_p1(self, sx: float, sy: float):
        self._p1 = list(self._tf.scene_to_world(sx, sy))
        self._rebuild()
        self._on_geom(self._p1, self._p2, self._angle_deg)

    def _move_p2(self, sx: float, sy: float):
        self._p2 = list(self._tf.scene_to_world(sx, sy))
        self._rebuild()
        self._on_geom(self._p1, self._p2, self._angle_deg)

    def _rotate_drag_start(self):
        """Snapshot (hw, hh) ONCE at the start of a rotate-handle drag, so
        _resized_corners_for_angle uses a fixed reference size for the
        whole gesture instead of re-deriving it, on every mouse-move event,
        from state (p1/p2/angle_deg) the previous move just wrote. Both
        give the same result in practice (each write leaves p1/p2/angle_deg
        mutually consistent, so re-deriving is a well-conditioned same-angle
        round-trip, not an accumulating one) -- the snapshot is the more
        robust design regardless, since it doesn't depend on that
        consistency holding across the whole gesture."""
        _cx, _cy, hw, hh = geometry.rotated_rect_center_half_extents(
            self._p1, self._p2, self._angle_deg,
        )
        self._rotate_start_hw, self._rotate_start_hh = hw, hh

    def _rotate_drag_end(self):
        self._rotate_start_hw = self._rotate_start_hh = None

    def _resized_corners_for_angle(
        self, new_angle_deg: float,
    ) -> tuple[list[float], list[float]]:
        """p1/p2 that preserve the rectangle's CURRENT size (hw, hh) at a
        new orientation. Needed because hw/hh are derived from the p1/p2
        diagonal decomposed at the CURRENT angle -- naively holding p1/p2
        fixed while changing only angle_deg doesn't rotate the rectangle,
        it shears it (a square can collapse to a zero-height sliver at 45
        degrees). Used by both the rotate-handle drag and the props
        panel's numeric angle field, so they can't disagree.

        Uses the drag-start (hw, hh) snapshot when one is active (see
        _rotate_drag_start), falling back to a live recompute otherwise
        (set_angle, or a direct call with no drag in progress)."""
        cx = (self._p1[0] + self._p2[0]) / 2.0
        cy = (self._p1[1] + self._p2[1]) / 2.0
        if self._rotate_start_hw is not None:
            hw, hh = self._rotate_start_hw, self._rotate_start_hh
        else:
            _cx, _cy, hw, hh = geometry.rotated_rect_center_half_extents(
                self._p1, self._p2, self._angle_deg,
            )
        rad = math.radians(new_angle_deg)
        e1 = (math.cos(rad), math.sin(rad))
        e2 = (-math.sin(rad), math.cos(rad))
        p1 = [cx - hw * e1[0] - hh * e2[0], cy - hw * e1[1] - hh * e2[1]]
        p2 = [cx + hw * e1[0] + hh * e2[0], cy + hw * e1[1] + hh * e2[1]]
        return p1, p2

    def _move_rotate(self, sx: float, sy: float):
        # World space only: WorldTransform Y-flips scene coordinates, so an
        # angle computed from scene-space deltas would silently have the
        # wrong sign (unlike DirectionTriangle's cosmetic setRotation call,
        # which is scene-space but purely a display rotation with no effect
        # on real geometry).
        mx, my = self._tf.scene_to_world(sx, sy)
        cx = (self._p1[0] + self._p2[0]) / 2.0
        cy = (self._p1[1] + self._p2[1]) / 2.0
        new_angle = math.degrees(math.atan2(my - cy, mx - cx)) - 90.0
        self._p1, self._p2 = self._resized_corners_for_angle(new_angle)
        self._angle_deg = new_angle
        self._rebuild()
        self._on_geom(self._p1, self._p2, self._angle_deg)

    # ── public API ────────────────────────────────────────────────────────────

    def set_selected(self, selected: bool):
        self._selected = selected
        self.setZValue(20 if selected else 3)
        self._h_p1.setVisible(selected)
        self._h_p2.setVisible(selected)
        self._h_rotate.setVisible(selected)
        self.update()

    def set_geometry(self, p1, p2, angle_deg: float | None = None):
        """Set p1/p2 (and, if given, angle_deg) directly -- for pushing an
        already-consistent (p1, p2, angle) triple from external state (TOML
        load, undo/redo) into the canvas. Omitting angle_deg keeps the
        current one, rather than silently resetting it to 0. To change
        ONLY the angle while preserving the rectangle's current size, use
        set_angle() instead -- naively keeping p1/p2 fixed here while
        passing a new angle_deg would shear the rectangle, not rotate it."""
        self._p1 = list(p1)
        self._p2 = list(p2)
        if angle_deg is not None:
            self._angle_deg = angle_deg
        self._rebuild()
        self.update()

    def set_angle(self, angle_deg: float):
        """Rotate to an exact angle (e.g. from the props panel's numeric
        field), preserving the rectangle's current size -- same size-
        preserving math as dragging the rotate handle (_move_rotate)."""
        # Discard any drag-start snapshot first: an interrupted rotate drag
        # (item rebuilt/hidden mid-gesture without a mouseReleaseEvent)
        # could otherwise leave a stale (hw, hh) for this call to reuse.
        self._rotate_start_hw = self._rotate_start_hh = None
        self._p1, self._p2 = self._resized_corners_for_angle(angle_deg)
        self._angle_deg = angle_deg
        self._rebuild()
        self.update()

    def set_name(self, name: str):
        self._name = name
        self._label.setPlainText(name)
        self.update()

    def set_transform(self, tf: WorldTransform):
        self._tf = tf
        self._rebuild()
        self.update()

    @property
    def p1(self): return list(self._p1)
    @property
    def p2(self): return list(self._p2)
    @property
    def angle_deg(self): return self._angle_deg
    @property
    def name(self): return self._name
    @property
    def world_x_range(self) -> tuple[float, float]:
        x_min, _, x_max, _ = self._world_aabb()
        return x_min, x_max

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            u, v = self._tf.scene_to_world(event.scenePos().x(), event.scenePos().y())
            self._drag_origin_world = (u, v)
            self._drag_p1_start = list(self._p1)
            self._drag_p2_start = list(self._p2)
        self._on_sel(self)
        event.accept()

    def mouseMoveEvent(self, event):
        if (event.buttons() & Qt.MouseButton.LeftButton) and self._drag_origin_world:
            u, v = self._tf.scene_to_world(event.scenePos().x(), event.scenePos().y())
            du = u - self._drag_origin_world[0]
            dv = v - self._drag_origin_world[1]
            self._p1 = [self._drag_p1_start[0] + du, self._drag_p1_start[1] + dv]
            self._p2 = [self._drag_p2_start[0] + du, self._drag_p2_start[1] + dv]
            self._rebuild()
            self._on_geom(self._p1, self._p2, self._angle_deg)
        event.accept()

    def mouseReleaseEvent(self, event):
        self._drag_origin_world = None
        event.accept()


# ── Base canvas ───────────────────────────────────────────────────────────────

class _CloudCanvas(QGraphicsView):
    item_selected = pyqtSignal(object)

    def __init__(self, parent=None):
        super().__init__(parent)
        scene = QGraphicsScene(self)
        self.setScene(scene)
        self.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        self.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setResizeAnchor(QGraphicsView.ViewportAnchor.AnchorViewCenter)
        # White, not the previous dark grey -- real user report: against the
        # rendered PNGs' own white paper background (see xray-algorithm.md),
        # a dark canvas backdrop made the preview look like it was floating
        # in a letterboxed frame rather than filling the window.
        # (Dark-theme counterpart: see set_dark.)
        self.setBackgroundBrush(QBrush(QColor(255, 255, 255)))
        self._dark = False
        self._src_img: Image.Image | None = None
        # File drops (.toml project / point-cloud files) are handled by
        # MainWindow. QGraphicsView accepts drops by default and its scene
        # swallows the drag events, which made drops over the canvas dead
        # zones — opt out entirely so they propagate up to the window.
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        self._bg_item: QGraphicsPixmapItem | None = None
        self._px_scale: float = 1.0
        self._tf: WorldTransform | None = None
        self._fit_scale: float | None = None   # view scale set by the last fit_view()
        self._items: list = []
        self._selected: object | None = None
        self._draw_mode: str | None = None
        self._draw_start: QPointF | None = None
        self._draw_preview: QGraphicsItem | None = None
        self._pan_last: QPoint | None = None   # right-mouse pan state

    # ── background image ──────────────────────────────────────────────────────

    def set_image(self, img: Image.Image, tf: WorldTransform):
        scene = self.scene()
        if self._bg_item:
            scene.removeItem(self._bg_item)
        self._tf = tf
        img = preview_light_ink(img)
        self._src_img = img
        px, px_scale = pil_to_pixmap(img, self._dark)
        self._px_scale = px_scale
        self._bg_item = scene.addPixmap(px)
        self._bg_item.setScale(px_scale)
        self._bg_item.setZValue(0)
        scene.setSceneRect(0, 0, float(img.width), float(img.height))
        for item in self._items:
            item.set_transform(tf)
        self.fit_view()

    def set_dark(self, dark: bool):
        """Follow the UI's light/dark theme: canvas backdrop, the preview's
        ink (re-tinted from the same white-ink source, no re-render) and
        the element name labels. The pixmap is swapped in place on the
        existing item, so an in-progress align rotation/scale survives."""
        if dark == self._dark:
            return
        self._dark = dark
        paper = _DARK_PAPER if dark else 255
        self.setBackgroundBrush(QBrush(QColor(paper, paper, paper)))
        if self._bg_item is not None and self._src_img is not None:
            px, _scale = pil_to_pixmap(self._src_img, dark)
            self._bg_item.setPixmap(px)
        for item in self._items:
            self._theme_item(item)

    def _theme_item(self, item):
        label = getattr(item, "_label", None)
        if label is not None:
            label.setDefaultTextColor(_LABEL_COLOR_DARK if self._dark else _LABEL_COLOR)

    def _register_item(self, item):
        self.scene().addItem(item)
        self._items.append(item)
        self._theme_item(item)

    def clear_image(self):
        """Remove the background preview pixmap, leaving an empty scene."""
        if self._bg_item:
            self.scene().removeItem(self._bg_item)
            self._bg_item = None
        self._src_img = None
        self._tf = None
        self.scene().setSceneRect(0, 0, 100, 100)

    def has_image(self) -> bool:
        return self._bg_item is not None

    def set_preview_rotation(self, delta_deg: float, pivot_world: tuple[float, float] = (0.0, 0.0)):
        """Client-side-only rotation of the background pixmap for immediate
        "Align to Building Axes" drag feedback -- no re-render, no data
        touched. `delta_deg` is in the same degrees-CCW-from-world-+X
        convention as north_deg/facade_alpha_degrees; QGraphicsItem's own
        setRotation() is clockwise-positive in scene (y-down) space, which
        is the OPPOSITE handedness of world (y-up) CCW, so this negates
        twice (once for the CCW->CW convention flip, once more for the
        world<->scene y-flip) and ends up applying `delta_deg` unchanged --
        see the derivation in gui.MainWindow._on_align_handle_moved. Pivot
        is a world point (default local zero); converted to the pixmap
        item's own pre-scale local coordinates since setTransformOriginPoint
        is in the item's local, not scene, space."""
        if self._bg_item is None or self._tf is None:
            return
        origin_scene = self._tf.world_to_scene(*pivot_world)
        scale = self._px_scale or 1.0
        self._bg_item.setTransformOriginPoint(origin_scene.x() / scale, origin_scene.y() / scale)
        self._bg_item.setRotation(delta_deg)

    def reset_preview_rotation(self):
        if self._bg_item is not None:
            self._bg_item.setRotation(0.0)

    def fit_view(self):
        if self._bg_item:
            self.fitInView(self._bg_item, Qt.AspectRatioMode.KeepAspectRatio)
            # Baseline for the wheelEvent zoom clamp below -- "the whole
            # preview visible" -- re-captured on every fit_view() (a fresh
            # load, or a project of a totally different size) rather than
            # a fixed absolute scale, since an absolute number would be
            # meaningless across projects ranging from a single room to an
            # entire building.
            m11 = self.transform().m11()
            self._fit_scale = m11 if m11 > 1e-12 else None

    # ── selection ─────────────────────────────────────────────────────────────

    def _select(self, item):
        if self._selected and self._selected is not item:
            self._selected.set_selected(False)
        self._selected = item
        if item:
            item.set_selected(True)
        self.item_selected.emit(item)

    def deselect_all(self):
        if self._selected:
            self._selected.set_selected(False)
            self._selected = None

    def select_by_ref(self, item):
        self._select(item)

    # ── scroll/zoom/pan ───────────────────────────────────────────────────────

    # Zoom is clamped relative to fit_view()'s own scale (_fit_scale) --
    # "the whole preview visible" -- rather than an absolute number, since
    # that's meaningless across wildly different project sizes. Below
    # _ZOOM_MIN_RATIO the whole building would be smaller than this
    # fraction of "fit to view", i.e. squeezed toward the middle of the
    # viewport with everything effectively on top of everything else;
    # above _ZOOM_MAX_RATIO you're only looking at the render's own flat
    # per-cell colour blocks (cell_size resolution), not new detail (real
    # user report on both ends).
    _ZOOM_MIN_RATIO = 0.15
    _ZOOM_MAX_RATIO = 40.0

    def _clamp_zoom_factor(self, factor: float) -> float:
        """Shrink `factor` (a proposed self.scale(factor, factor) step) so
        the resulting view scale never leaves [_fit_scale * MIN_RATIO,
        _fit_scale * MAX_RATIO]. Returns `factor` unchanged if there's no
        baseline yet (nothing loaded) or the current scale is degenerate."""
        if self._fit_scale is None:
            return factor
        current = self.transform().m11()
        if current <= 1e-12:
            return factor
        target = current * factor
        lo = self._fit_scale * self._ZOOM_MIN_RATIO
        hi = self._fit_scale * self._ZOOM_MAX_RATIO
        target = max(lo, min(hi, target))
        return target / current

    @staticmethod
    def _is_trackpad_scroll(event) -> bool:
        """True for a two-finger trackpad scroll, False for a mouse wheel.

        Decided by the event's scroll PHASE only: a trackpad gesture always
        arrives as ScrollBegin/Update/End(/Momentum), a mouse wheel as
        single NoScrollPhase events. NOT by pixelDelta (a high-resolution
        wheel on Wayland carries one too) and NOT by the pointing device:
        on the user's Wayland laptop Qt reports EVERY wheel event -- the
        external mouse's included -- as coming from the 'touchpad' device
        (logged with CLOUD2SECTION_DEBUG_INPUT=1, v0.69.2), so a device-type
        check turned the mouse wheel into a pan and it could never zoom."""
        return event.phase() != Qt.ScrollPhase.NoScrollPhase

    def _zoom_by(self, factor: float):
        """Zoom by `factor` around the cursor (AnchorUnderMouse), clamped."""
        if factor <= 0:
            return
        factor = self._clamp_zoom_factor(factor)
        self.scale(factor, factor)

    def wheelEvent(self, event):
        if os.environ.get("CLOUD2SECTION_DEBUG_INPUT"):
            dev = event.pointingDevice()
            print(f"[input] wheel phase={event.phase().name} "
                  f"device={dev.name() if dev else None!r}/{dev.type().name if dev else None} "
                  f"angle=({event.angleDelta().x()},{event.angleDelta().y()}) "
                  f"pixel=({event.pixelDelta().x()},{event.pixelDelta().y()}) "
                  f"inverted={event.inverted()} -> "
                  f"{'trackpad' if self._is_trackpad_scroll(event) else 'mouse wheel'}",
                  file=sys.stderr, flush=True)
        # Mouse wheel ZOOMS; a plain two-finger trackpad scroll PANS (the
        # conventional trackpad gesture -- Qt reports the delta in the same
        # +right/+down sense the scrollbars use, so no sign flip); trackpad
        # PINCH zooms via the native-gesture path in viewportEvent below.
        # Ctrl + trackpad scroll still zooms, for a trackpad without pinch
        # support (or a user who prefers that).
        pixel_delta = event.pixelDelta()
        angle_delta = event.angleDelta()
        if self._is_trackpad_scroll(event):
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                dy = pixel_delta.y() if not pixel_delta.isNull() else angle_delta.y() / 4.0
                self._zoom_by(1.0 + max(-0.5, min(0.5, dy * 0.002)))
            else:
                d = pixel_delta if not pixel_delta.isNull() else angle_delta / 4
                self.horizontalScrollBar().setValue(
                    self.horizontalScrollBar().value() - d.x())
                self.verticalScrollBar().setValue(
                    self.verticalScrollBar().value() - d.y())
            event.accept()
            return
        # Mouse wheel. A physical notch reports a fixed +-120 angleDelta, so
        # a flat 1.15x step per notch felt right (real user feedback); a
        # high-resolution wheel reports SMALLER angleDelta events per notch,
        # so scale proportionally to the actual delta -- one full notch still
        # reproduces 1.15x exactly, without compounding into oversensitive
        # zoom. pixelDelta is only a fallback for a wheel reporting nothing
        # else (treated as 120 px = one notch).
        delta = angle_delta.y()
        if delta == 0:
            delta = pixel_delta.y()
        if delta == 0:
            event.accept()
            return
        # Zoom follows the PHYSICAL wheel direction (away from you = zoom
        # in) even with "natural scrolling" on, which Qt reports as
        # inverted=True with the delta's sign flipped.
        if event.inverted():
            delta = -delta
        self._zoom_by(1.15 ** (delta / 120.0))
        event.accept()

    def _handle_native_gesture(self, event) -> bool:
        """Trackpad pinch (Qt native ZoomNativeGesture -- delivered on Wayland
        via pointer-gestures, on X11 via XInput 2.4): zoom by the gesture's
        incremental scale delta. Returns True when the event was consumed."""
        if event.type() != QEvent.Type.NativeGesture:
            return False
        if event.gestureType() == Qt.NativeGestureType.ZoomNativeGesture:
            self._zoom_by(1.0 + max(-0.5, min(0.5, event.value())))
        # Begin/End (and any other gesture) are accepted too so a pinch
        # never falls through to the scroll area as a stray scroll.
        event.accept()
        return True

    def viewportEvent(self, event):
        if self._handle_native_gesture(event):
            return True
        return super().viewportEvent(event)

    def event(self, event):
        if self._handle_native_gesture(event):
            return True
        return super().event(event)

    def mousePressEvent(self, event):
        if event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton):
            self._pan_last = event.pos()
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            event.accept()
            return
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                and not self._draw_mode):
            # Extra pan trigger alongside right-drag and two-finger
            # trackpad scroll (real user report). Only on empty canvas / the
            # background image itself: an interactive item (a line, a
            # resize handle) under the cursor keeps Shift for ITS OWN
            # meaning (angle-locked resize — see FacadeItem), so this must
            # never intercept a click that lands on one.
            item = self.itemAt(event.pos())
            if item is None or item is self._bg_item:
                self._pan_last = event.pos()
                self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
                event.accept()
                return
        if self._draw_mode and event.button() == Qt.MouseButton.LeftButton:
            self._draw_start = self.mapToScene(event.pos())
            event.accept()
            return
        # Plain left-drag on empty canvas / the background image pans too
        # (real user report: "cannot move with the mouse"). The click still
        # goes through to the scene first, so clicking empty space keeps
        # deselecting as before; the pan only starts once the mouse moves.
        if event.button() == Qt.MouseButton.LeftButton and not self._draw_mode:
            item = self.itemAt(event.pos())
            if item is None or item is self._bg_item:
                self._left_pan_from = event.pos()
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (self._pan_last is None and getattr(self, "_left_pan_from", None) is not None
                and event.buttons() & Qt.MouseButton.LeftButton
                and (event.pos() - self._left_pan_from).manhattanLength()
                >= QApplication.startDragDistance()):
            self._pan_last = self._left_pan_from
            self._left_pan_from = None
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
        if self._pan_last is not None:
            delta = event.pos() - self._pan_last
            self._pan_last = event.pos()
            self.horizontalScrollBar().setValue(
                self.horizontalScrollBar().value() - delta.x()
            )
            self.verticalScrollBar().setValue(
                self.verticalScrollBar().value() - delta.y()
            )
            event.accept()
            return
        if self._draw_mode and self._draw_start:
            self._update_draw_preview(self._draw_start, self.mapToScene(event.pos()))
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._left_pan_from = None
        if event.button() in (Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton) or (
            event.button() == Qt.MouseButton.LeftButton and self._pan_last is not None
        ):
            self._pan_last = None
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
            event.accept()
            return
        if self._draw_mode and self._draw_start and event.button() == Qt.MouseButton.LeftButton:
            start, end = self._draw_start, self.mapToScene(event.pos())
            # Tear down the transient preview *before* _finish_draw runs: it emits
            # a *_draw_requested signal that synchronously adds the real item and
            # rebuilds selection/tree. Leaving a removed preview around during that
            # reentrant scene update is how a freed graphics item ended up being
            # walked by a later paintEvent (use-after-free crash).
            self._clear_draw_preview()
            self._finish_draw(start, end)          # uses self._draw_mode
            self._draw_start = None
            self._draw_mode = None
            self.setCursor(QCursor(Qt.CursorShape.ArrowCursor))
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def start_draw(self, mode: str):
        self._clear_draw_preview()
        self._draw_mode = mode
        self.setCursor(QCursor(Qt.CursorShape.CrossCursor))

    def _finish_draw(self, start: QPointF, end: QPointF):
        pass

    def _update_draw_preview(self, start: QPointF, end: QPointF):
        pass

    def _clear_draw_preview(self):
        """Remove the transient draw-preview item from the scene, if present.

        The preview is a single persistent QGraphicsItem reused across mouse
        moves (see the canvas subclasses); it is created/removed exactly once
        per draw, never churned, so it can't be freed while a paint references it.
        """
        if self._draw_preview is not None:
            self.scene().removeItem(self._draw_preview)
            self._draw_preview = None

    def remove_item(self, item):
        if item in self._items:
            self._items.remove(item)
        if self._selected is item:
            self._selected = None
        self.scene().removeItem(item)

    def clear_items(self):
        for item in list(self._items):
            self.scene().removeItem(item)
        self._items.clear()
        self._selected = None


# ── Top view canvas ───────────────────────────────────────────────────────────

def _snap_end(start: QPointF, end: QPointF) -> QPointF:
    """Snap end point to horizontal or vertical axis from start when Shift is held."""
    mods = QApplication.keyboardModifiers()
    if not (mods & Qt.KeyboardModifier.ShiftModifier):
        return end
    dx = abs(end.x() - start.x())
    dy = abs(end.y() - start.y())
    if dx >= dy:
        return QPointF(end.x(), start.y())   # horizontal
    return QPointF(start.x(), end.y())       # vertical


def _lock_to_line(mouse: list[float], anchor: list[float],
                  moving: list[float]) -> list[float]:
    """Resize helper for dragging an existing endpoint.

    With Shift held, keep the line's *current* angle: project the mouse onto the
    line through ``anchor`` in the direction of the endpoint being moved, so only
    the length changes.  Without Shift, return the mouse position unchanged
    (free re-orientation).  ``mouse``/``anchor``/``moving`` are [u, v] in world m.
    """
    if not (QApplication.keyboardModifiers() & Qt.KeyboardModifier.ShiftModifier):
        return mouse
    dx = moving[0] - anchor[0]
    dy = moving[1] - anchor[1]
    length = math.hypot(dx, dy)
    if length < 1e-9:
        return mouse                       # degenerate line: nothing to lock onto
    ux, uy = dx / length, dy / length
    proj = (mouse[0] - anchor[0]) * ux + (mouse[1] - anchor[1]) * uy
    return [anchor[0] + ux * proj, anchor[1] + uy * proj]


class TopViewCanvas(_CloudCanvas):
    """Top-down XY plan view. Hosts FacadeItem (line) / SectionItem (rectangle)
    and, while a plan is the active tree selection, that plan's own
    PlanRegionItem rectangles (see MainWindow._show_plan_regions)."""

    facade_draw_requested = pyqtSignal(str, list, list)   # mode, p1_world, p2_world
    region_draw_requested = pyqtSignal(list, list)         # p1_world, p2_world

    def __init__(self, parent=None):
        super().__init__(parent)
        self._align_handle: AlignHandleItem | None = None
        self._align_grid: AlignGridItem | None = None

    # ── "Align to Building Axes" handle ─────────────────────────────────────

    def show_align_handle(
        self, angle_deg: float, on_move: Callable[[float], None],
        on_press: Callable[[], None] | None = None,
        on_release: Callable[[], None] | None = None,
    ):
        """Create (or re-show) the rotation handle at local zero (world
        0, 0), starting at `angle_deg` -- see AlignHandleItem's docstring
        for the angle convention. Also shows the fixed AlignGridItem
        reference grid, if a preview is loaded."""
        self.hide_align_handle()
        if self._tf is not None:
            grid = AlignGridItem(self._tf)
            self.scene().addItem(grid)
            self._align_grid = grid
        item = AlignHandleItem(on_move, on_press, on_release)
        item.set_angle(angle_deg)
        if self._tf is not None:
            item.setPos(self._tf.world_to_scene(0.0, 0.0))
        self.scene().addItem(item)
        self._align_handle = item

    def hide_align_handle(self):
        if self._align_handle is not None:
            self.scene().removeItem(self._align_handle)
            self._align_handle = None
        if self._align_grid is not None:
            self.scene().removeItem(self._align_grid)
            self._align_grid = None

    def set_align_handle_angle(self, angle_deg: float):
        if self._align_handle is not None:
            self._align_handle.set_angle(angle_deg)

    def set_image(self, img: Image.Image, tf: WorldTransform):
        super().set_image(img, tf)
        # A reload while align mode happens to still be active (e.g. an
        # unrelated origin edit) must not leave the handle pinned to the
        # OLD image's local-zero scene point, or the grid keyed to the OLD
        # image's world<->scene mapping.
        if self._align_handle is not None:
            self._align_handle.setPos(tf.world_to_scene(0.0, 0.0))
        if self._align_grid is not None:
            self._align_grid.set_transform(tf)

    def align_handle_active(self) -> bool:
        return self._align_handle is not None

    def align_handle_angle(self) -> float | None:
        return None if self._align_handle is None else self._align_handle.angle()

    def add_facade_item(
        self,
        p1, p2, w_front, w_back, name, sec_type,
        on_geometry_changed, on_selected, on_reverse,
    ) -> FacadeItem:
        tf = self._tf or WorldTransform(0, 1, 0, 1, 100, 100)
        item = FacadeItem(p1, p2, w_front, w_back, name, sec_type,
                         tf, on_geometry_changed, on_selected, on_reverse)
        self._register_item(item)
        return item

    def add_region_item(
        self, p1, p2, name, on_geometry_changed, on_selected, angle_deg: float = 0.0,
    ) -> PlanRegionItem:
        tf = self._tf or WorldTransform(0, 1, 0, 1, 100, 100)
        item = PlanRegionItem(p1, p2, name, tf, on_geometry_changed, on_selected,
                               angle_deg=angle_deg)
        self._register_item(item)
        return item

    def _finish_draw(self, start: QPointF, end: QPointF):
        if self._tf is None:
            return
        if self._draw_mode == "region":
            # No Shift-axis-snap here: a rectangle drag has no "direction"
            # the way a facade/section line pick does.
            p1 = list(self._tf.scene_to_world(start.x(), start.y()))
            p2 = list(self._tf.scene_to_world(end.x(), end.y()))
            if abs(p2[0] - p1[0]) < 0.1 or abs(p2[1] - p1[1]) < 0.1:
                return   # degenerate (near-zero width or height) -- ignore
            self.region_draw_requested.emit(p1, p2)
            return
        end = _snap_end(start, end)
        p1 = list(self._tf.scene_to_world(start.x(), start.y()))
        p2 = list(self._tf.scene_to_world(end.x(), end.y()))
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        if math.sqrt(dx * dx + dy * dy) < 0.1:
            return
        self.facade_draw_requested.emit(self._draw_mode, p1, p2)

    def _update_draw_preview(self, start: QPointF, end: QPointF):
        if self._draw_mode == "region":
            rect = QRectF(start, end).normalized()
            if self._draw_preview is None:
                self._draw_preview = self.scene().addRect(
                    rect, QPen(_REGION_LINE, 1.8), QBrush(_REGION_FILL),
                )
                self._draw_preview.setZValue(20)
            else:
                self._draw_preview.setRect(rect)
            return
        end = _snap_end(start, end)
        if self._draw_preview is None:
            # Create the preview once; subsequent moves only update its geometry
            # (setLine), so the item is never freed mid-drag — the remove+addLine
            # churn previously let a queued paintEvent dereference a deleted item.
            self._draw_preview = self.scene().addLine(
                start.x(), start.y(), end.x(), end.y(),
                QPen(QColor(255, 255, 100, 200), 2.5),
            )
            self._draw_preview.setZValue(20)
        else:
            self._draw_preview.setLine(start.x(), start.y(), end.x(), end.y())


# ── Side view canvas ──────────────────────────────────────────────────────────

class SideViewCanvas(_CloudCanvas):
    """XZ elevation view (looking along +Y). Hosts PlanBandItem horizontal bands."""

    plan_draw_requested = pyqtSignal(float, float)   # z_bottom, z_top

    def add_plan_item(
        self,
        z_bottom, z_top, name,
        on_geometry_changed, on_selected,
    ) -> PlanBandItem:
        tf = self._tf or WorldTransform(0, 1, 0, 1, 100, 100)
        item = PlanBandItem(z_bottom, z_top, name, tf, on_geometry_changed, on_selected)
        self._register_item(item)
        return item

    def add_region_band_item(
        self,
        z_bottom, z_top, name, x_range,
        on_geometry_changed, on_selected,
    ) -> PlanBandItem:
        """A region's own band -- same interaction as a plan's band (drag
        top/bottom to set its Z range) but restricted to `x_range` (world
        X min/max, matching its PlanRegionItem rectangle in the top view)
        and styled distinctly (see PlanBandItem's is_region)."""
        tf = self._tf or WorldTransform(0, 1, 0, 1, 100, 100)
        item = PlanBandItem(z_bottom, z_top, name, tf, on_geometry_changed, on_selected,
                             x_range=x_range, is_region=True)
        self._register_item(item)
        return item

    def _finish_draw(self, start: QPointF, end: QPointF):
        if self._tf is None:
            return
        _, z1 = self._tf.scene_to_world(0, start.y())
        _, z2 = self._tf.scene_to_world(0, end.y())
        z_bottom, z_top = min(z1, z2), max(z1, z2)
        if z_top - z_bottom < 0.05:
            return
        self.plan_draw_requested.emit(z_bottom, z_top)

    def _update_draw_preview(self, start: QPointF, end: QPointF):
        if self._tf is None:
            return
        y0, y1 = min(start.y(), end.y()), max(start.y(), end.y())
        w = float(self._tf.img_w)
        rect = QRectF(0, y0, w, y1 - y0)
        if self._draw_preview is None:
            # Reuse one preview item across moves (setRect) instead of
            # remove+addRect churn, which freed items still referenced by a
            # pending paint — a use-after-free crash on large/slow scenes.
            self._draw_preview = self.scene().addRect(
                rect,
                QPen(QColor(100, 255, 100, 180), 1.5),
                QBrush(QColor(100, 255, 100, 40)),
            )
            self._draw_preview.setZValue(20)
        else:
            self._draw_preview.setRect(rect)
