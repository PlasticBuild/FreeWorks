# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks Rib, which FreeCAD does not have.

SolidWorks: sketch an open line across a corner of the part (on a plane through
it), click Rib, set the thickness. The rib fills the space between the line and
the part, as thick as asked, centred on the sketch plane ("Parallel to Sketch").

Here the Rib is a PartDesign feature of its own (PartDesign::FeatureAdditivePython)
that keeps its sketch, thickness and side, so editing the sketch or the
thickness rebuilds it like any other feature. Click Rib with nothing selected
and it asks for a plane, opens a sketch there with the Line tool, and makes the
rib when the sketch is closed.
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

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore, QtWidgets

from . import bodynames
from . import naming, pmboxes, sketchstart
from . import simplefeature as sf
from .facemerge import tidy


def _error_css():
    """SolidWorks' red error line, readable on the dark look too (propertymanager.error_css)."""
    try:
        from . import propertymanager
        return propertymanager.error_css()
    except Exception:
        return "color: #c00000;"

COMMAND = "SWStyle_Rib"
TYPE = "PartDesign::FeatureAdditivePython"
SKETCH = "Sketcher::SketchObject"
MESSAGE = "Select a plane or planar face on which to sketch the feature cross-section."
FLIPPED_AWAY = ("The rib's material side points away from the part, so there is nothing to fill. "
                "Clear Flip material side.")

_watch = {"timer": None, "before": set(), "sketch": None, "ticks": 0}


# --------------------------------------------------------------------------- geometry
SIDES = ("Both", "First", "Second")
DIRECTIONS = ("Parallel", "Normal")
EXTENSIONS = ("Linear", "Natural")
REFERENCES = ("At sketch plane", "At wall interface")


def _slab(side, thickness, normal):
    """(start, end) offsets along the sketch normal for a thickness side."""
    if side == "First":
        return 0.0, thickness
    if side == "Second":
        return -thickness, 0.0
    return -thickness / 2.0, thickness / 2.0


def rib_solid(part, wire, normal, thickness, flip=False, side="Both", direction="Parallel",
              draft=0.0, outward=False, extension="Linear", reference="At sketch plane",
              reference_index=0, others=(), region_cache=None, found=None):
    """The rib for an open wire in a plane with this normal, or None.

    Parallel to Sketch (SolidWorks' default): the line's ends are carried on in their own
    direction past the part; the pieces of the plane that the line and the part close off are
    the rib's face, given its thickness across the plane (both sides, or one side). When the
    line closes off pieces on both of its sides, flip picks the other side. A draft makes the
    walls lean away from the line, thicker towards the part (thinner with outward); a line of
    several segments leans from the one reference_index names. found: a list that gets the
    references Next Reference goes through (equal ones make the same rib).

    Normal to Sketch: a band as thick as asked along the line, pushed from the sketch plane
    into the part until it meets it (flip pushes the other way).

    Type (Parallel to Sketch): Linear carries the line's ends on straight along their tangents;
    Natural carries an arc on round its own circle (a straight line goes on straight either way).
    """
    stop = _stops(wire, others)
    if direction == "Normal":
        return _normal_rib(part, wire, normal, thickness, flip, side, extension, stop)
    if region_cache is None:
        pieces = _regions(part, wire, normal, extension, stop)
    else:
        pieces = region_cache.regions(part, wire, normal, extension, stop)
    if not pieces:
        return None
    sides = {}
    for s_, face in pieces:
        sides.setdefault(s_, []).append(face)
    # SolidWorks: the material side arrow starts on the side the line closes off against the part;
    # Flip material side turns it to the other side, and when nothing closes that side off the rib
    # fails instead of filling the first side anyway (the checkbox would do nothing)
    natural = max(sides)
    pick = -natural if flip else natural
    if pick not in sides:
        raise RuntimeError(FLIPPED_AWAY)
    faces = sides[pick]
    shift = App.Vector(normal)
    shift.normalize()
    low, high = _slab(side, thickness, normal)
    rib = None
    for face in faces:
        if draft > 1e-9:
            solid = _drafted(face, wire, shift, low, high, draft, outward, pick,
                             part if reference == "At wall interface" else None, reference_index, found)
            if solid is None:
                raise RuntimeError("A rib draft needs a straight line in the rib sketch")
        else:
            solid = face.extrude(shift * (high - low))
            solid.translate(shift * low)
        rib = solid if rib is None else rib.fuse(solid)
    return _meet_part(rib, part, thickness)


def _meet_part(rib, part, thickness):
    """The rib carried on into the part where its ends meet it: a flat end on a round wall
    would leave air beside the sketch plane (SolidWorks runs the rib to the wall)."""
    if rib is None:
        return None
    out = rib
    for face in rib.Faces:
        try:
            centre = face.CenterOfMass
            if Part.Vertex(centre).distToShape(part)[0] > 1e-6:
                continue
            n = face.normalAt(0, 0)
            n.normalize()
            if rib.isInside(centre + n * 1e-3, 1e-9, False):
                n = n * -1
            prism = face.extrude(n * thickness)
            # only the air between this end and the wall: what lies in the wall or past it stays out (a
            # flat floor or a thin wall would get a bump outside the part; SolidWorks stops the rib at it)
            for gap in prism.cut(part).Solids:
                if gap.Volume > 1e-9 and gap.distToShape(face)[0] < 1e-6 and \
                        any(g.common(face).Area > 1e-9 for g in gap.Faces if g.Surface.TypeId == face.Surface.TypeId):
                    out = out.fuse(gap)
        except Exception:
            continue
    if out is not rib:
        try:
            out = tidy(out)
        except Exception as _fw_err:
            _fw_log("rib.py:137", _fw_err)
    return out


def straight_lines(wire):
    """The segments of a rib line that a draft can lean from."""
    return [e for e in wire.OrderedEdges if "Line" in type(e.Curve).__name__]


