# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Hole Wizard's other End Conditions: Up To Next, Up To Vertex, Up To Surface and Offset From
Surface.

FreeCAD's Hole goes a set depth or through all. These end conditions work out the depth from the
part: Up To Next stops where the hole first comes out of the material, Up To Vertex at the
vertex's height, Up To Surface where the hole meets the picked face or plane, and Offset From
Surface that far short of it (Reverse offset: past it). The depth follows the part: when the
part or the picked face moves, the hole's depth is worked out again after the rebuild.
With more than one position the deepest one sets the depth, as one FreeCAD Hole has one depth; the hidden
Hole Options feature (holeoptions.own_end_fills) then gives each shallower position its own end.
A picked face or vertex that is gone, or that a position no longer meets, is an error on the hole (depth 0)
until it is picked again: the hole never keeps a depth nothing gives it.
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


def _square_exits(base, d):
    """[(offset along d, face)] of the flat faces square to the holes: where a hole comes out through one of
    them with its whole round, its axis comes out at the same depth."""
    out = []
    for face in base.Faces:
        surface = face.Surface
        if isinstance(surface, Part.Plane) and abs(abs(surface.Axis.dot(d)) - 1.0) < 1e-9:
            out.append((surface.Position.dot(d), face))
    return out


def _columns(hole):
    """[(offset from the position, radius)] of the round columns that hold the cut of one position: the hole
    itself, or the two ends and the middle of a slot."""
    radius = float(hole.Diameter) / 2.0
    if "SlotLength" not in hole.PropertiesList:
        return [(V(), radius)]
    from . import holeslot
    _pts, normal, xaxis = holeslot.sketch_points(hole.Positions, hole)
    half = max(float(hole.SlotLength) / 2.0 - radius, 0.0)
    u = App.Rotation(normal, float(hole.Angle)).multVec(xaxis) * half
    return [(u, radius), (V(), radius), (u * -1, radius)] if half > 1e-6 else [(V(), radius)]


def _slot_column(hole, p, d):
    """The form of a slot at p, as a function of its length along d; None for a round hole."""
    if "SlotLength" not in hole.PropertiesList or float(hole.SlotLength) <= float(hole.Diameter) + 1e-6:
        return None
    from . import holeslot
    _pts, normal, xaxis = holeslot.sketch_points(hole.Positions, hole)
    u = App.Rotation(normal, float(hole.Angle)).multVec(xaxis)
    return lambda long: holeslot.prism(p, u, normal, d, float(hole.SlotLength), float(hole.Diameter), long, 0.0)


def _next_exit(base, p, d, columns, square, whole=None):
    """Up To Next: where the whole hole is out of the material that starts at p, or None when p is not on it.
    On a sloped or stepped far side that is further on than where the axis comes out."""
    inside = _ray(p - d * 1e-6, d).common(base)
    spans = sorted(((e.Vertexes[0].Point - p).dot(d), (e.Vertexes[-1].Point - p).dot(d)) for e in inside.Edges)
    first = [b for a, b in sorted((min(a, b), max(a, b)) for a, b in spans) if a < 1e-3]
    if not first:
        return None
    axis = first[0]
    out = axis
    from . import advends
    for offset, radius in columns:
        at = Part.Vertex(p + offset + d * axis)
        level = at.Point.dot(d)
        if any(abs(z - level) < 1e-6 and face.distToShape(at)[0] < 1e-6
               and min(e.distToShape(at)[0] for e in face.Edges) >= radius for z, face in square):
            continue
        out = max(out, advends._column_exit(base, p + offset, d, radius, axis))
    if whole is not None:
        # a slot over a round or slanted far side can come out last between its ends and its middle: a skin stayed there
        far = advends._column_exit(base, p, d, max(offset.Length + radius for offset, radius in columns), axis, whole)
        out = far if far > out + 1e-5 else out
    return out


def _next_exits(hole, base, pts, d):
    columns, square = _columns(hole), _square_exits(base, d)
    return [_next_exit(base, p, d, columns, square, _slot_column(hole, p, d)) for p in pts]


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
        return list(zip(pts, _next_exits(hole, base, pts, d))), d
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
        out = [reach for reach in _next_exits(hole, base, pts, d) if reach is not None]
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


def _word(end):
    return "vertex" if needs(end) == "Vertex" else "face or plane"


