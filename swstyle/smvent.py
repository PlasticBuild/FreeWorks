# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Vent (Sheet Metal tab, also Insert > Fastening Feature > Vent).

Cuts a vent into a flat face from one sketch: the boundary is cut through the wall, and ribs, spars and a
fill-in boundary are left standing in it, as in SolidWorks:
- Boundary: a closed sketch outline (one pick takes the whole loop).
- Geometry Properties: the face the vent goes on, Draft On/Off with the draft angle and Draft inward (the
  walls of the boundary, ribs, spars and fill-in lean by the angle: by default the solid parts get thinner
  going into the part and the opening wider; Draft inward the other way), fillet radius (rounds the vent's
  inside corners), Show preview.
- Flow Area: the boundary's area and the open part of it, live.
- Ribs: sketch lines across the vent, with depth, width and offset from the face.
- Spars: sketch curves (circles, arcs, lines), with depth, width and offset.
- Fill-In Boundary: a closed outline left solid (one pick takes the whole loop), with depth and offset.
- Favorite: named sets of the vent's values (smfavorite.py), kept between sessions and saved to files.
Depth is measured into the part from the face (or from the offset). The defaults are SolidWorks' (0.05 in
deep, ribs 0.20 in and spars 0.08 in wide).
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
from PySide import QtCore, QtGui, QtWidgets

from . import naming, outline2d, pmvalues, smfavorite
from .smbaseflange import _box, _spin
from .smedgeflange import error_label
from .smrip import _part_body
from .smunfold import _DeleteKey, _icon, _list
from .facemerge import tidy

COMMAND = "SWStyle_SMVent"
TITLE = "Vent"
GROUP = "Vent"
ICON = "SheetMetal_AddCutout"
V = App.Vector
EPS = 1e-3
MESSAGE = "Select 2D sketch segments that define boundary, ribs, spars and support boundary to insert a vent."
VERSION = 3
ROLES = ("Boundary", "Ribs", "Spars", "FillIn")
INCH = 25.4


# ================================================================ geometry
def _edges(links):
    """The sketch edges of a link list [(sketch, ("Edge1", ...))], in place."""
    out = []
    for obj, subs in links or []:
        for sub in subs:
            if sub.startswith("Edge"):
                try:
                    out.append(obj.Shape.getElement(sub))
                except Exception as _fw_err:
                    _fw_log("smvent.py:65", _fw_err)
    return out


def _flat(edges, plane_point, n):
    """The edges moved along n onto the face's plane."""
    out = []
    for e in edges:
        c = e.copy()
        c.translate(n * (plane_point - e.Vertexes[0].Point).dot(n) if e.Vertexes else V())
        out.append(c)
    return out


def _region(edges):
    """The faces of the closed outlines the edges make (holes inside them kept)."""
    if not edges:
        return None
    wires = [w for w in (Part.Wire(g) for g in Part.sortEdges(edges)) if w.isClosed()]
    if not wires:
        return None
    return Part.makeFace(wires, "Part::FaceMakerBullseye")


def _bands(edges, width, n, bound=None, reach=0.0):
    """Bands width wide centred on each edge (ribs, spars), in the plane square to n. A rib that ends on the outline
    bound (or past it) goes on by reach, so it stays joined to the wall."""
    bands = []
    for e in edges:
        w = Part.Wire([e])
        try:
            if e.Curve.TypeId == "Part::GeomLine":
                a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
                side = n.cross(b - a).normalize() * (width / 2.0)
                band = Part.Face(Part.makePolygon([a + side, b + side, b - side, a - side, a + side]))
            elif w.isClosed():
                band = Part.Face(outline2d.moved(w, width / 2.0, 0)).cut(
                    Part.Face(outline2d.moved(w, -width / 2.0, 0)))
            else:
                band = w.makeOffset2D(width / 2.0, 0, True, True, False)
        except Exception:
            band = None
        if band is not None and not band.isNull():
            bands.append(band)
        if bound is not None and not w.isClosed():
            for u, way in ((e.FirstParameter, -1), (e.LastParameter, 1)):
                end, along = e.valueAt(u), e.tangentAt(u) * way
                near = Part.Vertex(end)
                if near.distToShape(bound)[0] > 1e-3 or min(near.distToShape(x)[0] for x in bound.Wires) < 1e-3:
                    side = n.cross(along).normalize() * (width / 2.0)
                    far = end + along * reach
                    bands.append(Part.Face(Part.makePolygon([end + side, far + side, far - side, end - side,
                                                             end + side])))
    if not bands:
        return None
    out = bands[0]
    for b in bands[1:]:
        out = out.fuse(b)
    return out if bound is None else out.removeSplitter()


def _grown(wire, d, sure=True):
    """The outline moved out by d. sure False: as in vents made before, where the round sides of round ribs went the
    other way."""
    return outline2d.moved(wire, d) if sure else wire.makeOffset2D(d, 2, False, False, False)


def taper(region, n, depth, grow, sure=True):
    """The solid swept from the flat faces of region along -n by depth, its outline grown by grow at the
    bottom (shrunk when grow < 0): a drafted extrude. sure: see _grown."""
    solids = []
    for face in region.Faces:
        if abs(grow) < 1e-9:
            solids.append(face.extrude(n * -depth))
            continue
        outer = face.OuterWire

        def loft(w, d):
            w2 = _grown(w, d, sure)
            w2.translate(n * -depth)
            return Part.makeLoft([w, w2], True, True)
        s = loft(outer, grow)
        for w in face.Wires:
            if not w.isSame(outer):
                s = s.cut(loft(w, -grow))
        solids.append(s)
    out = solids[0]
    for s in solids[1:]:
        out = out.fuse(s)
    return out