def _drafted(face, wire, n, low, high, angle, outward, side, part=None, reference_index=0, found=None):
    """The face's rib with walls leaning by angle away from a straight line. The thickness is
    the rib's at the sketch line, or (part given: At wall interface) at the wall where the
    face meets the part. reference_index is Next Reference: the segment of the line that the
    draft leans from, or, with a line of one segment, which wall when there are several."""
    import math
    lines = straight_lines(wire)
    if not lines:
        return None
    single = len(wire.Edges) == 1
    line = lines[reference_index % len(lines)]
    a, b = line.Vertexes[0].Point, line.Vertexes[-1].Point
    u = b - a
    u.normalize()
    v = n.cross(u)
    v.normalize()
    if side < 0:
        v = v * -1.0
    if not single:
        # towards the rib: the side of this segment that the face is on
        middle = (a + b) * 0.5
        step = v * min(1e-3, line.Length * 1e-3)
        ahead, behind = (face.isInside(middle + step * k, 1e-7, False) for k in (1.0, -1.0))
        if behind if ahead != behind else (face.CenterOfMass - middle).dot(v) < 0:
            v = v * -1.0
    t = math.tan(math.radians(angle)) * (-1.0 if outward else 1.0)
    lean_low, lean_high = low < 0, high > 0
    walls = []
    if part is not None:
        walls = [e for e in face.Edges
                 if Part.Vertex(e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)).distToShape(wire)[0] > 1e-6
                 and e.distToShape(part)[0] < 1e-6]
        if walls:
            walls.sort(key=lambda e: (e.CenterOfMass - a).dot(v))
            wall = walls[reference_index % len(walls) if single else 0]
            far = (wall.CenterOfMass - a).dot(v)         # the thickness holds at the wall's middle
            at_wall = far * t            # the walls have grown this much by the wall
            if lean_low:
                low += at_wall
            if lean_high:
                high -= at_wall
            if high - low < 1e-6:
                raise RuntimeError("The rib draft runs out of thickness before the sketch plane")
    if found is not None:
        found.append([round((e.CenterOfMass - a).dot(v), 6) for e in walls] if single else list(range(len(lines))))
    reach = face.BoundBox.DiagonalLength * 2 + 1.0
    # how far the walls go each way from the reference: they meet where the rib runs out of thickness
    ends = [0.0 if single else -reach, reach]
    lean = abs(t) * (lean_low + lean_high)
    if lean > 1e-12:
        meet = (high - low) / lean
        ends = [ends[0], min(reach, meet)] if t < 0 else [max(ends[0], -meet), ends[1]]
    lows = [low - d * t if lean_low else low for d in ends]
    highs = [high + d * t if lean_high else high for d in ends]
    centre = a - u * (reach * 4)
    pts = [centre + v * ends[0] + n * lows[0], centre + v * ends[1] + n * lows[1],
           centre + v * ends[1] + n * highs[1], centre + v * ends[0] + n * highs[0]]
    pts = [q for i, q in enumerate(pts) if not q.isEqual(pts[i - 1], 1e-9)]
    section = Part.Face(Part.makePolygon(pts + [pts[0]]))
    wedge = section.extrude(u * (reach * 8))
    lo, hi = min(lows), max(highs)
    slab = face.extrude(n * (hi - lo))
    slab.translate(n * lo)
    out = slab.common(wedge)
    return out if out.Volume > 1e-9 else None


def _stops(wire, others):
    """(start, end): whether each end of the line already meets another line of the sketch
    (then it is not carried on: that line's rib is the boundary it meets)."""
    vertexes = wire.OrderedVertexes
    out = []
    for p in (vertexes[0].Point, vertexes[-1].Point):
        v = Part.Vertex(p)
        out.append(any(v.distToShape(o)[0] < 1e-6 for o in others))
    return tuple(out)


def _normal_rib(part, wire, normal, thickness, flip, side, extension="Linear", stop=(False, False)):
    """Normal to Sketch: the line's band pushed into the part. The line's ends are carried on to
    the walls first (SolidWorks' Linear type); with nothing to meet there, the line as drawn."""
    n = App.Vector(normal)
    n.normalize()
    vertexes = wire.OrderedVertexes
    a, b = vertexes[0].Point, vertexes[-1].Point
    u = b - a
    if u.Length < 1e-9:
        return None
    u.normalize()
    across = n.cross(u)
    across.normalize()
    reach = part.BoundBox.DiagonalLength * 2 + wire.BoundBox.DiagonalLength
    edges = wire.OrderedEdges
    head = [] if stop[0] else [_carry_on(edges[0], a, reach, extension)]
    tail = [] if stop[1] else [_carry_on(edges[-1], b, reach, extension)]
    try:
        long_wire = Part.Wire(Part.__sortEdges__(head + list(edges) + tail))
    except Exception:
        long_wire = Part.Wire(head + list(edges) + tail)
    foot = _band(wire, thickness, side, across)
    if foot is None:
        return None

    def push(line, sign):
        band = _band(line, thickness, side, across)
        if band is None:
            return None
        prism = band.extrude(n * (sign * reach))
        try:
            rest = prism.cut(part)
        except Exception:
            return None
        box = part.BoundBox
        box.enlarge(1e-4)
        keep = [sol for sol in rest.Solids
                if box.isInside(sol.BoundBox) and sol.distToShape(foot)[0] < 1e-5
                and sol.distToShape(part)[0] < 1e-5]
        if not keep:
            return None
        return keep[0] if len(keep) == 1 else keep[0].fuse(keep[1:])

    for line in (long_wire, wire):
        for sign in (-1.0, 1.0):
            got = push(line, sign)
            if got is None:
                continue
            if not flip:
                return got
            # SolidWorks: the arrow starts pointing into the part; Flip points it the other way,
            # and the rib fails when nothing is there to meet
            for other in (long_wire, wire):
                turned = push(other, -sign)
                if turned is not None:
                    return turned
            raise RuntimeError(FLIPPED_AWAY)
    return None


def _band(line, thickness, side, across):
    """A flat strip as wide as the thickness along line (centred, or to one side). A single
    straight line has no plane of its own for FreeCAD's 2D offset: the strip is each edge
    pushed sideways in the sketch plane."""
    start = {"First": 0.0, "Second": -thickness}.get(side, -thickness / 2.0)
    strip = None
    for edge in line.Edges:
        face = edge.extrude(across * thickness)
        face.translate(across * start)
        strip = face if strip is None else strip.fuse(face)
    if strip is None:
        return None
    try:
        strip = strip.removeSplitter()
    except Exception as _fw_err:
        _fw_log("rib.py:262", _fw_err)
    return strip


def _carry_on(edge, point, reach, extension):
    """The edge carried on past point: its tangent line (Linear), or the rest of its circle
    (Natural, for an arc)."""
    if extension == "Natural" and isinstance(edge.Curve, Part.Circle):
        import math
        u0, u1 = edge.FirstParameter, edge.LastParameter
        if edge.Vertexes[0].Point.isEqual(point, 1e-7):
            arc = Part.ArcOfCircle(edge.Curve, u0 - (2 * math.pi - (u1 - u0)), u0)
        else:
            arc = Part.ArcOfCircle(edge.Curve, u1, u1 + (2 * math.pi - (u1 - u0)))
        return arc.toShape()
    return Part.LineSegment(point, point + _tangent(edge, point) * reach).toShape()


class _PanelRegions:
    """Keep one plane split during a straight web edit. Width and draft
    only affect what happens after the split. Keep the located OCC shapes
    alive for identity checks and give each build its own faces."""
    entry = None

    def regions(self, part, wire, normal, extension, stop):
        edges = wire.OrderedEdges
        if len(edges) != 1 or not isinstance(edges[0].Curve, Part.Line):
            return _regions(part, wire, normal, extension, stop)
        edge = edges[0]
        key = (extension, stop, tuple(normal), tuple(tuple(v.Point) for v in wire.OrderedVertexes))
        if self.entry is not None:
            base, line, previous, pieces = self.entry
            if key == previous and part.isEqual(base) and edge.isEqual(line):
                return [(side, f.copy(False, False)) for side, f in pieces]
        pieces = _regions(part, wire, normal, extension, stop)
        self.entry = (part, edge, key, [(side, f.copy(False, False)) for side, f in pieces]) if pieces else None
        return pieces


