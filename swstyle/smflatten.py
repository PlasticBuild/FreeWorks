# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Flat-Pattern and Flatten (Sheet Metal tab).

A sheet metal part gets a Flat-Pattern1 feature when its first Base Flange is made. It sits last
in the tree and stays greyed (hidden, not computed) while the part is folded. Flatten shows the
part flat: the Flat-Pattern is computed from the last feature with the SheetMetal add-on's
unfolder, the folded body is hidden, and the bend lines and the bounding box show as dash-dot
lines (Bend-Lines1, Bounding-Box1 under the Flat-Pattern). Flatten again, or Exit Flatten,
folds it back. While flat, the sheet metal features grey out except Corners, as in SolidWorks.

The fixed face is the Base Flange's face on its sketch plane (SolidWorks' default fixed face), or
the fixed face picked in Convert to Sheet Metal / Insert Bends. The bend allowance is that
feature's Bend Allowance setting (K-Factor, Bend Allowance, Bend Deduction or Bend Table), turned into a
K-Factor for each bend by smbendtable.k_at.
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
import os

import FreeCAD as App
import FreeCADGui as Gui
import Part

from . import checkstate, naming, smbendtable, smcopies

COMMAND = "SWStyle_SMFlatten"
EXIT_COMMAND = "SWStyle_SMExitFlatten"
LABEL = "Flat-Pattern"
GROUP = "Flat-Pattern"
DASHDOT = "Dashdot"
OVERLAP = "the part does not unfold. Two of its walls would lie on each other when flat."


# the features a sheet metal part starts from: Base Flange, Convert to Sheet Metal, Insert Bends
ROOTS = ("SMBaseBend", "SWConvertSolid", "SWInsertBends", "SWLoftedBend", "SWSweptFlange")


def _is_base_flange(obj):
    return type(getattr(obj, "Proxy", None)).__name__ in ROOTS