def thickness_at(shape, face, n):
    """The wall's thickness under a flat face (outward normal n)."""
    p = face.distToShape(Part.Vertex(face.CenterOfMass))[1][0][0]
    ray = Part.LineSegment(p + n * EPS, p - n * shape.BoundBox.DiagonalLength).toShape()
    inside = shape.common(ray)
    return inside.Edges[0].Length if inside.Edges else None


def outward(shape, f):
    """The face's normal pointing out of the part: a vote over points spread on the face (one point off its centre
    could land on a rib or boss on the far side and flip it: a vent that added material, housing hs_check)."""
    n = f.normalAt(0, 0)
    pts = [f.distToShape(Part.Vertex(f.CenterOfMass))[1][0][0]]
    try:
        u0, u1, v0, v1 = f.ParameterRange
        for i in range(1, 5):
            for j in range(1, 5):
                u, v = u0 + (u1 - u0) * i / 5.0, v0 + (v1 - v0) * j / 5.0
                if f.isInside(f.valueAt(u, v), 1e-6, True):
                    pts.append(f.valueAt(u, v))
    except Exception as _fw_err:
        _fw_log("smvent.py:outward", _fw_err)
    out = sum(1 for p in pts if not shape.isInside(p + n * EPS, 1e-7, True))
    return n if out * 2 >= len(pts) else n * -1


def vent(shape, face, boundary, ribs=(), spars=(), fill=(), rib=(1.27, 5.08, 0.0), spar=(1.27, 2.032, 0.0),
         fill_in=(1.27, 0.0), fillet=0.0, draft=0.0, inward=False, joined=True, sure=True):
    """(the part with the vent, boundary area, open area). rib/spar: (depth, width, offset);
    fill_in: (depth, offset); draft: the walls' angle in degrees (0 = none); joined: ribs with a draft, and curved
    ones, stay joined to the wall (vents made before let them come loose); sure: see _grown."""
    lean = math.tan(math.radians(draft)) * (1.0 if inward else -1.0)   # growth of solid parts per mm down
    n = outward(shape, face)
    p0 = face.Vertexes[0].Point
    t = thickness_at(shape, face, n) or 1.0
    bound = _region(_flat(boundary, p0, n))
    if bound is None:
        raise ValueError("The vent's boundary must be a closed outline.")
    solid2d = []
    adds = []
    for edges, (depth, width, offset) in ((ribs, rib), (spars, spar)):
        band = _bands(_flat(edges, p0, n), width, n) if edges else None
        if band is not None:
            whole = _bands(_flat(edges, p0, n), width, n, bound, width + shape.BoundBox.DiagonalLength)
            band = band.common(bound)
            if band.Faces:
                solid2d.append(band)
                adds.append((whole if joined else band, depth, offset))
    if fill:
        f = _region(_flat(fill, p0, n))
        if f is None:
            raise ValueError("The fill-in boundary must be a closed outline.")
        f = f.common(bound)
        solid2d.append(f)
        adds.append((f, fill_in[0], fill_in[1]))
    hole = bound.copy()
    hole.translate(n * EPS)
    try:
        out = shape.cut(_prism(bound, n, -t - EPS, EPS, 0.0, -lean, sure) if joined
                        else taper(hole, n, t + 2 * EPS, -lean * (t + 2 * EPS), sure))
        for region, depth, offset in adds:
            if depth <= 0:
                continue
            r = region.copy()
            r.translate(n * -offset)
            bar = taper(r, n, depth, lean * depth, sure)
            if joined:      # cut to the vent's opening, which leans too
                bar = bar.common(_prism(bound, n, -(offset + depth) - EPS, -offset + EPS, 0.0, -lean, sure))
            out = out.fuse(bar)
    except Part.OCCError:
        raise ValueError("The draft angle is too big for this vent.")
    out = tidy(out)
    if fillet > 0:
        out = _round(out, bound, n, t, fillet, draft)
    opening = bound
    for x in solid2d:       # cut one by one: a fuse of overlapping flat faces is not reliable
        opening = opening.cut(x)
    return out, bound.Area, opening.Area


def _round(shape, bound, n, t, r, draft=0.0):
    """Fillet radius: the vent's inside corners (edges across the wall, inside the boundary) rounded."""
    grow = math.tan(math.radians(draft)) * t + 2 * EPS
    zone = bound.copy()
    zone.translate(n * 2 * EPS)
    zone = taper(zone, n, t + 4 * EPS, grow) if draft else zone.extrude(n * -(t + 4 * EPS))
    tilt = math.cos(math.radians(draft)) - 1e-6

    def corners(part):
        edges = []
        for e in part.Edges:
            if e.Curve.TypeId != "Part::GeomLine":
                continue
            d = e.Vertexes[-1].Point - e.Vertexes[0].Point
            if d.Length < EPS or abs(d.normalize().dot(n)) < tilt:
                continue
            if zone.isInside(e.CenterOfMass, 1e-6, True):
                edges.append(e)
        return edges

    def good(new):
        return new.isValid() and len(new.Solids) == len(shape.Solids) and \
            abs(new.Volume - shape.Volume) <= len(edges) * r * r * t
    edges = corners(shape)
    if not edges:
        return shape
    try:
        out = shape.makeFillet(r, edges)
        if good(out):
            return out
    except Exception as _fw_err:
        _fw_log("smvent.py:round", _fw_err)
    out = shape                 # all at once failed: one corner after the other
    try:
        for mid in [e.CenterOfMass for e in edges]:
            e = min(corners(out), key=lambda c: (c.CenterOfMass - mid).Length)
            out = out.makeFillet(r, [e])
    except Exception:
        out = None
    if out is None or not good(out):
        raise ValueError("The fillet radius is too big for this vent.")
    return out


def is_flat(face):
    return face.Surface.TypeId == "Part::GeomPlane"


