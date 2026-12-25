# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Selected Contours box on Extrude, Cut, Revolve and Revolved Cut.

SolidWorks: the feature's PropertyManager ends with a Selected Contours box. With it open, a
click inside an area bounded by sketch geometry picks that region (Sketch7-Region<1>), and a
click on a sketch entity picks the closed contour it belongs to (Sketch7-Contour<1>); the
feature is then made from the picked regions and contours only. When the sketch can't make a
feature as it is (overlapping or crossing geometry), the box opens by itself, waiting for picks.

FreeCAD makes a feature from the whole sketch. Here the picks are kept on a hidden 2D object
right after the sketch in the body ("Selected Contours"): it remakes the picked faces from the
sketch on every recompute (a region is kept as a point inside it, a contour as one of its
edges), and the feature's profile is that object. With no picks the profile is the sketch again.
While the box is open the sketch shows and the picked areas are shaded.

FreeCAD 26.3+ (Mod/FreeWorks NativeExtrudeFrom, off until the PC check shows the same solids): Extrude /
Cut From Offset, and From Surface/Face/Plane on a plane parallel to the sketch, are kept in the Pad /
Pocket's own Start (StartType, StartOffset, StartReference): no hidden profile object, and FreeCAD's
own file. The rest (Vertex, a sloped or curved face, Thin, picks) keeps the profile object.
"""
from . import editobj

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
import re
import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtGui, QtWidgets

from . import asmincontext
from . import otherbody
from . import pmfields
from . import safetimer

V = App.Vector
TYPES = ("PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Revolution", "PartDesign::Groove")
SKETCH = "Sketcher::SketchObject"
BOX = "SWStyle_SelectedContours"
LIST = "SWStyle_SelectedContoursList"
TITLE = "Selected Contours"
HINT = ("Pick a sketch entity for its closed contour, or pick inside an area bounded by "
        "sketch geometry for a region.")
SHADE = (0.93, 0.62, 0.5)        # the picked areas, as SolidWorks shades them


# ---- regions of a sketch ------------------------------------------------------------------

def _local(sketch):
    """The sketch's edges (not construction) in its own plane, as a shape.

    Built from the sketch's Geometry, which is in the sketch's plane already: once a feature has used
    a sketch whose geometry crosses itself, FreeCAD 1.1 can rebuild sketch.Shape with pieces left out
    (EX504: the lower half of the R24 circle went missing, so three of the four upright regions could
    no longer be picked and the Boss came out a "Null shape")."""
    try:
        geo = list(sketch.Geometry)
        edges = []
        for i, g in enumerate(geo):
            if sketch.getConstruction(i) or g.TypeId == "Part::GeomPoint":
                continue
            try:
                edges += g.toShape().Edges
            except Exception:
                continue
        if edges:
            wires = []
            for group in Part.sortEdges(edges):
                try:
                    wires.append(Part.Wire(group))
                except Exception:
                    wires += [Part.Wire([e]) for e in group]
            return Part.makeCompound(wires)
    except Exception as _fw_err:
        _fw_log("contours.py:74", _fw_err)
    shape = sketch.Shape.copy()
    shape.transformShape(sketch.getGlobalPlacement().inverse().toMatrix())
    return shape


def _external_edges(sketch):
    """The sketch's external (projected model) edges, in its own plane. SolidWorks' converted
    model edges are sketch lines and bound regions; FreeCAD keeps them as external geometry."""
    out = []
    try:
        for geo in list(sketch.ExternalGeo)[2:]:        # the first two are the sketch's own axes
            try:
                edge = geo.toShape()
            except Exception:
                continue
            if edge.Edges and edge.BoundBox.ZLength < 1e-7 and abs(edge.BoundBox.ZMin) < 1e-7:
                out.extend(edge.Edges)
    except Exception as _fw_err:
        _fw_log("contours.py:93", _fw_err)
    return out


def regions(sketch):
    """[face] the areas bounded by the sketch's geometry (with its external edges), in the
    sketch's own plane (z = 0)."""
    shape = _local(sketch)
    if not shape.Edges:
        return []
    external = _external_edges(sketch)
    if external:
        shape = Part.makeCompound(shape.Edges + external)
    bb = shape.BoundBox
    m = max(bb.DiagonalLength * 0.1, 1.0)
    big = Part.makePlane(bb.XLength + 2 * m, bb.YLength + 2 * m, V(bb.XMin - m, bb.YMin - m, 0))
    try:
        pieces, _map = big.generalFuse(shape.Edges)
    except Exception:
        return []
    corners = [v.Point for v in big.Vertexes]
    out = []
    for face in pieces.Faces:
        if any(v.Point.distanceToPoint(c) < 1e-7 for v in face.Vertexes for c in corners):
            continue          # the piece around everything
        out.append(face)
    return out


def _clear_corner(first, second):
    """Two straight segments meeting at a right or obtuse angle
    cannot intersect again. Allow only roundoff at a shared endpoint. Defer acute angles to OCC.
    """
    if first is None or second is None:
        return False
    for i, p in enumerate(first):
        for j, q in enumerate(second):
            if math.dist(p, q) <= 1e-10:
                a, b = first[1-i], second[1-j]
                return (a[0]-p[0])*(b[0]-p[0]) + (a[1]-p[1])*(b[1]-p[1]) <= 0
    return False


def _clearly_separate(sketch):
    """Only reject crossings when XY bounds or simple shared corners prove
    separation. Use the original sketch geometry, as _local does. No cache.
    """
    gap = 1e-5
    boxes = []
    try:
        for i, g in enumerate(sketch.Geometry):
            if sketch.getConstruction(i) or g.TypeId == "Part::GeomPoint":
                continue
            if isinstance(g, Part.LineSegment):
                a, b = g.StartPoint, g.EndPoint
                if a.z != 0 or b.z != 0 or (b-a).Length < gap:
                    return False
                ends = ((a.x, a.y), (b.x, b.y))
                box = min(a.x,b.x), max(a.x,b.x), min(a.y,b.y), max(a.y,b.y)
            elif isinstance(g, Part.Circle):
                p, r = g.Center, g.Radius
                if r < gap:
                    return False
                ends = None
                box = p.x-r, p.x+r, p.y-r, p.y+r
            else:
                return False
            if not all(math.isfinite(v) and abs(v) < 1e7 for v in box):
                return False
            boxes.append((*box, ends))
    except (AttributeError, RuntimeError, TypeError, ValueError, IndexError):
        return False
    if not boxes:
        return False
    active = []
    for left, right, bottom, top, ends in sorted(boxes, key=lambda b: b[0]):
        active = [row for row in active if row[0]+gap >= left]
        if len(active) > 64:
            return False  # bound the work for a column of aligned holes
        for _, low, high, other in active:
            if high+gap < bottom or low > top+gap:
                continue
            if not _clear_corner(ends, other):
                return False
        active.append((right, bottom, top, ends))
    return True


def crossing(sketch):
    """True when sketch geometry crosses or overlaps (SolidWorks then asks for contours)."""
    if _clearly_separate(sketch):
        return False
    edges = _local(sketch).Edges
    if len(edges) < 2:
        return False
    try:
        pieces, _map = edges[0].generalFuse(edges[1:])
    except Exception:
        return False
    return len(pieces.Edges) > len(edges)


def _needs_contours(picks, feature, sketch):
    """Only partition the plane when the tool may need a contour selection."""
    return bool(not picks and (not feature.isValid() or crossing(sketch)) and regions(sketch))


def _wire_open(sketch):
    """True when the sketch's edges are not all closed loops: FreeCAD then makes nothing of it ("Wire is not closed")."""
    ends = {}
    for edge in _local(sketch).Edges:
        if edge.isClosed():
            continue
        for v in (edge.Vertexes[0], edge.Vertexes[-1]):
            key = (round(v.X, 5), round(v.Y, 5))
            ends[key] = ends.get(key, 0) + 1
    return any(n != 2 for n in ends.values())


def quiet_start(native, sketches):
    """An Extrude or Cut starts from a sketch that needs a contour pick. FreeCAD computes it before our page is there to
    ask, each time with a red "Wire is not closed" in the Report view and the notification area. SolidWorks only asks for
    the contour, so errors stay out of those until the command has run (the log file keeps them). Not for Revolve:
    revolveaxis holds errors back there itself, and of two holders the last one to let go leaves them switched off."""
    if native not in ("PartDesign_Pad", "PartDesign_Pocket") or len(sketches) != 1 or safetimer.rebuilding():
        return
    from . import revolvepm
    try:
        if not _wire_open(sketches[0]) or not regions(sketches[0]):
            return
        owner = object()
        revolvepm._quiet(owner, True)
        QtCore.QTimer.singleShot(0, lambda: revolvepm._quiet(owner, False))
    except Exception as _fw_err:
        _fw_log("contours.py:quiet start", _fw_err)


def region_at(faces, point):
    """The smallest face holding point (a local point, z = 0), or None."""
    hits = [f for f in faces if f.isInside(V(point.x, point.y, 0), 1e-6, True)]
    return min(hits, key=lambda f: f.Area) if hits else None


def _element_map(sketch):
    try:
        return dict(sketch.Shape.ElementMap or {})
    except Exception:
        return {}


def stable_edge(sketch, edge_name):
    """A contour pick's key that stays with its entity when the sketch is edited: g<id>, the
    entity's geometry id from the sketch's element map (EdgeN renumbers when an entity before it
    is deleted, SolidWorks keeps the contour). EdgeN itself when the sketch has no map."""
    for mapped, element in _element_map(sketch).items():
        if element == edge_name and mapped.endswith(";SKT") and mapped[0] == "g" and "v" not in mapped:
            return mapped[:-4]
    return edge_name


def edge_name(sketch, key):
    """The sketch's EdgeN for a contour pick's key (g<id> or an older EdgeN), or None."""
    if key.startswith("Edge"):
        return key
    return _element_map(sketch).get(key + ";SKT")


def contour_of(sketch, edge_name_or_key, open_ok=False):
    """The closed wire of the sketch (local) holding that edge, or None. open_ok: an open chain
    counts too (SolidWorks takes an open contour for a Thin Feature: Triple Clamp's 3 mm slot cut
    from one line, Mid-Plane)."""
    shape = _local(sketch)
    name = edge_name(sketch, edge_name_or_key)
    if not name:
        return None
    try:
        edge = shape.getElement(name)
    except Exception:
        return None
    for wire in shape.Wires:
        if wire.isClosed() and any(e.isSame(edge) for e in wire.Edges):
            return wire
    if open_ok:
        for wire in shape.Wires:
            if any(e.isSame(edge) for e in wire.Edges):
                return wire
    return None


def open_picked(sketch, picks):
    """[wire] the open contours among the picks (they make a Thin Feature's wall, no area)."""
    out = []
    for pick in picks:
        kind, value = _parse(pick)
        if kind == "C" and contour_of(sketch, value) is None:
            wire = contour_of(sketch, value, open_ok=True)
            if wire is not None and not any(wire.isSame(w) for w in out):
                out.append(wire)
    return out


def _parse(pick):
    kind, _, rest = pick.partition(":")
    if kind == "R":
        x, y = (float(t) for t in rest.split(","))
        return "R", V(x, y, 0)
    return "C", rest


def _without_loose_lines(face):
    """An area without the lines that end inside it: extruded, they stayed in the solid as inner faces."""
    if all(e.Orientation in ("Forward", "Reversed") for e in face.Edges):
        return face
    try:
        wires = []
        for wire in face.Wires:
            edges = [e for e in wire.Edges if e.Orientation in ("Forward", "Reversed")]
            wires += [Part.Wire(group) for group in Part.sortEdges(edges)]
        clean = Part.makeFace(wires, "Part::FaceMakerBullseye").Faces
        if len(clean) == 1 and abs(clean[0].Area - face.Area) <= 1e-6 * max(face.Area, 1.0):
            return clean[0]
    except Exception as _fw_err:
        _fw_log("contours.py:loose lines", _fw_err)
    return face


def picked_faces(sketch, picks, clean=True):
    """[face] the picks make, in the sketch's own plane. clean: without the lines that end inside a picked area."""
    faces = regions(sketch)
    out = []
    wires = []
    for pick in picks:
        kind, value = _parse(pick)
        if kind == "R":
            face = region_at(faces, value)
            if face is not None and not any(face.isSame(f) for f in out):
                out.append(face)
        else:
            wire = contour_of(sketch, value)
            if wire is not None:
                wires.append(wire)
    if clean:
        out = [_without_loose_lines(f) for f in out]
    if wires:
        try:
            out.append(Part.makeFace(wires, "Part::FaceMakerBullseye"))
        except Exception:
            out += [Part.Face(w) for w in wires]
    return out


