# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD 26.3+: plain Curve Driven and Sketch Driven Patterns kept as FreeCAD's own PathPattern /
PointPattern (Mod/FreeWorks NativeCurveSketchPattern, off until the PC check shows the same solids).

FreeWorks' Curve / Sketch Driven Patterns are Python features that copy the seed's material
themselves. FreeCAD 26.3 has its own: PartDesign::PathPattern (Part PathPatternExtension: Path,
Count, SpacingMode, Spacing, ReversePath, Align, RelativeToFirst) and PartDesign::PointPattern
(PointObject, OriginPointIndex). Where they make exactly what ours makes, OK on the page swaps ours
for FreeCAD's (a plain FreeCAD feature, rebuilt in C++). Edit Feature swaps it back to ours, so the
page is the SolidWorks one, and OK swaps again.

Plain cases (all else stays ours, as before):
- Curve Driven: one curve object (a sketch when aligned); Direction 1 only; no Face normal; seeds
  are features only (no faces / bodies, no fillet seeds, no Selected Contours / From seeds);
  Geometry pattern on, no Vary sketch; and either Transform curve + Align to source (FreeCAD: no
  Align, relative to the first) or Offset curve + Tangent to curve (FreeCAD: Align, the sketch's
  normal as vertical; the sketch square to Z, as ours turns about Z). Transform curve + Tangent to curve (SolidWorks' default) turns each instance
  about its own centre: FreeCAD has no such mode, so it stays ours. Skips (i, 1) -> index i-1.
- Sketch Driven: the sketch holds points only (FreeCAD's PointPattern takes every vertex of the
  sketch; ours takes points and circle centres), the reference point (the seed's centroid or the
  picked vertex) lies over one of them, no skips, seeds as above.
"""
import json

import FreeCAD as App

from . import patterns
from . import simplefeature as sf

V = App.Vector
NATIVE = "NativeCurveSketchPattern"
FW_PREFS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
OF = "SWStyleNativeOf"          # on FreeCAD's feature: which page it came from
FIELDS = "SWStyleFields"        # on FreeCAD's feature: the page's own values FreeCAD has no place for
REF = "SWRefPoint"              # on FreeCAD's PointPattern: the picked reference vertex
PATH = "PartDesign::PathPattern"
POINT = "PartDesign::PointPattern"
SCALARS = {
    "CurveDrivenPattern": ("Reverse", "Count", "EqualSpacing", "Spacing", "CurveMethod", "Alignment", "Skip",
                           "Propagate"),
    "SketchDrivenPattern": ("ReferencePoint", "Propagate"),
}
stats = {"to_native": 0, "back": 0, "refused": {}, "errors": []}


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def native_on():
    try:
        if tuple(int(x) for x in App.Version()[:2]) < (26, 3):
            return False
        return App.ParamGet(FW_PREFS).GetBool(NATIVE, False)
    except Exception:
        return False


def _refuse(why):
    stats["refused"][why] = stats["refused"].get(why, 0) + 1
    return None


def _plain_seeds(obj):
    if getattr(obj, "Faces", None) or getattr(obj, "Bodies", None):
        return _refuse("faces or bodies")
    if getattr(obj, "VarySketch", False) or not getattr(obj, "GeometryPattern", True):
        return _refuse("vary sketch or geometry pattern off")
    listed = list(getattr(obj, "Features", None) or [])
    seeds = [f for f in listed if hasattr(f, "AddSubShape")]
    if not seeds:
        return _refuse("no seed features")
    if any(patterns.is_dressup(f) or patterns.stock_misses(f) for f in patterns.with_own_ends(listed)):
        return _refuse("seed FreeCAD's patterns cannot copy")
    return seeds


def _one_object(value):
    """(object, [subs]) when every pick is on one object, else None."""
    objs, subs = [], []
    for item in value or []:
        o, s = (item, [""]) if isinstance(item, App.DocumentObject) else item
        s = list(s) if isinstance(s, (list, tuple)) else [s]
        objs.append(o)
        subs += [x for x in s if x]
    if not objs or any(o is not objs[0] for o in objs):
        return None
    return objs[0], subs


def curve_plan(obj):
    """{property: value} of FreeCAD's PathPattern doing what this Curve Driven Pattern does, or None."""
    if getattr(obj, "UseDirection2", False):
        return _refuse("direction 2")
    if getattr(obj, "FaceNormal", None):
        return _refuse("face normal")
    seeds = _plain_seeds(obj)
    if seeds is None:
        return None
    method = getattr(obj, "CurveMethod", "Transform curve")
    align = getattr(obj, "Alignment", "Tangent to curve") in ("Tangent to curve", "Align to curve")
    if (method == "Transform curve") == align:
        return _refuse("%s + %s" % (method, "tangent" if align else "align to source"))
    path = _one_object(obj.Curve)
    if path is None:
        return _refuse("curves on more than one object")
    src, subs = path
    if align:
        if not src.isDerivedFrom("Part::Part2DObject"):
            return _refuse("aligned curve not in a sketch")
        # ours turns each instance in a frame built on the global Z (no Face normal); FreeCAD turns it
        # about the sketch's normal: the same only for a sketch square to Z
        n = patterns._placed(obj, src).Rotation.multVec(V(0, 0, 1))
        if abs(abs(n.z) - 1.0) > 1e-9:
            return _refuse("aligned curve in a sketch not square to Z")
    if not subs:
        # FreeCAD takes the object's first wire, FreeWorks every edge: only the same when one wire has them all
        shape = src.Shape
        if len(shape.Wires) != 1 or len(shape.Wires[0].Edges) != len(shape.Edges):
            return _refuse("whole object with more than one wire")
    skips = patterns.parse_skip(getattr(obj, "Skip", "") or "")
    if any(j != 1 or i < 2 for i, j in skips):
        return _refuse("skip outside direction 1")
    count = max(int(obj.Count), 1)
    out = {"Originals": seeds, "Path": (src, subs), "Count": count, "ReversePath": bool(obj.Reverse),
           "Align": align, "RelativeToFirst": True, "OriginPointIndex": 0,
           "SpacingMode": "Fixed count" if obj.EqualSpacing else "Fixed count and spacing",
           "SuppressedIndices": sorted(i - 1 for i, _j in skips)}
    if not obj.EqualSpacing:
        out["Spacing"] = float(obj.Spacing)
    return out


def _sketch_vertices(sketch):
    pts = []
    for v in sketch.Shape.Vertexes:
        if not any((v.Point - p).Length <= 1e-7 for p in pts):
            pts.append(V(v.Point))
    return pts


def sketch_plan(obj):
    """{property: value} of FreeCAD's PointPattern doing what this Sketch Driven Pattern does, or None."""
    sketch = obj.Sketch
    if sketch is None:
        return None
    if (getattr(obj, "Skip", "") or "").strip():
        return _refuse("sketch driven skip")
    seeds = _plain_seeds(obj)
    if seeds is None:
        return None
    for i, g in enumerate(sketch.Geometry):
        if not sketch.getConstruction(i) and g.TypeId != "Part::GeomPoint":
            return _refuse("sketch holds more than points")
    place = patterns._placed(obj, sketch)
    ours = patterns._sketch_points(sketch, place)
    native = _sketch_vertices(sketch)
    if len(ours) != len(native) or any(min((p - q).Length for q in native) > 1e-7 for p in ours):
        return _refuse("sketch points differ")
    base = obj.BaseFeature.Shape if getattr(obj, "BaseFeature", None) is not None else None
    origin = patterns._reference(obj, patterns._seeds(obj, base), ours[0], base)
    n = place.Rotation.multVec(V(0, 0, 1))
    flat = [(p - origin) - n * (p - origin).dot(n) for p in native]
    hits = [k for k, d in enumerate(flat) if d.Length <= 1e-6]
    if len(hits) != 1:
        return _refuse("reference point not over a sketch point")
    out = {"Originals": seeds, "PointObject": (sketch, []), "RelativeToFirst": False, "OriginPointIndex": hits[0]}
    return out


def plan(obj):
    kind = getattr(obj, "SWStyleKind", "")
    if kind == "CurveDrivenPattern":
        return PATH, curve_plan(obj)
    if kind == "SketchDrivenPattern":
        return POINT, sketch_plan(obj)
    return None, None


def _body(obj):
    for b in obj.InList:
        if b.TypeId == "PartDesign::Body":
            return b
    return None


def _set(feat, values):
    order = ("Originals", "Path", "PointObject", "SpacingMode", "Count", "Spacing", "ReversePath", "Align",
             "RelativeToFirst", "OriginPointIndex", "SuppressedIndices")
    have = feat.PropertiesList
    for k in order:
        if k in values and k in have:
            setattr(feat, k, values[k])
    feat.TransformMode = "Features"


def to_native(obj):
    """Swaps this plain Curve / Sketch Driven Pattern for FreeCAD 26.3's own; returns the new feature or None."""
    if not native_on() or obj is None:
        return None
    kind = getattr(obj, "SWStyleKind", "")
    wanted, values = plan(obj)
    if wanted is None or values is None:
        return None
    body = _body(obj)
    if body is None:
        return _refuse("no body")
    doc = obj.Document
    keep = {k: getattr(getattr(obj, k), "Value", getattr(obj, k)) for k in SCALARS[kind] if k in obj.PropertiesList}
    ref = list(getattr(obj, "RefPoint", None) or []) if kind == "SketchDrivenPattern" else []
    vis = obj.ViewObject.Visibility if obj.ViewObject is not None else True
    doc.openTransaction("Pattern (FreeCAD)")
    try:
        new = patterns.replace_feature(body, obj, wanted, None, wanted.split("::")[1], lambda feat: _set(feat, values))
        new.addProperty("App::PropertyString", OF, "FreeCAD", "The page this pattern is edited on")
        new.addProperty("App::PropertyString", FIELDS, "FreeCAD", "The page's own values")
        setattr(new, OF, kind)
        setattr(new, FIELDS, json.dumps(keep))
        if ref:
            new.addProperty("App::PropertyLinkSubListGlobal", REF, "FreeCAD", "Reference vertex")
            setattr(new, REF, ref)
        for p in (OF, FIELDS, REF):
            if p in new.PropertiesList:
                new.setEditorMode(p, 2)
        doc.recompute()
        if "Invalid" in new.State or not new.isValid():
            raise RuntimeError("%s %s" % (new.getStatusString(), list(new.State)))
        if new.ViewObject is not None:
            new.ViewObject.Visibility = vis
        doc.commitTransaction()
        stats["to_native"] += 1
        return new
    except Exception as error:
        doc.abortTransaction()
        stats["errors"].append("%s: %s" % (type(error).__name__, error))
        del stats["errors"][:-20]
        App.Console.PrintLog("FreeCAD: pattern kept as the add-on's own: %s\n" % error)
        return _refuse("FreeCAD's pattern failed")


def back_from_native(feat):
    """FreeCAD's PathPattern / PointPattern made by to_native, as FreeWorks' page feature again."""
    kind = getattr(feat, OF, "") if OF in feat.PropertiesList else ""
    spec = sf.SPECS.get(kind)
    body = _body(feat)
    if spec is None or body is None:
        return None
    keep = json.loads(getattr(feat, FIELDS) or "{}")
    originals = list(feat.Originals)
    if kind == "CurveDrivenPattern":
        src, subs = feat.Path
        links = {"Curve": [(src, list(subs) or [""])]}
    else:
        links = {"Sketch": feat.PointObject[0] if isinstance(feat.PointObject, tuple) else feat.PointObject}
        if REF in feat.PropertiesList and getattr(feat, REF):
            links["RefPoint"] = list(getattr(feat, REF))

    def fill(new):
        new.Features = originals
        for k, v in list(links.items()) + list(keep.items()):
            try:
                setattr(new, k, v)
            except Exception as error:
                _fw_log("patterns263.py:back %s" % k, error)

    new = patterns.replace_feature(body, feat, spec.type, spec, spec.internal, fill)
    new.Document.recompute()
    stats["back"] += 1
    return new


# ---- the page: OK swaps to FreeCAD's; Edit Feature on FreeCAD's swaps back --------------------

_panels = {}


def _panel_class(base):
    if base in _panels:
        return _panels[base]

    class NativePanel(base):
        def accept(self):
            ok = base.accept(self)
            if ok and native_on():
                try:
                    obj = self.obj.Document.getObject(self.obj.Name)
                    if obj is not None:
                        from PySide import QtCore
                        QtCore.QTimer.singleShot(0, lambda o=obj: to_native(o))
                except Exception as error:
                    _fw_log("patterns263.py:accept", error)
            return ok
    NativePanel.__name__ = "Native" + base.__name__
    _panels[base] = NativePanel
    return NativePanel


class _EditWatch:
    """Edit Feature (double-click) on FreeCAD's feature made by to_native: FreeWorks' page instead."""

    def slotInEdit(self, vp):
        try:
            feat = vp.Object
        except Exception:
            return
        if getattr(feat, "TypeId", "") not in (PATH, POINT) or OF not in feat.PropertiesList:
            return
        from PySide import QtCore
        doc, name = feat.Document.Name, feat.Name
        from . import calmpanel as _calm

        def run(doc=doc, name=name):
            # (Pad-close audit) only while that very feature is still the one in edit (else the edit already ended)
            import FreeCADGui as Gui
            gd = Gui.getDocument(doc) if doc in App.listDocuments() else None
            vp = gd.getInEdit() if gd is not None else None
            if vp is not None and getattr(getattr(vp, "Object", None), "Name", None) == name:
                self._swap(doc, name)
        _calm.later(run, feat.Document, feat, ms=1, tries=20)

    def _swap(self, doc_name, name):
        try:
            import FreeCADGui as Gui
            gdoc = Gui.getDocument(doc_name)
            gdoc.resetEdit()
            Gui.Control.closeDialog()
            feat = App.getDocument(doc_name).getObject(name)
            if feat is None:
                return
            new = back_from_native(feat)
            if new is not None:
                gdoc.setEdit(new.Name)
        except Exception as error:
            App.Console.PrintWarning("FreeCAD: pattern edit: %s\n" % error)


_watch = []


def install():
    """Called once from patterns.py: OK on the two pages, and Edit Feature on FreeCAD's features."""
    try:
        if tuple(int(x) for x in App.Version()[:2]) < (26, 3):
            return              # FreeCAD 1.1.x: nothing to swap to
    except Exception:
        return
    for spec in (patterns.CURVE_DRIVEN, patterns.SKETCH_DRIVEN):
        try:
            base = spec.panel or sf.Panel
            if not base.__name__.startswith("Native"):
                spec.panel = _panel_class(base)
        except Exception as error:
            _fw_log("patterns263.py:panel", error)
    if not _watch and App.GuiUp:
        try:
            import FreeCADGui as Gui
            w = _EditWatch()
            Gui.addDocumentObserver(w)
            _watch.append(w)
        except Exception as error:
            _fw_log("patterns263.py:watch", error)