def _ball_layer(ball, at, outside, top, bottom):
    """_layer() of a round (spherical) face: half a hollow ball. A ball's own pole, often the middle of the vent,
    cannot be thickened. outside: the part is inside the ball."""
    r1, r2 = (ball.Radius - top, ball.Radius - bottom) if outside else (ball.Radius + bottom, ball.Radius + top)
    axis = (at - ball.Center).normalize()
    side = axis.cross(V(1, 0, 0) if abs(axis.x) < 0.7 else V(0, 1, 0)).normalize()
    if r2 <= 0:
        raise ValueError("The vent cannot follow this face.")
    shell = Part.makeSphere(r1, ball.Center, side).cut(Part.makeSphere(r2, ball.Center, side))
    return shell.common(Part.makeCylinder(2 * r1, 2 * r1, ball.Center, axis))


def _layer(face, sign, top, bottom):
    """The solid between two depths under a face: from top to bottom, measured into the part (sign: +1 when the
    face's own normal points out of it)."""
    solids = []
    for f in face.Faces:
        start = f if abs(top) < 1e-9 else f.makeOffsetShape(-sign * top, 1e-4, False, False, 0, 2, False)
        for g in start.Faces:
            solids += g.makeOffsetShape(-sign * (bottom - top), 1e-4, False, False, 0, 2, True).Solids
    if not solids:
        raise ValueError("The vent cannot follow this face.")
    for s in solids:
        if s.Volume < 0:
            s.reverse()
    out = solids[0]
    for s in solids[1:]:
        out = out.fuse(s)
    return out


def _prism(region, n, low, high, neutral, lean, sure=True):
    """The flat region (it lies at height 0 along n) swept from height low to high along n. With a draft its outline
    is the drawn one at height neutral, and grows by lean per mm below that."""
    def at(face, z):
        grow = lean * (neutral - z)
        outer = face.OuterWire
        wires = []
        for w in face.Wires:
            d = grow if w.isSame(outer) else -grow
            c = _grown(w, d, sure) if abs(d) > 1e-9 else w.copy()
            c.translate(n * z)
            wires.append(c)
        return wires, [w.isSame(outer) for w in face.Wires]
    solids = []
    for face in region.Faces:
        if abs(lean) < 1e-12:
            f = face.copy()
            f.translate(n * high)
            solids.append(f.extrude(n * (low - high)))
            continue
        (a, is_outer), (b, _x) = at(face, high), at(face, low)
        lofts = [Part.makeLoft([x, y], True, True) for x, y in zip(a, b)]
        for x in lofts:
            if x.Volume < 0:
                x.reverse()
        s = next(x for x, o in zip(lofts, is_outer) if o)
        for x, o in zip(lofts, is_outer):
            if not o:
                s = s.cut(x)
        solids.append(s)
    out = solids[0]
    for s in solids[1:]:
        out = out.fuse(s)
    return out


def _facing(shape, n, sign):
    """The faces of shape that look along n (sign: +1 when their own normals point out of the part)."""
    out = []
    for f in shape.Faces:
        p = f.distToShape(Part.Vertex(f.CenterOfMass))[1][0][0]
        if (f.normalAt(*f.Surface.parameter(p)) * sign).dot(n) > 0:
            out.append(f)
    return out


def _near_side(shape, face, n, sign):
    """The solids of shape on the side of the face that looks along n (a tube's far wall is left alone)."""
    keep = []
    for s in shape.Solids:
        p = face.distToShape(Part.Vertex(s.CenterOfMass))[1][0][0]
        if (face.normalAt(*face.Surface.parameter(p)) * sign).dot(n) > 0:
            keep.append(s)
    if not keep:
        raise ValueError("The vent's sketch does not lie over this face.")
    return keep


