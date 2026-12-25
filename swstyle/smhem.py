# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Hem on the SheetMetal add-on's hem (SheetMetalHem.SMHem).

Pick edges of the sheet metal part. The Hem PropertyManager follows SolidWorks' groups: Edges
(with Reverse Direction and the Material Inside / Bend Outside position), Type and Size (Closed,
Open, Tear Drop, Rolled with Length, Gap distance, Angle and Radius as each type uses them),
Miter Gap, Custom Bend Allowance and Custom Relief Type.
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

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtGui, QtWidgets

from . import naming, paths, smallowance, smbuild, smedgegeom, smflatten, smtear
from . import smlive, smrelief
from .smbaseflange import ALLOWANCES, RELIEFS, _active_body, _box, _spin
from .smedgeflange import EdgePicks, _radio, _root, edge_list, error_label, start as _start

COMMAND = "SWStyle_SMHem"
TITLE = "Hem"
LABEL = "Hem"
# SolidWorks type -> SheetMetal's HemType, and which size fields it uses
TYPES = (("Closed", "Flat", ("length",)), ("Open", "Open", ("length", "gap")),
         ("Tear Drop", "Teardrop", ("angle", "radius")), ("Rolled", "Rolled", ("angle", "radius")))
POSITIONS = (("Material Inside", "Material Inside"), ("Bend Outside", "Thickness Outside"))
# A Closed hem has no bend radius, and the engine can't cut a zero-width strip for Thickness
# Outside; Material Outside gives the same solid there.
CLOSED_OUTSIDE = "Material Outside"
# The engine's "Flat" hem has a zero bend radius, which no flat pattern can unfold. SolidWorks' Closed hem
# flattens, so a Closed hem is built as the engine's Open hem with this tiny gap (SWClosedHem marks it).
CLOSED_GAP = 0.01
# The page's Angle drives the hem. The engine rolls a Rolled hem to RollAngle only when it is "opened" (else as far as the
# sheet lets it), and makes a Tear Drop from its overall length. Hems of older files have neither mark and keep their shape
# until they are edited.
BY_ANGLE = "SWHemByAngle"
TEARDROP_LIMITS = "The angle of a tear drop hem must be more than 180 and at most 270 degrees."


def _type_icon(kind):
    """The hem's side view: the sheet (grey) folded back over itself as each type does (blue)."""
    from . import hidpi as _hidpi   # hidpi-1119: drawn at the screen's scale
    pix = _hidpi.canvas(28, 28)
    pix.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pix)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    try:
        from . import pmlayout
        dark = pmlayout._dark()
        blue, grey = (pmlayout.BLUE_DARK, pmlayout.GREY_DARK) if dark else (pmlayout.BLUE, pmlayout.GREY)
    except Exception:
        blue, grey = QtGui.QColor(0x2f, 0x6f, 0xc4), QtGui.QColor(0x5a, 0x5a, 0x5a)
    p.setPen(QtGui.QPen(grey, 2.2))
    p.drawLine(QtCore.QPointF(2, 20), QtCore.QPointF(18, 20))           # the sheet
    pen = QtGui.QPen(blue, 2.2)
    p.setPen(pen)
    path = QtGui.QPainterPath(QtCore.QPointF(18, 20))
    if kind == "Flat":            # Closed: flat back onto the sheet
        path.cubicTo(QtCore.QPointF(21, 20), QtCore.QPointF(21, 17.5), QtCore.QPointF(18, 17.5))
        path.lineTo(QtCore.QPointF(6, 17.5))
    elif kind == "Open":          # Open: back over the sheet with a gap
        path.cubicTo(QtCore.QPointF(24, 20), QtCore.QPointF(24, 13), QtCore.QPointF(18, 13))
        path.lineTo(QtCore.QPointF(6, 13))
    elif kind == "Teardrop":      # Tear Drop: a round loop closing onto the sheet
        path.cubicTo(QtCore.QPointF(27, 20), QtCore.QPointF(27, 6), QtCore.QPointF(18, 8))
        path.cubicTo(QtCore.QPointF(14, 9), QtCore.QPointF(12, 16), QtCore.QPointF(8, 18.5))
    else:                         # Rolled: an open curl
        path.cubicTo(QtCore.QPointF(26, 20), QtCore.QPointF(26, 8), QtCore.QPointF(19, 8))
        path.cubicTo(QtCore.QPointF(15, 8), QtCore.QPointF(14, 12), QtCore.QPointF(15, 14))
    p.drawPath(path)
    p.end()
    return QtGui.QIcon(pix)