def is_flat_pattern(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "FlatPattern"


def root(body):
    return next((o for o in body.Group if _is_base_flange(o)), None)


def flat_pattern(body):
    if body is None:
        return None
    return next((o for o in body.InList if is_flat_pattern(o) and o.Body is body), None)


def _body(doc=None):
    doc = doc or App.ActiveDocument
    if doc is None:
        return None
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody")
    except Exception:
        body = None
    if body is not None and root(body) is not None:
        return body
    return next((o for o in doc.Objects if o.TypeId == "PartDesign::Body" and root(o) is not None), None)


def _part_place(fp):
    """The part's place, in the coordinates the Flat-Pattern is placed in."""
    try:
        holder = fp.getGlobalPlacement().multiply(fp.Placement.inverse())
        return holder.inverse().multiply(fp.Body.getGlobalPlacement())
    except Exception as _fw_err:
        _fw_log("smflatten.py:part_place", _fw_err)
        return App.Placement()


def place(fp):
    """Where the flat was put when it was last made (nowhere special in files from before it followed the part)."""
    return fp.FlatPlace if "FlatPlace" in fp.PropertiesList else App.Placement()


def _follow_part(fp):
    """Note the part's place for the flat about to be made."""
    if "FlatPlace" not in fp.PropertiesList:
        fp.addProperty("App::PropertyPlacement", "FlatPlace", GROUP, "Place of the part the flat was made for")
        fp.setEditorMode("FlatPlace", 2)
    now = _part_place(fp)
    if not fp.FlatPlace.isSame(now, 1e-12):
        fp.FlatPlace = now


def put(fp, obj, shape):
    """Give obj (the Flat-Pattern or a child of it) a shape made in the part's own coordinates, and place it with
    the part."""
    obj.Shape = shape
    at = place(fp)
    if not at.isIdentity():
        obj.Placement = at.multiply(shape.Placement)


def local(fp, obj=None):
    """The shape of the Flat-Pattern (or of a child of it) in the part's own coordinates."""
    shape = (obj or fp).Shape
    at = place(fp)
    if at.isIdentity() or shape.isNull():
        return shape
    shape = shape.copy()
    shape.Placement = at.inverse().multiply(shape.Placement)
    return shape


def is_flat(doc=None):
    fp = flat_pattern(_body(doc))
    return fp is not None and fp.SWFlattened


# ---------------------------------------------------------------- fixed face
def _plane_face(shape, normal, point):
    """The planar face of shape on the plane (normal, point) that holds point, else the largest one."""
    best, best_area = None, 0.0
    for i, f in enumerate(shape.Faces, 1):
        if f.Surface.TypeId != "Part::GeomPlane":
            continue
        n = f.normalAt(0, 0)
        if abs(abs(n.dot(normal)) - 1) > 1e-7 or abs((f.CenterOfMass - point).dot(normal)) > 1e-6:
            continue
        if f.isInside(point, 1e-6, True):
            return "Face%d" % i
        if f.Area > best_area:
            best, best_area = "Face%d" % i, f.Area
    return best


def _level_face(shape, normal, point):
    """The planar face that looks along normal and is the nearest to point's level: where a face is that an edit moved
    up or down."""
    level = [(round(abs((f.CenterOfMass - point).dot(normal)), 6), -f.Area, i) for i, f in enumerate(shape.Faces, 1)
             if f.Surface.TypeId == "Part::GeomPlane" and f.normalAt(0, 0).dot(normal) > 1 - 1e-7]
    return "Face%d" % min(level)[2] if level else None


def fixed_face(base, tip):
    """The face of tip on the Base Flange's fixed face: its biggest planar face on the sketch plane
    (the other side when none lies there)."""
    if "FixedNormal" in base.PropertiesList:
        return _plane_face(tip.Shape, base.FixedNormal, base.FixedPoint) \
            or _level_face(tip.Shape, base.FixedNormal, base.FixedPoint)
    sketch = getattr(base, "BendSketch", None)
    # in the body's own coordinates, as the shapes here (a turned body kept a flange fixed instead of the sheet)
    plane = App.Placement() if sketch is None else sketch.Placement \
        if sketch.getParentGeoFeatureGroup() is not None else sketch.getGlobalPlacement()
    origin = plane.Base
    faces = [f for f in base.Shape.Faces if f.Surface.TypeId == "Part::GeomPlane"]
    if not faces:
        return None
    if sketch is not None and _open_profile(sketch):
        # an open profile is thickened and pulled out of the sketch plane: the faces on that plane are the
        # thin end faces, which the unfolder cannot start from (invalid thickness). As SolidWorks, the
        # sheet's biggest flat wall (square to the sketch plane) stays fixed.
        normal = plane.Rotation.multVec(App.Vector(0, 0, 1))
        walls = [f for f in faces if abs(f.normalAt(0, 0).dot(normal)) < 1e-6]
        if walls:
            face = max(walls, key=lambda f: f.Area)
            u0, u1, v0, v1 = face.ParameterRange
            point = face.valueAt((u0 + u1) / 2, (v0 + v1) / 2)
            if not face.isInside(point, 1e-6, True):
                point = face.CenterOfMass
            return _plane_face(tip.Shape, face.normalAt(0, 0), point)
    faces.sort(key=lambda f: (round(abs((f.CenterOfMass - origin).dot(f.normalAt(0, 0))), 6), -f.Area))
    face = faces[0]
    u0, u1, v0, v1 = face.ParameterRange
    point = face.valueAt((u0 + u1) / 2, (v0 + v1) / 2)
    if not face.isInside(point, 1e-6, True):
        point = face.Vertexes[0].Point
    return _plane_face(tip.Shape, face.normalAt(0, 0), point)


def _open_profile(sketch):
    try:
        wires = sketch.Shape.Wires
        return bool(wires) and not wires[0].isClosed()
    except Exception:
        return False


def own_flat(base):
    """(flat solid, bend lines, flat face) when the part's first feature develops itself flat, else None."""
    flat = getattr(getattr(base, "Proxy", None), "flat", None) if base is not None else None
    return flat(base) if callable(flat) else None


def sheet_shape(body):
    """The part's shape as the flat pattern sees it: without welds, gussets and formed features."""
    return _without_welds(body, body.Tip).Shape


class _Part:
    """What the SheetMetal unfolder reads of a part: its name, shape and Refine."""

    def __init__(self, obj, shape):
        self.Name, self.Label, self.Shape = obj.Name, obj.Label, shape
        self.Refine = bool(getattr(obj, "Refine", False))


def _without_welds(body, tip):
    """As in SolidWorks, welded corners and sheet metal gussets are left out of the flat pattern; formed
    features and stamps are taken out too, so the sheet unfolds, and so are the chamfered edges Insert Bends
    kept."""
    from . import smformingtool, smgusset, smweldedcorner
    shape = tip.Shape
    if any(smweldedcorner.is_welded_corner(o) for o in body.Group):
        shape = smweldedcorner.without_welds(body, shape)
    bevels = [o.BevelShape for o in body.Group if hasattr(o, "BevelShape") and not o.BevelShape.isNull()
              and o.BevelShape.Solids]
    if bevels:
        # Insert Bends kept chamfered edges: the unfolder cannot lay them flat, so the flat shows them square
        shape = shape.cut(Part.makeCompound(bevels)).removeSplitter()
    if any(smgusset.is_gusset(o) for o in body.Group):
        shape = smgusset.without_gussets(body, shape)
    if any(smformingtool.is_form_feature(o) or type(getattr(o, "Proxy", None)).__name__ == "SWStamp"
           for o in body.Group):
        shape = smformingtool.without_forms(body, shape)
    return tip if shape is tip.Shape else _Part(tip, shape)


# ---------------------------------------------------------------- bounding box
def _bounding_box(face, grain=None):
    """SolidWorks' Bounding-Box: the smallest rectangle around the flat face lined up with its
    longest straight edge (with the grain direction when there is one)."""
    normal = face.normalAt(0, 0)
    lines = [e for e in face.OuterWire.Edges if e.Curve.TypeId == "Part::GeomLine"]
    g = grain - normal * grain.dot(normal) if grain is not None else None
    if g is not None and g.Length > 1e-6:
        xdir = g.normalize()
    elif lines:
        x = max(lines, key=lambda e: e.Length)
        xdir = (x.Vertexes[1].Point - x.Vertexes[0].Point).normalize()
    else:
        xdir = App.Vector(1, 0, 0) if abs(normal.x) < 0.9 else App.Vector(0, 1, 0)
        xdir = (xdir - normal * xdir.dot(normal)).normalize()
    ydir = normal.cross(xdir)
    origin = face.Vertexes[0].Point
    us = [(v.Point - origin).dot(xdir) for v in face.Vertexes]
    vs = [(v.Point - origin).dot(ydir) for v in face.Vertexes]
    for e in face.OuterWire.Edges:      # arcs reach past their end points
        for p in e.discretize(24):
            us.append((p - origin).dot(xdir))
            vs.append((p - origin).dot(ydir))
    corners = [origin + xdir * u + ydir * v for u, v in
               ((min(us), min(vs)), (max(us), min(vs)), (max(us), max(vs)), (min(us), max(vs)))]
    return Part.makePolygon(corners + corners[:1])


def _same_cylinder(a, b):
    """Two cylinder surfaces on one axis line with one radius."""
    if abs(a.Radius - b.Radius) > 1e-6 or abs(abs(a.Axis.dot(b.Axis)) - 1) > 1e-9:
        return False
    d = b.Center - a.Center
    return (d - a.Axis * d.dot(a.Axis)).Length < 1e-5


def _coaxial(a, b):
    """Two cylinder surfaces on one axis line."""
    if type(a).__name__ != "Cylinder" or abs(abs(a.Axis.dot(b.Axis)) - 1) > 1e-9:
        return False
    d = a.Center - b.Center
    return (d - b.Axis * d.dot(b.Axis)).Length < 1e-5


def own_allowance(feature, part_k):
    """True when a flange has its own Custom Bend Allowance. part_k: the K-Factor on the part's first feature; the
    others hold that one."""
    k = getattr(feature, "kfactor", None)
    if k is None and "SWCustomType" in feature.PropertiesList:
        k = getattr(feature, "KFactor", None)       # Miter Flange, Jog
    if k is None or float(k) < 0:
        return False
    if "SWCustomOn" in feature.PropertiesList:
        return bool(feature.SWCustomOn)
    return abs(float(k) - part_k) > 1e-9


def _carried(feature, faces, old):
    """[(face of the base, face of feature)]: the round faces that a Sketched Bend or Jog only carried along with the
    wall it turned. faces, old: the round faces of feature and of its base."""
    line = getattr(getattr(feature, "BendLine", None), "Shape", None)
    if line is None or not line.Edges:
        return []
    a, b = (v.Point for v in (line.Edges[0].Vertexes[0], line.Edges[0].Vertexes[-1]))
    way = (b - a).normalize()

    def off(face):
        d = face.Surface.Center - a
        return (d - way * d.dot(way)).Length + 1e3 * (1 - abs(way.dot(face.Surface.Axis)))
    # the wall turns about the line: each face keeps its size and its place along the line
    place = lambda f: (round((f.CenterOfMass - a).dot(way), 2), off(f))
    left = [f for f in faces if not any(_same_cylinder(f.Surface, o.Surface) for o in old)]
    gone, out = [o for o in old if not any(_same_cylinder(f.Surface, o.Surface) for f in faces)], []
    while gone:
        size = lambda f, o=gone[0]: (abs(f.Surface.Radius - o.Surface.Radius) < 1e-5
                                     and abs(f.Area - o.Area) < 1e-3 + 1e-6 * o.Area)
        were, now = [o for o in gone if size(o)], [f for f in left if size(f)]
        gone = [o for o in gone if not size(o)]
        now = sorted(now, key=off)[-len(were):]         # the nearest ones are the feature's own bends
        if len(now) == len(were):
            out += zip(sorted(were, key=place), sorted(now, key=place))
        left = [f for f in left if not any(f is x for x in now)]
    return out


def custom_bends(body):
    """[(cylinder surface, feature)] of the bends made by a feature with its own Custom Bend Allowance."""
    part = root(body)
    part_k = float(getattr(part, "SWKFactor", 0.5))
    features = [o for o in body.Group if o is not part]
    if not any(own_allowance(o, part_k) for o in features):
        return []
    out, copied = [], None
    for feature in features:
        own = own_allowance(feature, part_k)
        if not own and not (out and hasattr(feature, "BendLine")):
            continue
        copied = smcopies.copies(body) if copied is None else copied
        try:
            before = feature.BaseFeature.Shape if feature.BaseFeature is not None else Part.Shape()
            old = [f for f in before.Faces if type(f.Surface).__name__ == "Cylinder"]
            faces = [f for f in feature.Shape.Faces if type(f.Surface).__name__ == "Cylinder"]
            carried = _carried(feature, faces, old)
            out += [(now.Surface, o) for was, now in carried for surface, o in list(out)
                    if _same_cylinder(was.Surface, surface)]
            for f in faces if own else ():
                if any(_same_cylinder(f.Surface, o.Surface) for o in old) or any(f is now for _was, now in carried):
                    continue
                out.append((f.Surface, feature))
                out += [(smcopies.put(f, at).Surface, feature) for o, at, _by in copied if o is feature]
        except Exception as error:
            _fw_log("smflatten.py:custom_bends", error)
            continue
    return out


class _custom_k:
    """SolidWorks: a bend table, a bend allowance or a bend deduction is a value for one bend, so each bend of the flat
    pattern gets its own, and a flange's Custom Bend Allowance overrides the part's for its own bends. The unfolder asks
    each bend node for its K."""

    def __init__(self, body, k, shape):
        self.bends, self.k = custom_bends(body) if body is not None else [], k
        self.shape, self.body = shape, body
        self.part = root(body) if body is not None else None
        self.thickness = float(getattr(self.part, "Thickness", 0) or 0)
        self.each = self.part is not None and smbendtable.values_of(self.part)[0] != "K-Factor"
        self.saved = self.rounds = None

    def _angle(self, face):
        """The angle of the whole bend that a round face belongs to (degrees); a cut can have left a part of it."""
        if self.rounds is None:
            shapes = [self.shape] + [o.Shape for o in self.body.Group if o.isDerivedFrom("PartDesign::Feature")]
            self.rounds = [(f.Surface, f.ParameterRange) for s in shapes for f in s.Faces
                           if type(f.Surface).__name__ == "Cylinder"]
        u0, u1, v0, v1 = face.ParameterRange
        middle, half, best = face.Surface.value((u0 + u1) / 2, (v0 + v1) / 2), (u1 - u0) / 2, u1 - u0
        for surface, (a, b, low, high) in self.rounds:
            if b - a <= best + 1e-7 or b - a > 6.28 or not _coaxial(surface, face.Surface):
                continue
            u, v = surface.parameter(middle)
            u += 2 * math.pi * round(((a + b) / 2 - u) / (2 * math.pi))
            if low - 1e-5 <= v <= high + 1e-5 and u - half >= a - 1e-6 and u + half <= b + 1e-6:
                best = b - a
        return math.degrees(best)

    def of(self, face, inner=None):
        """The K-Factor of a round face of the part. inner: the bend's inside radius."""
        feature = next((o for surface, o in self.bends if _coaxial(face.Surface, surface)), None)
        source = feature if feature is not None else self.part
        if source is None or (feature is None and not self.each):
            return self.k
        kind, k = smbendtable.values_of(source, feature is not None)[:2]
        if kind == "K-Factor":
            return k
        if inner is None:
            u0, u1, v0, v1 = face.ParameterRange
            u, v = (u0 + u1) / 2, (v0 + v1) / 2
            away = face.valueAt(u, v) - face.Surface.Center
            inner = face.Surface.Radius - (self.thickness if face.normalAt(u, v).dot(away) > 0 else 0.0)
        return smbendtable.k_at(source, self._angle(face), max(inner, 0.0), self.thickness, feature is not None)

    def bend(self, pair):
        """The K-Factor of one of smunfold.bends_of's bends."""
        inner, outer = pair
        return self.of(outer[0], inner[0].Surface.Radius if inner else 0.0)

    def check(self):
        """Raises the ValueError of a bend whose table or deduction has no value for it."""
        if self.each or self.bends:
            from . import smunfold
            for inner, outer in smunfold.bends_of(self.shape):
                r = inner[0].Surface.Radius if inner else 0.0
                if abs(outer[0].Surface.Radius - r - self.thickness) < 1e-4 and self._angle(outer[0]) < 359.9:
                    self.bend((inner, outer))

    def __enter__(self):
        if not self.bends and not self.each:
            return self
        import SheetMetalUnfolder as smu
        node = smu.Simple_node
        self.saved = node.__dict__.get("k_Factor")
        shape, original = self.shape, self.saved

        def k_factor(this):
            try:
                own = self.of(shape.Faces[this.idx])
                return own if smu.KFACTORSTANDARD == "ansi" else own / 2
            except Exception as _fw_err:
                _fw_log("smflatten.py:259", _fw_err)
            return original.fget(this)
        node.k_Factor = property(k_factor)
        return self

    def __exit__(self, *exc):
        if self.saved is not None:
            import SheetMetalUnfolder as smu
            smu.Simple_node.k_Factor = self.saved
        return False


def lay(body, fp, name):
    """The part laid flat as its Flat-Pattern fp asks for (fixed face, Faces to Exclude, Merge faces, Simplify bends,
    Corner treatment, slits; fp may be None): (shape, bend lines, the fixed face on the folded part, its name, the
    folded part, K). The Flat-Pattern, the DXF and the drawing's flat view all come from here: they differed when the
    Flat-Pattern had another fixed face or a face left out. A ValueError says why the part does not unfold."""
    from . import smflatdisplay, smflatpm
    base = root(body)
    tip = _without_welds(body, body.Tip)
    thickness = float(getattr(base, "Thickness", 0) or 0)
    asked = smflatpm.asked(fp)
    tip = smflatpm.shape_for(asked, tip, thickness)
    face = smflatpm.fixed(asked, tip.Shape) or (fixed_face(base, tip) if base is not None else None)
    if face is None:
        raise ValueError("no fixed face on the sheet metal part")
    k = smbendtable.k_of(base, tip.Shape)
    own = _custom_k(body, k, tip.Shape)
    own.check()
    plane = tip.Shape.getElement(face)
    at = (plane.normalAt(0, 0), plane.CenterOfMass, thickness)
    try:
        with own:
            shape, folds, _norm, _name, err, _sel, _obj = smflatdisplay.unfold(
                name, {1: k}, tip, face, "ansi", thickness, own.of)
    except smflatdisplay.Overlap:
        raise ValueError(OVERLAP)
    except Exception as e:
        _fw_log("smflatten.py:unfold", e)
        raise ValueError("the part does not unfold. Check for walls that would lie on each other when flat.")
    if shape is None:
        raise ValueError("the part does not unfold (error %s)" % err)
    try:
        shape = smflatdisplay.whole(shape, *at)
        bends = smflatdisplay.in_bend(name, folds, thickness)
        done = smflatpm.finish(asked, shape, folds, *at, bends)
        if not smflatdisplay.sound(done):       # Merge faces can join a wall with the sheet it touches
            again = smflatdisplay.apart(*at)
            done = smflatpm.finish(asked, again, folds, *at, bends) if again is not None else done
        done = smflatdisplay.uneven(done)
    except smflatdisplay.Overlap:
        raise ValueError(OVERLAP)
    return done, folds, plane, face, tip, k


def formed(body, shape, tip, face, k):
    """(shape, a part laid flat by lay, with the punches of its forming tools; the lines of their profiles and center
    marks). tip, face and k as lay gave them."""
    from . import smformflat
    thickness = float(getattr(root(body), "Thickness", 0) or 0)
    try:
        punches, lines = smformflat.laid(body, tip.Shape, int(face[4:]) - 1, thickness, _custom_k(body, k, tip.Shape).of)
    except Exception as e:
        App.Console.PrintWarning("Flat-Pattern: forming tools not shown (%s)\n" % e)
        return shape, []
    return smformflat.put_in(shape, punches), lines


def gusset_marks(body, tip, face, k):
    """The lines of the gussets' profiles and centres on the flat pattern."""
    from . import smgusset
    from .smnormalcut import inside_point
    try:
        return smgusset.flat_lines(body, tip.Shape, inside_point(tip.Shape.getElement(face)),
                                   _custom_k(body, k, tip.Shape).bend)
    except Exception as e:
        App.Console.PrintWarning("Flat-Pattern: gusset profiles not shown (%s)\n" % e)
        return []


def _rehide(doc_name, name):
    """restorefix-1126: a file reopens a hidden Flat-Pattern shown; it is hidden again unless it is flattened."""
    doc = App.listDocuments().get(doc_name)
    fp = doc.getObject(name) if doc is not None else None
    vo = getattr(fp, "ViewObject", None) if fp is not None else None
    if vo is not None and not getattr(fp, "SWFlattened", False) and vo.Visibility:
        was = Gui.getDocument(doc_name).Modified
        vo.Visibility = False
        Gui.getDocument(doc_name).Modified = was


class FlatPattern:
    """The Flat-Pattern feature (Part::FeaturePython outside the body, which it follows)."""

    def __init__(self, obj, body):
        obj.addProperty("App::PropertyLinkGlobal", "Body", GROUP, "The sheet metal part")
        obj.addProperty("App::PropertyBool", "SWFlattened", GROUP, "Shown flat (Flatten)")
        obj.addProperty("App::PropertyLink", "BendLines", GROUP, "Bend lines of the flat pattern")
        obj.addProperty("App::PropertyLink", "BoundingBox", GROUP, "Bounding box of the flat pattern")
        obj.addProperty("App::PropertyString", "FixedFace", GROUP, "Fixed face on the last feature")
        for name in ("BendLines", "BoundingBox", "FixedFace"):
            obj.setEditorMode(name, 1)
        obj.Body = body
        obj.Proxy = self
        from . import smflatpm
        smflatpm.ensure(obj)

    def dumps(self):
        return None             # self.untrimmed and self.plain are shapes, rebuilt on recompute: never saved

    def loads(self, state):
        return None

    def onDocumentRestored(self, obj):
        if App.GuiUp and not obj.SWFlattened:
            from PySide import QtCore
            docname, name = obj.Document.Name, obj.Name
            QtCore.QTimer.singleShot(0, lambda: QtCore.QTimer.singleShot(0, lambda: _rehide(docname, name)))
        elif App.GuiUp:
            # saved flat: the bend lines on the sheet's other face are drawn, not saved
            from PySide import QtCore
            from . import smflatdisplay
            docname, name = obj.Document.Name, obj.Name
            QtCore.QTimer.singleShot(0, lambda: QtCore.QTimer.singleShot(0, lambda: smflatdisplay.both_sides_of(docname, name)))

    def execute(self, obj):
        body = obj.Body
        if not obj.SWFlattened or body is None or body.Tip is None:
            return
        base = root(body)
        _follow_part(obj)
        own = own_flat(base)
        if own is not None:
            # a lofted bend (facet by facet) or a swept flange flattened along its path develops itself
            shape, folds, flat_face = own
            obj.FixedFace = ""
            lines = Part.makeCompound(folds) if folds else Part.Shape()
            self._child(obj, obj.BendLines, lines)      # first: the Corner-Trims read them
            put(obj, obj, self._trimmed(obj, shape))
            self._child(obj, obj.BoundingBox, _bounding_box(flat_face))
            self._list_later(obj)
            return
        from . import smflatdisplay, smflatpm, smformflat
        smflatpm.follow(obj)
        try:
            shape, folds, plane, face, tip, k = lay(body, obj, obj.Name)
        except ValueError as e:
            raise RuntimeError("Flat-Pattern: %s" % e)
        obj.FixedFace = face
        self._child(obj, obj.BendLines, folds if folds is not None else Part.Shape())   # the Corner-Trims read them
        shape = self._trimmed(obj, shape)
        self.plain = shape          # the cut list measures the sheet without its forms
        self.key = smformflat.key(body)
        shown, marked = formed(body, shape, tip, face, k)
        put(obj, obj, shown)
        flat = _plane_face(shape, plane.normalAt(0, 0), plane.CenterOfMass)
        self._child(obj, obj.BoundingBox,
                    _bounding_box(shape.getElement(flat), smflatpm.grain(obj)) if flat else Part.Shape())
        if App.GuiUp:
            from PySide import QtCore
            name, docname = obj.Name, obj.Document.Name
            QtCore.QTimer.singleShot(0, lambda: smflatdisplay.apply(next((d.getObject(name) for d in [App.listDocuments().get(docname)] if d is not None), None)))
        self._list_later(obj)
        self._child(obj, getattr(obj, "FormLines", None), Part.makeCompound(marked) if marked else Part.Shape())
        if getattr(obj, "FormLines", None) is not None:
            _in_tree(obj.FormLines)
        gussets = getattr(obj, "GussetLines", None)
        if gussets is not None:
            edges = gusset_marks(body, tip, face, k)
            self._child(obj, gussets, Part.makeCompound(edges) if edges else Part.Shape())

    @staticmethod
    def _list_later(obj):
        try:
            from . import smcutlist
            smcutlist.later(obj.Document.Name)
        except Exception as _fw_err:
            _fw_log("smflatten.py:347", _fw_err)

    @staticmethod
    def _child(obj, child, shape):
        if child is not None:
            put(obj, child, shape)
            child.purgeTouched()

    def _trimmed(self, obj, shape):
        """The shape with the Corner Trims under the Flat-Pattern; the untrimmed one is kept for their picks."""
        from . import smcornertrim
        self.untrimmed = shape
        return smcornertrim.apply_all(obj, shape)


class ViewProviderFlatPattern:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def claimChildren(self):
        obj = self.Object
        from . import smcornertrim
        return [c for c in _children(obj) if c is not None] + smcornertrim.trims(obj)

    def getIcon(self):
        try:
            import SheetMetalTools
            return os.path.join(SheetMetalTools.icons_path, "SheetMetal_Unfold.svg")
        except Exception:
            return ""

    def doubleClicked(self, vobj):
        toggle(self.Object.Body)
        return True

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        from . import smflatpm
        smflatpm.edit(vobj.Object)
        return True

    def unsetEdit(self, vobj, mode=0):
        return False

    def setupContextMenu(self, vobj, menu):
        fp = vobj.Object
        f = menu.addAction("Unflatten" if fp.SWFlattened else "Flatten")      # SolidWorks: first item
        f.triggered.connect(lambda: set_flat(fp.Body, not fp.SWFlattened, say=True))
        e = menu.addAction("Edit Feature")
        e.triggered.connect(lambda: Gui.ActiveDocument.setEdit(vobj.Object.Name, 0))
        a = menu.addAction("Export to DXF/DWG")
        a.triggered.connect(lambda: Gui.runCommand("SWStyle_SMExportDXF"))

    def onDelete(self, vobj, subelements):
        doc = vobj.Object.Document
        for child in self.claimChildren():
            try:
                doc.removeObject(child.Name)
            except Exception as _fw_err:
                _fw_log("smflatten.py:417", _fw_err)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _child(doc, name, label):
    obj = doc.addObject("Part::Feature", name)
    obj.Label = label
    if App.GuiUp:
        vo = obj.ViewObject
        vo.LineColor = (0.0, 0.0, 0.0)
        vo.LineWidth = 1.0
        try:
            vo.DrawStyle = DASHDOT
        except Exception as _fw_err:
            _fw_log("smflatten.py:437", _fw_err)
        vo.Visibility = False
    return obj


def _children(fp):
    extra = [o for o in fp.Document.Objects if getattr(o, "SWBendNoteOf", "") == fp.Name]
    if "GrainArrow" in fp.PropertiesList:
        extra.append(fp.GrainArrow)
    return (fp.BendLines, fp.BoundingBox, getattr(fp, "GussetLines", None), getattr(fp, "FormLines", None)) + tuple(extra)


def _lines(body, prop, label, tip):
    """A child of the Flat-Pattern that holds lines (made when missing)."""
    fp = ensure(body)
    if getattr(fp, prop, None) is None:
        if prop not in fp.PropertiesList:
            fp.addProperty("App::PropertyLink", prop, GROUP, tip)
            fp.setEditorMode(prop, 1)
        n = fp.Label[len(LABEL):]
        child = _child(fp.Document, prop, label + n)
        if App.GuiUp:
            child.ViewObject.DrawStyle = "Solid"
            child.ViewObject.Visibility = bool(fp.SWFlattened)
        setattr(fp, prop, child)
    return getattr(fp, prop)


def gusset_lines(body):
    """The Flat-Pattern's Gusset-Profiles child, for the gussets' profiles and centres."""
    return _lines(body, "GussetLines", "Gusset-Profiles", "Sheet metal gusset profiles in the flat pattern")


def has_forms(fp):
    """The Flat-Pattern shows the punches of forming tools."""
    from . import smformflat
    return any(smformflat.shows(o, "Punch") for o in smformflat.forms(fp.Body))


def form_lines(body):
    """The Flat-Pattern's Form-Tool-Profiles child, for the forming tools' profiles and center marks. It is in the tree
    only while it has any."""
    child = _lines(body, "FormLines", "Form-Tool-Profiles", "Forming tool profiles and center marks in the flat pattern")
    _in_tree(child)
    return child


def _in_tree(child):
    vo = getattr(child, "ViewObject", None)
    has = not child.Shape.isNull() and bool(child.Shape.Edges)
    if vo is not None and vo.ShowInTree != has:
        vo.ShowInTree = has


def marks(body):
    """The children that the forming tools and gussets need, made with them or, in an older file, at Flatten."""
    from . import smformflat, smgusset
    if smformflat.forms(body):
        form_lines(body)
    if any(smgusset.is_gusset(o) and (smgusset.shows(o, "Profile") or smgusset.shows(o, "Center")) for o in body.Group):
        gusset_lines(body)


def ensure(body):
    """The part's Flat-Pattern, made (folded, greyed) when missing; the Sheet-Metal folder with it."""
    try:
        from . import smsheetmetal
        smsheetmetal.ensure(body)
    except Exception as e:
        App.Console.PrintWarning("Sheet-Metal folder: %s\n" % e)
    fp = flat_pattern(body)
    if fp is not None:
        return fp
    doc = body.Document
    fp = doc.addObject("Part::FeaturePython", "FlatPattern")
    FlatPattern(fp, body)
    fp.Label = naming.next_label(doc, LABEL)
    n = fp.Label[len(LABEL):]
    fp.BendLines = _child(doc, "BendLines", "Bend-Lines" + n)
    fp.BoundingBox = _child(doc, "BoundingBox", "Bounding-Box" + n)
    if App.GuiUp:
        ViewProviderFlatPattern(fp.ViewObject)
        fp.ViewObject.Visibility = False
    return fp


def _show(fp, flat):
    """Flatten shows the flat and its children, Exit Flatten hides them. The Bounding-Box stays hidden, as
    in SolidWorks, until it is shown; once shown it shows again with the next Flatten."""
    body = fp.Body
    try:
        box = getattr(fp, "BoundingBox", None)
        if "SWBoxShown" not in fp.PropertiesList:
            fp.addProperty("App::PropertyBool", "SWBoxShown", GROUP, "The Bounding-Box was shown when the part was last folded")
            fp.setEditorMode("SWBoxShown", 2)
        if not flat and box is not None and box.ViewObject is not None:
            fp.SWBoxShown = bool(box.ViewObject.Visibility)
        fp.ViewObject.Visibility = flat
        for child in _children(fp):
            if child is not None:
                child.ViewObject.Visibility = flat and (child is not box or fp.SWBoxShown)
        body.ViewObject.Visibility = not flat
    except Exception as _fw_err:
        _fw_log("smflatten.py:497", _fw_err)


def _tell(why):
    """Flatten was pressed and the part stays folded: why, in words."""
    from PySide import QtWidgets
    text = why.split("Flat-Pattern: ", 1)[-1] if "Flat-Pattern: " in why else "the part does not unfold."
    QtWidgets.QMessageBox.warning(Gui.getMainWindow(), "FreeCAD", text[:1].upper() + text[1:])


def set_flat(body, flat, say=False):
    fp = flat_pattern(body)
    if fp is None and not flat:
        return ensure(body)
    if fp is not None and bool(fp.SWFlattened) == bool(flat):
        return fp
    doc = body.Document
    doc.openTransaction("Flatten" if flat else "Exit Flatten")
    fp = ensure(body)               # what an older part lacks is made in the same step
    fp.SWFlattened = flat
    if flat:
        marks(body)
        fp.touch()
        doc.recompute()
        if "Invalid" in fp.State:
            why = fp.getStatusString()
            fp.SWFlattened = False
            doc.abortTransaction()
            App.Console.PrintError("Flatten: the part does not unfold\n")
            fp = flat_pattern(body)         # gone again when this step had made it
            if fp is not None:
                fp.recompute()              # folded: not marked as failed any more
            if say:
                _tell(why)
            return fp
    _show(fp, flat)
    try:
        from . import smflatdisplay
        smflatdisplay.apply(fp)         # bend notes / grain arrow show and hide with the flat
    except Exception as _fw_err:
        _fw_log("smflatten.py:520", _fw_err)
    doc.commitTransaction()
    Gui.updateGui()
    return fp


def toggle(body=None):
    body = body or _body()
    if body is None:
        return
    fp = flat_pattern(body)
    set_flat(body, not (fp is not None and fp.SWFlattened), say=True)


class Command:
    def GetResources(self):
        return {"Pixmap": "SheetMetal_Unfold", "MenuText": "Flatten",
                "ToolTip": "Shows the part as its flat pattern. Click again to fold it back.",
                "Checkable": is_flat()}

    def IsActive(self):
        from . import smnobends
        return _body() is not None and not smnobends.blocked()

    def Activated(self, checked=None):
        toggle()


class ExitCommand:
    def GetResources(self):
        return {"Pixmap": "SheetMetal_Unfold", "MenuText": "Exit Flatten",
                "ToolTip": "Folds the part back."}

    def IsActive(self):
        return is_flat()

    def Activated(self):
        body = _body()
        if body is not None:
            set_flat(body, False)


def blocked():
    """Sheet metal features grey out while the part is flat, or rolled back by No Bends (SolidWorks)."""
    try:
        from . import smnobends
        return is_flat() or smnobends.blocked()
    except Exception as _fw_err:
        _fw_log("smflatten.py:569", _fw_err)
        return False


def register():
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())
        Gui.addCommand(EXIT_COMMAND, ExitCommand())
    checkstate.register(COMMAND, is_flat)