def curved_vent(shape, face, at, along, boundary, ribs=(), spars=(), fill=(), rib=(1.27, 5.08, 0.0),
                spar=(1.27, 2.032, 0.0), fill_in=(1.27, 0.0), fillet=0.0, draft=0.0, inward=False, neutral=None,
                sure=True):
    """vent() on a face that is not flat: the outlines go through the wall along the sketch's normal (along), and the
    ribs, spars and fill-in follow the face. at: a point of the face; neutral: a point of the neutral plane, where a
    drafted vent has its drawn size (the sketch's plane without one). sure: see _grown."""
    lean = math.tan(math.radians(draft)) * (1.0 if inward else -1.0)
    normal = face.normalAt(*face.Surface.parameter(at))
    sign = 1 if not shape.isInside(at + normal * EPS, 1e-7, True) else -1
    out_n = normal * sign
    ray = Part.LineSegment(at + out_n * EPS, at - out_n * shape.BoundBox.DiagonalLength).toShape()
    inside = shape.common(ray)
    t = inside.Edges[0].Length if inside.Edges else 1.0
    n = along if along.dot(out_n) > 0 else along * -1
    if n.dot(out_n) < 0.05:
        raise ValueError("The vent's sketch looks along this face: use a sketch that faces it.")
    base = boundary[0].Vertexes[0].Point
    zero = (neutral - base).dot(n) if neutral is not None else 0.0
    ball = face.Surface if face.Surface.TypeId == "Part::GeomSphere" else None

    def layer(top, bottom):
        if ball is not None:
            return _ball_layer(ball, at, (at - ball.Center).dot(out_n) > 0, top, bottom)
        return _layer(zone, sign, top, bottom)

    def moved(edges):
        return _flat(edges, base, n)

    bound = _region(moved(boundary))
    if bound is None:
        raise ValueError("The vent's boundary must be a closed outline.")
    size = shape.BoundBox.DiagonalLength + abs((shape.BoundBox.Center - base).dot(n)) + 1.0
    patch = face.common(_prism(bound, n, -size, size, 0.0, 0.0))        # the part of the face under the outline
    patches = _facing(patch, n, sign)
    if not patches:
        raise ValueError("The vent's sketch does not lie over this face.")
    patch = Part.Compound(patches)
    area = patch.Area
    for e in bound.Edges:
        for p in e.discretize(9):
            if Part.makeLine(p - n * size, p + n * size).distToShape(patch)[0] > 1e-3:
                raise ValueError("The vent's outline must lie on one face.")
    regions = []
    for edges, (depth, width, offset) in ((ribs, rib), (spars, spar)):
        band = _bands(moved(edges), width, n) if edges else None
        if band is not None:
            whole = _bands(moved(edges), width, n, bound, width + shape.BoundBox.DiagonalLength)
            band = band.common(bound)
            if band.Faces:
                regions.append((band, whole, depth, offset))
    if fill:
        f = _region(moved(fill))
        if f is None:
            raise ValueError("The fill-in boundary must be a closed outline.")
        f = f.common(bound)
        regions.append((f, f, fill_in[0], fill_in[1]))
    deepest = max([0.0] + [max(o + d - t, -o) for _r, _w, d, o in regions])     # how far a rib stands out of the wall
    turn = App.Placement(V(), App.Rotation(n, V(0, 0, 1)))
    try:
        # only the part of the face around the vent: a whole tube or dome cannot be thickened
        flattest = min(abs(f.normalAt(*f.Surface.parameter(v.Point)).dot(n)) for f in patches for v in f.Vertexes)
        around = (t + deepest) * math.sqrt(1.0 / max(flattest, 0.05) ** 2 - 1.0) + 1.0
        big = [Part.Face(_grown(f.OuterWire, around, sure)) for f in bound.Faces]
        zone = Part.Compound(_facing(face.common(_prism(Part.Compound(big), n, -size, size, 0.0, 0.0)), n, sign))
        wall = layer(-10 * EPS, t + 10 * EPS)
        low, high = -size, size
        if draft:       # the drafted outlines only as far as the wall and its ribs go
            reach = Part.Compound(_near_side(wall.common(_prism(bound, n, low, high, 0.0, 0.0)), face, n, sign))
            reach.Placement = turn * reach.Placement
            z = reach.BoundBox
            spare = deepest + 2 * abs(lean) * z.ZLength + 0.1
            low, high = (v - turn.multVec(base).z for v in (z.ZMin - spare, z.ZMax + spare))
        hole = wall.common(_prism(bound, n, low, high, zero, -lean, sure))
        out = shape.cut(_near_side(hole, face, n, sign))
        for _r, whole, depth, offset in regions:
            if depth > 0:
                bar = layer(offset, offset + depth).common(_prism(whole, n, low, high, zero, lean, sure))
                bar = bar.common(_prism(bound, n, low, high, zero, -lean, sure))
                out = out.fuse(_near_side(bar, face, n, sign))
    except (Part.OCCError, RuntimeError):
        raise ValueError("The vent cannot follow this face with these depths, offsets and draft.")
    out = tidy(out)
    if fillet > 0:
        up = bound.copy()
        up.translate(n * high)
        out = _round(out, up, n, high - low, fillet, draft)
    opening = patch
    for region, _w, _d, _o in regions:
        opening = opening.cut(_prism(region, n, -size, size, 0.0, 0.0))
    return out, area, opening.Area


def face_at(shape, p, normal=None):
    """The number of the face at point p: a flat one square to normal, else a curved one with that normal there."""
    vp = Part.Vertex(p)
    best = None
    for i, f in enumerate(shape.Faces):
        flat = is_flat(f)
        if flat and normal is not None and abs(abs(f.normalAt(0, 0).dot(normal)) - 1) > 1e-7:
            continue
        d = f.distToShape(vp)[0]
        if d >= 1e-4:
            continue
        if not flat and normal is not None and abs(abs(f.normalAt(*f.Surface.parameter(p)).dot(normal)) - 1) > 1e-3:
            continue
        if best is None or (not flat, d) < best[0]:
            best = ((not flat, d), i)
    return best[1] if best else None


# ================================================================ feature
_LAST = None        # the open Vent PropertyManager