def set_kind(obj, kind, gap=None):
    """The SolidWorks hem type on the engine's hem: kind is a TYPES value ("Flat" = Closed)."""
    if "SWClosedHem" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "SWClosedHem", "Sheet Metal", "Closed hem")
        obj.setEditorMode("SWClosedHem", 2)
    closed = kind == "Flat"
    obj.SWClosedHem = closed
    obj.HemType = "Open" if closed else kind
    obj.opened = closed or kind in ("Open", "Rolled")
    if BY_ANGLE not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", BY_ANGLE, "Sheet Metal", "The hem follows its angle")
        obj.setEditorMode(BY_ANGLE, 2)
    setattr(obj, BY_ANGLE, kind in ("Teardrop", "Rolled"))
    if closed:
        obj.opening = CLOSED_GAP
    elif gap is not None:
        obj.opening = gap


def teardrop_length(thickness, radius, angle):
    """The engine's overall length of the Tear Drop that turns by angle and then runs straight down onto the sheet."""
    if not 180.0 < angle <= 270.0 or radius <= 0:
        raise ValueError(TEARDROP_LIMITS if radius > 0 else "The radius of a tear drop hem must be more than 0.")
    half = math.radians(angle - 180.0) / 2
    return max(radius / math.tan(half) + radius + thickness + thickness * math.sin(2 * half), 2 * (radius + thickness))


def angle_of(obj):
    """The angle the hem turns by. A Rolled or Tear Drop hem of an older file did not follow its Angle: the one it has."""
    if obj.HemType not in ("Teardrop", "Rolled") or getattr(obj, BY_ANGLE, False) or \
            obj.HemType == "Rolled" and obj.opened:
        return obj.RollAngle.Value
    try:
        engine, t, r = _engine(), smedgegeom.thickness(obj) or 1.0, obj.radius.Value
        if obj.HemType == "Rolled":
            return math.floor(engine.generateRolledHem(t, r)[1] * 1e6) / 1e6        # (not more than the sheet lets it)
        return engine.generateTeardropHem(t, r, obj.width.Value, obj.IncludeBend,
                                          obj.opening.Value if obj.opened else 0.0)[1]
    except Exception as _fw_err:
        _fw_log("smhem.py:angle", _fw_err)
        return obj.RollAngle.Value


def bend_of(obj):
    """(inside radius, angle) of the hem's bend."""
    if obj.HemType in ("Flat", "Open"):
        return obj.opening.Value / 2 if obj.HemType == "Open" else 0.0, 180.0
    return obj.radius.Value, angle_of(obj)


def kind_of(obj):
    """The TYPES value of a hem ("Flat" for a Closed one, old or new)."""
    closed = getattr(obj, "SWClosedHem", False) and obj.HemType == "Open" and abs(obj.opening.Value - CLOSED_GAP) < 1e-9
    return "Flat" if closed else obj.HemType


# A hem folded to the inside at a corner runs into the flange beside it; the engine fuses the two and the part
# no longer flattens. SolidWorks stops the hem short of that flange, so each end that runs in gets a gap of one
# sheet thickness on the engine's own end gaps (gap1/gap2, not shown in the PM); SWHemEndClear holds what was
# added so the user's gaps stay as set.
END_CLEAR = "SWHemEndClear"


def _ends_in(obj):
    """The hem's edge ends that stop in the plane of another flange's face (an open corner where the flange
    beside it starts): the hem's end face then lies on that flange's face and the part does not unfold."""
    try:
        base = obj.baseObject[0].Shape
        if base.isNull():
            return []
        t = smedgegeom.thickness(obj) or 1.0
    except Exception as _fw_err:
        _fw_log("smhem.py:ends", _fw_err)
        return []
    hits = []
    for sub in obj.baseObject[1]:
        try:
            edge = base.getElement(sub)
        except Exception:
            continue
        if edge.Curve.TypeId != "Part::GeomLine":
            continue
        a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
        d = b - a
        if d.Length < 2 * t:
            continue
        d.normalize()
        sides = [f for f in base.ancestorsOfType(edge, Part.Face) if f.Surface.TypeId == "Part::GeomPlane"]
        if not sides:
            continue
        wall = max(sides, key=lambda f: f.Area)          # the wall's sheet face: its normal is the thickness way
        nt = wall.normalAt(*wall.Surface.parameter(edge.CenterOfMass))
        w = nt.cross(d)
        for v in (a, b):
            for f in base.Faces:
                if f.Surface.TypeId != "Part::GeomPlane":
                    continue
                n = f.Surface.Axis
                if abs(abs(n.dot(d)) - 1.0) > 1e-7 or abs((f.Surface.Position - v).dot(d)) > 1e-6:
                    continue
                across = [(p.Point - v).dot(nt) for p in f.Vertexes]
                along = [(p.Point - v).dot(w) for p in f.Vertexes]       # up the wall from the edge
                level = min(along) < t + 1e-4 and max(along) > -(t + 1e-4)
                if level and (min(across) < -(t + 1e-4) or max(across) > 1e-4):
                    hits.append(v)
                    break
    return hits


