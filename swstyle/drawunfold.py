# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: what an offset or aligned section cuts, as its view draws it.

TechDraw cuts the part along the whole cutting line and draws an edge where one leg meets the next. In a drawing the cut goes
on there as one: those edges are left out (only where the same solid is cut on both sides: where the part is thicker on one
side, its outline stays), and the hatch runs on. TechDraw hatches each leg by itself, with a break and a hairline on paper
between them, and FreeCAD 26.3 ends as soon as an aligned section is given a pattern hatch. So FreeWorks draws the hatch."""

import math

import FreeCAD as App

from . import drawcut, drawcutends

EDGES = "SWJogEdges"            # the edges of a section view that are left out
HATCH = "SWJoinedHatch"         # True: FreeWorks draws the section's own hatch
WIDTH = 0.18                    # sheet mm of a hatch line without a Line Font of its own
_KNOWN = {}                     # (document, section): (what its cut and its edges were, the edges left out)
_NEAR = 0.01                    # model mm
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


# --------------------------------------------------------------------------- the cutting line
def applies(s):
    """s is an offset or aligned section that FreeWorks made."""
    return s is not None and drawcutends._parts(s) is not None


def _up(s):
    return App.Vector(s.BaseView.Direction).normalize()


def _legs(s):
    """[(from, to, unit vector)] of the parts of the cutting line that are cut along, in turn: a step of an offset section is
    seen from its end and shows nothing."""
    look = App.Vector(s.Direction).normalize()
    pts = drawcutends.corners(drawcutends._parts(s)[1])
    out = []
    for a, b in zip(pts, pts[1:]):
        if (b - a).Length > 1e-6:
            u = (b - a).normalize()
            if s.ProjectionStrategy != "Offset" or abs(u.dot(look)) < 1 - 1e-6:
                out.append((a, b, u))
    return out


def _components(s):
    from . import drawviews as DV
    excluded = set(DV.section_scope(s)[0])
    return [c for c in DV.components(DV.source_shapes(drawcutends._parts(s)[0])) if c["name"] not in excluded]


def height_sign(base):
    """-1 when base looks along the positive X, Y or Z of the model, or nearest to that (a front, left or bottom view), else 1."""
    return 1 if max(App.Vector(base.Direction).normalize(), key=abs) > 0 else -1


def _axes(s, up):
    """(along, high): the directions in the view, without its turn, that the cutting line runs in and that up points in."""
    right, top = _frame(s)
    high = up.dot(right), up.dot(top)
    return (high[1], -high[0]), high


def _frame(s):
    look, right = App.Vector(s.Direction).normalize(), App.Vector(s.XDirection).normalize()
    return right, look.cross(right)


# --------------------------------------------------------------------------- the cut faces
def _cut(shape, legs, up, endless):
    """[[face]] that each leg cuts out of shape. endless: the first and the last leg go on (TechDraw does that in an offset
    section)."""
    import Part
    box = shape.BoundBox
    if not box.isValid():
        return [[] for _leg in legs]
    out = []
    for i, (a, b, u) in enumerate(legs):
        reach = box.DiagonalLength + (box.Center - a).Length + (box.Center - b).Length + 1.0
        a = a - u * reach if endless and i == 0 else a
        b = b + u * reach if endless and i == len(legs) - 1 else b
        ring = [a - up * reach, b - up * reach, b + up * reach, a + up * reach]
        out.append(shape.common(Part.Face(Part.makePolygon(ring + ring[:1]))).Faces)
    return out


def _flat(faces, to):
    """The faces with each point p at to(p), in the XY plane."""
    import Part
    from . import drawannot as DA, drawviews as DV
    out = []
    for f in faces:
        rings = []
        for w in f.Wires:
            ring = [App.Vector(*to(q), 0) for q in DV._open_ring(DA._wire_points(w))]
            if len(ring) > 2:
                rings.append(Part.makePolygon(ring + ring[:1]))
        if rings:
            out.append(Part.Face(rings, "Part::FaceMakerBullseye"))
    return out


def _pieces(s, legs, up):
    """[(first, last, middle height)] along each leg of an aligned section of what its view shows there: the cut and what is
    behind it, square to the leg. None when a leg meets nothing."""
    normals = [u.cross(up) for _a, _b, u in legs]
    if normals[-1].dot(App.Vector(s.SectionNormal)) < 0:
        normals = [-n for n in normals]
    shapes, out = [c["shape"] for c in _components(s)], []
    for i, (a, b, u) in enumerate(legs):
        spans, high = [], []
        for shape in shapes:
            box = shape.BoundBox
            reach = 2 * (box.DiagonalLength + (box.Center - a).Length + (box.Center - b).Length) + 1.0
            here = shape.common(_block([a, b, b - normals[i] * reach, a - normals[i] * reach], up, reach))
            for k, corner in ((i - 1, a), (i + 1, b)):
                if 0 <= k < len(legs) and (legs[k][2] if k > i else -legs[k][2]).dot(normals[i]) < -1e-9:
                    # the other leg bends to the back of this one: what is in front of it is cut away here too
                    w, n = legs[k][2], normals[k]
                    here = here.common(_block([corner - w * reach, corner + w * reach, corner + w * reach - n * reach,
                                               corner - w * reach - n * reach], up, reach))
            if here.Vertexes:
                spans.append([(q - a).dot(u) for q in _ends(here, u)])
                high += [q.dot(up) for q in _ends(here, up)]
        if not spans:
            return None
        out.append((min(q[0] for q in spans), max(q[1] for q in spans), (min(high) + max(high)) / 2.0))
    return out


def _block(ring, up, reach):
    import Part
    ring = [p - up * reach for p in ring]
    return Part.Face(Part.makePolygon(ring + ring[:1])).extrude(up * (2 * reach))


def _places(s, legs, up):
    """[function] that gives the place in the view (model mm, without its turn) of a model point on each leg; None when it
    can't be told."""
    (ax, ay), (hx, hy) = _axes(s, up)
    if s.ProjectionStrategy == "Offset":            # seen from one side, around the section's origin
        (right, top), o = _frame(s), App.Vector(s.SectionOrigin)
        return [lambda p: ((p - o).dot(right), (p - o).dot(top))] * len(legs)
    # laid out straight, each leg beside the one before, around the middle of it all; its height is the model's own, or that
    # taken from the other side for the middle of the leg (height_sign)
    pieces = _pieces(s, legs, up)
    if pieces is None:
        return None
    starts = [sum(q - p for p, q, _h in pieces[:i]) - pieces[i][0] for i in range(len(legs))]
    middle = sum(q - p for p, q, _h in pieces) / 2.0
    (right, top), last = _frame(s), legs[-1][2]
    lifts = [0.0 if height_sign(s.BaseView) * up.dot(top) > 0 else -2.0 * h for _p, _q, h in pieces]
    side = 1.0 if last.dot(right) * ax + last.dot(top) * ay > 0 else -1.0

    def place(start, a, u, lift):
        def to(p):
            x, y = side * (start + (p - a).dot(u) - middle), p.dot(up) + lift
            return x * ax + y * hx, x * ay + y * hy
        return to
    return [place(start, a, u, lift) for start, (a, _b, u), lift in zip(starts, legs, lifts)]


