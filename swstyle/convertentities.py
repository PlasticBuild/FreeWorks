# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Convert Entities.

Model edges, faces and vertices, and the entities of other sketches, become
sketch entities of the open sketch, tied to what they came from (SolidWorks'
On Edge relation): they follow when the model changes, and they are ordinary
sketch entities, so they can be trimmed and extruded.

With entities picked first, the command converts at once (one Undo), as in
SolidWorks. Otherwise its PropertyManager opens:
- Entities to Convert: picks in the graphics area. While a sketch is open a
  plain click only reaches the sketch, so the page reads what is under the
  pointer itself.
- Select chain: a picked edge brings the whole loop it closes on a face
  square to the sketch (or the whole chain of another sketch).
- Inner loops one by one: a picked face brings its outer loop only; pick the
  inner loops one by one, or press Select all inner loops. Without it a face
  brings all its loops.

FreeCAD keeps a reference to each model edge (external geometry, drawn in
its own colour). The converted entity lies on it, held there by relations:
a line's ends sit on the reference's ends, an arc's ends sit on its ends
with an Equal radius, a circle shares its centre with an Equal radius, a
point sits on the reference point. A curve FreeCAD cannot copy that way
(ellipse, spline) stays a defining reference, which profiles also use.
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
from PySide import QtCore, QtWidgets

from . import contextbar, sketchtoolpm
from .fwsketch import frames

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/ConvertEntities"
TITLE = "Convert Entities"


def _params():
    return App.ParamGet(PARAMS)


def _index(sub):
    try:
        return int("".join(ch for ch in sub if ch.isdigit())) - 1
    except ValueError:
        return -1


def _edge_names(shape, edges):
    """The names of edges of shape, each once."""
    there = {}
    for i, e in enumerate(shape.Edges):
        there.setdefault(e.hashCode(), []).append((e, "Edge%d" % (i + 1)))
    names = (next((n for other, n in there.get(e.hashCode(), ()) if other.isSame(e)), None) for e in edges)
    return [n for n in dict.fromkeys(names) if n]


def _normal(sketch):
    return sketch.getGlobalPlacement().Rotation.multVec(App.Vector(0, 0, 1))


def _square_to(face, normal):
    """A flat face that lies square to the sketch (parallel to its plane)."""
    try:
        if face.Surface.__class__.__name__ != "Plane":
            return False
        n = face.normalAt(0, 0)
        return abs(abs(n.dot(normal)) - 1.0) < 1e-6
    except Exception as _fw_err:
        _fw_log("convertentities.py:82", _fw_err)
        return False


def _edge_name(shape, edge):
    return next(iter(_edge_names(shape, [edge])), None)


def _loop_with(face, edge):
    for w in face.Wires:
        if any(e.isSame(edge) for e in w.Edges):
            return w
    return None


def _normal_in(sketch, obj):
    """The sketch's normal in the coordinates of obj's shape. A component (a link) stands in the assembly's, where
    the part that is edited may be turned."""
    normal = _normal(sketch)
    if hasattr(obj, "getGlobalPlacement"):
        return frames.direction_in(obj, normal)
    from . import asmcore as ac, asmtools
    body, edited = sketch.getParentGeoFeatureGroup(), asmtools.editing()
    asm = ac.assembly_of(obj.Document)
    holder = edited[1] if edited else next((c for c in ac.components(asm) if c.getLinkedObject(True) is body), None) \
        if asm is not None else None
    if holder is None or body is None:
        return normal
    return holder.Placement.Rotation.multVec(body.Placement.Rotation.inverted().multVec(normal))


def expand(sketch, obj, sub, chain=False, all_inner=True):
    """The element names one pick stands for."""
    import Part
    shape = getattr(obj, "Shape", None)
    if shape is None or shape.isNull():
        return []
    i = _index(sub)
    if sub.startswith("Face") and 0 <= i < len(shape.Faces):
        face = shape.Faces[i]
        outer = face.OuterWire
        wires = [outer] + ([w for w in face.Wires if not w.isSame(outer)] if all_inner else [])
        return _edge_names(shape, [e for w in wires for e in w.Edges])
    if sub.startswith("Edge") and 0 <= i < len(shape.Edges):
        if not chain:
            return [sub]
        edge = shape.Edges[i]
        normal = _normal_in(sketch, obj)
        if shape.Faces:
            for face in shape.ancestorsOfType(edge, Part.Face):
                if _square_to(face, normal):
                    loop = _loop_with(face, edge)
                    if loop is not None:
                        return _edge_names(shape, loop.Edges)
            return [sub]
        for group in Part.sortEdges(shape.Edges):        # a sketch or wire: the chain holding the edge
            if any(e.isSame(edge) for e in group):
                return _edge_names(shape, group)
        return [sub]
    if sub.startswith("Vertex") and 0 <= i < len(shape.Vertexes):
        return [sub]
    return []


def inner_loops(obj, sub):
    """The edges of a picked face's inner loops."""
    shape = getattr(obj, "Shape", None)
    i = _index(sub)
    if shape is None or not sub.startswith("Face") or not 0 <= i < len(shape.Faces):
        return []
    face = shape.Faces[i]
    outer = face.OuterWire
    return _edge_names(shape, [e for w in face.Wires if not w.isSame(outer) for e in w.Edges])


def _referenced(sketch, obj, sub):
    for o, subs in sketch.ExternalGeometry:
        if o == obj and sub in subs:
            return True
    return False