class SWVent:
    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyLinkSubList", "Boundary", GROUP, "Boundary: a closed sketch outline")
        add("App::PropertyLinkSubList", "Ribs", GROUP, "Ribs: sketch lines")
        add("App::PropertyLinkSubList", "Spars", GROUP, "Spars: sketch curves")
        add("App::PropertyLinkSubList", "FillIn", GROUP, "Fill-in boundary: a closed sketch outline")
        add("App::PropertyString", "Face", GROUP, "The face the vent goes on")
        add("App::PropertyVector", "FacePoint", GROUP, "A point on the face")
        add("App::PropertyVector", "FaceNormal", GROUP, "The face's normal")
        _draft_props(obj)
        obj.Version = VERSION
        add("App::PropertyLength", "FilletRadius", GROUP, "Rounds the vent's inside corners")
        for role in ("Rib", "Spar", "Fill"):
            add("App::PropertyLength", role + "Depth", GROUP, role + " depth into the part")
            add("App::PropertyDistance", role + "Offset", GROUP, role + " offset from the face")
        add("App::PropertyLength", "RibWidth", GROUP, "Rib width")
        add("App::PropertyLength", "SparWidth", GROUP, "Spar width")
        add("App::PropertyFloat", "FlowArea", GROUP, "Area inside the boundary (mm^2)")
        add("App::PropertyFloat", "OpenArea", GROUP, "Open part of the area (%)")
        for name in ("FlowArea", "OpenArea"):
            obj.setEditorMode(name, 1)
        from .smbaseflange import inch_part
        inch = inch_part(obj.Document)                  # round inch sizes in an inch part, round mm otherwise
        obj.RibDepth = obj.SparDepth = obj.FillDepth = 0.05 * INCH if inch else 1.25
        obj.RibWidth = 0.20 * INCH if inch else 5.0
        obj.SparWidth = 0.08 * INCH if inch else 2.0
        obj.Proxy = self

    def execute(self, obj):
        _draft_props(obj)
        base = obj.BaseFeature
        if base is None:
            raise ValueError("Vent: needs a part")
        from . import simplefeature        # take: a part begun on the Front Plane has a Placement, the step gets it too
        shape = base.Shape.copy()
        boundary = _edges(obj.Boundary)
        if not boundary or not obj.Face:
            simplefeature.take(obj, shape)
            return
        _follow(obj)
        i = face_at(shape, obj.FacePoint, obj.FaceNormal)
        if i is None:
            raise ValueError("Vent: the face is gone; edit the feature and pick it again")
        face = shape.Faces[i]
        lines = (boundary, _edges(obj.Ribs), _edges(obj.Spars), _edges(obj.FillIn),
                 (float(obj.RibDepth), float(obj.RibWidth), float(obj.RibOffset)),
                 (float(obj.SparDepth), float(obj.SparWidth), float(obj.SparOffset)),
                 (float(obj.FillDepth), float(obj.FillOffset)), float(obj.FilletRadius))
        if is_flat(face):
            out, area, open_area = vent(shape, face, *lines, float(obj.DraftAngle) if obj.DraftOn else 0.0,
                                        bool(obj.DraftInward), obj.Version >= 2, obj.Version >= 3)
        else:
            along = obj.Boundary[0][0].Placement.Rotation.multVec(V(0, 0, 1))
            out, area, open_area = curved_vent(shape, face, obj.FacePoint, along, *lines,
                                               float(obj.DraftAngle) if obj.DraftOn else 0.0, bool(obj.DraftInward),
                                               neutral_point(obj, along), obj.Version >= 3)
        obj.FlowArea = area
        obj.OpenArea = 100.0 * open_area / area if area > 0 else 0.0
        simplefeature.take(obj, out)

    def onDocumentRestored(self, obj):
        from . import pointrefs
        pointrefs.restored(obj, _follow)

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _follow(obj):
    """The picked face follows an edit before the vent."""
    from . import pointrefs
    pointrefs.follow(obj, obj.BaseFeature, "FacePoint", "face", "FaceNormal", "Face")


def _draft_props(obj):
    """Draft On/Off, angle and inward (older vents had the angle and inward read-only)."""
    if "DraftOn" not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", "DraftOn", GROUP, "Draft On/Off")
        if "DraftAngle" not in obj.PropertiesList:
            obj.addProperty("App::PropertyAngle", "DraftAngle", GROUP, "Draft angle")
            obj.DraftAngle = 1.0
        if "DraftInward" not in obj.PropertiesList:
            obj.addProperty("App::PropertyBool", "DraftInward", GROUP, "Draft inward")
        for name in ("DraftAngle", "DraftInward"):
            obj.setEditorMode(name, 0)
    if "NeutralPlane" not in obj.PropertiesList:
        obj.addProperty("App::PropertyLinkSub", "NeutralPlane", GROUP,
                        "Where a drafted vent on a curved face has its drawn size (empty: the sketch's plane)")
    if "Version" not in obj.PropertiesList:
        obj.addProperty("App::PropertyInteger", "Version", GROUP,
                        "How the ribs are made (2: joined to the wall; 3: round ribs lean right)")
        obj.setEditorMode("Version", 2)


def neutral_point(obj, along):
    """A point of the neutral plane (None: the sketch's plane)."""
    link = obj.NeutralPlane
    if not link or link[0] is None:
        return None
    from . import smedgegeom
    faces = smedgegeom.reference(obj, link).Faces
    if not faces or not is_flat(faces[0]):
        raise ValueError("The neutral plane must be a flat face or a plane.")
    if abs(abs(faces[0].normalAt(0, 0).dot(along)) - 1) > 1e-6:
        raise ValueError("The neutral plane must be parallel to the vent's sketch.")
    return faces[0].Surface.Position


# the values a Vent favorite keeps
FAVORITE = ("DraftOn", "DraftAngle", "DraftInward", "FilletRadius", "RibDepth", "RibWidth", "RibOffset",
            "SparDepth", "SparWidth", "SparOffset", "FillDepth", "FillOffset")


