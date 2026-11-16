"""Small reusable input widgets (optional spin boxes, combos).

Split out of gui.py (v0.65.0); gui.py re-exports these names.
"""

from __future__ import annotations


from PyQt6.QtGui import QPalette
from PyQt6.QtWidgets import (
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QLineEdit,
    QSizePolicy,
    QSpinBox,
    QStyle,
)

from .gui_common import _theme_manager

# ── Optional spin helpers ──────────────────────────────────────────────────────

_SPIN_DECIMALS = 2   # GUI display precision for metre fields


def _std_field(w):
    """Uniform field sizing so all inputs match width and align on both sides."""
    w.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
    w.setMinimumWidth(70)
    return w


def _add_clear_button(spin):
    """Add a small 'X' inside a spin box that resets it to blank (= default)."""
    icon = spin.style().standardIcon(QStyle.StandardPixmap.SP_LineEditClearButton)
    act = spin.lineEdit().addAction(icon, QLineEdit.ActionPosition.TrailingPosition)
    act.setToolTip("Clear this override → use the project default")
    act.triggered.connect(spin.reset_to_blank)


class _OptBlankMixin:
    """Shared blank-value handling for the optional spin boxes.

    The range minimum doubles as the blank sentinel: it sits below every valid
    value. A user edit that lands on the sentinel re-blanks the field, so the
    visual state and the stored state (None = project default) can never
    diverge — the failure mode of the old implementation, where e.g. typing 1
    into a spin whose minimum was 1 fired no valueChanged and silently stayed
    blank.

    While blank AND unfocused, the field shows the effective project-default
    value (set via `set_default_hint`) in grey, placeholder-style, instead of
    an empty box — so you can see what value actually applies without having
    to remember it. Clicking into the field blanks the display (ready to
    type); leaving it blank on focus-out brings the grey hint back. It is
    never a real, selectable value — only `get_optional()` -> None while it's
    showing.
    """

    def _init_blank(self, suffix: str):
        self._blank = True
        self._suffix = suffix
        self._default_hint = ""
        self._default_value = None
        self.setValue(self.minimum())
        if suffix:
            self.setSuffix(f" {suffix}")
        self.valueChanged.connect(self._on_value_changed)
        _add_clear_button(self)
        self._refresh_display()
        # A widget with its own palette (the ghost one) does NOT re-resolve
        # it on an app-wide palette change -- re-apply on every light/dark
        # switch instead.
        if _theme_manager() is not None:
            _theme_manager().changed.connect(self._on_theme_changed)

    def _on_value_changed(self, v):
        self._blank = v == self.minimum()
        self._refresh_display()

    def _refresh_display(self):
        if self._blank and not self.hasFocus():
            # Unfocused & blank: grey placeholder showing the effective default.
            self.setSpecialValueText(self._default_hint)
            self._set_ghost(True)
        elif self._blank:
            # Focused & blank: a single space, not "" -- an empty
            # specialValueText falls through to displaying the raw sentinel
            # number (e.g. "-99999.00"), which is not what a blank field
            # should show while being typed into.
            self.setSpecialValueText(" ")
            self._set_ghost(False)
        else:
            self.setSpecialValueText("")
            self._set_ghost(False)

    def _on_theme_changed(self, _dark: bool):
        self._refresh_display()

    def _set_ghost(self, ghost: bool):
        # Built from the application's CURRENT palette each time (not one
        # captured at construction) so a live light/dark switch (theme.py)
        # never leaves a field stuck on the old scheme's colours. An empty
        # QPalette() resolves nothing, i.e. fully inherits again.
        if not ghost:
            self.setPalette(QPalette())
            return
        pal = QPalette()
        pal.setColor(QPalette.ColorRole.Text,
                     QApplication.palette().color(QPalette.ColorRole.PlaceholderText))
        self.setPalette(pal)

    def focusInEvent(self, event):
        super().focusInEvent(event)
        self._refresh_display()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self._refresh_display()

    def stepBy(self, steps):
        # Blank fields sit at the sentinel (self.minimum()), well below any
        # real value, so an arrow-key/spin-button press while blank used to
        # step from there (effectively a no-op going down, or landing far
        # from anything sensible going up) instead of from the default value
        # actually shown. Seed the real value first so the step lands right
        # next to the displayed default, same as if the user had typed it.
        if self._blank and self._default_value is not None:
            self.setValue(self._coerce(self._default_value))
        super().stepBy(steps)

    def stepEnabled(self):
        # Qt's default stepEnabled() disables the down arrow/key whenever
        # value() == minimum() -- which is exactly the blank state (the
        # sentinel IS the minimum), so a blank field could only ever be
        # stepped UP, never down, until something else (typing) unblanked it.
        # Force down-enabled while blank so stepBy above actually gets a
        # chance to run and seed the real value.
        flags = QAbstractSpinBox.StepEnabledFlag.StepNone
        if self.value() < self.maximum():
            flags |= QAbstractSpinBox.StepEnabledFlag.StepUpEnabled
        if self._blank or self.value() > self.minimum():
            flags |= QAbstractSpinBox.StepEnabledFlag.StepDownEnabled
        return flags

    def set_default_hint(self, text: str, value=None):
        """Update the placeholder text (and, for stepBy, the raw default
        value) shown while blank & unfocused."""
        self._default_hint = text
        self._default_value = value
        self._refresh_display()

    def set_value_or_blank(self, v):
        # Programmatic load: no valueChanged → the parent form's `changed`
        # signal stays quiet (loads must never mark the project dirty).
        self.blockSignals(True)
        self._blank = v is None
        self.setValue(self.minimum() if v is None else self._coerce(v))
        self.blockSignals(False)
        self._refresh_display()

    def reset_to_blank(self):
        """Clear the override → revert to the project default (blank field)."""
        self.set_value_or_blank(None)
        # The clear button is a user edit: propagate it to the parent form.
        self.valueChanged.emit(self.value())

    def get_optional(self):
        return None if self._blank else self.value()