def _whole_rim(obj, name):
    """The picked edge name, with the other half of the arc when a cylinder's seam cuts it in two: one edge to the eye."""
    try:
        shape = obj.Shape
        edge = shape.getElement(name)
        if not isinstance(edge.Curve, Part.Circle) or len(edge.Vertexes) != 2:
            return [name]
        beside = [e for v in edge.Vertexes for e in shape.ancestorsOfType(v, Part.Edge)]
        half = _other_half(shape, _edge_names(shape, beside), name)
        return [name, half[0]] if half else [name]
    except Exception as error:
        _fw_log("convertentities.py: other half", error)
        return [name]


def _drawn(sketch, obj, name):
    """True when an arc of the sketch lies on the arc edge name already: one converted arc stands for both halves of a rim."""
    try:
        edge = obj.Shape.getElement(name)
        at = sketch.getGlobalPlacement().inverse().multVec(
            frames.in_document(obj, edge).valueAt((edge.FirstParameter + edge.LastParameter) / 2))
        point = Part.Vertex(at)
        return abs(at.z) < 1e-6 and any(type(g).__name__ == "ArcOfCircle" and abs(g.Radius - edge.Curve.Radius) < 1e-4 and
                                        point.distToShape(g.toShape())[0] < 1e-4 for g in sketch.Geometry)
    except Exception as error:
        _fw_log("convertentities.py: drawn", error)
        return False


def plan(sketch, picks, chain=False, all_inner=True):
    """[(object, element)] to convert, without touching the sketch."""
    out = []
    for obj, sub in picks:
        if obj is None or obj == sketch:
            continue
        names = expand(sketch, obj, sub, chain, all_inner)
        if len(names) == 1 and names[0].startswith("Edge"):
            names = _whole_rim(obj, names[0])
        for name in names:
            if (obj, name) not in out and not _referenced(sketch, obj, name):
                out.append((obj, name))
    lone = [item for item in out if item[1].startswith("Edge") and
            any(_referenced(sketch, item[0], n) for n in _whole_rim(*item)[1:])]
    return [item for item in out if item not in lone or not _drawn(sketch, *item)]


def _mapped(shape, name):
    """FreeCAD's lasting name of an element, or its number when it has none."""
    try:
        return shape.getElementMappedName(name) or name
    except Exception as _fw_err:
        _fw_log("convertentities.py:mapped", _fw_err)
        return name


def _same_wall(a, b, at):
    """Two faces that are one to the eye: the same one, or a cylinder in two parts that meet on its seam, at the point at."""
    if a.isSame(b):
        return True
    if not (isinstance(a.Surface, Part.Cylinder) and isinstance(b.Surface, Part.Cylinder)):
        return False
    turn = [f.Surface.parameter(at)[0] / math.tau for f in (a, b)]
    return abs(a.Surface.Radius - b.Surface.Radius) < 1e-7 and all(abs(t - round(t)) < 1e-7 for t in turn)


def _other_half(shape, names, arc):
    """(the one of names that is the rest of the rim arc, the vertex between them), else None. A cylinder's seam cuts
    the rim of a boss with a flat or a notch in two; both halves lie between the same two walls, and that is no corner."""
    edge = shape.getElement(arc)
    walls = shape.ancestorsOfType(edge, Part.Face)
    if not any(isinstance(f.Surface, Part.Cylinder) for f in walls):
        return None                     # arcs of a sketch or a flat surface that follow each other: their ends are real
    for name in names:
        other = shape.getElement(name)
        if name == arc or not isinstance(other.Curve, Part.Circle) or len(other.Vertexes) != 2 or \
                abs(other.Curve.Radius - edge.Curve.Radius) > 1e-7 or (other.Curve.Center - edge.Curve.Center).Length > 1e-7:
            continue
        shared = [v for v in edge.Vertexes if any(v.isSame(w) for w in other.Vertexes)]
        beside = shape.ancestorsOfType(other, Part.Face)
        if len(shared) == 1 and len(beside) == len(walls) and \
                all(any(_same_wall(f, g, shared[0].Point) for g in beside) for f in walls):
            return name, shared[0]
    return None


def _rims(items):
    """{(object, arc): (the other half to take with it or None, {its end: the line that ends there})} for the arcs of
    items on a cylinder. When a cut goes round the cylinder, its seam runs into the arc and out of it again: FreeCAD
    then takes half of the arc for all of it, or loses one of two halves. The lines beside the arc keep their ends."""
    out, by_object = {}, {}
    for obj, name in items:
        if name.startswith("Edge"):
            by_object.setdefault(obj, []).append(name)
    for obj, names in by_object.items():
        try:
            shape = obj.Shape
            edges = {n: shape.getElement(n) for n in names}
            meet = {}                   # what ends at each vertex
            for n, e in edges.items():
                for v in e.Vertexes:
                    meet.setdefault(v.hashCode(), []).append((n, v))
            done = set()
            for name, edge in edges.items():
                if name in done or not isinstance(edge.Curve, Part.Circle) or len(edge.Vertexes) != 2:
                    continue
                others = {n: v for v in edge.Vertexes for n, w in meet[v.hashCode()] if n != name and v.isSame(w)}
                half = _other_half(shape, [n for n in others if n not in done], name)
                pair = [name] + ([half[0]] if half else [])
                beside = []
                for v in [v for n in pair for v in edges[n].Vertexes if not (half and v.isSame(half[1]))]:
                    way = v.Point - edge.Curve.Center
                    beside += [n for n, w in meet[v.hashCode()] if v.isSame(w) and isinstance(edges[n].Curve, Part.Line) and
                               abs(way.getAngle(edges[n].Curve.Direction) - math.pi / 2) > 1e-4]    # (a fillet's is tangent)
                if (half or beside) and any(isinstance(f.Surface, Part.Cylinder) for f in shape.ancestorsOfType(edge, Part.Face)):
                    pair.sort(key=lambda n: (len(_mapped(shape, n)), _mapped(shape, n)))    # (";:M" outlives ";:M2")
                    done.update(pair)
                    out[(obj, pair[0])] = (pair[1] if half else None, beside)
        except Exception as error:
            _fw_log("convertentities.py: cylindrical rim", error)
    return out


