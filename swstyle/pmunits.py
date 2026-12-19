# SPDX-License-Identifier: LGPL-2.1-or-later
"""Show a unit chooser below length fields in the TaskView.

The chooser does not activate its window, so typing continues in the spin box.
Values selected from the menu are converted to millimetres before committing.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import math
import re

import FreeCAD as App
from PySide import QtCore, QtWidgets, QtGui


UNITS = [
    ("\u00c5", 1e-7),
    ("cm", 10.0),
    ("ft", 304.8),
    ("in", 25.4),
    ("m", 1000.0),
    ("uin", 2.54e-5),
    ("um", 0.001),
    ("mil", 0.0254),
    ("mm", 1.0),
    ("nm", 1e-6),
]

_NUMBER = re.compile(
    r"\s*([+-]?(?:(?:\d+\s+)?\d+\s*/\s*\d+|(?:\d+(?:[.,]\d*)?|[.,]\d+)"
    r"(?:[eE][+-]?\d+)?))\s*(?:[A-Za-zµμÅ°.\x22']+)?\s*\Z"
)


def suggestions_enabled():
    """Controls automatic choices only. Typed units always use the document conversion."""
    from . import paths
    return paths.params().GetBool("ShowUnitSuggestions", True)


def number_text(text):
    """Retain the entire mantissa, exponent or fraction on a unit change."""
    match = _NUMBER.fullmatch(text)
    return match.group(1) if match else None


_popup = None


_SMALL_LENGTH = re.compile(
    # Consume the whole fraction before rescaling. Converting just the
    # denominator in 1/2 µin would give 1/(0.0000508 mm).
    r"(?<![\w.])((?:\d+\s+)?\d+\s*/\s*\d+|\d+(?:[.,]\d*)?|[.,]\d+)"
    r"(?:([eE][+-]?\d+))?\s*(Å|[uµμ]in)\b"
)


def native_lengths(text):
    """FreeCAD ignores Å and µin or rejects uin. Convert before parsing."""
    def convert(match):
        number = match[1] + (match[2] or "")
        value = to_mm(number, "Å" if match[3] == "Å" else "uin")
        if value is None:
            raise ValueError("Invalid length")
        return "%.16gmm" % value
    return _SMALL_LENGTH.sub(convert, text)


def to_mm(text, unit):
    """Return the typed number in millimetres, or None for invalid input."""
    factor = dict(UNITS).get(unit)
    if factor is None or not isinstance(text, str):
        return None
    match = _NUMBER.fullmatch(text)
    if not match:
        return None
    if "/" in match.group(1):
        from . import unitbox
        return unitbox.parse_length(match.group(1), unit, factor)
    try:
        value = float(match.group(1).replace(",", ".")) * factor
    except (ValueError, OverflowError):
        return None
    return value if math.isfinite(value) else None


def _spin_for(obj):
    """Find the spin box receiving an event, including its line edit."""
    while obj is not None:
        if isinstance(obj, QtWidgets.QAbstractSpinBox):
            return obj
        obj = obj.parent()
    return None


def _is_length_field(spin):
    if spin is None or not spin.isVisible() or spin.property("fw_inline_sizing"):
        return False

    parent = spin
    in_task_view = False
    while parent is not None:
        if parent.metaObject().className() == "Gui::TaskView::TaskView":
            in_task_view = True
            break
        parent = parent.parent()
    if not in_task_view:
        return False

    if "QuantitySpinBox" in spin.metaObject().className():   # Gui::QuantitySpinBox and Gui::PrefQuantitySpinBox
        # This deliberately recognizes only the common millimetre display.
        unit = spin.property("unit")
        if unit is not None and "mm" in str(unit).lower():
            return True
        raw = spin.property("rawValue")
        return raw is not None and spin.lineEdit().text().strip().lower().endswith("mm")

    return isinstance(spin, QtWidgets.QDoubleSpinBox) and ("mm" in spin.suffix().lower()
                                                          or spin.property("fw_length_power") == 1)   # pmlength


def _inside(widget, ancestor):
    return widget is not None and (
        widget is ancestor or ancestor.isAncestorOf(widget)
    )


def _hide_popup():
    global _popup
    popup = _popup
    _popup = None
    if popup is not None:
        try:
            popup.menu.hide()
            popup.hide()
            popup.deleteLater()
        except RuntimeError as _fw_err:
            _fw_log("pmunits.py:111", _fw_err)


def _check_focus(spin, popup):
    """Run after Qt has completed a focus change or opened the menu."""
    if popup is not _popup:
        return
    try:
        if not spin.isVisible():
            _hide_popup()
            return
        app = QtWidgets.QApplication.instance()
        focus = app.focusWidget()
        active_popup = app.activePopupWidget()
        if (_inside(focus, spin) or _inside(focus, popup)
                or _inside(focus, popup.menu)
                or active_popup is popup.menu or popup.menu.isVisible()):
            return
        _hide_popup()
    except RuntimeError:
        _hide_popup()


class _UnitsButton(QtWidgets.QToolButton):
    def __init__(self, popup):
        super().__init__(popup)
        self._units_popup = popup
        self.setText("Units    >")
        self.setFocusPolicy(QtCore.Qt.NoFocus)
        self.clicked.connect(self._open_menu)

    def _open_menu(self):
        popup = self._units_popup
        if not popup.menu.isVisible():
            popup.menu.popup(self.mapToGlobal(self.rect().topRight()))

    def enterEvent(self, event):
        super().enterEvent(event)
        self._open_menu()


class _UnitsPopup(QtWidgets.QWidget):
    def __init__(self, spin):
        super().__init__(spin, QtCore.Qt.ToolTip | QtCore.Qt.FramelessWindowHint)
        self.spin = spin
        self.setAttribute(QtCore.Qt.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(QtCore.Qt.NoFocus)

        self.button = _UnitsButton(self)
        layout = QtWidgets.QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.button)

        self.menu = QtWidgets.QMenu(self)
        for name, _factor in UNITS:
            action = self.menu.addAction(name)
            action.triggered.connect(
                lambda checked=False, selected=name: self._choose(selected)
            )
        self.menu.aboutToHide.connect(self._menu_hidden)
        spin.installEventFilter(self)

    def eventFilter(self, watched, event):
        # Opening this field's own menu is not the end of the edit.
        return (isinstance(event, QtGui.QFocusEvent) and event.type() == QtCore.QEvent.FocusOut
                and event.reason() == QtCore.Qt.PopupFocusReason
                and QtWidgets.QApplication.activePopupWidget() is self.menu)

    def _menu_hidden(self):
        QtCore.QTimer.singleShot(0, lambda: _check_focus(self.spin, self))

    def _choose(self, unit):
        spin = self.spin
        try:
            from . import pmvalues
            edit = spin.lineEdit()
            number = number_text(edit.text())
            value = to_mm(edit.text(), unit)
            if number and spin.property("fw_sketch_length"):
                # The menu can resolve to the old stored value. In that
                # case Qt emits no valueChanged, but the entry still needs
                # to carry its explicit unit through editingFinished.
                edit.selectAll()
                edit.insert(number + unit)
            if value is not None and not pmvalues._out_of_range(spin, value):
                if "QuantitySpinBox" in spin.metaObject().className():   # Gui::QuantitySpinBox and Gui::PrefQuantitySpinBox
                    spin.setProperty("rawValue", value)      # Gui::QuantitySpinBox: sets the text and sends valueChanged
                    spin.lineEdit().setText(format(value, ".15g") + " mm")
                    spin.editingFinished.emit()
                elif isinstance(spin, QtWidgets.QDoubleSpinBox):
                    spin.setValue(value)
                    if spin.property("fw_sketch_length"):
                        spin.editingFinished.emit()
            _hide_popup()
            spin.setFocus(QtCore.Qt.OtherFocusReason)
        except Exception as error:
            _hide_popup()
            App.Console.PrintLog("FreeCAD pmunits: %s\n" % error)


def _show_popup(spin):
    global _popup
    if _popup is not None:
        try:
            if _popup.spin is not spin:
                _hide_popup()
        except RuntimeError:
            _hide_popup()
    if _popup is None:
        _popup = _UnitsPopup(spin)
    _popup.adjustSize()
    _popup.move(spin.mapToGlobal(spin.rect().bottomLeft()))
    _popup.show()


def _handler(obj, event):
    try:
        spin = _spin_for(obj)
        if event.type() == QtCore.QEvent.FocusOut:
            if _popup is not None and spin is _popup.spin:
                popup = _popup
                QtCore.QTimer.singleShot(0, lambda: _check_focus(spin, popup))
        elif event.type() == QtCore.QEvent.KeyPress:
            if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter, QtCore.Qt.Key_Escape):
                if _popup is not None and spin is _popup.spin:
                    _hide_popup()
            elif (len(event.text()) == 1 and event.text().isalpha()
                  and any(u.startswith(event.text()) for u, _ in UNITS)
                  and _is_length_field(spin) and suggestions_enabled()
                  and not _no_row(spin)
                  and re.fullmatch(r"\s*[+-]?[\d.,]+\s*", spin.lineEdit().text())):
                _show_popup(spin)
    except Exception as error:
        App.Console.PrintLog("FreeCAD pmunits: %s\n" % error)
    return False


def _no_row(spin):
    try:
        from . import pmvalues
        return pmvalues.no_unit_row(spin)
    except Exception:
        return False


def install():
    from . import events
    events.register(
        "pmunits", (QtCore.QEvent.KeyPress, QtCore.QEvent.FocusOut), _handler
    )
