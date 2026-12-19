# SPDX-License-Identifier: LGPL-2.1-or-later
"""NO DEAD CONTROLS on every PropertyManager page (PM thread):

A control on the open page that is greyed out (setEnabled(False), or under an unchecked group) is hidden instead,
with its row label, and comes back as soon as it can be used again. This covers the add-on's own pages and
FreeCAD's own task panels shown as PropertyManagers alike, so a page never shows a box or button that does nothing.

Left alone: the OK / Cancel buttons (a page that is not ready greys OK, as SolidWorks does), scroll bars, tab
scroll arrows, the editor inside a spin box or drop-down, and anything a page marks with the Qt property
"fw_keep_grey" (on the control or a parent).

A form row's label whose field the page itself has hidden ("Up to:" while the end condition is Blind, "Distance 2:"
for an equal-distance chamfer) is hidden with it too, and comes back with the field: a caption with nothing beside it
is dead as well.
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


import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

MARK = "fw_nogrey"
ORPHAN = "fw_nogrey_orphan"     # a form label hidden because its field is hidden
KEEP = "fw_keep_grey"
HEADERS = ("SWStyle_PMHeader",)       # the PropertyManager header (its own OK / Cancel buttons)
INTERVAL = 250          # ms, while a page is open
_state = {"timer": None, "view": None}

CONTROLS = (QtWidgets.QAbstractButton, QtWidgets.QComboBox, QtWidgets.QAbstractSpinBox, QtWidgets.QLineEdit,
            QtWidgets.QAbstractItemView, QtWidgets.QAbstractSlider, QtWidgets.QTextEdit, QtWidgets.QPlainTextEdit,
            QtWidgets.QLabel)
# a greyed caption is dead too: the name beside a greyed mate type button, "Mate alignment:" over greyed
# alignment buttons, a heading under an unchecked group. It goes with its control (the button was hidden and
# its name stayed, greyed: Mate's Tangent, Concentric, Profile Center, the Mechanical mates)


def _alive(w):
    try:
        from shiboken6 import isValid
    except ImportError:
        try:
            from shiboken2 import isValid
        except ImportError:
            return w is not None
    return w is not None and isValid(w)


def task_view():
    v = _state["view"]
    if _alive(v):
        return v
    _state["view"] = None
    mw = Gui.getMainWindow()
    for w in mw.findChildren(QtWidgets.QWidget):
        if w.metaObject().className() == "Gui::TaskView::TaskView":
            _state["view"] = w
            return w
    return None


def _skipped(w, view):
    """OK / Cancel, scroll bars, tab arrows, inner editors and kept-grey controls stay as they are."""
    if isinstance(w, QtWidgets.QScrollBar) or w.objectName().startswith("qt_"):
        return True
    if isinstance(w, QtWidgets.QLabel) and not w.text().strip():
        pix = w.pixmap()
        if pix is None or pix.isNull():
            return True         # an empty label is spacing, not a control
    p = w.parentWidget()
    if isinstance(p, (QtWidgets.QTabBar, QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox)):
        return True
    while p is not None and p is not view:
        if isinstance(p, (QtWidgets.QDialogButtonBox, QtWidgets.QAbstractItemView, QtWidgets.QAbstractScrollArea)) \
                and not isinstance(p, QtWidgets.QScrollArea):
            return True
        if p.objectName() in HEADERS:
            return True     # the page header's OK / Cancel / pushpin: OK greyed until ready, as SolidWorks
        if p.property(KEEP):
            return True
        p = p.parentWidget()
    return bool(w.property(KEEP))


def _label(w):
    """The row label a form layout puts beside w, else None."""
    p = w.parentWidget()
    lay = p.layout() if p is not None else None
    if isinstance(lay, QtWidgets.QFormLayout):
        try:
            return lay.labelForField(w)
        except Exception:
            return None
    if isinstance(lay, QtWidgets.QGridLayout):
        # FreeCAD's .ui panels: "Depth:" in the cell just left of its box, nothing else in the row
        try:
            i = lay.indexOf(w)
            if i < 0:
                return None
            r, c, rs, cs = lay.getItemPosition(i)
            left = lay.itemAtPosition(r, c - 1) if c > 0 else None
            lab = left.widget() if left is not None else None
            if not isinstance(lab, QtWidgets.QLabel) or not lab.text().strip().endswith(":"):
                return None
            for k in range(lay.columnCount()):
                it = lay.itemAtPosition(r, k)
                o = it.widget() if it is not None else None
                if o is not None and o is not w and o is not lab and not o.isHidden():
                    return None             # the row holds other controls: the label stays for them
            return lab
        except Exception:
            return None
    return None


def _hide(w):
    w.setProperty(MARK, True)
    w.hide()
    lab = _label(w)
    if lab is not None and not lab.isHidden():
        lab.setProperty(MARK, True)
        lab.hide()


def _show(w):
    w.setProperty(MARK, False)
    w.show()
    lab = _label(w)
    if lab is not None and lab.property(MARK):
        lab.setProperty(MARK, False)
        lab.show()


def _layout_safe():
    """itemat-safe r1 switch: Mod/FreeWorks LayoutItemSafe (default on). Off = the old itemAt reads."""
    try:
        import FreeCAD
        return FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("LayoutItemSafe", True)
    except Exception:
        return True


def _form_part(lay, row, role):
    """(widget, layout, cell present) of one form cell, without keeping the QLayoutItem wrapper (itemat-safe r1: FreeCAD rebuilds
    its task forms when a page changes mode, and a kept item wrapper can alias a later Qt object)."""
    from .pmfields import _forget
    item = lay.itemAt(row, role)
    if item is None:
        return None, None, False
    w = item.widget()
    if w is not None and not isinstance(w, QtWidgets.QWidget):
        w = None
    sub = item.layout() if w is None else None
    if sub is not None and not isinstance(sub, QtWidgets.QLayout):
        sub = None
    if sub is None:
        _forget(item)
    del item
    return w, sub, True


def _field_hidden(item):
    """True when a form row's field (a widget, or a layout of widgets) is hidden by the page."""
    w = item.widget()
    if w is not None:
        return w.isHidden()
    lay = item.layout()
    if lay is None:
        return False
    ws = [lay.itemAt(i).widget() for i in range(lay.count())]
    ws = [x for x in ws if x is not None]
    return bool(ws) and all(x.isHidden() for x in ws)