def _hold_arc(sketch, g, gid, geo, own, beside=()):
    """Holds the converted arc g: its ends on the ends of the model lines beside it, or where there is none on its own
    model edge's (own and beside: [(external id, its geometry)]); and its centre by the edge gid."""
    import Sketcher
    C = Sketcher.Constraint
    held = []
    for pos in (1, 2):
        # The sketch numbers the ends of an arc that runs clockwise (an edge seen from below) as if it ran the other way.
        at = sketch.getPoint(g, pos)
        # Where a cut meets a cylinder the model's line and arc can end 0.000001 mm apart: open for an extrusion.
        ends = [((sketch.getPoint(e, q) - at).Length, e, q) for e, _ in beside for q in (1, 2)]
        near = [x for x in ends if x[0] < 1e-3] or [((sketch.getPoint(e, q) - at).Length, e, q) for e, _ in own for q in (1, 2)]
        _, e, q = min(near)
        held.append(C("Coincident", g, pos, e, q))
    # Tangent at an end puts the centre on the line from there to the model's centre, whichever way the arc turns later;
    # one coordinate of it left the arc free when its ends came level or plumb.
    held.append(C("TangentViaPoint", g, gid, g, 1))
    return sketch.addConstraint(held)


def _joined(geo, other):
    """The arc geo with its other half: from the end of one to the end of the other, through the point they share."""
    import Part
    c, z = geo.Center, App.Vector(0, 0, 1)
    p, q = min(((p, q) for p in (geo.StartPoint, geo.EndPoint) for q in (other.StartPoint, other.EndPoint)),
               key=lambda pq: (pq[0] - pq[1]).Length)
    a = geo.EndPoint if p == geo.StartPoint else geo.StartPoint
    b = other.EndPoint if q == other.StartPoint else other.StartPoint
    a, m, b = (math.atan2(x.y - c.y, x.x - c.x) for x in (a, p, b))
    if (m - a) % math.tau > (b - a) % math.tau:
        a, b = b, a
    return Part.ArcOfCircle(Part.Circle(c, z, geo.Radius), a, a + (b - a) % math.tau)


def _take_half(sketch, obj, half, g, geo, held):
    """Makes the converted arc g the whole rim: geo and its other half, an edge of obj. held: lines hold both ends, so
    no reference to the half is kept, which would be a lost edge when the seam leaves the arc. Else [(its id, geometry)];
    None when it cannot be had."""
    before = len(sketch.ExternalGeo)
    if add_external_linked(sketch, obj, half) is None or len(sketch.ExternalGeo) != before + 1:
        return None
    other = sketch.ExternalGeo[before].copy()
    whole = _joined(geo, other)
    if held:
        sketch.delExternal(before - 2)          # the two axes come first
    geometry = sketch.Geometry
    geometry[g] = whole
    sketch.Geometry = geometry
    return [] if held else [(-(before + 1), other)]


def _copy(sketch, gid, geo, rims=None):
    """The converted entity tied to external geometry gid; its index, else None. rims: a list that takes an arc whose
    ends are held later."""
    import Sketcher
    C = Sketcher.Constraint
    kind = type(geo).__name__
    z = App.Vector(0, 0, 1)
    if kind == "LineSegment":
        if (geo.EndPoint - geo.StartPoint).Length < 1e-7:
            return None
        g = sketch.addGeometry(Part.LineSegment(geo.StartPoint, geo.EndPoint))
        held = sketch.addConstraint([C("Coincident", g, 1, gid, 1), C("Coincident", g, 2, gid, 2)])
    elif kind == "Circle":
        g = sketch.addGeometry(Part.Circle(geo.Center, z, geo.Radius))
        held = sketch.addConstraint([C("Coincident", g, 3, gid, 3), C("Equal", g, gid)])
    elif kind == "ArcOfCircle":
        # a projected arc may run clockwise; the copy runs anticlockwise between the same ends
        c = geo.Center
        a_s = math.atan2(geo.StartPoint.y - c.y, geo.StartPoint.x - c.x)
        a_e = math.atan2(geo.EndPoint.y - c.y, geo.EndPoint.x - c.x)
        ccw = getattr(geo, "Axis", z).z > 0
        lo, hi = (a_s, a_e) if ccw else (a_e, a_s)
        while hi <= lo:
            hi += 2 * math.pi
        g = sketch.addGeometry(Part.ArcOfCircle(Part.Circle(c, z, geo.Radius), lo, hi))
        # the ends fix the chord; the centre then only moves along the chord's bisector, so one
        # coordinate of it is enough (an Equal radius would let the arc flip across the chord)
        if rims is not None:
            rims.append((g, gid, geo.copy()))
            return g
        held = _hold_arc(sketch, g, gid, geo, [(gid, geo)])
    elif kind == "Point":
        g = sketch.addGeometry(Part.Point(App.Vector(geo.X, geo.Y, 0)))
        held = sketch.addConstraint(C("Coincident", g, 1, gid, 1))
    else:
        return None
    _name_on_edge(sketch, held)
    return g


