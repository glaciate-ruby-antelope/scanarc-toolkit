"""Light/dark UI theme: follow the desktop's colour scheme (GNOME and KDE).

Both desktops publish their preference through the same xdg-desktop-portal
key (``org.freedesktop.appearance color-scheme``: 1 = prefer dark, 2 =
prefer light, 0 = no preference) -- GNOME from its "Dark style" switch,
xdg-desktop-portal-kde from the active Plasma colour scheme -- and the key
is readable from inside the Flatpak sandbox with no extra finish-args.

Qt (6.5+) already reads that key under the ``xdgdesktopportal`` platform
theme gui.main() selects, reports it via ``QStyleHints.colorScheme()`` and
emits ``colorSchemeChanged`` live -- but it does NOT recolour the widgets:
the palette still comes from the GTK theme (light Adwaita) either way. So
this module owns the palette: the light palette is exactly the one Qt
started with (today's look, unchanged), the dark one is Fusion's own dark
palette with its placeholder/tooltip roles fixed up.

The user can also force Light or Dark (Window > Appearance), persisted in
QSettings under ``appearance`` ("auto" | "light" | "dark").

Only the UI chrome is themed -- the canvases' white backdrop and the
project's ``dark_background``/``transparent_background`` PNG ink settings
are deliberately independent of this.
"""

from __future__ import annotations

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtGui import QColor, QPalette
from PyQt6.QtWidgets import QApplication

MODES = ("auto", "light", "dark")

_R = QPalette.ColorRole
_G = QPalette.ColorGroup


def _dark_palette() -> QPalette:
    """Fusion's dark palette (Qt 6.11 values), built explicitly so a forced
    "Dark" works even while the system itself is light."""
    p = QPalette()
    window, base, text = QColor("#323232"), QColor("#242424"), QColor("#f0f0f0")
    disabled = QColor("#828282")
    for group in (_G.Active, _G.Inactive, _G.Disabled):
        p.setColor(group, _R.Window, window)
        p.setColor(group, _R.Button, window)
        p.setColor(group, _R.Base, base)
        p.setColor(group, _R.AlternateBase, QColor("#2c2c2c"))
        p.setColor(group, _R.WindowText, text)
        p.setColor(group, _R.Text, text)
        p.setColor(group, _R.ButtonText, text)
        p.setColor(group, _R.BrightText, QColor("#ffffff"))
        p.setColor(group, _R.PlaceholderText, QColor("#8c8c8c"))
        p.setColor(group, _R.ToolTipBase, QColor("#3c3c3c"))
        p.setColor(group, _R.ToolTipText, text)
        p.setColor(group, _R.Light, QColor("#4b4b4b"))
        p.setColor(group, _R.Midlight, QColor("#3e3e3e"))
        p.setColor(group, _R.Mid, QColor("#252525"))
        p.setColor(group, _R.Dark, QColor("#191919"))
        p.setColor(group, _R.Shadow, QColor("#000000"))
        p.setColor(group, _R.Highlight, QColor("#308cc6"))
        p.setColor(group, _R.HighlightedText, QColor("#ffffff"))
        p.setColor(group, _R.Link, QColor("#5aa9e6"))
        p.setColor(group, _R.LinkVisited, QColor("#b48ae0"))
    for role in (_R.WindowText, _R.Text, _R.ButtonText):
        p.setColor(_G.Disabled, role, disabled)
    p.setColor(_G.Disabled, _R.Base, window)
    p.setColor(_G.Disabled, _R.Highlight, QColor("#919191"))
    return p


def is_dark(palette: QPalette) -> bool:
    return palette.color(_R.Window).lightness() < 128


class ThemeManager(QObject):
    """Applies the light or dark palette to the QApplication and keeps it in
    sync with the system scheme while in "auto" mode."""

    changed = pyqtSignal(bool)  # True = dark now applied

    def __init__(self, app: QApplication, mode: str = "auto"):
        super().__init__(app)
        self._app = app
        startup = app.palette()
        # The platform theme's palette is today's light look; keep it verbatim.
        # (If some platform theme ever hands us a dark one, fall back to
        # Fusion's light palette so "Light" is still light.)
        if is_dark(startup):
            from PyQt6.QtWidgets import QStyleFactory
            startup = QStyleFactory.create("Fusion").standardPalette()
            if is_dark(startup):
                startup = QPalette(QColor("#efefef"))
        self._light = QPalette(startup)
        self._dark = _dark_palette()
        self._mode = mode if mode in MODES else "auto"
        self._dark_applied: bool | None = None
        app.styleHints().colorSchemeChanged.connect(lambda _s: self.apply())
        self.apply()

    @property
    def dark(self) -> bool:
        """Whether the dark palette is currently applied."""
        return bool(self._dark_applied)

    @property
    def mode(self) -> str:
        return self._mode

    def set_mode(self, mode: str) -> None:
        if mode not in MODES:
            raise ValueError(f"unknown appearance mode {mode!r}")
        self._mode = mode
        self.apply()

    def system_prefers_dark(self) -> bool:
        scheme = self._app.styleHints().colorScheme()
        if scheme == Qt.ColorScheme.Dark:
            return True
        if scheme == Qt.ColorScheme.Light:
            return False
        # Unknown: e.g. the user overrode QT_QPA_PLATFORMTHEME -- ask the
        # portal ourselves.
        return _portal_prefers_dark()

    def wants_dark(self) -> bool:
        if self._mode == "auto":
            return self.system_prefers_dark()
        return self._mode == "dark"

    def apply(self) -> None:
        dark = self.wants_dark()
        if dark == self._dark_applied:
            return
        self._dark_applied = dark
        self._app.setPalette(self._dark if dark else self._light)
        # Widgets with a style sheet resolve palette(...) references and
        # their own background once, at polish time -- re-set the sheet so
        # they pick up the new palette (splitter handles, group boxes, ...).
        for w in self._app.allWidgets():
            sheet = w.styleSheet()
            if sheet:
                w.setStyleSheet("")
                w.setStyleSheet(sheet)
        self.changed.emit(dark)


def _portal_prefers_dark() -> bool:
    """One-shot read of org.freedesktop.appearance color-scheme via the
    desktop portal; False (light) if it's missing or says "no preference"."""
    try:
        from PyQt6.QtDBus import QDBusConnection, QDBusMessage
    except ImportError:
        return False
    msg = QDBusMessage.createMethodCall(
        "org.freedesktop.portal.Desktop",
        "/org/freedesktop/portal/desktop",
        "org.freedesktop.portal.Settings",
        "ReadOne",
    )
    msg.setArguments(["org.freedesktop.appearance", "color-scheme"])
    reply = QDBusConnection.sessionBus().call(msg, timeout=500)
    if reply.type() != QDBusMessage.MessageType.ReplyMessage or not reply.arguments():
        return False
    value = reply.arguments()[0]
    # Nested QDBusVariant(s) depending on the portal version / binding.
    while hasattr(value, "variant"):
        value = value.variant()
    try:
        return int(value) == 1
    except (TypeError, ValueError):
        return False
