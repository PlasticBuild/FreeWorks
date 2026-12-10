# SPDX-License-Identifier: LGPL-2.1-or-later
"""modifyeq-050: the Modify box's "=" list and arrow menu offer File Properties, Measure... and the part's
dimensions, as SolidWorks' do.

SolidWorks: typing "=" in the Modify box drops down Global Variables, Functions, File Properties and
Measure...; File Properties puts in a link to a mass property ($PRP:"SW-Mass"...), Measure... puts in a
measured value, and a dimension is put in by clicking it in the graphics area ("D1@Sketch1"). The arrow at
the value offers the same lists. FreeWorks' Equations dialog had all of them; its Modify box offered only
Global Variables and Functions, so an equation on a sketch dimension could not name a mass property, a
measurement or another dimension without opening the Equations dialog.

With this on, the Modify box's "=" list and its arrow menu add:
- Dimensions: the part's dimensions ("D1@Sketch1", "Width@Sketch2", "D1@Boss-Extrude1"...), but not the one
  being modified (it cannot be equal to itself). The Modify box waits for its answer, so the graphics area
  cannot be clicked while it is open: the list stands in for the click.
- File Properties: $PRP:"SW-Mass", "SW-Density", "SW-Volume", "SW-SurfaceArea", "SW-CenterofMassX/Y/Z"
  (the part's mass properties, live, in the part's units).
- Measure...: the distance between the two entities that were picked when the box opened (an edge alone:
  its length, a circle's diameter; on an angle dimension, two lines: the angle between them), in the
  part's unit, as SolidWorks' Measure puts in a number. In a sketch the picks stay picked while a dimension
  is double-clicked, so: pick the two entities, then double-click the dimension. With nothing usable picked
  it says so beside the value and puts nothing in.
Typing after "=" narrows the list as before ("$P" or "PRP" to the File Properties).

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/ModifyBoxEquationMore (bool; the next
Modify box).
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

PARAM = "ModifyBoxEquationMore"
MEASURE = "Measure..."
MEASURE_KEY = "\x00measure"         # the row's insert: worked out when picked
PICKED = "_fw_modifyeq_picked"      # the box's attribute: the shapes picked when it opened
NOTHING = "Pick two entities (or an edge), then double-click the dimension and use Measure..."


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _equations():
    from . import equations
    return equations


# ---------------------------------------------------------------- what is offered
def _own(box, obj, path):
    """True for the dimension the box is modifying."""
    if obj is not box.sketch:
        return False
    p = path.lstrip(".")
    name = getattr(box.constraint, "Name", "") or ""
    return p == "Constraints[%d]" % box.index or bool(name and p == "Constraints." + name)


def dimension_names(box):
    try:
        dims = _equations().dimensions(box.sketch.Document)
    except Exception as _fw_err:
        _fw_log("modifyeq.py:dims", _fw_err)
        return []
    return [n for n, o, p, _v in dims if not _own(box, o, p)]


def file_properties():
    try:
        return list(_equations().FILE_PROPERTIES)
    except Exception:
        return []


def rows(box, out):
    """EquationList.rows: [(shown, insert)], a None insert being a group heading; the switch adds its groups."""
    if not enabled():
        return out
    out = list(out)
    dims = dimension_names(box)
    if dims:
        out.append(("Dimensions", None))
        out += [('"%s"' % n, '"%s"' % n) for n in dims]
    props = file_properties()
    if props:
        out.append(("File Properties", None))
        out += [('$PRP:"%s"' % n, '$PRP:"%s"' % n) for n in props]
    out.append(("Measure", None))
    out.append((MEASURE, MEASURE_KEY))
    return out


def matches(shown, key):
    """The list's filter: the word being typed starts the row (quotes and the $ of $PRP aside)."""
    s = shown.lstrip('"').lower()
    return s.startswith(key) or s.lstrip("$").startswith(key)


# ---------------------------------------------------------------- Measure...
def snapshot(box):
    """BOX_HOOKS: keep what is picked as the box opens (its graphics area is blocked while it is open)."""
    if not enabled():
        return
    try:
        setattr(box, PICKED, picked_shapes())
    except Exception as _fw_err:
        _fw_log("modifyeq.py:snapshot", _fw_err)


def _sketch_shape(sk, sub):
    """A sketch's Edge<n> / Vertex<n> (as Sketcher names them in edit: the n-th geometry, the n-th point)."""
    import Part
    if sub.startswith("Edge"):
        return sk.Geometry[int(sub[4:]) - 1].toShape()
    if sub.startswith("Vertex"):
        geo, pos = sk.getGeoVertexIndex(int(sub[6:]) - 1)
        return Part.Vertex(sk.getPoint(geo, pos))
    return None