def _merged(faces, over=False):
    """over: they may lie over each other (the walls of two contours side by side). Left in pieces, FreeCAD lost some of
    them or made a broken solid; a profile object from an older file keeps them, for its faces keep their numbers."""
    if not faces:
        return Part.Shape()
    if len(faces) == 1:
        return faces[0]
    if over:
        faces = [f.reversed() if f.normalAt(0, 0).z < 0 else f for f in faces]      # only such ones are merged
    total = sum(f.Area for f in faces)
    fused = faces[0].fuse(faces[1:])
    if over:
        whole = _in_one_piece(fused.Faces)
        if whole is not None:
            return whole
        total = sum(f.Area for f in fused.Faces)
    shape = fused
    try:
        refined = fused.removeSplitter()
        # OpenCascade's refine can drop pieces of regions that wrap a hole (EX504: four regions round
        # a bore became one wrong face, then "Null shape"): keep it only when it covers the same area
        if refined.Faces and abs(sum(f.Area for f in refined.Faces) - total) <= 1e-6 * max(total, 1.0):
            shape = refined
        else:
            shape = _from_boundary(fused, total) or fused
    except Exception as _fw_err:
        _fw_log("contours.py:201", _fw_err)
    return Part.makeCompound(shape.Faces) if len(shape.Faces) > 1 else shape.Faces[0]


def _in_one_piece(faces):
    """Pieces that share edges as one face each. None when that does not come out right."""
    groups = []
    for face in faces:
        group, keys = [face], {e.hashCode() for e in face.Edges}
        for other in [g for g in groups if keys & g[1]]:
            groups.remove(other)
            group, keys = other[0] + group, keys | other[1]
        groups.append((group, keys))
    out = []
    try:
        for group, _keys in groups:
            merged = Part.Shell(group).removeSplitter().Faces if len(group) > 1 else group
            for face in merged:
                if not face.isValid():          # the lines still know the planes of the pieces: new ones
                    face = Part.makeFace([Part.Wire([Part.Edge(e.Curve, e.FirstParameter, e.LastParameter)
                                                     for e in w.OrderedEdges]) for w in face.Wires],
                                         "Part::FaceMakerBullseye").Faces[0]
                out.append(face.reversed() if face.normalAt(0, 0).z < 0 else face)
    except Exception as _fw_err:
        _fw_log("contours.py:in one piece", _fw_err)
        return None
    area = sum(f.Area for f in faces)
    if not all(f.isValid() for f in out) or abs(sum(f.Area for f in out) - area) > 1e-6 * max(area, 1.0):
        return None
    return Part.makeCompound(out) if len(out) > 1 else out[0]


def _from_boundary(fused, total):
    """The fused regions as faces rebuilt from their outline: the edges only one region has (outer
    loops and the loops round holes), made into faces with holes. None when it does not add up."""
    try:
        edges = fused.Edges
        faces = fused.Faces
        free = [e for e in edges if sum(1 for f in faces if any(x.isSame(e) for x in f.Edges)) == 1]
        if not free:
            return None
        wires = [w for w in Part.sortEdges(free)]
        loops = [Part.Wire(w) for w in wires]
        if not all(w.isClosed() for w in loops):
            return None
        face = Part.makeFace(loops, "Part::FaceMakerBullseye")
        if face.Faces and abs(sum(f.Area for f in face.Faces) - total) <= 1e-6 * max(total, 1.0):
            return face
    except Exception as _fw_err:
        _fw_log("contours.py:222", _fw_err)
    return None


def _sides(kind, t1, t2, reverse):
    """(thickness to the outside / left, thickness to the inside / right) of a thin wall."""
    if kind == "Mid-Plane":
        return t1 / 2.0, t1 / 2.0
    if kind == "Two-Direction":
        return (t2, t1) if reverse else (t1, t2)
    return (0.0, t1) if reverse else (t1, 0.0)


def _half(wire, d, left):
    """The band d wide along one side of an open wire, ends square (OCC's filled one-sided
    offset: a negative distance fills to the left of the wire's direction)."""
    try:
        band = wire.makeOffset2D(-d if left else d, join=2, fill=True, openResult=True)
        if band.Faces:
            return band.Faces[0] if len(band.Faces) == 1 else _merged(band.Faces)
    except Exception as _fw_err:
        _fw_log("contours.py:243", _fw_err)
    return _straight_band(wire, d, left)


def _straight_band(wire, d, left):
    """PATCH-MERGE (PM thread pkg110): a wire of straight lines in one line has no plane, so OCC
    cannot offset it (Revolve of a single open line with Thin Feature came out empty). The band
    is the rectangle beside it in the sketch plane (z = 0)."""
    edges = wire.Edges
    if not edges or any(not isinstance(e.Curve, Part.Line) for e in edges):
        return None
    a, b = wire.Vertexes[0].Point, wire.Vertexes[-1].Point
    if wire.OrderedVertexes:
        a, b = wire.OrderedVertexes[0].Point, wire.OrderedVertexes[-1].Point
    t = b - a
    if t.Length < 1e-9:
        return None
    t.normalize()
    if any(abs(abs(e.Curve.Direction.dot(t)) - 1.0) > 1e-9 for e in edges):
        return None
    n = V(0, 0, 1).cross(t)
    if not left:
        n = -n
    n.multiply(d)
    return Part.Face(Part.makePolygon([a, b, b + n, a + n, a]))


def _rounded(wire, radius, left_d, right_d):
    """SolidWorks' Auto-fillet corners: an open chain of lines with a round at each corner, the
    round's inside radius `radius` (the chain is the wall's one edge or its middle, so the round on
    the chain is wider by the wall on the inside of the bend). Arcs and lines in one line stay."""
    edges = wire.OrderedEdges if hasattr(wire, "OrderedEdges") else wire.Edges
    if radius <= 0 or len(edges) < 2 or any(not isinstance(e.Curve, Part.Line) for e in edges):
        return wire
    pts = [v.Point for v in wire.OrderedVertexes]
    if len(pts) != len(edges) + 1:
        return wire
    starts = [pts[0]]
    arcs = []
    for i in range(1, len(pts) - 1):
        a, p, b = pts[i - 1], pts[i], pts[i + 1]
        u = p - a
        w = b - p
        if u.Length < 1e-9 or w.Length < 1e-9:
            return wire
        u.normalize()
        w.normalize()
        turn = u.cross(w).z
        if abs(turn) < 1e-9:
            arcs.append(None)
            starts.append(p)
            continue
        r = radius + (left_d if turn > 0 else right_d)
        half = math.acos(max(-1.0, min(1.0, (-u).dot(w)))) / 2.0      # half the corner's angle
        back = r / math.tan(half)
        p1 = p - u * back
        p2 = p + w * back
        mid = -u + w
        mid.normalize()
        centre = p + mid * (r / math.sin(half))
        towards = p - centre
        towards.normalize()
        arcs.append((p1, centre + towards * r, p2))
        starts.append(None)
    edges_out = []
    here = pts[0]
    for i in range(1, len(pts)):
        arc = arcs[i - 1] if i - 1 < len(arcs) else None
        end = arc[0] if arc is not None else pts[i]
        if (end - here).Length > 1e-9:
            edges_out.append(Part.LineSegment(here, end).toShape())
        if arc is not None:
            edges_out.append(Part.Arc(arc[0], arc[1], arc[2]).toShape())
            here = arc[2]
        else:
            here = end
    try:
        return Part.Wire(edges_out)
    except Exception as _fw_err:
        _fw_log("contours.py:_rounded", _fw_err)
        return wire


def thin_faces(wires, kind, t1, t2, reverse, part="wall", fillet=0.0, own=True):
    """[face] the thin wall of each wire (in its plane, z = 0). With Cap ends the solid is the
    whole outer face (part="outer") less a cavity of the inner face (part="inner"). fillet: the
    Auto-fillet corners radius of an open chain (0: sharp corners). own: False for a wall saved
    before thinwall made those that FreeCAD's offset cannot."""
    from . import thinwall
    out_d, in_d = _sides(kind, t1, t2, reverse)
    out = []
    for wire in wires:
        if fillet > 0 and not wire.isClosed():
            wire = _rounded(wire, fillet, out_d, in_d)
        if own and (wire.isClosed() or part != "inner") and thinwall.for_pieces(wire):
            out += thinwall.faces(wire, out_d, in_d, part)
        elif wire.isClosed():
            face = Part.Face(wire)
            if face.normalAt(0, 0).z < 0:
                face.reverse()
            outer = face.makeOffset2D(out_d, join=2) if out_d > 0 else face
            try:
                inner = face.makeOffset2D(-in_d, join=2) if in_d > 0 else face
            except Exception as _fw_err:
                raise RuntimeError(thinwall.TOO_THICK) from _fw_err
            if part == "outer":
                out += outer.Faces
            elif part == "inner":
                out += inner.Faces
            else:
                out += outer.cut(inner).Faces
        elif part == "inner":
            continue
        else:
            for d, left in ((out_d, True), (in_d, False)):
                if d > 0:
                    band = _half(wire, d, left)
                    if band is not None:
                        out.append(band)
    return out


def _reference_shape(obj, sub):
    """The shape of a From reference (or its face or vertex sub) where it stands in the document, like the
    sketch's global placement. Part.getShape leaves out the body and the groups the object stands in."""
    shape = Part.getShape(obj, sub, needSubElement=True) if sub else Part.getShape(obj)
    if hasattr(obj, "getGlobalPlacement") and not shape.isNull():
        outer = obj.getGlobalPlacement().multiply(obj.Placement.inverse())
        if not outer.isIdentity(1e-12):
            shape = shape.copy()
            shape.Placement = outer.multiply(shape.Placement)
    return shape


def _from_distance(sketch, opts):
    """How far along the sketch's normal the feature starts (SolidWorks' From)."""
    mode = getattr(opts, "From", "") or "Sketch Plane"
    if mode == "Offset":
        return float(opts.FromOffset)
    if mode not in ("Surface/Face/Plane", "Vertex"):
        return 0.0
    ref = opts.FromRef
    if not ref or ref[0] is None:
        return 0.0
    place = sketch.getGlobalPlacement()
    normal = place.Rotation.multVec(V(0, 0, 1))
    obj, subs = ref
    shape = _reference_shape(obj, subs[0] if subs else "")
    if mode == "Vertex":
        if not shape.Vertexes:
            raise RuntimeError("From Vertex needs a vertex")
        return (shape.Vertexes[0].Point - place.Base).dot(normal)
    face = _from_face(sketch, opts, shape)
    if face is not None:
        return 0.0              # profile_shape lays the profile onto the face itself
    # a flat face parallel to the sketch, measured on its plane: a reference plane's face has no end, and
    # its centre of mass is a random huge number once it is turned
    return (shape.Faces[0].Surface.Position - place.Base).dot(normal)


def _from_face(sketch, opts, shape=None):
    """From Surface/Face/Plane on a face that is not a plane parallel to the sketch (a sloped plane,
    a curved face): the face, in global coordinates; None when the start is a plain distance.
    SolidWorks starts the feature on such a face too: each point of the profile starts where the
    face is above it, and the far end is the face moved by the depth."""
    if (getattr(opts, "From", "") or "") != "Surface/Face/Plane":
        return None
    if shape is None:
        ref = opts.FromRef
        if not ref or ref[0] is None:
            return None
        obj, subs = ref
        shape = _reference_shape(obj, subs[0] if subs else "")
    faces = shape.Faces
    if not faces:
        raise RuntimeError("From Surface/Face/Plane needs a face or a plane")
    face = faces[0]
    normal = sketch.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
    if face.Surface.TypeId == "Part::GeomPlane":
        u, v = face.Surface.parameter(face.CenterOfMass)
        if abs(abs(face.normalAt(u, v).dot(normal)) - 1.0) <= 1e-6:
            return None
        # a flat face or a plane counts as its whole plane (a datum plane's square is only drawn)
        place = sketch.getGlobalPlacement()
        plane = face.Surface.copy()
        plane.Position = plane.projectPoint(place.Base)
        r = 4.0 * (plane.Position - place.Base).Length + 1.0e4
        return plane.toShape(-r, r, -r, r)
    return face


def _within(face):
    """Points all over the face."""
    u0, u1, v0, v1 = face.ParameterRange
    spots = [face.valueAt(u0 + (u1 - u0) * (i + 0.45) / 5, v0 + (v1 - v0) * (k + 0.55) / 5) for i in range(5) for k in range(5)]
    return [p for p in spots if face.isInside(p, 1e-7, False)] or [face.CenterOfMass]


