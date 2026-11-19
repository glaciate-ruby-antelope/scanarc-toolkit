"""Light/dark UI theme (theme.ThemeManager) -- forced modes only, so the
result never depends on the desktop running the tests."""

import os

import pytest

pytest.importorskip("PyQt6")
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PyQt6.QtGui import QPalette               # noqa: E402
from PyQt6.QtWidgets import QApplication       # noqa: E402

from cloud2section import gui                  # noqa: E402
from cloud2section.theme import ThemeManager, is_dark  # noqa: E402


@pytest.fixture
def app():
    app = QApplication.instance() or QApplication([])
    saved = QPalette(app.palette())
    yield app
    app.setPalette(saved)


def test_forced_modes_switch_palette(app):
    tm = ThemeManager(app, "light")
    try:
        assert not is_dark(app.palette())
        seen = []
        tm.changed.connect(seen.append)
        tm.set_mode("dark")
        assert is_dark(app.palette())
        tm.set_mode("light")
        assert not is_dark(app.palette())
        assert seen == [True, False]
        # Re-applying the same scheme is a no-op (no extra signal).
        tm.set_mode("light")
        assert seen == [True, False]
    finally:
        tm.setParent(None)


def test_unknown_mode_rejected(app):
    tm = ThemeManager(app, "light")
    try:
        with pytest.raises(ValueError):
            tm.set_mode("sepia")
    finally:
        tm.setParent(None)


def test_dark_palette_readable(app):
    tm = ThemeManager(app, "dark")
    try:
        p = app.palette()
        R, G = QPalette.ColorRole, QPalette.ColorGroup
        assert p.color(R.Text).lightness() > 200
        # Disabled / placeholder text must differ from normal text.
        assert p.color(G.Disabled, R.Text) != p.color(R.Text)
        assert p.color(R.PlaceholderText) != p.color(R.Text)
    finally:
        tm.setParent(None)


def test_ghost_spinbox_follows_live_switch(app, monkeypatch):
    tm = ThemeManager(app, "dark")
    monkeypatch.setattr(gui, "_THEME", tm)
    monkeypatch.setattr("cloud2section.gui_common._THEME", tm)
    try:
        box = gui._OptSpin(suffix="m")
        assert box._blank
        R = QPalette.ColorRole
        dark_base = box.palette().color(R.Base)
        tm.set_mode("light")
        assert box.palette().color(R.Base) != dark_base
        assert not is_dark(box.palette())
    finally:
        tm.setParent(None)


def test_preview_light_ink_roundtrip(app):
    """Legacy dark-on-white preview -> white-ink LA -> light-theme pixmap is
    pixel-identical to the original; the dark theme gets white ink."""
    import numpy as np
    from PIL import Image
    from cloud2section.canvas import _DARK_PAPER, pil_to_pixmap, preview_light_ink

    grey = np.array([[255, 0, 128], [64, 200, 255]], dtype=np.uint8)
    light = preview_light_ink(Image.fromarray(grey, mode="L"))
    assert light.mode == "LA"
    g, a = (np.asarray(b) for b in light.split())
    assert (g == 255).all() and (a == 255 - grey).all()
    assert preview_light_ink(light) is light           # idempotent

    def pixels(px):
        img = px.toImage()
        return np.array([[img.pixelColor(x, y).red() for x in range(img.width())]
                         for y in range(img.height())])

    assert (pixels(pil_to_pixmap(light, dark=False)[0]) == grey).all()
    dark = pixels(pil_to_pixmap(light, dark=True)[0])
    assert dark[0, 0] == _DARK_PAPER      # empty -> dark paper
    assert dark[0, 1] == 255              # densest -> white ink


def test_canvas_set_dark_retints_in_place(app):
    import numpy as np
    from PIL import Image
    from cloud2section.canvas import SideViewCanvas, WorldTransform

    c = SideViewCanvas()
    img = Image.fromarray(np.full((4, 4), 255, dtype=np.uint8), mode="L")  # empty
    c.set_image(img, WorldTransform(0, 1, 0, 1, 4, 4))
    item = c._bg_item
    c.set_dark(True)
    assert c._bg_item is item                          # swapped in place
    assert item.pixmap().toImage().pixelColor(0, 0).red() < 128
    assert c.backgroundBrush().color().lightness() < 128
    c.set_dark(False)
    assert item.pixmap().toImage().pixelColor(0, 0).red() == 255