# --------------------------------------------------------------------------- not linkable: plain copies
def _local_edges(sketch, edges):
    """Edges moved into the sketch's own coordinates."""
    inv = sketch.getGlobalPlacement().inverse()
    out = []
    for e in edges:
        c = e.copy()
        c.Placement = inv.multiply(c.Placement)
        out.append(c)
    return out


def _flat_geometry(edge):
    """A sketch geometry for an edge lying in (or seen straight down onto) the sketch plane, else None."""
    import Part
    z = App.Vector(0, 0, 1)
    flat = lambda v: App.Vector(v.x, v.y, 0)
    kind = type(edge.Curve).__name__
    a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
    if kind in ("Line", "LineSegment"):
        if (flat(b) - flat(a)).Length < 1e-7:
            return None
        return Part.LineSegment(flat(a), flat(b))
    if kind == "Circle" and abs(abs(edge.Curve.Axis.z) - 1) < 1e-6:
        circ = Part.Circle(flat(edge.Curve.Center), z, edge.Curve.Radius)
        if edge.isClosed():
            return circ
        # the edge's own angles start at its circle's X axis, which can point anywhere: the new arc's start at the
        # sketch's X axis, so its start angle comes from the point where it starts
        f, l = edge.ParameterRange
        start = edge.valueAt(l if edge.Curve.Axis.z < 0 else f) - edge.Curve.Center
        first = math.atan2(start.y, start.x)
        return Part.ArcOfCircle(circ, first, first + (l - f))
    try:
        pts = [flat(p) for p in edge.discretize(24)]
        bs = Part.BSplineCurve()
        bs.interpolate(pts)
        return bs
    except Exception as _fw_err:
        _fw_log("convertentities.py:235", _fw_err)
        return None


def add_plain(sketch, edges, construction=False):
    """SolidWorks converts from anything in the part; FreeCAD will not link a sketch in a Body
    to an object outside it, so those edges come in as plain entities (no On Edge). New indexes."""
    new = []
    for e in _local_edges(sketch, edges):
        g = _flat_geometry(e)
        if g is None:
            continue
        try:
            new.append(sketch.addGeometry(g, construction))
        except Exception as _fw_err:
            _fw_log("convertentities.py:247", _fw_err)
    return new


def linkable(sketch, obj):
    try:
        return bool(sketch.isExternalAllowed(sketch.Document, obj)) if hasattr(sketch, "isExternalAllowed") else True
    except Exception:
        return True


def _support_of(body, obj):
    """(object, way to obj in it) for a binder in body. FreeCAD's binder reads a feature named on its own in its body's
    coordinates, so a feature of another body with its own placement (or a moved body in the part) came in off by that
    placement: it is named through its body, and through every part (App::Part) that body stands in and this one does
    not. An object beside this body (in a part holding it, or the document) is in the right coordinates as it is."""
    holders = []
    up = body.getParentGeoFeatureGroup()
    while up is not None:
        holders.append(up)
        up = up.getParentGeoFeatureGroup()
    top, way = obj, ""
    up = obj.getParentGeoFeatureGroup()
    while up is not None and up not in holders:
        top, way = up, "%s.%s" % (top.Name, way)
        up = up.getParentGeoFeatureGroup()
    return top, way


def reads_off(sketch, obj):
    """A sketch that stands in no Body links to a feature in a Body without a word, but reads it in that Body's own
    coordinates: off by its placement when the Body is moved."""
    here, there = sketch.getParentGeoFeatureGroup(), obj.getParentGeoFeatureGroup()
    if there is None or there is here or here is not None and here.isDerivedFrom("PartDesign::Body"):
        return False
    return not frames.container_placement(obj).isSame(frames.container_placement(sketch), 1e-9)


def _leads_back(top, sketch, body):
    """Whether top already depends on the sketch or its body. A binder of top in that body would close a circle, and
    FreeCAD then rebuilds the document in no right order for good ("The graph must be a DAG")."""
    seen, left = set(), [top]
    while left:
        o = left.pop()
        if o is sketch or o is body:
            return True
        if o not in seen:
            seen.add(o)
            left.extend(o.OutList)
    return False


def extref_of(body, obj):
    """The hidden binder of obj in body, or None. One made before the parts around obj were counted (or before obj was
    put in a part) is off by their placement: it is left to what hangs on it, and not used again."""
    from . import weattach
    want = None
    for o in body.Group:
        if o.TypeId != "PartDesign::SubShapeBinder":
            continue
        held = getattr(o, "FWExtRefOf", None)
        if held is not None and held is not obj and weattach.source(held) is obj:      # a body of the weldment
            return o
        if held is obj:
            want = want or _support_of(body, obj)
            if [(held, tuple(subs) or ("",)) for held, subs in o.Support] == [(want[0], (want[1],))]:
                return o
    return None


