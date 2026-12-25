# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the Dimension PM's radius and diameter leader options (Leaders tab, Witness/Leader Display).

- Use document bend length / bend length (radius and diameter): the leader runs from the arc along the radius,
  then bends to a horizontal shoulder of that length into the text. Unticked, the length is the dimension's own;
  ticked, the leader is drawn as the drawing standard draws it (TechDraw has no document bend length to take).
- Foreshortened (radius): the radius line is drawn with a zigzag break, as for an arc whose centre is far away.
- Second outside arrow (diameter): a diameter drawn with one arrowhead gets the second one on the far side of the
  circle, pointing in, as SolidWorks draws it.

TechDraw draws none of these and has no property for them. The choices are kept on the dimension
(SWBendLength mm or "", SWForeshortened "1", SWSecondArrow "1") and drawn by redrawing what TechDraw drew, in
drawdimlines' pass (the same one as Hide Dimension Line, line styles and Break Lines; this module is a
drawdimlines.SHAPERS entry). They follow on change, recompute, selection and the slow timer, as those do. A file
opened in FreeCAD without FreeWorks shows the dimension as TechDraw draws it.

How the bend is found: the leader sub-path is the one that starts at the arrow tip, or (a radius in FreeCAD 26.3)
runs from the circle's centre through the tip: it then starts at the tip, as SolidWorks draws it. Its last point is
where it meets the text. The circle's centre is one radius past the tip along the leader (the arrows are outside, which is
when a bent leader is drawn). The shoulder runs from the bend point to the text end; the bend point is put "bend
length" before the text end, and the tip moves round the arc so the leader still points at the centre (the
arrowhead turns with it). A leader inside the circle, or one too short for the length, is left as drawn.

On by default. Switch: Preferences parameter "DimensionRadialLeaders" (Mod/FreeWorks/Drawings)
= True, read live (off: the controls are not shown and nothing is redrawn). install() (drawdimpm calls it when it
loads) adds the controls to DimensionPanel.leaders_tab and registers the shaper with drawdimlines.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DimensionRadialLeaders"
BEND, FORESHORT, SECOND = "SWBendLength", "SWForeshortened", "SWSecondArrow"
TAG = "fw_second_arrow"            # our second arrowhead item (data 0)
ZIG_MM = 1.5                       # the Foreshortened zigzag's height, sheet mm
REZ = 10.0
_ORIG = {}                         # drawdimlines.key(dimension) -> TechDraw's arrow places [(x, y, rotation)]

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
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


# --------------------------------------------------------------------------- kept on the dimension
def bend_length(dim):
    """The dimension's own bend length (mm), or None (drawn as the standard draws it)."""
    try:
        v = float(getattr(dim, BEND, "") or "nan")
        return v if v == v and v > 0 else None
    except ValueError:
        return None


def foreshortened(dim):
    return dim.Type == "Radius" and getattr(dim, FORESHORT, "") == "1"


def second_arrow(dim):
    return dim.Type == "Diameter" and getattr(dim, SECOND, "") == "1"


def _set(dim, name, value, doc):
    if name not in dim.PropertiesList:
        dim.addProperty("App::PropertyString", name, "FreeCAD", doc)
    setattr(dim, name, value)
    dim.touch()


def set_bend(dim, length):
    """length None or 0: the standard's leader; else the bend length in mm."""
    _set(dim, BEND, "" if not length else "%g" % float(length), "Bent leader length (mm), empty = document")


def set_foreshortened(dim, on):
    _set(dim, FORESHORT, "1" if on else "", "Foreshortened radius")


def set_second_arrow(dim, on):
    _set(dim, SECOND, "1" if on else "", "Second outside arrow")
    if not on:
        clear(dim)


# --------------------------------------------------------------------------- geometry (TechDraw's scene units)
def _unit(x, y):
    n = math.hypot(x, y)
    return (x / n, y / n) if n > 1e-12 else (0.0, 0.0)


def _straight(seg):
    return all(t in (0, 1) for t, _x, _y in seg)


def leader_of(segs, tip, near=1.5):
    """(index of the straight sub-path that starts or ends at the arrow tip or runs through it, its points from the
    tip out to the text), else None."""
    for i, seg in enumerate(segs):
        if len(seg) < 2 or not _straight(seg):
            continue
        a, b = (seg[0][1], seg[0][2]), (seg[-1][1], seg[-1][2])
        if math.hypot(a[0] - tip[0], a[1] - tip[1]) < near:
            return i, [(p[1], p[2]) for p in seg]
        if math.hypot(b[0] - tip[0], b[1] - tip[1]) < near:
            return i, [(p[1], p[2]) for p in reversed(seg)]
    for i, seg in enumerate(segs):             # from the circle's centre (the item's origin) through the tip
        if len(seg) != 2 or not _straight(seg):
            continue
        a, b = (seg[0][1], seg[0][2]), (seg[1][1], seg[1][2])
        if math.hypot(*a) > math.hypot(*b):
            a, b = b, a
        n, t = math.hypot(b[0] - a[0], b[1] - a[1]), math.hypot(tip[0] - a[0], tip[1] - a[1])
        ux, uy = _unit(b[0] - a[0], b[1] - a[1])
        if math.hypot(*a) < near and near < t < n - near and math.hypot(
                a[0] + ux * t - tip[0], a[1] + uy * t - tip[1]) < near:
            return i, [tip, b]
    return None