def picked_shapes():
    import FreeCADGui as Gui
    out = []
    for sel in Gui.Selection.getSelectionEx():
        obj = sel.Object
        names = list(sel.SubElementNames or ())
        if not names:
            continue                       # a whole object is not a measurable entity
        is_sketch = obj.isDerivedFrom("Sketcher::SketchObject")
        subs = list(sel.SubObjects or ())
        for i, name in enumerate(names):
            shp = None
            try:
                if is_sketch:
                    shp = _sketch_shape(obj, name)
                elif name.startswith(("Edge", "Vertex", "Face")) and i < len(subs):
                    shp = subs[i]
            except Exception as _fw_err:
                _fw_log("modifyeq.py:pick", _fw_err)
            if shp is not None:
                out.append(shp)
    return out


def _line_dir(e):
    if type(e.Curve).__name__ not in ("Line", "LineSegment"):
        return None
    d = e.Vertexes[-1].Point - e.Vertexes[0].Point
    return d if d.Length > 1e-12 else None


def measure(shapes, angle=False, k=1.0):
    """The measured number in the part's unit (k mm), or None: two entities -> their distance (on an angle
    dimension two lines -> the angle between them, in degrees), one edge -> its length (a circle's diameter)."""
    shapes = [s for s in shapes if s is not None]
    if angle and len(shapes) >= 2:
        a, b = _line_dir(shapes[0]) if shapes[0].ShapeType == "Edge" else None, \
            _line_dir(shapes[1]) if shapes[1].ShapeType == "Edge" else None
        if a is not None and b is not None:
            c = max(-1.0, min(1.0, a.dot(b) / (a.Length * b.Length)))
            return round(math.degrees(math.acos(c)), 6)
        return None
    if angle:
        return None
    if len(shapes) >= 2:
        return round(shapes[0].distToShape(shapes[1])[0] / k, 6)
    if len(shapes) == 1 and shapes[0].ShapeType == "Edge":
        e = shapes[0]
        if type(e.Curve).__name__ == "Circle" and e.isClosed():
            return round(2 * e.Curve.Radius / k, 6)
        return round(e.Length / k, 6)
    return None


def measured_text(box):
    """Measure...: the number to put in, or None (then a tip says what to pick)."""
    try:
        k = _equations()._doc_length(box.sketch.Document)[1]
    except Exception:
        k = 1.0
    try:
        got = measure(getattr(box, PICKED, None) or [], bool(getattr(box, "angle", False)), k)
    except Exception as _fw_err:
        _fw_log("modifyeq.py:measure", _fw_err)
        got = None
    return None if got is None else "%g" % got


def _tip(box):
    try:
        from PySide import QtWidgets
        edit = box.line_edit()
        QtWidgets.QToolTip.showText(edit.mapToGlobal(edit.rect().bottomLeft()), NOTHING, edit)
    except Exception as _fw_err:
        _fw_log("modifyeq.py:tip", _fw_err)


def place(box, text, at, insert):
    """EquationList.pick: (where the insert starts, the text to put in), or None to put nothing in."""
    if insert == MEASURE_KEY:
        got = measured_text(box)
        if got is None:
            _tip(box)
            return None
        return at, got
    if insert.startswith("$") and at > 0 and text[at - 1] == "$":
        return at - 1, insert           # "$PR" typed: the row replaces the $ too
    return at, insert


# ---------------------------------------------------------------- the arrow's menu
def add_menus(box, menu):
    """ModifyBox.value_menu, after Functions: Dimensions, File Properties and Measure... (switch on)."""
    if not enabled():
        return
    from PySide import QtWidgets
    try:
        dims = dimension_names(box)
        if dims:
            dm = QtWidgets.QMenu("Dimensions", menu)
            menu.addMenu(dm)
            box._submenus.append(dm)
            for n in dims:
                dm.addAction(n, lambda t='"%s"' % n: box.insert_text(t))
        fp = QtWidgets.QMenu("File Properties", menu)
        menu.addMenu(fp)
        box._submenus.append(fp)
        for n in file_properties():
            fp.addAction(n, lambda t='$PRP:"%s"' % n: box.insert_text(t))
        menu.addAction(MEASURE, lambda: measure_into(box))
    except Exception as _fw_err:
        _fw_log("modifyeq.py:menu", _fw_err)


def measure_into(box):
    got = measured_text(box)
    if got is None:
        _tip(box)
        return
    box.insert_text(got)