def _ends(face, u):
    """The first and the last point of face along u."""
    turned = face.copy()
    turned.Placement = App.Placement(App.Vector(), App.Rotation(u, App.Vector(1, 0, 0))).multiply(turned.Placement)
    box = turned.optimalBoundingBox(False)
    return u * box.XMin, u * box.XMax


def cut(s):
    """[component] that section s cuts, each with its faces as the view draws them (model mm, without the view's turn)."""
    import Part
    legs, up, comps = _legs(s), _up(s), _components(s)
    if not legs or not comps:
        return []
    cuts = [_cut(c["shape"], legs, up, s.ProjectionStrategy == "Offset") for c in comps]
    places = _places(s, legs, up)
    out = []
    for c, per_leg in zip(comps, cuts) if places else ():
        faces = [f for of_leg, to in zip(per_leg, places) for f in _flat(of_leg, to)]
        if len(faces) > 1:
            faces = Part.makeShell(faces[0].multiFuse(faces[1:]).Faces).removeSplitter().Faces
        if faces:
            out.append(dict(c, shape=Part.makeCompound(faces), faces=faces))
    return out


# --------------------------------------------------------------------------- the edges between two legs
def _through(solid, p, up):
    """[(low, high)] along up from p where the line through p is inside solid."""
    import Part
    box = solid.BoundBox
    if not box.isValid():
        return []
    reach = (box.Center - p).Length + box.DiagonalLength + 1.0
    out = []
    for a, b in sorted(sorted((q.Point - p).dot(up) for q in (e.Vertexes[0], e.Vertexes[-1]))
                       for e in solid.common(Part.makeLine(p - up * reach, p + up * reach)).Edges):
        if out and a - out[-1][1] < 1e-6:
            out[-1] = out[-1][0], b
        else:
            out.append((a, b))
    return out


