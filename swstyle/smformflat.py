# SPDX-License-Identifier: LGPL-2.1-or-later
"""Forming tools in the flat pattern: the punches as they stand on the part, their profiles and center marks.

What is shown comes from Document Properties > Sheet Metal ("Show form tool punches when flattened", profiles,
centers), or from the Form Tool Feature itself with Override document settings on its page. The flat pattern is
worked out without the forms (smformingtool.without_forms), then each form is moved along with its wall. The DXF
keeps its own Forming tools layer (smdxf).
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
import Part

from . import smcopies

GROUP = "Forming Tool"
PAGE = "Sheet Metal"
# what -> (the row in Document Properties > Sheet Metal, what a new document has)
ROWS = {"Punch": ("Show form tool punches when flattened", True),
        "Profile": ("Show form tool profiles when flattened", False),
        "Center": ("Show form tool centers when flattened", False)}
V = App.Vector


def ensure(obj):
    """The feature's own flat pattern settings (also on a feature from an older file)."""
    if "OverrideFlat" in obj.PropertiesList:
        return
    obj.addProperty("App::PropertyBool", "OverrideFlat", GROUP, "Override document settings: flat pattern visibility")
    for what, text in (("Punch", "punch"), ("Profile", "profile"), ("Center", "center")):
        obj.addProperty("App::PropertyBool", "Show" + what, GROUP, "Show the forming tool's %s in the flat pattern" % text)
        setattr(obj, "Show" + what, _document(obj.Document, what))


def _document(doc, what):
    row, default = ROWS[what]
    try:
        from . import optionspages
        return bool(optionspages.doc_value(doc, PAGE, row, default))
    except Exception as _fw_err:
        _fw_log("smformflat.py:document", _fw_err)
        return default


def shows(obj, what):
    """Whether the flat pattern shows the form's Punch, Profile or Center."""
    if getattr(obj, "OverrideFlat", False):
        return bool(getattr(obj, "Show" + what))
    return _document(obj.Document, what)


def forms(body):
    from .smformingtool import is_form_feature
    return [o for o in body.Group if is_form_feature(o) and o.BaseFeature is not None and o.Positions
            and "Invalid" not in o.State and not o.Shape.isNull()]


def key(body):
    """What the flat pattern shows of the part's forming tools and gussets, to see a change of the document settings."""
    from . import smgusset
    return tuple((o.Name,) + tuple(shows(o, what) for what in ROWS) for o in forms(body)) + tuple(
        (o.Name, smgusset.shows(o, "Profile"), smgusset.shows(o, "Center")) for o in body.Group if smgusset.is_gusset(o))


def _wall_at(walls, point, normal, thickness):
    """The wall the form stands on: the flat one level with point, on either side of the sheet."""
    best = None
    for w in walls:
        n = w.face.normalAt(0, 0)
        deep = (w.face.CenterOfMass - point).dot(n)
        if abs(abs(n.dot(normal)) - 1) > 1e-6 or not -1e-4 < deep < thickness + 1e-4:
            continue
        away = w.face.distToShape(Part.Vertex(point + n * deep))[0]
        if best is None or away < best[0]:
            best = (away, w)
    return best[1] if best else None


def _outline(obj, q, m):
    """The punch's outline on the face it is pressed into, and the two arms of its center mark."""
    from . import smformingtool as ft
    stop = ft._face_at(obj.ToolShape, obj.StopPoint, obj.StopNormal)
    n = stop.normalAt(0, 0)
    tool = ft.place(ft.punch(obj.ToolShape, stop), V(obj.InsertionPoint), n, q, m, float(obj.RotationAngle))
    wires = tool.slice(m, q.dot(m) - 1e-4)
    size = max([w.BoundBox.DiagonalLength for w in wires] or [4.0])
    arm = max(0.15 * size, 0.5)
    first = next((e.Curve.Direction for w in wires for e in w.Edges if e.Curve.TypeId == "Part::GeomLine"), None)
    x = first if first is not None else (m.cross(V(0, 1, 0)) if abs(m.y) < 0.9 else m.cross(V(1, 0, 0)))
    x = (x - m * x.dot(m)).normalize()
    y = m.cross(x)
    return [e for w in wires for e in w.Edges], [Part.makeLine(q - d * arm, q + d * arm) for d in (x, y)]


def _touched(body, form, *metal):
    """A feature after the form can have changed its metal: any but another form or stamp that stands clear of it."""
    from .smformingtool import pieces
    boxes, after = [m.BoundBox for m in metal if m.Volume > 1e-9], False
    for o in body.Group:
        if after and getattr(o, "BaseFeature", None) is not None:
            if type(getattr(o, "Proxy", None)).__name__ not in ("SWFormFeature", "SWStamp") or "Invalid" in o.State or any(
                    m.Volume > 1e-9 and m.BoundBox.intersect(b) for m in pieces(o) for b in boxes):
                return True
        after = after or o is form
        if o is body.Tip:
            break
    return False


