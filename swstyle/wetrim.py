# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Trim/Extend (Weldments tab), on the FrameForge add-on.

Corner Type End Trim trims (and extends) structural member bodies to a face or plane, or to other
member bodies (Simple cut: to the face the member meets; Coped cut: to the member's shape). End
Miter, End Butt1 and End Butt2 join one body to one other body: both are extended to the corner and
mitered, or one runs through and the other butts against it.

The feature is Trim/Extend1 in the tree. Its trims are FrameForge trimmed profiles on the member
bodies; a cut at a plane uses a hidden Trim Plane object that follows its face, plane or members.
Bodies are referred to as "<structural member name>:<index>" (a further piece that Trim/Extend keeps of it: with
"/<Trim/Extend name>.<piece>" after it), so editing a Structural Member keeps
its trims (every Structural Member and Trim/Extend is rebuilt in tree order).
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

import json
import math
import os

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

from . import naming, paths, webodies, wepick, weplace, werebuild, wetrimkeep
from . import pmboxes

COMMAND = "SWStyle_WETrimExtend"
PREVIEW_PARAM = paths.PARAM_PATH + "/Weldments"
TITLE = "Trim/Extend"
LABEL = "Trim/Extend"
GROUP = "Trim/Extend"
CORNERS = ("End Trim", "End Miter", "End Butt1", "End Butt2")
BOUNDARY = ("Face / Plane", "Bodies")
CUTS = ("Simple cut", "Coped cut")
NOT_YET = "Not available: FrameForge has no equivalent yet"
TOL = 1e-6


def _weicon(name):
    from . import weprofile
    return weprofile.icon(name)



# ---------------------------------------------------------------- bodies
def is_trim_extend(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "TrimExtend"


def trim_extends(doc):
    return [o for o in doc.Objects if is_trim_extend(o)]


_LEAVING = []       # the features that are being deleted


def order(obj):
    """The place of a feature among the others. The weldment's part of a cut of the solid body stands where the cut does."""
    cut = getattr(obj, "CutFeature", None)
    return obj.ID if cut is None else cut.ID + 0.5


def chain(doc):
    """The weldment features that work on member bodies, in the order they were made: Trim/Extend, End Cap, Gusset, Weld
    Bead, Corner Management, Connection Element and its pattern, a cut (also one of the part's solid body: webodycut), a
    chamfer, Delete/Keep, Move/Copy and Combine.
    Not in the order of doc.Objects: an Undo puts what was deleted at the end of it, and an end cap was then built before
    the trim whose end it closes."""
    return sorted([o for o in doc.Objects
                   if o not in _LEAVING and type(getattr(o, "Proxy", None)).__name__ in (
                       "TrimExtend", "EndCap", "Gusset", "WeldBead", "CornerManagement", "ConnectionElement",
                       "ConnectionPattern", "WeldmentCut", "WeldmentChamfer", "WeldmentDelete", "WeldmentMove",
                       "WeldmentCombine", "WeldmentBodyCut")], key=order)


def _outputs(te):
    if getattr(te, "Suppressed", False):
        return {}
    try:
        return json.loads(te.Outputs or "{}")
    except Exception:
        return {}


def member_of(ref):
    """(member feature's name, number of its body) a body reference stands for."""
    name, k = ref.partition("/")[0].split(":")
    return name, int(k)


def refs_of(sm):
    """The references of a member feature's bodies, each with the further pieces and copies made of it (Trim/Extend,
    Combine, Move/Copy)."""
    if getattr(sm, "Suppressed", False):
        return []
    more = [r for te in chain(sm.Document) for r in _outputs(te) if "/" in r]
    out = []
    for k in range(len(sm.Bodies)):
        ref = "%s:%d" % (sm.Name, k)
        out += [ref] + [r for r in dict.fromkeys(more) if r.startswith(ref + "/")]
    return out


def member_tip(doc, ref):
    if "/" in ref:
        return None             # a further piece or a copy: there from the feature on that made it
    name, k = member_of(ref)
    sm = doc.getObject(name)
    if getattr(sm, "Suppressed", False):
        return None
    try:
        return sm.Bodies[k]
    except Exception:
        from . import weplates
        return weplates.whole(doc, name, k)


def current_tip(doc, ref, before=None, deleted=False):
    """The body's newest shape: the Structural Member's, or the last Trim/Extend's (or End Cap's) before `before`. None
    for a body that was deleted or used up; with deleted its last shape."""
    tip = member_tip(doc, ref)
    for te in chain(doc):
        if te is before:
            break
        name = _outputs(te).get(ref)
        if name == "" and not deleted:
            tip = None
        elif name and doc.getObject(name) is not None:
            tip = doc.getObject(name)
    return tip


MISSING = "**Missing**"


def label_of(doc, ref):
    """How a page's list names the body."""
    tip = current_tip(doc, ref)
    return tip.Label if tip is not None else MISSING


def ref_of(obj):
    """The body reference of a member body (any shape in its chain), else None: also for an end cap (weplates.ref_of)."""
    if obj is None:
        return None
    doc = obj.Document
    from . import wemember
    for sm in doc.Objects:
        if not wemember.is_structural_member(sm):
            continue
        for ref in refs_of(sm):
            if member_tip(doc, ref) is obj or current_tip(doc, ref) is obj:
                return ref
    for te in chain(doc):
        for ref, name in _outputs(te).items():
            if name == obj.Name:
                return ref if wemember.is_structural_member(doc.getObject(member_of(ref)[0])) else None
    # a body picked in the view can be another link of the member's chain (the corner trim FrameForge
    # made, or the bare profile under it): the member whose body grows from the same profile
    base = base_of(obj)
    if base is not None:
        for sm in doc.Objects:
            if not wemember.is_structural_member(sm):
                continue
            for k, b in enumerate(sm.Bodies):
                if base_of(b) is base:
                    return "%s:%d" % (sm.Name, k)
    return None


def base_of(obj):
    """The FrameForge Profile under a trimmed body."""
    while obj is not None and not hasattr(obj, "Target"):
        obj = getattr(obj, "TrimmedBody", None)
    return obj


def moved(obj):
    """How Move/Copy Body moved a member body from where its profile stands."""
    place = App.Placement()
    while obj is not None and not hasattr(obj, "Target"):
        if hasattr(obj, "MovedBy"):
            place = place.multiply(obj.Proxy.step(obj))
        obj = getattr(obj, "TrimmedBody", None)
    return place


def line_of(base):
    edge = weplace.path_edge(base)
    return edge.Vertexes[0].Point, edge.Vertexes[-1].Point


def line_at(body):
    """The ends of a member body's path, where Move/Copy Body took it."""
    place = moved(body)
    a, b = line_of(base_of(body))
    return place.multVec(a), place.multVec(b)


def whole(body):
    """The shape of a member body before all trims and cuts, where Move/Copy Body took it."""
    return weplace.placed(base_of(body).Shape, moved(body))


def _margin(base):
    return 2 * max(getattr(base, "ProfileWidth", 0.0), getattr(base, "ProfileHeight", 0.0), 1.0)


def _copied(base):
    """Whether a member on this profile was mirrored or patterned, or is in pieces. A copy keeps the member's shape from
    before a later trim (wecopies), and a piece its own ends, but the profile under them is the same one."""
    from . import wecopies
    doc = base.Document
    if any("/" in ref and base_of(member_tip(doc, ref.partition("/")[0])) is base for te in chain(doc) for ref in _outputs(te)):
        return True
    for o, link in wecopies.copies(doc):
        if wecopies.is_body(o):
            ref = getattr(o, wecopies.MEMBER, "")
            if base_of(getattr(o, link)) is base or ref and base_of(member_tip(doc, ref)) is base:
                return True
    return False


def _extend(body, end, length, created, exact=True):
    """Lengthens a member at an end (0 start, 1 end) to at least length past its path. Returns the body to go on with.
    exact False: in older files its copies grew with it."""
    base = base_of(body)
    if webodies.shared(base) or exact and _copied(base):
        longer = webodies.lengthen(body, end, length)
        created.append(longer)
        return longer
    prop = "OffsetA" if end == 1 else "OffsetB"     # FrameForge: OffsetA = path end, OffsetB = start
    if getattr(base, prop) < length - TOL:
        setattr(base, prop, length)
        werebuild.recompute(body.Document, [base])
    return body


def _shorter(body, longer, end, old, created):
    """Takes back what _extend did to body, whose offset at that end was old. Returns the body to go on with."""
    if longer is not body:
        created.remove(longer)
        body.Document.removeObject(longer.Name)
    else:
        setattr(base_of(body), "OffsetA" if end == 1 else "OffsetB", old)
    werebuild.recompute(body.Document)
    return body


def _through(body, end, length, other, created):
    """Lengthens body at an end so that a coped cut at the body other goes right through it. A member that is wider than
    other stays in one piece there, and the extra length with it: that one goes only as far as the two paths meet."""
    base = base_of(body)
    p0, p1 = line_at(body)
    e, u = (p1, (p1 - p0).normalize()) if end == 1 else (p0, (p0 - p1).normalize())

    def along(shape):
        return [(v.Point - e).dot(u) for v in shape.Vertexes]
    old = float(getattr(base, "OffsetA" if end == 1 else "OffsetB", 0) or 0)
    had = max(along(body.Shape))
    longer = _extend(body, end, length, created)
    werebuild.recompute(body.Document)      # its cuts made so far
    far = max(along(longer.Shape))
    if far < had + TOL:
        return longer
    left = longer.Shape.cut(other.Shape).Solids
    if left and max(along(min(left, key=lambda s: min(along(s))))) < far - TOL:
        return longer                       # the extra length falls off
    want = 0.0
    if base_of(other) is not None:
        p = closest(p0, p1, *line_at(other))
        want = max(0.0, (p - e).dot(u)) if p is not None else 0.0
    body = _shorter(body, longer, end, old, created)
    if want > TOL:
        body = _extend(body, end, want, created)
    werebuild.recompute(body.Document)
    return body


def closest(a0, a1, b0, b1):
    """The point midway between the closest points of two lines (None when parallel)."""
    d1, d2 = a1 - a0, b1 - b0
    w = a0 - b0
    a, b, c, d, e = d1.dot(d1), d1.dot(d2), d2.dot(d2), d1.dot(w), d2.dot(w)
    den = a * c - b * b
    if abs(den) < 1e-12 * a * c:
        return None
    s = (b * e - c * d) / den
    t = (a * e - b * d) / den
    return (a0 + d1 * s + b0 + d2 * t) * 0.5


def _crosses(body, plane):
    """True when the trim plane cuts through the body (else FrameForge has nothing to cut)."""
    try:
        f = plane.Shape.Faces[0]
        n, p = f.normalAt(0, 0), f.Vertexes[0].Point
        # a round end has one vertex only, and that can lie on the near side of a plane that cuts the end
        d = [(q - p).dot(n) for e in body.Shape.Edges for q in e.discretize(24)]
        return min(d) < -TOL and max(d) > TOL
    except Exception:
        return False


def _meets(shape, other):
    """True when shape and the body other share volume (FrameForge's Perfect fit needs a cut)."""
    try:
        return shape.common(other.Shape).Volume > 1e-6
    except Exception:
        return False


def _clear_of(body, other, gap):
    """Whether a member's body stands clear of the body other, the weld gap between them."""
    return not _meets(body.Shape, other) and (gap < TOL or body.Shape.distToShape(other.Shape)[0] > gap - TOL)


def _meets_on_path(body, other, end):
    """True when body's path, going to its end (0 start, 1 end), runs into one of other's faces itself (not
    only into a face's infinite plane)."""
    if base_of(body) is None or other is None:
        return False
    p0, p1 = line_at(body)
    start, u = (p0, (p1 - p0).normalize()) if end == 1 else (p1, (p0 - p1).normalize())
    try:
        return bool(_hits(other.Shape, start, u, True))
    except Exception:
        return False


def _near_end(p0, p1, point):
    return 1 if (p1 - point).Length < (p0 - point).Length else 0


def _line_through(p0, p1, shape):
    """Where the line of the path p0 to p1 goes through shape's faces, as lengths from p0."""
    u = (p1 - p0).normalize()
    middle = shape.BoundBox.Center
    back = shape.BoundBox.DiagonalLength + (middle - p0).Length + 1.0
    start = p0 - u * back           # the whole line: a path that ends inside a tube goes out through its wall
    return [t - back for t, _f in _hits(shape, start, u, True)] or \
        [t - back for t in wetrimkeep._round_hits(shape, start, u, 2 * back)]


def _in_leg(p, u, shape):
    """Whether p lies in the leg of shape that the line through p along u meets first, in a tube's hollow too. The space
    between two legs of a bent or merged member, or in the middle of a merged frame, is not in it."""
    if shape.isInside(p, TOL, True):
        return True
    reach = shape.BoundBox.DiagonalLength + (shape.BoundBox.Center - p).Length + 1.0
    wall = None
    for way in (u, -u):
        near = [t for t, _f in _hits(shape, p, way, True)] or wetrimkeep._round_hits(shape, p, way, reach)
        if not near:
            return False
        if wall is None or min(near) < wall[0]:
            wall = min(near), p + way * min(near)
    axis = _leg_axis(shape, wall[1])
    across = u - axis * u.dot(axis)
    if across.Length < 1e-3:
        return False
    across = across.normalize() * reach
    rays = [Part.makeLine(p, p + across), Part.makeLine(p, p - across)]
    return any(all(ray.distToShape(wire)[0] < 1e-3 for ray in rays) for wire in shape.slice(axis, axis.dot(p)))


def _leg_axis(shape, at):
    """Which way a member goes along at a point of its walls: the direction of that leg of a bent or merged one."""
    face = min(shape.Faces, key=lambda f: f.distToShape(Part.Vertex(at))[0])
    kind = face.Surface.TypeId
    turn = face.ParameterRange[1] - face.ParameterRange[0]
    if kind == "Part::GeomCylinder" and turn > 2 * math.pi - 1e-3:      # a straight pipe
        axis = face.Surface.Axis
    elif kind == "Part::GeomToroid":
        axis = face.Surface.Axis.cross(at - face.Surface.Center)
    else:
        # a member's walls are longest along it: also the round ones of a square tube on an arc, or at its corners
        edge = max(face.Edges, key=lambda e: e.Length)
        axis = edge.tangentAt(edge.Curve.parameter(at))
    return App.Vector(axis).normalize()


def _bent(body):
    """Whether a member body is bent (its path is an arc) or merged of several: it has no one direction then."""
    while body is not None and not hasattr(body, "Target"):
        if getattr(body, "Merged", False) or type(getattr(body, "Proxy", None)).__name__ == "ArcMember":
            return True
        body = getattr(body, "TrimmedBody", None)
    return False


def _leg_plane(tp, start, u):
    """(point, normal) of the flat side at which a member that comes from start along u stops at a round wall of a bent
    or merged one: along the leg it meets there, and clear of it. None when the wall it meets first is flat, or none is."""
    from . import wemember
    shape = tp.Body.Shape
    reach = shape.BoundBox.DiagonalLength + (shape.BoundBox.Center - start).Length + 1.0
    at = [t for t in wetrimkeep._round_hits(shape, start, u, reach) if t > TOL]
    if not at:
        return None
    t = min(at)
    if any(abs(x - t) < 1e-3 for x, _f in _hits(shape, start, u, True)):
        return None
    p = start + u * t
    axis = _leg_axis(shape, p)
    n = wemember.square_to(-u, axis)
    wires = shape.slice(axis, axis.dot(p))
    if not wires:
        return None
    wire = min(wires, key=lambda w: w.distToShape(Part.Vertex(p))[0])
    p = p + n * wemember.farthest(wire, p, n)
    try:            # in the bow the wall comes nearer beside the path
        size = Part.Vertex(start + u * t)
        for part in whole(tp.Trimmed).common(shape).Solids:
            if part.distToShape(size)[0] < _margin(base_of(tp.Trimmed)):
                p = p + n * max(0.0, wemember.farthest(part, p, n))
    except Exception as _fw_err:
        _fw_log("wetrim.py:leg-plane", _fw_err)
    return p, n


def _end_inside(p0, p1, shape):
    """The end (0 start, 1 end) of the path p0 to p1 that lies in the body shape, in a tube's hollow too; None when none or
    both do."""
    at = _line_through(p0, p1, shape)
    u = (p1 - p0).normalize()
    inside = [bool(at) and min(at) + TOL < x < max(at) - TOL and _in_leg(p, u, shape)
              for x, p in ((0.0, p0), ((p1 - p0).Length, p1))]
    return None if inside[0] == inside[1] else int(inside[1])


def _end_at(p0, p1, other):
    """The end (0 start, 1 end) of the path p0 to p1 that meets the body other: the one in it, else the end nearer to where
    the path's line goes through it, else the end nearer to the body itself. (The middle of a long beam says nothing: a
    slanted brace that meets it near one end can have its free end closer to it.)"""
    shape = other.Shape
    length = (p1 - p0).Length
    middle = shape.BoundBox.Center
    try:
        end = _end_inside(p0, p1, shape)
        if end is not None:             # (the free end of a short brace can be nearer to the beam's face than the other)
            return end
        at = _line_through(p0, p1, shape)
        if at:
            t = min(at, key=lambda x: min(abs(x), abs(x - length)))
            if abs(abs(t) - abs(t - length)) > TOL:
                return 1 if abs(t - length) < abs(t) else 0
        far = [shape.distToShape(Part.Vertex(p))[0] for p in (p0, p1)]
        if abs(far[0] - far[1]) > TOL:
            return 1 if far[1] < far[0] else 0
    except Exception as _fw_err:
        _fw_log("wetrim.py:end-at", _fw_err)
    return _near_end(p0, p1, middle)


# ---------------------------------------------------------------- the trim plane
class TrimPlane:
    """A planar face the trims cut at. Kind plane: a face or plane (Source); miter: the bisector of
    members A and B at their corner; near/far: the face of Body the member Trimmed meets first/last
    going to its End; contact: square to Trimmed where its profile first touches that near face (Corner
    Management's First contact; first: the same in older files); far side: far, and never the tapered inner face of a
    channel's flange; side, side contact: at the side of Body that
    looks at Trimmed, whether its path meets it or not; touch: square to Trimmed where it first touches Body."""

    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyString", "Kind", GROUP, "plane, miter, near or far")
        add("App::PropertyLinkSubGlobal", "Source", GROUP, "Face or plane")
        add("App::PropertyLink", "A", GROUP, "First member (miter)")
        add("App::PropertyLink", "B", GROUP, "Second member (miter)")
        add("App::PropertyLink", "Body", GROUP, "Boundary body (near, far)")
        add("App::PropertyLink", "Trimmed", GROUP, "Trimmed member (near, far)")
        add("App::PropertyInteger", "End", GROUP, "Trimmed member's end: 0 start, 1 end")
        add("App::PropertyBool", "Unbounded", GROUP, "The face counts as infinite (allow extension)")
        add("App::PropertyDistance", "Offset", GROUP, "endface: distance in from the end face")
        add("App::PropertyDistance", "Gap", GROUP, "Weld gap: the plane moves this far back into Keep")
        add("App::PropertyLink", "Keep", GROUP, "The member the gap leaves room on (it is trimmed shorter)")
        add("App::PropertyString", "Stays", GROUP, "Side of Keep's path that is kept: Start, End, or empty for the longer")
        add("App::PropertyBool", "Flush", GROUP, "miter: Full Flush, through the profiles' corners")
        add("App::PropertyBool", "UseThrough", GROUP, "miter: the plane passes through Through, not the corner")
        add("App::PropertyVector", "Through", GROUP, "miter: a point the miter plane passes through (Complex corner)")
        add("App::PropertyBool", "Whole", GROUP, "near: Body as it was before its trims")
        add("App::PropertyBool", "Legs", GROUP, "near: at the leg of a bent or merged Body that the path meets")
        add("App::PropertyBool", "Touch", GROUP, "contact: no farther in than where Trimmed itself touches Body")
        obj.Proxy = self

    def execute(self, obj):
        plane = plane_of(obj)
        if plane is None:
            raise RuntimeError("Trim/Extend: no trimming plane")
        point, normal = plane
        gap = float(getattr(obj, "Gap", 0) or 0)
        keep = getattr(obj, "Keep", None)
        if gap > TOL and base_of(keep) is not None:
            k0, k1 = line_at(keep)
            far = k0 if (k0 - point).Length > (k1 - point).Length else k1     # the kept end of the member
            far = {"Start": k0, "End": k1}.get(getattr(obj, "Stays", ""), far)
            point = point + normal * (gap if normal.dot(far - point) > 0 else -gap)
        size = 1000.0
        x = normal.cross(App.Vector(0, 0, 1))
        if x.Length < 1e-6:
            x = normal.cross(App.Vector(1, 0, 0))
        x.normalize()
        y = normal.cross(x)
        corner = point - x * (size / 2) - y * (size / 2)
        obj.Shape = Part.Face(Part.makePolygon([corner, corner + x * size, corner + x * size + y * size,
                                                corner + y * size, corner]))

    def dumps(self):
        return None

    def loads(self, state):
        return None


def source_plane(obj, sub):
    """(point, normal) of a planar face or a plane, in the document's coordinates."""
    if obj is None:
        return None
    if obj.TypeId == "App::Plane" or (not sub and not hasattr(obj, "Shape")):
        pl = obj.getGlobalPlacement()
        return pl.Base, pl.Rotation.multVec(App.Vector(0, 0, 1))
    shape = obj.getSubObject(sub) if sub else obj.Shape
    faces = shape.Faces if shape is not None else []
    if not faces or faces[0].Surface.TypeId != "Part::GeomPlane":
        return None
    f = weplace.placed(faces[0], weplace.source_place(obj))
    return f.CenterOfMass if f.Vertexes else f.Surface.Position, f.normalAt(0, 0)


def _endless(obj, sub):
    """True for a reference plane: its face has no edge, so FreeCAD 26.3 gives it a middle at -5e99."""
    shape = obj.getSubObject(sub) if sub else getattr(obj, "Shape", None)
    return obj.TypeId != "App::Plane" and shape is not None and not shape.isNull() and not shape.Vertexes


def _touching(tp, start, u, plane):
    """A square cut (point, normal) moved out to where the member itself first touches the body, when the face it was
    measured at ends before that: the endless plane of a mitred end nearly along the path took 170 mm off a pipe. None
    when the path meets a face's plane only and the member touches nothing."""
    if not getattr(tp, "Touch", False):
        return plane
    points = [q for e in tp.Trimmed.Shape.common(tp.Body.Shape).Edges for q in e.discretize(12)]
    if not points:
        return plane if tp.Kind.startswith("side") else None
    t = min((q - start).dot(u) for q in points)
    return (start + u * t, plane[1]) if t > (plane[0] - start).dot(u) + 0.01 else plane


def _hits(shape, start, u, bounded):
    """(t, face) for the planar faces of shape across the line start + t u, t > 0."""
    out = []
    for f in shape.Faces:
        if f.Surface.TypeId != "Part::GeomPlane":
            continue
        n = f.normalAt(0, 0)
        if abs(n.dot(u)) < 0.1:         # 0.3 missed a brace at 17 degrees meeting a rail's top face (wf gate frame)
            continue
        t = (f.CenterOfMass - start).dot(n) / u.dot(n)
        if t <= TOL:
            continue
        if bounded:
            p = start + u * t
            bb = f.BoundBox
            bb.enlarge(1e-3)
            if not bb.isInside(p) or f.distToShape(Part.Vertex(p))[0] > 1e-3:
                continue
        out.append((t, f))
    return sorted(out, key=lambda x: x[0])


def _nearest_side(tp, start, u, else_):
    """The outer face of tp's member, its ends too, at which the trimmed one, coming from start along u, loses the
    least, its profile's far corner counted. (Beside a member that ends there, its long side cut 200 mm off one that
    leaves it at 20 degrees.)"""
    from . import wemember
    best, shape = None, tp.Body.Shape
    for f in shape.Faces:
        if f.Surface.TypeId != "Part::GeomPlane":
            continue
        n, p = f.normalAt(0, 0), f.CenterOfMass
        n = -n if n.dot(u) > 0 else n
        if n.dot(u) > -0.1 or wemember.farthest(shape, p, n) > 0.01:
            continue
        t = (_square_at(tp, start, u, p, n)[0] - start).dot(u)
        if best is None or t > best[0] + 1e-6:
            best = t, f
    return best[1] if best else else_


def _outside_face(shape, point, way, axis):
    """The outer side face of a member that looks along way (wemember._outer_face), but none that has a part of the
    member in front of it: the flanges of a channel are tapered inside, and at a slanted corner such an inner face can
    look that way more than the outer one."""
    from . import wemember

    def outside(f):
        n = f.normalAt(0, 0)
        n = n if n.dot(way) > 0 else -n
        return wemember.farthest(shape, f.CenterOfMass, n) < 0.01
    faces = Part.makeCompound([f for f in shape.Faces if f.Surface.TypeId == "Part::GeomPlane" and outside(f)])
    name = wemember._outer_face(faces, point, way, axis)
    return faces.getElement(name) if name else shape.getElement(wemember._outer_face(shape, point, way, axis))


def _lean(body, start, n, u):
    """How much farther than body's path, going along u from start, its profile goes to a plane with the normal n."""
    from . import wemember
    across = n - u * n.dot(u)
    if across.Length < 1e-9:
        return 0.0
    tilt = across.Length / abs(n.dot(u))
    across = across.normalize() * (-1.0 if n.dot(u) > 0 else 1.0)
    return tilt * wemember.farthest(whole(body), start, across)


def _square_at(tp, start, u, p, n):
    """The plane across the path where tp's trimmed member, coming from start along u, first touches the plane at p
    with the normal n. (Full contact goes along that plane.)"""
    from . import wemember
    n = -n if n.dot(u) > 0 else n           # towards the member
    down = -n.dot(u)
    t = (start - p).dot(n) / down           # where the path itself meets the plane
    across = -n - u * down
    if across.Length > 1e-9:
        tilt = across.Length / down
        t -= tilt * wemember.farthest(whole(tp.Trimmed), start, across.normalize())
    return start + u * t, -u


def plane_of(tp):
    kind = tp.Kind
    if kind == "plane":
        src = tp.Source
        if not src:
            return None
        return source_plane(src[0], src[1][0] if src[1] else "")
    if kind == "miter":
        if base_of(tp.A) is None or base_of(tp.B) is None:
            return None
        a0, a1 = line_at(tp.A)
        b0, b1 = line_at(tp.B)
        p = closest(a0, a1, b0, b1)
        if p is None:
            return None
        ua = ((a0 if (a0 - p).Length > (a1 - p).Length else a1) - p).normalize()
        ub = ((b0 if (b0 - p).Length > (b1 - p).Length else b1) - p).normalize()
        if getattr(tp, "Flush", False):
            found = wetrimkeep.flush_plane(tp.A, tp.B, p, ua, ub)
            if found is not None:
                return found[0], found[1]
        n = ua - ub
        if n.Length < 1e-9:
            return None
        if getattr(tp, "UseThrough", False):
            p = App.Vector(tp.Through)          # SolidWorks 2025: a complex corner's miter through a picked point
        return p, n.normalize()
    if kind == "endface":
        f, u = end_face(tp.Body, tp.End)
        if f is None:
            return None
        n = f.normalAt(0, 0)
        if n.dot(u) < 0:
            n = -n
        return f.CenterOfMass - n * float(getattr(tp, "Offset", 0)), n
    if kind in ("near", "first", "contact", "far", "far side", "side", "side contact", "touch"):
        if base_of(tp.Trimmed) is None or tp.Body is None:
            return None
        p0, p1 = line_at(tp.Trimmed)
        start, end = (p0, p1) if tp.End == 1 else (p1, p0)
        u = (end - start).normalize()
        if kind == "touch":                 # not where the member is inside Body from its start on
            p, n = _touching(tp, start, u, (start, -u)) or (start, -u)
            return (p, n) if (p - start).dot(u) > 0.01 else None
        from . import wemember
        legs = kind in ("near", "contact") and getattr(tp, "Legs", False) and _bent(tp.Body)
        if legs:
            found = _leg_plane(tp, start, u)
            if found is not None:
                return _touching(tp, start, u, _square_at(tp, start, u, *found)) if kind == "contact" else found
        member = base_of(tp.Body) is not None
        side = whole(tp.Body) if member else tp.Body.Shape      # its whole length: a mitred end is not one of its sides
        axis = None
        if member:
            q0, q1 = line_at(tp.Body)
            axis = q1 - q0
        if kind in ("far", "far side"):     # the outer face across the path (End Butt's through member)
            name = wemember._outer_face(side, start, u, axis)
            if name is None:                # a round member: flat at its far side
                d = wemember.square_to(u, axis)
                return start + d * wemember.farthest(side, start, d), d
            f = _outside_face(side, start, u, axis) if kind == "far side" else side.getElement(name)
            return f.CenterOfMass, f.normalAt(0, 0)
        if not legs and wemember._outer_face(side, start, u, axis) is None:
            # a round member has no flat side to stop at: flat on the side that the path comes from
            d = wemember.square_to(-u, axis)
            p = start + d * wemember.farthest(side, start, d)
            return _square_at(tp, start, u, p, d) if kind.endswith("contact") else (p, d)
        if kind.startswith("side"):         # the outer face that looks at the trimmed member, met by its path or not
            f = _nearest_side(tp, start, u, _outside_face(side, start, -u, axis))
            p, n = f.CenterOfMass, f.normalAt(0, 0)
            if abs(n.dot(u)) < 0.1:
                return None
            return _touching(tp, start, u, _square_at(tp, start, u, p, n)) if kind == "side contact" else (p, n)
        # a face the path really goes through comes first; the faces' infinite planes only when it meets
        # none (Allow extension). Taken unbounded first, the mitred top face of a leg (at 45 degrees) cut a
        # crossbar halfway along (pkg123 weld session: 230..500 instead of 20..380)
        body = side if getattr(tp, "Whole", False) else tp.Body.Shape
        hits = _hits(body, start, u, True)
        if not hits and tp.Unbounded:
            hits = _hits(body, start, u, False)
        if not hits:
            return None
        t, f = hits[0]
        n = f.normalAt(0, 0)
        # a tube's outer wall before its inner one: the path can slip past the outer face (beside a mitred
        # end) and first meet the inner wall, which left the brace inside the post (wf gate frame diagonal)
        for t2, f2 in _hits(body, start, u, False):
            if t2 < t - TOL and abs(abs(f2.normalAt(0, 0).dot(n)) - 1) < 1e-6:
                t, f = t2, f2
                break
        n = f.normalAt(0, 0)
        if kind == "contact":
            return _touching(tp, start, u, _square_at(tp, start, u, start + u * t, n))
        if kind == "first":                 # a corner stored before: a few tenths off for a round profile
            # each point r of the profile (across the path) meets the face at t - r.n / u.n
            pts = [q for e in whole(tp.Trimmed).Edges for q in e.discretize(8)]       # round profiles have few vertexes
            rs = [(q - start) - u * (q - start).dot(u) for q in pts]
            t = min([t - r.dot(n) / u.dot(n) for r in rs] or [t])
            return start + u * t, u
        return start + u * t, n
    return None


def end_face(body, end):
    """(the planar face at a member body's end, the path's outward direction there)."""
    if base_of(body) is None:
        return None, None
    p0, p1 = line_at(body)
    e, u = (p1, (p1 - p0).normalize()) if end == 1 else (p0, (p0 - p1).normalize())
    best, best_d = None, None
    for f in body.Shape.Faces:
        if f.Surface.TypeId != "Part::GeomPlane" or abs(f.normalAt(0, 0).dot(u)) < 0.3:
            continue
        d = (f.CenterOfMass - e).dot(u)
        if best_d is None or d > best_d + TOL or (abs(d - best_d) <= TOL and f.Area > best.Area):
            best, best_d = f, d
    return best, u


def _trim_plane(doc, kind, **links):
    obj = doc.addObject("Part::FeaturePython", "TrimPlane")
    TrimPlane(obj)
    obj.Kind = kind
    for k, v in links.items():
        setattr(obj, k, v)
    if App.GuiUp:
        obj.ViewObject.Proxy = 0
        obj.ViewObject.Visibility = False
    return obj


def _trim(doc, body, boundary, kind="End Trim", cut="Simple fit", stays="", beside=True):
    """beside False: as an older file was trimmed, see weprofile._beside."""
    from . import wemember
    obj = wemember._trim(doc, body, boundary, kind, cut)
    obj.Beside = beside
    if stays:
        obj.addProperty("App::PropertyString", "KeepSide", "TrimmedProfile", "The side of the path that is kept")
        obj.KeepSide = stays
    return obj


# ---------------------------------------------------------------- the feature
class TrimExtend:
    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyString", "CornerType", GROUP, "End Trim, End Miter, End Butt1 or End Butt2")
        add("App::PropertyString", "Trimmed", GROUP, "Bodies to be trimmed (JSON)")
        add("App::PropertyString", "BoundaryType", GROUP, "Face / Plane or Bodies")
        add("App::PropertyString", "Boundary", GROUP, "Trimming boundary (JSON)")
        add("App::PropertyBool", "ExtendTrimmed", GROUP, "Allow extension of the trimmed bodies")
        add("App::PropertyBool", "ExtendBoundary", GROUP, "Allow extension of the trimming boundary")
        add("App::PropertyString", "Cut", GROUP, "Simple cut or Coped cut")
        add("App::PropertyLinkList", "Created", GROUP, "Objects made by this feature")
        add("App::PropertyString", "Outputs", GROUP, "Newest shape of each trimmed body (JSON)")
        _gap_props(obj)
        _by_path(obj)
        for name in ("Trimmed", "Boundary", "Created", "Outputs"):
            obj.setEditorMode(name, 2)
        obj.CornerType = "End Trim"
        obj.BoundaryType = "Face / Plane"
        obj.ExtendTrimmed = True
        obj.ExtendBoundary = True
        obj.Cut = "Simple cut"
        obj.Trimmed = obj.Boundary = "[]"
        obj.Outputs = "{}"
        obj.Proxy = self

    def execute(self, obj):
        werebuild.check(obj)
        from . import wemember
        if getattr(obj, "Failed", "") and not wemember.refreshing():
            raise RuntimeError(obj.Failed)

    def onDocumentRestored(self, obj):
        wepick.restored(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _load(text, default):
    try:
        return json.loads(text or "")
    except Exception:
        return default


def clear(te):
    """Takes out what a feature (or a member feature that is deleted) has made."""
    from . import weattach
    doc = te.Document
    weattach.hold(doc)
    member = "Members" in te.PropertiesList
    if member:
        clear_all(doc)
    for o in reversed(list(te.Members if member else te.Created)):
        try:
            doc.removeObject(o.Name)
        except Exception as _fw_err:
            _fw_log("wetrim.py:426", _fw_err)
    if not member:
        te.Created = []
        te.Outputs = "{}"


def clear_all(doc):
    for te in reversed(chain(doc)):
        clear(te)


def _by_path(obj):
    """From now on obj's trims take the end that meets the boundary. One saved before keeps the end it took until
    something is changed on its page."""
    if "EndByPath" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "EndByPath", GROUP, "Trim the end that meets the boundary body")
        obj.setEditorMode("EndByPath", 2)
        obj.EndByPath = True
    if "Failed" not in obj.PropertiesList:          # bent members: without it an older trim leaves them, as it did
        obj.addProperty("App::PropertyString", "Failed", GROUP, "Why a member can't be trimmed")
        obj.setEditorMode("Failed", 2)


def _gap_props(obj):
    if "WeldGap" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "WeldGap", GROUP, "Weld gap: leave a gap at the trim")
        obj.addProperty("App::PropertyDistance", "TrimGap", GROUP, "Weld gap size")
        obj.TrimGap = 1.0
    wetrimkeep.add_props(obj, GROUP)


def build(te):
    """Makes te's trims on the bodies' current shapes."""
    doc = te.Document
    _gap_props(te)
    trimmed = _load(te.Trimmed, [])
    boundary = _load(te.Boundary, [])
    created, outputs = [], {}

    def tip(ref):
        return doc.getObject(outputs[ref]) if ref in outputs else current_tip(doc, ref, te)

    def add(ref, obj):
        created.append(obj)
        outputs[ref] = obj.Name

    apply(doc, tip, add, created, te.CornerType, trimmed, boundary, te.ExtendTrimmed, te.ExtendBoundary, te.Cut,
          gap=float(te.TrimGap) if te.WeldGap else 0.0, keep=wetrimkeep.chosen(te),
          flush=te.MiterTrim == wetrimkeep.MITERS[1], owner=te.Name,
          exact=bool(getattr(te, "EndByPath", False)))
    if "Failed" in te.PropertiesList:
        from . import wearctrim
        failed = wearctrim.build(te, tip, add, created, trimmed, boundary, float(te.TrimGap) if te.WeldGap else 0.0)
        if te.Failed != failed:
            te.Failed = failed
    te.Created = created
    te.Outputs = json.dumps(outputs)
    if App.GuiUp:
        for o in created:
            try:
                o.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("wetrim.py:467", _fw_err)


def apply(doc, tip, add, created, corner, trimmed, boundary, extend_trimmed=True, extend_boundary=True,
          cut="Simple cut", ends=None, butt_cut="Simple cut", gap=0.0, contact="Full contact", through=None,
          keep=None, flush=False, owner="", exact=True):
    """Trims the bodies trimmed (refs) at a corner: End Trim to faces, planes or bodies (boundary), or
    End Miter / End Butt1 / End Butt2 with the first boundary body. tip(ref) gives a body's newest shape,
    add(ref, obj) records a trim; helper objects go in created. ends ({ref: 0 or 1}) says which end of a body
    an End Trim cuts (else the end that meets the boundary body; exact False: the end nearer its middle);
    butt_cut "Coped cut" fits End Butt's butting member to the other's shape; gap (Weld gap) leaves that much room
    before the boundary (split between the two at a miter); contact "First contact" cuts a planar trim square to the
    member where it first touches the other (else flush with its face). exact False: as older files were trimmed, see _end_at,
    _square_at, _through and clear below. keep ({ref: [piece, pieces]}) is the piece an End Trim leaves of a member its boundaries divide, or
    [[pieces], pieces]: each piece after the first is a body of its own, named by owner; flush makes End Miter go
    through the corners of the two profiles.
    Shared by Trim/Extend and Corner Management."""
    near = ("contact" if exact else "first") if contact == "First contact" else "near"
    if corner == "End Trim":
        def clear(ref, end_for):
            """A member whose path slips past a boundary body can still have its corner inside it (beside a cut at
            another one, or at a mitre): cut that off along the side of the boundary body that looks at it. A coped
            member can reach into one it stood clear of, once it was made longer for the next one: coped there too."""
            for b in boundary:
                body, other = tip(ref), tip(b["ref"]) if b.get("kind") == "body" and b["ref"] != ref else None
                if base_of(body) is None or other is None or base_of(other) is None and not _bent(other) or \
                        _clear_of(body, other, gap):
                    continue
                # an arc has no one side to cut along, nor has a merged member at another leg than its first one
                sides = () if _bent(other) and (base_of(other) is None or not _meets(body.Shape, base_of(other))) else \
                    ("side contact" if near == "contact" else "side",)
                if cut == "Coped cut":
                    if _meets(body.Shape, other):
                        add(ref, _trim(doc, body, [(other, ["Face1"])], "End Trim", "Perfect fit"))
                        werebuild.recompute(doc)
                    continue
                end = end_for(ref, body, *line_at(body), other)
                stays = "Start" if end == 1 else "End"
                # touch: what a cut along the side leaves inside the other member goes with a square one
                for kind in sides + ("touch",):
                    if kind == "touch" and not _meets(body.Shape, other):
                        break
                    tp = _trim_plane(doc, kind, Body=other, Trimmed=body, End=end,
                                     Unbounded=True, Gap=gap, Keep=body, Stays=stays, Touch=True)
                    if plane_of(tp) is None:
                        doc.removeObject(tp.Name)
                        continue
                    created.append(tp)
                    werebuild.recompute(doc)
                    if _crosses(body, tp):
                        add(ref, _trim(doc, body, [(tp, ["Face1"])], "End Trim", "Simple fit", stays))
                        werebuild.recompute(doc)
                        body = tip(ref)

        def end_for(ref, body, p0, p1, other):
            end = (ends or {}).get(ref)
            if end is not None:
                return end
            return _end_at(p0, p1, other) if exact else _near_end(p0, p1, other.Shape.BoundBox.Center)
        for ref in trimmed:
            # SolidWorks: a member ends at the boundary bodies it runs into. A boundary body it only reaches
            # through a face's extended plane counts only when nothing at that end is really met (else a
            # crossmember between two posts was cut by the mitred ends of the top and bottom rails:
            # 230..570 instead of 20..780, and a diagonal brace cut at mid-length)
            met = set()
            body0 = tip(ref)
            base0 = base_of(body0)
            if base0 is not None:
                q0, q1 = line_at(body0)
                for b in boundary:
                    if b.get("kind") == "body" and b["ref"] != ref:
                        other = tip(b["ref"])
                        if other is not None:
                            e = end_for(ref, body0, q0, q1, other)
                            if _meets_on_path(body0, other, e):
                                met.add(e)
            pieces = wetrimkeep.divide(doc, body0, ref, boundary, tip) if (keep or {}).get(ref) and base0 else None
            sides = wetrimkeep.ends(keep, ref, pieces[4]) if pieces else []
            cut_at = set()          # the ends that have a cut at another boundary body
            for out, side, j, b in [(ref if not n else "%s/%s.%d" % (ref, owner, n), side, j, b)
                                    for n, side in sides or [(0, {})] for j, b in enumerate(boundary)]:
                body = tip(out) or body0
                base = base_of(body)
                if body is None or base is None:
                    continue
                p0, p1 = line_at(body)
                stays = {1: "Start", 0: "End"}.get(side.get(j), "")     # the side of the path that is kept
                if b.get("kind") == "body":
                    other = tip(b["ref"])
                    if other is None or b["ref"] == ref:
                        continue
                    end = side[j] if j in side else end_for(ref, body, p0, p1, other)
                    if j not in side and end in met and not _meets_on_path(body, other, end) and \
                            not (exact and cut == "Coped cut" and _meets(body.Shape, other)):
                        continue
                    if exact and j not in side and (out, end) in cut_at and (cut != "Coped cut" or _clear_of(body, other, gap)):
                        # what is left of it stands clear, or clear() below cuts it. (Its path went through where the other
                        # body was before its own trim, and 170 mm more came off)
                        continue
                    was, old = body, float(getattr(base, "OffsetA" if end == 1 else "OffsetB", 0) or 0)
                    if extend_trimmed:
                        u = ((p1 - p0) if end == 1 else (p0 - p1)).normalize()
                        e = p1 if end == 1 else p0
                        box = other.Shape.BoundBox
                        far = [box.getPoint(k) for k in range(8)] if exact and _bent(other) else \
                            [v.Point for v in other.Shape.Vertexes]         # (a bow goes on past its corners)
                        reach = max((q - e).dot(u) for q in far)
                        if reach > 0:
                            body = _through(body, end, reach + _margin(base), other, created) \
                                if exact and cut == "Coped cut" else _extend(body, end, reach + _margin(base), created, exact)
                    if cut == "Coped cut":
                        if _meets(whole(body), other):
                            add(out, _trim(doc, body, [(other, ["Face1"])], "End Trim", "Perfect fit", stays))
                            cut_at.add((out, end))
                            if exact:
                                werebuild.recompute(doc)
                        continue
                    # the end that is cut is known here, so the other one stays: told by the distance to the cut, an
                    # end deep inside a big boundary body was taken for the free one, and the stub was all that was left
                    stays = "Start" if end == 1 else "End"
                    tp = _trim_plane(doc, near, Body=other, Trimmed=body, End=end, Unbounded=extend_boundary,
                                     Gap=gap, Keep=body, Stays=stays, Touch=exact, Legs=exact)
                    if plane_of(tp) is None:        # the member never meets that body: nothing to trim at
                        doc.removeObject(tp.Name)
                        if exact:                   # nor has it to be longer for it
                            _shorter(was, body, end, old, created)
                        continue
                else:
                    obj, sub = wetrimkeep.face_source(doc, b, tip)
                    plane = source_plane(obj, sub)
                    if plane is None:
                        continue
                    point, n = plane
                    d = (p1 - p0)
                    length = d.Length
                    u = d.normalize()
                    if abs(n.dot(u)) < 1e-9:
                        continue
                    t = (point - p0).dot(n) / u.dot(n)
                    end = side[j] if j in side else 1 if t > length / 2 else 0
                    if exact and j not in side and TOL < t < length - TOL and base_of(obj) is not None:
                        # what is left inside the body goes, also where it is the longer piece
                        inside = _end_inside(p0, p1, weplace.solid_of(obj))
                        end = end if inside is None else inside
                    beyond = t - length if end == 1 else -t
                    if beyond > -TOL and not extend_trimmed:
                        continue
                    # the far side of a wide member meets a slanted plane later than its path does: without that much
                    # more, its end stayed partly square
                    later = _lean(body, p0, n, u if end == 1 else -u) if exact and extend_trimmed else 0.0
                    if beyond + later > -TOL:
                        body = _extend(body, end, beyond + max(_margin(base), later + 1.0), created, exact)
                    stays = "Start" if end == 1 else "End"
                    tp = _trim_plane(doc, "plane", Source=(obj, [sub]), Gap=gap, Keep=body,
                                     Stays=stays)
                created.append(tp)
                werebuild.recompute(doc)
                if _crosses(body, tp) and (exact or b.get("kind") == "body" or not _endless(obj, sub)):
                    add(out, _trim(doc, body, [(tp, ["Face1"])], "End Trim", "Simple fit", stays, exact))
                    cut_at.add((out, end))
                    werebuild.recompute(doc)
            if exact and not sides:
                clear(ref, end_for)
    elif trimmed and boundary and boundary[0].get("kind") == "body":
        ra, rb = trimmed[0], boundary[0]["ref"]
        a, b = tip(ra), tip(rb)
        ba, bb = base_of(a), base_of(b)
        if None not in (a, b, ba, bb) and ra != rb:
            a0, a1 = line_at(a)
            b0, b1 = line_at(b)
            p = closest(a0, a1, b0, b1)
            if p is not None:
                ea, eb = _near_end(a0, a1, p), _near_end(b0, b1, p)
                if corner == "End Miter":
                    reach = [p] + ([App.Vector(through)] if through is not None else [])
                    if flush and through is None:
                        ua = ((a0 if ea == 1 else a1) - p).normalize()
                        ub = ((b0 if eb == 1 else b1) - p).normalize()
                        found = wetrimkeep.flush_plane(a, b, p, ua, ub)
                        reach += found[2] if found is not None else []
                    from . import wemember
                    away = (a0 - a1) if ea == 1 else (a1 - a0), (b0 - b1) if eb == 1 else (b1 - b0)
                    past = wemember.corner_reach(away[0].getAngle(away[1]), _margin(ba) / 2, _margin(bb) / 2) + 1.0

                    def reaching(body, q0, q1, end):
                        e, u = (q1, q1 - q0) if end == 1 else (q0, q0 - q1)
                        far = max(0.0, max((x - e).dot(u.normalize()) for x in reach))
                        return _extend(body, end, far + max(_margin(base_of(body)), past), created, exact)
                    a, b = reaching(a, a0, a1, ea), reaching(b, b0, b1, eb)
                    pt = {"UseThrough": True, "Through": App.Vector(through)} if through is not None \
                        else {"Flush": True} if flush else {}
                    ta = _trim_plane(doc, "miter", A=a, B=b, Gap=gap / 2, Keep=a, **pt)
                    tb = _trim_plane(doc, "miter", A=a, B=b, Gap=gap / 2, Keep=b, **pt) if gap > TOL else ta
                    created.extend([ta] if tb is ta else [ta, tb])
                    werebuild.recompute(doc, [ta, tb])
                    add(ra, _trim(doc, a, [(ta, ["Face1"])], "End Trim", "Simple fit"))
                    add(rb, _trim(doc, b, [(tb, ["Face1"])], "End Trim", "Simple fit"))
                else:
                    through, butt = ((ra, a, ba, (a0, a1), ea), (rb, b, bb, (b0, b1), eb)) \
                        if corner == "End Butt1" else ((rb, b, bb, (b0, b1), eb), (ra, a, ba, (a0, a1), ea))
                    from . import wemember
                    rt, t_obj, t_base, (q0, q1), end = through
                    e, u = (q1, q1 - q0) if end == 1 else (q0, q0 - q1)
                    rb2, b_obj, b_base, (s0, s1), b_end = butt       # the butting member reaches into the other
                    e2, u2 = (s1, s1 - s0) if b_end == 1 else (s0, s0 - s1)
                    own, other = _margin(t_base) / 2, _margin(b_base) / 2
                    # past a corner that is not square the outer face is farther than twice the size
                    past = max(_margin(t_base), wemember.corner_reach(u.getAngle(u2), own, other, True) + 1.0)
                    t_obj = _extend(t_obj, end, max(0.0, (p - e).dot(u.normalize())) + past, created, exact)
                    lean = wemember.corner_reach(u.getAngle(u2), other, 0.0, True)
                    lean += max(0.0, (p - e2).dot(u2.normalize()))
                    if not (exact and butt_cut == "Coped cut"):
                        b_obj = _extend(b_obj, b_end, lean, created, exact)
                    tp = _trim_plane(doc, "far side" if exact else "far", Body=b_obj, Trimmed=t_obj, End=end)
                    created.append(tp)
                    werebuild.recompute(doc, [tp])
                    add(rt, _trim(doc, t_obj, [(tp, ["Face1"])], "End Trim", "Simple fit", beside=exact))
                    werebuild.recompute(doc)
                    if butt_cut == "Coped cut":
                        through_tip = tip(rt)
                        if exact:
                            b_obj = _through(b_obj, b_end, lean, through_tip, created)
                        if _meets(b_obj.Shape, through_tip):
                            add(rb2, _trim(doc, b_obj, [(through_tip, ["Face1"])], "End Trim", "Perfect fit"))
                        return
                    where = {"Body": t_base} if weplace.still(moved(t_obj)) else {"Body": t_obj, "Whole": True}
                    tb = _trim_plane(doc, near, Trimmed=b_obj, End=b_end, Unbounded=True, Gap=gap, Keep=b_obj, **where)
                    created.append(tb)
                    werebuild.recompute(doc, [tb])
                    if _crosses(b_obj, tb):
                        add(rb2, _trim(doc, b_obj, [(tb, ["Face1"])], "End Trim", "Simple fit", beside=exact))


def build_all(doc):
    from . import weattach, webodycut, wechamfer, wecopies, wecut, weconnection, wecorner, weendcap, wegusset, wesuppress, \
        weweld
    builders = {"WeldmentCut": wecut.build, "WeldmentChamfer": wechamfer.build, "TrimExtend": build, "EndCap": weendcap.build, "Gusset": wegusset.build, "WeldBead": weweld.build,
                "CornerManagement": wecorner.build, "ConnectionElement": weconnection.build,
                "ConnectionPattern": weconnection.build_pattern, "WeldmentDelete": webodies.build, "WeldmentMove": webodies.build,
                "WeldmentCombine": webodies.build, "WeldmentBodyCut": webodycut.build}
    waiting = weattach.stays(doc)
    for te in chain(doc):
        wecopies.relink(doc, te)
        done = weattach.follow(doc, waiting, te)
        waiting = [o for o in waiting if o not in done]
        (wesuppress.empty if wesuppress.off(te) else builders[type(te.Proxy).__name__])(te)
        werebuild.recompute(doc)
    weattach.follow(doc, waiting)


class ViewProviderTrimExtend:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object
        from . import wemember
        wemember._empty_mode(vobj)

    def getDisplayModes(self, vobj):
        return ["Default"]

    def getDefaultDisplayMode(self):
        return "Default"

    def getIcon(self):
        try:
            return _weicon("trim_extend.svg")
        except Exception:
            return ""

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        obj = vobj.Object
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

    def unsetEdit(self, vobj, mode=0):
        return False

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def onDelete(self, vobj, subelements):
        delete(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def delete(*objects):
    """These are being deleted: the weldment is built without them at once, in the Undo step of the delete. Built later it
    was a second step, and the first Undo left the members half made."""
    from . import wecopies, wecutlist, wemember
    doc = objects[0].Document
    _LEAVING.extend(objects)
    QtCore.QTimer.singleShot(0, _LEAVING.clear)
    for obj in reversed(objects):
        clear(obj)
    try:
        if chain(doc) or wecopies.copies(doc) or not all(wemember.is_structural_member(o) for o in objects):
            wemember.refresh(doc)
        else:
            wecutlist.update(doc)
    except Exception as error:
        App.Console.PrintError("%s: %s\n" % (objects[0].Label, error))


def make(doc):
    obj = doc.addObject("App::FeaturePython", "TrimExtend")
    TrimExtend(obj)
    if App.GuiUp:
        ViewProviderTrimExtend(obj.ViewObject)
    obj.Label = naming.next_label(doc, LABEL)
    return obj


# ---------------------------------------------------------------- PropertyManager
def _box(title):
    box = QtWidgets.QWidget()
    box.setWindowTitle(title)
    QtWidgets.QFormLayout(box)
    return box


class _Keys(QtCore.QObject):
    def __init__(self, panel, which):
        super().__init__()
        self.panel, self.which = panel, which

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        if event.type() == QtCore.QEvent.FocusIn:
            self.panel.set_active(self.which)
        elif event.type() == QtCore.QEvent.KeyPress and event.key() == QtCore.Qt.Key_Delete:
            self.panel.remove_current(self.which)
            return True
        return False


class Panel:
    def __init__(self, obj, new):
        self.obj = obj
        self.new = new
        self.busy = True
        self.trimmed = _load(obj.Trimmed, [])
        self.boundary = _load(obj.Boundary, [])
        self.active = "trimmed"
        self._filters = []

        corner_box = _box("Corner Type")
        row = QtWidgets.QHBoxLayout()
        self.corners = QtWidgets.QButtonGroup(corner_box)
        for i, text in enumerate(CORNERS):
            b = QtWidgets.QToolButton()
            b.setObjectName("SWWETrim" + text.replace(" ", ""))
            b.setText(text)
            b.setToolTip(text)
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setChecked(text == obj.CornerType)
            from . import pmpics
            pmpics.picture(b, "corner", text)      # SolidWorks shows the four corner types as pictures (T5)
            self.corners.addButton(b, i)
            row.addWidget(b)
        row.addStretch(1)
        corner_box.layout().addRow(row)

        trimmed_box = _box("Bodies to Be Trimmed")
        f = trimmed_box.layout()
        self.trimmed_list = QtWidgets.QListWidget()
        self.trimmed_list.setObjectName("SWWETrimBodies")
        self.trimmed_list.setMaximumHeight(70)
        f.addRow(self.trimmed_list)
        self.pieces = QtWidgets.QListWidget()
        self.pieces.setObjectName("SWWETrimPieces")
        self.pieces.setToolTip("The pieces the boundary makes. Click a piece to keep or discard it; each kept piece is a body of its own.")
        self.pieces.setMaximumHeight(90)
        self.pieces.itemClicked.connect(lambda item: self._keep_piece(self.pieces.row(item)))
        f.addRow(self.pieces)
        self.labels = wetrimkeep.Labels()
        self.found = []
        self.extend_trimmed = QtWidgets.QCheckBox("Allow extension")
        self.extend_trimmed.setObjectName("SWWETrimExtendBodies")
        self.extend_trimmed.setChecked(obj.ExtendTrimmed)
        f.addRow(self.extend_trimmed)

        boundary_box = _box("Trimming Boundary")
        f = boundary_box.layout()
        self.kinds = QtWidgets.QButtonGroup(boundary_box)
        row = QtWidgets.QHBoxLayout()
        for i, text in enumerate(BOUNDARY):
            b = QtWidgets.QRadioButton(text)
            b.setObjectName("SWWETrimBoundary" + ("Face" if i == 0 else "Bodies"))
            b.setChecked(text == obj.BoundaryType)
            self.kinds.addButton(b, i)
            row.addWidget(b)
        self.kind_row = QtWidgets.QWidget()
        self.kind_row.setLayout(row)
        f.addRow(self.kind_row)
        self.boundary_list = QtWidgets.QListWidget()
        self.boundary_list.setObjectName("SWWETrimBoundaryList")
        self.boundary_list.setMaximumHeight(70)
        f.addRow(self.boundary_list)
        self.extend_boundary = QtWidgets.QCheckBox("Allow extension")
        self.extend_boundary.setObjectName("SWWETrimExtendBoundary")
        self.extend_boundary.setChecked(obj.ExtendBoundary)
        f.addRow(self.extend_boundary)
        self.cuts = QtWidgets.QButtonGroup(boundary_box)
        row = QtWidgets.QHBoxLayout()
        for i, text in enumerate(CUTS):
            b = QtWidgets.QToolButton()
            b.setObjectName("SWWETrim" + text.replace(" ", ""))
            b.setText(text)
            b.setCheckable(True)
            b.setAutoRaise(True)
            b.setChecked(text == obj.Cut)
            self.cuts.addButton(b, i)
            row.addWidget(b)
        row.addStretch(1)
        self.cut_row = QtWidgets.QWidget()
        self.cut_row.setLayout(row)
        f.addRow(self.cut_row)
        _gap_props(obj)
        self.miters = QtWidgets.QButtonGroup(boundary_box)
        row = QtWidgets.QHBoxLayout()
        for i, (text, tip_) in enumerate(zip(wetrimkeep.MITERS, (
                "Both members are cut at the same angle",
                "The members' ends meet flush when their sizes differ"))):
            b = QtWidgets.QRadioButton(text)
            b.setObjectName("SWWETrim" + text.replace(" ", ""))
            b.setToolTip(tip_)
            b.setChecked(text == (obj.MiterTrim or wetrimkeep.MITERS[0]))
            self.miters.addButton(b, i)
            row.addWidget(b)
        self.miter_row = QtWidgets.QWidget()
        self.miter_row.setLayout(row)
        f.addRow(self.miter_row)
        self.gap = QtWidgets.QCheckBox("Weld gap")
        self.gap.setObjectName("SWWETrimGap")
        self.gap.setChecked(bool(obj.WeldGap))
        f.addRow(self.gap)
        self.gap_size = QtWidgets.QDoubleSpinBox()
        self.gap_size.setObjectName("SWWETrimGapSize")
        self.gap_size.setRange(0.0, 1000.0)
        self.gap_size.setDecimals(10)       # the value keeps its own digits (3.175 mm); the page shows the part's decimals (pmlength)
        self.gap_size.setSuffix(" mm")
        self.gap_size.setToolTip("Trim gap")
        self.gap_size.setValue(float(obj.TrimGap))
        self.gap_size.setVisible(bool(obj.WeldGap))
        f.addRow(self.gap_size)
        # SolidWorks' Preview: on, every change trims the members at once; off, the trim is made at OK
        self.preview = QtWidgets.QCheckBox("Preview")
        self.preview.setObjectName("SWWETrimPreview")
        self.preview.setChecked(App.ParamGet(PREVIEW_PARAM).GetBool("TrimExtendPreview", True))
        f.addRow(self.preview)
        self.pending = False
        self.error = QtWidgets.QLabel("")
        self.error.setObjectName("SWWETrimError")
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #c00000;")
        from . import pickprompt
        pickprompt.style(self.error)     # look audit AI1: the start prompt in the yellow box
        self.error.hide()
        f.addRow(self.error)

        for w in (corner_box, trimmed_box, boundary_box):
            w.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)
        corner_box.setProperty("swstyle_pm_title", TITLE)
        corner_box.setProperty("swstyle_pm_icon", "FrameForge_TrimProfiles")
        self.form = [corner_box, trimmed_box, boundary_box]
        for which, w in (("trimmed", self.trimmed_list), ("boundary", self.boundary_list)):
            k = _Keys(self, which)
            self._filters.append(k)
            w.installEventFilter(k)
        self._show()

        self.corners.buttonClicked.connect(self._changed)
        self.kinds.buttonClicked.connect(self._kind_changed)
        self.cuts.buttonClicked.connect(self._changed)
        self.miters.buttonClicked.connect(self._changed)
        self.extend_trimmed.toggled.connect(self._changed)
        self.extend_boundary.toggled.connect(self._changed)
        self.gap.toggled.connect(self._changed)
        self.gap_size.valueChanged.connect(self._changed)
        self.preview.toggled.connect(self._preview_toggled)
        self.busy = False
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)

    # ---------------------------------------------------------------- state
    def corner(self):
        return CORNERS[max(0, self.corners.checkedId())]

    def kind(self):
        if self.corner() != "End Trim":
            return "Bodies"
        return BOUNDARY[max(0, self.kinds.checkedId())]

    def set_active(self, which):
        self.active = which
        for name, w in (("trimmed", self.trimmed_list), ("boundary", self.boundary_list)):
            pmboxes.mark(w, name == which)

    def _label(self, item):
        doc = self.obj.Document
        if isinstance(item, str) or item.get("kind") == "body":
            return label_of(doc, item if isinstance(item, str) else item["ref"])
        if item.get("ref"):
            return "Face@%s" % label_of(doc, item["ref"])
        obj = doc.getObject(item.get("obj", ""))
        label = obj.Label if obj is not None else item.get("obj", "")
        return "%s@%s" % (item["sub"], label) if item.get("sub") else label

    def _show(self):
        busy, self.busy = self.busy, True
        single = self.corner() != "End Trim"
        self.kind_row.setVisible(not single)
        self.cut_row.setVisible(not single and self.kind() == "Bodies")
        self.extend_boundary.setVisible(not single)
        self.miter_row.setVisible(self.corner() == "End Miter")
        self.trimmed_list.clear()
        for ref in self.trimmed:
            self.trimmed_list.addItem(self._label(ref))
        self.boundary_list.clear()
        for item in self.boundary:
            self.boundary_list.addItem(self._label(item))
        self.set_active(self.active)
        self._show_pieces()
        self.busy = busy

    def _show_pieces(self):
        """Keep or discard: a row, and a label in the view, for each piece of a divided member."""
        self.found = []
        if self.corner() == "End Trim" and self.trimmed and self.boundary:
            try:
                self.found = wetrimkeep.rows(self.obj, self.trimmed, self.boundary)
            except Exception as _fw_err:
                _fw_log("wetrim.py:pieces", _fw_err)
        self.pieces.clear()
        for n, (ref, _k, _count, length, kept, _at) in enumerate(self.found, 1):
            text = "%d  %s  %.1f mm" % (n, wetrimkeep.KEEP if kept else wetrimkeep.DISCARD, length)
            self.pieces.addItem(text if len(self.trimmed) < 2 else "%s  %s" % (text, self._label(ref)))
        self.pieces.setVisible(bool(self.found))
        self.labels.show(self.found)

    def _keep_piece(self, row):
        if not 0 <= row < len(self.found):
            return
        ref, k, count, _length, _kept, _at = self.found[row]
        stay = {r[1] for r in self.found if r[0] == ref and r[4]} ^ {k}
        if not stay:
            return              # one piece stays
        wetrimkeep.choose(self.obj, ref, sorted(stay), count)
        self._changed()

    def _kind_changed(self, *args):
        if self.busy:
            return
        self.boundary = []
        self._changed()

    def _changed(self, *args):
        if self.busy:
            return
        obj = self.obj
        single = self.corner() != "End Trim"
        if single:
            self.trimmed = self.trimmed[-1:]
            self.boundary = [b for b in self.boundary if b.get("kind") == "body"][-1:]
        _by_path(obj)
        obj.CornerType = self.corner()
        obj.BoundaryType = self.kind()
        obj.Cut = CUTS[max(0, self.cuts.checkedId())]
        obj.MiterTrim = wetrimkeep.MITERS[max(0, self.miters.checkedId())]
        obj.ExtendTrimmed = self.extend_trimmed.isChecked()
        obj.ExtendBoundary = self.extend_boundary.isChecked()
        obj.WeldGap = self.gap.isChecked()
        obj.TrimGap = self.gap_size.value()
        self.gap_size.setVisible(obj.WeldGap)
        obj.Trimmed = json.dumps(self.trimmed)
        obj.Boundary = json.dumps(self.boundary)
        self._show()
        if not self.preview.isChecked():
            self.pending = True              # Preview off: the members are trimmed at OK
            return
        self._rebuild()

    def _rebuild(self):
        from . import wemember
        self.pending = False
        try:
            wemember.refresh(self.obj.Document)
            self.error.setText(self.obj.Failed)
            self.error.setVisible(bool(self.obj.Failed))
            self._show()                # the pieces, and the bodies' names after the rebuild
            return not self.obj.Failed
        except Exception as error:
            self.error.setText(str(error))
            self.error.show()
            return False

    def _preview_toggled(self, on):
        App.ParamGet(PREVIEW_PARAM).SetBool("TrimExtendPreview", bool(on))
        if on and self.pending:
            self._rebuild()

    # ---------------------------------------------------------------- selection
    def addSelection(self, doc, name, sub, point):
        # a PropertyManager closed without its own close (Esc through the PM keys) must not keep
        # clearing every pick in the view
        try:
            from .widgets import alive
            forms = self.form if isinstance(self.form, (list, tuple)) else [self.form]
            if not (Gui.Control.activeDialog() and any(alive(f) and _in_tasks(f) for f in forms)):
                Gui.Selection.removeObserver(self)
                return
        except Exception:
            try:
                Gui.Selection.removeObserver(self)
            except Exception as _fw_err:
                _fw_log("wetrim.py:889", _fw_err)
            return
        from . import safe_later as _sl; _sl.later(0, lambda: self._picked(doc, name, sub), self, "error")

    def _picked(self, doc_name, name, sub):
        # The panel can close between addSelection and this queued callback. Recheck before touching
        # selection or the model, and fail closed if the Qt wrapper is already gone.
        try:
            from .widgets import alive
            forms = self.form if isinstance(self.form, (list, tuple)) else [self.form]
            if not (Gui.Control.activeDialog() and any(alive(f) and _in_tasks(f) for f in forms)):
                Gui.Selection.removeObserver(self)
                return
        except Exception:
            try:
                Gui.Selection.removeObserver(self)
            except Exception as _fw_err:
                _fw_log("wetrim.py:906", _fw_err)
            return
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("wetrim.py:911", _fw_err)
        picked = App.getDocument(doc_name).getObject(name)
        if picked is None:
            return
        ref = ref_of(picked)
        if ref is None:
            App.Console.PrintLog("FreeCAD Trim/Extend: %s (%s) is not a member body\n" % (picked.Label, picked.TypeId))
        if ref is None and (self.active == "trimmed" or self.corner() != "End Trim" or self.kind() == "Bodies"):
            from . import wecopies
            self.error.setText("%s is a mirrored or patterned copy. Trim the member first, then mirror or pattern it." % picked.Label
                               if wecopies.is_copy(picked) else "Select a structural member.")
            self.error.show()
            return
        if self.active == "trimmed":
            if ref in self.trimmed:
                return
            if self.corner() != "End Trim":
                self.trimmed = []
            self.trimmed.append(ref)
            # SolidWorks: End Trim's Bodies to be trimmed box keeps taking bodies until the Trimming boundary
            # box is clicked; End Miter / End Butt take one body, then go on to the boundary
            if self.corner() != "End Trim":
                self.set_active("boundary")
        else:
            if ref is not None:
                item = {"kind": "body", "ref": ref}
                face = self._member_face(picked, sub)
                if face is not None:
                    item = wetrimkeep.member_face(ref, face, picked)
                elif self.kind() == "Face / Plane" and self.corner() == "End Trim":
                    self.kinds.button(1).setChecked(True)      # a member's face trims as a body
                    self.boundary = [b for b in self.boundary if b.get("kind") == "body"]
            else:
                if source_plane(picked, sub) is None:
                    self.error.setText("The trim boundary must be a planar face or a plane.")      # an error: red (reviewer 418)
                    self.error.show()
                    return
                item = {"kind": "face", "obj": picked.Name, "sub": sub}
            if item in self.boundary:
                return
            if self.corner() != "End Trim":
                self.boundary = []
            self.boundary.append(item)
        self._changed()

    def _member_face(self, picked, sub):
        """The flat face picked on a member for Face / Plane; None when the pick means the body: a round face,
        or one that runs along every member to be trimmed."""
        if self.kind() != "Face / Plane" or not sub.startswith("Face"):
            return None
        face = picked.Shape.getElement(sub)
        if face.Surface.TypeId != "Part::GeomPlane":
            return None
        return face if wetrimkeep.crosses_path(self.obj.Document, self.trimmed, face.normalAt(0, 0)) else None

    def remove_current(self, which):
        lst, items = (self.trimmed_list, self.trimmed) if which == "trimmed" else (self.boundary_list, self.boundary)
        row = lst.currentRow()
        if row < 0:
            return
        del items[row]
        self._changed()

    # ---------------------------------------------------------------- closing
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        self.labels.clear()
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("wetrim.py:963", _fw_err)
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("wetrim.py:969", _fw_err)

    def accept(self):
        if not self.trimmed or not self.boundary:
            self.error.setText("Select the bodies to be trimmed and the trimming boundary.")
            self.error.show()
            return False
        if self.pending and not self._rebuild() or getattr(self.obj, "Failed", ""):
            return False
        self.obj.Document.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        doc.abortTransaction()
        doc.recompute()
        self._close()
        return True