def _over(face, shape, heights):
    """The pieces of face straight above or below the flat shape, looked for layer by layer between the heights."""
    faces = []
    for low, high in zip(heights, heights[1:]):
        prism = shape.extrude(V(0, 0, high - low))
        prism.translate(V(0, 0, low))
        faces += [f for f in face.common(prism).Faces if f.Area > 1e-9]
    return faces


def _missed(face, pieces):
    """The heights where face lies over the middle of its pieces, when one of these places is in none of the pieces."""
    if isinstance(face.Surface, Part.Plane):
        return []
    for piece in pieces:
        spots = _within(piece)
        p = spots[len(spots) // 2]
        try:
            hits = Part.Line(V(p.x, p.y, 0), V(p.x, p.y, 1)).intersect(face.Surface)[0]
        except Exception:
            continue                        # (the line lies in the surface)
        hits = [V(h.X, h.Y, h.Z) for h in hits]
        hits = [h for h in hits if face.isInside(h, 1e-6, False)]
        if any(not any(f.isInside(h, 1e-4, True) for f in pieces) for h in hits):
            return sorted(h.z for h in hits)
    return []


def _onto(sketch, shape, face):
    """The profile (flat, in the sketch's own coordinates) laid onto face along the sketch's normal:
    the part of the face straight above or below it."""
    local = face.copy()
    local.transformShape(sketch.getGlobalPlacement().inverse().toMatrix())
    box = local.BoundBox
    if not box.isValid() or box.ZLength < 0:
        raise RuntimeError("The From face has no size")
    low, high = box.ZMin - 1.0, box.ZMax + 1.0
    faces = _over(local, shape, (low, high))
    missed = _missed(local, faces)
    if missed:              # FreeCAD can lose a piece of a round face, on a torus for example: in layers it finds it
        faces = _over(local, shape, [low] + [(a + b) / 2.0 for a, b in zip(missed, missed[1:])] + [high])
        if _missed(local, faces):
            raise RuntimeError("The profile can't be laid onto the From face")
    if not faces:
        raise RuntimeError("The profile does not lie over the From face")
    if len(faces) > 1:
        # a face that wraps round (a cylinder) lies over the profile twice: keep the side the sketch
        # looks at (highest along its normal), piece by piece where the pieces do not overlap
        kept, columns, covered = [], [], 0.0
        for f in sorted(faces, key=lambda f: -f.CenterOfMass.z):
            # (not only at its middle: the piece above may be split just there, by the seam of the cylinder)
            under = [any(c.isInside(p, 1e-7, False) for c in columns) for p in _within(f)]
            if any(under) and covered > shape.Area * (1.0 - 1e-3):
                continue                    # the whole profile lies on the side already kept, but for strips beside it
            if any(under):
                rest = f.cut(columns)       # under pieces already kept
                pieces = [r for r in rest.Faces if abs(r.extrude(V(0, 0, 1.0)).Volume) > 1e-3 * shape.Area]
            else:
                pieces = [f]
            for piece in pieces:
                col = piece.extrude(V(0, 0, 2.0 * (high - low) + 2.0))
                col.translate(V(0, 0, low - high - 1.0))
                kept.append(piece)
                columns.append(col)
                covered += abs(col.Volume) / (2.0 * (high - low) + 2.0)
        faces = kept
    laid = faces[0] if len(faces) == 1 else Part.makeCompound(faces)
    # the face must cover the whole profile: its shadow on the sketch plane is the profile's area
    shadow = sum(abs(f.extrude(V(0, 0, 1.0)).Volume) for f in faces)
    if shadow < shape.Area * (1.0 - 1e-2):      # (a curved face's volume is integrated: not exact)
        raise RuntimeError("The From face does not cover the whole profile")
    if shadow > shape.Area * 1.05:              # twice over it, or a cut of the face that went wrong
        raise RuntimeError("The profile can't be laid onto the From face")
    return laid


_PIECE = re.compile(r"^(.*?)((?:;D[0-9a-f]+)+)(?=;|$)")


def _pieces_named(shape):
    """The pieces of one line or arc of the sketch have the same name, and FreeCAD tells them apart with a random number: another one at
    every rebuild, so all that is picked on the walls they make was lost each time and had to be found again. Here they
    are numbered along their line, with how many there are: the same names as long as it is cut into as many pieces."""
    if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PiecesKeepNames", True):
        return
    try:
        count = {"Face": len(shape.Faces), "Edge": len(shape.Edges), "Vert": len(shape.Vertexes)}
        table = [(element, name) for element, names in shape.ElementReverseMap.items()      # (it can name more than there are)
                 if int(element.lstrip("FaceEdgVrtx")) <= count.get(element[:4], 0)
                 for name in ([names] if isinstance(names, str) else names)]
        groups = {}
        for element, name in table:
            found = _PIECE.match(name) if element[:4] in ("Edge", "Vert") else None
            if found:                               # (each piece still has the whole line or circle under it)
                at = shape.getElement(element).FirstParameter if element[:4] == "Edge" else 0.0
                groups.setdefault((element[:4], found[1], re.sub(";D[0-9a-f]+(?=;|$)", "", name[found.end():])), []).append(
                    (at, int(element.lstrip("EdgeVrtx")), found[0]))
        news = {}
        for (_kind, start, _rest), members in groups.items():
            numbers, line, before = [], 0, None
            for at, number, old in sorted(members):
                line += before is None or at - before > 1e-6        # (the same piece can be there twice, on both sides)
                numbers.append((line, number, old))
                before = at
            for number, (_line, _number, old) in enumerate(sorted(numbers), 1):
                news[old] = "%s;_%x" % (start, len(members) * 256 + number)
        if not news:
            return
        ways = re.compile("(?:%s)(?!;D|[0-9a-f])" % "|".join(re.escape(old) for old in sorted(news, key=len, reverse=True)))
        changed = {ways.sub(lambda old: news[old[0]], name): element for element, name in table}
        if len(changed) == len(table):              # (two of the same name would be told apart by chance again)
            shape.ElementMap = {}
            shape.ElementMap = changed
    except Exception as err:
        _fw_log("contours.py:pieces", err)


def profile_shape(sketch, picks, opts=None, part=None, at=None):
    """The faces the feature is made from, placed with the sketch: the picks (or the whole
    sketch), as a thin wall when Thin is on, moved to where From says (or to `at` along the
    sketch's normal). part: "outer" or "inner" for a thin feature with Cap ends."""
    thin = opts is not None and getattr(opts, "Thin", False)
    if part is None:
        part = "outer" if thin and getattr(opts, "CapEnds", False) else "wall"
    if picks:
        from . import contourfollow
        picks = contourfollow.follow(opts, sketch, picks)       # the same areas after a change of the sketch
        faces = picked_faces(sketch, picks, getattr(opts, CLEAN_AREAS, True))
        wires = [w for f in faces for w in f.Wires]
        if thin:
            wires += open_picked(sketch, picks)
    else:
        local = _local(sketch)
        wires = local.Wires
        faces = []
        if not thin:
            closed = [w for w in wires if w.isClosed()]
            if closed:
                try:
                    faces = Part.makeFace(closed, "Part::FaceMakerBullseye").Faces
                except Exception:
                    faces = [Part.Face(w) for w in closed]
    if thin:
        from . import thinwall
        rounds = float(getattr(opts, "FilletRadius", 0) or 0) if getattr(opts, "AutoFillet", False) else 0.0
        faces = thin_faces(wires, opts.ThinType or "One-Direction", float(opts.ThinT1), float(opts.ThinT2),
                           bool(opts.ThinReverse), part, rounds, thinwall.own(opts))
        if getattr(opts, ONE_WALL, False):      # facing the same way, both halves of a straight wall merge into one
            faces = [f.reversed() if f.normalAt(0, 0).z < 0 else f for f in faces]
    shape = _merged(faces, thinwall.own(opts) if thin else bool(picks) and getattr(opts, CLEAN_AREAS, True))
    if shape.isNull():
        return shape
    if picks and opts is not None and getattr(opts, "FlipSide", False):
        shape = _outside(sketch, shape)
    elif flipped(opts):                         # no picks: Thin Feature or From with Flip side to cut
        shape = _outside(sketch, shape)
    if flipped(opts):
        shape = _beside_axis(sketch, shape, faces, opts)
    d = _from_distance(sketch, opts) if opts is not None else 0.0
    start = _from_face(sketch, opts) if opts is not None and at is None else None
    if start is not None:
        shape = _onto(sketch, shape, start)
    if at is not None:
        d = float(at)
    if abs(d) > 1e-12:
        shape.translate(V(0, 0, d))
    frame = _frame(sketch, getattr(opts, "AxisRef", "") if opts is not None else "")
    if frame.isIdentity():
        shape.Placement = _in_body(sketch, opts).multiply(shape.Placement)
    else:
        # the geometry itself in the frame's coordinates (a rigid transformShape only moves the
        # shape's location, and the object's Placement would then lose the frame)
        shape = shape.transformed(frame.inverse().multiply(shape.Placement).toMatrix(), True)
        # (transformed with copy, not transformGeometry: that turned circles and arcs into
        # B-splines, so a revolved hole was no longer a true torus or cylinder and came out
        # 0.5-3 % off in volume)
        shape.Placement = _in_body(sketch, opts).multiply(frame)
    _pieces_named(shape)
    return shape


def _in_body(sketch, helper):
    """The sketch's place in the body that uses the profile: PartDesign reads a profile's Placement there."""
    body = helper.getParentGeoFeatureGroup() if hasattr(helper, "getParentGeoFeatureGroup") else None
    if body is None:
        body = sketch.getParentGeoFeatureGroup()
    place = sketch.getGlobalPlacement()
    return body.getGlobalPlacement().inverse().multiply(place) if body is not None else place


def _outside(sketch, shape):
    """Flip side to cut with picked contours: a square larger than the part, less the picks."""
    centre = shape.BoundBox.Center
    box = _part_box(sketch, shape)
    # (the body's own shape is too small a measure: this cut has made it smaller)
    from . import flipside
    r = flipside.reach(max(abs(x - c) for x, c in ((box.XMin, centre.x), (box.XMax, centre.x), (box.YMin, centre.y),
                                                   (box.YMax, centre.y))))
    square = Part.makePlane(2 * r, 2 * r, V(centre.x - r, centre.y - r, 0))
    out = square.cut(shape)
    return Part.makeCompound(out.Faces) if len(out.Faces) > 1 else out.Faces[0]


def _beside_axis(sketch, shape, faces, opts):
    """Flip side to cut in a Cut-Revolve: only the profile's side of the axis (FreeCAD cannot turn a face that
    crosses it)."""
    groove = next((o for o in opts.InList if o.TypeId == "PartDesign::Groove" and o.Profile[0] == opts), None)
    if groove is None:
        return shape
    from . import flipside
    line = flipside.axis_line(groove, sketch)
    if line is None:
        return shape
    p, d = line
    n = V(-d.y, d.x, 0)
    if sum((f.CenterOfMass - p).dot(n) * f.Area for f in faces) < 0:
        n = n * -1
    box = shape.BoundBox
    r = box.DiagonalLength + (box.Center - p).Length
    corners = [p - d * r, p + d * r, p + d * r + n * r, p - d * r + n * r]
    half = Part.Face(Part.makePolygon(corners + corners[:1]))
    out = shape.common(half)
    return Part.makeCompound(out.Faces) if len(out.Faces) > 1 else out.Faces[0]


# FlipSide did nothing without picks up to 0.5.4. A profile object only gets it there when it is ticked from now on,
# so that no saved part changes.
FLIP_ALL = "FlipSideWithoutPicks"


def flipped(opts):
    """Flip side to cut is on and has an effect."""
    return opts is not None and bool(getattr(opts, "FlipSide", False)) and \
        bool(getattr(opts, "Picks", None) or getattr(opts, FLIP_ALL, False))


def _part_box(sketch, shape):
    """The box round shape and every solid of the sketch's body, in the sketch's coordinates."""
    box = App.BoundBox(shape.BoundBox)
    body = _body(sketch)
    try:
        inv = sketch.Placement.inverse().toMatrix()     # the features' shapes are in the body's coordinates
        for o in (body.Group if body is not None else ()):
            if o.isDerivedFrom("PartDesign::Feature") and not o.Shape.isNull() and o.Shape.Solids:
                box.add(o.Shape.BoundBox.transformed(inv))
    except Exception as _fw_err:
        _fw_log("contours.py:part box", _fw_err)
    return box


def names(sketch, picks):
    """The list's entries: Sketch7-Region<1>, Sketch7-Contour<1> ... in the order picked."""
    count = {"R": 0, "C": 0}
    out = []
    for pick in picks:
        kind = pick[0]
        count[kind] += 1
        out.append("%s-%s<%d>" % (sketch.Label, "Region" if kind == "R" else "Contour", count[kind]))
    return out


# ---- the hidden profile object ------------------------------------------------------------

FROM_MODES = ("Sketch Plane", "Surface/Face/Plane", "Vertex", "Offset")
THIN_TYPES = ("One-Direction", "Mid-Plane", "Two-Direction")
# A wall on both sides of one straight line is two faces. A Revolve turned them into two solids that touch. Only a
# Revolve that gets its profile object from now on has this mark: the merged wall numbers its faces differently, and a
# saved part's fillets must not move to other edges.
ONE_WALL = "WallInOnePiece"
# A line that ends inside a picked area stayed in the solid as a loose inner face. A profile object from an older file
# keeps it, so that the part's faces keep their numbers.
CLEAN_AREAS = "AreasWithoutLooseLines"


def options(obj, new=False):
    """Adds From and Thin Feature to a profile object (also to one from an older file)."""
    have = obj.PropertiesList
    for kind, name, group, tip in (
            ("App::PropertyString", "From", "From", "Sketch Plane, Surface/Face/Plane, Vertex or Offset"),
            ("App::PropertyDistance", "FromOffset", "From", "Offset: how far from the sketch plane it starts"),
            ("App::PropertyLinkSub", "FromRef", "From", "Surface/Face/Plane or Vertex: where it starts"),
            ("App::PropertyBool", "Thin", "Thin Feature", "A thin wall along the profile instead of its area"),
            ("App::PropertyString", "ThinType", "Thin Feature", "One-Direction, Mid-Plane or Two-Direction"),
            ("App::PropertyLength", "ThinT1", "Thin Feature", "Thickness (Direction 1)"),
            ("App::PropertyLength", "ThinT2", "Thin Feature", "Thickness of Direction 2 (Two-Direction)"),
            ("App::PropertyBool", "ThinReverse", "Thin Feature", "The wall goes to the other side"),
            ("App::PropertyBool", "CapEnds", "Thin Feature",
             "Cap ends: the thin base extrude is closed at both ends (a hollow body)"),
            ("App::PropertyLength", "CapT", "Thin Feature", "Cap Thickness"),
            ("App::PropertyBool", "AutoFillet", "Thin Feature",
             "Auto-fillet corners: a round at each corner of an open profile's wall"),
            ("App::PropertyLength", "FilletRadius", "Thin Feature", "Auto-fillet corners: the rounds' inside radius"),
            ("App::PropertyBool", "FlipSide", "Selected Contours",
             "Flip side to cut: the cut takes away everything outside the picked contours"),
            ("App::PropertyString", "AxisRef", "Selected Contours",
             "The sketch's construction line (AxisN) a revolve turns about: this object's V axis")):
        if name not in have:
            obj.addProperty(kind, name, group, tip)
    if CLEAN_AREAS not in have:
        obj.addProperty("App::PropertyBool", CLEAN_AREAS, TITLE, "Lines that end inside a picked area are left out",
                        8 | 16, False, True)
        if new:
            setattr(obj, CLEAN_AREAS, True)
    if not obj.From:
        obj.From = "Sketch Plane"
    if not obj.ThinType:
        obj.ThinType = "One-Direction"
    if float(obj.ThinT1) <= 0:
        obj.ThinT1 = 1.0
    if float(obj.ThinT2) <= 0:
        obj.ThinT2 = 1.0
    if float(obj.CapT) <= 0:
        obj.CapT = float(obj.ThinT1)
    if float(obj.FilletRadius) <= 0:
        obj.FilletRadius = 1.0


def needed(obj):
    """The feature needs its profile object (not just the sketch)."""
    return bool(obj.Picks) or (obj.From or "Sketch Plane") != "Sketch Plane" or bool(obj.Thin) or \
        bool(getattr(obj, "FlipSide", False))


class SelectedContours:
    Type = "SWStyle::SelectedContours"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Sketch", TITLE, "The sketch the contours come from")
        obj.addProperty("App::PropertyStringList", "Picks", TITLE,
                        "R:x,y = the region around that sketch point; C:g<id> = the contour of that entity (geometry id; older files: C:EdgeN)")
        options(obj, True)
        from . import thinwall
        thinwall.add_mark(obj, True)

    def execute(self, obj):
        if obj.Sketch is None:
            if any(getattr(o, "Profile", None) and o.Profile[0] == obj for o in obj.InList):
                raise RuntimeError("The sketch of this feature is missing.")
            return
        part = None
        if getattr(obj, "Thin", False) and getattr(obj, "CapEnds", False):
            # Cap ends only where SolidWorks offers it (a first, base extrude): anywhere else the stored
            # tick must not turn the thin wall into the whole outer area (alloy wheel ring, real-use pass)
            users = [o for o in obj.InList if getattr(o, "Profile", None) and o.Profile[0] == obj]
            if users and not any(caps_allowed(u) for u in users):
                part = "wall"
        shape = profile_shape(obj.Sketch, obj.Picks, obj, part=part)
        obj.Shape = shape
        if not shape.isNull():
            obj.Placement = shape.Placement

    def onDocumentRestored(self, obj):
        obj.Proxy = self
        options(obj)
        from . import contourfollow, thinwall
        contourfollow.remember(obj, self.__dict__.pop("from_file", None))
        thinwall.add_mark(obj, False)
        thinwall.remember(obj)
        try:        # contour picks from older files (EdgeN): keyed by the entity from now on
            picks = list(obj.Picks)
            new = [("C:" + stable_edge(obj.Sketch, p[2:])) if p.startswith("C:Edge") and obj.Sketch is not None else p
                   for p in picks]
            if new != picks:
                obj.Picks = new
        except Exception as _fw_err:
            _fw_log("contours.py:restore", _fw_err)

    def dumps(self):
        from . import contourfollow
        return contourfollow.saved(self)

    def loads(self, state):
        if state:
            self.from_file = state


def _view_owner(view):
    """The object whose view provider is view. FreeCAD restores these views from a file without
    calling attach() (dumps() keeps nothing), so the object is found on first need."""
    obj = getattr(view, "Object", None)
    if obj is not None:
        return obj
    for doc in App.listDocuments().values():
        for o in doc.Objects:
            try:
                vo = o.ViewObject
                if vo is not None and vo.Proxy is view:
                    view.Object = o
                    return o
            except Exception as _fw_err:
                _fw_log("contours.py:495", _fw_err)
    return None


class SelectedContoursView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object
        try:
            vobj.ShowInTree = False
        except Exception as _fw_err:
            _fw_log("contours.py:508", _fw_err)

    def onChanged(self, vobj, prop):
        # a reopened file: FreeCAD restores the view properties (and calls this), not attach()
        if getattr(self, "Object", None) is None:
            try:
                self.Object = vobj.Object
            except Exception as _fw_err:
                _fw_log("contours.py:516", _fw_err)

    def getIcon(self):
        return "Sketcher_Sketch"

    def claimChildren(self):
        sketch = getattr(_view_owner(self), "Sketch", None)
        return [sketch] if sketch is not None else []

    def onDelete(self, vobj, subelements):
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


class CapCavity:
    """The cavity of a thin extrude with Cap ends: the profile's inner face, in the middle of the
    extrude, for a hidden Pocket (Midplane, CavityLength) right after it."""
    Type = "SWStyle::CapCavity"

    def __init__(self, obj):
        obj.Proxy = self
        obj.addProperty("App::PropertyLink", "Source", TITLE, "The Selected Contours of the extrude")
        obj.addProperty("App::PropertyLink", "Feature", TITLE, "The thin extrude the caps close")
        obj.addProperty("App::PropertyLength", "CavityLength", TITLE, "Extrude length less the two caps")

    def execute(self, obj):
        src, pad = obj.Source, obj.Feature
        if src is None or pad is None or src.Sketch is None:
            return
        sketch = src.Sketch
        place = _in_body(sketch, obj)
        normal = place.Rotation.multVec(V(0, 0, 1))
        solid = Part.getShape(pad)
        if solid.isNull() or not solid.Vertexes:
            raise RuntimeError("Cap ends: the extrude has no shape yet")
        zs = [(v.Point - place.Base).dot(normal) for v in solid.Vertexes]
        cap = float(src.CapT)
        length = max(zs) - min(zs) - 2 * cap
        if length <= 1e-6:
            raise RuntimeError("Cap Thickness is too large for the extrude's depth")
        obj.CavityLength = length
        shape = profile_shape(sketch, src.Picks, src, part="inner", at=(max(zs) + min(zs)) / 2.0)
        if shape.isNull():
            raise RuntimeError("Cap ends need a closed profile")
        obj.Shape = shape
        obj.Placement = shape.Placement

    def onDocumentRestored(self, obj):
        obj.Proxy = self

    def dumps(self):
        return None

    def loads(self, state):
        return None


def is_helper(obj):
    return getattr(getattr(obj, "Proxy", None), "Type", None) == SelectedContours.Type


def cavity_of(feature):
    """The hidden Cap ends pocket of a thin extrude, or None."""
    for obj in feature.InList:
        if obj.TypeId == "PartDesign::Pocket" and getattr(obj, "Profile", None) and \
                getattr(getattr(obj.Profile[0], "Proxy", None), "Type", None) == CapCavity.Type and \
                obj.Profile[0].Feature == feature:
            return obj
    return None


def caps_allowed(feature):
    """SolidWorks shows Cap ends on a thin base extrude with a closed profile only."""
    if feature.TypeId != "PartDesign::Pad" or getattr(feature, "BaseFeature", None) is not None:
        return False
    sketch = sketch_of(feature)
    if sketch is None:
        return False
    helper = helper_of(feature)
    try:
        if helper is not None and helper.Picks:
            wires = [w for f in picked_faces(sketch, helper.Picks) for w in f.Wires]
        else:
            wires = _local(sketch).Wires
    except Exception:
        return False
    return bool(wires) and all(w.isClosed() for w in wires)


def _set_caps(feature, helper, on, kept=None):
    """Makes or removes the hidden cavity pocket of a thin extrude with Cap ends. kept: the picks on it (thinpicks.Kept)."""
    pocket = cavity_of(feature)
    doc = feature.Document
    body = _body(feature)
    if not on:
        if pocket is not None:
            cav = pocket.Profile[0]
            if body is not None and body.Tip == pocket:
                body.Tip = feature
            for obj in (pocket, cav):
                if body is not None:
                    body.removeObject(obj)
            if kept is not None:
                kept.give(feature)      # before FreeCAD empties the links to it
            for obj in (pocket, cav):
                doc.removeObject(obj.Name)
        return None
    if pocket is not None:
        return pocket
    cav = doc.addObject("Part::Part2DObjectPython", "CapCavity")
    CapCavity(cav)
    cav.Label = feature.Label + " Cap ends profile"
    cav.Source = helper
    cav.Feature = feature
    pocket = doc.addObject("PartDesign::Pocket", "CapEnds")
    pocket.Label = feature.Label + " Cap ends"
    if body is not None:
        body.insertObject(cav, feature, True)
        body.insertObject(pocket, cav, True)
    pocket.Profile = (cav, [])
    pocket.Type = "Length"
    pocket.SideType = "Symmetric"
    pocket.setExpression("Length", cav.Name + ".CavityLength")
    if App.GuiUp:
        SelectedContoursView(cav.ViewObject)
        cav.ViewObject.Visibility = False
        try:
            pocket.ViewObject.ShowInTree = False
        except Exception as _fw_err:
            _fw_log("contours.py:647", _fw_err)
    if body is not None and body.Tip == feature:
        body.Tip = pocket
    return pocket


def helper_of(feature):
    profile = feature.Profile[0] if getattr(feature, "Profile", None) else None
    return profile if profile is not None and is_helper(profile) else None


def sketch_of(feature):
    profile = feature.Profile[0] if getattr(feature, "Profile", None) else None
    if profile is None:
        return None
    if is_helper(profile):
        return profile.Sketch
    if profile.TypeId != SKETCH:
        return None
    from . import flipside
    return flipside.source_of(feature)      # Flip side to cut: the sketch its profile is made from


def _body(obj):
    for parent in obj.InList:
        if parent.TypeId == "PartDesign::Body":
            return parent
    return None


def _axis_to(feature, old, new):
    """References to the profile's own axes follow the profile: FreeCAD finds a sketch's axes
    (N_Axis, V_Axis, H_Axis, AxisN = its Nth construction line) only on the feature's profile.
    A construction line axis becomes the profile object's V_Axis (its frame is laid on it)."""
    axis = getattr(feature, "ReferenceAxis", None)
    if not axis or axis[0] != old or not axis[1]:
        return
    sub = axis[1][0]
    if is_helper(new) and sub.startswith("Axis") and (sub[4:].isdigit() or sub == "Axis"):
        new.AxisRef = "Axis%d" % int(sub[4:] or 0)       # FreeCAD reads Axis0 back as "Axis"
        new.recompute()
        feature.ReferenceAxis = (new, ["V_Axis"])
    elif is_helper(old) and getattr(old, "AxisRef", "") and sub == "V_Axis":
        feature.ReferenceAxis = (new, [old.AxisRef])
    elif sub in ("N_Axis", "V_Axis", "H_Axis"):
        feature.ReferenceAxis = (new, list(axis[1]))


def _construction_axis(sketch, name):
    """(start, end) in the sketch's plane of its construction line AxisN, or None."""
    try:
        n = int(name[4:])
    except ValueError:
        return None
    lines = [g for i, g in enumerate(sketch.Geometry)
             if sketch.getConstruction(i) and g.TypeId == "Part::GeomLineSegment"]
    if not 0 <= n < len(lines):
        return None
    return lines[n].StartPoint, lines[n].EndPoint


def _frame(sketch, axis_ref):
    """The profile object's frame in the sketch's plane: the sketch's own, or one whose V axis
    is the construction line the revolve turns about."""
    line = _construction_axis(sketch, axis_ref) if axis_ref else None
    if line is None:
        return App.Placement()
    a, b = line
    y = b - a
    if y.Length < 1e-12:
        return App.Placement()
    y.normalize()
    z = V(0, 0, 1)
    x = y.cross(z)
    return App.Placement(a, App.Rotation(x, y, z, "ZXY"))


class _Plain:
    """The settings of a feature without a profile object: all off."""
    Picks = []
    From = "Sketch Plane"
    FromOffset = 0.0
    FromRef = None
    Thin = False
    ThinType = "One-Direction"
    ThinT1 = 1.0
    ThinT2 = 1.0
    ThinReverse = False
    CapEnds = False
    CapT = 1.0
    FlipSide = False


def settings(feature):
    """The feature's profile object, FreeCAD 26.3's own Start, or the plain settings."""
    return helper_of(feature) or _native_settings(feature) or _with_thin_memo(_Plain(), feature)


# ---- Thin Feature values kept while Thin is off -------------------------------------------
# SolidWorks keeps a feature's Thin Feature values (type, T1, T2, reverse, cap ends, auto-fillet)
# when Thin Feature is unticked, and shows them again when it is ticked. When Thin goes off and
# nothing else needs the profile object, the object goes, so the values are kept on the feature.

THIN_MEMO = "FwThinMemo"
THIN_KEYS = ("ThinType", "ThinT1", "ThinT2", "ThinReverse", "CapEnds", "CapT", "AutoFillet", "FilletRadius")
THIN_KINDS = {"ThinType": str, "ThinT1": float, "ThinT2": float, "ThinReverse": bool, "CapEnds": bool, "CapT": float,
              "AutoFillet": bool, "FilletRadius": float}


def _thin_memo(feature):
    """The Thin Feature values kept on the feature ({} when none)."""
    try:
        if feature is None or THIN_MEMO not in feature.PropertiesList:
            return {}
        import json
        memo = json.loads(getattr(feature, THIN_MEMO) or "{}")
        if not isinstance(memo, dict):
            return {}
        out = {}
        for k, v in memo.items():       # only the values of the expected kind: a bad one is skipped, never blocks Thin
            want = THIN_KINDS.get(k)
            if want is None or isinstance(v, bool) and want is not bool:
                continue
            if want is float and isinstance(v, int):
                v = float(v)
            if isinstance(v, want):
                out[k] = v
        return out
    except Exception as _fw_err:
        _fw_log("contours.py:thin memo", _fw_err)
        return {}


def _keep_thin(feature, helper, values):
    """Keeps the profile object's Thin Feature values (with this change's) on the feature, as it goes."""
    try:
        memo = {}
        for k in THIN_KEYS:
            v = values.get(k, getattr(helper, k, None)) if helper is not None else values.get(k)
            if v is None:
                continue
            memo[k] = v if isinstance(v, (bool, str)) else float(v)
        plain = {k: getattr(_Plain, k, None) for k in THIN_KEYS}
        plain.update(AutoFillet=False, FilletRadius=1.0)
        default = all(memo.get(k, plain[k]) == plain[k] or
                      (k == "CapT" and memo.get(k) == memo.get("ThinT1", 1.0)) for k in THIN_KEYS)
        if THIN_MEMO not in feature.PropertiesList:
            if default:
                return
            feature.addProperty("App::PropertyString", THIN_MEMO, "Base",
                                "Thin Feature values kept while Thin Feature is off", 0, False, True)
        import json
        text = json.dumps(memo, sort_keys=True)
        if getattr(feature, THIN_MEMO) != text:
            setattr(feature, THIN_MEMO, text)
    except Exception as _fw_err:
        _fw_log("contours.py:keep thin", _fw_err)


def _with_thin_memo(plain, feature):
    """The plain settings showing the feature's kept Thin Feature values."""
    for k, v in _thin_memo(feature).items():
        setattr(plain, k, v)
    return plain


# ---- FreeCAD 26.3+: From in the Pad / Pocket's own Start ----------------------------------

NATIVE_FROM = "NativeExtrudeFrom"
FW_PREFS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
SW_OFFSET = "SWFromOffset"
START_MODES = ("Profile plane", "Offset", "Reference")
START_ROWS = ("labelStart", "startMode", "labelStartOffset", "startOffsetEdit", "labelStartReference",
              "lineStartReference", "buttonStartReference")


def native_from_on(feature=None):
    """FreeCAD 26.3+, a Pad or Pocket with its own Start, and Mod/FreeWorks NativeExtrudeFrom."""
    try:
        if tuple(int(x) for x in App.Version()[:2]) < (26, 3):
            return False
        if feature is not None and (feature.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket")
                                    or "StartType" not in feature.PropertiesList):
            return False
        return App.ParamGet(FW_PREFS).GetBool(NATIVE_FROM, False)
    except Exception:
        return False


def start_sign(feature, sketch):
    """+1 when FreeCAD's Start offset goes the sketch's normal way, -1 when it goes the other way: it
    follows the feature's direction (a Pocket's points into the sketch; Reversed turns it round),
    SolidWorks' From offset follows the sketch."""
    n = sketch.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
    d = V(feature.Direction)
    if d.Length > 1e-12:
        s = 1.0 if d.dot(n) >= 0 else -1.0
    else:
        s = -1.0 if feature.TypeId == "PartDesign::Pocket" else 1.0
    return -s if feature.Reversed else s


def _parallel_plane(sketch, ref):
    """ref is a flat face or plane parallel to the sketch (where FreeCAD's Reference start is exactly
    SolidWorks' From Surface/Face/Plane)."""
    if not ref or ref[0] is None:
        return False
    obj, subs = ref
    sub = subs[0] if subs else ""
    try:
        shape = _reference_shape(obj, sub)
    except Exception:
        return False
    if not shape.Faces:
        return False
    face = shape.Faces[0]
    if face.Surface.TypeId != "Part::GeomPlane":
        return False
    n = sketch.getGlobalPlacement().Rotation.multVec(V(0, 0, 1))
    u, v = face.Surface.parameter(face.CenterOfMass)
    return abs(abs(face.normalAt(u, v).dot(n)) - 1.0) <= 1e-6


def native_plan(merged, sketch):
    """"Offset", "Reference" or None: whether FreeCAD's own Start can carry these settings."""
    if merged.get("Picks") or merged.get("Thin"):
        return None
    mode = merged.get("From") or "Sketch Plane"
    if mode == "Offset":
        return "Offset"
    if mode == "Surface/Face/Plane" and _parallel_plane(sketch, merged.get("FromRef")):
        return "Reference"
    return None


def _native_settings(feature):
    """FreeCAD 26.3's Start read as SolidWorks' From (None: no native From)."""
    if not native_from_on(feature) or feature.StartType not in ("Offset", "Reference"):
        return None
    p = _with_thin_memo(_Plain(), feature)
    if feature.StartType == "Offset":
        p.From = "Offset"
        if SW_OFFSET in feature.PropertiesList:
            p.FromOffset = float(getattr(feature, SW_OFFSET))
        else:
            sketch = sketch_of(feature)
            p.FromOffset = float(feature.StartOffset) * (start_sign(feature, sketch) if sketch is not None else 1.0)
    else:
        p.From = "Surface/Face/Plane"
        ref = feature.StartReference
        p.FromRef = (ref[0], list(ref[1]) or [""]) if ref and ref[0] is not None else None
    return p


def _set_start(feature, sketch, plan, merged):
    """Writes FreeCAD's own Start (plan None: back to the profile plane)."""
    if plan is None:
        if feature.StartType != "Profile plane":
            feature.StartType = "Profile plane"
        feature.StartReference = None
        feature.StartOffset = 0.0
        if SW_OFFSET in feature.PropertiesList:
            setattr(feature, SW_OFFSET, 0.0)
        return
    if plan == "Offset":
        off = float(merged.get("FromOffset") or 0.0)
        if SW_OFFSET not in feature.PropertiesList:
            feature.addProperty("App::PropertyFloat", SW_OFFSET, "Start", "From offset kept for the Extrude page (along the sketch's normal)")
            try:
                feature.setEditorMode(SW_OFFSET, 2)
            except Exception as _fw_err:
                _fw_log("contours.py:sw offset mode", _fw_err)
        setattr(feature, SW_OFFSET, off)
        feature.StartReference = None
        feature.StartType = "Offset"
        feature.StartOffset = off * start_sign(feature, sketch)
    else:
        obj, subs = merged["FromRef"]
        sub = subs[0] if subs else ""
        feature.StartReference = (obj, [sub]) if sub else (obj, [])
        feature.StartOffset = 0.0
        feature.StartType = "Reference"
        if SW_OFFSET in feature.PropertiesList:
            setattr(feature, SW_OFFSET, 0.0)


def resign_start(feature):
    """Reverse Direction on the extrude: FreeCAD's Start offset turns with it, SolidWorks' From does not."""
    sketch = sketch_of(feature)
    if sketch is None or not native_from_on(feature) or feature.StartType != "Offset" \
            or SW_OFFSET not in feature.PropertiesList:
        return False
    want = float(getattr(feature, SW_OFFSET)) * start_sign(feature, sketch)
    if abs(float(feature.StartOffset) - want) > 1e-9:
        feature.StartOffset = want
        return True
    return False


def push_start_widgets(view, feature):
    """FreeCAD 26.3's panel writes its own Start rows on OK: they must say what the feature says."""
    mode = view.findChild(QtWidgets.QComboBox, "startMode")
    if mode is None:
        return
    i = START_MODES.index(feature.StartType) if feature.StartType in START_MODES else 0
    edit = view.findChild(QtWidgets.QAbstractSpinBox, "startOffsetEdit")
    if edit is not None:
        edit.setProperty("rawValue", float(feature.StartOffset))
    line = view.findChild(QtWidgets.QLineEdit, "lineStartReference")
    if line is not None:
        ref = feature.StartReference
        if ref and ref[0] is not None:
            sub = ref[1][0] if ref[1] else ""
            line.setProperty("FeatureName", ref[0].Name)
            line.setProperty("FaceName", sub)
            line.setText("%s:%s" % (ref[0].Label, sub) if sub else ref[0].Label)
        else:
            line.setProperty("FeatureName", None)
            line.setProperty("FaceName", None)
            line.clear()
    if mode.currentIndex() != i:
        mode.setCurrentIndex(i)


def hide_start_rows(view, feature):
    """SolidWorks has one From box: FreeCAD 26.3's own Start rows go (kept when they hold a start the
    From box does not show, i.e. native From switched off on a feature that has one)."""
    if "StartType" not in feature.PropertiesList:
        return
    if feature.StartType != "Profile plane" and not native_from_on(feature):
        return
    for name in START_ROWS:
        w = view.findChild(QtWidgets.QWidget, name)
        if w is not None and not w.isHidden():
            w.hide()


def set_options(feature, **values):
    """Changes the feature's Selected Contours, From or Thin Feature settings (picks=, From=,
    FromOffset=, FromRef=, Thin=, ThinType=, ThinT1=, ThinT2=, ThinReverse=). The profile object
    is made when a setting needs it and deleted when none does."""
    if sketch_of(feature) is None:
        return None
    from . import thinpicks
    kept = thinpicks.switched(feature, helper_of(feature), cavity_of(feature), values, caps_allowed(feature))
    helper = _set_options(feature, values, kept)
    if kept is not None:
        kept.give(cavity_of(feature) or feature)
    return helper


def _set_options(feature, values, kept):
    sketch = sketch_of(feature)
    helper = helper_of(feature)
    doc = feature.Document
    if "picks" in values:
        # a contour picked as EdgeN is kept by its entity (g<id>), so it stays put when the sketch is edited
        values["Picks"] = [("C:" + stable_edge(sketch, p[2:])) if p.startswith("C:Edge") else p
                           for p in values.pop("picks")]
    if native_from_on(feature):
        # FreeCAD 26.3+: From in the feature's own Start where FreeCAD does exactly the same
        cur = settings(feature)
        merged = {k: getattr(cur, k, None) for k in ("Picks", "From", "FromOffset", "FromRef", "Thin", "FlipSide")}
        merged.update({k: v for k, v in values.items() if k in merged})
        plan = native_plan(merged, sketch)
        if plan is not None:
            _set_start(feature, sketch, plan, merged)
            values.update(From="Sketch Plane", FromOffset=0.0, FromRef=None)     # no From left on a profile object
        else:
            if feature.StartType != "Profile plane":
                for k in ("From", "FromOffset", "FromRef"):     # the profile object takes the From over
                    values.setdefault(k, merged[k])
            _set_start(feature, sketch, None, merged)
        helper = helper_of(feature)
    current = {k: getattr(settings(feature), k, False) for k in ("Picks", "From", "Thin", "FlipSide")}
    current.update({k: v for k, v in values.items() if k in current})
    wanted = bool(current["Picks"]) or (current["From"] or "Sketch Plane") != "Sketch Plane" or \
        bool(current["Thin"]) or (helper is not None and bool(current["FlipSide"]))
    if wanted and helper is None and feature.TypeId in ("PartDesign::Pocket", "PartDesign::Groove"):
        from . import flipside
        if flipside.helper_of(feature) is not None:     # flipped already: the new profile object does that too
            flipside.set_flipped(feature, False)
            values.setdefault("FlipSide", True)
    if not wanted:
        if helper is not None:
            _keep_thin(feature, helper, values)
            feature.Profile = (sketch, [])
            _axis_to(feature, helper, sketch)
            if cavity_of(feature) is not None:
                feature.recompute()
                _set_caps(feature, helper, False, kept)
            if not [o for o in helper.InList if o.TypeId != "PartDesign::Body"]:
                from . import spareprofile
                spareprofile.remove(helper, feature)
        feature.recompute()
        return None
    if helper is None:
        helper = doc.addObject("Part::Part2DObjectPython", "SelectedContours")
        SelectedContours(helper)
        if App.GuiUp:
            SelectedContoursView(helper.ViewObject)
            helper.ViewObject.Visibility = False
        helper.Label = sketch.Label + " Selected Contours"
        helper.Sketch = sketch
        if feature.TypeId == "PartDesign::Revolution":
            helper.addProperty("App::PropertyBool", ONE_WALL, "Thin Feature",
                               "Both sides of a straight thin wall are one face", 0, False, True)
            setattr(helper, ONE_WALL, True)
        body = _body(sketch)
        if body is not None:
            body.insertObject(helper, sketch, True)
        for key, value in _thin_memo(feature).items():      # the Thin Feature values kept while it was off
            if key not in values:
                try:
                    setattr(helper, key, value)
                except Exception as _fw_err:                    # one bad value is skipped, Thin still goes on
                    _fw_log("contours.py:thin memo value", _fw_err)
    if values.get("FlipSide") and FLIP_ALL not in helper.PropertiesList:
        helper.addProperty("App::PropertyBool", FLIP_ALL, TITLE, "Flip side to cut works without picked contours too",
                           0, False, True)
        setattr(helper, FLIP_ALL, True)
    for key, value in values.items():
        if value is None and key == "FromRef":
            helper.FromRef = None
        else:
            setattr(helper, key, value)
    helper.recompute()
    if feature.Profile[0] != helper:
        feature.Profile = (helper, [])
        _axis_to(feature, sketch, helper)
    feature.recompute()
    caps = bool(helper.Thin) and bool(helper.CapEnds) and caps_allowed(feature)
    pocket = _set_caps(feature, helper, caps, kept)
    if pocket is not None:
        pocket.Profile[0].recompute()
        pocket.recompute()
    return helper


def set_picks(feature, picks):
    """Makes feature from the picks (no picks: from its whole sketch again)."""
    return set_options(feature, picks=picks)


# ---- the box on the feature's panel -------------------------------------------------------

def _edited():
    try:
        vp = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
        return editobj.of(vp) if vp is not None else None
    except Exception:
        return None


def _ray_hit(view, pos, placement):
    """The point (sketch-local) where the click at pos meets the sketch's plane, or None."""
    on_focal = V(view.getPoint(int(pos[0]), int(pos[1])))
    cam = view.getCameraNode()
    if cam.getTypeId().getName() == "PerspectiveCamera":
        eye = V(*cam.position.getValue().getValue())
        direction = on_focal - eye
        origin = eye
    else:
        direction = V(view.getViewDirection())
        origin = on_focal
    normal = placement.Rotation.multVec(V(0, 0, 1))
    denom = direction.dot(normal)
    if abs(denom) < 1e-12:
        return None
    t = (placement.Base - origin).dot(normal) / denom
    return placement.inverse().multVec(origin + direction * t)


def _no_body(feature):
    try:
        return not feature.isValid() or feature.Shape.isNull()
    except Exception:
        return True


class Contours(QtCore.QObject):
    """The Selected Contours box: a header that opens it and the list of picks."""

    def __init__(self, host, feature):
        super().__init__(host)
        self.doc = feature.Document.Name
        self.name = feature.Name
        self.sketch_name = sketch_of(feature).Name
        helper = helper_of(feature)
        self.picks = list(helper.Picks) if helper is not None else []
        self.callback = None
        self.view = None
        self.overlay = None
        self.sketch_was = None
        self.box = QtWidgets.QWidget(host)
        self.box.setObjectName(BOX)
        lay = QtWidgets.QVBoxLayout(self.box)
        lay.setContentsMargins(0, 6, 0, 0)
        self.header = QtWidgets.QToolButton(self.box)
        self.header.setObjectName(BOX + "Header")
        self.header.setText(TITLE)
        self.header.setCheckable(True)
        self.header.setToolButtonStyle(QtCore.Qt.ToolButtonTextBesideIcon)
        self.header.setAutoRaise(True)
        font = self.header.font()
        font.setBold(True)
        self.header.setFont(font)
        lay.addWidget(self.header)
        self.list = QtWidgets.QListWidget(self.box)
        self.list.setObjectName(LIST)
        self.list.setToolTip(HINT)
        self.list.setMaximumHeight(110)
        self.list.setContextMenuPolicy(QtCore.Qt.ActionsContextMenu)
        delete = QtGui.QAction("Delete", self.list)
        delete.triggered.connect(self.delete_current)
        clear = QtGui.QAction("Clear Selections", self.list)
        clear.setObjectName("swstyle_clear_selections")     # selectionbox's name: it adds no second one
        clear.triggered.connect(self.clear)
        self.list.addAction(delete)
        self.list.addAction(clear)
        lay.addWidget(self.list)
        self.hint = QtWidgets.QLabel(HINT, self.box)
        self.hint.setWordWrap(True)
        self.hint.setObjectName(BOX + "Hint")
        lay.addWidget(self.hint)
        # Edit Feature: a sketch the person has on the screen stays there after the page closes
        self.shown_before = _editing_existing(feature) and bool(sketch_of(feature).ViewObject.Visibility)
        self.header.toggled.connect(self.opened)
        self.box.destroyed.connect(lambda *a, s=self: s.closed())
        self.fill()
        sketch = sketch_of(feature)
        if not self.picks and safetimer.rebuilding():
            waiting = False         # looked at when FreeCAD is done (see draw)
            QtCore.QTimer.singleShot(0, self._look_again)
        else:
            waiting = _needs_contours(self.picks, feature, sketch)
        self.header.setChecked(bool(self.picks or waiting))
        self.opened(self.header.isChecked())
        if not self.header.isChecked() and _no_body(feature) and App.GuiUp:
            # SolidWorks keeps the sketch drawn while the feature can't be made (an open profile):
            # FreeCAD hides it, and with no preview the view went blank (tester run 3)
            self.sketch_was = sketch.ViewObject.Visibility
            sketch.ViewObject.Visibility = True

    def _look_again(self):
        """Opens the box when the sketch needs a pick, for a page that was put together inside FreeCAD's own preview."""
        feature, sketch = self.feature(), self.sketch()
        if feature is None or sketch is None or self.picks or self.header.isChecked():
            return
        if _needs_contours(self.picks, feature, sketch):
            self.header.setChecked(True)

    # -- state
    def feature(self):
        try:
            return App.getDocument(self.doc).getObject(self.name)
        except Exception:
            return None

    def sketch(self):
        try:
            return App.getDocument(self.doc).getObject(self.sketch_name)
        except Exception:
            return None

    def fill(self):
        sketch = self.sketch()
        self.list.clear()
        if sketch is not None:
            self.list.addItems(names(sketch, self.picks))
        pass        # pkg90: the fold chevron at the right (pmlayout) shows the state

    def apply(self):
        feature = self.feature()
        if feature is None:
            return
        set_picks(feature, self.picks)
        self.fill()
        self.draw()

    def toggle(self, pick):
        sketch = self.sketch()
        kind, value = _parse(pick)
        if kind == "R":
            faces = regions(sketch)
            face = region_at(faces, value)
            if face is None:
                return False
            for old in list(self.picks):
                k, v = _parse(old)
                if k == "R" and face.isInside(v, 1e-6, True):
                    self.picks.remove(old)
                    self.apply()
                    return True
        else:
            wire = contour_of(sketch, value, open_ok=True)
            if wire is None:
                return False
            for old in list(self.picks):
                k, v = _parse(old)
                other = contour_of(sketch, v, open_ok=True) if k == "C" else None
                if old == pick or (other is not None and other.isSame(wire)):
                    self.picks.remove(old)       # any entity of a picked contour un-picks it
                    self.apply()
                    return True
        self.picks.append(pick)
        self.apply()
        return True

    def delete_current(self):
        row = self.list.currentRow()
        if 0 <= row < len(self.picks):
            del self.picks[row]
            self.apply()

    def clear(self):
        self.picks = []
        self.apply()

    # -- open / closed
    def opened(self, on):
        self.list.setVisible(on)
        self.hint.setVisible(on)
        pass        # pkg90: the fold chevron at the right (pmlayout) shows the state
        sketch = self.sketch()
        if on:
            self._listen()
            if sketch is not None and App.GuiUp:
                if self.sketch_was is None:
                    self.sketch_was = sketch.ViewObject.Visibility
                sketch.ViewObject.Visibility = True
            try:
                Gui.getMainWindow().statusBar().showMessage(HINT)
            except Exception as _fw_err:
                _fw_log("contours.py:975", _fw_err)
        else:
            self._unlisten()
            if sketch is not None and self.sketch_was is not None:
                sketch.ViewObject.Visibility = self.sketch_was
                self.sketch_was = None
        self.draw()

    def closed(self):
        """The panel went away (OK or Cancel)."""
        self._unlisten()
        self._clear_overlay()
        # (a lambda: the timer keeps no reference to this object, the last one goes with the panel, and a bound method
        # of an object that is gone is never called. The sketch then stayed shown after OK)
        QtCore.QTimer.singleShot(0, lambda: self._settle())

    def _settle(self):
        sketch = self.sketch()
        if sketch is None:
            return
        feature = self.feature()
        try:
            # kept: the sketch goes back under the feature, hidden; cancelled new feature: shown
            sketch.ViewObject.Visibility = feature is None or self.shown_before
        except Exception as _fw_err:
            _fw_log("contours.py:998", _fw_err)

    # -- clicks in the view
    def _listen(self):
        if self.callback is not None:
            return
        try:
            from pivy import coin
            view = Gui.ActiveDocument.ActiveView
            self.view = view
            self.callback = view.addEventCallbackPivy(coin.SoMouseButtonEvent.getClassTypeId(), self._clicked)
        except Exception as error:
            App.Console.PrintLog("FreeCAD Selected Contours: no click watch (%s)\n" % error)
            self.callback = None

    def _unlisten(self):
        if self.callback is None:
            return
        try:
            from pivy import coin
            self.view.removeEventCallbackPivy(coin.SoMouseButtonEvent.getClassTypeId(), self.callback)
        except Exception as _fw_err:
            _fw_log("contours.py:1020", _fw_err)
        self.callback = None

    def _busy(self):
        """Another pick box of the panel is waiting for a pick (FreeCAD's Select face...)."""
        try:
            root = self.box.window()
            for b in root.findChildren(QtWidgets.QAbstractButton):
                if b is not self.header and b.isCheckable() and b.isChecked() and b.isVisible() \
                        and isinstance(b, QtWidgets.QPushButton):
                    return True
        except RuntimeError:
            return True
        return False

    def _clicked(self, cb):
        from pivy import coin
        event = cb.getEvent()
        if event.getButton() != coin.SoMouseButtonEvent.BUTTON1 or self._busy():
            return
        if not coin.SoMouseButtonEvent.isButtonPressEvent(event, coin.SoMouseButtonEvent.BUTTON1):
            if coin.SoMouseButtonEvent.isButtonReleaseEvent(event, coin.SoMouseButtonEvent.BUTTON1) and \
                    getattr(self, "_took", False):
                cb.setHandled()
                self._took = False
            return
        pos = event.getPosition().getValue()
        sketch = self.sketch()
        if sketch is None:
            return
        pick = None
        info = self.view.getObjectInfo((int(pos[0]), int(pos[1])))
        if info and info.get("Object") == sketch.Name and info.get("Document", self.doc) == self.doc and str(info.get("Component", "")).startswith("Edge"):
            # an open line is a contour only for a Thin Feature (SolidWorks); otherwise a click near it
            # picks the region under the pointer
            if contour_of(sketch, info["Component"], open_ok=self._thin_on()) is not None:
                pick = "C:" + stable_edge(sketch, info["Component"])
        if pick is None:
            hit = _ray_hit(self.view, pos, asmincontext.placed(sketch))
            if hit is not None and region_at(regions(sketch), hit) is not None:
                pick = "R:%.6g,%.6g" % (hit.x, hit.y)
        if pick is None:
            return
        cb.setHandled()
        self._took = True
        QtCore.QTimer.singleShot(0, lambda p=pick: self._take(p))

    def _thin_on(self):
        try:
            return bool(getattr(settings(self.feature()), "Thin", False))
        except Exception:
            return False

    def _take(self, pick):
        doc = App.getDocument(self.doc)
        self.toggle(pick)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("contours.py:1071", _fw_err)
        doc.recompute()

    # -- shading of the picked areas
    def _clear_overlay(self):
        if self.overlay is not None:
            view, node = self.overlay
            try:
                from . import scenedetach; scenedetach.detach_later(view.getSceneGraph(), node)
            except Exception as _fw_err:
                _fw_log("contours.py:1081", _fw_err)
            self.overlay = None

    def draw(self):
        self._clear_overlay()
        if not self.header.isChecked() or not self.picks:
            return
        if safetimer.rebuilding():
            # FreeCAD turns the event loop inside its own preview and rebuilds, and the page is dressed there too. The
            # areas are a shape operation: started there it waits for FreeCAD's progress lock, and FreeCAD stands still
            # for good. safetimer holds this call until that work is done.
            QtCore.QTimer.singleShot(0, self.draw)
            return
        sketch = self.sketch()
        if sketch is None:
            return
        try:
            shape = _merged(picked_faces(sketch, self.picks))
            shape.Placement = asmincontext.placed(sketch)       # in an edited part, where the component sits
        except Exception:
            return
        if shape.isNull():
            return
        from pivy import coin
        root = coin.SoSeparator()
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*SHADE)
        mat.transparency.setValue(0.25)
        offset = coin.SoPolygonOffset()
        offset.factor = -1.0
        offset.units = -1.0
        hints = coin.SoShapeHints()
        hints.vertexOrdering = coin.SoShapeHints.UNKNOWN_ORDERING
        for n in (pick, light, mat, offset, hints):
            root.addChild(n)
        points, tris = shape.tessellate(0.05)
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(points), [(p.x, p.y, p.z) for p in points])
        faces = coin.SoIndexedFaceSet()
        index = []
        for a, b, c in tris:
            index += [a, b, c, -1]
        faces.coordIndex.setValues(0, len(index), index)
        root.addChild(coords)
        root.addChild(faces)
        view = Gui.ActiveDocument.ActiveView
        view.getSceneGraph().addChild(root)
        self.overlay = (view, root)