def _regions(part, wire, normal, extension="Linear", stop=(False, False)):
    """[(side, face)]: closed-off pieces of the sketch plane between the line and the part."""
    vertexes = wire.OrderedVertexes
    a, b = vertexes[0].Point, vertexes[-1].Point
    if a.isEqual(b, 1e-7):
        return []
    n = App.Vector(normal)
    n.normalize()
    across = n.cross(b - a)
    if across.Length < 1e-9:
        return []
    across.normalize()
    edges = wire.OrderedEdges
    reach = part.BoundBox.DiagonalLength * 2 + wire.BoundBox.DiagonalLength
    if len(edges) == 1 and extension == "Natural" and isinstance(edges[0].Curve, Part.Circle):
        cutter = [edges[0], _carry_on(edges[0], b, reach, extension)]    # one arc: the rest of its circle
    else:
        cutter = ([] if stop[0] else [_carry_on(edges[0], a, reach, extension)]) + list(edges) + \
                 ([] if stop[1] else [_carry_on(edges[-1], b, reach, extension)])
    centre = (a + b) * 0.5
    u = b - a
    u.normalize()
    size = reach * 3
    big = Part.makePlane(2 * size, 2 * size, centre - u * size - across * size, n, u)
    try:
        # one connected wire: loose edges meeting an arc at a tangent do not split the plane
        tool = Part.Wire(Part.__sortEdges__(cutter))
    except Exception:
        tool = Part.Compound(cutter)
    try:
        split = big.generalFuse([tool])[0]
    except Exception:
        return []
    out = []
    border = big.OuterWire
    for piece in split.Faces:
        try:
            rest = piece.cut(part)
        except Exception:
            continue
        for face in rest.Faces:
            if face.Area < 1e-9 or face.distToShape(wire)[0] > 1e-6:
                continue
            if face.distToShape(border)[0] < 1e-6:
                continue  # open space reaching the edge of the plane
            side = 1 if (face.CenterOfMass - centre).dot(across) >= 0 else -1
            out.append((side, face))
    return out


def _tangent(edge, point):
    """Unit tangent at the end of edge that is at point, pointing away from the edge."""
    if edge.Vertexes[0].Point.isEqual(point, 1e-7):
        t = edge.tangentAt(edge.FirstParameter) * -1
    else:
        t = edge.tangentAt(edge.LastParameter)
    t.normalize()
    return t


def _open_wires(sketch):
    """The sketch's open lines or chains of lines, each a rib wall (SolidWorks takes several
    at once); [] for none."""
    try:
        edges = [e for e in sketch.Shape.Edges]
    except Exception:
        return []
    if not edges:
        return []
    wires = []
    for group in Part.sortEdges(edges):
        try:
            wires.append(Part.Wire(group))
        except Exception:
            # a network of lines meeting at junctions (E13-15): each line is a wall of its own
            for e in group:
                try:
                    wires.append(Part.Wire([e]))
                except Exception as _fw_err:
                    _fw_log("rib.py:359", _fw_err)
    return [w for w in wires if not w.isClosed()]


def _open_wire(sketch):
    wires = _open_wires(sketch)
    return wires[0] if wires else None


def contour_of(wires, edge):
    """Which of the rib lines this sketch edge belongs to, or None."""
    middle = Part.Vertex(edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0))
    for i, wire in enumerate(wires):
        if middle.distToShape(wire)[0] < 1e-6:
            return i
    return None


def _picked_subs(link):
    """The element names of a one-object pick ("" for a whole object); [] without one."""
    if not link:
        return []
    subs = link[1]
    return [s for s in (subs if isinstance(subs, (list, tuple)) else [subs])]


def contours(obj, wires):
    """Selected Contours: the rib lines picked (all of the sketch's while none is), in the order picked."""
    subs = [s for s in _picked_subs(getattr(obj, "Contours", None)) if s]
    if not subs:
        return list(wires)
    out = []
    for sub in subs:
        try:
            i = contour_of(wires, obj.Sketch.Shape.getElement(sub))
        except Exception:
            i = None
        if i is not None and i not in out:
            out.append(i)
    if not out:
        raise RuntimeError("The lines under Selected Contours are gone from the rib sketch. Select them again, "
                           "or clear the list to use the whole sketch")
    return [wires[i] for i in out]


def _part_of(obj, base):
    """(the body the rib joins, the part's other bodies): Selected Body in a part with several."""
    picked = getattr(obj, "SelectedBody", None)
    solids = list(base.Solids)
    if not picked or picked[0] is None or len(solids) < 2:
        return base, []
    from .loftsweep import body_holds
    for sub in _picked_subs(picked) or [""]:
        try:
            item = picked[0].Shape.getElement(sub) if sub else picked[0].Shape
        except Exception:
            continue
        for solid in solids:
            if body_holds(solid, item):
                return solid, [s for s in solids if s is not solid]
    raise RuntimeError("The body the rib joins is gone. Select it again under Selected Body")


def _free_rib_line(sketch):
    """A sketch Rib may start on when picked: open lines only (one or several, as SolidWorks
    allows), and not one another feature already uses (the rectangle a Shell's boss came
    from gets the plane prompt instead: ChatGPT E13-12, E14-08)."""
    try:
        edges = sketch.Shape.Edges
        if not edges:
            return False
        if any(Part.Wire(group).isClosed() for group in Part.sortEdges(edges)):
            return False
    except Exception as _fw_err:
        _fw_log("rib.py:380", _fw_err)
        return False
    for user in sketch.InList:
        if user.TypeId.startswith("PartDesign::") and user.TypeId != "PartDesign::Body":
            profile = getattr(user, "Profile", None)
            if profile and profile[0] is sketch:
                return False
    return True


# --------------------------------------------------------------------------- feature
def ensure(obj):
    """SolidWorks' Rib parameters (also added to ribs saved before they existed)."""
    have = obj.PropertiesList
    if "ThicknessSide" not in have:
        obj.addProperty("App::PropertyEnumeration", "ThicknessSide", "Rib", "First side, both sides or second side")
        obj.ThicknessSide = list(SIDES)
        obj.ThicknessSide = "Both"
    if "ExtrusionDirection" not in have:
        obj.addProperty("App::PropertyEnumeration", "ExtrusionDirection", "Rib", "Parallel to sketch or normal to sketch")
        obj.ExtrusionDirection = list(DIRECTIONS)
        obj.ExtrusionDirection = "Parallel"
    if "DraftOn" not in have:
        obj.addProperty("App::PropertyBool", "DraftOn", "Rib", "Draft the rib walls")
    if "DraftAngle" not in have:
        obj.addProperty("App::PropertyAngle", "DraftAngle", "Rib", "Draft angle")
        obj.DraftAngle = 1.0
    if "DraftOutward" not in have:
        obj.addProperty("App::PropertyBool", "DraftOutward", "Rib", "Draft outward")
    if "Extension" not in have:
        obj.addProperty("App::PropertyEnumeration", "Extension", "Rib", "Type: Linear carries the line's ends on straight, Natural carries an arc on round its circle")
        obj.Extension = list(EXTENSIONS)
        obj.Extension = "Linear"
    if "DraftReference" not in have:
        obj.addProperty("App::PropertyEnumeration", "DraftReference", "Rib",
                        "Where the thickness is measured with a draft: at the sketch plane or at the wall interface")
        obj.DraftReference = list(REFERENCES)
        obj.DraftReference = "At sketch plane"
    if "DraftReferenceIndex" not in have:
        obj.addProperty("App::PropertyInteger", "DraftReferenceIndex", "Rib",
                        "Next Reference: which wall the thickness is measured at, or which segment of the line "
                        "the draft leans from")
    if "Contours" not in have:
        obj.addProperty("App::PropertyLinkSub", "Contours", "Rib",
                        "Selected Contours: the sketch lines that make ribs (none: all of them)")
        obj.setEditorMode("Contours", 2)
    if "SelectedBody" not in have:
        obj.addProperty("App::PropertyLinkSub", "SelectedBody", "Rib",
                        "Selected Body: the body the rib joins in a part with several (none: the whole part)")
        obj.setEditorMode("SelectedBody", 2)