def _field_hidden_safe(w, lay):
    """_field_hidden on a (widget, layout) pair; the inner layout is read through pmfields.sub_widget."""
    if w is not None:
        return w.isHidden()
    if lay is None:
        return False
    from .pmfields import sub_widget
    ws = [sub_widget(lay, i) for i in range(lay.count())]
    ws = [x for x in ws if x is not None]
    return bool(ws) and all(x.isHidden() for x in ws)


def _orphans(view):
    """Form labels follow their field: hidden while it is hidden, shown again with it."""
    n = 0
    safe = _layout_safe()
    for lay in view.findChildren(QtWidgets.QFormLayout):
        try:
            for r in range(lay.rowCount()):
                if safe:
                    lab, _sub, _has = _form_part(lay, r, QtWidgets.QFormLayout.LabelRole)
                    fw, fl, has_field = _form_part(lay, r, QtWidgets.QFormLayout.FieldRole)
                    if lab is None or not has_field or not isinstance(lab, QtWidgets.QLabel) \
                            or lab.property(KEEP):
                        continue
                    gone = _field_hidden_safe(fw, fl)
                else:
                    li = lay.itemAt(r, QtWidgets.QFormLayout.LabelRole)
                    fi = lay.itemAt(r, QtWidgets.QFormLayout.FieldRole)
                    lab = li.widget() if li is not None else None
                    if lab is None or fi is None or not isinstance(lab, QtWidgets.QLabel) or lab.property(KEEP):
                        continue
                    gone = _field_hidden(fi)
                if gone and not lab.isHidden():
                    lab.setProperty(ORPHAN, True)
                    lab.hide()
                    n += 1
                elif not gone and lab.isHidden() and lab.property(ORPHAN):
                    lab.setProperty(ORPHAN, False)
                    lab.show()
                    n += 1
        except RuntimeError:
            continue
        except Exception as _fw_err:
            _fw_log("pmnogrey:orphans", _fw_err)
    return n


def sweep(view=None):
    """One pass over the open page: greyed controls hidden, usable ones that were hidden for it shown again.
    The number of controls changed."""
    view = view or task_view()
    if view is None:
        return 0
    n = 0
    found = view.findChildren(QtWidgets.QWidget)
    for w in found:
        if not isinstance(w, CONTROLS):
            continue
        try:
            if w.property(MARK):
                if w.isEnabled() and w.isHidden():
                    _show(w)
                    n += 1
                elif not w.isHidden():
                    w.setProperty(MARK, False)          # the page showed it again itself: its own now
                continue
            if w.isEnabled() or w.isHidden() or not w.isVisibleTo(view) or _skipped(w, view):
                continue
            _hide(w)
            n += 1
        except RuntimeError:
            continue
        except Exception as _fw_err:
            _fw_log("pmnogrey:sweep", _fw_err)
    n += _orphans(view)
    try:
        from . import letgo     # letgo-1218: state lives in Qt properties; the wrappers are not needed after the pass
        letgo.let_go(found)
    except Exception:
        pass
    return n


def tool_page():
    """The sketch-tool PropertyManager in the left pane (Rectangle, Circle, Line...), else None."""
    try:
        from . import sketchtoolpm
        page = sketchtoolpm.current()
        return page if _alive(page) and page.isVisible() else None
    except Exception:
        return None


def _tick():
    try:
        if Gui.Control.activeDialog():
            sweep()
        page = tool_page()
        if page is not None:
            sweep(page)                 # sketch-tool pages sit in the left pane, not in the task view
    except Exception as _fw_err:
        _fw_log("pmnogrey:tick", _fw_err)


def install():
    if _state["timer"] is not None:
        return
    t = QtCore.QTimer(Gui.getMainWindow())
    t.setInterval(INTERVAL)
    t.timeout.connect(_tick)
    t.start()
    _state["timer"] = t