def _hem_beside(obj, edge):
    """[how far from the edge's start, from its end] another hem lies on the sheet where this one folds to: made one after
    the other round a corner, the second would run into the first."""
    out = [0.0, 0.0]
    base = obj.baseObject[0].Shape
    sides = [f for f in base.ancestorsOfType(edge, Part.Face) if f.Surface.TypeId == "Part::GeomPlane"]
    if edge.Curve.TypeId != "Part::GeomLine" or not sides:
        return out
    t = smedgegeom.thickness(obj) or 1.0
    wall = max(sides, key=lambda f: f.Area)
    up = wall.normalAt(*wall.Surface.parameter(edge.CenterOfMass)) * (-1.0 if obj.invert else 1.0)
    a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
    d = b - a
    long = d.Length
    d.normalize()
    into = up.cross(d)
    if into.dot(wall.CenterOfMass - a) < 0:
        into = into * -1.0
    low = (t if obj.invert else 0.0) + 1e-6
    high = low + t + (obj.opening.Value if obj.HemType in ("Flat", "Open") else 2 * obj.radius.Value + t)
    for f in base.Faces:
        flat = f.Surface.TypeId == "Part::GeomPlane"
        points = [p - a for p in ([v.Point for v in f.Vertexes] if flat else f.tessellate(t / 10.0)[0])]
        if not points or min(p.dot(up) for p in points) > high:
            continue
        points = [p for p in points if p.dot(up) > low]
        if not points:
            continue
        along, deep = [p.dot(d) for p in points], [p.dot(into) for p in points]
        if min(deep) > obj.width.Value + _reach(obj) or max(deep) < 1e-4 or max(along) < 1e-4 or min(along) > long - 1e-4:
            continue
        if min(along) < 4 * t + _reach(obj) and max(along) < long / 2:
            out[0] = max(out[0], max(along))
        elif max(along) > long - 4 * t - _reach(obj) and min(along) > long / 2:
            out[1] = max(out[1], long - min(along))
    return out


def _reach(obj):
    """The radius or opening of the hem, whichever is larger."""
    return max(obj.radius.Value, obj.opening.Value)


def clear_ends(obj):
    """Stops a hem one thickness short at each end that runs into a flange or another hem beside it (see END_CLEAR)."""
    if not is_hem(obj) or not hasattr(obj, "gap1"):
        return False
    if END_CLEAR not in obj.PropertiesList:
        obj.addProperty("App::PropertyFloatList", END_CLEAR, "Sheet Metal", "End gaps added where the hem meets a flange")
        obj.setEditorMode(END_CLEAR, 2)
    held = list(getattr(obj, END_CLEAR, []) or [])
    added = held + [0.0] * 3
    g1, g2 = obj.gap1.Value - added[0], obj.gap2.Value - added[1]
    t = smedgegeom.thickness(obj) or 1.0

    def build(c1, c2, turned=0.0):
        obj.gap1, obj.gap2 = g1 + c1, g2 + c2
        setattr(obj, END_CLEAR, [c1, c2, turned, 1.0])
        obj.recompute()

    hits = _ends_in(obj)
    edge = None
    try:
        edge = obj.baseObject[0].Shape.getElement(obj.baseObject[1][0])
    except Exception as _fw_err:
        _fw_log("smhem.py:clear", _fw_err)
    want = [0.0, 0.0]
    ends = []
    if edge is not None and len(obj.baseObject[1]) == 1:
        a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
        for q in hits:
            i = 0 if (q - a).Length < (q - b).Length else 1
            want[i] = t
        for i, far in enumerate(_hem_beside(obj, edge)):
            if far and not want[i]:
                want[i] = far + t
        ends = [(q, inward, c) for q, inward, c in ((a, b - a, want[0]), (b, a - b, want[1])) if c]
    elif hits:
        want = [t, t]                   # several edges: both ends of the set
    if want == added[:2]:
        if len(held) < 4:               # looked at and free: a later change can still bring the other hem here
            touched = "Touched" in obj.State
            setattr(obj, END_CLEAR, [added[0], added[1], added[2], 1.0])
            if not touched:
                obj.purgeTouched()
        return False
    build(want[0], want[1])
    if ends and not _short_of(obj, ends):
        build(want[1], want[0], 1.0)    # the engine's Left/Right the other way round on this edge
        if not _short_of(obj, ends):
            build(want[0], want[1])
    return _done(obj)