def centre(pts, r):
    """The circle's centre from a leader (points from the tip out to the text), arrows outside."""
    (tx, ty), (px, py) = pts[0], pts[1]
    ux, uy = _unit(tx - px, ty - py)
    return tx + ux * r, ty + uy * r


def bend(pts, c, r, length):
    """The leader with a horizontal shoulder of length into its text end: (points, new tip), or None."""
    ex, ey = pts[-1]
    px, py = pts[-2]
    if abs(ey - py) < 1e-6 and abs(ex - px) > 1e-6:
        s = 1.0 if ex > px else -1.0           # it ends in a shoulder already: same side
    else:
        s = 1.0 if ex >= pts[0][0] else -1.0
    bx, by = ex - s * length, ey
    if math.hypot(bx - c[0], by - c[1]) <= r + 1e-6:
        return None                            # the bend would be inside the circle: left as drawn
    ux, uy = _unit(bx - c[0], by - c[1])
    tip = (c[0] + ux * r, c[1] + uy * r)
    return [tip, (bx, by), (ex, ey)], tip


def zigzag(pts, h):
    """The first straight piece of a leader (from the tip) with a zigzag break in its middle."""
    (ax, ay), (bx, by) = pts[0], pts[1]
    n = math.hypot(bx - ax, by - ay)
    if n < 4 * h:
        return pts
    ux, uy = (bx - ax) / n, (by - ay) / n
    vx, vy = -uy, ux
    m = n / 2.0
    z = [(ax + ux * (m - h), ay + uy * (m - h)),
         (ax + ux * (m - h / 2.0) + vx * h, ay + uy * (m - h / 2.0) + vy * h),
         (ax + ux * (m + h / 2.0) - vx * h, ay + uy * (m + h / 2.0) - vy * h),
         (ax + ux * (m + h), ay + uy * (m + h))]
    return [pts[0]] + z + list(pts[1:])


def _angle(x, y):
    return math.degrees(math.atan2(y, x))


# --------------------------------------------------------------------------- the drawdimlines shaper
def _scale(dim):
    try:
        from . import drawviews as DV
        return DV.view_scale(dim.References2D[0][0])
    except Exception:
        return 1.0


def _radius(dim):
    v = float(dim.getRawValue())
    return (v / 2.0 if dim.Type == "Diameter" else v) * _scale(dim) * REZ


def _visible(arrows):
    """The arrowheads that show: a dimension with one keeps its other item with an empty path (FreeCAD 26.3)."""
    return [a for a in arrows if a.isVisible() and not (hasattr(a, "path") and a.path().isEmpty())]


class Shaper:
    def wants(self, dim):
        return enabled() and dim.Type in ("Radius", "Diameter") and (
            bend_length(dim) is not None or foreshortened(dim) or second_arrow(dim))

    def clear(self, dim):
        clear(dim)

    def shape(self, dim, item, path_item, segs, arrows):
        from . import drawdimlines as L
        name = L.key(dim)
        fresh = L._RAW.get(name, (None, None))[1] is None
        if fresh or name not in _ORIG or len(_ORIG[name]) != len(arrows):
            _ORIG[name] = [(a.pos().x(), a.pos().y(), a.rotation()) for a in arrows]
        else:
            for a, (x, y, rot) in zip(arrows, _ORIG[name]):
                a.setPos(x, y)                 # our last move undone: shaped from TechDraw's places again
                a.setRotation(rot)
        shown = _visible(arrows)
        if not shown:
            return segs
        arrow = shown[0]
        tip = (arrow.pos().x(), arrow.pos().y())
        found = leader_of(segs, tip)
        if found is None:
            return segs
        i, pts = found
        r = _radius(dim)
        c = centre(pts, r)
        out = list(segs)
        length = bend_length(dim)
        if length is not None and len(shown) == 1:
            got = bend(pts, c, r, length * REZ)
            if got is not None:
                pts, new_tip = got
                turn = _angle(new_tip[0] - c[0], new_tip[1] - c[1]) - _angle(tip[0] - c[0], tip[1] - c[1])
                arrow.setPos(new_tip[0], new_tip[1])
                arrow.setRotation(arrow.rotation() + turn)
                tip = new_tip
        if foreshortened(dim):
            pts = zigzag(pts, ZIG_MM * REZ)
        out[i] = [(0, pts[0][0], pts[0][1])] + [(1, x, y) for x, y in pts[1:]]
        if second_arrow(dim) and len(shown) == 1:
            far = (2 * c[0] - tip[0], 2 * c[1] - tip[1])
            put_second(item, arrow, far, arrow.rotation() + 180.0, not L.hidden(dim, L.DIM_LINE))
        else:
            clear_item(item)
        return out


def _ours(item):
    return [k for k in (item.childItems() or []) if k.data(0) == TAG]


