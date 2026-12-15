# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Hole Wizard's other End Conditions: Up To Next, Up To Vertex, Up To Surface and Offset From
Surface.

FreeCAD's Hole goes a set depth or through all. These end conditions work out the depth from the
part: Up To Next stops where the hole first comes out of the material, Up To Vertex at the
vertex's height, Up To Surface where the hole meets the picked face or plane, and Offset From
Surface that far short of it (Reverse offset: past it). The depth follows the part: when the
part or the picked face moves, the hole's depth is worked out again after the rebuild.
With more than one position the deepest one sets the depth, as one FreeCAD Hole has one depth.
"""
import FreeCAD as App
import Part

V = App.Vector
ENDS = ("Blind", "Through All", "Up To Next", "Up To Vertex", "Up To Surface", "Offset From Surface")
PICKED = {"Up To Vertex": "Vertex", "Up To Surface": "Face", "Offset From Surface": "Face"}
PLANES = ("App::Plane", "PartDesign::Plane")
FAR = 1e5


def needs(end):
    """What the end condition needs picked: "Vertex", "Face" or None."""
    return PICKED.get(end)


def target_text(obj, sub):
    return "%s:%s" % (obj.Name, sub)


def _target(doc, text):
    if not text or ":" not in text:
        return None, ""
    name, sub = text.split(":", 1)
    obj = doc.getObject(name)
    return (obj, sub) if obj is not None else (None, "")


def _points(hole):
    # position_depths also feeds the per-position fill solids in holeoptions.
    # Those and BaseFeature.Shape are expressed in the owning body's frame.
    if hasattr(hole, "Positions") and hasattr(hole, "WizardEnd"):
        from . import holeslot
        return holeslot.sketch_points(hole.Positions, hole)[:2]
    from . import holeoptions
    return holeoptions._points(hole)


def _local_target(hole, obj, sub):
    """Express a target plane or shape in the same frame as BaseFeature.Shape."""
    body = hole.getParentGeoFeatureGroup()
    if obj.TypeId in PLANES and not sub:
        pl = obj.getGlobalPlacement()
        if body is not None:
            pl = body.getGlobalPlacement().inverse().multiply(pl)
        return Part.Plane(pl.Base, pl.Rotation.multVec(V(0, 0, 1))).toShape(-FAR, FAR, -FAR, FAR)
    shape = obj.Shape.getElement(sub) if sub else obj.Shape
    parent = obj.getParentGeoFeatureGroup()
    if parent != body:
        # Shape already includes the object's placement. Convert only its
        # parent frame and never move the original target.
        pl = parent.getGlobalPlacement() if parent is not None else App.Placement()
        if body is not None:
            pl = body.getGlobalPlacement().inverse().multiply(pl)
        shape = shape.copy()
        shape.Placement = pl.multiply(shape.Placement)
    return shape


def _surface(hole, obj, sub):
    face = _local_target(hole, obj, sub)
    if getattr(face, "Faces", None) and isinstance(face.Faces[0].Surface, Part.Plane):
        f = face.Faces[0]
        return Part.Plane(f.CenterOfMass, f.normalAt(0, 0)).toShape(-FAR, FAR, -FAR, FAR)
    return face


def _ray(p, d):
    return Part.LineSegment(p, p + d * FAR).toShape()


def _into(solid, pts, n):
    """The way the holes go: into the material from the sketch (FreeCAD drills against the
    sketch normal unless Reversed)."""
    if solid is None or solid.isNull() or not pts:
        return -n
    probe = 0.05
    for d in (-n, n):
        if any(solid.isInside(p + d * probe, 1e-6, True) for p in pts):
            return d
    return -n


def _direction(hole, base, pts, normal):
    # Material may exist on both sides of an internal sketch. Match
    # PartDesign's actual cutter rather than guessing from the stock.
    if hasattr(hole, "Reversed"):
        return normal if hole.Reversed else -normal
    return _into(base, pts, normal)


def _surface_hits(face_shape, p, d):
    hits = []
    for v in _ray(p - d * 1e-6, d).section(face_shape).Vertexes:
        hits.append((v.Point - p).dot(d))
    return [h for h in hits if h > 1e-6]


# Each position ends at its own depth (Mod/FreeWorks PMHoleOwnEnds): the end conditions where the
# positions can need different depths. Up To Vertex is a plane through the vertex square to the
# hole, the same depth for every position.
OWN_ENDS = ("Up To Next", "Up To Surface", "Offset From Surface")


def position_depths(hole, end, target="", offset=0.0, reverse=False, *, direction=None):
    """([(position, its own depth or None)], the way the holes go): where each position's hole
    ends by itself (Up To Next, Up To Surface, Offset From Surface)."""
    pts, n = _points(hole)
    if not pts:
        return [], -n
    base = hole.BaseFeature.Shape if hole.BaseFeature is not None else None
    d = _direction(hole, base, pts, n) if direction is None else direction
    rows = []
    if end == "Up To Next":
        if base is None or base.isNull():
            return [(p, None) for p in pts], d
        for p in pts:
            inside = _ray(p - d * 1e-6, d).common(base)
            spans = sorted(((e.Vertexes[0].Point - p).dot(d), (e.Vertexes[-1].Point - p).dot(d)) for e in inside.Edges)
            spans = [(min(a, b), max(a, b)) for a, b in spans]
            first = [b for a, b in sorted(spans) if a < 1e-3]
            rows.append((p, first[0] if first else None))
        return rows, d
    obj, sub = _target(hole.Document, target)
    if obj is None or end not in ("Up To Surface", "Offset From Surface"):
        return [(p, None) for p in pts], d
    face = _surface(hole, obj, sub)
    for p in pts:
        hits = _surface_hits(face, p, d)
        reach = min(hits) if hits else None
        if reach is not None and end == "Offset From Surface":
            reach += offset if reverse else -offset
        rows.append((p, reach if reach is not None and reach > 1e-6 else None))
    return rows, d


def depth(hole, end, target="", offset=0.0, reverse=False, *, direction=None):
    """The depth the end condition gives the hole, or None when it can't be worked out."""
    pts, n = _points(hole)
    if not pts:
        return None
    base = hole.BaseFeature.Shape if hole.BaseFeature is not None else None
    d = _direction(hole, base, pts, n) if direction is None else direction
    out = []
    if end == "Up To Next":
        if base is None or base.isNull():
            return None
        for p in pts:
            inside = _ray(p - d * 1e-6, d).common(base)
            spans = sorted(((e.Vertexes[0].Point - p).dot(d), (e.Vertexes[-1].Point - p).dot(d)) for e in inside.Edges)
            spans = [(min(a, b), max(a, b)) for a, b in spans]
            first = [b for a, b in sorted(spans) if a < 1e-3]
            if first:
                out.append(first[0])
        return max(out) if out else None
    obj, sub = _target(hole.Document, target)
    if obj is None:
        return None
    if end == "Up To Vertex":
        v = _local_target(hole, obj, sub) if sub else None
        if v is None or not hasattr(v, "Point"):
            return None
        reach = max((v.Point - p).dot(d) for p in pts)
        return reach if reach > 1e-6 else None
    face = _surface(hole, obj, sub)
    for p in pts:
        hits = _surface_hits(face, p, d)
        if hits:
            out.append(min(hits))
    if not out:
        return None
    reach = max(out)
    if end == "Offset From Surface":
        reach += offset if reverse else -offset
    return reach if reach > 1e-6 else None