def start():
    doc = App.ActiveDocument
    if doc is None:
        return
    picked = [ref_of(s.Object) for s in Gui.Selection.getSelectionEx()]
    doc.openTransaction(TITLE)
    try:
        obj = make(doc)
        panel = Panel(obj, True)
        Gui.Control.showDialog(panel)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    refs = [r for r in picked if r]
    if refs:
        panel.trimmed = refs
        panel.set_active("boundary")
        panel._changed()


def _has_members():
    doc = App.ActiveDocument
    if doc is None:
        return False
    from . import wemember
    return any(wemember.is_structural_member(o) for o in doc.Objects)


def weldment_ready():
    """a42: Trim/Extend, End Cap and Gusset stay live in a weldment part with no members yet (as SW
    leaves them on the Weldments tab); clicking one then says what to do first instead of a grey button."""
    if _has_members():
        return True
    doc = App.ActiveDocument
    try:
        from . import wemember
        return doc is not None and wemember.weldment(doc, create=False) is not None
    except Exception:
        return False


def need_members(title):
    """a42: True when there are members to work on; else the status bar and a note say to add one first."""
    if _has_members():
        return True
    text = "%s: there are no structural members yet. Add one with Structural Member first." % title
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 8000)
        # features-420 (look audit AO7): the page opens with the yellow Message saying what is needed,
        # as SolidWorks' pages do, instead of a modal box a tester must click away
        if not Gui.Control.activeDialog():
            Gui.Control.showDialog(_NeedMembersPage(title))
    except Exception:
        App.Console.PrintMessage(text + "\n")
    return False