def put_second(item, arrow, at, rotation, visible=True):
    """Our second arrowhead (a copy of TechDraw's) at at, turned by rotation."""
    from PySide import QtWidgets, QtGui
    mine = _ours(item)
    k = mine[0] if mine else None
    if k is None:
        k = QtWidgets.QGraphicsPathItem(item)
        k.setData(0, TAG)
        try:
            k.setPath(arrow.path())
            k.setPen(arrow.pen())
            k.setBrush(arrow.brush())
        except Exception as error:
            _fw_log("drawradleader arrow copy", error)
            p = QtGui.QPainterPath()             # a filled arrowhead, pointing along +x
            p.moveTo(0, 0)
            p.lineTo(-35, -12)
            p.lineTo(-35, 12)
            p.closeSubpath()
            k.setPath(p)
            k.setBrush(QtGui.QBrush(QtGui.QColor(0, 0, 0)))
        k.setZValue(arrow.zValue())
    k.setPos(at[0], at[1])
    k.setRotation(rotation)
    k.setVisible(bool(visible))


def clear_item(item):
    for k in _ours(item):
        try:
            sc = k.scene()
            if sc is not None:
                sc.removeItem(k)
            else:
                k.setParentItem(None)
        except Exception as error:
            _fw_log("drawradleader clear", error)


def clear(dim):
    """Our second arrowhead taken off this dimension, wherever it is drawn."""
    try:
        from . import drawdimlines as L
        for sc in L._scenes(dim.Document):
            for it in sc.items():
                if it.data(1) == dim.Name:
                    clear_item(it)
    except Exception as error:
        _fw_log("drawradleader clear dim", error)


# --------------------------------------------------------------------------- the PM controls
def controls(panel):
    """Witness/Leader Display gets the dimension type's options (radius and diameter only)."""
    from PySide import QtWidgets
    from . import drawdimlines as L, drawlive as DL
    dim = panel.dim
    if not enabled() or dim.Type not in ("Radius", "Diameter"):
        return
    page = panel.lay.parentWidget()             # the Leaders page (not yet in the tabs while it is built)
    box = page.findChild(QtWidgets.QWidget, "SWDrawGroup_WitnessLeaderDisplay") if page is not None else None
    if box is None or box.layout() is None:
        return
    lay = box.layout()
    if dim.Type == "Radius":
        panel.foreshortened = QtWidgets.QCheckBox("Foreshortened", box)
        panel.foreshortened.setObjectName("SWDimForeshortened")
        panel.foreshortened.setChecked(foreshortened(dim))
        lay.addWidget(panel.foreshortened)
        panel.foreshortened.toggled.connect(
            lambda on: (panel.change(lambda: set_foreshortened(panel.dim, on)), L._later()))
    else:
        panel.second_arrow = QtWidgets.QCheckBox("Second outside arrow", box)
        panel.second_arrow.setObjectName("SWDimSecondArrow")
        panel.second_arrow.setChecked(second_arrow(dim))
        lay.addWidget(panel.second_arrow)
        panel.second_arrow.toggled.connect(
            lambda on: (panel.change(lambda: set_second_arrow(panel.dim, on)), L._later()))
    own = bend_length(dim)
    panel.bend_doc = QtWidgets.QCheckBox("Use document bend length", box)
    panel.bend_doc.setObjectName("SWDimBendDoc")
    panel.bend_doc.setChecked(own is None)
    lay.addWidget(panel.bend_doc)
    row = QtWidgets.QHBoxLayout()
    panel.bend_label = QtWidgets.QLabel("Bend length:", box)
    row.addWidget(panel.bend_label)
    panel.bend = QtWidgets.QDoubleSpinBox(box)
    panel.bend.setObjectName("SWDimBendLength")
    panel.bend.setRange(0.5, 100.0)
    panel.bend.setDecimals(2)
    panel.bend.setSingleStep(0.5)
    panel.bend.setSuffix("mm")
    panel.bend.setValue(own if own is not None else 6.35)
    row.addWidget(panel.bend)
    lay.addLayout(row)

    def shown():
        on = not panel.bend_doc.isChecked()
        DL.row(panel.bend, on)                  # the length shows while it is the dimension's own (never greyed)
        panel.bend_label.setVisible(on)

    def go(*_):
        shown()
        length = None if panel.bend_doc.isChecked() else panel.bend.value()
        panel.change(lambda: set_bend(panel.dim, length))
        L._later()
    shown()
    panel.bend_doc.toggled.connect(go)
    panel.bend.valueChanged.connect(go)


def install(host):
    P = host.DimensionPanel
    if getattr(P, "_fw_radial_leaders", False):
        return
    leaders0 = P.leaders_tab

    def leaders_tab(self, _leaders0=leaders0):
        out = _leaders0(self)
        try:
            controls(self)
        except Exception as error:
            _fw_log("drawradleader controls", error)
        return out
    P.leaders_tab = leaders_tab
    P._fw_radial_leaders = True
    from . import drawdimlines as L
    if not any(isinstance(s, Shaper) for s in getattr(L, "SHAPERS", [])):
        L.SHAPERS.append(Shaper())