# ---- From and Thin Feature ------------------------------------------------------------------

FROM_BOX = "SWStyle_From"
THIN_BOX = "SWStyle_ThinFeature"
EXTRUDES = ("PartDesign::Pad", "PartDesign::Pocket")


def _length_box(parent, name, value, low=0.0):
    box = QtWidgets.QDoubleSpinBox(parent)
    box.setObjectName(name)
    box.setRange(low, 1e6)
    box.setDecimals(2)
    box.setSuffix(" mm")
    box.setKeyboardTracking(False)
    # In the part's unit first, so that the box keeps the value it is given: rounded to two decimals, a wall of
    # 1/16 in was saved as 1.59 mm as soon as anything else on the page was changed.
    from . import pmlength
    pmlength.convert(box)
    box.setValue(value)
    return box


def _header(parent, text):
    label = QtWidgets.QLabel(text, parent)
    font = label.font()
    font.setBold(True)
    label.setFont(font)
    return label


class _Part(QtCore.QObject):
    """A box of the feature's panel that changes the feature's profile settings."""

    def __init__(self, host, feature):
        super().__init__(host)
        self.doc = feature.Document.Name
        self.name = feature.Name

    def feature(self):
        try:
            return App.getDocument(self.doc).getObject(self.name)
        except Exception:
            return None

    def change(self, **values):
        feature = self.feature()
        if feature is None:
            return
        try:
            set_options(feature, **values)
            self.note("")
        except Exception as error:
            self.note(str(error))
        feature.Document.recompute()

    def note(self, text):
        pass


