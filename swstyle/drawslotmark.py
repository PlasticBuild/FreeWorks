# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the Center Mark PM's slot center marks (Manual Insert Options), for straight slots.

Manual Insert Options gets "Slot center marks": Slot ends or Slot center.
- Slot ends: clicking either end arc of a slot puts a center mark on both ends and joins them with a connection
  line (what For all slots already did; now a click on one slot does it too).
- Slot center: one center mark at the middle of the slot, turned to the slot (its arms along and across it), and
  a line along the slot from end to end that runs past both end arcs by the extended-line gap.
For all slots (Auto Insert) uses the chosen one too.
Arc slots (end caps on a circle about a centre, the sides concentric arcs) are found too: their ends are joined by
an arc on the slot's centre path, and Slot center puts the mark at the middle of that path, turned to it, with the
centre-path arc running past both end caps. A click on an arc that is not a slot's end, or on a full
circle, makes an ordinary center mark, as before.

Before this a click on a slot's end arc marked that arc only; only For all slots marked both ends and joined them,
and there was no mark at the slot's centre at all.

Off by default until the PC check passes: Preferences parameter "SlotCenterMarks" (Mod/FreeWorks/Drawings) = True,
read when the Center Mark PM opens (off: no row, everything as before). install() (drawannot calls it when it loads)
wraps CenterMarkPanel's build, sheet_click and all_of. round_edges pairs a slot's two end caps (straight or arc
slot alike); arc_slot() tells an arc slot by a side arc concentric with the centre path.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "SlotCenterMarks"
MODES = ("Slot ends", "Slot center")
OVER_MM = 2.0              # the slot line past each end arc, sheet mm (the centerline extension)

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


def slot_of(DA, view, centre, radius):
    """The slot ((i1, c1, r1), (i2, c2, r2)) whose end arc is the circle at centre with radius, else None."""
    for pair in DA.round_edges(view)["slots"]:
        for _i, c, r in pair:
            if (c - centre).Length < 1e-6 and abs(r - radius) < 1e-6:
                return pair
    return None


def slot_frame(c1, c2):
    """(middle, unit direction along the slot, length between the end centres, angle in degrees)."""
    d = c2 - c1
    n = d.Length
    u = d * (1.0 / n) if n > 1e-12 else App.Vector(1, 0, 0)
    return (c1 + c2) * 0.5, u, n, math.degrees(math.atan2(u.y, u.x))


def slot_line_ends(c1, c2, r, over):
    """The slot line from past one end arc to past the other (over in model units)."""
    _mid, u, _n, _ang = slot_frame(c1, c2)
    return c1 - u * (r + over), c2 + u * (r + over)


def _ang(v):
    return math.atan2(v.y, v.x)


def arc_slot(DA, view, pair):
    """(centre, path radius, start angle, sweep) in radians, counterclockwise, when pair's end caps belong to an
    arc slot (a side of the slot is an arc about one centre at path radius +- the cap radius), else None."""
    (_i1, c1, r), (_i2, c2, _r2) = pair
    for _i, e in DA.edges(view):
        cv = e.Curve
        if type(cv).__name__ != "Circle" or e.isClosed() or len(e.Vertexes) < 2:
            continue
        C = App.Vector(cv.Center.x, cv.Center.y, 0)
        R1, R2 = (c1 - C).Length, (c2 - C).Length
        if R1 < 1e-6 or abs(R1 - R2) > 1e-4 or (C - c1).Length < 1e-6:
            continue
        if abs(cv.Radius - (R1 + r)) > 1e-4 and abs(cv.Radius - (R1 - r)) > 1e-4:
            continue
        a1, a2 = _ang(c1 - C), _ang(c2 - C)
        sw = (a2 - a1) % (2 * math.pi)
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        am = (_ang(App.Vector(m.x, m.y, 0) - C) - a1) % (2 * math.pi)
        if am > sw:                         # the slot runs the other way round
            a1, sw = a2, 2 * math.pi - sw
        return C, R1, a1, sw
    return None


def _path_arc(DA, view, C, R, a0, a1):
    """A centre-path arc (counterclockwise from a0 to a1, radians) in the center mark style."""
    tag = DA._styled(view, view.makeCosmeticCircleArc(App.Vector(C.x, C.y, 0), R, math.degrees(a0),
                                                      math.degrees(a1)))
    DA._keep(view, "SWCenterMarks", [tag])
    return tag