def binder_for(sketch, obj):
    """SolidWorks keeps a converted edge tied to the model wherever it comes from. FreeCAD will not
    link a Body's sketch to an object outside the Body, so the Body gets a hidden SubShapeBinder of
    that object ("<label> ExtRef"), kept in step with it, and the sketch links to the binder."""
    body = sketch.getParentGeoFeatureGroup()
    if body is None or not body.isDerivedFrom("PartDesign::Body"):
        return None
    known = extref_of(body, obj)
    if known is not None:
        return known
    try:
        top, way = _support_of(body, obj)
        if _leads_back(top, sketch, body):
            return None         # the caller copies the edge in its place, without a link
        b = body.newObject("PartDesign::SubShapeBinder", "ExtRef")
        b.Label = "%s ExtRef" % obj.Label
        b.Support = [(top, (way,))]
        try:
            b.BindMode = "Synchronized"
        except Exception as _fw_err:
            _fw_log("convertentities.py:275", _fw_err)
        # Global: a plain link to something outside the Body makes FreeCAD warn "links are out of scope"
        b.addProperty("App::PropertyLinkGlobal", "FWExtRefOf", "FreeCAD", "The outside object this binder follows")
        b.FWExtRefOf = obj
        try:
            b.Visibility = False
            b.ViewObject.ShowInTree = False     # SolidWorks lists no row for the reference
        except Exception as _fw_err:
            _fw_log("convertentities.py:281", _fw_err)
        b.recompute()
        return b
    except Exception as error:
        App.Console.PrintLog("FreeCAD: external reference binder: %s\n" % error)
        return None


def add_external_linked(sketch, obj, name, *flags):
    """addExternal, through a binder when obj is outside the sketch's Body. The object actually
    linked, else None (then the caller makes plain copies)."""
    try:        # another component, while this part is edited in the assembly: where the assembly has it
        from . import asmextref
        via = asmextref.in_context_items(sketch, obj, name)
        if via:
            ref = via[0][0]
            sketch.addExternal(ref.Name, "Face1" if name.startswith("Face") else via[0][1], *flags)
            return ref
    except Exception as _fw_err:
        _fw_log("convertentities.py:in context", _fw_err)
    try:
        if obj.Document is not sketch.Document:
            raise ValueError("in another document, where this sketch's part may use the same name")
        if reads_off(sketch, obj):
            raise ValueError("in a moved Body, which this sketch would read in the wrong place")
        sketch.addExternal(obj.Name, name, *flags)
        return obj
    except ValueError as _fw_err:
        _fw_log("convertentities.py:296", _fw_err)
    b = binder_for(sketch, obj)
    if b is None:
        return None
    try:
        sketch.addExternal(b.Name, name, *flags)
        return b
    except Exception as error:
        App.Console.PrintLog("FreeCAD: external via binder: %s\n" % error)
        return None


ON_EDGE_PREFIX = "FWOnEdge_"    # the relations that hold one converted entity: one SolidWorks On Edge row


def _name_on_edge(sketch, held):
    """Names the relations holding one converted entity FWOnEdge_<k>_<j>, so that Existing
    Relations shows them as SolidWorks' single "On Edge" relation (relationspm)."""
    indices = list(held) if isinstance(held, (list, tuple)) else [held]
    names = {c.Name for c in sketch.Constraints}
    k = 0
    while any(n.startswith("%s%d_" % (ON_EDGE_PREFIX, k)) for n in names):
        k += 1
    for j, i in enumerate(indices):
        try:
            sketch.renameConstraint(int(i), "%s%d_%d" % (ON_EDGE_PREFIX, k, j))
        except Exception as _fw_err:
            _fw_log("convertentities.py:323", _fw_err)
    # what holds an arc's centre is part of On Edge, never a symbol of its own
    zero = [int(i) for i in indices if sketch.Constraints[int(i)].Type == "Tangent"]
    if zero:
        sketch.setVirtualSpace(zero, True)


def convert(sketch, items, origin=None, construction=False):
    # construction: the new entities are construction geometry (SolidWorks 2025)
    """Converts [(object, element)]; returns the new geometry indexes. `origin`, a dict, gets
    {new geometry index: (object, element)}."""
    new = []
    items = list(items)
    try:        # entities of another component, picked together: one in-context reference for them all
        from . import asmextref
        many = asmextref.in_context_many(sketch, items)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Convert Entities in context: %s\n" % error)
        many = None
    if many is not None:
        items = many
    for obj, name in list(items):
        if obj.getParentGeoFeatureGroup() is sketch.getParentGeoFeatureGroup() or obj.Document is not sketch.Document:
            continue
        try:
            from . import asmextref
            via = asmextref.in_context_items(sketch, obj, name)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: Convert Entities in context: %s\n" % error)
            via = None
        if via:
            i = items.index((obj, name))
            items[i:i + 1] = via
    rims, later, ids = _rims(items), [], {}
    halves = {(obj, half) for (obj, _), (half, _) in rims.items() if half}
    todo = list(items)

    def apart(obj, half):
        """The other half of an arc that could not be taken with it is the next to convert."""
        if half:
            halves.discard((obj, half))
            todo[:] = [(obj, half)] + [t for t in todo if t != (obj, half)]
    while todo:
        obj, name = todo.pop(0)
        if (obj, name) in halves:
            continue                    # taken with the rest of its arc
        half, beside = rims.get((obj, name), (None, None))
        before = len(sketch.ExternalGeo)
        linked = add_external_linked(sketch, obj, name)
        if linked is None:   # outside the Body, no binder: plain
            try:
                el = obj.Shape.getElement(name)
            except Exception as _fw_err:
                _fw_log("convertentities.py:353", _fw_err)
                continue
            for g in add_plain(sketch, frames.in_document(obj, el).Edges or [], False):
                new.append(g)
                if origin is not None:
                    origin[g] = (obj, name)
            apart(obj, half)
            continue
        sketch.solve()
        after = len(sketch.ExternalGeo)
        if after <= before:
            continue
        ids[(obj, name)] = -after
        for k in range(before, after):
            gid = -(k + 1)
            geo = sketch.ExternalGeo[k]
            if type(geo).__name__ == "Point" and not name.startswith("Vertex"):
                continue                # an edge seen end on: nothing to draw
            waits = [] if beside is not None else None
            g = _copy(sketch, gid, geo, waits)
            if waits:
                more = _take_half(sketch, obj, half, g, geo, len(beside) == 2) if half else []
                later.append((obj, waits[0], more or [], beside))
                half = half if more is None else None
            if g is not None:
                new.append(g)
                if origin is not None:
                    origin[g] = (obj, name)
                continue
            if type(geo).__name__ == "LineSegment":
                continue                # an edge seen end on: nothing to draw
            # an ellipse or spline: kept as a defining reference instead
            try:
                sketch.delExternal(k - 2)
                # through the object actually linked: a curve outside the Body (Curve Through XYZ Points,
                # Helix/Spiral) is reached through its binder (convspl-fix01)
                sketch.addExternal(linked.Name, name, True)
            except Exception as _fw_err:
                _fw_log("convertentities.py:378", _fw_err)
        apart(obj, half)                # not taken: an arc seen tilted is an ellipse
    for obj, (g, gid, geo), more, beside in later:
        lines = [(ids[(obj, n)], None) for n in beside if (obj, n) in ids]
        _name_on_edge(sketch, _hold_arc(sketch, g, gid, geo, [(gid, geo)] + more, lines))
    if construction:
        for g in new:
            try:
                if not sketch.getConstruction(g):
                    sketch.setConstruction(g, True)
            except Exception as _fw_err:
                _fw_log("convertentities.py:385", _fw_err)
    sketch.solve()
    return new