def name_rib(obj, rib, base, wire, normal):
    """The solid of a rib that goes Parallel to Sketch with names that stay: its two walls, a face along each piece of
    the line, and one on each face of the part it stands on (skinnames), so that a Fillet along it outlives its draft
    switched on or off. A rib of several pieces, or with a face that is none of these, keeps FreeCAD's names."""
    from . import skinnames
    sketch = obj.Sketch.Shape
    n = App.Vector(normal).normalize()

    def middle(edge):
        return edge.valueAt(edge.getParameterByLength(edge.Length / 2.0))

    def named(kind, many, at):
        """The lasting name of the sketch's line or corner that stands at this point."""
        for i, element in enumerate(many):
            if (element.Point if kind == "Vertex" else middle(element)).isEqual(at, 1e-6):
                return skinnames.element_name(sketch, "%s%d" % (kind, i + 1))
        return ""

    def labels():
        if len(rib.Solids) != 1:
            return None
        pieces = [(named("Edge", sketch.Edges, middle(e)), Part.Vertex(middle(e))) for e in wire.Edges]
        ends = [(named("Vertex", sketch.Vertexes, v.Point), v)
                for v in (wire.OrderedVertexes[0], wire.OrderedVertexes[-1])]
        out = {}
        for i, face in enumerate(rib.Faces):
            point = skinnames.inner_point(face)
            lean = face.normalAt(*face.Surface.parameter(point)).dot(n) if isinstance(face.Surface, Part.Plane) else 0.0
            along = [name for name, mark in pieces if face.distToShape(mark)[0] < 1e-6]
            if abs(lean) > 0.3:         # a draft of 60 degrees at the most
                out[i] = "wall|%s" % ("high" if lean > 0 else "low")
            elif along:
                out[i] = "line|%s" % along[0] if len(along) == 1 and along[0] else ""
            else:
                under = skinnames.face_under(base, point)
                if under is not None:
                    name = skinnames.element_name(base, "Face%d" % (under + 1))
                    out[i] = name and "on|" + name
                else:                   # the line carried on past its end
                    past = [name for name, mark in ends if face.distToShape(mark)[0] < 1e-6]
                    out[i] = "past|%s" % past[0] if len(past) == 1 and past[0] else ""
        told = list(out.values())
        return out if all(told) and len(set(told)) == len(told) else None
    return skinnames.put_faces(obj, rib, labels)