def _short_of(obj, ends):
    """True when the hem's own material stops far enough from each (end, inward, how far) given."""
    try:
        extra = obj.Shape.cut(obj.baseObject[0].Shape)
        pts = [p.Point for p in extra.Vertexes]
    except Exception as _fw_err:
        _fw_log("smhem.py:short", _fw_err)
        return True
    if not pts:
        return True
    for v, inward, far in ends:
        inward = App.Vector(inward)
        inward.normalize()
        if min((p - v).dot(inward) for p in pts) < far - 1e-4:
            return False
    return True


def _follow_beside(obj):
    """The hem beside this one was changed since: this one still stops a thickness short of it. Gives the ends to check
    when it stops short for the first time: which gap belongs to which end is not known yet."""
    added = [float(c) for c in getattr(obj, END_CLEAR, []) or []]
    looked = len(added) > 3             # hems of older files that ran through each other stay as they were saved
    added += [0.0] * (4 - len(added))
    t = smedgegeom.thickness(obj) or 1.0
    if not looked and max(added[:2]) < t + 1e-6 or len(obj.baseObject[1]) != 1:
        return []
    try:
        edge = obj.baseObject[0].Shape.getElement(obj.baseObject[1][0])
        far = _hem_beside(obj, edge)
    except Exception as _fw_err:
        _fw_log("smhem.py:beside", _fw_err)
        return []
    if added[2]:
        far.reverse()
    now = [f + t if f and (c > t + 1e-6 or looked and not c) else c for f, c in zip(far, added)]
    if max(abs(n - c) for n, c in zip(now, added)) < 1e-7:
        return []
    _set_clear(obj, added, now + added[2:])
    if max(added[:2]):
        return []
    a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
    return [(q, inward, c) for q, inward, c in ((a, b - a, now[0]), (b, a - b, now[1])) if c]


def _set_clear(obj, old, new):
    obj.gap1, obj.gap2 = obj.gap1.Value - old[0] + new[0], obj.gap2.Value - old[1] + new[1]
    setattr(obj, END_CLEAR, new)


def _done(obj):
    obj.Document.recompute()
    return True


def _engine():
    import SheetMetalHem
    return SheetMetalHem


def is_hem(obj):
    proxy = getattr(obj, "Proxy", None)
    return proxy is not None and type(proxy).__name__ == "SMHem"


def make(base, edges, build=True):
    """A new Hem. The page builds it itself, with its own settings."""
    doc = base.Document
    engine = _engine()
    body = next((p for p in base.InList if p.TypeId == "PartDesign::Body"), None) or _active_body(doc)
    doc.openTransaction(TITLE)
    try:
        obj = doc.addObject("PartDesign::FeaturePython", "Hem")
        engine.SMHem(obj, base, list(edges))
        if App.GuiUp:
            engine.SMViewProviderFlat(obj.ViewObject)
        if body is not None:
            body.addObject(obj)
        root = _root(base)
        smrelief.put(obj, smrelief.default(root), float(obj.radius), smedgegeom.thickness(obj))
        set_kind(obj, "Flat")
        smedgegeom.mark_clears(obj)
        obj.BendType = "Material Inside"
        obj.Label = naming.next_label(doc, LABEL)
        try:
            base.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("smhem.py:132", _fw_err)
        if build:
            doc.recompute()
            clear_ends(obj)
        return obj
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise


class Panel(EdgePicks):
    """The Hem PropertyManager. obj is None until the first edge is picked."""

    make = staticmethod(make)
    HINT = "Please select the edges to put a hem on."

    def __init__(self, obj, new, base=None):
        self.obj = obj
        self.new = new
        self.base = obj.baseObject[0] if obj is not None else base
        self.busy = True
        root = _root(self.base) if self.base is not None else None

        edges = _box("Edges")
        f = edges.layout()
        self.edges = edge_list(self)
        self.invert = QtWidgets.QCheckBox("Reverse Direction")
        from . import pmvalues
        self.invert.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
        self.invert.setObjectName("SWSMHemReverse")
        self.invert.setChecked(bool(obj.invert) if obj else False)
        f.addRow(self.edges)
        self.width_button = QtWidgets.QPushButton("Edit Hem Width")
        self.width_button.setObjectName("SWSMEditHemWidth")
        self.width_button.setToolTip("Set how much of the edge the hem covers, in a sketch on the edge (one edge)")
        self.width_button.clicked.connect(self.edit_width)
        f.addRow(self.width_button)
        f.addRow(self.invert)
        self.positions = QtWidgets.QButtonGroup(edges)
        current = obj.BendType if obj else "Material Inside"
        current = "Thickness Outside" if current == CLOSED_OUTSIDE else current
        from . import pmpics
        prow = QtWidgets.QHBoxLayout()      # pkg439: picture buttons, as Edge Flange's Flange Position (SolidWorks)
        for i, (text, value) in enumerate(POSITIONS):
            b = pmpics.button("SWSMHemPosition" + text.replace(" ", ""), "flange_position", text)
            b.setChecked(value == current)
            self.positions.addButton(b, i)
            prow.addWidget(b)
        prow.addStretch(1)
        f.addRow(prow)
        if self.positions.checkedButton() is None:
            self.positions.button(0).setChecked(True)

        size = _box("Type and Size")
        f = size.layout()
        self.types = QtWidgets.QButtonGroup(size)
        current = kind_of(obj) if obj else "Open"      # a new hem starts as Open, as in SolidWorks 2024
        row = QtWidgets.QGridLayout()      # two by two, as the Fillet types (the panel is narrow)
        for i, (text, value, _uses) in enumerate(TYPES):
            b = QtWidgets.QToolButton()
            b.setObjectName("SWSMHemType" + text.replace(" ", ""))
            b.setToolTip(text)
            b.setIcon(_type_icon(value))       # SolidWorks shows the four types as pictures
            b.setIconSize(QtCore.QSize(28, 28))
            b.setToolButtonStyle(QtCore.Qt.ToolButtonIconOnly)
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setChecked(value == current)
            b.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
            self.types.addButton(b, i)
            row.addWidget(b, i // 2, i % 2)
        if self.types.checkedButton() is None:
            self.types.button(0).setChecked(True)
        f.addRow(row)
        # a Tear Drop's length comes from its angle and radius, and the page doesn't show it
        self.length = _spin("SWSMHemLength", obj.width.Value if obj and obj.HemType != "Teardrop" else 10.0, 0.01, 10000.0)
        self.length.setToolTip("Length")
        self.gap = _spin("SWSMHemGap", obj.opening.Value if obj and not getattr(obj, "SWClosedHem", False) else 1.0, 0.0, 1000.0)
        self.gap.setToolTip("Gap distance")
        self.angle = _spin("SWSMHemAngle", angle_of(obj) if obj else 225.0, 1.0, 359.0, suffix=" deg")
        self.angle.setToolTip("Angle")
        radius = obj.radius.Value if obj else (root.Radius.Value if root is not None and hasattr(root, "Radius") else 1.0)
        self.radius = _spin("SWSMHemRadius", radius, 0.0, 10000.0)
        self.radius.setToolTip("Radius")
        self.rows = {}
        for key, label, w in (("length", "Length", self.length), ("gap", "Gap", self.gap),
                              ("angle", "Angle", self.angle), ("radius", "Radius", self.radius)):
            text = QtWidgets.QLabel(label)
            f.addRow(text, w)
            self.rows[key] = (text, w)

        miter = _box("Miter Gap")
        self.miter = _spin("SWSMHemMiterGap", obj.minGap.Value if obj else 0.2, 0.0, 1000.0)
        self.miter.setToolTip("Gap where hems meet")
        miter.layout().addRow(self.miter)

        allowance = _box("Custom Bend Allowance")
        f = allowance.layout()
        self.custom_k = QtWidgets.QCheckBox("Custom Bend Allowance")
        self.custom_k.setObjectName("SWSMCustomAllowance")
        self.allowance = QtWidgets.QComboBox()
        self.allowance.setObjectName("SWSMAllowance")
        self.allowance.addItems(ALLOWANCES)
        self.root_k = getattr(root, "SWKFactor", 0.5) if root is not None else 0.5
        k = None
        if obj is not None:
            try:
                k = float(obj.kfactor)
            except Exception:
                k = None
        self.custom_k.setChecked(k is not None and k >= 0 and abs(k - self.root_k) > 1e-9)
        self.kfactor = _spin("SWSMKFactor", k if k is not None and k >= 0 else self.root_k, 0.0, 1.0,
                             suffix="", step=0.05)
        f.addRow(self.custom_k)
        f.addRow(self.allowance)
        f.addRow("K", self.kfactor)
        self.custom = smallowance.CustomAllowance(self.allowance, self.kfactor, f, obj, self._changed)
        self.custom_k.setChecked(self.custom.was_on(self.custom_k.isChecked()))

        relief = _box("Custom Relief Type")
        f = relief.layout()
        self.custom_relief = QtWidgets.QCheckBox("Custom Relief Type")
        self.custom_relief.setObjectName("SWSMCustomRelief")
        smrelief.show_custom(self, obj, root)
        self.relief = QtWidgets.QComboBox()
        self.relief.setObjectName("SWSMRelief")
        self.relief.addItems(RELIEFS)
        torn = obj is not None and smtear.is_torn(obj.reliefw.Value, obj.UseReliefFactor)
        self.relief.setCurrentText("Tear" if torn else
                                   "Obround" if obj is not None and obj.reliefType == "Round" else "Rectangular")
        self.ratio_on = QtWidgets.QCheckBox("Use relief ratio")
        self.ratio_on.setObjectName("SWSMReliefRatioOn")
        self.ratio_on.setChecked(bool(obj.UseReliefFactor) if obj else True)
        self.ratio = _spin("SWSMReliefRatio", obj.ReliefFactor if obj else 0.5, 0.05, 2.0, suffix="", step=0.05)
        f.addRow(self.custom_relief)
        f.addRow(self.relief)
        self.tear = smtear.TearRows(self.relief, f, obj, self._changed)
        f.addRow(self.ratio_on)
        f.addRow("Ratio", self.ratio)
        self.relief_w = _spin("SWSMReliefWidth", obj.reliefw.Value if obj else 1.0, 0.0, 1000.0)
        self.relief_w.setToolTip("Relief width")
        self.relief_d = _spin("SWSMReliefDepth", obj.reliefd.Value if obj else 1.0, 0.0, 1000.0)
        self.relief_d.setToolTip("Relief depth")
        f.addRow("Width", self.relief_w)
        f.addRow("Depth", self.relief_d)

        self.error = error_label()
        edges.layout().addRow(self.error)
        edges.setProperty("swstyle_pm_title", TITLE)
        edges.setProperty("swstyle_pm_icon", "SheetMetal_AddHem")
        self.form = [edges, size, miter, allowance, relief]
        if obj is not None:
            for sub in obj.baseObject[1]:
                self.edges.addItem(sub)
        smlive.live(self)          # before _changed: using a box turns its option on first
        for w in (self.length, self.gap, self.angle, self.radius, self.miter, self.kfactor, self.ratio,
                  self.relief_w, self.relief_d):
            w.valueChanged.connect(self._changed)
        for w in (self.invert, self.custom_k, self.custom_relief, self.ratio_on):
            w.toggled.connect(self._changed)
        self.positions.buttonClicked.connect(self._changed)
        self.types.buttonClicked.connect(self._changed)
        self.relief.currentIndexChanged.connect(self._changed)
        self._show()
        self.busy = False
        self.opened_as = smedgegeom.settings(obj)
        if obj is not None and obj.HemType in ("Teardrop", "Rolled") and not getattr(obj, BY_ANGLE, False):
            # an older hem that did not follow its angle: the angle it has, shown and stored, is no change
            self.opened_as.update(RollAngle=round(self.angle.value(), 6), opened=obj.HemType == "Rolled")
        if obj is None:
            self._report()      # the hint: which edge to pick
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)

    def _type(self):
        return TYPES[max(0, self.types.checkedId())]

    def _show(self):
        self.width_button.setVisible(self.obj is not None and self.edges.count() == 1)
        uses = self._type()[2]
        for key, (text, w) in self.rows.items():
            text.setVisible(key in uses)
            w.setVisible(key in uses)
        smlive.show(self)                  # nothing greyed: rows that don't apply hidden, the rest live

    def _changed(self, *args):
        if self.busy:
            return
        self._show()
        obj = self.obj
        if obj is None:
            return
        text, kind, _uses = self._type()
        if kind != "Teardrop":          # (the angle gives its length, see BY_ANGLE)
            obj.width = self.length.value()
        set_kind(obj, kind, self.gap.value())
        obj.RollAngle = self.angle.value()
        obj.radius = self.radius.value()
        obj.invert = self.invert.isChecked()
        position = POSITIONS[max(0, self.positions.checkedId())][1]
        obj.BendType = CLOSED_OUTSIDE if kind == "Flat" and position == "Thickness Outside" else position
        obj.minGap = self.miter.value()
        try:
            radius, angle = bend_of(obj)
            obj.kfactor = smallowance.k_for(self, obj, angle, radius) if self.custom_k.isChecked() else self.root_k
            self.custom.save(obj, self.custom_k.isChecked())
        except Exception as _fw_err:
            _fw_log("smhem.py:322", _fw_err)
        smrelief.apply(self, obj, _root(self.base), smedgegeom.thickness(obj))
        changed = smedgegeom.page_changed(self, obj)
        if changed:
            smedgegeom.mark_clears(obj)
        smbuild.rebuild(self, obj)
        if changed:
            clear_ends(obj)
        self._report()
        smallowance.report(self)


    def edit_width(self):
        """Edit Hem Width (SolidWorks): a sketch on the edge holding one line; the hem covers only that
        stretch of the edge. OK, then the sketch opens."""
        obj = self.obj
        if obj is None or self.edges.count() != 1:
            return
        sk = width_sketch(obj, create=True)
        if sk is None:
            self.pick_error = "The hem width needs a straight edge on a flat face."
            self._report()
            return
        if not self.accept():
            return
        try:
            sk.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("smhem.py:349", _fw_err)
        Gui.ActiveDocument.setEdit(sk.Name)


