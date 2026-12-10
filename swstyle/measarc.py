# SPDX-License-Identifier: LGPL-2.1-or-later
"""measarc-050: Measure's Arc/Circle Measurements gets Custom Distance: a condition for each arc, as SolidWorks.

SolidWorks measures a distance between arcs or circles from their centres, their near sides (minimum) or
their far sides (maximum), and a dimension between arcs sets that "Arc Condition" for each arc on its own:
"a value for First arc condition and a value for Second arc condition", each Center, Min or Max (SolidWorks
Help, "Changing the Way the Distance is Measured"); its Measure tool offers the same per-arc choice as
Custom Distance in its Arc/Circle Measurements list (SolidWorks 2013 What's New, "Measuring the Distance
Between Two Circles"). FreeWorks' Measure had Center to Center, Minimum Distance and Maximum Distance for
both arcs together: no centre of one arc to the far side of another, for example.

With this on, the Measure window's Arc/Circle Measurements list ends with Custom Distance. Picking it shows
a row under the toolbar: First arc condition and Second arc condition, each Center, Min or Max. Between
two picks the distance then runs along the line between the arcs' centres (a cylinder face: its axis):
- Center: from the centre (the axis);
- Min: from the side facing the other item (the centre less the radius);
- Max: from the far side (the centre plus the radius).
An item that is not an arc, circle or cylinder is measured as it is (its nearest point). With no arc
among the picks, Custom Distance measures as Minimum Distance. The result reads "Custom Distance" and
its callout "Custom Dist". The conditions are kept (Mod/FreeWorks/Measure ArcFirst, ArcSecond), and a
Measurement sensor made with Custom Distance keeps them (its arc mode "Custom Distance:Center,Max").

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/MeasureCustomArc (bool; the next time
Measure opens).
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


import FreeCAD as App

PARAM = "MeasureCustomArc"
CUSTOM = "Custom Distance"
CONDITIONS = ("Center", "Min", "Max")
TOL = 1e-9


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def encode(first, second):
    return "%s:%s,%s" % (CUSTOM, first, second)


def parse(arc_mode):
    """(first, second) conditions for a Custom Distance arc mode, else None."""
    text = str(arc_mode or "")
    if not text.startswith(CUSTOM):
        return None
    first, second = "Center", "Center"
    if ":" in text:
        parts = text.split(":", 1)[1].split(",")
        if len(parts) == 2:
            first, second = parts[0].strip(), parts[1].strip()
    if first not in CONDITIONS:
        first = "Center"
    if second not in CONDITIONS:
        second = "Center"
    return first, second


# ---------------------------------------------------------------- the distance
def _core(shape):
    """(the item's centre: a Part shape, its radius) for an arc, circle or cylinder face; (shape, None) else."""
    import Part
    try:
        if shape.ShapeType == "Edge" and type(shape.Curve).__name__ == "Circle":
            c = shape.Curve
            return Part.Vertex(c.Center), float(c.Radius)
        if shape.ShapeType == "Face" and type(shape.Surface).__name__ == "Cylinder":
            s = shape.Surface
            n = App.Vector(s.Axis).normalize()
            reach = max(shape.BoundBox.DiagonalLength, 1.0) * 1000.0
            c = App.Vector(s.Center)
            return Part.LineSegment(c - n * reach, c + n * reach).toShape(), float(s.Radius)
    except Exception as _fw_err:
        _fw_log("measarc.py:core", _fw_err)
    return shape, None


def _offset(condition, toward):
    """How far along the centre line (toward the other item) the condition moves the end: Min +1, Max -1."""
    return {"Min": 1.0, "Max": -1.0}.get(condition, 0.0) * toward


def custom_pair(a, b, arc_mode):
    """measure_shapes: (p, q, name) for Custom Distance, or None (not Custom, or the plain path applies)."""
    conds = parse(arc_mode)
    if conds is None:
        return None
    ca, ra = _core(a)
    cb, rb = _core(b)
    if ra is None and rb is None:
        return None                 # no arc: the plain minimum distance
    _d, pairs, _i = ca.distToShape(cb)
    p, q = pairs[0]
    d = q - p
    if d.Length <= TOL:
        return None                 # concentric: no centre line to measure along
    u = App.Vector(d).normalize()
    if ra is not None:
        p = p + u * (ra * _offset(conds[0], 1.0))
    if rb is not None:
        q = q - u * (rb * _offset(conds[1], 1.0))
    return p, q, CUSTOM


# ---------------------------------------------------------------- the Measure window
def install(win, menu, layout):
    """MeasureWindow.__init__: Custom Distance at the end of the Arc/Circle list and its two conditions."""
    if not enabled():
        return
    from PySide import QtWidgets
    p = win.params()
    act = menu.addAction(CUSTOM)
    act.setCheckable(True)
    win.arc_actions.addAction(act)
    if p.GetString("ArcMode", "").startswith(CUSTOM):
        act.setChecked(True)
    row = QtWidgets.QWidget(win)
    row.setObjectName("SWMeasureArcConditions")
    h = QtWidgets.QHBoxLayout(row)
    h.setContentsMargins(0, 0, 0, 0)
    win._fw_arc = {}
    for key, label, default in (("ArcFirst", "First arc condition:", "Center"),
                                ("ArcSecond", "Second arc condition:", "Center")):
        box = QtWidgets.QComboBox(row)
        box.setObjectName("SWMeasure" + key)
        box.addItems(list(CONDITIONS))
        value = p.GetString(key, default)
        box.setCurrentText(value if value in CONDITIONS else default)
        box.currentTextChanged.connect(lambda text, k=key: (win.params().SetString(k, text), win.refresh()))
        h.addWidget(QtWidgets.QLabel(label, row))
        h.addWidget(box)
        win._fw_arc[key] = box
    h.addStretch(1)
    layout.addWidget(row)
    win._fw_arc_row = row
    row.setVisible(act.isChecked())
    win.arc_actions.triggered.connect(lambda a: row.setVisible(a.text() == CUSTOM))


def mode_of(win, text):
    """MeasureWindow.arc_mode: Custom Distance carries its two conditions."""
    if text != CUSTOM:
        return text
    boxes = getattr(win, "_fw_arc", None) or {}
    first = boxes["ArcFirst"].currentText() if "ArcFirst" in boxes else "Center"
    second = boxes["ArcSecond"].currentText() if "ArcSecond" in boxes else "Center"
    return encode(first, second)