def target_state(hole, text=None):
    """What became of the picked vertex or face: "" (it is there), "gone", or "wait" (its feature is not
    built just now, so nothing can be said)."""
    obj, sub = _target(hole.Document, hole.HoleEndTarget if text is None else text)
    if obj is None or "?" in sub:
        return "gone"
    if obj.TypeId in PLANES and not sub:
        return ""
    try:
        if not obj.isValid() or obj.Shape.isNull():
            return "wait"
    except Exception:
        return "wait"
    try:
        return "" if obj.Shape.getElement(sub) is not None else "gone"
    except Exception:
        return "gone"


def _no_end(hole):
    """True when the hole cannot have a depth any more: its picked end is gone, or a position misses it."""
    base = hole.BaseFeature
    if getattr(hole, "Suppressed", False) or base is None or not base.isValid() or base.Shape.isNull():
        return False
    return target_state(hole) != "wait"


def problem(hole):
    """What is wrong with a hole whose end condition gives no depth ("" for any other hole)."""
    try:
        end = getattr(hole, "HoleEnd", "")
        if hole.TypeId != "PartDesign::Hole" or not needs(end) or hole.Depth.Value > 1e-6:
            return ""
        if target_state(hole):
            return "The %s this hole goes up to is gone. Edit the hole and pick it again." % _word(end)
        return "A position of this hole does not meet the %s it goes up to. Edit the hole or its positions." % _word(end)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: hole end condition: %s\n" % error)
        return ""


def _refuse_own(hole, obj):
    """The hole's end cannot be a face or vertex the hole itself makes, or one made after it."""
    if obj == hole or obj in hole.InListRecursive:
        raise ValueError("Select an earlier feature for the hole end.")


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
        if obj is None:
            raise ValueError("Select an earlier feature for the hole end.")
        _refuse_own(hole, obj)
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
        if target_state(hole, target) == "gone":
            raise ValueError("The %s this hole goes up to is gone. Edit the hole and pick it again." % _word(end))
    if end == "Up To Vertex":
        distance = depth(hole, end, target, direction=direction)
        rows = [(p, distance) for p in points]
    else:
        rows, direction = position_depths(hole, end, target, float(hole.WizardOffset), hole.WizardFlip, direction=direction)
    if len(rows) != len(points) or any(d is None or d <= 1e-6 for _, d in rows):
        raise ValueError("The end condition cannot be reached from every hole position.")
    return rows, direction


def _table_depth(hole, on):
    """A Blind depth set per configuration follows the configuration table. An end condition finds the depth itself, so
    the table lets go of it: at the next rebuild the hole stopped at the table's depth. Blind again takes it back."""
    from . import configs, configmanager
    if configs.configured(hole, "Depth"):
        t = configmanager.table(hole.Document)
        follows = configs.bound(t, hole, "Depth")
        if follows and not on:
            hole.setExpression("Depth", None)
        elif on and "Depth" not in dict(hole.ExpressionEngine):
            hole.setExpression("Depth", "%s.%s" % (t.sheet.Name, configs.alias_of(hole, prop="Depth", t=t)))


def attach(hole, spec):
    """Gives a new or edited hole the end condition from the Hole Wizard choices."""
    end = spec.get("end", "Blind")
    if end in ("Blind", "Through All"):
        if getattr(hole, "HoleEnd", ""):
            _table_depth(hole, True)
        if "HoleEnd" in hole.PropertiesList:
            hole.HoleEnd = ""
        return
    if needs(end):
        obj, _sub = _target(hole.Document, spec.get("end_target"))
        if obj is None or target_state(hole, spec.get("end_target")) == "gone":
            raise ValueError("Pick the %s the hole goes up to." % _word(end))
        _refuse_own(hole, obj)
    for kind, name, tip in PROPS:
        if name not in hole.PropertiesList:
            hole.addProperty(kind, name, "Hole Wizard", tip)
    hole.HoleEnd = end
    hole.HoleEndTarget = spec.get("end_target", "") or ""
    hole.HoleEndOffset = float(spec.get("end_offset") or 0.0)
    hole.HoleEndReverse = bool(spec.get("end_reverse"))
    hole.DepthType = "Dimension"
    _table_depth(hole, False)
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
        if end in OWN_ENDS and (strict or needs(end)):
            rows, _ = position_depths(*args)
            value = max(d for _, d in rows) if rows and all(d is not None for _, d in rows) else None
        else:
            value = depth(*args)
    except Exception as error:
        if strict:
            raise ValueError("Check the selected hole end and direction.") from error
        App.Console.PrintLog("FreeCAD: hole end condition: %s\n" % error)
        value = None
    if strict and (value is None or value <= 1e-6):
        raise ValueError("The end condition cannot be reached from every hole position.")
    if value is None and needs(end) and _no_end(hole):
        value = 0.0          # an error on the hole, not a depth from before
    if value is None or abs(hole.Depth.Value - value) < 1e-6:
        return False
    hole.Depth = value
    return True