# --------------------------------------------------------------------------- on the hole
PROPS = (("App::PropertyString", "HoleEnd", "Hole Wizard end condition"),
         ("App::PropertyString", "HoleEndTarget", "Picked vertex or face (object:element)"),
         ("App::PropertyLength", "HoleEndOffset", "Offset From Surface distance"),
         ("App::PropertyBool", "HoleEndReverse", "Reverse offset"))


def configure_custom(hole, spec):
    """Keep non-blind end references on the custom feature for each rebuild."""
    end = spec.get("end") or "Blind"
    reverse = bool(spec.get("reverse"))
    if reverse and "WizardReverse" not in hole.PropertiesList:
        hole.addProperty("App::PropertyBool", "WizardReverse", "Hole Wizard", "Reverse cutting direction")
    if "WizardReverse" in hole.PropertiesList:
        hole.WizardReverse = reverse
    simple = end in ("Blind", "Through All")
    if simple and not hasattr(hole, "WizardEnd"):
        return
    if end not in ENDS:
        raise ValueError("Choose a valid hole end condition.")
    obj, sub = _target(hole.Document, spec.get("end_target"))
    if needs(end):
        if obj is None or obj == hole or obj in hole.InListRecursive:
            raise ValueError("Select an earlier feature for the hole end.")
        if not (sub.startswith(needs(end)) or (needs(end) == "Face" and not sub and obj.TypeId in PLANES)):
            raise ValueError("Select a valid hole end target.")
    for prop, name in (("String","WizardEnd"), ("LinkSub","WizardTarget"),
                       ("Length","WizardOffset"), ("Bool","WizardFlip")):
        if name not in hole.PropertiesList:
            hole.addProperty("App::Property"+prop, name, "Hole Wizard")
            hole.setEditorMode(name, 2)
    hole.WizardEnd = "" if simple else end
    hole.WizardTarget = (obj, [sub] if sub else []) if needs(end) else None
    hole.WizardOffset = float(spec.get("end_offset") or 0.)
    hole.WizardFlip = bool(spec.get("end_reverse"))