class _NeedMembersPage:
    """Message page: this weldment tool works on structural members; start one here."""

    def __init__(self, title):
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle("Message")
        self.form.setProperty("swstyle_pm_title", title)
        lay = QtWidgets.QVBoxLayout(self.form)
        lay.setContentsMargins(4, 4, 4, 4)
        text = QtWidgets.QLabel("%s works on structural members, and the part has none yet. Add one with "
                                "Structural Member, then use %s on it." % (title, title))
        text.setObjectName("SWNeedMembersMessage")
        text.setWordWrap(True)
        text.setProperty("swMessage", "info")       # the yellow message box (pickprompt), not red error text
        text.setAttribute(QtCore.Qt.WA_StyledBackground, True)
        lay.addWidget(text)
        b = QtWidgets.QPushButton("Structural Member")
        b.setObjectName("SWNeedMembersStart")
        b.clicked.connect(self._start)
        lay.addWidget(b)
        lay.addStretch(1)

    def _start(self):
        Gui.Control.closeDialog()
        listed = set(Gui.listCommands())
        name = next((n for n in ("SWStyle_WEStructuralMember", "FrameForge_CreateProfiles") if n in listed), None)
        if name:
            QtCore.QTimer.singleShot(200, lambda: Gui.runCommand(name, 0))

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Cancel    # sketchfirst-1126

    def reject(self):
        Gui.Control.closeDialog()
        return True


class Command:
    def GetResources(self):
        try:
            pixmap = _weicon("trim_extend.svg")
        except Exception:
            pixmap = ""
        return {"Pixmap": pixmap, "MenuText": "Trim/Extend",
                "ToolTip": "Trims or extends members against other members or faces."}

    def IsActive(self):
        if not weldment_ready():
            return False
        try:
            return not Gui.Control.activeDialog()
        except Exception:
            return True

    def Activated(self):
        if not need_members("Trim/Extend"):
            return
        start()


def register():
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())


def _in_tasks(w):
    """The form still sits in FreeCAD's task view: shown, or hidden behind the FeatureManager tab."""
    try:
        p = w
        while p is not None:
            if p.metaObject().className() in ("Gui::TaskView::TaskView", "Gui::TaskView::TaskBox"):
                return True
            p = p.parentWidget()
    except (RuntimeError, AttributeError):
        return False
    return False