def _joins(solids, legs, up):
    """[(leg after the join, [(low, high)])]: how far one solid is cut on both sides of it, along up from the leg's start."""
    out = []
    for i in range(1, len(legs)):
        (_a, end, u), (start, _b, w) = legs[i - 1], legs[i]
        out.append((i, [(max(a, c), min(b, d)) for solid in solids
                        for a, b in _through(solid, end - u * 1e-3, up) for c, d in _through(solid, start + w * 1e-3, up)
                        if min(b, d) - max(a, c) > 1e-6]))
    return out


def _straight(v, axes):
    """[(edge, (along, high, along, high))] of the ends of v's straight edges."""
    from . import drawlineformat as LF, drawmaint as M
    (ax, ay), (hx, hy) = axes
    turn, out = -M._rotation(v), []
    for i in range(LF.edge_count(v)):
        e = v.getEdgeByIndex(i)
        if e is None or e.isNull() or type(e.Curve).__name__ not in ("Line", "LineSegment"):
            continue
        ends = [M._turn(q.Point.x, q.Point.y, turn) for q in (e.Vertexes[0], e.Vertexes[-1])]
        out.append((i, tuple(n for x, y in ends for n in (x * ax + y * ay, x * hx + y * hy))))
    return out


def between_legs(s, lines=None):
    """The edges of section s to leave out."""
    legs, up, comps = _legs(s), _up(s), _components(s)
    if len(legs) < 2 or not comps:
        return set()
    places = _places(s, legs, up)
    axes = (ax, ay), (hx, hy) = _axes(s, up)
    lines = _straight(s, axes) if lines is None else lines
    out = set()
    for i, here in _joins([q for c in comps for q in c["shape"].Solids], legs, up) if places else ():
        x, y = places[i](legs[i][0])
        at, rise = x * ax + y * ay, x * hx + y * hy
        for n, (x1, y1, x2, y2) in lines:
            if abs(x1 - at) < _NEAR and abs(x2 - at) < _NEAR and any(
                    rise + a - _NEAR < min(y1, y2) and max(y1, y2) < rise + b + _NEAR for a, b in here):
                out.add(n)
    return out


def left_out(v):
    """The edges of v that are not drawn because two legs of its cutting line meet there."""
    return set(getattr(v, EDGES, ()) or ())


def follow(s):
    """The edges that are left out of s, and s drawn without them. True when that changed. A drawing made before stays as it
    was saved until its part changes (drawcutends)."""
    from . import drawlineformat as LF
    parts = drawcutends._parts(s)
    if parts is None or drawcut.DRAWN_FOR not in parts[1].PropertiesList or LF._busy(s) or not LF.edge_count(s):
        return False
    key, lines = (s.Document.Name, s.Name), _straight(s, _axes(s, _up(s)))
    now = signature(s), lines
    if key not in _KNOWN or _KNOWN[key][0] != now:
        _KNOWN[key] = now, between_legs(s, lines)
    want = sorted(_KNOWN[key][1])
    if want == sorted(left_out(s)):
        return False
    if EDGES not in s.PropertiesList:
        s.addProperty("App::PropertyIntegerList", EDGES, "FreeCAD", "edges between two legs of the cutting line, not drawn")
        s.setPropertyStatus(EDGES, ["Hidden"])
    setattr(s, EDGES, want)
    LF.draw_looks(s)
    s.requestPaint()
    return True