def _picks_before(sketch):
    out = []
    try:
        selection = Gui.Selection.getSelectionEx()
    except Exception as _fw_err:
        _fw_log("convertentities.py:399", _fw_err)
        return out
    for entry in selection:
        obj = entry.Object
        if obj is None or obj == sketch:
            continue
        for sub in entry.SubElementNames:
            sub = sub.rsplit(".", 1)[-1]
            if sub.startswith(("Edge", "Face", "Vertex")):
                out.append((obj, sub))
    return out


def _of_component(sketch, info):
    """(component, element) for a hit on another component while a part is edited in its assembly, None for a hit on
    the edited part itself, (None, "") for one that is no plain edge, face or corner of the component. The feature in
    the other part's file is no use here: this part has a Pad and a Fillet of the same names."""
    from . import asmcore as ac, asmtools
    root, sub = info.get("ParentObject"), info.get("SubName") or ""
    asm = ac.assembly_of(root.Document) if root is not None and sub else None
    ref = ac.reference(asm, root, sub) if asm is not None else None
    if ref is None:
        return None
    comp, name = ref[0], ref[1].rsplit(".", 1)[-1]
    edited = asmtools.editing()
    own = comp is edited[1] if edited and edited[0] is asm else \
        comp.getLinkedObject(True) in (sketch, sketch.getParentGeoFeatureGroup())
    if own:
        return None
    body = comp.getLinkedObject(True) if comp.TypeId == "App::Link" else comp
    try:        # the tip's elements are the component's; a hidden step's, a sketch's or a subassembly's are not
        obj = App.getDocument(info["Document"]).getObject(info["Object"])
        if obj is body or obj is body.Tip:
            return comp, name
    except Exception as _fw_err:
        _fw_log("convertentities.py:of_component", _fw_err)
    return None, ""


def under_pointer(sketch, view, pos=None):
    """The model element under the pointer, ignoring the open sketch: (object, element) or None."""
    try:
        pos = pos if pos is not None else view.getCursorPos()
        found = view.getObjectsInfo(pos) or []
    except Exception:
        return None
    doc = sketch.Document
    hits = []
    for info in found:
        obj = doc.getObject(info.get("Object", "")) if info.get("Document", doc.Name) == doc.Name else None
        sub = info.get("Component", "") or ""
        try:        # a part edited in an assembly: the pick can be on another component
            of = _of_component(sketch, info)
            if of is not None:
                obj, sub = of
        except Exception as _fw_err:
            _fw_log("convertentities.py:under_pointer", _fw_err)
        if obj is None or obj == sketch or not sub.startswith(("Edge", "Face", "Vertex")):
            continue
        if sub.startswith("Vertex"):
            try:
                from .fwsketch import modelpick as _mp
                sub = _mp.seam_vertex(obj, sub) or sub      # fix308: a circle's seam vertex: SolidWorks picks the circle
            except Exception as _fw_err:
                _fw_log("convertentities.py:seam", _fw_err)
        if getattr(obj, "Visibility", True):
            hits.append((obj, sub))
    # near an edge or a vertex the pick is that, as in SolidWorks, not the face beside it
    for prefix in ("Vertex", "Edge", "Face"):
        for hit in hits:
            if hit[1].startswith(prefix):
                return hit
    return None


def _sketch_preselected(sketch):
    """The open sketch's element under the pointer ('Edge3', 'ExternalEdge1'...), else None."""
    try:
        from . import relationspm
        hit = relationspm.preselected_element(sketch)        # Body-edited sketches too
        if hit is not None:
            sub = hit[0]
            if sub.startswith("Edge") and _index(sub) >= len(sketch.Geometry):
                return None         # left over from geometry taken away under the pointer
            return sub or None
    except Exception as _fw_err:
        _fw_log("convertentities.py:442", _fw_err)
    return None


def _clear_preselection():
    """Geometry taken away under the pointer can stay preselected; the next move finds it again."""
    try:
        Gui.Selection.clearPreselection()
    except Exception as _fw_err:
        _fw_log("convertentities.py:451", _fw_err)