def is_vent(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == "SWVent"


def _sketches(obj):
    out = []
    for role in ROLES:
        for o, _subs in getattr(obj, role) or []:
            if o not in out:
                out.append(o)
    return out


class ViewProviderVent:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        return _icon(ICON)

    def claimChildren(self):
        return _sketches(self.Object)

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        obj = vobj.Object
        obj.Document.openTransaction("Edit " + obj.Label)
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

    def dumps(self):
        return None

    def loads(self, state):
        return None


def make(body):
    doc = body.Document
    base = body.Tip
    obj = doc.addObject("PartDesign::FeaturePython", "Vent")
    SWVent(obj)
    if App.GuiUp:
        ViewProviderVent(obj.ViewObject)
    body.addObject(obj)
    obj.Label = naming.next_label(doc, "Vent")
    if base is not None:
        try:
            base.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("smvent.py:379", _fw_err)
    return obj


# ================================================================ PropertyManager
def _loop(sketch, sub):
    """The edges of the closed loop of sketch that edge sub is on (just sub when it is on none)."""
    edge = sketch.Shape.getElement(sub)
    for w in sketch.Shape.Wires:
        if w.isClosed() and any(e.isSame(edge) for e in w.Edges):
            return ["Edge%d" % (k + 1) for k, e in enumerate(sketch.Shape.Edges) if any(e.isSame(x) for x in w.Edges)]
    return [sub]


class Panel:
    """The Vent PropertyManager."""

    def __init__(self, obj, new):
        global _LAST
        _LAST = self
        self.obj = obj
        self.new = new
        self.pick_error = ""
        boundary = _box("Boundary")
        f = boundary.layout()
        self.error = error_label()
        f.addRow(self.error)
        self.boundary = _list("SWSMVentBoundary", "#d6ecff", "Boundary: a closed sketch outline", rows=2)
        f.addRow(self.boundary)

        geo = _box("Geometry Properties")
        f = geo.layout()
        self.face = _list("SWSMVentFace", "#d6ecff", "The face the vent goes on")
        f.addRow(self.face)
        _draft_props(obj)
        self.draft_on = QtWidgets.QToolButton()
        self.draft_on.setObjectName("SWSMVentDraftOn")
        self.draft_on.setCheckable(True)
        self.draft_on.setChecked(bool(obj.DraftOn))
        self.draft_on.setIcon(QtGui.QIcon(":/icons/PartDesign_Draft.svg"))
        self.draft_on.setToolTip("Draft On/Off")
        self.draft = _spin("SWSMVentDraft", float(obj.DraftAngle), 0.0, 45.0, suffix=" deg", step=1.0)
        self.draft.setToolTip("Draft angle")
        row = QtWidgets.QHBoxLayout()
        row.addWidget(self.draft_on)
        row.addWidget(self.draft, 1)
        f.addRow(row)
        self.inward = QtWidgets.QCheckBox("Draft inward")
        self.inward.setObjectName("SWSMVentDraftInward")
        self.inward.setChecked(bool(obj.DraftInward))
        self.inward.setToolTip("Leans the walls the other way: solid parts get wider going into the part")
        f.addRow(self.inward)
        self.neutral = _list("SWSMVentNeutral", "#e6d6ff",
                             "Neutral plane: where the drafted vent has its drawn size (the sketch's plane when empty)")
        f.addRow(self.neutral)
        self.fillet = _spin("SWSMVentFillet", float(obj.FilletRadius), 0.0, 1000.0, step=0.1)
        self.fillet.setToolTip("Fillet radius")
        f.addRow("Fillet radius:", self.fillet)
        self.preview = QtWidgets.QCheckBox("Show preview")
        self.preview.setObjectName("SWSMVentPreview")
        self.preview.setChecked(True)
        f.addRow(self.preview)

        flow = _box("Flow Area")
        f = flow.layout()
        self.area = QtWidgets.QLabel()
        self.area.setObjectName("SWSMVentArea")
        self.open_area = QtWidgets.QLabel()
        self.open_area.setObjectName("SWSMVentOpen")
        f.addRow(self.area)
        f.addRow(self.open_area)

        self.spins, self.backs = {}, {}
        boxes = []
        for role, title, tip, has_width in (("Ribs", "Ribs", "Ribs: sketch lines", True),
                                            ("Spars", "Spars", "Spars: sketch curves", True),
                                            ("FillIn", "Fill-In Boundary", "Fill-in boundary: a closed outline", False)):
            b = _box(title)
            f = b.layout()
            lst = _list("SWSMVent" + role, "#ffd6ec", tip, rows=2)
            f.addRow(lst)
            key = {"Ribs": "Rib", "Spars": "Spar", "FillIn": "Fill"}[role]
            depth = _spin("SWSMVent%sDepth" % key, float(getattr(obj, key + "Depth")), 0.0, 1000.0, step=0.1)
            depth.setToolTip("Depth")
            f.addRow("Depth:", depth)
            if has_width:
                width = _spin("SWSMVent%sWidth" % key, float(getattr(obj, key + "Width")), 0.0, 1000.0, step=0.1)
                width.setToolTip("Width")
                f.addRow("Width:", width)
                self.spins[key + "Width"] = width
            offset = _spin("SWSMVent%sOffset" % key, abs(float(getattr(obj, key + "Offset"))), 0.0, 1000.0, step=0.1)
            offset.setToolTip("Offset from the face")
            back = QtWidgets.QToolButton()
            back.setObjectName("SWSMVent%sOffsetReverse" % key)
            back.setCheckable(True)
            back.setChecked(float(getattr(obj, key + "Offset")) < 0)
            back.setToolTip("Reverse Direction")
            back.setIcon(pmvalues.reverse_icon())
            row = QtWidgets.QHBoxLayout()
            row.addWidget(back)
            row.addWidget(offset, 1)
            f.addRow("Offset:", row)
            self.backs[key + "Offset"] = back
            self.spins[key + "Depth"] = depth
            self.spins[key + "Offset"] = offset
            setattr(self, role.lower(), lst)
            boxes.append(b)
        self.spars_box = boxes[1]

        fav = _box("Favorite")
        f = fav.layout()
        self.favorites = smfavorite.FavoriteRows(f, "Vent", "SWSMVent", self._values, self._load_values)
        self.favorite = self.favorites.combo

        boundary.setProperty("swstyle_pm_title", TITLE)
        boundary.setProperty("swstyle_pm_icon", ICON)
        self.form = [boundary, geo, flow] + boxes + [fav]
        self.lists = {"Boundary": self.boundary, "Ribs": self.ribs, "Spars": self.spars, "FillIn": self.fillin}
        self.active = self.boundary
        self._mark()
        self.keys = _DeleteKey(self)
        for w in list(self.lists.values()) + [self.face, self.neutral]:
            w.installEventFilter(self.keys)
        for s in list(self.spins.values()) + [self.fillet, self.draft]:
            s.valueChanged.connect(self._changed)
        for b in [self.draft_on, self.inward] + list(self.backs.values()):
            b.toggled.connect(self._changed)
        self.preview.toggled.connect(self._show_preview)
        self._show_draft()
        self._fill()
        self._report()
        Gui.Selection.clearSelection()
        Gui.Selection.addObserver(self)

    # ---------------------------------------------------------------- lists
    def set_active(self, w):
        if w in self.lists.values() or w in (self.face, self.neutral):
            self.active = w
            self._mark()

    def _mark(self):
        """One pink box, the one the next pick goes into (SolidWorks)."""
        from . import pmboxes
        for b in (self.boundary, self.face, self.neutral):
            pmboxes.mark(b, b is self.active)

    def _role(self, w):
        return next((r for r, lst in self.lists.items() if lst is w), None)

    def _fill(self):
        for role, lst in self.lists.items():
            lst.clear()
            for o, subs in getattr(self.obj, role) or []:
                for s in subs:
                    lst.addItem("%s@%s" % (s, o.Label))
        self.face.clear()
        if self.obj.Face:
            self.face.addItem(self.obj.Face)
        self.neutral.clear()
        link = self.obj.NeutralPlane
        if link and link[0] is not None:
            sub = next((x for x in link[1] or [] if x), "")
            self.neutral.addItem("%s@%s" % (sub, link[0].Label) if sub else link[0].Label)
        self.area.setText("Area = %.2f square mm" % self.obj.FlowArea)
        self.open_area.setText("Open area = %.2f %%" % self.obj.OpenArea)

    def remove_current(self, w):
        if w is self.face:
            self.obj.Face = ""
        elif w is self.neutral:
            self.obj.NeutralPlane = None
        else:
            role = self._role(w)
            if role is None or w.currentRow() < 0:
                return
            flat = [(o, s) for o, subs in getattr(self.obj, role) or [] for s in subs]
            del flat[w.currentRow()]
            self._set(role, flat)
        self._apply()

    def _set(self, role, flat):
        links = []
        for o, s in flat:
            if links and links[-1][0] is o:
                links[-1] = (o, links[-1][1] + (s,))
            else:
                links.append((o, (s,)))
        setattr(self.obj, role, links)

    # ---------------------------------------------------------------- picks
    def addSelection(self, doc, name, sub, point):
        at = App.Vector(*point) if point else None
        QtCore.QTimer.singleShot(0, lambda: self._picked(doc, name, sub, at))

    def _picked(self, doc_name, name, sub, at):
        from . import smedgegeom
        at = smedgegeom.click(doc_name, name, sub, at)
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("smvent.py:556", _fw_err)
        picked = App.getDocument(doc_name).getObject(name)
        if picked is None:
            return
        self.pick_error = ""
        if picked.TypeId == "Sketcher::SketchObject" and sub.startswith("Edge"):
            if self.active in (self.face, self.neutral):
                self.set_active(self.boundary)
            role = self._role(self.active)
            subs = _loop(picked, sub) if role in ("Boundary", "FillIn") else [sub]
            flat = [(o, s) for o, ss in getattr(self.obj, role) or [] for s in ss]
            if any(o is picked and s == sub for o, s in flat):
                flat = [(o, s) for o, s in flat if not (o is picked and s in subs)]
            else:
                flat += [(picked, s) for s in subs if not any(o is picked and x == s for o, x in flat)]
            self._set(role, flat)
            if role == "Boundary" and not self.obj.Face:
                self._auto_face(picked)
                self.set_active(self.ribs)
            try:
                picked.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("smvent.py:578", _fw_err)
        elif self.active is self.neutral:
            self._set_neutral(picked, sub)
        elif sub.startswith("Face"):
            face = picked.Shape.getElement(sub)
            if at is None or face.distToShape(Part.Vertex(at))[0] > 1e-4:
                at = face.distToShape(Part.Vertex(face.CenterOfMass))[1][0][0]
            self._set_face(at, face.normalAt(*face.Surface.parameter(at)))
        self._apply()

    def _set_neutral(self, picked, sub):
        base = self.obj.BaseFeature
        if picked is self.obj and sub.startswith("Face"):       # the same face on the part before the vent
            f = picked.Shape.getElement(sub)
            i = face_at(base.Shape, f.Vertexes[0].Point, f.normalAt(0, 0)) if is_flat(f) else None
            picked, sub = (base, "Face%d" % (i + 1)) if i is not None else (None, "")
        flat = picked is not None and (is_flat(picked.Shape.getElement(sub)) if sub.startswith("Face")
                                       else picked.isDerivedFrom("App::Plane")
                                       or picked.isDerivedFrom("PartDesign::Plane"))
        if not flat or picked in self.obj.InListRecursive:
            self.pick_error = "Select a flat face or a plane for the neutral plane."
            return
        self.obj.NeutralPlane = (picked, [sub if sub.startswith("Face") else ""])

    def _set_face(self, at, normal):
        base = self.obj.BaseFeature.Shape
        i = face_at(base, at, normal)
        if i is None:
            self.pick_error = "Select a face of the part."
            return
        self.obj.Face = "Face%d" % (i + 1)
        self.obj.FacePoint = at
        self.obj.FaceNormal = base.Faces[i].normalAt(*base.Faces[i].Surface.parameter(at))

    def _auto_face(self, sketch):
        """The face under the sketch: the part's flat face the boundary lies on, or the nearest one parallel."""
        base = self.obj.BaseFeature.Shape
        edges = _edges(self.obj.Boundary)
        if not edges:
            return
        pl = sketch.Placement           # in the body's own coordinates, as the shapes here
        n = pl.Rotation.multVec(V(0, 0, 1))
        c = edges[0].CenterOfMass
        best = None
        for i, f in enumerate(base.Faces):
            if f.Surface.TypeId != "Part::GeomPlane" or abs(abs(f.normalAt(0, 0).dot(n)) - 1) > 1e-7:
                continue
            p = c + n * (f.Vertexes[0].Point - c).dot(n)
            if not f.isInside(p, 1e-6, True):
                continue
            d = abs((f.Vertexes[0].Point - c).dot(n))
            if best is None or d < best[0]:
                best = (d, i, p)
        if best is not None:
            self._set_face(best[2], base.Faces[best[1]].normalAt(0, 0))
            return
        size = base.BoundBox.DiagonalLength + (base.BoundBox.Center - c).Length     # else the curved face it is over
        ray = Part.LineSegment(c - n * size, c + n * size).toShape()
        for i, f in enumerate(base.Faces):
            hits = [] if is_flat(f) else f.section(ray).Vertexes
            for v in hits:
                d = (v.Point - c).Length
                if best is None or d < best[0]:
                    best = (d, i, v.Point)
        if best is not None:
            f = base.Faces[best[1]]
            self._set_face(best[2], f.normalAt(*f.Surface.parameter(best[2])))

    # ---------------------------------------------------------------- result
    def _changed(self, *_a):
        for name, spin in self.spins.items():
            back = self.backs.get(name)
            setattr(self.obj, name, -spin.value() if back is not None and back.isChecked() else spin.value())
        self.obj.FilletRadius = self.fillet.value()
        self.obj.DraftOn = self.draft_on.isChecked()
        self.obj.DraftAngle = self.draft.value()
        self.obj.DraftInward = self.inward.isChecked()
        self.obj.Version = VERSION          # a vent made before is made as now with the first change
        self._show_draft()
        self._apply()

    def _show_draft(self):
        """The draft rows while the draft is on, the neutral plane on a curved face, the spars once there is a rib."""
        from . import filletpm, smlive
        base = self.obj.BaseFeature
        i = face_at(base.Shape, self.obj.FacePoint, self.obj.FaceNormal) if self.obj.Face and base is not None else None
        on = self.draft_on.isChecked()
        smlive.row(self.draft, on)
        smlive.row(self.inward, on)
        smlive.row(self.neutral, on and i is not None and not is_flat(base.Shape.Faces[i]))
        filletpm.box_visible(self.spars_box, bool(self.obj.Ribs or self.obj.Spars))

    def _values(self):
        """The values a favorite keeps."""
        return {name: (bool(getattr(self.obj, name)) if isinstance(getattr(self.obj, name), bool)
                       else float(getattr(self.obj, name))) for name in FAVORITE}

    def _load_values(self, values):
        boxes = dict(self.spins, FilletRadius=self.fillet, DraftAngle=self.draft)
        backs = list(self.backs.values())
        for w in list(boxes.values()) + [self.draft_on, self.inward] + backs:
            w.blockSignals(True)
        for name, v in values.items():
            if name in boxes:
                boxes[name].setValue(abs(float(v)))
            if name in self.backs:
                self.backs[name].setChecked(float(v) < 0)
        self.draft_on.setChecked(bool(values.get("DraftOn", self.draft_on.isChecked())))
        self.inward.setChecked(bool(values.get("DraftInward", self.inward.isChecked())))
        for w in list(boxes.values()) + [self.draft_on, self.inward] + backs:
            w.blockSignals(False)
        self._changed()

    def _apply(self):
        doc = self.obj.Document
        if doc.Recomputing:
            QtCore.QTimer.singleShot(50, self._apply)
            return
        self.obj.touch()
        doc.recompute()
        self._fill()
        self._show_draft()
        self._report()

    def _show_preview(self, on):
        try:
            self.obj.ViewObject.Visibility = on
            self.obj.BaseFeature.ViewObject.Visibility = not on
        except Exception as _fw_err:
            _fw_log("smvent.py:669", _fw_err)

    def _report(self):
        if "Invalid" in self.obj.State:
            text = self.obj.getStatusString()
        elif self.pick_error:
            text = self.pick_error
        elif not self.obj.Boundary:
            text = MESSAGE
        elif not self.obj.Face:
            text = "Select the face the vent goes on."
        else:
            text = ""
        self.error.setText(text)
        self.error.setVisible(bool(text))
        return not text

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("smvent.py:693", _fw_err)
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("smvent.py:699", _fw_err)

    def accept(self):
        self.pick_error = ""
        if not self._report():
            return False
        self._show_preview(True)
        for sk in _sketches(self.obj):
            try:
                sk.ViewObject.Visibility = False
            except Exception as _fw_err:
                _fw_log("smvent.py:710", _fw_err)
        self.obj.Document.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        base = self.obj.BaseFeature if self.new else None
        doc.abortTransaction()
        doc.recompute()
        if base is not None:
            try:
                base.ViewObject.Visibility = True
            except Exception as _fw_err:
                _fw_log("smvent.py:724", _fw_err)
        self._close()
        return True


# ================================================================ command
def start():
    body = _part_body()
    if body is None:
        return
    doc = body.Document
    sketches = [o.Object for o in Gui.Selection.getSelectionEx() if o.Object.TypeId == "Sketcher::SketchObject"]
    doc.openTransaction(TITLE)
    try:
        obj = make(body)
        doc.recompute()
        panel = Panel(obj, True)
        Gui.Control.showDialog(panel)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    for sk in sketches:
        try:
            sk.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("smvent.py:745", _fw_err)


class Command:
    def GetResources(self):
        return {"Pixmap": _icon(ICON), "MenuText": TITLE,
                "ToolTip": "Cuts a vent from a sketch of a boundary, ribs, spars and a fill-in boundary."}

    def IsActive(self):
        return _part_body() is not None

    def Activated(self):
        start()


def register():
    if COMMAND not in Gui.listCommands():
        Gui.addCommand(COMMAND, Command())