def custom_depths(hole, points, normal, fallback):
    end = getattr(hole, "WizardEnd", "")
    direction = normal if getattr(hole, "WizardReverse", False) else -normal
    if not end or hole.ThroughAll:
        return [(point, fallback) for point in points], direction
    target = ""
    if needs(end):
        ref = hole.WizardTarget
        if not ref or ref[0] is None:
            raise ValueError("Select a target for the hole end.")
        target = target_text(ref[0], ref[1][0] if ref[1] else "")
    if end == "Up To Vertex":
        distance = depth(hole, end, target, direction=direction)
        rows = [(p, distance) for p in points]
    else:
        rows, direction = position_depths(hole, end, target, float(hole.WizardOffset), hole.WizardFlip, direction=direction)
    if len(rows) != len(points) or any(d is None or d <= 1e-6 for _, d in rows):
        raise ValueError("The end condition cannot be reached from every hole position.")
    return rows, direction


def attach(hole, spec):
    """Gives a new or edited hole the end condition from the Hole Wizard choices."""
    end = spec.get("end", "Blind")
    if end in ("Blind", "Through All"):
        if "HoleEnd" in hole.PropertiesList:
            hole.HoleEnd = ""
        return
    for kind, name, tip in PROPS:
        if name not in hole.PropertiesList:
            hole.addProperty(kind, name, "Hole Wizard", tip)
    hole.HoleEnd = end
    hole.HoleEndTarget = spec.get("end_target", "") or ""
    hole.HoleEndOffset = float(spec.get("end_offset") or 0.0)
    hole.HoleEndReverse = bool(spec.get("end_reverse"))
    hole.DepthType = "Dimension"
    update(hole, strict=True)
    _watch()


def _follow_target(hole):
    """HoleEndTarget names the picked vertex or face as text: it follows an edit before the hole
    (elementrefs). True when it changed."""
    from . import elementrefs
    obj, sub = _target(hole.Document, hole.HoleEndTarget)

    def apply(moved):
        if obj is not None and (obj.Name, sub) in moved:
            hole.HoleEndTarget = "%s:%s" % (obj.Name, moved[(obj.Name, sub)])
    return elementrefs.follow(hole, lambda: [(obj, sub)] if obj is not None and sub else [], apply)


def update(hole, strict=False):
    """Sets the hole's depth from its end condition; True when it changed."""
    end = getattr(hole, "HoleEnd", "")
    if not end:
        return False
    if end not in ("Up To Next",):
        _follow_target(hole)
    try:
        args = (hole, end, hole.HoleEndTarget, float(hole.HoleEndOffset), bool(hole.HoleEndReverse))
        if strict and end in OWN_ENDS:
            rows, _ = position_depths(*args)
            value = max(d for _, d in rows) if rows and all(d is not None for _, d in rows) else None
        else:
            value = depth(*args)
    except Exception as error:
        if strict:
            raise ValueError("Check the selected hole end and direction.") from error
        App.Console.PrintLog("FreeCAD: hole end condition: %s\n" % error)
        return False
    if strict and (value is None or value <= 1e-6):
        raise ValueError("The end condition cannot be reached from every hole position.")
    if value is None or abs(hole.Depth.Value - value) < 1e-6:
        return False
    hole.Depth = value
    return True