def laid(body, sheet, index, thickness, k_of):
    """([(label, solids the punch adds, solids it takes away)] of the forms that show it, lines of the profiles and
    center marks), all lying where the flat pattern has them. sheet: the folded part without its forms; index: its fixed face, from 0."""
    from . import smunroll
    from .smformingtool import pieces, spots
    from .smnormalcut import baked
    wanted = [o for o in forms(body) if any(shows(o, what) for what in ROWS)]
    if not wanted:
        return [], []
    found = smunroll._lay(sheet, index, thickness, k_of)
    walls = [w for w in found[0].values() if isinstance(w, smunroll._Wall)] if found else []
    fixed = sheet.Faces[index]
    up, level = fixed.normalAt(0, 0), fixed.Vertexes[0].Point
    now = baked(body.Tip.Shape)
    punches, lines = [], []
    for o, at, by in smcopies.standing(body, lambda o: o in wanted):
        base = baked(o.BaseFeature.Shape)
        wall = _wall_at(walls, at.multVec(V(o.Positions[0])), smcopies.turned(V(o.FaceNormal), at), thickness)
        if wall is None:
            App.Console.PrintWarning("Flat-Pattern: %s is not shown, its wall is not found.\n" % o.Label)
            continue
        if shows(o, "Punch"):
            more, less = (smcopies.put(shape, at) for shape in pieces(o))
            if by is not o or _touched(body, o, more, less):       # as the part has it now: a later cut can go through a form
                more, less = more.common(now), less.cut(now)
            punches.append((o.Label, [smunroll._moved(s, wall.move) for s in more.Solids if s.Volume > 1e-9],
                            [smunroll._moved(s, wall.move) for s in less.Solids if s.Volume > 1e-9]))
        for _t, q, m in spots(o, base) if shows(o, "Profile") or shows(o, "Center") else ():
            profile, center = _outline(o, q, m)
            for e in (profile if shows(o, "Profile") else []) + (center if shows(o, "Center") else []):
                e = smunroll._moved(smcopies.put(e, at), wall.move)
                e.translate(up * (level - e.Vertexes[0].Point).dot(up))      # on the fixed face's side, where one looks
                lines.append(e)
    return punches, lines


def _with(flat, added, removed):
    """The flat pattern with these punches on it, or None when that gives no good solid."""
    from . import smflatdisplay
    try:
        out = flat.cut(removed) if removed else flat
        out = (out.fuse(added) if added else out).removeSplitter()
        out = out.Solids[0] if len(out.Solids) == 1 else out
        # a later hole can have taken some of what the punch takes away
        want = flat.Volume - sum(s.common(flat).Volume for s in removed) + sum(s.Volume for s in added)
        if len(out.Solids) == len(flat.Solids) and smflatdisplay.sound(out) and abs(out.Volume - want) < 1e-3 * want:
            return out
    except Exception as _fw_err:
        _fw_log("smformflat.py:put_in", _fw_err)
    return None


def put_in(flat, punches):
    """The flat pattern with the punches (label, solids added, solids taken away) on it. One that does not go in is
    left out."""
    if not punches:
        return flat
    out = _with(flat, [s for _n, a, _r in punches for s in a], [s for _n, _a, r in punches for s in r])
    if out is not None:
        return out
    for name, added, removed in punches:
        out = _with(flat, added, removed) if len(punches) > 1 else None
        if out is None:
            App.Console.PrintWarning("Flat-Pattern: the punch of %s is not shown.\n" % name)
        else:
            flat = out
    return flat


class Visibility:
    """The page's Flat Pattern Visibility group. Ticking what to show overrides the document settings."""

    def __init__(self, obj, changed):
        from PySide import QtWidgets
        from .smbaseflange import _box
        ensure(obj)
        self.obj, self.changed, self.busy = obj, changed, True
        self.box = _box("Flat Pattern Visibility")
        self.override = QtWidgets.QCheckBox("Override document settings")
        self.override.setObjectName("SWSMFormOverride")
        self.show = {}
        self.box.layout().addRow(self.override)
        for what in ROWS:
            b = self.show[what] = QtWidgets.QCheckBox("Show " + what.lower())
            b.setObjectName("SWSMFormShow" + what)
            self.box.layout().addRow(b)
            b.toggled.connect(self._ticked)
        self.override.setChecked(bool(obj.OverrideFlat))
        self.fill()
        self.override.toggled.connect(self._overridden)
        self.busy = False

    def fill(self):
        for what, b in self.show.items():
            b.setChecked(shows(self.obj, what))

    def _write(self):
        self.obj.OverrideFlat = self.override.isChecked()
        for what, b in self.show.items():
            setattr(self.obj, "Show" + what, b.isChecked())
        self.changed()

    def _ticked(self, *_a):
        if self.busy:
            return
        self.busy = True
        self.override.setChecked(True)
        self.busy = False
        self._write()

    def _overridden(self, *_a):
        if self.busy:
            return
        self.busy = True
        self.obj.OverrideFlat = self.override.isChecked()
        self.fill()             # off: what the document says
        self.busy = False
        self._write()