# ---------------------------------------------------------------- Edit Hem Width
def _edge_frame(obj):
    """(placement, length): x along the hem's edge from its start, z out of the face the edge bounds."""
    base, subs = obj.baseObject[0], list(obj.baseObject[1])
    if len(subs) != 1:
        return None
    shape = base.Shape
    edge = shape.getElement(subs[0])
    if edge.Curve.TypeId != "Part::GeomLine":
        return None
    a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
    x = b - a
    if x.Length < 1e-9:
        return None
    x.normalize()
    faces = [f for f in shape.ancestorsOfType(edge, Part.Face) if f.Surface.TypeId == "Part::GeomPlane"]
    if not faces:
        return None
    face = max(faces, key=lambda f: f.Area)
    z = face.normalAt(*face.Surface.parameter(face.CenterOfMass))
    y = z.cross(x)
    rot = App.Rotation(x, y, z, "ZXY")
    return App.Placement(a, rot), (b - a).Length


def width_sketch(obj, create=False):
    sk = getattr(obj, "SWHemWidth", None)
    if sk is not None or not create:
        return sk
    framed = _edge_frame(obj)
    if framed is None:
        return None
    pl, length = framed
    import Sketcher
    doc = obj.Document
    if "SWHemWidth" not in obj.PropertiesList:
        obj.addProperty("App::PropertyLink", "SWHemWidth", "FreeCAD", "Edit Hem Width sketch: the stretch of the edge the hem covers")
    sk = doc.addObject("Sketcher::SketchObject", "Sketch")
    body = next((p for p in obj.InList if p.TypeId == "PartDesign::Body"), None)
    if body is not None:
        body.insertObject(sk, obj, False)
    sk.MapMode = "Deactivated"
    sk.Placement = pl
    sk.addGeometry(Part.LineSegment(App.Vector(0, 0, 0), App.Vector(length, 0, 0)))
    sk.addConstraint(Sketcher.Constraint("Horizontal", 0))
    sk.addConstraint(Sketcher.Constraint("PointOnObject", 0, 1, -1))
    sk.Label = naming.next_label(doc, "Sketch")
    try:
        sk.ViewObject.Visibility = False
    except Exception as _fw_err:
        _fw_log("smhem.py:403", _fw_err)
    obj.SWHemWidth = sk
    doc.recompute()
    return sk


