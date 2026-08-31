"""
Interactive QGraphicsView canvases for cloud2section.

TopViewCanvas  — XY plan view; hosts FacadeItem (line-only) and SectionItem rectangles.
SideViewCanvas — XZ elevation view; hosts PlanBandItem horizontal bands.
"""

from __future__ import annotations

import math
from typing import Callable

import numpy as np
from PIL import Image
from PyQt6.QtCore import Qt, QPoint, QPointF, QRectF, pyqtSignal
from PyQt6.QtGui import (
    QBrush, QColor, QCursor, QFont, QPainter, QPen, QPixmap,
    QPolygonF, QImage,
)
from PyQt6.QtWidgets import (
    QApplication,
    QGraphicsItem, QGraphicsPixmapItem, QGraphicsPolygonItem, QGraphicsRectItem,
    QGraphicsScene, QGraphicsView, QGraphicsTextItem,
)


# ── colour palette ────────────────────────────────────────────────────────────

_FACADE_LINE   = QColor(60, 140, 255, 230)
_FACADE_SEL    = QColor(100, 180, 255, 255)
_SECTION_FILL  = QColor(220, 80, 30, 50)
_SECTION_SEL   = QColor(220, 80, 30, 110)
_SECTION_LINE  = QColor(220, 80, 30, 230)
_PLAN_FILL     = QColor(30, 180, 80, 45)
_PLAN_SEL      = QColor(30, 180, 80, 100)
_PLAN_LINE     = QColor(30, 180, 80, 220)
_HANDLE_FILL   = QColor(255, 255, 255, 230)
_HANDLE_BORDER = QColor(50, 50, 50, 220)
_LABEL_COLOR   = QColor(10, 10, 10)

_HANDLE_SIZE = 10  # px


# ── PIL Image → QPixmap ───────────────────────────────────────────────────────