# --------------------------------------------------------------------------- picking in the 3D view
class _Picker(QtCore.QObject):
    """Model picks while the page is open: a click on a model edge, face or vertex (not on the
    sketch's own geometry) goes to the page instead of the sketch."""

    def __init__(self, page):
        super().__init__()
        self.page = page
        self.pressed = None
        self.widgets = []

    def install(self):
        shell = sketchtoolpm._shell()
        view = shell.view_widget() if shell is not None else None
        if view is None:
            return
        self.widgets = [view] + ([view.viewport()] if hasattr(view, "viewport") and view.viewport() else [])
        for w in self.widgets:
            w.installEventFilter(self)

    def remove(self):
        for w in self.widgets:
            try:
                if sketchtoolpm.alive(w):
                    w.removeEventFilter(self)
            except Exception as _fw_err:
                _fw_log("convertentities.py:480", _fw_err)
        self.widgets = []
        self.page = None

    def _view(self):
        try:
            return Gui.ActiveDocument.ActiveView
        except Exception:
            return None

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide can hand a filter a stale wrapper (QLayoutItem) instead of the event
        try:
            return self._fw_filter317(obj, event)
        except Exception as exc:
            import FreeCAD
            FreeCAD.Console.PrintWarning("FreeCAD event filter convertentities.py: %s\n" % exc)
            return False

    def _fw_filter317(self, obj, event):
        page = self.page
        if page is None or not sketchtoolpm.alive(page):
            return False
        t = event.type()
        if t not in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease) \
                or event.button() != QtCore.Qt.LeftButton:
            return False
        if t == QtCore.QEvent.MouseButtonPress:
            self.pressed = None
            pre = _sketch_preselected(page.sketch)
            try:
                from .fwsketch import modelpick as _mp
                if _mp.hidden_axis_preselected(page.sketch) and not hasattr(page, "axis"):
                    pre = None          # nobody sees that axis: the click is on the face behind it (Mirror does take an axis)
            except Exception as _fw_err:
                _fw_log("convertentities.py:axis", _fw_err)
            if pre is not None:
                source = page.source_of(pre)
                if source is None:
                    return False        # the sketch's own geometry: the sketch takes the click
                self.pressed = source   # a converted entity: the click takes its pick out
                return True
            try:
                from .fwsketch import modelpick as _mp
                if _mp.lit() is not None and _mp.page_for_clicks() is page:
                    return False        # the lit element (a silhouette edge too): modelpick hands it to the page
            except Exception as _fw_err:
                _fw_log("convertentities.py:lit", _fw_err)
            hit = under_pointer(page.sketch, self._view())
            if hit is None:
                return False
            self.pressed = hit
            return True
        if self.pressed is None:
            return False
        hit, self.pressed = self.pressed, None
        QtCore.QTimer.singleShot(0, lambda: page.picked_model(*hit) if sketchtoolpm.alive(page) else None)
        return True


class _ViewOnly(QtCore.QObject):
    """fix300: hands the picker only the events of one view's viewport (an application-level filter)."""

    def __init__(self, picker, viewport):
        super().__init__()
        self.picker, self.viewport = picker, viewport

    def eventFilter(self, obj, event):
        if self.viewport is None or obj is not self.viewport or self.picker.page is None:
            return False
        return self.picker.eventFilter(obj, event)