class FromBox(_Part):
    """SolidWorks' From box at the top of Extrude: where the feature starts."""

    def change(self, **values):
        super().change(**values)
        self._native_rows()

    def _native_rows(self):
        """FreeCAD 26.3: its own Start rows follow the feature (its OK writes them) and stay hidden."""
        feature = self.feature()
        if feature is None or "StartType" not in feature.PropertiesList:
            return
        try:
            view = self.box.window()
            push_start_widgets(view, feature)
            hide_start_rows(view, feature)
        except RuntimeError as _fw_err:
            _fw_log("contours.py:start rows", _fw_err)

    def _reversed(self, *args):
        feature = self.feature()
        if feature is not None and "StartType" in feature.PropertiesList and resign_start(feature):
            self._native_rows()
            feature.Document.recompute()

    def __init__(self, host, feature):
        super().__init__(host, feature)
        opts = settings(feature)
        self.callback = None
        self.view = None
        self.box = QtWidgets.QWidget(host)
        self.box.setObjectName(FROM_BOX)
        lay = QtWidgets.QVBoxLayout(self.box)
        lay.setContentsMargins(0, 0, 0, 6)
        lay.addWidget(_header(self.box, "From"))
        self.mode = QtWidgets.QComboBox(self.box)
        self.mode.setObjectName(FROM_BOX + "Mode")
        self.mode.addItems(FROM_MODES)
        self.mode.setCurrentText(opts.From or "Sketch Plane")
        lay.addWidget(self.mode)
        row = QtWidgets.QHBoxLayout()
        self.flip = QtWidgets.QToolButton(self.box)
        self.flip.setObjectName(FROM_BOX + "Reverse")
        self.flip.setCheckable(True)
        self.flip.setText("\u21c5")
        self.flip.setToolTip("Reverse Direction")
        offset = float(opts.FromOffset)
        self.flip.setChecked(offset < 0)
        self.offset = _length_box(self.box, FROM_BOX + "Offset", abs(offset) or 10.0)
        row.addWidget(self.flip)
        row.addWidget(self.offset)
        lay.addLayout(row)
        self.ref = QtWidgets.QLineEdit(self.box)
        self.ref.setObjectName(FROM_BOX + "Ref")
        self.ref.setReadOnly(True)
        self.ref.setPlaceholderText("Pick a face or plane")
        self.ref.installEventFilter(self)
        self._want_pick = False
        lay.addWidget(self.ref)
        self.msg = QtWidgets.QLabel(self.box)
        self.msg.setObjectName(FROM_BOX + "Note")
        self.msg.setWordWrap(True)
        self.msg.setStyleSheet("color: #d03a3a")
        lay.addWidget(self.msg)
        self._show_ref(opts.FromRef)
        self.mode.activated.connect(self.mode_picked)
        self.offset.valueChanged.connect(self.offset_changed)
        self.flip.toggled.connect(self.offset_changed)
        self.box.destroyed.connect(lambda *a, s=self: s._unlisten())
        self.layout_for()
        if "StartType" in feature.PropertiesList:      # FreeCAD 26.3+
            rev = host.window().findChild(QtWidgets.QCheckBox, "checkBoxReversed")
            if rev is not None:
                rev.toggled.connect(lambda on, s=self: QtCore.QTimer.singleShot(0, s._reversed))
            QtCore.QTimer.singleShot(0, self._native_rows)

    def note(self, text):
        try:
            self.msg.setText(text)
            self.msg.setVisible(bool(text))
        except RuntimeError as _fw_err:
            _fw_log("contours.py:1236", _fw_err)

    def _show_ref(self, ref):
        if ref and ref[0] is not None:
            picked = otherbody.source(ref[0])
            sub = ref[1][0] if ref[1] and ref[1][0] and not otherbody.is_plane(picked) else ""
            from . import pmboxes
            self.ref.setText(pmboxes.sw_name(("%s of %s" % (sub, picked.Label)) if sub else picked.Label))      # pick-450: SolidWorks' Face<1>
        else:
            self.ref.clear()

    def layout_for(self):
        mode = self.mode.currentText()
        self.offset.setVisible(mode == "Offset")
        self.flip.setVisible(mode == "Offset")
        self.ref.setVisible(mode in ("Surface/Face/Plane", "Vertex"))
        self.ref.setPlaceholderText("Pick a vertex" if mode == "Vertex" else "Pick a face or plane")
        if mode in ("Surface/Face/Plane", "Vertex") and (self._want_pick or not self.ref.text()):
            self._listen()
        else:
            # filled (or not a picking mode): view clicks go to the next box, Selected Contours
            # (SW 15:40, Triple Clamp: the region clicks after the From face replaced the face)
            self._unlisten()
        self.note(self.msg.text() if self.msg.text() else "")

    def eventFilter(self, obj, event):
        # SolidWorks: the From box is a selection box: a click in it makes it the active one again
        try:
            if obj is self.ref and event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.FocusIn):
                if self.mode.currentText() in ("Surface/Face/Plane", "Vertex"):
                    self._want_pick = True
                    self._listen()
        except RuntimeError:
            pass
        return False

    def mode_picked(self, *args):
        mode = self.mode.currentText()
        self.ref.clear()
        self._want_pick = True
        if mode == "Offset":
            self.change(From=mode, FromOffset=self._signed(), FromRef=None)
        elif mode == "Sketch Plane":
            self.change(From=mode, FromOffset=0.0, FromRef=None)
        else:
            self.note("")       # waits for a pick; the feature stays where it was until then
        self.layout_for()

    def _signed(self):
        return -self.offset.value() if self.flip.isChecked() else self.offset.value()

    def offset_changed(self, *args):
        if self.mode.currentText() == "Offset":
            self.change(From="Offset", FromOffset=self._signed())

    # -- picking the face or vertex
    def _listen(self):
        if self.callback is not None:
            return
        try:
            from pivy import coin
            self.view = Gui.ActiveDocument.ActiveView
            self.callback = self.view.addEventCallbackPivy(coin.SoMouseButtonEvent.getClassTypeId(), self._clicked)
        except Exception:
            self.callback = None

    def _unlisten(self):
        if self.callback is None:
            return
        try:
            from pivy import coin
            self.view.removeEventCallbackPivy(coin.SoMouseButtonEvent.getClassTypeId(), self.callback)
        except Exception as _fw_err:
            _fw_log("contours.py:1293", _fw_err)
        self.callback = None

    def _clicked(self, cb):
        from pivy import coin
        event = cb.getEvent()
        if not coin.SoMouseButtonEvent.isButtonPressEvent(event, coin.SoMouseButtonEvent.BUTTON1):
            return
        pos = event.getPosition().getValue()
        info = self.view.getObjectInfo((int(pos[0]), int(pos[1])))
        if not info:
            return
        doc = App.getDocument(self.doc)
        obj = doc.getObject(info.get("Object", ""))
        sub = str(info.get("Component", "") or "")
        if obj is None:
            return
        mode = self.mode.currentText()
        plane = obj.TypeId in ("PartDesign::Plane", "App::Plane", "Part::DatumPlane")
        if mode == "Vertex" and not sub.startswith("Vertex"):
            return
        if mode != "Vertex" and not (sub.startswith("Face") or plane):
            return
        cb.setHandled()
        ref = (obj, [sub if not plane else ""])
        QtCore.QTimer.singleShot(0, lambda: self._take(mode, ref))

    def _take(self, mode, ref):
        obj, sub = otherbody.here(self.feature(), ref[0], ref[1][0])
        if obj is None:
            Gui.Selection.clearSelection()
            return
        self._show_ref(ref)
        self._want_pick = False
        self._unlisten()            # the box is filled: the next pick belongs to the next box
        self.change(From=mode, FromRef=(obj, [sub]))
        otherbody.tidy(self.feature())
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("contours.py:1326", _fw_err)