class _OptSpin(_OptBlankMixin, QDoubleSpinBox):
    _coerce = staticmethod(float)

    def __init__(self, suffix="", parent=None):
        super().__init__(parent)
        self.setDecimals(_SPIN_DECIMALS); self.setRange(-99999, 99999); self.setSingleStep(0.1)
        self._init_blank(suffix)


class _OptSpinInt(_OptBlankMixin, QSpinBox):
    _coerce = staticmethod(int)

    def __init__(self, suffix="", parent=None, minimum=1):
        super().__init__(parent)
        # `minimum - 1` is the blank sentinel, so `minimum` itself (`_floor`)
        # is always a real, enterable value (e.g. cut_point_size needs 0 to be
        # real, to mean "disabled", so it's constructed with minimum=0 ->
        # sentinel -1). `_floor` is the lowest value a *user-driven* step can
        # ever reach; only `set_value_or_blank(None)` (the "X" clear button)
        # can put the field at the sentinel.
        self._floor = minimum
        self.setRange(minimum - 1, 9999)
        self._init_blank(suffix)

    def stepBy(self, steps):
        super().stepBy(steps)   # _OptBlankMixin: seeds from the default if blank
        if self.value() < self._floor:
            # Never let stepping walk past the floor into the sentinel -- e.g.
            # pressing down at 0 must stay at 0, not silently re-blank the field.
            self.setValue(self._floor)

    def stepEnabled(self):
        # Overrides _OptBlankMixin's version to gate on _floor instead of
        # minimum() -- minimum() is the sentinel (_floor - 1), which must stay
        # reachable only via the "X" clear button, never via stepping down.
        flags = QAbstractSpinBox.StepEnabledFlag.StepNone
        if self.value() < self.maximum():
            flags |= QAbstractSpinBox.StepEnabledFlag.StepUpEnabled
        if self._blank or self.value() > self._floor:
            flags |= QAbstractSpinBox.StepEnabledFlag.StepDownEnabled
        return flags


class _ReqCombo(QComboBox):
    """Combo with no blank row — always shows a concrete choice.

    `set_value(None, default)` (a legacy TOML entry without the key) falls
    back to the effective default the caller passes, so the combo always
    displays what will actually render; the next save then writes that
    choice out explicitly.
    """
    def __init__(self, choices, parent=None):
        super().__init__(parent)
        for c in choices:
            self.addItem(c)

    def set_value(self, v, default: str):
        self.setCurrentIndex(max(0, self.findText(v if v is not None else default)))


_RENDER_MODES = ["xray", "surface"]