# --------------------------------------------------------------------------- the page
class ConvertPage(sketchtoolpm.ToolPage):
    TITLE = TITLE
    ICON = "SKETCH_CONVERT_ENTITIES"
    PIXMAP = "Sketcher_Projection"
    TRANSACTION = TITLE

    def build(self):
        p = _params()
        self.picks = []         # (object, element) as picked
        self.extra = []         # inner loop edges added one by one or all at once
        self.made = []
        self.origin = {}        # converted entity: (object, element) it came from
        g = self.group("Entities to Convert")
        self.list = QtWidgets.QListWidget(g.body)
        self.list.setObjectName("SWConvertList")
        self.list.setFixedHeight(90)
        self.list.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.list.customContextMenuRequested.connect(self._list_menu)
        g.content.addWidget(self.list)
        self.chain = QtWidgets.QCheckBox("Select chain", g.body)
        self.chain.setObjectName("SWConvertSelectChain")
        self.chain.setChecked(p.GetBool("SelectChain", False))
        self.one_by_one = QtWidgets.QCheckBox("Inner loops one by one", g.body)
        self.one_by_one.setObjectName("SWConvertInnerOneByOne")
        self.one_by_one.setChecked(p.GetBool("InnerLoopsOneByOne", False))
        self.all_inner = QtWidgets.QPushButton("Select all inner loops", g.body)
        self.all_inner.setObjectName("SWConvertAllInnerLoops")
        self.all_inner.setFlat(True)
        # SolidWorks 2025: the converted entities can be construction geometry
        self.construction = QtWidgets.QCheckBox("Construction geometry", g.body)
        self.construction.setObjectName("SWConvertConstruction")
        self.construction.setChecked(p.GetBool("Construction", False))
        for w in (self.chain, self.one_by_one, self.all_inner, self.construction):
            g.content.addWidget(w)
        self.construction.toggled.connect(self.changed)
        self.chain.toggled.connect(self.changed)
        self.one_by_one.toggled.connect(self.changed)
        self.all_inner.clicked.connect(self._all_inner)
        self.show_note("Select edges, loops, faces or sketch entities to convert.")
        self.picker = _Picker(self)
        self.picker.install()
        # fix300: on the application too, as Mirror's: the sketch's own application-level filters took the
        # press on a model edge first, so FreeCAD selected it and the list stayed empty (Interface run 5)
        self._app_picker = None
        try:
            vp = Gui.ActiveDocument.ActiveView.graphicsView().viewport()
            self._app_picker = _ViewOnly(self.picker, vp)
            QtWidgets.QApplication.instance().installEventFilter(self._app_picker)
        except Exception as _fw_err:
            _fw_log("convertentities.py: app picker", _fw_err)
        self._enable()

    def _faces_with_inner(self):
        return [(o, s) for o, s in self.picks if inner_loops(o, s)]

    def _enable(self):
        # no greyed button: Select all inner loops shows while it has loops to take
        self.all_inner.setEnabled(True)
        self.all_inner.setVisible(self.one_by_one.isChecked() and bool(self._faces_with_inner()))

    def _label(self, obj, sub):
        from .fwsketch import silhouette
        if silhouette.is_silhouette(obj):
            return silhouette.name_of(obj)      # SolidWorks: Silhouette Edge<1>@Boss-Extrude1
        return "%s@%s" % (sub, obj.Label)

    def _list_menu(self, pos):
        item = self.list.itemAt(pos)
        menu = QtWidgets.QMenu(self.list)
        drop = menu.addAction("Delete")
        drop.setEnabled(item is not None)
        clear = menu.addAction("Clear Selections")
        chosen = menu.exec(self.list.mapToGlobal(pos))
        if chosen is drop and item is not None:
            del self.picks[self.list.row(item)]
            self._fill()
        elif chosen is clear:
            self.picks = []
            self.extra = []
            self._fill()

    def _fill(self):
        self.list.clear()
        for obj, sub in self.picks:
            self.list.addItem(self._label(obj, sub))
        self.changed()

    def picked_model(self, obj, sub):
        if (obj, sub) in self.picks:
            self.picks.remove((obj, sub))       # a second pick takes it out, as in SolidWorks
        else:
            self.picks.append((obj, sub))
        self._fill()

    def picked(self, sub):
        pass

    def selection_changed(self):
        pass

    def _all_inner(self):
        for obj, sub in self._faces_with_inner():
            for name in inner_loops(obj, sub):
                if (obj, name) not in self.picks:
                    self.picks.append((obj, name))
        self._fill()

    def source_of(self, sub):
        """The pick that made the converted entity `sub` ('Edge3'), else None."""
        if not sub.startswith("Edge"):
            return None
        made = self.origin.get(_index(sub))
        if made is None:
            return None
        chain, all_inner = self.chain.isChecked(), not self.one_by_one.isChecked()
        for pick in self.picks:
            if pick == made or (pick[0] == made[0] and made[1] in expand(self.sketch, pick[0], pick[1], chain, all_inner)):
                return pick
        return None

    def changed(self, *args):
        self._enable()
        self.undo_work()
        self.made = []
        self.origin = {}
        items = plan(self.sketch, self.picks, self.chain.isChecked(), not self.one_by_one.isChecked())
        if not items:
            _clear_preselection()
            self.show_note("Select edges, loops, faces or sketch entities to convert." if not self.picks else "")
            return
        self.begin()
        try:
            self.made = convert(self.sketch, items, self.origin, self.construction.isChecked())
        except Exception as error:
            self.undo_work()
            _clear_preselection()
            self.show_note("Could not convert: %s" % error, True)
            return
        sketchtoolpm._refresh(self.sketch)
        _clear_preselection()
        self.show_note("")

    def finish(self):
        p = _params()
        p.SetBool("SelectChain", self.chain.isChecked())
        p.SetBool("InnerLoopsOneByOne", self.one_by_one.isChecked())
        p.SetBool("Construction", self.construction.isChecked())

    def closing(self):
        if getattr(self, "_app_picker", None) is not None:
            try:
                QtWidgets.QApplication.instance().removeEventFilter(self._app_picker)
            except Exception as _fw_err:
                _fw_log("convertentities.py: app picker off", _fw_err)
            self._app_picker = None
        self.picker.remove()


def convert_now(sketch, picks):
    """Picks made before the command: converted at once, one Undo step."""
    p = _params()
    items = plan(sketch, picks, p.GetBool("SelectChain", False), not p.GetBool("InnerLoopsOneByOne", False))
    if not items:
        return []
    doc = sketch.Document
    doc.openTransaction(TITLE)
    try:
        new = convert(sketch, items, None, p.GetBool("Construction", False))
    except Exception as error:
        doc.abortTransaction()
        App.Console.PrintWarning("FreeCAD: Convert Entities: %s\n" % error)
        return []
    doc.commitTransaction()
    Gui.Selection.clearSelection()
    sketchtoolpm._refresh(sketch)
    return new


class ConvertCommand:
    def GetResources(self):
        return {"Pixmap": "Sketcher_Projection", "MenuText": TITLE,
                "ToolTip": "Converts model edges, faces or other sketches' entities into sketch entities",
                "CmdType": "ForEdit"}

    def IsActive(self):
        return contextbar.sketch_in_edit() is not None

    def Activated(self):
        sketch = contextbar.sketch_in_edit()
        if sketch is None:
            return
        picks = _picks_before(sketch)
        if picks and convert_now(sketch, picks):
            return
        sketchtoolpm.open_page(ConvertPage(sketch))


COMMAND = "SWStyle_ConvertEntities"


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, ConvertCommand())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: %s not added: %s\n" % (COMMAND, error))