def _alive_widget(widget):
    try:
        widget.objectName()
        return True
    except RuntimeError:
        return False


def _thin_label(feature, thin):
    """SolidWorks names a thin extrude Boss-Extrude-Thin1 / Cut-Extrude-Thin1 (and back when it is
    unticked); a name the user typed is kept."""
    import re
    try:
        from . import naming
        label = feature.Label
        for word in ("Boss-Extrude", "Cut-Extrude", "Revolve", "Cut-Revolve"):
            plain = re.match(r"^%s(\d+)$" % re.escape(word), label)
            thinned = re.match(r"^%s-Thin(\d+)$" % re.escape(word), label)
            if thin and plain:
                feature.Label = naming.next_label(feature.Document, word + "-Thin")
            elif not thin and thinned:
                feature.Label = naming.next_label(feature.Document, word)
            else:
                continue
            return
    except Exception as _fw_err:
        _fw_log("contours.py:1355", _fw_err)


def _open_only(feature):
    """The feature's sketch has curves and no closed loop (a line, an arc, an open chain)."""
    try:
        sketch = sketch_of(feature)
        if sketch is None:
            return False
        wires = _local(sketch).Wires
        return bool(wires) and not any(w.isClosed() for w in wires)
    except Exception:
        return False


class ThinBox(_Part):
    """SolidWorks' Thin Feature box: a wall along the profile instead of its area.

    speed-053g: only the "Thin Feature" check box is made with the page; the box under it (type, T1/T2, cap ends,
    auto-fillet) is made the first time Thin Feature is on (it is hidden until then). That was ~12 ms of every
    Extrude/Cut opening. Param Mod/FreeWorks LazyPMSections (default on; off = made with the page as before)."""

    def __init__(self, host, feature):
        super().__init__(host, feature)
        opts = settings(feature)
        self.box = QtWidgets.QWidget(host)
        self.box.setObjectName(THIN_BOX)
        self._lay = lay = QtWidgets.QVBoxLayout(self.box)
        lay.setContentsMargins(0, 6, 0, 0)
        self.on = QtWidgets.QCheckBox("Thin Feature", self.box)
        self.on.setObjectName(THIN_BOX + "On")
        font = self.on.font()
        font.setBold(True)
        self.on.setFont(font)
        self.on.setChecked(bool(opts.Thin))
        lay.addWidget(self.on)
        self.body = None
        if self.on.isChecked() or not lazy_sections_on():
            self._build(opts)
        self.on.toggled.connect(self.changed)
        if not opts.Thin and _open_only(feature):
            # SolidWorks: an extrude or cut of an open sketch is a thin feature, Thin Feature ticked
            from . import safe_later as _sl; _sl.later(0, lambda: self.on.setChecked(True) if _alive_widget(self.on) else None, self, "on")

    def _build(self, opts=None):
        """The box under Thin Feature, from the feature's saved settings."""
        if self.body is not None:
            return False
        feature = self.feature()
        if opts is None:
            opts = settings(feature)
        self.body = QtWidgets.QWidget(self.box)
        inner = QtWidgets.QVBoxLayout(self.body)
        inner.setContentsMargins(0, 0, 0, 0)
        row = QtWidgets.QHBoxLayout()
        self.reverse = QtWidgets.QToolButton(self.body)
        self.reverse.setObjectName(THIN_BOX + "Reverse")
        self.reverse.setCheckable(True)
        self.reverse.setText("\u21c5")
        self.reverse.setToolTip("Reverse Direction")
        self.reverse.setChecked(bool(opts.ThinReverse))
        self.kind = QtWidgets.QComboBox(self.body)
        self.kind.setObjectName(THIN_BOX + "Type")
        self.kind.addItems(THIN_TYPES)
        self.kind.setCurrentText(opts.ThinType or "One-Direction")
        row.addWidget(self.reverse)
        row.addWidget(self.kind)
        inner.addLayout(row)
        form = QtWidgets.QFormLayout()
        self.t1 = _length_box(self.body, THIN_BOX + "T1", float(opts.ThinT1) or 1.0, 0.01)
        self.t2 = _length_box(self.body, THIN_BOX + "T2", float(opts.ThinT2) or 1.0, 0.01)
        form.addRow("T1", self.t1)
        self.t2_label = QtWidgets.QLabel("T2", self.body)
        form.addRow(self.t2_label, self.t2)
        inner.addLayout(form)
        self.caps_ok = caps_allowed(feature) if feature is not None else False
        self.cap = QtWidgets.QCheckBox("Cap ends", self.body)
        self.cap.setObjectName(THIN_BOX + "CapEnds")
        self.cap.setChecked(bool(getattr(opts, "CapEnds", False)))
        inner.addWidget(self.cap)
        cap_form = QtWidgets.QFormLayout()
        self.capt = _length_box(self.body, THIN_BOX + "CapT", float(getattr(opts, "CapT", 0) or 0)
                                or float(opts.ThinT1) or 1.0, 0.01)
        self.capt_label = QtWidgets.QLabel("Cap Thickness", self.body)
        cap_form.addRow(self.capt_label, self.capt)
        inner.addLayout(cap_form)
        # SolidWorks: Auto-fillet corners and its Fillet Radius, for the wall of an open profile
        self.rounds_ok = feature is not None and _open_only(feature) and getattr(feature, "TypeId", "") == "PartDesign::Pad"
        self.rounds = QtWidgets.QCheckBox("Auto-fillet corners", self.body)
        self.rounds.setObjectName(THIN_BOX + "AutoFillet")
        self.rounds.setChecked(bool(getattr(opts, "AutoFillet", False)))
        inner.addWidget(self.rounds)
        rounds_form = QtWidgets.QFormLayout()
        self.radius = _length_box(self.body, THIN_BOX + "FilletRadius", float(getattr(opts, "FilletRadius", 0) or 0) or 1.0, 0.01)
        self.radius_label = QtWidgets.QLabel("Fillet Radius", self.body)
        rounds_form.addRow(self.radius_label, self.radius)
        inner.addLayout(rounds_form)
        self._lay.addWidget(self.body)
        self._tab_order()
        self.kind.activated.connect(self.changed)
        self.reverse.toggled.connect(self.changed)
        self.t1.valueChanged.connect(self.changed)
        self.t2.valueChanged.connect(self.changed)
        self.cap.toggled.connect(self.changed)
        self.capt.valueChanged.connect(self.changed)
        self.rounds.toggled.connect(self.changed)
        self.radius.valueChanged.connect(self.changed)
        self.layout_for()
        return True

    def layout_for(self):
        if self.body is None:
            return
        self.body.setVisible(self.on.isChecked())
        two = self.kind.currentText() == "Two-Direction"
        self.t2.setVisible(two)
        self.t2_label.setVisible(two)
        self.reverse.setEnabled(self.kind.currentText() != "Mid-Plane")
        self.cap.setVisible(self.caps_ok)
        capped = self.caps_ok and self.cap.isChecked()
        self.capt.setVisible(capped)
        self.capt_label.setVisible(capped)
        self.rounds.setVisible(self.rounds_ok)
        rounded = self.rounds_ok and self.rounds.isChecked()
        self.radius.setVisible(rounded)
        self.radius_label.setVisible(rounded)

    def changed(self, *args):
        made = self.on.isChecked() and self._build()
        self.layout_for()
        if made:
            # dressed before the rebuild: FreeCAD's rebuild pumps events and would paint it undressed
            _dress_now(self.box)
        feature = self.feature()
        if feature is None or _edited() is not feature:
            return
        # Thin controls can be the first edit. Start the native task's undo
        # group before changing either the label or the linked profile.
        # The task itself commits on OK and aborts on Cancel.
        doc = feature.Document
        if (not App.getActiveTransaction() and not doc.HasPendingTransaction
                and not doc.getBookedTransactionID()):
            doc.openTransaction("Edit " + feature.Label)
        _thin_label(feature, self.on.isChecked())
        if self.body is None:
            # never opened: only Thin itself changes; the other settings stay as saved
            self.change(Thin=self.on.isChecked())
        else:
            self.change(Thin=self.on.isChecked(), ThinType=self.kind.currentText(), ThinT1=self.t1.value(),
                        ThinT2=self.t2.value(), ThinReverse=self.reverse.isChecked(),
                        CapEnds=self.cap.isChecked(), CapT=self.capt.value(),
                        AutoFillet=self.rounds_ok and self.rounds.isChecked(), FilletRadius=self.radius.value())

    def _tab_order(self):
        """Tab from Thin Feature goes through its own fields first (made after the page, Qt put them last)."""
        try:
            chain = [self.on, self.reverse, self.kind, self.t1, self.t2, self.cap, self.capt, self.rounds, self.radius]
            for a, b in zip(chain, chain[1:]):
                QtWidgets.QWidget.setTabOrder(a, b)
        except RuntimeError as _fw_err:
            _fw_log("contours.py:thin tab order", _fw_err)