def _custom_drills(doc):
    """The threaded holes whose diameter is not the tap drill of the table."""
    return [h for h in doc.findObjects("PartDesign::Hole")
            if h.Threaded and any(word in getattr(h, "HoleWizardSpec", "") for word in ('"tap_diameter"', '"thread_removed"'))]


def _keep_drill(hole):
    """True when the hole's own tap drill had to be put back (FreeCAD keeps none for a threaded hole)."""
    try:
        from . import holespec
        size = holespec.tap_drill(holespec.stored(hole) or {})
        if size and not hole.ModelThread and abs(hole.Diameter.Value - size) > 1e-9:
            hole.Diameter = size
            return True
    except Exception as error:
        App.Console.PrintLog("FreeCAD: tap drill: %s\n" % error)
    return False


# Each of these can come back wrong from Undo, Redo or Cancel: FreeCAD puts a Hole's properties back one at a time
# and looks the head and thread sizes up in its tables again after most of them. The order is the one to set them in.
# (a size left at another thread's gives the hole that thread's drill when the file is opened).
SIZES = ("ThreadType", "ThreadSize", "HoleCutCustomValues", "Diameter", "HoleCutDiameter", "HoleCutCountersinkAngle",
         "HoleCutDepth", "ThreadDepth")
_KEPT = 64          # steps back; more than FreeCAD's undo list holds


def _sizes(hole):
    values = {}
    for name in SIZES:
        value = getattr(hole, name)
        values[name] = getattr(value, "Value", value)
    if str(hole.ThreadDepthType) != "Dimension":
        del values["ThreadDepth"]                       # FreeCAD works it out from the hole's depth
    return values


def _put_sizes(hole, values):
    """Gives the hole these sizes again; True when one had changed."""
    changed = False
    for _ in range(3):                                  # setting one can move another
        wrong = [n for n, v in _sizes(hole).items()
                 if n in values and (abs(v - values[n]) > 1e-9 if isinstance(v, float) and isinstance(values[n], float)
                                     else v != values[n])]
        if not wrong:
            break
        changed = True
        for name in wrong:
            setattr(hole, name, values[name])
    return changed


class _Edits:
    """The sizes a hole had before and after each edit that is in the undo list, so Undo, Redo and Cancel give back
    the hole as it was. The edits are told apart by their place in the list, not by the hole's settings: a dimension
    changed on the part gives the same settings other sizes."""

    class _Hole:
        def __init__(self):
            self.start, self.edits = None, {}           # (settings, sizes); step -> what it was before and after

    def __init__(self):
        self.holes = {}                                 # (document, hole) names -> _Hole
        self.at = {}                                    # document name -> steps done less steps undone

    @staticmethod
    def _now(hole):
        return getattr(hole, "HoleWizardSpec", ""), _sizes(hole)

    def begin(self, hole):
        """Before settings are put on a hole: the first time in an edit, its sizes are kept."""
        doc = hole.Document
        if getattr(doc, "Temporary", False) or not (doc.HasPendingTransaction or App.getActiveTransaction()):
            return                                      # a change that is no step of the undo list
        row = self.holes.setdefault((doc.Name, hole.Name), self._Hole())
        if row.start is None:
            row.start = self._now(hole)

    def _of(self, doc):
        for (name, key), row in list(self.holes.items()):
            if name == doc.Name:
                hole = doc.getObject(key)
                yield (hole if hole is not None and hole.TypeId == "PartDesign::Hole" else None), row

    @staticmethod
    def _give_back(hole, kept):
        if hole is not None and getattr(hole, "HoleWizardSpec", "") == kept[0]:
            _put_sizes(hole, kept[1])

    def committed(self, doc):
        step = self.at[doc.Name] = self.at.get(doc.Name, 0) + 1
        for hole, row in self._of(doc):
            for old in [k for k in row.edits if k >= step or k <= step - _KEPT]:
                del row.edits[old]
            if row.start is not None and hole is not None:
                row.edits[step] = row.start, self._now(hole)
            row.start = None

    def cancelled(self, doc):
        for hole, row in self._of(doc):
            if row.start is not None:
                self._give_back(hole, row.start)
            row.start = None

    def stepped(self, doc, undo):
        """After Undo or Redo: only the holes that were edited in that step."""
        at = self.at.get(doc.Name, 0)
        self.at[doc.Name] = at - 1 if undo else at + 1
        step = at if undo else at + 1
        for hole, row in self._of(doc):
            row.start = None
            if step in row.edits:
                self._give_back(hole, row.edits[step][0 if undo else 1])

    def forget(self, doc):
        self.at.pop(doc.Name, None)
        for key in [k for k in self.holes if k[0] == doc.Name]:
            del self.holes[key]