def _stretch(obj):
    """(where the Edit Hem Width line starts on the edge, how far before the edge's end it stops), or None when the hem
    has the whole edge."""
    sk = getattr(obj, "SWHemWidth", None)
    framed = _edge_frame(obj) if sk is not None else None
    if framed is None:
        return None
    pl, length = framed
    inv = pl.inverse()
    xs = [inv.multVec(v.Point).x for e in sk.Shape.Edges for v in e.Vertexes]
    if not xs:
        return None
    x0, x1 = max(min(xs), 0.0), min(max(xs), length)
    if x1 - x0 < 1e-6 or (x0 <= 1e-6 and x1 >= length - 1e-6):
        return None
    return x0, length - x1


def build_width(obj, build):
    """Builds the hem on the stretch of the edge its Edit Hem Width line covers, with the bend relief beside it. Cut
    down from the whole hem, it stood on the uncut sheet and the part did not unfold."""
    ends = _stretch(obj)
    if ends is None:
        return build()
    kept = obj.gap1.Value, obj.gap2.Value
    clear = [float(c) for c in getattr(obj, END_CLEAR, []) or []] + [0.0, 0.0, 0.0]
    clear = clear[1::-1] if clear[2] else clear[:2]
    pl, length = _edge_frame(obj)
    inv = pl.inverse()
    want = [max(e, c) for e, c in zip(ends, clear)]
    try:
        for g1, g2 in (want, want[::-1]):           # the engine's own start can be the edge's other end
            obj.gap1, obj.gap2 = g1, g2
            build()
            xs = [inv.multVec(v.Point).x for v in obj.Shape.cut(obj.baseObject[0].Shape).Vertexes]
            if xs and abs(min(xs) - want[0]) < 1e-4 and abs(max(xs) - (length - want[1])) < 1e-4:
                break
    finally:
        obj.gap1, obj.gap2 = kept


