# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: in Smart Dimension, a circle or arc picked with Shift held is dimensioned to its near side (Min) or
far side (Max) instead of its centre: the side of the circle the click was on, seen from the other item. The
Dimension PM that opens shows that Arc Condition on its Leaders tab.

Before this the condition could only be set afterwards, in the PM's Leaders tab (the pick always gave Center).

Off by default until the PC check passes: Preferences parameter "SmartDimensionShiftArc" (Mod/FreeWorks/Drawings)
= True.

install() (drawannot calls it when it loads) wraps drawdimtools.SmartDimension.click (to note which circle picks were
made with Shift, and where) and drawdimtools.make_smart (to set the condition on the dimension it makes, before its
PM opens). The value is written by drawdimpm.set_arc_condition, as the PM's own Arc Condition does.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "SmartDimensionShiftArc"
CURRENT = []                 # the Smart Dimension tool whose click is running

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def shift_held():
    from PySide import QtCore, QtWidgets
    return bool(QtWidgets.QApplication.keyboardModifiers() & QtCore.Qt.ShiftModifier)


def side(kind, centre, click, other):
    """"Min" when the click is on the side of the circle facing other (along what kind measures), else "Max"."""
    if kind == "DistanceX":
        near = abs(click[0] - other[0]) < abs(centre[0] - other[0])
    elif kind == "DistanceY":
        near = abs(click[1] - other[1]) < abs(centre[1] - other[1])
    else:
        near = math.hypot(click[0] - other[0], click[1] - other[1]) < \
            math.hypot(centre[0] - other[0], centre[1] - other[1])
    return "Min" if near else "Max"


def conditions(kind, picks, marks):
    """[first, second] arc conditions for the two picks; None when no Shift pick of a circle is among them."""
    from . import drawdimtools as DT
    if len(picks) != 2 or kind not in ("DistanceX", "DistanceY", "Distance"):
        return None
    out = []
    for i, e in enumerate(picks):
        g = marks.get(i)
        if g is None or e[0] != "circle":
            out.append("Center")
            continue
        out.append(side(kind, e[2], g, DT._anchor(picks[1 - i])))
    return out if any(c != "Center" for c in out) else None


def install(DT):
    if getattr(DT, "_fw_shift_arc", False):
        return
    click0 = DT.SmartDimension.click
    make0 = DT.make_smart

    def click(self, p, _click0=click0):
        if not enabled():
            return _click0(self, p)
        from . import drawviews as DV
        shift = globals()["shift_held"]()
        n = len(self.picks)
        marks = self.__dict__.setdefault("_fw_shift_marks", {})
        CURRENT[:] = [self]
        try:
            out = _click0(self, p)
        finally:
            CURRENT[:] = []
        try:
            if not self.picks:
                marks.clear()                          # placed, or the picks were cleared
            elif len(self.picks) > n and self.picks[-1][0] == "circle":
                v = self.view()
                if shift and v is not None:
                    marks[len(self.picks) - 1] = DV.to_geometry(v, p)
                else:
                    marks.pop(len(self.picks) - 1, None)
        except Exception as error:
            _fw_log("drawdimshift click", error)
        return out

    def make_smart(page, view, picks, at, _make0=make0):
        picked = list(picks)
        dim = _make0(page, view, picks, at)
        if dim is None or not enabled() or not CURRENT:
            return dim
        try:
            marks = dict(getattr(CURRENT[0], "_fw_shift_marks", {}) or {})
            conds = conditions(getattr(dim, "Type", ""), picked, marks) if marks else None
            if conds is not None:
                from . import drawdimpm      # no undo step of its own: undo takes the dimension away, as one step
                drawdimpm.set_arc_condition(dim, conds)
                page.Document.recompute()
        except Exception as error:
            _fw_log("drawdimshift make", error)
        return dim
    DT.SmartDimension.click = click
    DT.make_smart = make_smart
    DT._fw_shift_arc = True