class _Follow:
    """After a rebuild, holes with an end condition get their depth worked out again."""

    def __init__(self):
        self.busy = False
        self._next = {}
        self._pending = {}

    def slotDeletedDocument(self, doc):
        self._next.clear()
        self._pending.pop(doc.Name, None)

    def _refresh(self, hole):
        # Up To Next depends only on the local solid, positions and normal.
        # Remember the resolved depth, never a document object or a failed hit.
        key = hole.Document.Name, hole.Name
        if hole.HoleEnd != "Up To Next":
            self._next.pop(key, None)
            return update(hole)
        try:
            base = hole.BaseFeature.Shape
            pts, normal = _points(hole)
            signature = (tuple(normal), tuple(tuple(p) for p in pts), hole.Depth.Value,
                         bool(getattr(hole, "Reversed", False)))
            known = self._next.get(key)
            if known and signature == known[1] and base.isEqual(known[0]):
                return False
        except Exception:
            self._next.pop(key, None)
            return update(hole)
        self._next.pop(key, None)
        try:
            value = depth(hole, "Up To Next")
        except Exception as error:
            App.Console.PrintLog("FreeCAD: hole end condition: %s\\n" % error)
            return False
        if value is None:
            return False
        if abs(hole.Depth.Value - value) >= 1e-6:
            hole.Depth = value
            return True
        if len(self._next) >= 16:
            self._next.pop(next(iter(self._next)))
        self._next[key] = (base, signature)
        return False

    def slotBeforeRecomputeDocument(self, doc):
        # A different caller started the rebuild before our queued callback.
        # Let this pass handle it, then recheck all end conditions.
        self._pending.pop(doc.Name, None)
        # When an upstream shape has already been replaced, the new depth
        # can be used on this same rebuild. A parametric feature may only
        # change later in the pass, so still verify the final result below.
        if self.busy:
            return
        for hole in doc.findObjects("PartDesign::Hole"):
            if getattr(hole, "HoleEnd", "") != "Up To Next":
                continue
            key = doc.Name, hole.Name
            known = self._next.get(key)
            if known is None:
                continue
            try:
                base = hole.BaseFeature
                if base is not None and not base.Shape.isEqual(known[0]):
                    self._refresh(hole)
            except Exception as error:
                App.Console.PrintLog("FreeCAD: pre-rebuild hole: %s\\n" % error)

    def _defer(self, doc):
        # FreeCAD 26.3 rejects doc.recompute() within its recompute callback.
        # Coalesce updates and discard a pending request if its document closes.
        if not App.GuiUp or doc.Name in self._pending:
            return
        from PySide import QtCore
        name = doc.Name
        token = self._pending[name] = object()

        def finish():
            if self._pending.get(name) is not token:
                return
            current = App.listDocuments().get(name)
            if current is None:
                self._pending.pop(name, None)
                return
            if getattr(current, "Recomputing", False):
                QtCore.QTimer.singleShot(25, finish)
                return
            self._pending.pop(name, None)
            self.busy = True
            try:
                current.recompute()
            finally:
                self.busy = False
        QtCore.QTimer.singleShot(0, finish)

    def slotRecomputedDocument(self, doc):
        if self.busy:
            return
        changed = False
        for obj in doc.findObjects("PartDesign::Hole"):
            if obj.TypeId == "PartDesign::Hole" and getattr(obj, "HoleEnd", ""):
                changed = self._refresh(obj) or changed
        if changed:
            self._defer(doc)


_follow = None


def _watch():
    global _follow
    if _follow is None:
        _follow = _Follow()
        App.addDocumentObserver(_follow)


def restored(doc):
    if any(getattr(o, "HoleEnd", "") for o in doc.Objects if o.TypeId == "PartDesign::Hole"):
        _watch()