def lazy_sections_on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("LazyPMSections", True)
    except Exception:
        return True


def _dress_now(widget):
    """Widgets made after the page opened get the PropertyManager's dressing at once (not a tick later, which
    would show them undressed for a frame). The page changed, so this is the full dressing the tick would do."""
    try:
        from . import propertymanager
        header = propertymanager._header_of(widget)
        if header is not None:
            header.sync()
    except Exception as _fw_err:
        _fw_log("contours.py:dress now", _fw_err)


def _form_of(view):
    boxes = [w for w in view.findChildren(QtWidgets.QWidget) if w.inherits("QSint::ActionGroup")]
    target = boxes[0] if boxes else None
    if target is None:
        return None
    forms = [w for w in target.findChildren(QtWidgets.QWidget) if isinstance(w, QtWidgets.QWidget)    # not a stale layout-item wrapper
             and w.layout() is not None and w.parentWidget() is not None and w.parentWidget().parentWidget() is target]
    return forms[0] if forms else None


def _editing_existing(feature):
    from . import propertymanager
    return propertymanager._editing_existing(feature)


def install(view):
    """Adds From (Extrude and Cut), Thin Feature and Selected Contours to the extrude or revolve
    being edited (idempotent; called on each refresh of the PropertyManager)."""
    feature = _edited()
    if feature is None or feature.TypeId not in TYPES or sketch_of(feature) is None:
        return
    if view.findChild(QtWidgets.QWidget, BOX) is not None:
        return
    form = _form_of(view)
    if form is None:
        return
    key = feature.Document.Name + "." + feature.Name
    lay = form.layout()
    if feature.TypeId in EXTRUDES:
        start = FromBox(form, feature)
        if isinstance(lay, QtWidgets.QBoxLayout):
            lay.insertWidget(0, start.box)
        elif isinstance(lay, QtWidgets.QGridLayout):
            # FreeCAD's panel is a grid: move its rows down one and put From on top
            items = pmfields.take_grid_rows(lay, lambda r: False)
            lay.addWidget(start.box, 0, 0, 1, max(2, lay.columnCount()))
            pmfields.put_grid_rows(lay, items)
        else:
            lay.addWidget(start.box)
        _live[key + ".from"] = start
        start.box.destroyed.connect(lambda *a, k=key + ".from": _live.pop(k, None))
    thin = ThinBox(form, feature)
    lay.addWidget(thin.box) if not isinstance(lay, QtWidgets.QGridLayout) else \
        lay.addWidget(thin.box, lay.rowCount(), 0, 1, max(2, lay.columnCount()))
    _live[key + ".thin"] = thin
    thin.box.destroyed.connect(lambda *a, k=key + ".thin": _live.pop(k, None))
    box = Contours(form, feature)
    lay.addWidget(box.box) if not isinstance(lay, QtWidgets.QGridLayout) else \
        lay.addWidget(box.box, lay.rowCount(), 0, 1, max(2, lay.columnCount()))
    _live[key] = box
    box.box.destroyed.connect(lambda *a, k=key: _live.pop(k, None))


_live = {}