edits = _Edits()


def _guarded(what, *args):
    try:
        what(*args)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: hole sizes: %s\n" % error)


def begin_edit(hole):
    _guarded(edits.begin, hole)


def _cut_has(hole, diameter):
    """True when the hole's saved cut has a circle of this diameter."""
    shape = hole.AddSubShape if not hole.AddSubShape.isNull() else hole.Shape
    return any(type(edge.Curve).__name__ == "Circle" and abs(2.0 * edge.Curve.Radius - diameter) < 1e-6
               for edge in shape.Edges if not edge.Degenerated)


def _keep_first_size(hole):
    """FreeCAD (26.3 too) opens a hole that has the first size of its thread table (1/16 NPT, #0 UNF, M1) with another
    size: 1/16 NPT comes back as 3/8, and the next rebuild cuts that. The Hole Wizard's settings know the size. A
    file that was saved after such a rebuild keeps the cut it has."""
    from . import holespec
    spec = holespec.stored(hole)
    thread = str(hole.ThreadType)
    if not spec or thread == "None" or holespec.thread_of(spec) != thread:
        return False
    first = (hole.getEnumerationsOfProperty("ThreadSize") or [None])[0]
    now = str(hole.ThreadSize)
    if now == first or holespec._freecad_size(thread, spec["size"], hole) != first:
        return False
    before = _sizes(hole)
    hole.ThreadSize = first
    if hole.Threaded:
        _keep_drill(hole)
    if not _cut_has(hole, hole.Diameter.Value):
        _put_sizes(hole, before)
        return False
    if "ThreadDepth" in before:
        hole.ThreadDepth = before["ThreadDepth"]
    return True


class _Follow:
    """After a rebuild, holes with an end condition get their depth worked out again."""

    def __init__(self):
        self.busy = False
        self._next = {}
        self._pending = {}
        self._opened = {}                               # document name -> document whose holes were looked at

    def slotDeletedDocument(self, doc):
        self._next.clear()
        self._pending.pop(doc.Name, None)
        self._opened.pop(doc.Name, None)
        _guarded(edits.forget, doc)

    def slotCommitTransaction(self, doc):
        _guarded(edits.committed, doc)

    def slotAbortTransaction(self, doc):
        _guarded(edits.cancelled, doc)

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
            signature = (tuple(normal), tuple(tuple(p) for p in pts), hole.Depth.Value, hole.Diameter.Value,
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

    def slotFinishRestoreDocument(self, doc):
        # FreeCAD gives a threaded hole its table's drill size back while the file opens. The signal comes 100 ms
        # after the file is open: a rebuild before that looks first (slotBeforeRecomputeDocument).
        if self._opened.get(doc.Name) is doc:
            return
        self._opened[doc.Name] = doc
        for hole in doc.findObjects("PartDesign::Hole"):
            touched = "Touched" in hole.State
            changed = False
            try:
                changed = _keep_first_size(hole)
            except Exception as error:
                App.Console.PrintLog("FreeCAD: thread size: %s\n" % error)
            if (_keep_drill(hole) or changed) and not touched:
                hole.purgeTouched()

    def slotUndoDocument(self, doc, undo=True):
        _guarded(edits.stepped, doc, undo)
        for hole in _custom_drills(doc):
            _keep_drill(hole)

    def slotRedoDocument(self, doc):
        self.slotUndoDocument(doc, False)

    def slotBeforeRecomputeDocument(self, doc):
        self.slotFinishRestoreDocument(doc)
        for hole in _custom_drills(doc):
            _keep_drill(hole)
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
        if App.GuiUp:
            # FreeCAD never sends slotFinishRestoreDocument to a Python observer
            from . import restorehook
            restorehook.on_restored(_follow.slotFinishRestoreDocument)
        from . import latepoints
        latepoints.watch()


def follow_up(doc):
    """A rebuild as soon as FreeCAD can do one."""
    if _follow is not None:
        _follow._defer(doc)


def restored(doc):
    if any(getattr(o, "HoleEnd", "") for o in doc.Objects if o.TypeId == "PartDesign::Hole"):
        _watch()