def mark_slot(panel, DA, view, pair, mode):
    """The slot's center marks as the mode says. Returns True when something was drawn."""
    from . import drawviews as DV
    (_i1, c1, r1), (_i2, c2, r2) = pair
    key = (view.Name, round(c1.x, 6), round(c1.y, 6), round(c2.x, 6), round(c2.y, 6), mode)
    done = panel.__dict__.setdefault("_fw_slots_done", set())
    if key in done:
        return False
    done.add(key)
    arc = arc_slot(DA, view, pair)
    if arc is not None:
        from . import drawviews as DV
        C, R, a0, sw = arc
        if mode == "Slot center":
            am = a0 + sw / 2.0
            mid = C + App.Vector(math.cos(am), math.sin(am), 0) * R
            if DA.has_center_mark(view, mid):
                DA.drop_center_mark(view, mid)
            DA.center_mark(view, mid, r1, panel.size.value(), panel.extended.isChecked(),
                           angle=math.degrees(am) + 90.0 + panel.angle.value(), font=panel.font.isChecked())
            k = DV.view_scale(view) or 1.0
            past = (r1 + OVER_MM / k) / R             # past each end cap, as an angle on the path
            _path_arc(DA, view, C, R, a0 - past, a0 + sw + past)
            return True
        panel.mark(view, c1, r1)
        panel.mark(view, c2, r2)
        joined = panel.__dict__.setdefault("joined", set())
        pair_key = (view.Name, round(c1.x, 6), round(c1.y, 6), round(c2.x, 6), round(c2.y, 6))
        if pair_key not in joined:
            joined.add(pair_key)
            _path_arc(DA, view, C, R, a0, a0 + sw)     # the ends joined along the slot, as SolidWorks
        return True
    if mode == "Slot center":
        mid, _u, _n, ang = slot_frame(c1, c2)
        if DA.has_center_mark(view, mid):
            DA.drop_center_mark(view, mid)
        DA.center_mark(view, mid, r1, panel.size.value(), panel.extended.isChecked(),
                       angle=ang + panel.angle.value(), font=panel.font.isChecked())
        k = DV.view_scale(view) or 1.0
        a, b = slot_line_ends(c1, c2, r1, OVER_MM / k)
        DA.connection_line(view, a, b)
        return True
    panel.mark(view, c1, r1)
    panel.mark(view, c2, r2)
    joined = panel.__dict__.setdefault("joined", set())     # For all slots' own record: never a second line
    pair_key = (view.Name, round(c1.x, 6), round(c1.y, 6), round(c2.x, 6), round(c2.y, 6))
    if pair_key not in joined:
        joined.add(pair_key)
        DA.connection_line(view, c1, c2)
    return True


def _mode(panel):
    b = getattr(panel, "slot_mode", None)
    if b is None or b.checkedButton() is None:
        return None
    return b.checkedButton().text()


def install(DA):
    P = DA.CenterMarkPanel
    if getattr(P, "_fw_slot_marks", False):
        return
    build0, click0, all0 = P.build, P.sheet_click, P.all_of

    def build(self, _build0=build0):
        out = _build0(self)
        if enabled():
            try:
                from PySide import QtWidgets
                box = self.form.findChild(QtWidgets.QWidget, "SWDrawGroup_ManualInsertOptions")
                lay = box.layout()
                lay.addWidget(QtWidgets.QLabel("Slot center marks:", box))
                row = QtWidgets.QHBoxLayout()
                self.slot_mode = QtWidgets.QButtonGroup(box)
                for n, text in enumerate(MODES):
                    b = QtWidgets.QToolButton(box)
                    b.setText(text)
                    b.setCheckable(True)
                    b.setObjectName("SWCenterMarkSlot" + ("Ends" if n == 0 else "Center"))
                    b.setToolTip("Center marks on both ends of a slot, joined" if n == 0 else
                                 "One center mark at the slot's middle, with a line along the slot")
                    b.setChecked(n == 0)
                    self.slot_mode.addButton(b, n)
                    row.addWidget(b)
                row.addStretch(1)
                lay.addLayout(row)
            except Exception as error:
                _fw_log("drawslotmark row", error)
        return out

    def sheet_click(self, p, _click0=click0):
        mode = _mode(self)
        if mode is not None:
            try:
                view, hit = DA.circle_under(self.page, p, 2.0)
                if view is not None and hit is not None:
                    pair = slot_of(DA, view, hit[1], hit[2])
                    if pair is not None:
                        if mark_slot(self, DA, view, pair, mode):
                            self.say("Slot center marks placed.")
                        self.doc.recompute()
                        return True
            except Exception as error:
                _fw_log("drawslotmark click", error)
        return _click0(self, p)

    def all_of(self, kind, on, _all0=all0):
        mode = _mode(self)
        if kind != "slots" or mode is None or not on:
            return _all0(self, kind, on)
        from . import drawviews as DV
        for view in DV.D.views_of(self.page):
            try:
                pairs = DA.round_edges(view)["slots"]
            except Exception:
                continue
            for pair in pairs:
                try:
                    mark_slot(self, DA, view, pair, mode)
                except Exception as error:
                    _fw_log("drawslotmark all", error)
        self.doc.recompute()
    P.build, P.sheet_click, P.all_of = build, sheet_click, all_of
    P._fw_slot_marks = True