def signature(s):
    """What the cut of s depends on beside its scale."""
    from . import drawviews as DV
    return drawcut.signature([], drawcutends.signature(s), drawcut.print_of(drawcutends._parts(s)[1]), s.Direction, s.XDirection,
                             s.SectionOrigin, DV.section_scope(s))


def follow_all(doc):
    """The sheet's refresh."""
    for s in doc.Objects:
        if s.TypeId == "TechDraw::DrawComplexSection":
            try:
                follow(s)
            except Exception as error:
                _fw_log("drawunfold follow", error)


def forget(name):
    for key in [k for k in _KNOWN if k[0] == name]:
        del _KNOWN[key]


# --------------------------------------------------------------------------- the hatch
def take_hatch(s):
    """The pattern hatch that the new section s was given is FreeWorks' to draw. Before s is cut: see above."""
    if str(s.CutSurfaceDisplay) != "PatHatch":
        return
    s.CutSurfaceDisplay = "Hide"
    s.addProperty("App::PropertyBool", HATCH, "FreeCAD", "the hatch is drawn by FreeWorks, in one piece over all legs")
    s.setPropertyStatus(HATCH, ["Hidden"])
    setattr(s, HATCH, True)


def hatches(s):
    """FreeWorks draws the own hatch of section s."""
    return bool(getattr(s, HATCH, False))


def hatch_look(s):
    """What the hatch of s looks like."""
    return (str(s.NameGeomPattern).strip().lower(), float(s.HatchScale), float(s.HatchRotation), width(s)) if hatches(s) else ()


def width(s):
    """Sheet mm of a hatch line (Line Font > Crosshatch)."""
    return float(getattr(s.ViewObject, "WeightPattern", 0.0) or 0.0) or WIDTH


def rows(name):
    """[(angle, x, y, along, across, dashes)] of the ANSI pattern name; of ANSI31 when there is no such pattern."""
    from . import drawviews as DV
    out = {}
    for line in DV.ANSI_PAT.splitlines():
        if line.startswith("*"):
            into = out.setdefault(line[1:].split(",")[0].strip(), [])
        elif line and not line.startswith(";"):
            q = [float(x) for x in line.split(",")]
            into.append((*q[:5], q[5:]))
    return out.get(name) or out["ansi31"]


def strokes(s, polys):
    """[((x0, y0), (x1, y1))] of the hatch of s inside polys (sheet mm)."""
    from . import drawviews as DV
    name, k, turn, _width = hatch_look(s)
    out = []
    for angle, x, y, along, across, dashes in rows(name):
        c, d = math.cos(math.radians(angle)), math.sin(math.radians(angle))
        gap = across * k
        shift = (y * c - x * d) / across
        ux, uy = math.cos(math.radians(angle + turn)), math.sin(math.radians(angle + turn))
        for p, q in DV.hatch_segments(polys, angle + turn, gap, shift):
            if not dashes:
                out.append((p, q))
                continue
            line = round((p[1] * ux - p[0] * uy) / gap - shift)
            t0, t1 = sorted((p[0] * ux + p[1] * uy, q[0] * ux + q[1] * uy))
            foot = p[0] - ux * (p[0] * ux + p[1] * uy), p[1] - uy * (p[0] * ux + p[1] * uy)
            whole = sum(abs(n) for n in dashes) * k
            at = (x * c + y * d + line * along) * k
            at += math.floor((t0 - at) / whole) * whole
            while at < t1:
                for n in dashes:
                    a, b = max(at, t0), min(at + max(n * k, 0.05), t1)
                    if n >= 0 and b > a:
                        out.append(((foot[0] + ux * a, foot[1] + uy * a), (foot[0] + ux * b, foot[1] + uy * b)))
                    at += abs(n) * k
    return out