def pil_to_pixmap(img: Image.Image) -> QPixmap:
    if img.mode != "RGB":
        img = img.convert("RGB")
    data = img.tobytes("raw", "RGB")
    qimg = QImage(data, img.width, img.height, img.width * 3, QImage.Format.Format_RGB888)
    return QPixmap.fromImage(qimg)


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
        self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
        self.setZValue(10)
        self.setVisible(False)

    def mouseMoveEvent(self, event):
        super().mouseMoveEvent(event)
        p = self.pos()
        self._on_move(p.x(), p.y())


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
    Horizontal band in the side-view canvas representing a floor plan slice.
    Spans full canvas width. Top/bottom edges are draggable handles.
    """

    def __init__(
        self,
        z_bottom: float,
        z_top: float,
        name: str,
        tf: WorldTransform,
        on_geometry_changed: Callable,
        on_selected: Callable,
    ):
        super().__init__()
        self._z_bottom = z_bottom
        self._z_top    = z_top
        self._name     = name
        self._tf       = tf
        self._on_geom  = on_geometry_changed
        self._on_sel   = on_selected
        self._selected = False

        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setZValue(2)

        font = QFont("Sans", 9)
        font.setBold(True)
        self._label = QGraphicsTextItem(self)
        self._label.setFont(font)
        self._label.setDefaultTextColor(_LABEL_COLOR)

        self._h_top    = HandleItem(self, self._move_top)
        self._h_bottom = HandleItem(self, self._move_bottom)

        self._rebuild()

    def _rebuild(self):
        tf = self._tf
        img_w    = tf.img_w
        sy_top    = tf.world_to_scene(0, self._z_top).y()
        sy_bottom = tf.world_to_scene(0, self._z_bottom).y()

        mid_x = img_w / 2
        self._h_top.setPos(QPointF(mid_x, sy_top))
        self._h_bottom.setPos(QPointF(mid_x, sy_bottom))

        lbl_y = (sy_top + sy_bottom) / 2 - 8
        self._label.setPlainText(self._name)
        self._label.setPos(QPointF(8.0, lbl_y))

        self.prepareGeometryChange()

    def boundingRect(self) -> QRectF:
        tf = self._tf
        sy_top    = tf.world_to_scene(0, self._z_top).y()
        sy_bottom = tf.world_to_scene(0, self._z_bottom).y()
        y0 = min(sy_top, sy_bottom) - _HANDLE_SIZE
        h  = abs(sy_bottom - sy_top) + 2 * _HANDLE_SIZE
        return QRectF(0, y0, float(tf.img_w), h)

    def paint(self, painter: QPainter, option, widget=None):
        tf = self._tf
        sy_top    = tf.world_to_scene(0, self._z_top).y()
        sy_bottom = tf.world_to_scene(0, self._z_bottom).y()
        y0 = min(sy_top, sy_bottom)
        h  = abs(sy_bottom - sy_top)

        fill = _PLAN_SEL if self._selected else _PLAN_FILL
        painter.setBrush(QBrush(fill))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawRect(QRectF(0, y0, float(tf.img_w), h))

        lw = 2.5 if self._selected else 1.8
        border = QPen(_PLAN_LINE, lw)
        painter.setPen(border)
        painter.drawLine(QPointF(0, sy_top),    QPointF(tf.img_w, sy_top))
        painter.drawLine(QPointF(0, sy_bottom), QPointF(tf.img_w, sy_bottom))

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
        self.setZValue(20 if selected else 2)
        self._h_top.setVisible(selected)
        self._h_bottom.setVisible(selected)
        self.update()

    def set_geometry(self, z_bottom: float, z_top: float):
        self._z_bottom = z_bottom
        self._z_top    = z_top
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
        self.setBackgroundBrush(QBrush(QColor(60, 60, 60)))
        # File drops (.toml project / point-cloud files) are handled by
        # MainWindow. QGraphicsView accepts drops by default and its scene
        # swallows the drag events, which made drops over the canvas dead
        # zones — opt out entirely so they propagate up to the window.
        self.setAcceptDrops(False)
        self.viewport().setAcceptDrops(False)
        self._bg_item: QGraphicsPixmapItem | None = None
        self._tf: WorldTransform | None = None
        self._items: list = []
        self._selected: object | None = None
        self._draw_mode: str | None = None
        self._draw_start: QPointF | None = None
        self._draw_preview: QGraphicsItem | None = None
        self._pan_last: QPoint | None = None   # middle-mouse pan state

    # ── background image ──────────────────────────────────────────────────────

    def set_image(self, img: Image.Image, tf: WorldTransform):
        scene = self.scene()
        if self._bg_item:
            scene.removeItem(self._bg_item)
        self._tf = tf
        px = pil_to_pixmap(img)
        self._bg_item = scene.addPixmap(px)
        self._bg_item.setZValue(0)
        scene.setSceneRect(0, 0, float(img.width), float(img.height))
        for item in self._items:
            item.set_transform(tf)
        self.fit_view()

    def clear_image(self):
        """Remove the background preview pixmap, leaving an empty scene."""
        if self._bg_item:
            self.scene().removeItem(self._bg_item)
            self._bg_item = None
        self._tf = None
        self.scene().setSceneRect(0, 0, 100, 100)

    def fit_view(self):
        if self._bg_item:
            self.fitInView(self._bg_item, Qt.AspectRatioMode.KeepAspectRatio)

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

    def wheelEvent(self, event):
        factor = 1.15 if event.angleDelta().y() > 0 else 1 / 1.15
        self.scale(factor, factor)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan_last = event.pos()
            self.setCursor(QCursor(Qt.CursorShape.ClosedHandCursor))
            event.accept()
            return
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                and not self._draw_mode):
            # Trackpads commonly have no middle-click — Shift+drag pans
            # instead (real user report). Only on empty canvas / the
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
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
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
        if event.button() == Qt.MouseButton.MiddleButton or (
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
    """Top-down XY plan view. Hosts FacadeItem (line) / SectionItem (rectangle)."""

    facade_draw_requested = pyqtSignal(str, list, list)   # mode, p1_world, p2_world

    def add_facade_item(
        self,
        p1, p2, w_front, w_back, name, sec_type,
        on_geometry_changed, on_selected, on_reverse,
    ) -> FacadeItem:
        tf = self._tf or WorldTransform(0, 1, 0, 1, 100, 100)
        item = FacadeItem(p1, p2, w_front, w_back, name, sec_type,
                         tf, on_geometry_changed, on_selected, on_reverse)
        self.scene().addItem(item)
        self._items.append(item)
        return item

    def _finish_draw(self, start: QPointF, end: QPointF):
        if self._tf is None:
            return
        end = _snap_end(start, end)
        p1 = list(self._tf.scene_to_world(start.x(), start.y()))
        p2 = list(self._tf.scene_to_world(end.x(), end.y()))
        dx, dy = p2[0] - p1[0], p2[1] - p1[1]
        if math.sqrt(dx * dx + dy * dy) < 0.1:
            return
        self.facade_draw_requested.emit(self._draw_mode, p1, p2)

    def _update_draw_preview(self, start: QPointF, end: QPointF):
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
        self.scene().addItem(item)
        self._items.append(item)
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