def start():
    _start(Panel)


class Command:
    def GetResources(self):
        try:
            import SheetMetalTools, os
            pixmap = os.path.join(SheetMetalTools.icons_path, "SheetMetal_AddHem.svg")
        except Exception:
            pixmap = ""
        return {"Pixmap": pixmap, "MenuText": "Hem", "ToolTip": "Folds an edge back on itself."}

    def IsActive(self):
        if App.ActiveDocument is None or smflatten.blocked():
            return False
        try:
            return not Gui.Control.activeDialog()
        except Exception:
            return True

    def Activated(self):
        start()


_patched = {}


def _patch_execute():
    cls = _engine().SMHem
    if "execute" in _patched:
        return
    _patched["execute"] = cls.execute

    def execute(self, fp, original=_patched["execute"]):
        with smedgegeom.sheet_sides(fp):
            build(self, fp, original)

    def build(self, fp, original):
        if fp.HemType == "Teardrop" and getattr(fp, BY_ANGLE, False):
            long = teardrop_length(smedgegeom.thickness(fp) or 1.0, fp.radius.Value, fp.RollAngle.Value)
            if abs(fp.width.Value - long) > 1e-9:
                fp.width = long
        if fp.HemType == "Rolled" and fp.opened:
            most = _engine().generateRolledHem(smedgegeom.thickness(fp) or 1.0, fp.radius.Value)[1]
            if fp.RollAngle.Value > most + 1e-9:
                raise ValueError("The angle of this rolled hem can be at most %.1f degrees: its end is on the sheet then."
                                 % (math.floor(most * 10) / 10))
        ends = _follow_beside(fp)
        build_width(fp, lambda: original(self, fp))
        if ends and not _short_of(fp, ends):        # the engine's Left/Right the other way round on this edge
            now = [float(c) for c in getattr(fp, END_CLEAR)]
            turned = [now[1], now[0], 1.0, 1.0]
            _set_clear(fp, now, turned)
            build_width(fp, lambda: original(self, fp))
            if not _short_of(fp, ends):
                _set_clear(fp, turned, now)
                build_width(fp, lambda: original(self, fp))
    cls.execute = execute


def register():
    _patch_execute()
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())
    view = _engine().SMViewProviderTree
    if "setEdit" not in _patched:
        _patched["setEdit"] = view.setEdit

        def setEdit(self, vobj, mode=0, original=_patched["setEdit"]):
            obj = vobj.Object
            if mode != 0 or not is_hem(obj) or not paths.params().GetBool("Enabled", True):
                return original(self, vobj, mode)
            obj.Document.openTransaction("Edit " + TITLE)
            try:
                Gui.Control.showDialog(Panel(obj, False))
            except BaseException:
                try:
                    obj.Document.abortTransaction()
                except Exception:
                    pass
                raise
            return True
        view.setEdit = setEdit