class RibFeature:
    def __init__(self, obj):
        obj.addProperty("App::PropertyLink", "Sketch", "Rib", "Sketch with the open rib line")
        obj.addProperty("App::PropertyLength", "Thickness", "Rib", "Rib thickness, centered on the sketch plane")
        obj.addProperty("App::PropertyBool", "Flip", "Rib", "Fill on the other side of the line")
        obj.Thickness = 10.0
        ensure(obj)
        obj.Proxy = self

    def execute(self, obj):
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
        sketch = obj.Sketch
        if base is None or base.isNull() or sketch is None:
            raise RuntimeError("Rib needs a part to attach to and a sketch")
        wires = _open_wires(sketch)
        if not wires:
            raise RuntimeError("Rib needs a sketch with an open line or chain of lines")
        normal = sketch.Placement.Rotation.multVec(App.Vector(0, 0, 1))
        ensure(obj)
        from . import fcache
        ckey = fcache.key(obj, base)
        hit = fcache.get(ckey)
        if hit is not None and ckey in self._found():
            self.references = self._found()[ckey]
            sf.store(obj, hit[0], hit[1])
            return
        chosen = contours(obj, wires)
        part, rest = _part_of(obj, base)
        found = []
        rib = None
        panel = current()
        cache = None
        if (panel is not None and panel.obj is obj and len(wires) == 1 and not fcache.BYPASS[0]):
            cache = panel.regions
        for wire in chosen:
            one = rib_solid(part, wire, normal, float(obj.Thickness), obj.Flip, obj.ThicknessSide,
                            obj.ExtrusionDirection, float(obj.DraftAngle) if obj.DraftOn else 0.0,
                            bool(obj.DraftOutward), obj.Extension, obj.DraftReference,
                            int(obj.DraftReferenceIndex), [w for w in chosen if w is not wire], cache, found)
            if one is None:
                continue
            rib = one if rib is None else rib.fuse(one)
        if rib is None:
            raise RuntimeError("The rib line does not close a region against the part")
        if len(chosen) == 1 and obj.ExtrusionDirection != "Normal":
            rib = name_rib(obj, rib, base, chosen[0], normal)
        result = part.fuse(rib)
        try:
            result = tidy(result)
        except Exception as _fw_err:
            _fw_log("rib.py:461", _fw_err)
        solids = rest + list(result.Solids)
        final = solids[0] if len(solids) == 1 else bodynames.compound(solids)
        fcache.put(ckey, final, rib)    # ensure() ran before lookup, no inputs changed during the build
        self.references = max(found or [[0]], key=len)
        self._found()[ckey] = self.references
        sf.store(obj, final, rib)

    references = [0]        # what Next Reference goes through with these settings

    def _found(self):
        """{cache key: references} of the shapes this rib has put in fcache."""
        if not hasattr(self, "_seen") or len(self._seen) > 200:
            self._seen = {}
        return self._seen

    def onDocumentRestored(self, obj):
        obj.Proxy = self
        ensure(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def is_rib(obj):
    return (getattr(obj, "TypeId", None) == TYPE
            and isinstance(getattr(obj, "Proxy", None), RibFeature))


class RibView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            icon = icons.family("FEATURES_RIB")
            if not icon.isNull():
                return icon         # a QIcon: FreeCAD reads a returned QPixmap as a QIcon
        except Exception as _fw_err:
            _fw_log("rib.py:492", _fw_err)
        return ":/icons/PartDesign_Pad.svg"

    def claimChildren(self):
        # FreeCAD asks before attach() when a saved part opens (the view's class comes back later)
        sketch = getattr(getattr(self, "Object", None), "Sketch", None)
        return [sketch] if sketch is not None else []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        # A tree click selects the last build. Its old face numbers may
        # mean something else as soon as the user changes the side.
        selected = Gui.Selection.getSelection()
        if len(selected) == 1 and selected[0] is vobj.Object:
            Gui.Selection.clearSelection()
        Gui.Control.showDialog(RibPanel(vobj.Object, new=False))
        return True

    def unsetEdit(self, vobj, mode=0):
        global _current
        if _current is not None and _current.obj is vobj.Object:
            _current._stop()
            _current = None
        Gui.Control.closeDialog()
        return True

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _side_icon(kind):
    """Small drawn pictures for the side and direction buttons (no SolidWorks artwork)."""
    from PySide import QtGui
    from . import hidpi as _hidpi   # hidpi-1119: drawn at the screen's scale
    pm = _hidpi.canvas(22, 22)
    pm.fill(QtCore.Qt.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.Antialiasing)
    grey, blue = QtGui.QColor(120, 120, 120), QtGui.QColor(40, 110, 220)
    p.setPen(QtGui.QPen(grey, 1.5, QtCore.Qt.DashLine))
    if kind in ("First", "Both", "Second"):
        p.drawLine(11, 2, 11, 20)                      # the sketch line seen end on
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(blue)
        x = {"First": 11, "Both": 7, "Second": 3}[kind]
        p.drawRect(x, 5, 8, 12)
    elif kind == "Parallel":
        p.drawLine(2, 16, 20, 16)                      # the sketch plane
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(blue)
        p.drawPolygon(QtGui.QPolygonF([QtCore.QPointF(4, 16), QtCore.QPointF(18, 16), QtCore.QPointF(18, 5)]))
    else:
        p.drawLine(2, 4, 20, 4)
        p.setPen(QtCore.Qt.NoPen)
        p.setBrush(blue)
        p.drawRect(8, 4, 6, 15)
    p.end()
    return QtGui.QIcon(pm)


def mw():
    return Gui.getMainWindow()


_current = None


def current():
    """The open Rib PropertyManager (pmhandles' thickness handle), or None."""
    return _current


class _Guides:
    """Width rails on the original line and an arrow pointing into the web.
    Use the same temporary visibility mechanism as the sketch editor."""
    def __init__(self, obj):
        self.obj = obj
        self.detail = False
        self.picking = ""           # the pick box in use: its lines or bodies have to be in view
        self.overlay = self.tv = self.last = None
        self.lines = None

    def clear(self):
        self.lines = None
        if self.overlay is not None:
            self.overlay.remove()
            self.overlay = None
        if self.tv is not None:
            tv, self.tv = self.tv, None
            try:
                tv.restore()
            except Exception as error:
                _fw_log("rib:restore preview", error)

    def segments(self):
        obj = self.obj
        sk = obj.Sketch
        body = obj.getParentGeoFeatureGroup()
        if (self.detail or obj.DraftOn or obj.ExtrusionDirection != "Parallel" or sk is None
                or body is None or body.Tip is not obj or not body.Visibility
                or obj.BaseFeature is None or (self.tv is None and not obj.Visibility)):
            return None
        edges = sk.Shape.Edges
        if len(edges) != 1 or not isinstance(edges[0].Curve, Part.Line):
            return None
        edge = edges[0]
        a, b = [v.Point for v in edge.Vertexes]
        normal = sk.Placement.Rotation.multVec(App.Vector(0, 0, 1))
        along = b - a
        length = along.Length
        if length < 1e-6:
            return None
        along.normalize()
        across = normal.cross(along)
        mid = (a + b) * .5
        key = (sk.Name, tuple(a), tuple(b), tuple(normal))
        if "Invalid" not in obj.State and not obj.AddSubShape.isNull():
            centre = obj.Placement.multVec(obj.AddSubShape.CenterOfMass)
            sign = 1 if (centre - mid).dot(across) > 0 else -1
            self.last = (key, -sign if obj.Flip else sign)
        elif (self.last is None or self.last[0] != key
              or FLIPPED_AWAY not in obj.getStatusString()):
            return None
        sign = -self.last[1] if obj.Flip else self.last[1]
        size = length * .05
        tip = mid + across * (size * sign)
        back = mid + across * (.62 * size * sign)
        span = along * (.18 * size)
        low, high = _slab(obj.ThicknessSide, float(obj.Thickness), normal)
        place = body.getGlobalPlacement()
        def pair(x, y):
            return place.multVec(x), place.multVec(y)
        rails = [pair(a + normal * d, b + normal * d) for d in (low, high) if d]
        return [pair(a, b)], rails, [pair(mid, tip), pair(tip, back + span),
                                     pair(tip, back - span), pair(back + span, back - span)]

    def _show_picks(self):
        """While a box takes picks the part shows as it is before the rib, with the rib sketch for Selected
        Contours (its lines are inside the rib)."""
        self.clear()
        if self.obj.BaseFeature is None:
            return
        from Show import TempoVis
        self.tv = TempoVis(self.obj.Document)
        self.tv.hide(self.obj, links_too=False)
        self.tv.show(self.obj.BaseFeature, links_too=False)
        if self.picking == "contours" and self.obj.Sketch is not None:
            self.tv.show(self.obj.Sketch, links_too=False)

    def reference(self):
        """The segment a draft leans from and the way it leans, drawn on the rib: Next Reference goes on to
        the next one. Nothing for a line of one segment."""
        obj, sk = self.obj, self.obj.Sketch
        body = obj.getParentGeoFeatureGroup()
        if (self.detail or not obj.DraftOn or obj.ExtrusionDirection != "Parallel" or sk is None or body is None
                or not obj.Visibility or "Invalid" in obj.State or obj.AddSubShape.isNull()):
            return None
        normal = sk.Placement.Rotation.multVec(App.Vector(0, 0, 1))
        shape = obj.AddSubShape.copy()
        shape.Placement = obj.Placement.multiply(shape.Placement)
        place = body.getGlobalPlacement()
        lines, arrows = [], []
        for wire in contours(obj, _open_wires(sk)):
            straight = straight_lines(wire)
            if len(wire.Edges) < 2 or not straight:
                continue
            edge = straight[int(obj.DraftReferenceIndex) % len(straight)]
            a, b = [v.Point for v in edge.Vertexes]
            along = b - a
            size = min(along.Length * .25, shape.BoundBox.DiagonalLength * .05)
            along.normalize()
            across = normal.cross(along)
            mid = (a + b) * .5
            if not shape.isInside(mid + across * min(1e-2, size * .1), 1e-6, True):
                across = across * -1
            tip, back = mid + across * size, mid + across * (.62 * size)
            span = along * (.18 * size)
            pair = lambda x, y: (place.multVec(x), place.multVec(y))
            lines.append(pair(a, b))
            arrows += [pair(mid, tip), pair(tip, back + span), pair(tip, back - span), pair(back + span, back - span)]
        return (lines, [], arrows) if lines else None

    def refresh(self):
        try:
            if self.picking:
                self._show_picks()
                return
            lines = self.segments()
            over = None if lines else self.reference()      # drawn on the rib, which stays in view
            if not lines and not over:
                self.clear()
                return
            if over and self.tv is not None:
                self.clear()
            lines = lines or over
            from . import filletpm
            from pivy import coin
            if self.overlay is None:
                self.overlay = filletpm.Overlay()
                if self.overlay.root is None:
                    self.clear()
                    return
            layer = self.overlay.hints
            layer.removeAllChildren()
            light = coin.SoLightModel()
            light.model = coin.SoLightModel.BASE_COLOR
            layer.addChild(light)
            axis, rails, arrow = lines
            self.overlay._lines(layer, [], (1., .94, 0.), 2, rails)
            # Seen normal to the sketch, both rails project onto the
            # sketch line. Give the original line and arrow priority.
            depth = coin.SoDepthBuffer()
            depth.test = False
            depth.write = False
            layer.addChild(depth)
            self.overlay._lines(layer, [], (0., .05, 1.), 2, axis)
            self.overlay._lines(layer, [], (.22, .22, .22), 3, arrow)
            if self.tv is None and not over:
                from Show import TempoVis
                self.tv = TempoVis(self.obj.Document)
                self.tv.hide(self.obj, links_too=False)
                self.tv.show(self.obj.BaseFeature, links_too=False)
            self.lines = lines
        except Exception as error:
            self.clear()
            _fw_log("rib:width guides", error)


class RibPanel(QtCore.QObject):
    """The Rib PropertyManager (SolidWorks): Parameters - Thickness (first side / both sides /
    second side) and the thickness, Extrusion direction (parallel / normal to sketch), Flip
    material side, Draft On/Off + angle + Draft outward, Next Reference, Type Linear / Natural (normal
    only); Selected Body - the body the rib joins, in a part with several; Selected Contours - the sketch
    lines that make ribs (click the box, then lines of the sketch; another sketch takes its place)."""

    def __init__(self, obj, new):
        super().__init__()
        global _current
        self.guides = _Guides(obj)
        self.regions = _PanelRegions()
        _current = self
        self.obj = obj
        self.new = new
        ensure(obj)
        if not new and not obj.Document.HasPendingTransaction:
            # SolidWorks: an edit is one undo step, and Cancel puts the rib back as it was
            obj.Document.openTransaction("Edit Rib")
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle("Parameters")
        self.form.setProperty("swstyle_pm_title", "Rib")
        self.form.setProperty("swstyle_pm_icon", "FEATURES_RIB")
        layout = QtWidgets.QVBoxLayout(self.form)
        layout.addWidget(QtWidgets.QLabel("Thickness:"))
        row = QtWidgets.QHBoxLayout()
        self.sides = {}
        group = QtWidgets.QButtonGroup(self.form)
        tips = {"First": "First Side", "Both": "Both Sides", "Second": "Second Side"}
        for kind in ("First", "Both", "Second"):
            b = QtWidgets.QToolButton()
            b.setObjectName("SWRibSide" + kind)
            b.setCheckable(True)
            b.setIcon(_side_icon(kind))
            b.setIconSize(QtCore.QSize(22, 22))
            b.setToolTip(tips[kind])
            b.setChecked(obj.ThicknessSide == kind)
            group.addButton(b)
            b.toggled.connect(lambda on: on and self._changed())
            row.addWidget(b)
            self.sides[kind] = b
        row.addStretch(1)
        layout.addLayout(row)
        self.thickness = QtWidgets.QDoubleSpinBox()
        self.thickness.setObjectName("SWRibThickness")
        self.thickness.setRange(0.01, 10000.0)
        self.thickness.setDecimals(2)
        self.thickness.setSuffix(" mm")
        self.thickness.setToolTip("Rib Thickness")
        self.thickness.setKeyboardTracking(False)
        self.thickness.setValue(float(obj.Thickness))
        self.thickness.valueChanged.connect(self._changed)
        layout.addWidget(self.thickness)
        layout.addWidget(QtWidgets.QLabel("Extrusion direction:"))
        row = QtWidgets.QHBoxLayout()
        self.dirs = {}
        group = QtWidgets.QButtonGroup(self.form)
        for kind, tip in (("Parallel", "Parallel to Sketch"), ("Normal", "Normal to Sketch")):
            b = QtWidgets.QToolButton()
            b.setObjectName("SWRibDir" + kind)
            b.setCheckable(True)
            b.setIcon(_side_icon(kind))
            b.setIconSize(QtCore.QSize(22, 22))
            b.setToolTip(tip)
            b.setChecked(obj.ExtrusionDirection == kind)
            group.addButton(b)
            b.toggled.connect(lambda on: on and self._changed())
            row.addWidget(b)
            self.dirs[kind] = b
        row.addStretch(1)
        layout.addLayout(row)
        self.flip = QtWidgets.QCheckBox("Flip material side")
        self.flip.setObjectName("SWRibFlip")
        self.flip.setChecked(bool(obj.Flip))
        self.flip.setProperty("swlayout_indent", 0)     # stands under the direction buttons, not at the draft's fields
        self.flip.toggled.connect(self._changed)
        layout.addWidget(self.flip)
        grid = QtWidgets.QGridLayout()
        self.draft_on = QtWidgets.QToolButton()
        self.draft_on.setObjectName("SWRibDraftOnOff")
        self.draft_on.setCheckable(True)
        self.draft_on.setToolTip("Draft On/Off")
        try:
            from . import icons
            icon = icons.family("FEATURES_DRAFT")
        except Exception:
            icon = None
        if icon is None or icon.isNull():
            self.draft_on.setText("Draft")
        else:
            self.draft_on.setIcon(icon)
        self.draft_on.setChecked(bool(obj.DraftOn))
        self.draft = QtWidgets.QDoubleSpinBox()
        self.draft.setObjectName("SWRibDraftAngle")
        self.draft.setRange(0.01, 89.0)
        self.draft.setDecimals(2)
        self.draft.setSuffix("°")
        self.draft.setKeyboardTracking(False)
        self.draft.setValue(float(obj.DraftAngle) or 1.0)
        self.outward = QtWidgets.QCheckBox("Draft outward")
        self.outward.setObjectName("SWRibDraftOutward")
        self.outward.setChecked(bool(obj.DraftOutward))
        grid.addWidget(self.draft_on, 0, 0, QtCore.Qt.AlignLeft)
        grid.addWidget(self.draft, 0, 1)
        self.references = {}
        group = QtWidgets.QButtonGroup(self.form)
        for i, (kind, name) in enumerate((("At sketch plane", "AtSketch"), ("At wall interface", "AtWall"))):
            b = QtWidgets.QRadioButton(kind)
            b.setObjectName("SWRibDraft" + name)
            b.setToolTip("The rib thickness is measured here")
            b.setChecked(obj.DraftReference == kind)
            group.addButton(b)
            b.toggled.connect(lambda on: on and self._changed())
            grid.addWidget(b, 1 + i, 1)
            self.references[kind] = b
        grid.addWidget(self.outward, 3, 1)
        self.next_ref = QtWidgets.QPushButton("Next Reference")
        self.next_ref.setObjectName("SWRibNextReference")
        self.next_ref.clicked.connect(self._next_reference)
        grid.addWidget(self.next_ref, 4, 1)
        layout.addLayout(grid)
        for w in (self.draft_on, self.outward):
            w.toggled.connect(self._changed)
        self.draft.valueChanged.connect(self._changed)
        self.type_label = QtWidgets.QLabel("Type:")
        self.type_label.setObjectName("SWRibTypeLabel")
        layout.addWidget(self.type_label)
        self.types = {}
        group = QtWidgets.QButtonGroup(self.form)
        for kind, tip in (("Linear", "Carry the line's ends on straight to the part"),
                          ("Natural", "Carry an arc on round its own circle to the part")):
            b = QtWidgets.QRadioButton(kind)
            b.setObjectName("SWRibType" + kind)
            b.setToolTip(tip)
            b.setChecked(obj.Extension == kind)
            group.addButton(b)
            b.toggled.connect(lambda on: on and self._changed())
            layout.addWidget(b)
            self.types[kind] = b
        self.error = QtWidgets.QLabel("")
        self.error.setWordWrap(True)
        self.error.setStyleSheet(_error_css())
        layout.addWidget(self.error)
        self.picking = ""           # "contours", "body" or "": the box that takes the picks
        self.contours_form, self.contours = self._pick_box(
            "Selected Contours", "SWRibContours", 3, "contours",
            "The rib sketch. Click here, then the lines of the sketch that make ribs. "
            "Another sketch takes this one's place.")
        self.body_form, self.body_list = self._pick_box(
            "Selected Body", "SWRibBody", 1, "body",
            "Click here, then the body the rib joins (empty: every body it meets)")
        self.form = [self.form] + ([self.body_form] if self._several_bodies() else []) + [self.contours_form]
        try:
            Gui.Selection.addObserver(self)
        except Exception as _fw_err:
            _fw_log("rib.py:717", _fw_err)
        self._enable()
        self._show_state()
        self._show_contours()
        from . import safe_later as _sl; _sl.later(0, self._fold_contours, self, "contours")

    def _fold_contours(self, tries=0):
        """Selected Contours starts folded, as SolidWorks (the sketch is already in it). The
        box is folded once the task panel shows it."""
        try:
            if not self.contours.isVisible():
                if tries < 20:
                    from . import safe_later as _sl; _sl.later(100, lambda: self._fold_contours(tries + 1), self, "contours")
                return
            for group in mw().findChildren(QtWidgets.QWidget):
                if not group.inherits("QSint::ActionGroup") or not group.isAncestorOf(self.contours):
                    continue
                QtCore.QMetaObject.invokeMethod(group, "showHide")
                App.Console.PrintLog("FreeCAD: rib contours folded after %d tries\n" % tries)
                return
            App.Console.PrintLog("FreeCAD: rib contours box not found\n")
        except Exception as error:
            App.Console.PrintLog("FreeCAD: rib contours fold: %s\n" % error)

    def _pick_box(self, title, name, rows, kind, tip):
        """(group, list): a box of picks. Click it to pick, click it again to stop."""
        form = QtWidgets.QWidget()
        form.setWindowTitle(title)
        lay = QtWidgets.QVBoxLayout(form)
        box = QtWidgets.QListWidget()
        box.setObjectName(name)
        box.setFixedHeight(8 + 18 * rows)
        box.setToolTip(tip)
        lay.addWidget(box)
        lay.addStretch(1)
        box.viewport().installEventFilter(self)
        pmboxes.bind(box, remove=lambda row: self._take_out(kind, row), clear=lambda: self._take_out(kind))
        return form, box

    def _body_name(self):
        """The name the selected body has in the Solid Bodies folder."""
        obj, base = self.obj, self.obj.BaseFeature
        try:
            from . import multibody
            chain = multibody._chain(obj.getParentGeoFeatureGroup())
            solids = base.Shape.Solids
            names = multibody._history_names(chain[:chain.index(base) + 1], solids)
            joined = _part_of(obj, base.Shape)[0]
            return next(n for n, s in zip(names, solids) if s.isSame(joined))
        except Exception as error:
            _fw_log("rib:body name", error)
            return base.Label if base is not None else ""

    def _several_bodies(self):
        base = self.obj.BaseFeature
        try:
            return base is not None and len(base.Shape.Solids) > 1
        except Exception:
            return False

    def _references(self):
        """What Next Reference goes through: segments of the line, or walls at different distances."""
        return list(getattr(self.obj.Proxy, "references", None) or [0])

    def _next_reference(self):
        refs, now = self._references(), int(self.obj.DraftReferenceIndex)
        following = range(now + 1, now + len(refs) + 1)     # past walls as far away as this one: the same rib
        self.obj.DraftReferenceIndex = next((i for i in following if refs[i % len(refs)] != refs[now % len(refs)]), now + 1)
        self._changed()

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        try:
            if event.type() == QtCore.QEvent.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
                box = watched.parent()
                kind = "contours" if box is self.contours else "body"
                on_row = box.itemAt(event.position().toPoint()) is not None and bool(self._picks(kind))
                self._pick(kind if on_row or self.picking != kind else "")     # a row is chosen to delete it
        except Exception as _fw_err:
            _fw_log("rib.py:753", _fw_err)
        return False

    def _pick(self, kind):
        """The box that takes the picks from now on ("" for none)."""
        if kind != self.picking:
            self.picking = self.guides.picking = kind
            self.guides.refresh()
            QtCore.QTimer.singleShot(0, Gui.Selection.clearSelection)
        self._show_contours()

    def _picks(self, kind):
        link = getattr(self.obj, "Contours" if kind == "contours" else "SelectedBody", None)
        return [(link[0], s) for s in _picked_subs(link)] if link and link[0] is not None else []

    def _set_picks(self, kind, picks):
        value = (picks[0][0], [s for _o, s in picks]) if picks else None
        setattr(self.obj, "Contours" if kind == "contours" else "SelectedBody", value)
        self.obj.Document.recompute()
        self._enable()
        self._show_state()
        self._show_contours()

    def _take_out(self, kind, row=None):
        """Delete on a row, or Clear Selections."""
        picks = self._picks(kind)
        self._set_picks(kind, [] if row is None else picks[:row] + picks[row + 1:])

    def addSelection(self, doc, name, sub, pnt):
        try:
            self.contours.isVisible()
        except RuntimeError:          # page gone without accept/reject
            self._stop()
            return
        if not self.picking:
            return
        try:
            d = App.getDocument(doc)
            picked = d.getObject(name) if d else None
            if picked is None or d is not self.obj.Document:
                return
            (self._contour_picked if self.picking == "contours" else self._body_picked)(picked, sub.split(".")[-1])
        except Exception as error:
            App.Console.PrintLog("FreeCAD: rib pick: %s\n" % error)

    def _contour_picked(self, sketch, sub):
        """A line of the rib sketch goes into Selected Contours, or out of it; another sketch replaces it."""
        if sketch.TypeId != SKETCH:
            return
        QtCore.QTimer.singleShot(0, Gui.Selection.clearSelection)
        old = self.obj.Sketch
        if sketch is not old:
            self.picking = self.guides.picking = ""
            self.guides.clear()
            self.obj.Contours = None
            self.obj.Sketch = sketch
            if old is not None:
                old.Visibility = True
            sketch.Visibility = False
            self._set_picks("contours", [])
            return
        if not sub.startswith("Edge"):
            return
        wires = _open_wires(sketch)
        line = contour_of(wires, sketch.Shape.getElement(sub))
        if line is None:
            return
        picks, kept = self._picks("contours"), []
        for owner, name in picks:
            try:
                if contour_of(wires, sketch.Shape.getElement(name)) != line:
                    kept.append((owner, name))
            except Exception as _fw_err:
                _fw_log("rib.py:lost contour", _fw_err)     # a line the sketch no longer has
        self._set_picks("contours", kept if len(kept) < len(picks) else picks + [(sketch, sub)])

    def _body_picked(self, picked, sub):
        """The body clicked is the one the rib joins; the box is done then."""
        if picked is self.obj.BaseFeature and sub:
            QtCore.QTimer.singleShot(0, Gui.Selection.clearSelection)
            self.picking = self.guides.picking = ""
            self._set_picks("body", [(picked, sub)])

    def _stop(self):
        self.guides.clear()
        self.regions.entry = None
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("rib.py:786", _fw_err)

    def _show_contours(self):
        """The rows of both pick boxes, and which one takes the picks."""
        sketch = self.obj.Sketch
        name = sketch.Label if sketch is not None else ""
        lines = ["%s-Contour<%d>" % (name, i + 1) for i in range(len(self._picks("contours")))]
        bodies = [self._body_name()] if self._picks("body") else []
        for box, rows, kind in ((self.contours, lines or ([name] if name else []), "contours"),
                                (self.body_list, bodies, "body")):
            if [box.item(i).text() for i in range(box.count())] != rows:
                box.clear()
                for r in rows:
                    box.addItem(r)
            pmboxes.mark(box, self.picking == kind, need=kind == "contours" and not rows)

    def _segments(self):
        """How many segments the rib line has (the longest, with several)."""
        try:
            return max(len(w.Edges) for w in contours(self.obj, _open_wires(self.obj.Sketch)))
        except Exception:
            return 0

    def _enable(self):
        on = self.draft_on.isChecked()
        self.draft.setEnabled(on)
        self.outward.setEnabled(on)
        for b in self.references.values():      # the reference location shows with the draft
            b.setVisible(on)
        self.next_ref.setVisible(on and self.dirs["Parallel"].isChecked() and len(set(self._references())) > 1)
        self.next_ref.setToolTip("Lean the draft from the next segment of the rib line" if self._segments() > 1 else
                                 "Measure the thickness at the next wall the rib meets")
        normal = self.dirs["Normal"].isChecked()      # Type is a Normal to Sketch choice (SolidWorks)
        self.type_label.setVisible(normal)
        for b in self.types.values():
            b.setVisible(normal)

    def _changed(self, *args):
        obj = self.obj
        obj.Thickness = self.thickness.value()
        obj.Flip = self.flip.isChecked()
        obj.ThicknessSide = [k for k, b in self.sides.items() if b.isChecked()][0]
        obj.ExtrusionDirection = [k for k, b in self.dirs.items() if b.isChecked()][0]
        obj.DraftOn = self.draft_on.isChecked()
        obj.DraftAngle = self.draft.value()
        obj.DraftOutward = self.outward.isChecked()
        obj.Extension = [k for k, b in self.types.items() if b.isChecked()][0]
        obj.DraftReference = [k for k, b in self.references.items() if b.isChecked()][0]
        self._enable()
        from . import configedits
        configedits.keep(obj)       # a number per configuration stays per configuration
        obj.Document.recompute()
        self._enable()          # Next Reference goes by what the rib has now
        self._show_state()

    def _show_state(self):
        bad = "Invalid" in self.obj.State
        self.error.setText(self.obj.getStatusString() if bad else "")
        self.error.setVisible(bad)
        self.guides.refresh()

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def accept(self):
        global _current
        doc = self.obj.Document
        doc.recompute()
        if "Invalid" in self.obj.State:
            self._show_state()
            return False
        sketch = self.obj.Sketch
        if sketch is not None:
            sketch.Visibility = False
        self.guides.clear()
        doc.commitTransaction()
        _current = None
        self._stop()
        Gui.ActiveDocument.resetEdit()
        Gui.Control.closeDialog()
        return True

    def reject(self):
        global _current
        _current = None
        self._stop()
        doc = self.obj.Document
        doc.abortTransaction()
        doc.recompute()
        Gui.ActiveDocument.resetEdit()
        Gui.Control.closeDialog()
        return True


def make(sketch):
    """Rib on sketch, with its PropertyManager open."""
    doc = sketch.Document
    body = None
    for parent in sketch.InList:
        if parent.TypeId == "PartDesign::Body":
            body = parent
    if body is None or body.Tip is None:
        App.Console.PrintWarning("FreeCAD: Rib needs a sketch in a body with a solid\n")
        return None
    from . import asmincontext
    doc = asmincontext.begin(doc)       # the part's own file while it is edited in an assembly
    doc.openTransaction("Rib")
    try:
        obj = body.newObject(TYPE, "Rib")
        RibFeature(obj)
        if Gui.ActiveDocument is not None:
            RibView(obj.ViewObject)
        obj.Label = naming.next_label(doc, "Rib")
        obj.Sketch = sketch
        doc.recompute()
        sketch.Visibility = False
        Gui.Selection.clearSelection()
        asmincontext.open_page(obj)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    return obj


# --------------------------------------------------------------------------- command
def run():
    """Rib from the ribbon: on a selected sketch, or ask for a plane first."""
    doc = App.ActiveDocument
    if doc is None:
        return False
    try:
        if Gui.Control.activeDialog():
            return False
        selection = Gui.Selection.getSelection()
    except Exception as _fw_err:
        _fw_log("rib.py:905", _fw_err)
        return False
    sketches = [o for o in selection if o.TypeId == SKETCH and _free_rib_line(o)]
    if sketches:
        make(sketches[-1])
        return True
    body = sketchstart._body()
    if body is None:
        return False
    Gui.Selection.clearSelection()
    _watch["before"] = {o.Name for o in body.Document.Objects if o.TypeId == SKETCH}
    _watch["sketch"] = None
    _watch["ticks"] = 0
    picker = sketchstart.PlanePicker(body, title="Rib", icon="FEATURES_RIB",
                                     message=MESSAGE, tool="Sketcher_CreateLine")
    _take_rib_sketch(picker)
    Gui.Control.showDialog(picker)
    _start_watch()
    return True


def _take_rib_sketch(picker):
    """pkg467: SolidWorks: an existing open-line sketch clicked while Rib asks for a plane is the rib's sketch:
    the Rib PM opens on it. The plane picker opened a new sketch on its plane instead."""
    own = picker.picked

    def picked():
        try:
            sel = Gui.Selection.getSelectionEx()
            if sel and not picker.done:
                entry = sel[-1]
                subs = [s for s in entry.SubElementNames if s]
                obj = entry.Object
                if obj.TypeId == SKETCH and not (subs and subs[-1].startswith("Face")) and _free_rib_line(obj):
                    if _watch.get("timer") is not None:
                        _watch["timer"].stop()
                    picker._finish(lambda: make(obj))
                    return
        except Exception as _fw_err:
            _fw_log("rib.py:take-sketch", _fw_err)
        own()
    picker.picked = picked


def _start_watch():
    if _watch["timer"] is None:
        timer = QtCore.QTimer()
        timer.setInterval(250)
        timer.timeout.connect(_tick)
        _watch["timer"] = timer
    _watch["timer"].start()


def _tick():
    """Wait for the sketch the picker opens, then for it to close."""
    doc = App.ActiveDocument
    editing = None
    try:
        edit = Gui.ActiveDocument.getInEdit() if Gui.ActiveDocument is not None else None
        if edit is not None and editobj.type_id(edit) == SKETCH:
            editing = editobj.of(edit)
    except Exception as _fw_err:
        _fw_log("rib.py:933", _fw_err)
    if _watch["sketch"] is None:
        if editing is not None and editing.Name not in _watch["before"]:
            _watch["sketch"] = (editing.Document.Name, editing.Name)
            return
        _watch["ticks"] += 1
        busy = editing is not None or bool(Gui.Control.activeDialog())
        if not busy and _watch["ticks"] > 8:
            _watch["timer"].stop()  # The picker was cancelled.
        return
    if editing is not None:
        return
    _watch["timer"].stop()
    doc_name, name = _watch["sketch"]
    _watch["sketch"] = None
    try:
        doc = App.getDocument(doc_name)
    except Exception:
        return
    sketch = doc.getObject(name) if doc is not None else None
    if sketch is None or Gui.Control.activeDialog():
        return  # Discarded, or another feature took the sketch.
    if not _open_wires(sketch):
        return  # Not a rib line; leave the sketch as it is.
    QtCore.QTimer.singleShot(0, lambda: make(sketch))


class _Command:
    def GetResources(self):
        return {"MenuText": "Rib",
                "ToolTip": "Adds a thin wall from an open sketch line to the part.",
                "Pixmap": "PartDesign_Pad"}

    def IsActive(self):
        from . import asmincontext
        doc = App.ActiveDocument
        return asmincontext.has_part(doc) or sketchstart.import_waits(doc)

    def Activated(self):
        if not sketchstart.take_imported(COMMAND):
            run()


def register():
    try:
        if COMMAND not in Gui.listCommands():
            Gui.addCommand(COMMAND, _Command())
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Rib command not added (%s)\n" % error)


def forget_sketch(name):
    """A feature took the open sketch over before it closed: no Rib follows."""
    if _watch["sketch"] and _watch["sketch"][1] == name:
        _watch["sketch"] = None
        if _watch["timer"] is not None:
            _watch["timer"].stop()
