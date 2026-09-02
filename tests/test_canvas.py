"""Canvas overlay item behaviour (offscreen QApplication): zoom-invariant
sizing and plan-region rotation. See canvas.py's HandleItem/DirectionTriangle/
PlanRegionItem and CLAUDE.md's "Plan regions" section."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtWidgets import (      # noqa: E402
    QApplication, QGraphicsItem, QGraphicsRectItem,
)

from cloud2section.canvas import (        # noqa: E402
    DirectionTriangle, FacadeItem, HandleItem, PlanBandItem, PlanRegionItem,
    WorldTransform,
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
