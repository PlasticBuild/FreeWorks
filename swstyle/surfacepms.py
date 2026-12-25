# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' surface features, each with its PropertyManager: Extruded Surface (Surface-Extrude),
Revolved Surface (Surface-Revolve), Swept Surface (Surface-Sweep), Lofted Surface (Surface-Loft),
Knit Surface (Surface-Knit), Offset Surface (Surface-Offset) and Ruled Surface.

FreeCAD's Part Extrude / Revolve / Sweep / Loft / Shape builder / 3D Offset panels list objects with Add
buttons; these PMs work as SolidWorks': the tool opens with its first box active, picks go straight in
(a second click takes one out, Delete removes the highlighted row), clicking another box makes it the
active one, and picks made before the tool go in too. The surface shows as it will be made while the PM
is open. Each feature rebuilds from its links (Part::FeaturePython); double-click edits it in the same PM.
"""
from . import editobj, loftends, offsetjoin, ownframe, surfends
from .facemerge import tidy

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
import Part

try:
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
    from . import pmboxes
except ImportError:     # FreeCAD without its interface
    Gui = QtCore = QtWidgets = None

V = App.Vector
GROUP = "Surface"
BIG = 1e4

EXTRUDE_ENDS = ("Blind", "Up To Vertex", "Up To Surface", "Offset From Surface", "Up To Body", "Mid Plane")
EXTRUDE_ENDS2 = EXTRUDE_ENDS[:-1]
EXTRUDE_FROM = ("Sketch Plane", "Surface/Face/Plane", "Vertex", "Offset")
REVOLVE_ENDS = ("Blind", "Up To Vertex", "Up To Surface", "Offset From Surface", "Mid-Plane")
REVOLVE_ENDS2 = REVOLVE_ENDS[:-1]
SWEEP_PROFILES = ("Sketch Profile", "Circular Profile")
SWEEP_ORIENTATIONS = ("Follow Path", "Keep Normal Constant")
SWEEP_TWISTS = ("None", "Specify Twist Value", "Specify Direction Vector", "Tangent to Adjacent Faces", "Natural",
                "Follow Path and 1st Guide Curve", "Follow 1st and 2nd Guide Curves")
TWIST_UNITS = ("Degrees", "Radians", "Turns")
SWEEP_TANGENCY = ("None", "Path Tangent")
SWEEP_DIRECTIONS = ("Direction 1", "Bidirectional", "Direction 2")
GUIDE_INFLUENCE = ("To Next Guide", "To Next Sharp", "To Next Edge", "Global")
LOFT_CONSTRAINTS = ("Default", "None", "Direction Vector", "Normal To Profile", "Tangency To Face",
                    "Curvature To Face")
RULED_TYPES = ("Tangent to Surface", "Normal to Surface", "Tapered to Vector", "Perpendicular to Vector", "Sweep")
RULED_VECTOR = RULED_TYPES[2:]
PLANES = ("App::Plane", "PartDesign::Plane")
SHARP_DRAFT = "FwSharpDraft"        # hidden, on an Extruded Surface: its drafted walls meet in sharp corners
CAP_EACH = "FwCapEach"             # Cap end closes one end only; False on a surface made before
ENDS_ON_FACE = "FwEndsOnFace"       # hidden, on a Revolved Surface: Up To Surface and Offset From Surface end on the surface itself


# --------------------------------------------------------------------------- geometry from links
def items(links):
    """[(obj, sub)] of a LinkSubList, a whole object as sub ""."""
    out = []
    for obj, subs in links or []:
        subs = subs if isinstance(subs, (list, tuple)) else [subs]
        for sub in subs or [""]:
            out.append((obj, sub))
    return out


def _kind(sub):
    return sub.split(".")[-1].lstrip("?").rstrip("0123456789")


def _is_sketch(obj):
    return obj.isDerivedFrom("Sketcher::SketchObject")


def _whole(obj):
    """A picked object's shape in the coordinates of the surface being worked out (ownframe). The solid Loft and
    Sweep hand over some shapes of their own (loftsweep._Held), which are in those coordinates already."""
    return ownframe.shape(obj) if isinstance(obj, App.DocumentObject) else obj.Shape


def _shape(obj, sub):
    return _whole(obj).getElement(sub) if sub else _whole(obj)


def _wires_of(shape):
    if shape.Wires:
        wires = list(shape.Wires)
        used = set(e.hashCode() for w in wires for e in w.Edges)
        loose = [e for e in shape.Edges if e.hashCode() not in used]
    else:
        wires, loose = [], list(shape.Edges)
    return wires + [Part.Wire(es) for es in Part.sortEdges(loose)] if loose else wires


def wires(links):
    """The wires the picks make: a sketch or body gives its wires, a face its outer wire, loose edges are
    chained into wires."""
    out, edges = [], []
    for obj, sub in items(links):
        shape = _shape(obj, sub)
        if not sub:
            out.extend(_wires_of(shape))
        elif _kind(sub) == "Face":
            out.append(shape.OuterWire)
        elif _kind(sub) == "Edge":
            edges.append(shape)
    if edges:
        out.extend(Part.Wire(es) for es in Part.sortEdges(edges))
    return out


def _unbent(edge):
    """A spline edge that runs dead straight from end to end, as a line; any other edge as it is."""
    curve = edge.Curve
    if not isinstance(curve, (Part.BSplineCurve, Part.BezierCurve)) or len(edge.Vertexes) != 2:
        return edge
    a, b = edge.firstVertex(True).Point, edge.lastVertex(True).Point
    along = b - a
    if along.Length < 1e-6:
        return edge
    along.normalize()
    was = None
    for pole in curve.getPoles() if edge.Orientation == "Forward" else reversed(curve.getPoles()):
        at = along.dot(pole - a)
        if (pole - a - along * at).Length > 1e-7 or (was is not None and at < was - 1e-7):
            return edge
        was = at
    return Part.makeLine(a, b)


def path_wires(links):
    """wires() for a Sweep's path. FreeCAD's pipe turns over itself along a spline without any bend in it (a face
    curve of a flat face, a straight edge of an imported part), so such a spline goes in as a line."""
    out = []
    for wire in wires(links):
        edges = wire.OrderedEdges
        lines = [_unbent(e) for e in edges]
        out.append(Part.Wire(lines) if any(n is not e for n, e in zip(lines, edges)) else wire)
    return out


GROUP_MESSAGE = "Select a continuous group of entities."


def groups(links, sizes=None):
    """The picks of links as profiles: [[(obj, sub)], ...]. sizes (a loft's ProfileGroups) joins runs of picks
    into one SelectionManager group; without them (or when they don't add up) each pick is its own profile."""
    flat = items(links)
    sizes = [int(n) for n in (sizes or [])]
    if not sizes or sum(sizes) != len(flat) or min(sizes) < 1:
        return [[e] for e in flat]
    out, k = [], 0
    for n in sizes:
        out.append(flat[k:k + n])
        k += n
    return out


def group_wire(group):
    """One wire through a SelectionManager group of edges (any order, either way round), and whether it
    closes; ValueError("Select a continuous group of entities.") when they don't make one chain."""
    try:
        edges = [_shape(obj, sub) for obj, sub in group]
        edges = [e.Edges[0] for e in edges if e.Edges]
        if len(edges) != len(group) or len(Part.sortEdges(edges)) != 1:
            raise ValueError(GROUP_MESSAGE)
        wire = Part.Wire(Part.__sortEdges__(edges))
    except Exception:
        raise ValueError(GROUP_MESSAGE)
    return wire, wire.isClosed()


def profiles(links, sizes=None):
    """One profile per pick, in order (Loft): a sketch's wire, a face's outer wire, an edge, a vertex; a
    SelectionManager group (sizes) is one wire through its edges."""
    out = []
    for group in groups(links, sizes):
        if len(group) > 1:
            out.append(group_wire(group)[0])
            continue
        obj, sub = group[0]
        shape = _shape(obj, sub)
        if not sub:
            w = _wires_of(shape)
            if w:
                out.append(w[0])
        elif _kind(sub) == "Face":
            out.append(shape.OuterWire)
        elif _kind(sub) == "Edge":
            out.append(Part.Wire(shape))
        elif _kind(sub) == "Vertex":
            out.append(shape)
    return out


def is_loft(obj):
    return isinstance(getattr(obj, "Proxy", None), SurfaceLoft)


def profile_picks(obj):
    """[[(an object, its element), ...] for each profile] of a loft, solid or surface."""
    if is_loft(obj):
        return groups(obj.Profiles, getattr(obj, "ProfileGroups", None))
    from . import loftsweep
    return [[pick] for pick in items(loftsweep._links(obj, "Profiles"))]


def loft_profiles(obj):
    """The profiles of a loft, solid or surface."""
    rows = profile_picks(obj)
    return profiles([(source, [sub]) for row in rows for source, sub in row], [len(row) for row in rows])


def start_at(wire, point, tol=1e-6):
    """The closed wire rebuilt to start at its vertex nearest point (a Loft connector): the loft joins
    the profiles' start vertices, so this sets which corners line up."""
    if wire is None or isinstance(wire, Part.Vertex) or not getattr(wire, "isClosed", lambda: False)():
        return wire
    try:
        edges = list(wire.OrderedEdges)
        verts = list(wire.OrderedVertexes)
        if len(verts) < 2 or len(edges) != len(verts):
            return wire
        k = min(range(len(verts)), key=lambda i: (verts[i].Point - point).Length)
        if k == 0:
            return wire
        new = Part.Wire(edges[k:] + edges[:k])
        if (new.OrderedVertexes[0].Point - verts[k].Point).Length > max(tol, 1e-4):
            return wire
        return new
    except Exception:
        return wire


def connect(ps, links):
    """SolidWorks' Loft connectors: each picked vertex says where its profile starts (the vertices
    picked on all the profiles are joined by one loft edge). A pick goes to the nearest profile."""
    points = []
    for obj, sub in items(links):
        try:
            v = _shape(obj, sub)
            if isinstance(v, Part.Vertex):
                points.append(v.Point)
        except Exception:
            continue
    if not points:
        return ps
    out = list(ps)
    taken = set()
    for pt in points:
        best = None
        for i, w in enumerate(out):
            if i in taken or isinstance(w, Part.Vertex):
                continue
            try:
                d = w.distToShape(Part.Vertex(pt))[0]
            except Exception:
                continue
            if best is None or d < best[0]:
                best = (d, i)
        if best is not None and best[0] < 1e-3:
            out[best[1]] = start_at(out[best[1]], pt)
            taken.add(best[1])
    return out


def _edge_points(wire, k, m):
    """m points along edge k of the wire, in the wire's own direction."""
    e = wire.OrderedEdges[k]
    start = wire.OrderedVertexes[k].Point
    pts = e.discretize(Number=m)
    if (pts[0] - start).Length > (pts[-1] - start).Length:
        pts.reverse()
    return pts


CONNECTOR_CHAINS = "FwLoftConnectorChains"


def connector_chains_on():
    """More than one connector per profile (SolidWorks' Add Connector). On unless the FreeWorks parameter
    FwLoftConnectorChains is off."""
    try:
        from . import paths
        return paths.params().GetBool(CONNECTOR_CHAINS, True)
    except Exception:
        return True


def connector_chains(ps, links, tol=1e-3, least=2):
    """The picked connector points as chains, [[point on profile 0, on profile 1, ...], ...]: each
    point goes to the profile it lies on, and the k-th point picked on every profile makes chain k.
    None unless every profile has the same number of them, two or more (one each is the start
    alignment connect() does; least=1: that one too)."""
    points = []
    for obj, sub in items(links):
        try:
            v = _shape(obj, sub)
            if isinstance(v, Part.Vertex):
                points.append(v.Point)
        except Exception:
            continue
    ws = list(ps)
    if len(ws) < 2 or any(isinstance(w, Part.Vertex) or not w.isClosed() for w in ws):
        return None
    per = [[] for _ in ws]
    for pt in points:
        d, i = min((w.distToShape(Part.Vertex(pt))[0], i) for i, w in enumerate(ws))
        if d > tol:
            return None
        per[i].append(V(pt))
    counts = set(len(x) for x in per)
    if len(counts) != 1 or counts.pop() < least:
        return None
    return [[per[i][k] for i in range(len(ws))] for k in range(len(per[0]))]


class _Loop:
    """A closed wire as a polyline measured by length, through its corners exactly (where along it a
    point is, the point a length along it, where its corners are), walked either way round."""

    def __init__(self, wire, per=200):
        pts = []
        corners = []
        edges = list(wire.OrderedEdges)
        verts = list(wire.OrderedVertexes)
        for k, e in enumerate(edges):
            start = verts[k].Point if k < len(verts) else None
            seg = [V(p) for p in e.discretize(Number=max(2, per))]
            if start is not None and (seg[0] - start).Length > (seg[-1] - start).Length:
                seg.reverse()
            if pts and (pts[-1] - seg[0]).Length < 1e-9:
                seg = seg[1:]
                corners.append(len(pts) - 1)      # the corner is the point already there
            else:
                corners.append(len(pts))
            pts += seg
        if (pts[0] - pts[-1]).Length > 1e-9:
            pts.append(V(pts[0]))
        self.pts = pts
        self.acc = [0.0]
        for p, q in zip(pts, pts[1:]):
            self.acc.append(self.acc[-1] + (q - p).Length)
        self.length = self.acc[-1]
        self._corners = [self.acc[i] for i in corners]
        self.flip = False

    def corners(self):
        """Arc-length positions of the wire's corners, as walked."""
        return [((self.length - c) % self.length) if self.flip else c for c in self._corners]

    def where(self, p):
        best = None
        for i, (a, b) in enumerate(zip(self.pts, self.pts[1:])):
            ab = b - a
            t = 0.0 if ab.Length < 1e-15 else max(0.0, min(1.0, (p - a).dot(ab) / ab.dot(ab)))
            d = (a + ab * t - p).Length
            if best is None or d < best[0]:
                best = (d, self.acc[i] + t * ab.Length)
        s = best[1]
        return (self.length - s) % self.length if self.flip else s

    def at(self, s):
        s %= self.length
        if self.flip:
            s = (self.length - s) % self.length
        import bisect
        i = min(max(bisect.bisect_right(self.acc, s) - 1, 0), len(self.pts) - 2)
        span = self.acc[i + 1] - self.acc[i]
        t = 0.0 if span < 1e-15 else (s - self.acc[i]) / span
        return self.pts[i] + (self.pts[i + 1] - self.pts[i]) * t

    def normal(self):
        n = V()
        for a, b in zip(self.pts, self.pts[1:]):
            n += a.cross(b)
        return n


def chain_loft(sections, chains, closed=False, m=12):
    """SolidWorks' loft with more than one connector: each profile is cut at its connector points,
    piece k of every profile (from chain k to chain k + 1, the same way round) lofts into strip k, so
    profiles with different numbers of edges match where the connectors say. A strip is cut again
    wherever any profile has a corner inside it (at the same fraction on the others), so every
    profile edge stays exact. A shell, or None when the connectors do not fit; ValueError when they
    cross (not in the same order round every profile)."""
    if not chains or len(chains[0]) != len(sections):
        return None
    loops = [_Loop(w) for w in sections]
    n0 = loops[0].normal()
    for lp in loops[1:]:
        if lp.normal().dot(n0) < 0:
            lp.flip = True
    # picked in any order: taken in their order round the first profile
    first = loops[0].where(chains[0][0])
    chains = sorted(chains, key=lambda chain: (loops[0].where(chain[0]) - first) % loops[0].length)
    starts = []
    for i, lp in enumerate(loops):
        s = [lp.where(chain[i]) for chain in chains]
        rel = [(x - s[0]) % lp.length for x in s]
        if sorted(range(len(rel)), key=lambda k: rel[k]) != list(range(len(rel))):
            raise ValueError("The connectors cross: put them in the same order round every profile.")
        starts.append(s)
    rows = list(range(len(loops))) + ([0] if closed else [])
    faces = []
    for k in range(len(chains)):
        spans = []
        for i, lp in enumerate(loops):
            a = starts[i][k]
            b = starts[i][(k + 1) % len(chains)]
            spans.append((a, (b - a) % lp.length or lp.length))
        cuts = {0.0, 1.0}
        for i, lp in enumerate(loops):
            a, span = spans[i]
            for c in lp.corners():
                t = ((c - a) % lp.length) / span
                if 1e-6 < t < 1 - 1e-6:
                    cuts.add(round(t, 9))
        cuts = sorted(cuts)
        for t0, t1 in zip(cuts, cuts[1:]):
            grid = []
            for i in rows:
                a, span = spans[i]
                grid.append([loops[i].at(a + span * (t0 + (t1 - t0) * j / (m - 1))) for j in range(m)])
            surf = Part.BSplineSurface()
            surf.interpolate(grid)
            faces.append(surf.toShape())
    try:
        from . import sewtol
        shell = sewtol.sewn(faces, 1e-3)
        return shell.Shells[0] if shell.Shells else shell
    except Exception as _fw_err:
        _fw_log("surfacepms.py:chain_loft", _fw_err)
        return Part.makeShell(faces)


def connected_loft(sections, closed=False, m=24):
    """A loft that keeps each profile's start where it is (FreeCAD's makeLoft turns the profiles to the
    least twist, which would undo connectors): edge k of every profile lofts into strip k, a surface
    through the edges' points in order, and the strips are sewn together. None when the profiles do not
    have the same number of edges."""
    ws = [w for w in sections if not isinstance(w, Part.Vertex)]
    if len(ws) != len(sections) or len(ws) < 2:
        return None
    counts = set(len(w.OrderedEdges) for w in ws)
    if len(counts) != 1 or any(len(w.OrderedVertexes) != len(w.OrderedEdges) for w in ws):
        return None
    n = counts.pop()
    rows = ws + ([ws[0]] if closed else [])
    faces = []
    for k in range(n):
        grid = [_edge_points(w, k, m) for w in rows]
        surf = Part.BSplineSurface()
        surf.interpolate(grid)
        faces.append(surf.toShape())
    shell = Part.makeShell(faces)
    try:
        from . import sewtol
        shell = sewtol.sewn(faces, 1e-3)
        shell = shell.Shells[0] if shell.Shells else shell
    except Exception as _fw_err:
        _fw_log("surfacepms.py:250", _fw_err)
    return shell


def _bent(points):
    """An edge through the points: a line when they are in one line, else a curve through them."""
    a, b = points[0], points[-1]
    span = b - a
    if span.Length > 1e-9:
        u = V(span)
        u.normalize()
        if all(((p - a) - u * (p - a).dot(u)).Length < 1e-7 for p in points):
            return Part.LineSegment(a, b).toShape()
    curve = Part.BSplineCurve()
    curve.interpolate(points)
    return curve.toShape()


def centerline_loft(ps, path, n=12, m=24, hold=None, guides=None, influence="Global", started=False, steady=False):
    """SolidWorks' Loft with a centerline (PATCH-MERGE Features thread, pkg 371): between the
    profiles the loft's sections stand square to the centerline, each one the profiles' shape
    blended along the way, so the loft bends with the line. The profiles keep their own places.
    hold (loftends.Hold): the Start/End constraints; guides: curves the sections cross on the way;
    started: connectors say where each profile starts.
    None when this cannot be done (open or unlike profiles): the caller falls back."""
    ws = [w for w in ps if not isinstance(w, Part.Vertex)]
    if len(ws) != len(ps) or len(ws) < 2 or not all(w.isClosed() for w in ws):
        return None
    counts = set(len(w.OrderedEdges) for w in ws)
    if len(counts) != 1 or any(len(w.OrderedVertexes) != len(w.OrderedEdges) for w in ws):
        return None
    pts = path.discretize(Number=400)
    if len(pts) < 3:
        return None
    lengths = [0.0]
    for i in range(1, len(pts)):
        lengths.append(lengths[-1] + (pts[i] - pts[i - 1]).Length)
    total = lengths[-1]
    if total < 1e-9:
        return None

    def at(s):
        """(point, tangent) at the length s along the centerline."""
        s = max(0.0, min(total, s))
        j = max(1, min(len(pts) - 1, next((i for i, x in enumerate(lengths) if x >= s), len(pts) - 1)))
        f = (s - lengths[j - 1]) / max(1e-12, lengths[j] - lengths[j - 1])
        p = pts[j - 1] + (pts[j] - pts[j - 1]) * f
        t = pts[min(len(pts) - 1, j + 1)] - pts[max(0, j - 2)]
        t.normalize()
        return p, t

    def nearest(c):
        k = min(range(len(pts)), key=lambda i: (pts[i] - c).Length)
        return lengths[k]

    if nearest(Part.Face(ws[0]).CenterOfMass) > nearest(Part.Face(ws[-1]).CenterOfMass):
        if hold is None and not guides:
            return None                 # the caller's plain pipe along the line does it, exactly
        pts.reverse()                   # drawn from the last profile to the first
        lengths = [total - x for x in reversed(lengths)]
    spots = []
    for w in ws:
        face = Part.Face(w)
        s = nearest(face.CenterOfMass)
        p, t = at(s)
        nrm = V(face.normalAt(0, 0))
        spots.append((s, p, nrm if nrm.dot(t) >= 0 else -nrm))
    if any(b[0] <= a[0] + 1e-6 for a, b in zip(spots, spots[1:])):
        return None

    def bend(a, b, turn, steps=48):
        """frame(f): (point, turn) of the section a part f of the way between two profiles. turn: the first
        one's; the sections go along the centerline without turning about it."""
        from . import leastturn
        (s0, _p0, na), (s1, _p1, nb) = a, b

        def place(f):
            p, t = at(s0 + (s1 - s0) * f)
            # square to the centerline away from the profiles, turning from each profile's own plane
            # near it (a section tipped right beside a profile would bulge the loft past it)
            g = math.sin(math.pi * f)
            way = (na * (1 - f) + nb * f) * (1 - g) + t * g
            if way.Length < 1e-9:
                way = V(t)
            way.normalize()
            return p, way
        table = [(na, turn)]
        for i in range(1, steps + 1):
            way = place(float(i) / steps)[1]
            table.append((way, leastturn.onto(table[-1][0], way) * table[-1][1]))

        def frame(f):
            p, way = place(f)
            before, turned = table[max(0, min(steps, int(f * steps + 1e-9)))]
            return p, leastturn.onto(before, way) * turned
        return frame

    frames, places, turn = [], [], App.Rotation(V(0, 0, 1), spots[0][2])
    for k, (w, (s, p, nrm)) in enumerate(zip(ws, spots)):
        if k:
            frames.append(bend(spots[k - 1], spots[k], turn))
            turn = frames[-1](1.0)[1]
            ws[k] = w = loftends.matched(w, ws[k - 1], App.Placement(_centre(w), turn),
                                         App.Placement(_centre(ws[k - 1]), places[-1][2]), started)
        back = turn.inverted()
        local = [[back.multVec(q - p) for q in _edge_points(w, j, m)] for j in range(len(w.OrderedEdges))]
        places.append((s, local, turn, p))
    pull = _CenterlineGuides(ws, places, guides, influence, steady) if guides else None
    each = max(2, int(n) // (len(ws) - 1))
    rows = [ws[0]]
    for k in range(len(ws) - 1):
        (s0, la, _turn, _p), (s1, lb, _turn, _p), frame = places[k], places[k + 1], frames[k]
        sizes = [len(ea) for ea in la]
        first, last = [q for ea in la for q in ea], [q for eb in lb for q in eb]
        if pull is not None:            # where the guides cross goes along with the profile's points
            first, last = first + pull.hits[k], last + pull.hits[k + 1]
        columns = hold.bent_run(first, last, frame, s1 - s0, k == 0, k == len(ws) - 2) if hold else None
        for f in hold.steps(each, k == 0, k == len(ws) - 2) if hold else [i / each for i in range(1, each)]:
            p, turn = frame(f)
            row = columns.at(f) if columns else [a * (1 - f) + b * f for a, b in zip(first, last)]
            if pull is not None:
                row = pull.moved(row, p, turn, hold, f, k == 0, k == len(ws) - 2)
            row = [p + turn.multVec(q) for q in row]
            start, parts = 0, []
            for size in sizes:
                parts.append(row[start:start + size])
                start += size
            rows.append(parts)
        rows.append(ws[k + 1])
    sections = []
    for row in rows:
        if isinstance(row, Part.Wire):
            sections.append(row)
            continue
        try:
            sections.append(Part.Wire([_bent(points) for points in row]))
        except Exception:
            return None
    return Part.makeLoft(sections, False, False, False)


class _CenterlineGuides:
    """Guide curves of a loft that also has a centerline: each section, square to the centerline, is moved
    in its own plane so that it crosses the guides, as in a loft with guide curves only."""

    def __init__(self, ws, places, guides, influence, steady=False):
        """steady: as in _guided_loft; lofts along an open centerline made before that keep their shape."""
        self.guides, self.near, self.hits, self.weights = guides, [None] * len(guides), [], None
        self.steady, self.pulls = steady, None
        self.close_by = None
        for w, (_s, _local, turn, c) in zip(ws, places):
            back, row = turn.inverted(), []
            for g in guides:
                gap, pairs, _info = g.distToShape(w)
                if gap > 1e-3:
                    raise ValueError("Each guide curve must cross every profile.")
                row.append(back.multVec(pairs[0][1] - c))
            self.hits.append(row)
        flat = [q for part in places[0][1] for q in part]
        marks = [min(range(len(flat)), key=lambda i: (flat[i] - h).Length) for h in self.hits[0]]
        self.close_by = loftends.Hold.near(len(flat), marks, True)
        turn, c = places[0][2:]
        world = [c + turn.multVec(q) for q in flat]
        if steady and len(guides) > 1 and (influence != "Global" or len(guides) > 2):
            if len(set(marks)) < len(marks):
                raise ValueError("Two of the guide curves meet or cross each other: pick other guides.")
            self.pulls = _pulls(world, marks, ws[0], influence, True)
        elif influence != "Global":
            self.weights = _weights(len(flat), marks, _stops(ws[0], world, marks, influence), True)

    def moved(self, row, p, turn, hold=None, f=0.5, starts=False, ends=False):
        """The section's points (in its frame), then where the guides cross it, moved onto the guides."""
        row, crossings = row[:-len(self.guides)], row[-len(self.guides):]
        square, back, there = turn.multVec(V(0, 0, 1)), turn.inverted(), []
        for j, (g, q) in enumerate(zip(self.guides, crossings)):
            start = self.near[j] if self.near[j] is not None else p + turn.multVec(q)
            self.near[j] = _guide_point(g, p, square, start)
            w = back.multVec(self.near[j] - p)
            there.append(V(w.x, w.y, 0))
        if self.pulls is not None:
            offs = [w - V(q.x, q.y, 0) for w, q in zip(there, crossings)]
            rows = [hold.eased(self.close_by, own, f, starts, ends) for own in self.pulls] if hold else self.pulls
            return [q + sum((off * own[k] for off, own in zip(offs, rows)), V()) for k, q in enumerate(row)]
        mat = _plane_map([V(q.x, q.y, 0) for q in crossings], there, True, self.steady)
        if mat is None:
            return row
        out = [mat.multVec(V(q.x, q.y, 0)) + V(0, 0, q.z) for q in row]
        weights = hold.eased(self.close_by, self.weights, f, starts, ends) if hold else self.weights
        if weights is not None:
            out = [q + (o - q) * w for q, o, w in zip(row, out, weights)]
        return out


def in_one_plane(ws):
    """Whether one plane holds all these wires (lines that lie in one line have no plane of their own)."""
    if Part.Compound(ws).findPlane() is not None:
        return True
    a, *rest = [q for w in ws for q in w.discretize(8)]
    far = max(rest, key=lambda q: (q - a).Length) - a
    return all((q - a).cross(far).Length <= 1e-7 * far.Length for q in rest)


def normal_of(links, ws):
    """The profile's plane normal: a sketch's own, else the plane the wires lie in."""
    for obj, sub in items(links):
        if _is_sketch(obj):
            return ownframe.placement(obj).Rotation.multVec(V(0, 0, 1))
    plane = Part.Compound(ws).findPlane() if ws else None
    if plane is None:
        return None
    return V(plane.Axis)


def _face_of(obj, sub):
    """The face a pick stands for: a picked face, or a datum or origin plane as a big flat face."""
    if obj.TypeId in PLANES and not sub:
        pl = ownframe.placement(obj)
        return Part.Plane(pl.Base, pl.Rotation.multVec(V(0, 0, 1))).toShape(-BIG, BIG, -BIG, BIG)
    shape = _shape(obj, sub)
    if not shape.Faces:
        raise ValueError("Pick a face or plane.")
    return shape.Faces[0]


def line_of(links):
    """(point, direction) of a picked straight edge, a face's normal at its centre, or None."""
    for obj, sub in items(links):
        if not sub and obj.TypeId == "App::Line":       # an origin axis
            pl = ownframe.placement(obj)
            return pl.Base, pl.Rotation.multVec(V(1, 0, 0))
        shape = _shape(obj, sub)
        if isinstance(shape, Part.Edge) or (shape.Edges and not shape.Faces and len(shape.Edges) == 1):
            e = shape if isinstance(shape, Part.Edge) else shape.Edges[0]
            if isinstance(e.Curve, (Part.Line, Part.LineSegment)) or e.Curve.TypeId == "Part::GeomLine":
                if not e.Vertexes:              # a reference axis has no ends
                    return V(e.Curve.Location), V(e.Curve.Direction).normalize()
                a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
                return a, (b - a).normalize()
        if shape.Faces:
            f = shape.Faces[0]
            u0, u1, v0, v1 = f.ParameterRange
            return f.CenterOfMass, f.normalAt((u0 + u1) / 2, (v0 + v1) / 2)
    return None


def _centre(shape):
    """The centre of a profile's edges, by length (a compound of wires has no CenterOfMass)."""
    es = shape.Edges
    total = sum(e.Length for e in es)
    if total < 1e-12:
        return shape.BoundBox.Center
    c = V()
    for e in es:
        c += e.CenterOfMass * (e.Length / total)
    return c


def _sew(faces, tol=1e-6):
    comp = Part.Compound(faces)
    try:
        from . import sewtol
        comp = sewtol.sewn(faces, tol)
    except Exception:
        return comp
    shells = comp.Shells
    return shells[0] if len(shells) == 1 and len(shells[0].Faces) == len(comp.Faces) else comp


def _free_edges(shape):
    """The open edges of shape. A seam (a cylinder's join) is in one face only, yet it is not open:
    the shell's own free-edge check leaves it out (Cap end on a round profile found no closed end).
    Faces that the sewing could not join (a gap wider than its precision, the gaps Knit lists) are not one
    shell: each shell, and each face on its own, gives its open edges."""
    try:
        if shape.ShapeType == "Shell":
            return list(shape.getFreeEdges().Edges)
        out, done = [], set()
        for sh in shape.Shells:
            out.extend(sh.getFreeEdges().Edges)
            done.update(f.hashCode() for f in sh.Faces)
        for f in shape.Faces:
            if f.hashCode() not in done:
                out.extend(Part.Shell([f]).getFreeEdges().Edges)
        return out
    except Exception:
        return [e for e in shape.Edges if len(shape.ancestorsOfType(e, Part.Face)) == 1]


def _beyond(profile, face, d, offset, translate):
    """How far the profile goes past the plane that an extrusion along d ends on: face's, moved back by offset (along d
    with translate). Not above 0 when all of it lies before the plane."""
    n = V(face.Surface.Axis).normalize()
    n = n if n.dot(d) > 0 else -n
    turned = profile.copy()
    turned.Placement = App.Placement(V(), App.Rotation(n, V(0, 0, 1))).multiply(turned.Placement)
    return turned.optimalBoundingBox(False).ZMax - face.Surface.Position.dot(n) + offset * (n.dot(d) if translate else 1)


def _touching(shape, ref, tol=1e-4):
    """The faces of shape that touch ref (the profile): what is left on the profile's side after a cut."""
    keep, todo = [], [f for f in shape.Faces]
    near = [f for f in todo if f.distToShape(ref)[0] < tol]
    keep.extend(near)
    rest = [f for f in todo if f not in near]
    grown = True
    while grown and rest:           # and the faces joined to those
        grown = False
        for f in list(rest):
            if any(f.distToShape(k)[0] < tol for k in keep):
                keep.append(f)
                rest.remove(f)
                grown = True
    return keep


def _runs_past(faces, ws, d, length, part=0.9):
    """Whether an extrusion made longer than needed was not stopped everywhere."""
    base = max(v.Point.dot(d) for w in ws for v in w.Vertexes)
    return any(v.Point.dot(d) > base + part * length for f in faces for v in f.Vertexes)


def _caps(shell, axis):
    """Flat faces closing each open end of shell (Cap end): free edges grouped by their height on axis."""
    groups = {}
    for es in Part.sortEdges(_free_edges(shell)):
        w = Part.Wire(es)
        if not w.isClosed():
            continue
        key = round(w.CenterOfMass.dot(axis), 3)
        groups.setdefault(key, []).append(w)
    out = []
    for ws in groups.values():
        try:
            out.extend(Part.makeFace(ws, "Part::FaceMakerBullseye").Faces)
        except Exception as _fw_err:
            _fw_log("surfacepms.py:368", _fw_err)
    return out


# --------------------------------------------------------------------------- features
# A surface feature sits beside the Body, its picks inside it: global links, so FreeCAD does not warn
# "Link(s) to object(s) ... go out of the allowed scope" on every recompute
GLOBAL = {"App::PropertyLinkSubList": "App::PropertyLinkSubListGlobal"}


def _prop(obj, kind, name, doc, default=None):
    kind = GLOBAL.get(kind, kind)
    if name not in obj.PropertiesList:
        obj.addProperty(kind, name, GROUP, doc)
        if default is not None:
            setattr(obj, name, default)
    elif kind != obj.getTypeIdOfProperty(name) and obj.getTypeIdOfProperty(name) in GLOBAL:
        # a file from before: the same picks, now in a global link
        value = getattr(obj, name)
        obj.removeProperty(name)
        obj.addProperty(kind, name, GROUP, doc)
        setattr(obj, name, value)


def _enum(obj, name, values, doc, default=None):
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyEnumeration", name, GROUP, doc)
        setattr(obj, name, list(values))
        setattr(obj, name, default or values[0])
    elif list(obj.getEnumerationsOfProperty(name)) != list(values):     # a file from before SolidWorks' full list
        now = getattr(obj, name)
        setattr(obj, name, list(values))
        setattr(obj, name, now if now in values else default or values[0])


class _Feature:
    NAME = ""

    def __init__(self, obj):
        obj.Proxy = self
        self.setup(obj)

    def onDocumentRestored(self, obj):
        self.setup(obj)

    def mustExecute(self, obj):
        return ownframe.left_behind(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class SurfaceExtrude(_Feature):
    NAME = "Surface-Extrude"
    FRAME_FROM = ("Profile",)

    def setup(self, obj):
        _prop(obj, "App::PropertyLinkSubList", "Profile", "Sketch, edges or faces extruded (Selected Contours)")
        _enum(obj, "From", EXTRUDE_FROM, "Where the extrusion starts")
        _prop(obj, "App::PropertyLinkSubList", "FromEntity", "The face, plane or vertex the extrusion starts from")
        _prop(obj, "App::PropertyDistance", "FromOffset", "Start offset from the sketch plane", 0.0)
        _prop(obj, "App::PropertyBool", "FromReverse", "Reverse the start offset", False)
        _prop(obj, "App::PropertyLinkSubList", "Direction", "Edge or face giving the direction (else normal to the sketch)")
        _prop(obj, "App::PropertyBool", "Reverse", "Reverse Direction 1", False)
        _enum(obj, "Condition", EXTRUDE_ENDS, "End Condition of Direction 1")
        _prop(obj, "App::PropertyLength", "Depth", "Depth of Direction 1", 10.0)
        _prop(obj, "App::PropertyLinkSubList", "UpTo", "Vertex, face or body Direction 1 goes up to")
        _prop(obj, "App::PropertyLength", "Offset", "Offset Distance from the surface (Direction 1)", 0.0)
        _prop(obj, "App::PropertyBool", "ReverseOffset", "Reverse offset: past the surface (Direction 1)", False)
        _prop(obj, "App::PropertyBool", "TranslateSurface", "Translate surface: the end is the surface moved along the direction (Direction 1)", False)
        _prop(obj, "App::PropertyBool", "Draft", "Draft On/Off (Direction 1)", False)
        _prop(obj, "App::PropertyAngle", "DraftAngle", "Draft angle", 1.0)
        _prop(obj, "App::PropertyBool", "DraftOutward", "Draft outward", False)
        _prop(obj, "App::PropertyBool", "Direction2", "Direction 2 on", False)
        _enum(obj, "Condition2", EXTRUDE_ENDS2, "End Condition of Direction 2")
        _prop(obj, "App::PropertyLength", "Depth2", "Depth of Direction 2", 10.0)
        _prop(obj, "App::PropertyLinkSubList", "UpTo2", "Vertex, face or body Direction 2 goes up to")
        _prop(obj, "App::PropertyLength", "Offset2", "Offset Distance from the surface (Direction 2)", 0.0)
        _prop(obj, "App::PropertyBool", "ReverseOffset2", "Reverse offset: past the surface (Direction 2)", False)
        _prop(obj, "App::PropertyBool", "TranslateSurface2", "Translate surface: the end is the surface moved along the direction (Direction 2)", False)
        _prop(obj, "App::PropertyBool", "Draft2", "Draft On/Off (Direction 2)", False)
        _prop(obj, "App::PropertyAngle", "DraftAngle2", "Draft angle (Direction 2)", 1.0)
        _prop(obj, "App::PropertyBool", "DraftOutward2", "Draft outward (Direction 2)", False)
        _prop(obj, "App::PropertyBool", "CapEnd", "Cap end: close the end of Direction 1 (closed profile)", False)
        _prop(obj, "App::PropertyBool", "CapEnd2", "Cap end: close the end of Direction 2 (closed profile)", False)
        if CAP_EACH not in obj.PropertiesList:
            # one made earlier with Cap end is closed at both its flat ends, until a Cap end is changed
            older = obj.CapEnd and not obj.Shape.isNull()
            obj.addProperty("App::PropertyBool", CAP_EACH, GROUP, "Cap end closes the end of its own direction", 4)
            setattr(obj, CAP_EACH, not older)
            if older:
                obj.CapEnd2 = True
        if SHARP_DRAFT not in obj.PropertiesList:
            # one made earlier with draft keeps its walls until its draft is changed
            older = obj.Draft and not obj.Shape.isNull()
            obj.addProperty("App::PropertyBool", SHARP_DRAFT, GROUP, "The drafted walls meet in sharp corners", 4)
            setattr(obj, SHARP_DRAFT, not older)

    def execute(self, obj):
        ws = wires(obj.Profile)
        if not ws:
            raise ValueError("Pick a sketch, edges or faces to extrude.")
        picked = line_of(obj.Direction)
        d = picked[1] if picked else normal_of(obj.Profile, ws)
        if d is None:
            raise ValueError("A straight profile has no plane: pick a Direction of Extrusion.")
        d = V(d).normalize()
        if obj.Reverse:
            d = -d
        ws = self._start(obj, ws, d)
        closed = all(w.isClosed() for w in ws)
        ref = Part.Compound(ws)
        faces, partly = [], []
        # (both directions of a profile lean the same way seen along d, so d goes with the draft)
        draft = obj.Draft and ((d, obj.DraftAngle.Value, obj.DraftOutward) if getattr(obj, SHARP_DRAFT, False) else True)
        each = closed and getattr(obj, CAP_EACH, False)
        if obj.Condition == "Mid Plane":
            half = obj.Depth.Value / 2
            faces += self._side(obj, ws, ref, d, "Blind", half, None, 0, draft, cap=each and obj.CapEnd)
            faces += self._side(obj, ws, ref, -d, "Blind", half, None, 0, draft, cap=each and obj.CapEnd)
        else:
            faces += self._side(obj, ws, ref, d, obj.Condition, obj.Depth.Value, obj.UpTo,
                                obj.Offset.Value * (-1 if obj.ReverseOffset else 1), draft, obj.TranslateSurface,
                                each and obj.CapEnd, partly)
            if obj.Direction2:
                faces += self._side(obj, ws, ref, -d, obj.Condition2, obj.Depth2.Value, obj.UpTo2,
                                    obj.Offset2.Value * (-1 if obj.ReverseOffset2 else 1),
                                    obj.Draft2 and (d, obj.DraftAngle2.Value, obj.DraftOutward2), obj.TranslateSurface2,
                                    each and obj.CapEnd2, partly)
        shell = _sew(faces)
        if obj.CapEnd and closed and not each:
            shell = _sew(shell.Faces + _caps(shell, d))
        if partly and (obj.Shape.isNull() or abs(obj.Shape.Area - shell.Area) > 1e-6 * shell.Area):
            raise ValueError(partly[0])     # (one saved like this by an older version stays as it is until it changes)
        ownframe.put(obj, shell)

    def _start(self, obj, ws, d):
        """The profile moved to where From starts it: by the offset, to the plane through a vertex (parallel to
        the sketch), or along the direction onto a face or plane (the start takes the face's shape)."""
        if obj.From == "Sketch Plane":
            return ws
        if obj.From == "Offset":
            off = obj.FromOffset.Value * (-1 if obj.FromReverse else 1)
            return [w.translated(d * off) for w in ws] if off else ws
        target = items(obj.FromEntity)
        if not target:
            raise ValueError("Pick the %s the extrusion starts from." % ("vertex" if obj.From == "Vertex" else "face or plane"))
        if obj.From == "Vertex":
            p = _shape(*target[0]).Vertexes[0].Point
            n = normal_of(obj.Profile, ws) or d
            if abs(d.dot(n)) < 1e-9:
                raise ValueError("The direction runs along the sketch plane: pick another direction.")
            t = (p - ws[0].Vertexes[0].Point).dot(n) / d.dot(n)
            return [w.translated(d * t) for w in ws]
        face = _face_of(*target[0])
        if face.Surface.TypeId == "Part::GeomPlane":
            m = V(face.Surface.Axis)
            if abs(d.dot(m)) < 1e-9:
                raise ValueError("The direction runs along the start plane: pick another plane.")
            out = []
            for w in ws:        # each point slides along the direction onto the plane
                t = (face.Surface.Position - w.Vertexes[0].Point).dot(m) / d.dot(m)
                if all(abs((v.Point + d * t - face.Surface.Position).dot(m)) < 1e-7 for v in w.Vertexes):
                    out.append(w.translated(d * t))
                else:
                    out.extend(self._project(face, w, d))
            return out
        return [x for w in ws for x in self._project(face, w, d)]

    def _project(self, face, w, d):
        """w slid along the direction onto face; where the face is met twice, the nearer landing."""
        es = face.makeParallelProjection(w, d).Edges
        if not es:
            raise ValueError("The profile does not land on the start face along the direction.")
        landed = [Part.Wire(g) for g in Part.sortEdges(es)]
        if len(landed) > 1 and w.isClosed():
            landed = [min((x for x in landed if x.isClosed()) or landed, key=lambda x: x.distToShape(w)[0])]
        return landed

    def _side(self, obj, ws, ref, d, condition, depth, upto, offset, draft, translate=False, cap=False, partly=None):
        """The faces of one direction, with the ones that close its end when cap is on. partly gets the message when only
        a part of the profile meets the plane it goes up to."""
        used = {}           # what stopped the direction
        faces = self._walls(obj, ws, ref, d, condition, depth, upto, offset, draft, translate, used)
        if used.get("partly") and partly is not None:
            partly.append(surfends.CROSS % "extrusion")
        if not cap:
            return faces
        if condition in ("Blind", "Up To Vertex") and obj.From == "Surface/Face/Plane":
            used["stop"] = _face_of(*items(obj.FromEntity)[0]).translated(d * used["length"])   # the end has the start's shape
        return surfends.capped(faces, ws, d, used, lambda far: self._sweep(obj, ws, d, far, draft), bool(draft))

    def _walls(self, obj, ws, ref, d, condition, depth, upto, offset, draft, translate, used):
        used["length"] = depth
        if condition == "Blind":
            return self._sweep(obj, ws, d, depth, draft)
        target = items(upto)
        if not target:
            raise ValueError("Pick the %s for %s." % ("vertex" if condition == "Up To Vertex" else
                                                       "body" if condition == "Up To Body" else "face", condition))
        tobj, tsub = target[0]
        if condition == "Up To Vertex":
            p = _shape(tobj, tsub).Vertexes[0].Point
            length = max((p - v.Point).dot(d) for w in ws for v in w.Vertexes)
            if length <= 1e-7:
                raise ValueError("The vertex is behind the profile: reverse the direction.")
            used["length"] = length
            return self._sweep(obj, ws, d, length, draft)
        if condition == "Up To Body":
            face, tool = None, _whole(tobj)
            used["stop"] = tool
        else:
            face, by = _face_of(tobj, tsub), offset if condition == "Offset From Surface" else 0
            if isinstance(draft, tuple):
                return surfends.extruded(ws, d, face, by, translate, lambda far: self._sweep(obj, ws, d, far, draft), used)
            try:
                tool = self._half_space(face, ref, d, by, translate)
            except Exception:
                if face.Surface.TypeId == "Part::GeomPlane":
                    raise
                return surfends.extruded(ws, d, face, by, translate, lambda far: self._sweep(obj, ws, d, far, draft), used)
        reach = max(tool.distToShape(v)[0] for w in ws for v in w.Vertexes)
        length = reach * 4 + max(ref.BoundBox.DiagonalLength, 1) * 4 + 10
        if isinstance(draft, tuple):
            return self._up_to_body(obj, ws, ref, d, tool, draft, length, used)
        long = Part.Compound(self._sweep(obj, ws, d, length, draft))
        cut = long.cut(tool)
        kept = _touching(cut, ref)
        if face is not None and face.Surface.TypeId != "Part::GeomPlane":
            return self._up_to_round(obj, ws, d, face, by, translate, draft, kept, length, used)
        if not kept:
            raise ValueError("The extrusion does not reach the %s." % ("body" if condition == "Up To Body" else "surface"))
        if condition == "Up To Body" and _runs_past(kept, ws, d, length):
            raise ValueError(surfends.CROSS.replace("surface", "body") % "extrusion")
        if face is not None:
            used["partly"] = _beyond(ref, face, d, by, translate) > 1e-4
        return kept

    def _up_to_body(self, obj, ws, ref, d, body, draft, size, used):
        """Drafted walls up to a body."""
        error = None
        used["walls"] = lambda length: _touching(Part.Compound(self._sweep(obj, ws, d, length, draft)).cut(body), ref)
        for length in surfends.lengths_to(ws, d, body, size):
            try:
                kept = used["walls"](length)
            except ValueError as problem:
                error = error or problem
                continue
            if kept and not _runs_past(kept, ws, d, length, 0.999):
                used["far"] = length
                return kept
        raise error or ValueError(surfends.CROSS.replace("surface", "body") % "extrusion")

    def _up_to_round(self, obj, ws, d, face, offset, translate, draft, kept, length, used):
        """Up to a face that is not flat. The faces kept by the cut stay when they are right, with their numbers."""
        try:
            exact = surfends.extruded(ws, d, face, offset, translate, lambda far: self._sweep(obj, ws, d, far, draft), used)
        except ValueError:
            if not kept or _runs_past(kept, ws, d, length):
                raise
            return kept
        area = sum(f.Area for f in exact)
        same = kept and len(kept) == len(exact) and abs(sum(f.Area for f in kept) - area) < 1e-6 * area
        return kept if same else exact

    def _half_space(self, face, ref, d, offset, translate=False):
        """The solid beyond the picked surface, seen from the profile: cutting with it stops the extrusion
        at the surface (moved back toward the profile by offset, or past it when offset is less than 0;
        translate moves it along the direction instead of offsetting it)."""
        f = face.Faces[0] if face.Faces else None
        if f is None:
            raise ValueError("Pick a face for the end condition.")
        if offset and translate:
            f = f.translated(-d * offset).Faces[0]
            offset = 0
        if f.Surface.TypeId == "Part::GeomPlane":
            n = V(f.Surface.Axis).normalize()
            if n.dot(d) < 0:
                n = -n
            c = ref.BoundBox.Center
            o = c - n * (c - f.Surface.Position).dot(n)
            big = Part.Plane(o - n * offset, n).toShape(-BIG, BIG, -BIG, BIG)
            return big.extrude(n * BIG * 2)
        if offset:
            moved = [f.makeOffsetShape(s * abs(offset), 1e-6) for s in (1, -1)]
            f = (min if offset > 0 else max)(moved, key=lambda m: m.distToShape(ref)[0])
            f = f.Faces[0]
        return f.extrude(d * BIG)

    def _sweep(self, obj, ws, d, length, draft):
        if not draft:
            return [f for w in ws for f in w.extrude(d * length).Faces]
        up, angle, outward = draft if isinstance(draft, tuple) else (None, obj.DraftAngle.Value, obj.DraftOutward)
        grow = (1 if outward else -1) * length * math.tan(math.radians(angle))
        faces = []
        if up is not None:
            tops = []
            for w in ws:
                by, flat = grow, surfends.flat_normal(w, up)
                if w.isClosed():
                    hole = any(o is not w and Part.Face(o).isInside(w.Vertexes[0].Point, 1e-6, True) for o in ws if o.isClosed())
                    by = grow * (1 if hole else -1) * surfends.left_of(w, flat)
                faces += surfends.drafted(w, d, length, by, flat, tops)
            return faces
        for w in ws:
            if not w.isClosed():
                # SolidWorks drafts an open profile too: the far end is the profile offset to one side
                # in its plane (Draft outward takes the other side)
                try:
                    top = w.makeOffset2D(-grow, 0, False, True)
                except Exception:
                    top = _straight_offset(w, d, grow)       # one straight line has no plane of its own
                faces += Part.makeRuledSurface(w, top.translated(d * length)).Faces
                continue
            inner = any(o is not w and Part.Face(o).isInside(w.Vertexes[0].Point, 1e-6, True)
                        for o in ws if o.isClosed())
            top = w.makeOffset2D(-grow if inner else grow, 0, False, False)
            faces += Part.makeLoft([w, top.translated(d * length)], False, True).Faces
        return faces


def _straight_offset(wire, d, grow):
    """An open profile that is one straight line, offset by grow in the plane square to d (the
    extrusion direction), on the side makeOffset2D takes for a bent profile (d x the line)."""
    a, b = wire.OrderedVertexes[0].Point, wire.OrderedVertexes[-1].Point
    t = b - a
    if t.Length < 1e-9 or any(e.Curve.TypeId != "Part::GeomLine" and not isinstance(e.Curve, Part.Line)
                              for e in wire.Edges) or abs(wire.Length - t.Length) > 1e-7:
        raise ValueError("Draft: the open profile is not flat.")
    side = V(d).cross(t)
    if side.Length < 1e-9:
        raise ValueError("Draft: the profile runs along the extrude direction.")
    side.normalize()
    return wire.translated(side * grow)


class SurfaceRevolve(_Feature):
    NAME = "Surface-Revolve"
    FRAME_FROM = ("Profile",)

    def setup(self, obj):
        _prop(obj, "App::PropertyLinkSubList", "Profile", "Sketch, edges or faces revolved (Selected Contours)")
        _prop(obj, "App::PropertyLinkSubList", "Axis", "Axis of Revolution: a line, edge or axis (else the sketch's centerline)")
        _prop(obj, "App::PropertyBool", "Reverse", "Reverse Direction 1", False)
        _enum(obj, "Condition", REVOLVE_ENDS, "Revolve Type of Direction 1")
        _prop(obj, "App::PropertyAngle", "Angle", "Angle of Direction 1", 360.0)
        _prop(obj, "App::PropertyLinkSubList", "UpTo", "Vertex, face or plane Direction 1 goes up to")
        _prop(obj, "App::PropertyLength", "Offset", "Offset Distance from the surface (Direction 1)", 0.0)
        _prop(obj, "App::PropertyBool", "ReverseOffset", "Reverse offset: past the surface (Direction 1)", False)
        _prop(obj, "App::PropertyBool", "Direction2", "Direction 2 on", False)
        _enum(obj, "Condition2", REVOLVE_ENDS2, "Revolve Type of Direction 2")
        _prop(obj, "App::PropertyAngle", "Angle2", "Angle of Direction 2", 360.0)
        _prop(obj, "App::PropertyLinkSubList", "UpTo2", "Vertex, face or plane Direction 2 goes up to")
        _prop(obj, "App::PropertyLength", "Offset2", "Offset Distance from the surface (Direction 2)", 0.0)
        _prop(obj, "App::PropertyBool", "ReverseOffset2", "Reverse offset: past the surface (Direction 2)", False)
        if ENDS_ON_FACE not in obj.PropertiesList:
            # one made earlier keeps its flat end until its surface is picked again
            older = bool(obj.Profile) and not obj.Shape.isNull()
            obj.addProperty("App::PropertyBool", ENDS_ON_FACE, GROUP, "The end follows the picked surface", 4)
            setattr(obj, ENDS_ON_FACE, not older)

    def execute(self, obj):
        ws = wires(obj.Profile)
        if not ws:
            raise ValueError("Pick a sketch, edges or faces to revolve.")
        axis = line_of(obj.Axis) or centerline(obj.Profile)
        if axis is None:
            raise ValueError("Pick the Axis of Revolution: a centerline, line, edge or axis.")
        base, d = axis
        if obj.Reverse:
            d = -d
        ref = Part.Compound(ws)
        turns = self._turns(obj, ws, base, d)
        if obj.Condition == "Mid-Plane":
            a1 = a2 = obj.Angle.Value / 2
        else:
            a1 = turns[0].angle if turns[0] else \
                self._angle(obj.Condition, obj.Angle.Value, obj.UpTo, ref, base, d,
                            obj.Offset.Value * (-1 if obj.ReverseOffset else 1))
            a2 = 0 if not obj.Direction2 else turns[1].angle if turns[1] else \
                self._angle(obj.Condition2, obj.Angle2.Value, obj.UpTo2, ref, base, -d,
                            obj.Offset2.Value * (-1 if obj.ReverseOffset2 else 1))
        if any(turn and not turn.flat for turn in turns):
            if a1 + a2 > 360.0 - 1e-6:
                raise ValueError("Direction 1 and Direction 2 meet: together they go all the way round.")
            faces = []
            for turn, way, angle in ((turns[0], d, a1), (turns[1], -d, a2)):
                if turn:
                    faces += turn.faces()
                elif angle:
                    faces += [f for w in ws for f in w.revolve(base, way, angle).Faces]
            ownframe.put(obj, _sew(faces))
            return
        total = min(a1 + a2, 360.0)
        faces = []
        for w in ws:
            start = w.copy()
            if a2:
                start.rotate(base, d, -a2)
            faces += start.revolve(base, d, total).Faces
        ownframe.put(obj, _sew(faces))

    def _turns(self, obj, ws, base, d):
        """For each direction the turn up to its surface, None when it has another end (or the flat one of an older file)."""
        if not getattr(obj, ENDS_ON_FACE, False) or obj.Condition == "Mid-Plane":
            return None, None
        out = []
        for condition, upto, offset, past, way in (
                (obj.Condition, obj.UpTo, obj.Offset, obj.ReverseOffset, d),
                (obj.Condition2 if obj.Direction2 else "", obj.UpTo2, obj.Offset2, obj.ReverseOffset2, -d)):
            target = items(upto) if condition in ("Up To Surface", "Offset From Surface") else None
            by = offset.Value * (-1 if past else 1) if condition == "Offset From Surface" else 0.0
            out.append(surfends.Turn(ws, base, way, _face_of(*target[0]), by) if target else None)
        return out

    def _angle(self, condition, angle, upto, ref, base, d, offset=0.0):
        if condition in ("Blind", "Mid-Plane"):
            return angle
        target = items(upto)
        if not target:
            raise ValueError("Pick the %s for %s." % ("vertex" if condition == "Up To Vertex" else "face or plane",
                                                     condition))
        if condition == "Up To Vertex":
            return self._turn(_centre(ref), _shape(*target[0]).Vertexes[0].Point, base, d)
        face = _face_of(*target[0])
        if condition == "Offset From Surface" and offset:
            # the profile's centre stops short of the surface by the offset (past it when reversed)
            hits = [self._hit(m, ref, base, d) for m in self._offsets(face, abs(offset))]
            hits = [a for a in hits if a is not None]
            if not hits:
                raise ValueError("The revolve does not reach the offset surface.")
            return min(hits) if offset > 0 else max(hits)
        a = self._hit(face, ref, base, d)
        if a is None:
            raise ValueError("The revolve does not reach the surface.")
        return a

    def _turn(self, c, p, base, d):
        """The angle about the axis from point c round to point p, 0 to 360."""
        def flat(q):
            r = q - base
            return r - d * r.dot(d)
        u, w = flat(c), flat(p)
        a = math.degrees(math.atan2(d.dot(u.cross(w)), u.dot(w)))
        return a if a > 1e-6 else a + 360.0

    def _hit(self, face, ref, base, d):
        """The first angle at which the profile's centre, going round the axis, meets the face (None if it
        never does)."""
        c = _centre(ref)
        r = c - base
        centre = base + d * r.dot(d)
        radius = (c - centre).Length
        if radius < 1e-9:
            raise ValueError("The profile's center is on the axis.")
        circle = Part.makeCircle(radius, centre, d)
        points = [v.Point for v in face.section(circle).Vertexes]
        angles = [self._turn(c, p, base, d) for p in points]
        angles = [a for a in angles if 1e-6 < a < 360.0 - 1e-6]
        return min(angles) if angles else None

    def _offsets(self, face, offset):
        if face.Surface.TypeId == "Part::GeomPlane":
            n, o = V(face.Surface.Axis), face.Surface.Position
            return [Part.Plane(o + n * s * offset, n).toShape(-BIG, BIG, -BIG, BIG) for s in (1, -1)]
        return [face.makeOffsetShape(s * offset, 1e-6).Faces[0] for s in (1, -1)]


def centerline(links):
    """The axis SolidWorks takes when the profile sketch has one centerline (a construction line)."""
    for obj, sub in items(links):
        if not _is_sketch(obj):
            continue
        lines = [g for i, g in enumerate(obj.Geometry)
                 if obj.getConstruction(i) and isinstance(g, Part.LineSegment)]
        if len(lines) == 1:
            pl = ownframe.placement(obj)
            a, b = pl.multVec(lines[0].StartPoint), pl.multVec(lines[0].EndPoint)
            return a, (b - a).normalize()
    return None


def _sharp_corner(edges, angle=1.0):
    """True when the path turns at a point (a 3D sketch route with square corners): there the
    sweep needs a corner transition or the profile crosses itself."""
    import math
    limit = math.cos(math.radians(angle))
    for a, b in zip(edges, edges[1:]):
        try:
            ends = [(pa, pb) for pa in (a.FirstParameter, a.LastParameter) for pb in (b.FirstParameter, b.LastParameter)
                    if (a.valueAt(pa) - b.valueAt(pb)).Length < 1e-6]
            if not ends:
                continue
            pa, pb = ends[0]
            ta, tb = a.tangentAt(pa), b.tangentAt(pb)
            if ta.Length < 1e-12 or tb.Length < 1e-12:
                continue
            if abs(ta.normalize().dot(tb.normalize())) < limit:
                return True
        except Exception as _fw_err:
            _fw_log("surfacepms.py:sharp", _fw_err)
    return False


def bent_corner(path):
    """Whether a sharp corner of the path has an arc or a spline on one of its sides."""
    runs = _runs(path)
    if path.isClosed():
        runs.append(runs[0])
    return any(not isinstance(e.Curve, (Part.Line, Part.LineSegment))
               for a, b in zip(runs, runs[1:]) for e in (a[-1][0], b[0][0]))


class SurfaceSweep(_Feature):
    NAME = "Surface-Sweep"
    FRAME_FROM = ("Profile", "Path")

    def setup(self, obj):
        _enum(obj, "ProfileType", SWEEP_PROFILES, "Sketch Profile or Circular Profile")
        _prop(obj, "App::PropertyLinkSubList", "Profile", "Profile: a sketch, edges or a face")
        _prop(obj, "App::PropertyLinkSubList", "Path", "Path: a sketch or edges")
        _prop(obj, "App::PropertyLength", "Diameter", "Diameter of the circular profile", 10.0)
        _enum(obj, "Orientation", SWEEP_ORIENTATIONS, "Profile orientation")
        _enum(obj, "Twist", SWEEP_TWISTS, "Profile twist")
        _enum(obj, "TwistUnit", TWIST_UNITS, "Twist control: degrees, radians or turns")
        _prop(obj, "App::PropertyFloat", "TwistValue", "Twist along the path, in TwistUnit", 0.0)
        _prop(obj, "App::PropertyBool", "TwistReverse", "Reverse the twist", False)
        # up to 0.5.5 the whole path was swept, wherever the profile was, with one twist
        _enum(obj, "SweepDirection", SWEEP_DIRECTIONS, "With the profile part way along the path: sweep one way, the "
              "other, or both", "Bidirectional")
        _prop(obj, "App::PropertyFloat", "TwistValue2", "Twist of Direction 2, in TwistUnit", obj.TwistValue)
        _prop(obj, "App::PropertyBool", "TwistReverse2", "Reverse the twist of Direction 2", obj.TwistReverse)
        _prop(obj, "App::PropertyLinkSubList", "DirectionVector", "Direction vector: a line, edge, face or plane")
        _prop(obj, "App::PropertyLinkSubList", "Guides", "Guide curves: sketches or edges the profile follows")
        _prop(obj, "App::PropertyBool", "MergeTangent", "Merge tangent faces", True)
        _prop(obj, "App::PropertyBool", "MergeSmooth",
              "Merge smooth faces (Guide Curves): off, the sweep is split where the path or a guide has a corner or joint", True)
        _enum(obj, "StartTangency", SWEEP_TANGENCY, "Start tangency type: Path Tangent turns the profile square to the path")
        _enum(obj, "EndTangency", SWEEP_TANGENCY, "End tangency type: Path Tangent keeps the end square to the path")

    def execute(self, obj):
        paths = path_wires(obj.Path)
        if not paths:
            raise ValueError("Pick the path.")
        path = paths[0]
        first, tangent = _start_of(path)
        if obj.ProfileType == "Circular Profile":
            if obj.Diameter.Value <= 0:
                raise ValueError("The diameter must be more than 0.")
            ws = [Part.Wire(Part.makeCircle(obj.Diameter.Value / 2, first, tangent))]
            normal = tangent
        else:
            ws = wires(obj.Profile)
            if not ws:
                raise ValueError("Pick the profile.")
            normal = normal_of(obj.Profile, ws) or tangent

        def make(loops, older):
            whole = Part.Compound(loops) if len(loops) > 1 else None
            if whole is not None and not in_one_plane(loops):
                raise ValueError("The loops of the profile must lie in one plane.")
            # older None: as 0.5.5 made it, from the start of the path wherever the profile was
            ways = self._ways(obj, path) if older is False else []
            if not ways:
                parts = [self._along(obj, path, first, tangent, w, normal, older, whole) for w in loops]
                return parts[0] if whole is None else Part.Compound(parts)
            parts = []
            for w in loops:
                sides = [self._along(obj, way, *_start_of(way), w, normal, older, whole, second) for way, second in ways]
                parts.append(sides[0] if len(sides) == 1 else sides[0].fuse(sides[1:]))
            return parts[0] if whole is None else Part.Compound(parts)
        if getattr(obj, "AsOlder", None) is not None:       # loftsweep hands over one loop, and says how to make it
            shape = self._along(obj, path, first, tangent, ws[0], normal, obj.AsOlder, obj.WholeProfile)
        elif len(ws) > 1:
            shape = _as_saved(obj, lambda: make(ws, False), lambda: make(ws, None), lambda: make(ws[:1], None),
                              lambda: make(ws[:1], True))
        elif wires(obj.Guides) or obj.Twist == "Specify Twist Value" or bent_corner(path):
            shape = _as_saved(obj, lambda: make(ws, False), lambda: make(ws, None), lambda: make(ws, True))
        else:
            shape = make(ws, False)
        if obj.MergeTangent:
            try:
                shape = shape.removeSplitter()
            except Exception as _fw_err:
                _fw_log("surfacepms.py:784", _fw_err)
        check_corners(obj, shape)
        ownframe.put(obj, shape)

    def _ways(self, obj, path):
        """[(path from the profile on, whether it is Direction 2)] when the profile is not where the path starts, else
        nothing. A twist and guide curves are counted from the profile. FreeCAD's own pipe takes a path in one piece
        and finds the profile on it, so without those the whole path is swept as it is."""
        guided = bool(wires(obj.Guides))
        plain = not guided and obj.Twist != "Specify Twist Value" and not bent_corner(path)
        halves = sweep_halves(obj, path)
        if halves is None:
            return []
        ahead, behind = halves
        if behind is None or ahead is None:         # a closed path, or the profile stands at the path's end
            return [] if plain else [(ahead or behind, False)]
        direction = getattr(obj, "SweepDirection", "Bidirectional")
        if direction == "Direction 1":
            return [(ahead, False)]
        if direction == "Direction 2":
            return [(behind, True)]
        if guided:
            raise ValueError("Guide curves go one way from the profile: choose Direction 1 or Direction 2.")
        return [] if plain else [(ahead, False), (behind, True)]

    def _along(self, obj, path, first, tangent, profile, normal, older, whole, second=False):
        """One loop of the profile along the path. older: as the builds up to 0.5.4 made it; whole: all the loops;
        second: Direction 2, which has a twist of its own."""
        edges = path.OrderedEdges
        guides = wires(obj.Guides)
        twist = self._twist(obj, second) if obj.Twist == "Specify Twist Value" else 0.0
        if guides or abs(twist) > 1e-9:
            merge = getattr(obj, "MergeSmooth", True)
            shape = sections_sweep(profile, path, first, V(normal), obj.Orientation == "Keep Normal Constant",
                                   twist, guides, obj.Twist == "Follow Path and 1st Guide Curve",
                                   merge_smooth=merge is None or bool(merge), older=older, whole=whole)
        else:
            vector = None
            if obj.Orientation != "Keep Normal Constant" and obj.Twist == "Specify Direction Vector":
                picked = line_of(obj.DirectionVector)
                if picked is None:
                    raise ValueError("Pick the direction vector: a line, edge, face or plane.")
                vector = V(picked[1]).normalize()
            if obj.Orientation != "Keep Normal Constant" and obj.Twist == "Natural" and _bend_flips(edges):
                raise ValueError("Natural turns the profile over where the path's bend changes sides. Use Minimum "
                                 "Twist or Follow Path.")
            # Start/End tangency Path Tangent: the profile is turned square to the path where it starts
            # (and so leaves the end square to it), SolidWorks' Path Tangent
            square = "Path Tangent" in (obj.StartTangency, obj.EndTangency)

            def swept(constant):
                maker = Part.BRepOffsetAPI.MakePipeShell(path)
                if constant:
                    maker.setTrihedronMode(first, V(normal))
                elif vector is not None:
                    maker.setBiNormalMode(vector)
                elif obj.Twist == "Natural":
                    maker.setFrenetMode(True)       # the profile turns with the path's own curvature
                elif obj.Twist == "Tangent to Adjacent Faces":
                    support = self._path_faces(obj)
                    if support is None:
                        raise ValueError("Tangent to Adjacent Faces needs a path made of edges of the part's faces.")
                    maker.setSpineSupport(support)  # the profile keeps its angle to the faces along the path
                if _sharp_corner(edges):
                    maker.setTransitionMode(1)      # right corner: a mitred turn, not a self-crossing twist
                maker.add(profile, False, square)
                maker.build()
                return maker.shape()

            turns = _turns_about(path, vector) if vector is not None else None
            constant = obj.Orientation == "Keep Normal Constant"

            def plain():
                """FreeCAD's pipe folds a round profile where an arc of the path runs into a sharp corner."""
                bent = not (older or constant) and obj.Twist in ("None", "Minimum Twist") and bent_corner(path)
                try:
                    shape = swept(constant)
                    if not bent or shape.isValid():
                        return shape
                except Exception:
                    if not bent:
                        raise
                from . import loftsweep
                part, about = profile, whole
                if square:
                    part = loftsweep._turned_square(profile, path, whole)
                    about = None if whole is None else loftsweep._turned_square(whole, path)
                return sections_sweep(part, path, first, V(normal), False, 0.0, [], whole=about)
            try:
                shape = plain()
            except Exception:
                if turns is None:
                    raise
                shape = None
            right = turns is None
            if turns is not None:
                if square:
                    from . import loftsweep
                    profile, normal, square = loftsweep._turned_square(profile, path, whole), tangent, False
                right = shape is not None and _follows(shape, profile, path, vector, turns)
            if not right or turns is not None and shape.getTolerance(1, Part.Vertex) > 0.01:
                whole = not turns or not path.isClosed() or abs(math.sin(turns[-1][-1][2] / 2)) < 1e-6
                if profile.isClosed() and _slides(path, V(normal), vector, turns):
                    if shape is None or not _saved_open(obj):
                        raise ValueError("The path runs along the profile's own plane there, and the faces fold onto each "
                                         "other. Pick another direction vector, or turn the profile.")
                elif not turns:
                    shape = swept(True)
                elif whole and not _sharp_corner(edges):
                    shape = _turned_sweep(profile, vector, turns)
                elif shape is None or not right or shape.getTolerance(1, Part.Vertex) > 0.1 and not _saved_open(obj):
                    raise ValueError("The path runs along the direction vector. Pick another direction vector.")
        return shape

    def _path_faces(self, obj):
        """The faces the picked path edges lie on (for Tangent to Adjacent Faces), else None."""
        faces = []
        for src, sub in items(obj.Path):
            if _kind(sub) != "Edge":
                return None
            edge = _shape(src, sub)
            for f in _whole(src).Faces:
                if any(e.isSame(edge) for e in f.Edges) and not any(f.isSame(g) for g in faces):
                    faces.append(f)
        return Part.makeShell(faces) if faces else None

    def _twist(self, obj, second=False):
        value, back = (obj.TwistValue2, obj.TwistReverse2) if second else (obj.TwistValue, obj.TwistReverse)
        v = value * (-1 if back else 1)
        return {"Degrees": v, "Radians": math.degrees(v), "Turns": v * 360.0}[obj.TwistUnit]


def sweep_halves(obj, path=None):
    """(ahead, behind): the path from a Surface Sweep's profile to the path's end, and from there back to its start.
    One of them is None when the profile stands at the path's end, or the path is closed (it goes all the way round).
    None when the profile stands where the path starts, or beside the path."""
    from . import loftsweep
    if obj.ProfileType == "Circular Profile":
        return None
    try:
        path = path or path_wires(obj.Path)[0]
        profile = Part.Compound(wires(obj.Profile))
        if not profile.Edges:
            return None
        at, plane = _centre(profile), profile.findPlane()
        if plane is None:           # a straight line lies in many planes, a curve in space in none
            at = path.distToShape(Part.Vertex(at))[1][0][0]
            normal = None
        else:
            normal, size = V(plane.Axis), 2 * (path.BoundBox.DiagonalLength + profile.BoundBox.DiagonalLength
                                               + path.BoundBox.Center.distanceToPoint(at))
            crossings = path.section(Part.Plane(at, normal).toShape(-size, size, -size, size)).Vertexes
            if not crossings:
                return None
            at = min((v.Point for v in crossings), key=at.distanceToPoint)
        start = path.OrderedVertexes[0].Point
        if (at - start).Length < 1e-6:
            return None
        if path.isClosed():
            return loftsweep._from_there(path, at, normal or _start_of(path)[1]), None
        if (at - path.OrderedVertexes[-1].Point).Length < 1e-6:
            return None, Part.Wire([e.reversed() for e in reversed(path.OrderedEdges)])
        return loftsweep._split_path(path, at)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: surface sweep direction: %s\n" % error)
        return None


def _start_of(path):
    """(where a path starts, its direction there)."""
    first, e = path.OrderedVertexes[0].Point, path.OrderedEdges[0]
    if (e.valueAt(e.FirstParameter) - first).Length < 1e-6:
        return first, e.tangentAt(e.FirstParameter)
    return first, -e.tangentAt(e.LastParameter)


def _saved_open(obj):
    """A loft or sweep that an older build saved with open corners: it keeps its shape until it is edited. Its page
    has an undo step open while something is changed there; the rebuild after Cancel has none."""
    from . import pickwait
    feature = getattr(obj, "_obj", obj)
    before = feature.Shape
    return (bool(before.Vertexes) and before.getTolerance(1, Part.Vertex) > 0.1
            and not (feature.Document.HasPendingTransaction and pickwait._in_pm(feature)))


def _middle(shape):
    """The middle of a shape's faces, by area."""
    middle, area = V(), 0.0
    for f in shape.Faces:
        middle += f.CenterOfMass * f.Area
        area += f.Area
    return middle / area


def _as_saved(obj, make, *older):
    """make(), for a Surface Sweep that older builds made in another way (each of older): one that was saved like that
    keeps its shape until it is edited: its area, its place (a sweep along a line from another point has the same area)
    and its number of faces, which later picks go by."""
    from . import pickwait
    before = obj.Shape
    shape = failed = None
    try:
        shape = make()
    except Exception as error:
        failed = error
    if not before.Faces or obj.Document.HasPendingTransaction and pickwait._in_pm(obj):
        if shape is None:
            raise failed
        return shape
    middle, near = before.Placement.inverse().multVec(_middle(before)), 1e-6 * max(1.0, before.BoundBox.DiagonalLength)

    def alike(s):
        """0: another area, 1: that area, 2: in that place too, 3: with as many faces too."""
        if s is None or abs(s.Area - before.Area) > 1e-7 * before.Area:
            return 0
        if (_middle(s) - middle).Length > near:
            return 1
        merged = s.removeSplitter() if obj.MergeTangent else s
        return 3 if merged.countElement("Face") == before.countElement("Face") else 2
    best, much = shape, alike(shape)
    for way in older if much < 3 else ():
        try:
            kept = way()
            if alike(kept) > much:
                best, much = kept, alike(kept)
        except Exception as _fw_err:
            _fw_log("surfacepms.py:as_saved", _fw_err)
    if best is None:
        raise failed
    return best


def check_corners(obj, shape):
    """Refuses a loft or sweep whose faces do not meet: a corner of a tenth of a millimetre or more. FreeCAD can give
    such a shape and count it as valid, and the cuts, fillets and STEP files made from it are wrong. The skin of a
    solid loft or sweep (obj.Shape is None then) is not asked: its solid is."""
    if obj.Shape is not None and shape.getTolerance(1, Part.Vertex) > 0.1 and not _saved_open(obj):
        raise RuntimeError("The faces do not meet at the corners. Change the profile or the path, or for a sweep the "
                           "Profile Twist")


def _turn_places(edge, forward, count=72, least=12):
    """Parameters along an edge of the path, from its start: closer together at its ends and where its curvature may
    jump (the joints of a spline)."""
    first, last, curve = edge.FirstParameter, edge.LastParameter, edge.Curve
    if isinstance(curve, (Part.Line, Part.LineSegment)):
        return [first, last] if forward else [last, first]
    joints = curve.getKnots() if isinstance(curve, Part.BSplineCurve) else []
    size = 1e-9 * (last - first)
    ends = [first] + [k for k in joints if first + size < k < last - size] + [last]
    places = []
    for a, b in zip(ends, ends[1:]):
        n = max(least if len(ends) < 40 else 4, int(math.ceil(count * curve.length(a, b) / edge.Length)))
        places += [a + (b - a) * (1 - math.cos(math.pi * k / n)) / 2 for k in range(n)]
    places.append(last)
    return places if forward else places[::-1]


def _turns_about(path, vector):
    """Specify Direction Vector: the profile turns about the vector, with the path as it is seen along the vector.
    Where the path runs along the vector itself there is no such direction, and FreeCAD's sweep turned the profile
    over there or left its corners open by millimetres. None: the path keeps clear of the vector, FreeCAD's sweep is
    right. []: the profile does not turn at all (the vector lies in the plane of a flat path). Else for each edge of
    the path its [(place 0 to 1, point, turn in radians)], without the jump."""
    a = _perp(vector)
    b = vector.cross(a)

    def seen(e, forward, u):
        t = e.tangentAt(u)
        return V(t.dot(a), t.dot(b), 0) * (1 if forward else -1)

    def turn_of(d, last):       # to the nearest half turn: it goes on without turning over
        turn = math.atan2(d.y, d.x)
        return turn if last is None else turn + math.pi * round((last - turn) / math.pi)

    def beside(e, forward, u):  # the turn it comes from or goes to, read from three places beside it
        step = 2e-3 * (e.LastParameter - e.FirstParameter)
        if u + 3 * step > e.LastParameter:
            step = -step
        near = [seen(e, forward, u + step * k) for k in (1, 2, 3)]
        if min(d.Length for d in near) < 1e-6:
            return None
        t1 = turn_of(near[0], None)
        t2 = turn_of(near[1], t1)
        return 3 * t1 - 3 * t2 + turn_of(near[2], t2)

    at, runs, clear, last, held = path.OrderedVertexes[0].Point, [], True, None, []
    for e in path.OrderedEdges:
        forward = (e.valueAt(e.FirstParameter) - at).Length <= (e.valueAt(e.LastParameter) - at).Length
        at = e.valueAt(e.LastParameter if forward else e.FirstParameter)
        straight = isinstance(e.Curve, (Part.Line, Part.LineSegment))
        run, before = [], None
        for u in _turn_places(e, forward):
            d = seen(e, forward, u)
            held.append(d)
            if d.Length < (1e-4 if straight else 1e-6):     # along the vector here
                clear = False
                turn = None if straight else beside(e, forward, u)
                if turn is not None and last is not None:
                    turn += math.pi * round((last - turn) / math.pi)
            else:
                turn = turn_of(d, last)
                if clear and before is not None and d.dot(before[1]) < 0:       # past the vector, or through it?
                    lo, hi = before[0], u
                    for _step in range(50):
                        m1, m2 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
                        lo, hi = (lo, m2) if seen(e, forward, m1).Length < seen(e, forward, m2).Length else (m1, hi)
                    clear = seen(e, forward, (lo + hi) / 2).Length > 1e-5
            before = (u, d)
            last = last if turn is None else turn
            run.append((u, turn))
        runs.append((e, run))
    if clear:
        return None
    longest = max(held, key=lambda d: d.Length)
    if all(abs(d.x * longest.y - d.y * longest.x) <= 1e-6 * longest.Length for d in held):
        return []
    turns = [turn for _e, run in runs for _u, turn in run]
    known = [k for k, turn in enumerate(turns) if turn is not None]
    for k, turn in enumerate(turns):
        if turn is None:                    # a line along the vector: from the turn before it to the one after it
            before, after = [h for h in known if h < k][-1:], [h for h in known if h > k][:1]
            if before and after and k - before[0] > 1:
                turns[k] = turns[after[0]]
            else:
                turns[k] = turns[(before or after)[0]]
    out, k = [], 0
    for e, run in runs:
        if k:
            turns[k] = turns[k - 1]         # one turn where two edges meet
        u0, u1 = run[0][0], run[-1][0]
        rows = [(u, turns[k + n] - turns[0]) for n, (u, _turn) in enumerate(run)]
        if len(rows) == 2 and abs(rows[1][1] - rows[0][1]) > 1e-9:      # the profile turns while the line goes on
            t0, t1 = rows[0][1], rows[1][1]
            n = max(6, int(math.ceil(abs(t1 - t0) / 0.05)))
            rows = [(u0 + (u1 - u0) * i / n, t0 + (t1 - t0) * i / n) for i in range(n + 1)]
        out.append([((u - u0) / (u1 - u0), e.valueAt(u), turn) for u, turn in rows])
        k += len(run)
    return out


def _bend_flips(edges):
    """True when the bend of a path edge changes sides (an S): the curvature frame that Natural twist follows turns over
    there, and FreeCAD builds that turn wrong without a message. Joints between edges it gets right."""
    for e in edges:
        a, b, last = e.FirstParameter, e.LastParameter, None
        for i in range(401):
            u = a + (b - a) * i / 400.0
            d1, d2 = e.derivative1At(u), e.derivative2At(u)
            if d1.Length < 1e-9:
                continue
            bend = d2 - d1 * (d2.dot(d1) / d1.dot(d1))
            if bend.Length / d1.dot(d1) * e.Length < 1e-3:          # straight here
                continue
            bend.normalize()
            if last is not None and bend.dot(last) < 0.7:
                return True
            last = bend
    return False


def _slides(path, normal, vector, turns):
    """The turned profile (its normal) meets the path edge on for a while, or from the other side after that: it
    slides along its own plane. Only at the very start or end of the path it may."""
    at, met = path.OrderedVertexes[0].Point, []
    for k, e in enumerate(path.OrderedEdges):
        forward = (e.valueAt(e.FirstParameter) - at).Length <= (e.valueAt(e.LastParameter) - at).Length
        u0, u1 = (e.FirstParameter, e.LastParameter) if forward else (e.LastParameter, e.FirstParameter)
        at = e.valueAt(u1)
        rows = [(place, turn) for place, _p, turn in turns[k]] if turns else \
            [((u - u0) / (u1 - u0), 0.0) for u in _turn_places(e, forward)]
        for place, turn in rows:
            t = e.tangentAt(u0 + (u1 - u0) * place) * (1 if forward else -1)
            met.append(t.dot(App.Rotation(vector, math.degrees(turn)).multVec(normal)))
    clear = [m for m in met if abs(m) > 1e-6]       # it can be edge on just where it is asked, half way round an arc
    return any(a * b < 0 for a, b in zip(clear, clear[1:])) or any(max(abs(a), abs(b)) < 1e-6 for a, b in zip(met, met[1:]))


def _follows(shape, profile, path, vector, turns):
    """The faces of FreeCAD's sweep are where the turned profile goes. It can close its corners and go another way: a
    straight line along the vector and a line at an angle to it came out turned about the vector after the corner. A
    mitre cuts the profile near a sharp corner, so the ends of the path say it."""
    start, points = path.OrderedVertexes[0].Point, []
    for e in profile.Edges:
        points += [e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k / 3.0) for k in range(3)]
    end, turn = path.OrderedVertexes[-1].Point, turns[-1][-1][2] if turns else 0.0
    if path.isClosed():
        end, turn = start, 0.0
    back = App.Rotation(vector, math.degrees(turn))
    return all(shape.distToShape(Part.Vertex(back.multVec(p - start) + end))[0] < 0.01 for p in points)


def _turned_sweep(profile, vector, turns):
    """The profile taken along the path's points, turned about vector there. A face for each edge of the profile and
    of the path: a spline surface whose poles go the way the poles of the profile's edge go."""
    start, faces = turns[0][0][1], []
    for rows in turns:
        at = [place for place, _p, _turn in rows]
        moves = [(App.Rotation(vector, math.degrees(turn)), p) for _place, p, turn in rows]
        for edge in profile.Edges:
            curve = edge.Curve.toBSpline(edge.FirstParameter, edge.LastParameter)
            ways = []
            for pole in curve.getPoles():
                way = Part.BSplineCurve()
                way.interpolate(Points=[r.multVec(pole - start) + p for r, p in moves], Parameters=at)
                ways.append(way)
            along = ways[0]
            surface = Part.BSplineSurface()
            surface.buildFromPolesMultsKnots(
                [way.getPoles() for way in ways], curve.getMultiplicities(), along.getMultiplicities(),
                curve.getKnots(), along.getKnots(), False, False, curve.Degree, along.Degree,
                [[weight] * along.NbPoles for weight in curve.getWeights()])
            faces.append(surface.toShape())
    shell = Part.makeShell(faces)
    shell.sewShape()
    return shell


def _path_samples(path, n):
    """n + 1 (point, tangent) pairs evenly along the path, from its first ordered vertex."""
    edges, at = [], path.OrderedVertexes[0].Point
    for e in path.OrderedEdges:
        forward = (e.valueAt(e.FirstParameter) - at).Length < (e.valueAt(e.LastParameter) - at).Length
        edges.append((e, forward))
        at = e.valueAt(e.LastParameter if forward else e.FirstParameter)
    total = sum(e.Length for e, _ in edges)
    out = []
    for i in range(n + 1):
        s = total * i / n
        for e, forward in edges:
            if s <= e.Length + 1e-9 or e is edges[-1][0]:
                s = min(max(s, 0.0), e.Length)
                u = e.getParameterByLength(s if forward else e.Length - s)
                t = e.tangentAt(u)
                out.append((e.valueAt(u), V(t if forward else -t).normalize()))
                break
            s -= e.Length
    return out


def _perp(t):
    a = V(1, 0, 0) if abs(t.x) < 0.9 else V(0, 1, 0)
    return (a - t * a.dot(t)).normalize()


def _frames(samples, ref):
    """Rotation-minimising frames (r, t x r, t) along the samples (double reflection), r starting from ref."""
    r = ref - samples[0][1] * ref.dot(samples[0][1])
    r = r.normalize() if r.Length > 1e-9 else _perp(samples[0][1])
    out = [r]
    for (x0, t0), (x1, t1) in zip(samples, samples[1:]):
        v1 = x1 - x0
        c1 = v1.dot(v1)
        if c1 < 1e-18:
            out.append(r)
            continue
        rl = r - v1 * (2 / c1 * v1.dot(r))
        tl = t0 - v1 * (2 / c1 * v1.dot(t0))
        v2 = t1 - tl
        c2 = v2.dot(v2)
        r = rl - v2 * (2 / c2 * v2.dot(rl)) if c2 > 1e-18 else rl
        out.append(r)
    return out


def _matrix(cols, move):
    """The 4x4 matrix with these three columns and translation."""
    a, b, c = cols
    return App.Matrix(a.x, b.x, c.x, move.x, a.y, b.y, c.y, move.y, a.z, b.z, c.z, move.z, 0, 0, 0, 1)


def _guide_point(guide, p, t, near):
    """Where the guide crosses the section plane at p (normal t), nearest to the previous one."""
    plane = Part.Plane(p, t).toShape(-BIG, BIG, -BIG, BIG)
    hits = [v.Point for v in guide.section(plane).Vertexes]
    if not hits:
        raise ValueError("A guide curve does not run the length of the path.")
    return min(hits, key=lambda q: (q - near).Length)


def _joints(path, guides, samples, run=None):
    """Sample indices where the path or a guide has a joint between edges (a corner, or a change of
    curvature): SolidWorks segments the sweep there with Merge smooth faces off. run: the samples are only along
    these edges of the path, and a joint that is nearer to others is not looked for here."""
    out, here = set(), Part.Compound([e for e, _forward in run]) if run else None
    for w in [path] + list(guides):
        edges = w.OrderedEdges
        for a, b in zip(edges, edges[1:]):
            try:
                pa = a.valueAt(a.LastParameter)
                q = b.Vertexes[0].Point if (b.Vertexes[0].Point - pa).Length < (b.Vertexes[-1].Point - pa).Length \
                    else b.Vertexes[-1].Point
            except Exception:
                continue
            if here is not None and Part.Vertex(q).distToShape(here)[0] > Part.Vertex(q).distToShape(path)[0] + 1e-6:
                continue
            k = min(range(len(samples)), key=lambda i: abs((q - samples[i][0]).dot(samples[i][1])) +
                    (0 if w is not path else (q - samples[i][0]).Length))
            if 0 < k < len(samples) - 1:
                out.add(k)
    return sorted(out)


def _runs(path):
    """The path cut at its sharp corners: [[(edge, whether it is gone along forwards)]], from its first point on."""
    runs, at, before = [], path.OrderedVertexes[0].Point, None
    limit = math.cos(math.radians(1.0))
    for e in path.OrderedEdges:
        forward = (e.valueAt(e.FirstParameter) - at).Length < (e.valueAt(e.LastParameter) - at).Length
        first, last = (e.FirstParameter, e.LastParameter) if forward else (e.LastParameter, e.FirstParameter)
        begins, ends = [V(e.tangentAt(u) * (1 if forward else -1)).normalize() for u in (first, last)]
        if before is None or abs(before.dot(begins)) < limit:
            runs.append([])
        runs[-1].append((e, forward))
        at, before = e.valueAt(last), ends
    return runs


def _stretch(run, length, zones, step):
    """[(distance, point, tangent)] along one stretch of a path: no further apart than step, at least five in each zone
    (its length at the start, its length at the end), and one wherever two edges of the path meet. The first and the
    last two gaps are tiny: they give the direction in which the sweep leaves its ends."""
    stops, marks, met = [0.0], [(zones[0], 4), (length - zones[1], 1), (length, 4)], 0.0
    for e, _forward in run[:-1]:
        met += e.Length
        marks.append((met, 4 if met < zones[0] or met > length - zones[1] else 1))
    for upto, least in sorted(marks):
        gap = upto - stops[-1]
        if gap > 1e-6 * length:
            k = max(least, int(math.ceil(gap / step - 1e-9)))
            stops += [stops[-1] + gap * i / k for i in range(1, k + 1)]
    stops[-1] = length
    a, b = stops[1] / 100.0, (length - stops[-2]) / 100.0
    stops = [0.0, a, 2 * a] + stops[1:-1] + [length - 2 * b, length - b, length]
    out, run, done = [], list(run), 0.0
    for s in stops:
        while len(run) > 1 and s > done + run[0][0].Length + 1e-9:
            done += run.pop(0)[0].Length
        e, forward = run[0]
        along = min(max(s - done, 0.0), e.Length)
        u = e.getParameterByLength(along if forward else e.Length - along)
        out.append((s, e.valueAt(u), V(e.tangentAt(u) * (1 if forward else -1)).normalize()))
    return out


def _carried(curves, at, moves, ends):
    """The faces a profile sweeps: every pole of its curves (B-splines) goes along a smooth line through its places
    under moves, which are at these distances. ends: how the moves change at the first and at the last, or None. All
    faces are made on the same distances, so they meet exactly."""
    faces, flags = [], [False] * len(at)
    flags[0], flags[-1] = ends[0] is not None, ends[1] is not None
    for c in curves:
        rows = []
        for pole in c.getPoles():
            line = Part.BSplineCurve()
            ways = [V(1, 0, 0)] * len(at)
            for i in (0, -1):
                if flags[i]:
                    ways[i] = ends[i].multVec(pole)
            line.interpolate(Points=[m.multVec(pole) for m in moves], Parameters=list(at), Tangents=ways,
                             TangentFlags=flags, Scale=False)
            rows.append(line)
        one = rows[0]
        surface = Part.BSplineSurface()
        surface.buildFromPolesMultsKnots([r.getPoles() for r in rows], c.getMultiplicities(), one.getMultiplicities(),
                                         c.getKnots(), one.getKnots(), False, False, c.Degree, one.Degree,
                                         [[w] * one.NbPoles for w in c.getWeights()])
        faces.append(surface.toShape())
    return faces


def _carried_sweep(profile, path, normal, constant, twist, guides, turn, n, merge_smooth, whole=None):
    """sections_sweep: one set of faces for each stretch of the path between its sharp corners, and where two stretches
    meet one section for both, in the plane that halves the corner (with a constant normal: the profile itself). Towards
    a corner the sections lean over into its plane, so that no two of them cross."""
    runs = _runs(path)
    lengths = [sum(e.Length for e, _f in run) for run in runs]
    total, p0 = sum(lengths), path.OrderedVertexes[0].Point

    def tangents(run, length):
        ends = [t for _s, _p, t in _stretch(run, length, (0.0, 0.0), length)]
        return ends[0], ends[-1]
    ways = [tangents(*x) for x in zip(runs, lengths)]
    if constant:
        if profile.isClosed() and any(abs(a.dot(normal)) < 0.01 and abs(b.dot(normal)) < 0.01 for a, b in ways):
            raise ValueError("The path runs along the profile's own plane there. Choose Follow Path as the profile "
                             "orientation, or turn the profile.")
        ways = [(V(normal), V(normal))] * len(runs)
    t0 = ways[0][0]
    right = _perp(t0)
    back = _matrix((right, t0.cross(right), t0), V()).inverse()         # world to the first section's frame
    curves = []
    for e in profile.translated(-p0).Edges:
        c = e.Curve.toBSpline(e.FirstParameter, e.LastParameter)
        if c.isPeriodic():
            c.setNotPeriodic()
        if min(c.getMultiplicities()[0], c.getMultiplicities()[-1]) <= c.Degree:
            c.segment(e.FirstParameter, e.LastParameter)        # or FreeCAD measures the end faces wrong
        curves.append(c)
    whole = profile if whole is None else whole     # every loop of a profile goes along in the same way
    outline = [q - p0 for w in whole.Wires for q in w.discretize(60)]
    size = max(q.Length for q in outline)
    starts = _guide_starts(guides, whole)
    near = list(starts)

    def place(point, tangent, right, done, lean):
        """Where the profile goes at this point of the path. lean: how the section leans there (x, y: its rise across
        the frame, z: how far it is on its way into the corner's plane)."""
        b1, b2 = right, tangent.cross(right)
        frame = _matrix((b1, b2, tangent), point)
        angle = math.radians(twist) * done / total
        c, s_ = math.cos(angle), math.sin(angle)
        spin = App.Matrix(c, -s_, 0, 0, s_, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
        if starts:
            target = []
            for k, g in enumerate(guides[:2]):
                near[k] = _guide_point(g, point, tangent + b1 * lean.x + b2 * lean.y, near[k])
                d = near[k] - point
                x, y = d.dot(b1), d.dot(b2)
                target.append(V(x * c + y * s_, y * c - x * s_, 0))
            m = _plane_map([back.multVec(q - p0) for q in starts], target, turn)
            if m is not None:
                spin = spin * m
        rise = App.Matrix(1, 0, 0, 0, 0, 1, 0, 0, -lean.x, -lean.y, 1 - lean.z, 0, 0, 0, 0, 1)
        return frame * rise * spin * back

    def spread(point):
        """How far the profile reaches from the path at this point."""
        k = 1.0
        for g, q in zip(guides[:2], starts):
            if (q - p0).Length > 1e-6:
                k = max(k, Part.Vertex(point).distToShape(g)[0] / (q - p0).Length)
        return size * k

    level = math.cos(math.radians(1.0))
    halves = [None if constant or abs(a[1].dot(b[0])) > level else (a[1] + b[0]).normalize()
              for a, b in zip(ways, ways[1:] + ways[:1])]
    if not path.isClosed():
        halves[-1] = None
    faces, gone = [], 0.0
    for k, (run, length) in enumerate(zip(runs, lengths)):
        corners = [halves[k - 1], halves[k]]
        tans = [math.tan(math.acos(min(1.0, abs(h.dot(t))))) if h is not None else 0.0 for h, t in zip(corners, ways[k])]
        points = [_stretch(run, length, (0.0, 0.0), length)[i][1] for i in (0, -1)]
        reach = [spread(q) * t if t else 0.0 for q, t in zip(points, tans)]
        if length >= 2.0 * sum(reach):
            wide = min(4.0, length / sum(reach)) if sum(reach) else 0.0
            zones, power = [wide * r for r in reach], wide / 2.0
        else:                           # hardly room for both corners: the sections lean all the way
            zones, power = [length if r else 0.0 for r in reach], 1.0
        rows = _stretch(run, length, zones if sum(zones) <= length * (1 + 1e-9) else (0.0, 0.0),
                        min(total / n, length / 4.0))
        spots = [(p, V(normal) if constant else t) for _s, p, t in rows]
        frames = _frames(spots, right) if not constant else [right] * len(spots)
        rises = []
        for h, (_p, t), r in zip(corners, (spots[0], spots[-1]), (frames[0], frames[-1])):
            rises.append(V(h.dot(r), h.dot(t.cross(r)), h.dot(t)) * (1.0 / h.dot(t)) if h is not None else V())
        moves, planes = [], []
        for (s, _p, _t), (p, t), r in zip(rows, spots, frames):
            lean = V()
            for rise, zone, away in zip(rises, zones, (s, length - s)):
                if zone > 0.0 and away < zone:
                    lean += rise * (1.0 - away / zone) ** power
            lean.z = min(lean.z, 1.0)
            moves.append(place(p, t, r, gone + s, lean))
            planes.append((p, (t + r * lean.x + t.cross(r) * lean.y).normalize()))
        first, last = [[(m.multVec(q) - p).dot(t) for q in outline] for m, (p, t) in
                       ((moves[0], spots[0]), (moves[-1], spots[-1]))]
        if any(rises) and min(length + z1 - z0 for z0, z1 in zip(first, last)) <= 0.0:
            raise ValueError("The path is too short between two of its corners for a profile of this size.")
        at = [s for s, _p, _t in rows]
        ends = [(moves[i] * -3.0 + moves[j] * 4.0 - moves[k_]) * (0.5 / (at[j] - at[i]))
                for i, j, k_ in ((0, 1, 2), (-1, -2, -3))]
        for one in (at, moves, planes):
            del one[-3:-1], one[1:3]
        cuts = [] if merge_smooth or not guides else _joints(path, guides, planes, run)
        for a, b in zip([0] + cuts, cuts + [len(at) - 1]):
            faces += _carried(curves, at[a:b + 1], moves[a:b + 1],
                              (ends[0] if a == 0 else None, ends[1] if b == len(at) - 1 else None))
        gone += length
        right = frames[-1]
        if k + 1 < len(runs) and not constant:
            right = App.Rotation(ways[k][1], ways[k + 1][0]).multVec(right)
    from . import sewtol
    return sewtol.sew(Part.makeShell(faces))


def _guide_starts(guides, profile):
    """The points of the guide curves on the profile."""
    starts = []
    for g in guides[:2]:
        q = min((v.Point for v in g.Vertexes), key=lambda q: profile.distToShape(Part.Vertex(q))[0])
        if profile.distToShape(Part.Vertex(q))[0] > 1e-4:
            raise ValueError("Each guide curve must start on the profile.")
        starts.append(q)
    return starts


def sections_sweep(profile, path, start, normal, constant, twist, guides, turn=False, count=None, merge_smooth=True,
                   older=False, whole=None):
    """A sweep built from copies of the profile along the path. Each copy is turned with the path
    (or kept square to normal), twisted by its share of twist, and, with guide curves, stretched in its own
    plane so that the profile's points on the guides stay on them (one guide: turned and scaled; two: a full
    linear map of the section). whole: the profile this is one loop of. older: as the builds up to 0.5.4 did it, for what
    they saved: a loft through the copies. It went past the sharp corners of the path, and a circle beside the path could
    not be made or came out inside out."""
    curved = any(not isinstance(e.Curve, (Part.Line, Part.LineSegment)) for e in path.Edges)
    n = count or min((40 if curved or guides else 12) + int(abs(twist) / 15), 400)
    if not older and abs(twist) > 12 * 360 + 1e-6:
        # the exact faces of more turns take FreeCAD gigabytes of memory to show
        raise ValueError("Too many turns for one sweep: at most 12. For a spring or a thread, sweep along a helix "
                         "(Insert > Curve > Helix/Spiral).")
    if not older:
        try:
            return _carried_sweep(profile, path, normal, constant, twist, guides, turn, n, merge_smooth, whole)
        except ValueError:                  # it says what is wrong with the picks
            raise
        except Exception as exc:
            if len(_runs(path)) > 1:        # the loft would go past the corners without a word
                raise
            App.Console.PrintLog("FreeCAD: sweep through lofted sections instead (%s)\n" % exc)
    samples = _path_samples(path, n)
    if constant:
        samples = [(p, normal) for p, _t in samples]
    t0 = samples[0][1]
    frames = _frames(samples, _perp(t0)) if not constant else [_perp(normal)] * len(samples)
    e1, e2 = frames[0], t0.cross(frames[0])
    p0 = samples[0][0]
    starts = _guide_starts(guides, profile)
    back = _matrix((e1, e2, t0), V()).inverse()        # world to the first section's frame
    sections, near = [], list(starts)
    for i, ((p, t), r) in enumerate(zip(samples, frames)):
        b1, b2 = r, t.cross(r)
        angle = math.radians(twist) * i / n
        c, s_ = math.cos(angle), math.sin(angle)
        b1, b2 = b1 * c + b2 * s_, b2 * c - b1 * s_
        move = _matrix((b1, b2, t), p) * back
        rigid = True
        if starts:
            local = [back.multVec(q - p0) for q in starts]         # guide starts in the first frame
            target = []
            for k, g in enumerate(guides[:2]):
                near[k] = _guide_point(g, p, t, near[k])
                d = near[k] - p
                target.append(V(d.dot(b1), d.dot(b2), 0))
            m = _plane_map(local, target, turn)
            if m is not None:
                move = _matrix((b1, b2, t), p) * m * back
                rigid = False
        shifted = profile.translated(-p0)
        if not rigid and len(starts) == 1:
            # one guide: a turn and a uniform scale; scaling the shape keeps circles circles and lines lines
            # (transformGeometry makes B-splines, and the loft through them came out about 1% fuller)
            k = math.sqrt(abs(m.A11 * m.A22 - m.A12 * m.A21))
            if k > 1e-12:
                spin = App.Matrix(m.A11 / k, m.A12 / k, 0, 0, m.A21 / k, m.A22 / k, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
                local_shape = shifted.transformed(back)
                local_shape.scale(k, V(0, 0, 0))
                sec = local_shape.transformed(_matrix((b1, b2, t), p) * spin)
                sections.append(sec.Wires[0] if sec.Wires else sec)
                continue
        sec = shifted.transformGeometry(move) if not rigid else shifted.transformed(move)
        sections.append(sec.Wires[0] if sec.Wires else sec)
    cuts = [] if merge_smooth or not guides else _joints(path, guides, samples)
    if not cuts:
        return Part.makeLoft(sections, False, False, False)
    # Merge smooth faces off: one loft per stretch between joints, so the faces split there
    faces, last = [], 0
    for k in cuts + [len(sections) - 1]:
        if k - last >= 1:
            faces += Part.makeLoft(sections[last:k + 1], False, False, False).Faces
        last = k
    shell = Part.makeShell(faces)
    try:
        from . import sewtol
        shell = sewtol.sew(shell)
    except Exception as _fw_err:
        _fw_log("surfacepms.py:954", _fw_err)
    return shell


def _plane_map(local, target, turn=True, steady=False):
    """The in-plane map (a 4x4 matrix) taking the profile's guide points (local) onto the guides (target). One
    guide scales the section (and turns it with the guide when turn is on); two map it fully. steady: two guides on
    nearly opposite sides are taken as opposite ones; mapped fully, the section went far out between them."""
    if len(local) == 1:
        a, b = local[0], target[0]
        la, lb = math.hypot(a.x, a.y), math.hypot(b.x, b.y)
        if la < 1e-9:
            return None
        turn = math.atan2(b.y, b.x) - math.atan2(a.y, a.x) if turn else 0.0
        c, s_ = math.cos(turn) * lb / la, math.sin(turn) * lb / la
        return App.Matrix(c, -s_, 0, 0, s_, c, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)
    (a, b), (c, d) = local, target
    det = a.x * b.y - b.x * a.y
    opposite = steady and a.x * b.x + a.y * b.y < 0 and abs(det) < 0.5 * a.Length * b.Length
    if opposite or abs(det) < 1e-9 * max(1.0, (a.x * a.x + a.y * a.y + b.x * b.x + b.y * b.y)):
        # the two guides on a line through the centre (either side of a circle): the section is moved,
        # turned and scaled evenly so its two guide points land on the guides (SolidWorks lofts these)
        za, zb, zc, zd = complex(a.x, a.y), complex(b.x, b.y), complex(c.x, c.y), complex(d.x, d.y)
        if abs(za - zb) < 1e-9:
            raise ValueError("The two guide curves cross the profile at the same point: pick other guides.")
        k = (zc - zd) / (za - zb)
        m = zc - k * za
        return App.Matrix(k.real, -k.imag, 0, m.real, k.imag, k.real, 0, m.imag, 0, 0, 1, 0, 0, 0, 0, 1)
    # A [a b] = [c d]  ->  A = [c d] [a b]^-1
    ia = (b.y / det, -b.x / det, -a.y / det, a.x / det)
    m11 = c.x * ia[0] + d.x * ia[2]
    m12 = c.x * ia[1] + d.x * ia[3]
    m21 = c.y * ia[0] + d.y * ia[2]
    m22 = c.y * ia[1] + d.y * ia[3]
    return App.Matrix(m11, m12, 0, 0, m21, m22, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


def merge_tangent_chains(wire, angle=1e-3):
    """The wire with each run of edges that meet tangent (a slot's lines and arcs) made one B-spline
    edge, so a loft through it gives one face per run (Merge tangent faces). Corners stay corners."""
    try:
        edges = list(Part.Wire(wire).OrderedEdges)
    except Exception:
        return wire
    if len(edges) < 2:
        return wire

    def tangent(a, b):
        ta = a.tangentAt(a.LastParameter) if a.Orientation != "Reversed" else -a.tangentAt(a.FirstParameter)
        tb = b.tangentAt(b.FirstParameter) if b.Orientation != "Reversed" else -b.tangentAt(b.LastParameter)
        if ta.Length < 1e-12 or tb.Length < 1e-12:
            return False
        return ta.getAngle(tb) < angle

    smooth = [tangent(edges[i], edges[(i + 1) % len(edges)]) for i in range(len(edges))]
    if not any(smooth):
        return wire
    closed = Part.Wire(edges).isClosed()
    start = 0
    if closed and not all(smooth):
        start = (smooth.index(False) + 1) % len(edges)      # begin a run at a corner
    order = edges[start:] + edges[:start]
    flags = smooth[start:] + smooth[:start]
    runs, run = [], [order[0]]
    for e, joins in zip(order[1:], flags[:-1]):
        if joins:
            run.append(e)
        else:
            runs.append(run)
            run = [e]
    runs.append(run)
    out = []
    for r in runs:
        if len(r) == 1:
            out.append(r[0])
            continue
        try:
            curve = Part.Wire(r).approximate(1e-7, 1e-5, 200, 7)
            out.append(curve.toShape())
        except Exception:
            out.extend(r)
    try:
        merged = Part.Wire(out)
        return merged if merged.isClosed() == closed else wire
    except Exception:
        return wire


def held_closed_ok(a, b, kinds):
    """The held build for closed profiles: for To Face, Normal To Profile and Direction Vector (the
    helper-section build leaves a closed profile a few degrees off the direction: SolidWorks holds it
    exactly), only round smooth profiles (the build rounds a corner off)."""
    if any(k not in ("None", "Default", "Tangency To Face", "Curvature To Face", "Normal To Profile",
                     "Direction Vector") for k in kinds):
        return False
    for w in (a, b):
        es = w.OrderedEdges if hasattr(w, "OrderedEdges") else w.Edges
        for e, f in zip(es, es[1:] + es[:1]):
            if len(es) == 1:
                break
            try:
                ta, tb = e.tangentAt(e.LastParameter), f.tangentAt(f.FirstParameter)
                if e.Orientation == "Reversed":
                    ta = e.tangentAt(e.FirstParameter) * -1
                if f.Orientation == "Reversed":
                    tb = f.tangentAt(f.LastParameter) * -1
                if ta.getAngle(tb) > 0.02 and ta.getAngle(tb * -1) > 0.02:
                    return False
            except Exception:
                return False
    return True


def held_points(a, b, m=40):
    """Matching points on two profiles for the held (exact tangency) build: m along an open
    profile, end to end; m round a closed one (no repeat), each from its start vertex (as a loft
    joins closed profiles vertex to vertex), the second run the same way round as the first. Closer together
    where a profile bends tightly (_points_needed)."""
    k = 8
    if not a.isClosed():
        pa, pb = a.discretize(Number=(m - 1) * k + 1), b.discretize(Number=(m - 1) * k + 1)
        if (pa[0] - pb[0]).Length + (pa[-1] - pb[-1]).Length > (pa[0] - pb[-1]).Length + (pa[-1] - pb[0]).Length:
            pb = pb[::-1]
    else:
        pa, pb = a.discretize(Number=m * k + 1)[:-1], b.discretize(Number=m * k + 1)[:-1]
        ca, cb = _centre(a), _centre(b)
        back = pb[:1] + pb[1:][::-1]        # the same start (the profile's vertex), the other way round
        cost = lambda run: sum(((pa[i] - ca) - (run[i] - cb)).Length for i in range(0, m * k, k))
        pb = min((pb, back), key=cost)
    at = _points_needed(pa, pb, k, a.isClosed())
    return [pa[i] for i in at], [pb[i] for i in at]


def _held_params(points, closed):
    pts = list(points) + ([points[0]] if closed else [])
    u = [0.0]
    for p, q in zip(pts, pts[1:]):
        u.append(u[-1] + max((q - p).Length, 1e-9))
    return [x / u[-1] for x in u]


def _points_needed(pa, pb, k, closed, tol=2e-4):
    """Which of two profiles' points (k times more than the even start) the splines through them need to keep within
    tol of the profiles: with 40 even points an end edge ran 0.015 mm off a profile with a tight bend, too far for
    Knit to join it to the face it started from."""
    n = len(pa)
    at = list(range(0, n, k))
    step, check = k, None
    while step > 1:
        half = step // 2
        u = _held_params([pa[i] for i in at], closed)
        off = set()
        for run in (pa, pb):
            c = Part.BSplineCurve()
            if closed:
                c.interpolate(Points=[run[i] for i in at], PeriodicFlag=True, Parameters=u)
            else:
                c.interpolate(Points=[run[i] for i in at], Parameters=u)
            for i in at if closed else at[:-1]:
                j = i + half
                if j in at or check is not None and j not in check:
                    continue
                if (c.value(c.parameter(run[j])) - run[j]).Length > tol:
                    off.add(j)
        if not off:
            break
        at = sorted(set(at) | off)
        step = half
        near = half * 3
        check = set(x for j in off for x in range(j - near, j + near + 1))
    return at


def _end_offset(shape, a, b, samples=48):
    """How far the held loft's two end edges stray from the profiles a and b (largest gap)."""
    try:
        face = shape.Faces[0]
        surf = face.Surface
        u0, u1, v0, v1 = face.ParameterRange
        worst = 0.0
        for v, w in ((v0, a), (v1, b)):
            iso = surf.vIso(v)
            for k in range(samples):
                p = iso.value(u0 + (u1 - u0) * (k + 0.5) / samples)
                worst = max(worst, w.distToShape(Part.Vertex(p))[0])
        return worst
    except Exception:
        return 0.0


def held_surface(r0, r1, r2, r3, closed=False):
    """A cubic across two profiles: rows of points r0 (the first profile), r1 and r2 (the way each
    end leaves, pushed off by the handle) and r3 (the second profile), one per profile point. All
    four rows are interpolated with the same parameters, so they share knots and the surface leaves
    each end exactly along its row of handles."""
    u = _held_params(r0, closed)
    rows = []
    for row in (r0, r1, r2, r3):
        c = Part.BSplineCurve()
        if closed:
            c.interpolate(Points=list(row), PeriodicFlag=True, Parameters=u)
            c.setNotPeriodic()      # the same curve, clamped at the start point: a face that sews to the caps
        else:
            c.interpolate(Points=list(row), Parameters=u)
        rows.append(c)
    k0 = rows[0]
    poles = [[r.getPole(i + 1) for r in rows] for i in range(k0.NbPoles)]
    surf = Part.BSplineSurface()
    surf.buildFromPolesMultsKnots(poles, k0.getMultiplicities(), [4, 4], k0.getKnots(), [0.0, 1.0],
                                  False, False, k0.Degree, 3)
    return surf.toShape()


class SurfaceLoft(_Feature):
    NAME = "Surface-Loft"
    FRAME_FROM = ("Profiles",)

    def __init__(self, obj):
        super().__init__(obj)
        obj.GuideInfluence = "To Next Guide"        # SolidWorks' default; lofts from before keep Global
        _guide_runs(obj)

    def setup(self, obj):
        _enum(obj, "GuideInfluence", GUIDE_INFLUENCE, "Guide curves influence: how far along the profile each "
              "guide pulls it (to the next guide, sharp corner or edge end, or the whole profile)", "Global")
        _prop(obj, "App::PropertyLinkSubList", "Profiles", "Profiles in order: sketches, edges, faces or a point at an end")
        _prop(obj, "App::PropertyIntegerList", "ProfileGroups", "Picks per profile in order: a number over 1 is a "
              "SelectionManager group of edges lofted as one profile; empty: one profile per pick")
        _prop(obj, "App::PropertyBool", "MergeTangent", "Merge tangent faces", True)
        _prop(obj, "App::PropertyBool", "Close", "Close loft: the last profile joins back to the first", False)
        _prop(obj, "App::PropertyLinkSubList", "Guides", "Guide curves: sketches or edges running across the profiles")
        _prop(obj, "App::PropertyLinkSubList", "Centerline", "Centerline: the loft's sections stay square to it")
        _prop(obj, "App::PropertyInteger", "Sections", "Number of sections the loft is built through along the "
              "centerline", 12)
        _prop(obj, "App::PropertyLinkSubList", "Connectors", "Connectors: a vertex on each profile; the loft joins "
              "them with one edge (which corners line up)")
        _prop(obj, "App::PropertyBool", "MicroTolerance", "Micro tolerance: a finer tolerance for very small geometry", False)
        for k in range(1, GUIDE_SLOTS + 1):
            _enum(obj, "Guide%dTangency" % k, GUIDE_TANGENCY, "Guide %d tangency type: how the loft leaves that "
                  "guide curve" % k, "None")
        _prop(obj, "App::PropertyLinkSubList", "GuideVector", "Guide direction vector (Direction Vector guide tangency)")
        for end in ("Start", "End"):
            _enum(obj, end + "Constraint", LOFT_CONSTRAINTS, "%s constraint" % end)
            _prop(obj, "App::PropertyLinkSubList", end + "Vector", "%s direction vector: a line, edge, face or plane" % end)
            _prop(obj, "App::PropertyBool", end + "Reverse", "Reverse the %s direction" % end.lower(), False)
            _prop(obj, "App::PropertyAngle", end + "Draft", "Draft angle at the %s" % end.lower(), 0.0)
            _prop(obj, "App::PropertyBool", end + "DraftReverse", "Reverse the %s draft angle" % end.lower(), False)
            _prop(obj, "App::PropertyFloat", end + "Length", "%s tangent length" % end, 1.0)
            _prop(obj, "App::PropertyBool", end + "ApplyAll", "Apply to all: one tangent length for the whole %s "
                  "profile; off, each segment of it has its own" % end.lower(), True)
            _prop(obj, "App::PropertyFloatList", end + "Lengths", "%s tangent length of each profile segment, in "
                  "order (Apply to all off)" % end)

    def execute(self, obj):
        _tied.clear()
        shape = self.made(obj)
        if _tied and hasattr(obj, "State"):
            shape = self._as_saved(obj, shape)
        check_corners(obj, shape)
        ownframe.put(obj, shape)

    def _as_saved(self, obj, shape):
        """shape, or what older builds made of the same settings where the loft was saved like that and is not being edited."""
        from . import pickwait
        before = obj.Shape
        if before.isNull() or not before.Faces or pickwait._in_pm(obj) and obj.Document.HasPendingTransaction:
            return shape
        saved = _measures(before)

        def alike(one):
            now = _measures(one)
            return len(now) == len(saved) and all(abs(a - b) <= 1e-6 * max(abs(a), 1.0) for a, b in zip(now, saved))
        if alike(shape):
            return shape
        try:
            older = _chosen_by_chance(lambda: self.made(obj))
            return older if alike(older) else shape
        except Exception as _fw_err:
            _fw_log("surfacepms.py:as_saved", _fw_err)
        return shape

    def made(self, obj):
        """The loft's shape, in its own coordinates."""
        ps = profiles(obj.Profiles, getattr(obj, "ProfileGroups", None))
        if len(ps) < 2:
            raise ValueError("Pick two profiles at least.")
        centre, guides = wires(obj.Centerline), wires(obj.Guides)
        watch_width(obj)
        current = getattr(obj, "FwGuideRule", False)        # a loft from an older version keeps its shape until it is edited
        joined = []
        from . import loftjoin
        if current and getattr(obj, "Connectors", None) and (centre or not guides):
            joined = loftjoin.of(obj, ps)
            if joined and centre and not obj.Close:
                ps = loftjoin.split(ps, joined)
        else:
            ps = connect(ps, getattr(obj, "Connectors", None))
        if current and (obj.Close and not (guides and not centre) or centre and centre[0].isClosed()):
            from . import loftring
            if obj.Close and centre and not centre[0].isClosed():
                raise ValueError("Close loft needs a centerline that is closed too, such as a circle. Pick one, or turn "
                                 "off Close loft")
            line = loftring.Centerline(centre[0]) if centre else None
            if not obj.Close:
                centre = [loftring.stretch(ps, line)]
            else:
                shape = loftring.closed(ps, line, guides, getattr(obj, "GuideInfluence", None) or "Global",
                                        getattr(obj, "Sections", 12) or 12, joined, bool(obj.MergeTangent),
                                        lambda i, k: _tell_thin(obj, ps, i, k))
                loftjoin.note(obj, shape, ps)
                return shape
        shape = None
        if joined and not centre:
            shape = loftjoin.skin(self, obj, ps, joined, bool(obj.MergeTangent))
        elif current and not centre and not guides:
            shape = loftjoin.uneven(self, obj, ps)
        if shape is not None:
            loftjoin.note(obj, shape, ps)
            return shape
        hold = loftends.hold(self, obj, ps) if centre or guides else None
        if centre:
            shape = None
            try:
                shape = centerline_loft(ps, centre[0], getattr(obj, "Sections", 12) or 12, hold=hold, guides=guides,
                                        influence=getattr(obj, "GuideInfluence", None) or "Global",
                                        started=bool(getattr(obj, "Connectors", None)), steady=current)
            except Exception as _fw_err:
                if (hold is not None or guides) and isinstance(_fw_err, ValueError):
                    raise           # a pick or a setting that can't be used: the page says which
                _fw_log("surfacepms.py:centerline_loft", _fw_err)
            if shape is None:
                if hold is not None or guides:
                    raise ValueError("A centerline with %s needs closed profiles with the same number of edges."
                                     % ("end constraints" if hold is not None else "guide curves"))
                maker = Part.BRepOffsetAPI.MakePipeShell(centre[0])
                for p in ps if getattr(obj, "Connectors", None) else loftends.fitted(ps):
                    maker.add(p, False, False)
                maker.build()
                shape = maker.shape()
        elif guides:
            from . import guidegrid, guideloft
            rules = guide_rules(obj, guides)
            shape = guideloft.skin(obj, ps, guides, rules, lambda steady: guided_loft(
                ps, guides, bool(obj.Close), influence=getattr(obj, "GuideInfluence", "Global"), tangency=rules, hold=hold,
                old=not getattr(obj, "FwGuideRuns", False), steady=steady), smooth=lambda: guidegrid.skin(
                    self, obj, ps, guides, getattr(obj, "GuideInfluence", None), rules, bool(obj.MergeTangent)))
            watch_width(obj, ps, guides, shape, bool(obj.Close))
        else:
            if obj.MergeTangent:        # SolidWorks: tangent profile segments loft as one face
                ps = [merge_tangent_chains(p) for p in ps]
            shape = self._held_loft(obj, ps)
            if shape is None and getattr(obj, "NaturalEnds", False):
                shape = loftends.through(self, obj, ps)     # the solid Loft, three or more profiles
            if shape is not None:
                loftjoin.note(obj, shape, ps)
                if obj.MergeTangent:
                    try:
                        shape = shape.removeSplitter()
                    except Exception as _fw_err:
                        _fw_log("surfacepms.py:1169", _fw_err)
                return shape
            start = self._constraint(obj, "Start", ps[0], ps[1])
            end = self._constraint(obj, "End", ps[-1], ps[-2])
            sections = ps[:1] + ([start] if start else []) + ps[1:-1] + ([end] if end else []) + ps[-1:]
            shape = None
            if getattr(obj, "Connectors", None) and not start and not end and connector_chains_on():
                chains = connector_chains(sections, obj.Connectors)
                if chains is not None:
                    shape = chain_loft(sections, chains, bool(obj.Close))
            if shape is None and getattr(obj, "Connectors", None):
                shape = connected_loft(sections, bool(obj.Close))
                if shape is None:       # profiles with different numbers of edges
                    chains = connector_chains(sections, obj.Connectors, least=1)
                    if chains is not None:
                        shape = chain_loft(sections, chains, bool(obj.Close))
            if shape is None:
                shape = Part.makeLoft(sections, False, False, bool(obj.Close))
        loftjoin.note(obj, shape, ps)
        if obj.MicroTolerance:
            try:
                shape = shape.copy()
                shape.fixTolerance(1e-7)        # small details keep their own edges
            except Exception as _fw_err:
                _fw_log("surfacepms.py:1185", _fw_err)
        if obj.MergeTangent:
            try:
                shape = shape.removeSplitter()
            except Exception as _fw_err:
                _fw_log("surfacepms.py:1190", _fw_err)
        return shape

    def _face_way(self, obj, end, c, cn):
        """Tangency/Curvature To Face: the way the face beside the end profile carries on past it
        (the profile an edge of a face or surface; with two faces there, the one the loft goes on
        from)."""
        picks = items(obj.Profiles)
        src, sub = picks[0] if end == "Start" else picks[-1]
        if _kind(sub) == "Face":
            f = _shape(src, sub)
            n = V(f.normalAt(*f.Surface.parameter(f.CenterOfMass)))
            return n if n.dot(cn - c) >= 0 else -n
        if _kind(sub) != "Edge":
            raise ValueError("The %s profile must be an edge of a face for %s." % (end.lower(), getattr(obj, end + "Constraint")))
        from .surfacefeatures import _out_at
        edge = _shape(src, sub)
        t = (edge.FirstParameter + edge.LastParameter) / 2.0
        ways = []
        for f in _whole(src).Faces:
            if any(e.isSame(edge) for e in f.Edges):
                try:
                    ways.append(V(_out_at(f, edge, t)))
                except Exception as _fw_err:
                    _fw_log("surfacepms.py:1215", _fw_err)
        if not ways:
            raise ValueError("The %s profile is not an edge of a face." % end.lower())
        n = max(ways, key=lambda w: w.dot(cn - c))
        n.normalize()
        return n

    HANDLE = {"Tangency To Face": 0.4, "Curvature To Face": 0.6, "Normal To Profile": 0.4, "Direction Vector": 0.4}

    def _held_loft(self, obj, ps, m=40):
        """Two profiles (both open or both closed) with a Start/End constraint: a surface that leaves each constrained profile
        exactly along the constraint (SolidWorks: Tangency To Face is tangent to the face all along the
        edge), built as a cubic across the profiles whose second and third rows of poles are the profile
        points pushed along the direction at each point. None: not this case (the helper section does it)."""
        if len(ps) != 2 or obj.Close or getattr(obj, "Connectors", None):
            return None
        kinds = [getattr(obj, e + "Constraint") for e in ("Start", "End")]
        if all(k in ("None", "Default") for k in kinds):
            return None
        a, b = ps
        if isinstance(a, Part.Vertex) or isinstance(b, Part.Vertex) or a.isClosed() != b.isClosed():
            return None
        shut = a.isClosed()
        if shut and not held_closed_ok(a, b, kinds):
            return self._held_by_edges(obj, a, b, kinds)
        if shut:
            first, second = loftends.level([a, b])
            b = loftends.matched(b, a, second, first)
        best = None
        for count in (m, m * 2, m * 4, m * 8):     # finer until the loft's ends lie on the profiles (so it knits)
            shape = self._held_build(obj, a, b, kinds, shut, count)
            off = _end_offset(shape, a, b)
            if best is None or off < best[0]:
                best = (off, shape)
            if off < 1e-6:
                break
        return best[1]

    def _held_by_edges(self, obj, a, b, kinds, n=16):
        """Closed profiles with corners (two squares) and Normal To Profile, a direction vector or To
        Face at an end: one held cubic patch per pair of matching edges, so the loft leaves each
        profile exactly along the constraint and the corners stay corners (the helper section left it
        a few degrees off). None when the profiles' edges do not pair up."""
        if any(k not in ("None", "Default", "Tangency To Face", "Curvature To Face", "Normal To Profile",
                         "Direction Vector") for k in kinds):
            return None
        from .boundarysurface import _edge_runs, _lined_runs
        try:
            ra, rb = _edge_runs(a, n), _edge_runs(b, n)
        except Exception:
            return None
        if len(ra) != len(rb) or len(ra) < 2:
            return None
        rb = _lined_runs(ra, rb)
        ca, cb = _centre(a), _centre(b)
        gap = (cb - ca).Length
        flat = {}
        for end, wire, here, there, kind in (("Start", a, ca, cb, kinds[0]), ("End", b, cb, ca, kinds[1])):
            if kind in ("Normal To Profile", "Direction Vector"):
                whole = wire.discretize(Number=4 * n)
                flat[end] = self._ways(obj, end, kind, whole, here, there)[0]
        faces = []
        for ea, eb in zip(ra, rb):
            rows = []
            for end, pts, other, kind in (("Start", ea, eb, kinds[0]), ("End", eb, ea, kinds[1])):
                if kind in ("None", "Default"):
                    rows.append([p + (q - p) * (1.0 / 3.0) for p, q in zip(pts, other)])
                    continue
                here, there = (ca, cb) if end == "Start" else (cb, ca)
                ways = [flat[end]] * len(pts) if end in flat else self._ways(obj, end, kind, pts, here, there)
                ways = self._drafted(obj, end, kind, ways, pts, here)
                sign = -1.0 if getattr(obj, end + "Reverse") else 1.0
                handle = gap * self.HANDLE.get(kind, 0.4)
                each = point_lengths(obj, end, a if end == "Start" else b, pts)
                rows.append([p + w * (sign * handle * max(k, 1e-6)) for p, w, k in zip(pts, ways, each)])
            faces.append(held_surface(ea, rows[0], rows[1], eb, False).Faces[0])
        shell = Part.Shell(faces)
        try:
            shell.sewShape()
        except Exception as _fw_err:
            _fw_log("surfacepms.py:held_by_edges", _fw_err)
        return shell

    def _held_build(self, obj, a, b, kinds, shut, m):
        pa, pb = held_points(a, b, m)
        ca, cb = _centre(a), _centre(b)
        gap = (cb - ca).Length
        rows1, rows2 = [], []
        for end, pts, other, kind, out in (("Start", pa, pb, kinds[0], rows1), ("End", pb, pa, kinds[1], rows2)):
            if kind in ("None", "Default"):
                out.extend(p + (q - p) * (1.0 / 3.0) for p, q in zip(pts, other))
                continue
            here, there = (ca, cb) if end == "Start" else (cb, ca)
            ways = self._drafted(obj, end, kind, self._ways(obj, end, kind, pts, here, there), pts, here)
            sign = -1.0 if getattr(obj, end + "Reverse") else 1.0
            handle = gap * self.HANDLE.get(kind, 0.4)
            each = point_lengths(obj, end, a if end == "Start" else b, pts)
            out.extend(p + w * (sign * handle * max(k, 1e-6)) for p, w, k in zip(pts, ways, each))
        return held_surface(pa, rows1, rows2, pb, shut)

    def _drafted(self, obj, end, kind, ways, pts, centre):
        """Draft angle (Normal To Profile, Direction Vector): each direction tilted by the angle, away from the
        profile's centre (towards it with Reverse draft), so the loft leaves the profile at exactly that angle."""
        if kind not in ("Normal To Profile", "Direction Vector"):
            return ways
        a = math.radians(getattr(obj, end + "Draft").Value)
        if not a:
            return ways
        if getattr(obj, end + "DraftReverse"):
            a = -a
        out = []
        for w, p in zip(ways, pts):
            r = p - centre
            r = r - w * r.dot(w)
            if r.Length < 1e-9:
                out.append(w)
                continue
            r.normalize()
            v = w * math.cos(a) + r * math.sin(a)
            out.append(v * (1.0 / math.cos(a)))       # the same rise along the direction, plus the draft's spread
        return out

    def _ways(self, obj, end, kind, pts, here, there):
        """The unit direction the loft leaves the profile with, at each of its points."""
        if kind == "Normal To Profile" or kind == "Direction Vector":
            if kind == "Normal To Profile":
                try:
                    plane = Part.Wire([Part.LineSegment(p, q).toShape() for p, q in zip(pts, pts[1:])]).findPlane()
                except Exception:
                    plane = None
                if plane is None:
                    raise ValueError("The %s profile is not flat: use a direction vector." % end.lower())
                n = V(plane.Axis)
            else:
                picked = line_of(getattr(obj, end + "Vector"))
                if picked is None:
                    raise ValueError("Pick the %s direction vector: a line, edge, face or plane." % end.lower())
                n = V(picked[1])
            n.normalize()
            if n.dot(there - here) < 0:
                n = -n
            return [n] * len(pts)
        picks = items(obj.Profiles)
        src, sub = picks[0] if end == "Start" else picks[-1]
        if _kind(sub) == "Face":
            f = _shape(src, sub)
            out = []
            for p in pts:
                n = V(f.normalAt(*f.Surface.parameter(p)))
                out.append(n if n.dot(there - here) >= 0 else -n)
            return out
        sizes = list(getattr(obj, "ProfileGroups", None) or [])
        group = []
        if sizes:
            k = sizes[0] if end == "Start" else sizes[-1]
            group = picks[:k] if end == "Start" else picks[-k:]
        group = group or [(src, sub)]
        edges = [(o, _shape(o, s)) for o, s in group if _kind(s) == "Edge"]
        if not edges:
            raise ValueError("The %s profile must be an edge of a face for %s." % (end.lower(), kind))
        from .surfacefeatures import _out_at
        out = []
        for p in pts:
            o, e = min(edges, key=lambda oe: oe[1].distToShape(Part.Vertex(p))[0])
            t = e.Curve.parameter(p)
            t = min(max(t, e.FirstParameter), e.LastParameter)
            cands = []
            for f in _whole(o).Faces:
                if any(g.isSame(e) for g in f.Edges):
                    try:
                        cands.append(V(_out_at(f, e, t)))
                    except Exception as _fw_err:
                        _fw_log("surfacepms.py:1318", _fw_err)
            if not cands:
                raise ValueError("The %s profile is not an edge of a face." % end.lower())
            w = max(cands, key=lambda c: c.dot(there - here))
            w.normalize()
            out.append(w)
        return out

    def _constraint(self, obj, end, p, nxt):
        """A helper section just off the end profile that makes the loft leave it along the constraint's
        direction (Normal To Profile or the picked vector), flared by the draft angle; the tangent length sets
        how far the direction holds."""
        kind = getattr(obj, end + "Constraint")
        if kind in ("None", "Default") or obj.Close:
            return None
        if isinstance(p, Part.Vertex):
            raise ValueError("A point at the %s can't take a constraint." % end.lower())
        c, cn = _centre(p), _centre(nxt)
        if kind == "Normal To Profile":
            plane = p.findPlane()
            if plane is None:
                raise ValueError("The %s profile is not flat: use a direction vector." % end.lower())
            n = V(plane.Axis).normalize()
            if n.dot(cn - c) < 0:
                n = -n
        elif kind in ("Tangency To Face", "Curvature To Face"):
            n = self._face_way(obj, end, c, cn)
        else:
            picked = line_of(getattr(obj, end + "Vector"))
            if picked is None:
                raise ValueError("Pick the %s direction vector: a line, edge, face or plane." % end.lower())
            n = V(picked[1]).normalize()
        if getattr(obj, end + "Reverse"):
            n = -n
        length = getattr(obj, end + "Length")
        if kind == "Curvature To Face":
            length *= 2.0       # the face's direction held further, so the loft keeps bending with it
        if length <= 0:
            return None
        step = (cn - c).Length * 0.2 * length
        helper = p.translated(n * step)
        draft = getattr(obj, end + "Draft").Value
        if draft and p.isClosed():
            grow = step * math.tan(math.radians(draft)) * (-1 if getattr(obj, end + "DraftReverse") else 1)
            helper = helper.makeOffset2D(grow, 2, False, False)   # corners stay corners, so the edges still pair up
        own = segment_lengths(obj, end, p)
        if own is not None:
            # Apply to all off (SolidWorks): each segment leaves the profile as far as its own tangent length;
            # the helper's corners take the mean of the two segments they join, so it stays one wire
            unit = (cn - c).Length * 0.2 * (2.0 if kind == "Curvature To Face" else 1.0)
            base = helper.translated(n * -step)
            helper = _sheared(base, n, unit, own)
        return helper


def _segments(profile):
    """The profile's segments in the order the Apply to all table numbers them."""
    try:
        return Part.Wire(profile.Edges).OrderedEdges
    except Exception:
        return list(getattr(profile, "Edges", []))


def point_lengths(obj, end, profile, pts):
    """The tangent length at each point of the end profile: the end's one length (Apply to all), or the
    length of the segment the point lies on, the mean of the two at a corner."""
    whole = float(getattr(obj, end + "Length"))
    own = segment_lengths(obj, end, profile)
    if own is None:
        return [whole] * len(pts)
    segs = _segments(profile)
    out = []
    for p in pts:
        v = Part.Vertex(p)
        near = []
        for i, e in enumerate(segs):
            try:
                if e.distToShape(v)[0] < 1e-4:
                    near.append(own[i])
            except Exception as _fw_err:
                _fw_log("surfacepms.py:point_lengths", _fw_err)
        out.append(sum(near) / len(near) if near else whole)
    return out


def segment_lengths(obj, end, profile):
    """The end's tangent length per segment of its profile when Apply to all is off (missing ones take
    the end's tangent length); None when Apply to all is on or the profile has one segment."""
    if getattr(obj, end + "ApplyAll", True):
        return None
    count = len(_segments(profile)) if not isinstance(profile, Part.Vertex) else 0
    if count < 2:
        return None
    given = list(getattr(obj, end + "Lengths", []) or [])
    whole = float(getattr(obj, end + "Length"))
    return [float(given[i]) if i < len(given) else whole for i in range(count)]


def _sheared(wire, n, unit, lengths):
    """wire moved along n, each segment by its own length (x unit), corners by the mean of the two
    segments that meet there; curved segments are resampled so they bend from one corner's move to the
    other's."""
    w = Part.Wire(Part.__sortEdges__(wire.Edges)) if hasattr(Part, "__sortEdges__") else Part.Wire(wire.Edges)
    edges, verts = w.OrderedEdges, [v.Point for v in w.OrderedVertexes]
    k, closed = len(edges), w.isClosed()
    if closed and len(verts) == k:
        verts = verts + [verts[0]]
    corner = []
    for i in range(k + 1):
        before = lengths[(i - 1) % k] if (i > 0 or closed) else lengths[0]
        after = lengths[i % k] if (i < k or closed) else lengths[k - 1]
        corner.append(0.5 * (before + after) * unit)
    out = []
    for i, e in enumerate(edges):
        p0, p1, a, b = verts[i], verts[i + 1], corner[i], corner[i + 1]
        if isinstance(e.Curve, Part.Line):
            out.append(Part.LineSegment(p0 + n * a, p1 + n * b).toShape())
            continue
        f0, f1 = e.FirstParameter, e.LastParameter
        forward = (e.valueAt(f0) - p0).Length <= (e.valueAt(f1) - p0).Length
        pts = []
        for j in range(25):
            t = j / 24.0
            at = e.valueAt(f0 + (f1 - f0) * (t if forward else 1.0 - t))
            pts.append(at + n * (a * (1 - t) + b * t))
        pts[0], pts[-1] = p0 + n * a, p1 + n * b
        bs = Part.BSplineCurve()
        bs.interpolate(pts)
        out.append(bs.toShape())
    return Part.Wire(out)


def _resample(wire, start, m):
    """m points along the wire; a closed wire's list starts at start (the point nearest the guide)."""
    if not wire.isClosed():
        return wire.discretize(Number=m)
    pts = wire.discretize(Number=m + 1)[:-1]
    i = min(range(len(pts)), key=lambda k: (pts[k] - start).Length)
    pts = pts[i:] + pts[:i]
    pts[0] = start
    return pts


def _winding(pts, c, t):
    return sum((a - c).cross(b - c).dot(t) for a, b in zip(pts, pts[1:] + pts[:1]))


def _interp(pts, closed, tans=None):
    bs = Part.BSplineCurve()
    if tans:
        bs.interpolate(Points=pts, PeriodicFlag=closed, Tangents=[tans.get(i, V()) for i in range(len(pts))],
                       TangentFlags=[i in tans for i in range(len(pts))])
    else:
        bs.interpolate(pts, PeriodicFlag=closed)
    return Part.Wire(bs.toShape())


GUIDE_TANGENCY = ("None", "Normal To Profile", "Direction Vector", "Tangency To Face")
GUIDE_TANGENCY_OPTION = "FwLoftGuideTangency"


def guide_tangency_on():
    """Loft Guide tangency type per guide curve (SolidWorks). On unless the FreeWorks parameter
    FwLoftGuideTangency is off."""
    try:
        from . import paths
        return paths.params().GetBool(GUIDE_TANGENCY_OPTION, True)
    except Exception:
        return True


def guide_plane_normal(guide):
    """The normal of the plane a guide curve lies in (Normal To Profile), or None when it is not flat."""
    try:
        plane = guide.findPlane()
    except Exception:
        plane = None
    if plane is None:
        return None
    return V(plane.Axis)


def guide_faces(guide, links):
    """The model faces a guide curve is an edge of (Tangency To Face): the faces beside the picked edges
    that lie along this guide."""
    out = []
    for obj, sub in items(links):
        if _kind(sub) != "Edge":
            continue
        try:
            shape = _whole(obj)
            edge = shape.getElement(sub)
        except Exception:
            continue
        if guide.distToShape(Part.Vertex(edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)))[0] > 1e-6:
            continue
        for f in shape.ancestorsOfType(edge, Part.Face):
            if not any(f.isSame(g) for g in out):
                out.append(f)
    return out


GUIDE_SLOTS = 4


def guide_rules(obj, guides):
    """[rule or None per guide] from a loft's Guide k tangency type properties (Lofted Surface), None
    when the option is off or no guide asks for one."""
    if not guide_tangency_on():
        return None
    rules, vector = [], None
    for k, g in enumerate(guides, 1):
        kind = getattr(obj, "Guide%dTangency" % k, "None") if k <= GUIDE_SLOTS else "None"
        if kind == "Normal To Profile":
            n = guide_plane_normal(g)
            if n is None:
                raise ValueError("Guide %d is not flat: Normal To Profile needs a guide curve in a plane." % k)
            rules.append(("vector", n))
        elif kind == "Direction Vector":
            if vector is None:
                shapes = [_shape(o, s) for o, s in items(getattr(obj, "GuideVector", None))]
                if shapes and shapes[0].Faces:
                    f = shapes[0].Faces[0]
                    vector = V(f.normalAt(*f.Surface.parameter(f.CenterOfMass)))
                elif shapes and shapes[0].Edges:
                    e = shapes[0].Edges[0]
                    vector = V(e.tangentAt(e.FirstParameter))
                else:
                    raise ValueError("Pick the direction vector for the guide tangency (an edge or a flat face).")
            rules.append(("vector", vector))
        elif kind == "Tangency To Face":
            faces = guide_faces(g, obj.Guides)
            if not faces:
                raise ValueError("Guide %d is not an edge of a face: Tangency To Face needs a model edge as the guide." % k)
            rules.append(("faces", faces))
        else:
            rules.append(None)
    return rules if any(r is not None for r in rules) else None


def _section_tangent(rule, q, t, approx):
    """The way a section crossing a guide at q (its plane square to t) must run there, for a guide
    tangency rule: ("vector", v) the projection of v (Direction Vector, Normal To Profile), ("faces",
    [faces]) along the face beside the guide (Tangency To Face). Signed as approx (the section's own
    way there); None when the rule gives no way."""
    kind, data = rule
    if kind == "vector":
        w = V(data) - t * V(data).dot(t)
    else:
        best = None
        a = V(approx)
        if a.Length > 1e-12:
            a.normalize()
        for f in data:
            try:
                u, v = f.Surface.parameter(q)
                n = V(f.normalAt(u, v))
            except Exception:
                continue
            w0 = t.cross(n)
            if w0.Length < 1e-9:
                continue
            w0.normalize()
            score = abs(w0.dot(a))
            if best is None or score > best[0]:
                best = (score, w0)
        w = best[1] if best else V()
    if w.Length < 1e-9:
        return None
    w.normalize()
    return w * -1 if w.dot(approx) < 0 else w


SQUARE = 1e-3       # a side of a profile that runs less than this along the direction it is held to has no way of its own along it
_by_chance = []     # not empty: such a side goes the way the last digits say, as in builds up to 0.6.0
_tied = []          # not empty: a side of this loft had none


def _held_way(rule, q, t, way, other=None):
    """_section_tangent for a section that runs this way at its guide. Where that is square to the direction it is held to, it
    goes on as on the other side of the guide (other: the way it runs there), or else along the direction itself."""
    want = _section_tangent(rule, q, t, way)
    if want is None or abs(want.dot(way)) > SQUARE * way.Length:
        return want
    _tied.append(True)
    if _by_chance:
        return want
    if other is None or abs(want.dot(other)) <= SQUARE * other.Length:
        other = _section_tangent(rule, q, t, V()) or want
    return want * -1 if want.dot(other) < 0 else want


def _chosen_by_chance(make):
    """What make() gives as older builds made it."""
    _by_chance.append(True)
    try:
        return make()
    finally:
        _by_chance.pop()


def _measures(shape):
    """What stays of a shape wherever it stands."""
    middle = shape.CenterOfMass
    return [shape.Area, shape.Length] + [(v.Point - middle).Length for v in shape.Vertexes]


def _way_at(pc, i):
    """The way a point list runs at index i (from its neighbours)."""
    if len(pc) < 2:
        return V()
    if i <= 0:
        return pc[1] - pc[0]
    if i >= len(pc) - 1:
        return pc[-1] - pc[-2]
    return pc[i + 1] - pc[i - 1]


def _stops(profile, pts, marks, influence):
    """Indexes of pts where a guide's pull ends: the other guides, the profile's sharp corners or its edge ends."""
    if influence == "To Next Guide":
        return set(marks)
    found = set()
    edges = profile.Edges if hasattr(profile, "Edges") else []
    for v in profile.Vertexes:
        if influence == "To Next Sharp":
            touching = [e for e in edges if any(v.isSame(x) for x in e.Vertexes)]
            if len(touching) == 2:
                try:
                    t = [e.tangentAt(e.Curve.parameter(v.Point)).normalize() for e in touching]
                    if abs(t[0].dot(t[1])) > math.cos(math.radians(10)):
                        continue        # smooth join: not a sharp corner
                except Exception as _fw_err:
                    _fw_log("surfacepms.py:1402", _fw_err)
        found.add(min(range(len(pts)), key=lambda k: (pts[k] - v.Point).Length))
    return found


def _weights(n, marks, stops, closed):
    """How much of the guides' pull each of n points takes: 1 at a guide, falling to 0 at the next stop
    each way along the profile (1 all the way when there is no stop that way)."""
    w = [0.0] * n
    for g in marks:
        w[g] = 1.0
        for step in (1, -1):
            path, stop = [], None
            for d in range(1, n):
                j = g + step * d
                if not closed and not 0 <= j < n:
                    break
                path.append(j % n)
                if j % n in stops and j % n != g:
                    stop = d
                    break
            for d, idx in enumerate(path, 1):
                w[idx] = max(w[idx], 1.0 if stop is None else 1.0 - d / float(stop))
    return w


def _pulls(pts, marks, profile, influence, closed):
    """How much of each guide's own pull each of the points takes, a row per guide: all of it at the guide, fading
    smoothly to none at the next guide, sharp corner or edge end (guideloft)."""
    stops = set(marks) | (set() if influence == "Global" else _stops(profile, pts, marks, influence))
    return [[w * w * (3.0 - 2.0 * w) for w in _weights(len(pts), [mark], stops, closed)] for mark in marks]


def _guide_runs(obj):
    """Open profiles of a guided loft are turned to run the same way, and two guides hold them all along (hidden
    FwGuideRuns). A loft made by an older version keeps its shape until it is edited. True when that can change it now."""
    if not hasattr(obj, "FwGuideRuns"):
        obj.addProperty("App::PropertyBool", "FwGuideRuns", "SWStyle", "", 4)
    obj.FwGuideRuns = True
    from . import guideloft
    return guideloft.renew(obj)


def _runs_against(a, p, guides):
    """True when open profile p runs the opposite way to open profile a, judged by where the guides cross each
    one; guides that cross both at the middle leave it to the chords."""
    pa, pp = a.discretize(Number=49), p.discretize(Number=49)
    same = against = 0
    for g in guides:
        ia, ip = (min(range(49), key=lambda k: (pts[k] - g.distToShape(w)[1][0][1]).Length)
                  for pts, w in ((pa, a), (pp, p)))
        same += abs(ip - ia)
        against += abs(48 - ip - ia)
    if same != against:
        return against < same
    return (pa[-1] - pa[0]).dot(pp[-1] - pp[0]) < 0


def _same_way(ps, guides):
    """Open profiles of a guided loft turned to run the way the one before runs. An edge and a sketch line often
    run opposite ways, and sections blended between them then pinch to a point."""
    out = [ps[0]]
    for p in ps[1:]:
        a = out[-1]
        if not any(isinstance(w, Part.Vertex) or w.isClosed() for w in (a, p)) and _runs_against(a, p, guides):
            p = Part.Wire([e.reversed() for e in reversed(p.OrderedEdges)])
        out.append(p)
    return out


_wide = {}      # the lofts that came out much wider or thinner than their profiles: {(document, name): what the page says}


def watch_width(obj, ps=(), guides=(), skin=None, close=False):
    """Remembers whether this loft came out much wider than its profiles and its two guides (_plane_map throws a section
    far out when they are nearly, but not exactly, opposite each other). Without a skin: forgets it. It never changes
    or refuses the loft; only its page tells (width_warning)."""
    try:
        key = obj.Document.Name, obj.Name
        _wide.pop(key, None)
        if skin is not None and len(guides) > 1 and _much_wider(ps, guides[:2], skin, close,
                                                                        getattr(obj, "FwGuideRule", False)):
            _wide[key] = ("This loft is much wider than its profiles and guide curves. Put the two guide curves exactly "
                          "opposite each other, or use one guide curve.")
    except Exception as _fw_err:
        _fw_log("surfacepms.py:watch_width", _fw_err)


def _tell_thin(obj, ps, one, two):
    """Remembers for the page that this closed loft gets thin between two of its profiles."""
    names = getattr(obj, "ProfileNames", None) or [source.Label for source, _subs in obj.Profiles]
    between = "%s and %s" % (names[one], names[two]) if len(names) == len(ps) else "two of its profiles"
    _wide[obj.Document.Name, obj.Name] = ("This loft gets thin between %s, which stand far round from each other. Add a profile "
                                          "between them, or a closed centerline." % between)


def width_warning(obj):
    return _wide.get((obj.Document.Name, obj.Name), "")


def _much_wider(ps, guides, skin, close, steady=False):
    """True when the skin goes 15 % further from the line through the profiles' centres than any profile or guide.
    Guides exactly opposite each other scale the sections evenly, which may well be wanted; steady: nearly opposite ones
    do too (_plane_map)."""
    if not all(isinstance(p, Part.Wire) and p.isClosed() for p in ps):
        return False
    centres = [_centre(p) for p in ps]
    reach = [[(g.distToShape(p)[1][0][1] - c) for g in guides] for p, c in zip(ps, centres)]
    if all(a.dot(b) < 0 and a.cross(b).Length < (0.5 if steady else 1e-6) * a.Length * b.Length
           for a, b in reach):
        return False
    corner = [max((q - c).Length for q in p.discretize(Number=48)) for p, c in zip(ps, centres)]
    ends = list(range(len(ps))) + ([0] if close else [])
    legs = [(centres[i], centres[j], i, j) for i, j in zip(ends, ends[1:])]

    def away(q):
        """(how far q is from the line through the centres, where along its leg, the leg)"""
        best = None
        for leg in legs:
            way = leg[1] - leg[0]
            t = (q - leg[0]).dot(way) / max(way.dot(way), 1e-12)
            d = (q - leg[0] - way * min(1.0, max(0.0, t))).Length
            if best is None or d < best[0]:
                best = d, t, leg
        return best
    # A guide that bulges takes the whole section with it, also a corner that no guide touches: two guides on
    # neighbouring sides of a rectangle put its corner further out than either of them, and that is right.
    limit = max(corner)
    for n, g in enumerate(guides):
        for d, t, (_a, _b, i, j) in map(away, g.discretize(Number=60)):
            if -1e-6 <= t <= 1.0 + 1e-6:
                straight = reach[i][n].Length * (1.0 - t) + reach[j][n].Length * t      # a guide that does not bulge
                limit = max(limit, d, (corner[i] * (1.0 - t) + corner[j] * t) * d / max(straight, 1e-9))
    steps = max(4, min(16, int((6000.0 / max(1, len(skin.Faces))) ** 0.5)))      # many faces: fewer points on each
    for f in skin.Faces:
        u0, u1, v0, v1 = f.ParameterRange
        if any(away(f.valueAt(u0 + (u1 - u0) * i / steps, v0 + (v1 - v0) * j / steps))[0] > 1.15 * limit
               for i in range(steps + 1) for j in range(steps + 1)):
            return True
    return False


def guided_loft(ps, guides, close=False, per=12, m=48, influence="Global", tangency=None, hold=None,
                old=False, steady=False):
    """A loft held to guide curves (see _guided_loft). OCC's loft can fail when the resampled points land
    exactly on a profile's corners (a square with a guide at an edge's middle, 48 points: "BRep_API: command
    not done"): it is tried again with a few other point counts before giving up (features/166)."""
    error = None
    for count in (m, m + 1, m + 3, 2 * m + 1):
        try:
            return _guided_loft(ps, guides, close, per, count, influence, tangency, hold, old, steady)
        except ValueError:
            raise
        except Exception as e:
            error = e
    raise error


def _pieces(wire, hits):
    """A closed profile as pieces [(edge, u0, u1)] in order round the loop from hits[0], split where each
    guide crosses it, or None when that cannot be done (an open or self-touching profile)."""
    if not wire.isClosed():
        return None
    edges = Part.Wire(wire.Edges).OrderedEdges if not isinstance(wire, Part.Wire) else wire.OrderedEdges
    loop = []
    here = None
    for e in edges:
        a, b = e.valueAt(e.FirstParameter), e.valueAt(e.LastParameter)
        if here is None:
            nxt = edges[1] if len(edges) > 1 else e
            ends = [nxt.valueAt(nxt.FirstParameter), nxt.valueAt(nxt.LastParameter)]
            forward = min((b - q).Length for q in ends) <= min((a - q).Length for q in ends)
        else:
            forward = (a - here).Length <= (b - here).Length
        u0, u1 = (e.FirstParameter, e.LastParameter) if forward else (e.LastParameter, e.FirstParameter)
        loop.append((e, u0, u1))
        here = e.valueAt(u1)
    # split every piece at the hits on it
    for h in hits:
        for i, (e, u0, u1) in enumerate(loop):
            if e.distToShape(Part.Vertex(h))[0] > 1e-6:
                continue
            u = e.Curve.parameter(h)
            lo, hi = min(u0, u1), max(u0, u1)
            if not (lo - 1e-9 <= u <= hi + 1e-9):
                continue
            if (e.valueAt(u0) - h).Length < 1e-6 or (e.valueAt(u1) - h).Length < 1e-6:
                break           # on a corner already
            loop[i:i + 1] = [(e, u0, u), (e, u, u1)]
            break
        else:
            return None
    start = min(range(len(loop)), key=lambda i: (loop[i][0].valueAt(loop[i][1]) - hits[0]).Length)
    if (loop[start][0].valueAt(loop[start][1]) - hits[0]).Length > 1e-6:
        return None
    # start at the beginning of the profile edge the first guide crosses (its pieces stay together)
    size = len(loop)
    for _step in range(size):
        prev = (start - 1) % size
        if not _same_edge(loop[prev], loop[start]):
            break
        start = prev
    return loop[start:] + loop[:start]


def _same_edge(a, b):
    """Two pieces of one profile edge that meet (a ends where b starts)."""
    return a[0].isSame(b[0]) and abs(a[2] - b[1]) < 1e-9


def _reversed_pieces(loop, hit):
    out = [(e, u1, u0) for e, u0, u1 in reversed(loop)]
    start = min(range(len(out)), key=lambda i: (out[i][0].valueAt(out[i][1]) - hit).Length)
    for _step in range(len(out)):
        prev = (start - 1) % len(out)
        if not _same_edge(out[prev], out[start]):
            break
        start = prev
    return out[start:] + out[:start]


def _groups(loop):
    """[[piece index, ...]]: the pieces of each profile edge, in order."""
    out = []
    for i, pc in enumerate(loop):
        if out and _same_edge(loop[out[-1][-1]], pc):
            out[-1].append(i)
        else:
            out.append([i])
    return out


def _piece_points(piece, q):
    e, u0, u1 = piece
    if abs(u1 - u0) < 1e-12:
        return [e.valueAt(u0)] * q
    lo, hi = min(u0, u1), max(u0, u1)
    pts = e.Curve.toShape(lo, hi).discretize(Number=q)
    if (pts[0] - e.valueAt(u0)).Length > (pts[-1] - e.valueAt(u0)).Length:
        pts = pts[::-1]
    pts[0], pts[-1] = e.valueAt(u0), e.valueAt(u1)
    return pts


def _piece_edge(piece):
    e, u0, u1 = piece
    lo, hi = min(u0, u1), max(u0, u1)
    return e.Curve.toShape(lo, hi)


def _straight(piece):
    return type(piece[0].Curve).__name__ in ("Line", "LineSegment")


def _guided_loft_pieces(ps, guides, close, per, m, influence="Global", tangency=None, hold=None, steady=False):
    """_guided_loft keeping each profile's edges: corresponding edges of the profiles (split where the guides
    cross them) are blended and mapped piece by piece, so the sections keep the profile's corners and straight
    sides, and the loft has one face per edge, its edges along the guides. One closed BSpline per section
    rounded a square's corners into a wavy 76-pole face that no Shell could offset (Engine Cover, 11-20)."""
    centres = [_centre(p) for p in ps]
    run = centres[-1] - centres[0]
    run = run.normalize() if run.Length > 1e-9 else V(0, 0, 1)
    loops = []
    for p in ps:
        hits = []
        for g in guides:
            d, pairs, _i = g.distToShape(p)
            if d > 1e-3:
                raise ValueError("Each guide curve must cross every profile.")
            hits.append(pairs[0][1])
        wire = p.Wires[0] if hasattr(p, "Wires") and len(p.Wires) == 1 else None
        loop = _pieces(wire, hits) if wire is not None else None
        if loop is None:
            return None
        loops.append((loop, hits))
    n = len(loops[0][0])
    if any(len(l) != n for l, _h in loops):
        return None
    # the same winding as the first profile
    first = [l[1] for l in loops[0][0]]

    def winding(loop, c):
        pts = [e.valueAt(u0) for e, u0, _u1 in loop]
        mids = [e.valueAt((u0 + u1) / 2.0) for e, u0, u1 in loop]
        ring = [q for pair in zip(pts, mids) for q in pair]
        return _winding(ring, c, run)
    w0 = winding(loops[0][0], centres[0])
    for k in range(1, len(loops)):
        if winding(loops[k][0], centres[k]) * w0 < 0:
            loops[k] = (_reversed_pieces(loops[k][0], loops[k][1][0]), loops[k][1])
    groups = _groups(loops[0][0])
    if any(_groups(l) != groups for l, _h in loops):
        return None
    # guide marks: the piece starting at each guide's hit
    marks = []
    for j, h in enumerate(loops[0][1]):
        idx = min(range(n), key=lambda i: (loops[0][0][i][0].valueAt(loops[0][0][i][1]) - h).Length)
        marks.append(idx)
    qs = [max(4, max(int(math.ceil(m * _piece_edge(l[0][i]).Length / max(1e-9, sum(_piece_edge(x).Length for x in l[0]))))
                     for l in loops) + 1) for i in range(n)]
    samples = [[_piece_points(l[0][i], qs[i]) for i in range(n)] for l in loops]
    straight = [all(_straight(l[0][i]) for l in loops) for i in range(n)]
    weights = close_by = None
    flat, start = [], []
    for pc in samples[0]:
        start.append(len(flat))
        flat.extend(pc[:-1])
    flat_marks = [start[idx] for idx in marks]

    def by_piece(wflat):
        """A value per point round the loop as rows, one per piece (its last point is the next one's first)."""
        out = []
        for j, pc in enumerate(samples[0]):
            row = [wflat[start[j] + k] for k in range(len(pc) - 1)]
            row.append(wflat[start[(j + 1) % n]])
            out.append(row)
        return out
    pulls_of = None
    if steady and len(marks) > 1 and (influence != "Global" or len(marks) > 2):
        pulls_of = [by_piece(row) for row in _pulls(flat, flat_marks, ps[0], influence, True)]
    elif influence != "Global":
        # the guides' pull fades to the next guide / sharp corner / edge end, round the loop
        weights = by_piece(_weights(len(flat), flat_marks, _stops(ps[0], flat, flat_marks, influence), True))
    if hold:
        close_by = by_piece(hold.near(len(flat), flat_marks, True))
    def whole(loop):
        """The profile again, an edge per profile edge (the guides' split points are not corners)."""
        out = []
        for g in groups:
            e, u0, u1 = loop[g[0]][0], loop[g[0]][1], loop[g[-1]][2]
            out.append(_piece_edge((e, u0, u1)))
        return Part.Wire(out)
    gstraight = [pulls_of is None and all(straight[i] for i in g) for g in groups]
    sections = [whole(loops[0][0])]
    near = [None] * len(marks)
    for i in range(len(ps) - 1):
        a, b, ca, cb = samples[i], samples[i + 1], centres[i], centres[i + 1]
        t = (cb - ca).normalize()
        e1 = _perp(t)
        e2 = t.cross(e1)
        columns = [hold.straight_run(pa_, pb_, t, i == 0, i == len(ps) - 2) for pa_, pb_ in zip(a, b)] if hold else None
        for f in hold.steps(per, i == 0, i == len(ps) - 2) if hold else [k / per for k in range(1, per)]:
            c = ca * (1 - f) + cb * f
            if columns:
                pieces = [column.at(f) for column in columns]
            else:
                pieces = [[c + (pa - ca) * (1 - f) + (pb - cb) * f for pa, pb in zip(pa_, pb_)] for pa_, pb_ in zip(a, b)]
            local, target = [], []
            for j, idx in enumerate(marks):
                q = pieces[idx][0]
                start = near[j] if near[j] is not None else q
                near[j] = _guide_point(guides[j], c, t, start)
                v, w = q - c, near[j] - c
                local.append(V(v.dot(e1), v.dot(e2), 0))
                target.append(V(w.dot(e1), w.dot(e2), 0))
            mat = _plane_map(local, target, True, steady) if pulls_of is None else None
            if pulls_of is not None:
                offs = [near[j] - pieces[idx][0] for j, idx in enumerate(marks)]
                shares = [[hold.eased(near_, row, f, i == 0, i == len(ps) - 2) for near_, row in zip(close_by, rows)]
                          if hold else rows for rows in pulls_of]
                pieces = [[q + sum((off * rows[j][k] for off, rows in zip(offs, shares)), V()) for k, q in enumerate(pc)]
                          for j, pc in enumerate(pieces)]
            elif mat is not None:
                def moved(q):
                    r = q - c
                    x = mat.multVec(V(r.dot(e1), r.dot(e2), 0))
                    return c + e1 * x.x + e2 * x.y + t * r.dot(t)
                pulls = weights
                if hold:
                    pulls = [hold.eased(near_, weights[j] if weights else None, f, i == 0, i == len(ps) - 2)
                             for j, near_ in enumerate(close_by)]
                if pulls is None:
                    pieces = [[moved(q) for q in pc] for pc in pieces]
                else:
                    pieces = [[q + (moved(q) - q) * w for q, w in zip(pc, wr)] for pc, wr in zip(pieces, pulls)]
            for j in range(1, n):
                pieces[j][0] = pieces[j - 1][-1]       # the very same corner point
            pieces[0][0] = pieces[-1][-1]
            # guide tangency: the section's way at each guide's crossing ({group: {point index: way}})
            held = {}
            for j, idx in enumerate(marks):
                rule = tangency[j] if tangency and j < len(tangency) else None
                if rule is None:
                    continue
                gi = next(g_i for g_i, g in enumerate(groups) if idx in g)
                g = groups[gi]
                at = sum(len(pieces[x]) - 1 for x in g[:g.index(idx)])
                pc = pieces[g[0]][:]
                for x in g[1:]:
                    pc += pieces[x][1:]
                q = pc[at]
                if at > 0:
                    w = _held_way(rule, q, t, _way_at(pc, at))
                    if w is not None:
                        held.setdefault(gi, {})[at] = w
                else:
                    # the guide on a profile corner: both edges leave that way
                    prev = (gi - 1) % len(groups)
                    pp = pieces[groups[prev][0]][:]
                    for x in groups[prev][1:]:
                        pp += pieces[x][1:]
                    w = _held_way(rule, q, t, _way_at(pc, 0), _way_at(pp, len(pp) - 1))
                    if w is not None:
                        held.setdefault(gi, {})[0] = w
                        held.setdefault(prev, {})[len(pp) - 1] = w
            edges = []
            for gi, g in enumerate(groups):
                pc = pieces[g[0]][:]
                for j in g[1:]:
                    pc += pieces[j][1:]
                if gi in held:
                    bs = Part.BSplineCurve()
                    bs.interpolate(Points=pc, Tangents=[held[gi].get(x, V()) for x in range(len(pc))],
                                   TangentFlags=[x in held[gi] for x in range(len(pc))])
                    edges.append(bs.toShape())
                    continue
                if gstraight[gi] and len(g) == 1:
                    edges.append(Part.LineSegment(pc[0], pc[-1]).toShape())
                else:
                    bs = Part.BSplineCurve()
                    bs.interpolate(pc)
                    edges.append(bs.toShape())
            sections.append(Part.Wire(edges))
        sections.append(whole(loops[i + 1][0]))
    return Part.makeLoft(sections, False, False, close)


def _open_points(ps, guides, m):
    """m points along each open profile, and the index of each guide's crossing: the same index on every profile, so
    that a crossing blends into the next profile's crossing and the ends of the profile stay its ends."""
    n = 20 * (m - 1)
    fine = [p.discretize(Number=n + 1) for p in ps]
    found = []
    for p, pts in zip(ps, fine):
        row = []
        for g in guides:
            away, pairs, _info = g.distToShape(p)
            if away > 1e-3:
                raise ValueError("Each guide curve must cross every profile.")
            hit = pairs[0][1]
            k = min(range(n + 1), key=lambda i: (pts[i] - hit).Length)
            if k in (0, n) and (pts[k] - hit).Length > 1e-3:
                k = 1 if k == 0 else n - 1          # beside the end, not on it
            if 0 < k < n:
                pts[k] = hit
            row.append(k)
        found.append(row)
    order = sorted(range(len(guides)), key=lambda j: found[0][j])
    if any(row[j] >= row[k] for row in found for j, k in zip(order, order[1:])):
        raise ValueError("Two of the guide curves meet or cross each other: pick other guides.")
    marks = [0] * len(guides)
    for j in range(len(guides)):
        ks = [row[j] for row in found]
        at = int(round(sum(ks) / float(len(ks) * n) * (m - 1)))
        marks[j] = 0 if not any(ks) else m - 1 if min(ks) == n else min(max(at, 1), m - 2)
    for j, k in zip(order, order[1:]):
        marks[k] = max(marks[k], marks[j] + 1)
    for j, k in reversed(list(zip(order, order[1:]))):
        marks[j] = min(marks[j], marks[k] - 1)
    out = []
    for pts, row in zip(fine, found):
        stops = [(0, 0)] + [(marks[j], row[j]) for j in order] + [(m - 1, n)]
        at = {0: 0}
        for (a, ka), (b, kb) in zip(stops, stops[1:]):
            at.update((i, int(round(ka + (kb - ka) * (i - a) / float(b - a)))) for i in range(a + 1, b + 1))
        out.append([pts[at[i]] for i in range(m)])
    return out, marks


def _guided_loft(ps, guides, close=False, per=12, m=48, influence="Global", tangency=None, hold=None, old=False,
                 steady=False):
    """A loft held to guide curves: between each pair of profiles, sections blended from the two are turned and
    scaled (one guide) or mapped (two guides) in their own plane so that they cross the guides. influence (SW's
    Guide curves influence) limits how far along the profile each guide pulls: Global moves it all. hold
    (loftends.Hold): the Start/End constraints, which the sections between the profiles follow. steady: closed profiles
    are pulled by each guide on its own (_pulls), by any number of guides; lofts made before that keep their shape."""
    if any(isinstance(p, Part.Vertex) for p in ps):
        raise ValueError("Guide curves need profiles at both ends, not points.")
    if not old:
        ps = _same_way(ps, guides)
    if all(p.isClosed() for p in ps) and all(len(p.Edges) > 1 for p in ps):
        try:
            skin = _guided_loft_pieces(ps, guides, close, per, m, influence, tangency, hold, steady)
            if skin is not None and not skin.isNull() and skin.isValid() and skin.Faces:
                return skin
        except ValueError:
            raise
        except Exception as _fw_err:
            _fw_log("surfacepms.py:guided pieces", _fw_err)
    closed = all(p.isClosed() for p in ps)
    turned = not closed and not old     # open profiles, worked out the present way
    centres = [_centre(p) for p in ps]
    run = centres[-1] - centres[0]
    run = run.normalize() if run.Length > 1e-9 else V(0, 0, 1)
    pts_list = []
    for p, c in zip(ps, centres):
        hit = guides[0].distToShape(p)[1][0][1]
        if guides[0].distToShape(p)[0] > 1e-3:
            raise ValueError("Each guide curve must cross every profile.")
        pts = _resample(p, hit, m)
        if closed and pts_list and _winding(pts, c, run) * _winding(pts_list[0], centres[0], run) < 0:
            pts = pts[:1] + pts[1:][::-1]
        pts_list.append(pts)
    # A closed profile's points start at the first guide, an open one's at its own end
    marks = [0]
    if turned:
        pts_list, marks = _open_points(ps, guides, m)
    a = pts_list[0]
    for g in guides[len(marks):None if steady else 2]:
        marks.append(min(range(len(a)), key=lambda k: g.distToShape(Part.Vertex(a[k]))[0]))
    weights = pulls_of = None
    if steady and closed and len(marks) > 1 and (influence != "Global" or len(marks) > 2):
        if len(set(marks)) < len(marks):
            raise ValueError("Two of the guide curves meet or cross each other: pick other guides.")
        pulls_of = _pulls(pts_list[0], marks, ps[0], influence, True)
    elif influence != "Global":
        stops = _stops(ps[0], pts_list[0], marks, influence)
        weights = _weights(len(pts_list[0]), marks, stops, closed)
        if turned and len(marks) > 1:
            # An open profile between two guides is held by both: each one's pull falling to nothing at the
            # other left the middle halfway between the guided surface and the unguided one
            lo, hi = min(marks), max(marks)
            if not any(lo < k < hi for k in stops):
                weights[lo:hi + 1] = [1.0] * (hi + 1 - lo)
    close_by = hold.near(len(pts_list[0]), marks, closed) if hold else None
    sections = [ps[0]]
    near = [None] * len(marks)
    for i in range(len(ps) - 1):
        a, b, ca, cb = pts_list[i], pts_list[i + 1], centres[i], centres[i + 1]
        t = (cb - ca).normalize()
        e1 = _perp(t)
        e2 = t.cross(e1)
        columns = hold.straight_run(a, b, t, i == 0, i == len(ps) - 2) if hold else None
        for f in hold.steps(per, i == 0, i == len(ps) - 2) if hold else [k / per for k in range(1, per)]:
            c = ca * (1 - f) + cb * f
            pts = columns.at(f) if columns else [c + (pa - ca) * (1 - f) + (pb - cb) * f for pa, pb in zip(a, b)]
            local, target = [], []
            for j, idx in enumerate(marks):
                start = near[j] if near[j] is not None else pts[idx]
                near[j] = _guide_point(guides[j], pts[idx] if turned else c, t, start)
                v, w = pts[idx] - c, near[j] - c
                local.append(V(v.dot(e1), v.dot(e2), 0))
                target.append(V(w.dot(e1), w.dot(e2), 0))
            mat = None
            if pulls_of is None and (not turned or marks in ([0], [len(pts) - 1])):
                mat = _plane_map(local, target, True, steady)
            out = None
            if pulls_of is not None:
                offs = [near[j] - pts[idx] for j, idx in enumerate(marks)]
                rows = [hold.eased(close_by, row, f, i == 0, i == len(ps) - 2) for row in pulls_of] if hold else pulls_of
                pts = [q + sum((off * row[k] for off, row in zip(offs, rows)), V()) for k, q in enumerate(pts)]
            elif mat is not None:
                out = []
                for q in pts:
                    r = q - c
                    x = mat.multVec(V(r.dot(e1), r.dot(e2), 0))
                    out.append(c + e1 * x.x + e2 * x.y + t * r.dot(t))
            elif turned:
                # an open profile keeps its shape: it goes with its guides, smoothly from one's way to the next one's.
                # Turned and scaled about its middle it swung far out, or an arc went flat or bent the other way
                held = sorted((idx, near[j] - pts[idx]) for j, idx in enumerate(marks))
                moves = Part.BSplineCurve()
                if len(held) > 1:
                    moves.interpolate(Points=[d + t * k for k, d in held], Parameters=[float(k) for k, _d in held])
                out = [q + (held[0][1] if k <= held[0][0] else held[-1][1] if k >= held[-1][0] else moves.value(k) - t * k)
                       for k, q in enumerate(pts)]
            if out is not None:
                pulls = hold.eased(close_by, weights, f, i == 0, i == len(ps) - 2) if hold else weights
                if pulls is not None:
                    out = [q + (o - q) * wt for q, o, wt in zip(pts, out, pulls)]
                pts = out
            tans = {}
            for j, idx in enumerate(marks):
                rule = tangency[j] if tangency and j < len(tangency) else None
                if rule is not None:
                    w = _held_way(rule, pts[idx], t, _way_at(pts, idx))
                    if w is not None:
                        tans[idx] = w
            if turned:      # a guide at the same end of both profiles, inside a third: no two points on one spot
                keep = [k for k in range(len(pts)) if not k or (pts[k] - pts[k - 1]).Length > 1e-7]
                tans = {sum(1 for k in keep if k <= idx) - 1: w for idx, w in tans.items()}
                pts = [pts[k] for k in keep]
            sections.append(_interp(pts, closed, tans))
        sections.append(ps[i + 1])
    return Part.makeLoft(sections, False, False, close)


class SurfaceKnit(_Feature):
    NAME = "Surface-Knit"
    FRAME_FROM = ("Surfaces",)

    def setup(self, obj):
        _prop(obj, "App::PropertyLinkSubList", "Surfaces", "Surfaces and faces to knit")
        _prop(obj, "App::PropertyBool", "CreateSolid", "Create solid when the knit closes", False)
        _prop(obj, "App::PropertyBool", "MergeEntities", "Merge entities: faces on the same surface become one", True)
        _prop(obj, "App::PropertyBool", "GapControl", "Gap Control: knit across gaps up to the tolerance", True)
        _prop(obj, "App::PropertyLength", "Tolerance", "Knitting tolerance", 0.0025)
        _prop(obj, "App::PropertyInteger", "Gaps", "Open edges left after knitting", 0)
        obj.setEditorMode("Gaps", 1)
        _prop(obj, "App::PropertyLength", "GapMin", "Show gaps in range: smallest", 0.0025)
        _prop(obj, "App::PropertyLength", "GapMax", "Show gaps in range: largest", 0.1)
        _prop(obj, "App::PropertyStringList", "GapList", "The gaps in range between open edges (size, edges)")
        obj.setEditorMode("GapList", 1)
        _prop(obj, "App::PropertyStringList", "GapKeys", "Where each listed gap is (its two edges' middles)")
        obj.setEditorMode("GapKeys", 1)
        _prop(obj, "App::PropertyStringList", "GapsKnit", "The gaps (by GapKeys) to knit across")
        _prop(obj, "App::PropertyBool", "TrueStrips", "Gaps are closed with flat and round faces where they can be", True)
        obj.setEditorMode("TrueStrips", 2)

    def onDocumentRestored(self, obj):
        old = "TrueStrips" not in obj.PropertiesList
        self.setup(obj)
        if old:
            obj.TrueStrips = False      # other strips have other edges: what is made on the knit would move to another one

    def execute(self, obj):
        faces = []
        for o, sub in items(obj.Surfaces):
            picked = _shape(o, sub)
            if sub and sub.startswith("Face") and not _whole(o).Solids:
                picked = _whole(o)      # SolidWorks: a face clicked on a surface body knits that whole surface
            for f in picked.Faces:
                # each face is knit once: a surface picked twice, or one a Fill Surface with Merge result
                # already took in (the fill's body holds its own copy of the surface around it), would
                # put a face twice in the shell; that solid crosses itself and every later cut goes
                # straight through it (Car Surface: the wheel arches cut nothing)
                if not any(_same_face(f, g) for g in faces):
                    faces.append(f)
        if not faces:
            raise ValueError("Pick the surfaces to knit.")
        shape = _sew(faces, 1e-4)
        if obj.GapControl:
            # FreeCAD's sewing does not close gaps wider than its own precision, so the gaps up to the knitting
            # tolerance, and the ones ticked in the list, are knit across with a strip
            tol, lo, hi = obj.Tolerance.Value, obj.GapMin.Value, obj.GapMax.Value
            ticked = [float(k.split("|")[0]) for k in obj.GapsKnit if "|" in k]       # knit even when out of range
            gaps = _gaps(shape, 0.0, max([hi, tol] + ticked) + 1e-6)
            shown = [g for g in gaps if g[0] > tol and lo - 1e-9 <= g[0] <= hi + 1e-9]
            listed = ["%.4f mm: %s" % (size, name) for size, _a, _b, name in shown]
            keys = [_gap_key(a, b, size) for size, a, b, _n in shown]
            if list(obj.GapList) != listed or list(obj.GapKeys) != keys:
                obj.GapList, obj.GapKeys = listed, keys
            strip = offsetjoin.strip if getattr(obj, "TrueStrips", True) else _bridge
            bridges = [strip(a, b) for size, a, b, _n in gaps if size <= tol or _gap_key(a, b, size) in obj.GapsKnit]
            if bridges:
                shape = _sew(shape.Faces + bridges, 1e-4)
        elif obj.GapList:
            obj.GapList, obj.GapKeys = [], []
        if obj.CreateSolid and shape.ShapeType == "Shell" and shape.isClosed():
            solid = Part.Solid(shape)
            if solid.Volume < 0:
                solid.reverse()
            shape = solid
        if obj.MergeEntities:
            try:
                shape = tidy(shape)
            except Exception as _fw_err:
                _fw_log("surfacepms.py:1558", _fw_err)
        obj.Gaps = len(_free_edges(shape)) if shape.ShapeType != "Solid" else 0
        ownframe.put(obj, shape)


def _same_face(a, b):
    """The same face, or a copy of it lying on it (same surface kind, area, middle and corners)."""
    if a.isSame(b):
        return True
    try:
        if type(a.Surface) is not type(b.Surface) or abs(a.Area - b.Area) > 1e-6 * max(a.Area, 1.0):
            return False
        if a.CenterOfMass.distanceToPoint(b.CenterOfMass) > 1e-5 or len(a.Vertexes) != len(b.Vertexes):
            return False
        return all(any(v.Point.distanceToPoint(w.Point) < 1e-5 for w in b.Vertexes) for v in a.Vertexes)
    except Exception:
        return False


def _gaps(shape, lo, hi):
    """[(size, edge, edge, name)] of the pairs of open edges that run side by side at most hi apart (and at least
    lo), smallest first: the gaps SolidWorks lists under Gap Control."""
    free = _free_edges(shape)
    index = {e.hashCode(): i for i, e in enumerate(shape.Edges, 1)}
    out = []
    for i, a in enumerate(free):
        for b in free[i + 1:]:
            if a.distToShape(b)[0] > hi:
                continue
            short, other = (a, b) if a.Length <= b.Length else (b, a)       # the gap along the shorter edge
            size = max(other.distToShape(Part.Vertex(p))[0] for p in short.discretize(Number=7))
            if lo - 1e-9 <= size <= hi + 1e-9 and size > 1e-7:
                out.append((size, a, b, "Edge%d / Edge%d" % (index.get(a.hashCode(), 0), index.get(b.hashCode(), 0))))
    return sorted(out, key=lambda g: g[0])


def _gap_key(a, b, size=None):
    """A gap's name that stays put while the tolerance or range change: its size and its edges' middles."""
    mid = sorted("%.3f,%.3f,%.3f" % tuple(e.valueAt((e.FirstParameter + e.LastParameter) / 2)) for e in (a, b))
    if size is None:
        short, other = (a, b) if a.Length <= b.Length else (b, a)
        size = max(other.distToShape(Part.Vertex(p))[0] for p in short.discretize(Number=7))
    return "%.4f|%s" % (size, " ".join(mid))


def _bridge(a, b):
    """A strip across a gap as knits from an older version have it (offsetjoin.strip makes the new ones)."""
    pa, qa = a.valueAt(a.FirstParameter), a.valueAt(a.LastParameter)
    pb, qb = b.valueAt(b.FirstParameter), b.valueAt(b.LastParameter)
    if (pa - pb).Length + (qa - qb).Length > (pa - qb).Length + (qa - pb).Length:
        c = b.Curve.toBSpline(b.FirstParameter, b.LastParameter)
        c.reverse()
        b = c.toShape()
    return Part.makeRuledSurface(a, b).Faces[0]


class SurfaceOffset(_Feature):
    NAME = "Surface-Offset"
    FRAME_FROM = ("Faces",)

    def setup(self, obj):
        _prop(obj, "App::PropertyLinkSubList", "Faces", "Surfaces or faces to offset")
        _prop(obj, "App::PropertyDistance", "Distance", "Offset distance", 10.0)
        _prop(obj, "App::PropertyBool", "Flip", "Flip offset direction", False)
        _prop(obj, "App::PropertyBool", "SkipFailed", "Create offset surface without failed faces", False)
        _prop(obj, "App::PropertyInteger", "FailedFaces", "Faces that could not be offset (left out)", 0)
        _prop(obj, "App::PropertyBool", "SharpCorners", "The offset faces run on until they meet at an outer corner", True)
        obj.setEditorMode("SharpCorners", 2)

    def onDocumentRestored(self, obj):
        old = "SharpCorners" not in obj.PropertiesList
        self.setup(obj)
        if old:
            obj.SharpCorners = False        # a file from before keeps the round corners it was made with

    def execute(self, obj):
        faces = []
        for o, sub in items(obj.Faces):
            faces.extend(_shape(o, sub).Faces)
        if not faces:
            raise ValueError("Pick the surfaces or faces to offset.")
        shell = _sew([f.copy() for f in faces])
        dist = obj.Distance.Value * (-1 if obj.Flip else 1)
        sharp = bool(getattr(obj, "SharpCorners", True))
        obj.FailedFaces = 0
        if abs(dist) < 1e-9:
            ownframe.put(obj, shell)        # SolidWorks makes a copy at 0
            return
        # oriented as in the sewn shell, so each face's own offset goes the shell's way
        own = list(shell.Faces) if len(shell.Faces) == len(faces) else [f.copy() for f in faces]
        failed = [i for i, f in enumerate(own) if not offset_ok(f, dist)]
        if not failed:
            ownframe.put(obj, _far_enough(obj, _offset_parts(shell, dist, sharp)))
            return
        if not getattr(obj, "SkipFailed", False):
            raise ValueError("%d face%s cannot be offset by this distance (smaller curvature radius than the "
                             "offset). Tick Create offset surface without failed faces to leave %s out."
                             % (len(failed), "" if len(failed) == 1 else "s", "it" if len(failed) == 1 else "them"))
        good = [f for i, f in enumerate(own) if i not in failed]
        if not good:
            raise ValueError("No face can be offset by this distance.")
        obj.FailedFaces = len(failed)
        ownframe.put(obj, _offset_parts(_sew([f.copy() for f in good]), dist, sharp))


def _far_enough(obj, shape):
    """The offset face itself, or its whole surface on the side SWEndSide points to: the end of an imported extrude
    whose outline goes past the picked face (swfiles.offset_end)."""
    side = getattr(obj, "SWEndSide", None)
    if side is None or side.Length < 1e-9:
        return shape
    from . import uptoends
    surface = shape.Faces[0].Surface
    if surface.TypeId not in uptoends.ROUND:
        return shape
    box = items(obj.Faces)[0][0].Shape.BoundBox
    box.enlarge(box.DiagonalLength)
    side = obj.Placement.inverse().Rotation.multVec(side)
    return uptoends._patch(surface, 1.0, [box.getPoint(i) for i in range(8)], (), side.normalize())


def _offset_parts(shape, dist, sharp=True):
    """shape offset by dist, each shell (and each loose face) on its own, as SolidWorks offsets each
    surface body: OpenCascade refuses a compound of two shells outright ("BRepOffsetAPI_MakeOffsetShape
    not done"; a knit whose halves did not close). A shell that still will not offset whole is offset
    face by face and the faces sewn again."""
    shells = list(shape.Shells)
    parts = shells + [f for f in shape.Faces if not any(f.isSame(g) for s in shells for g in s.Faces)]
    out = []
    for part in parts:
        got = None
        try:
            got = offsetjoin.offset(part, dist, sharp)
            if got.isNull() or not got.isValid() or len(got.Faces) < len(part.Faces):
                got = None
        except Exception as _fw_err:
            _fw_log("surfacepms.py:offset_parts", _fw_err)
        if got is None:
            got = _sew([f.makeOffsetShape(dist, 1e-6).Faces[0] for f in part.Faces])
        out.append(got)
    return out[0] if len(out) == 1 else Part.makeCompound(out)


def offset_ok(face, dist):
    """True when the face alone offsets by dist to a valid face (a fillet of radius under the
    offset collapses: OpenCascade either refuses it or, offsetting a whole shell, drops it)."""
    try:
        out = face.makeOffsetShape(dist, 1e-6)
    except Exception:
        return False
    return not out.isNull() and out.isValid() and len(out.Faces) == 1 and out.Area > 1e-9


class SurfaceRuled(_Feature):
    """SolidWorks' Ruled Surface: a strip of the given width out from model edges, tangent or normal to the
    face beside each edge, or set by a reference vector."""
    NAME = "Ruled Surface"
    FRAME_FROM = ("Edges",)

    def setup(self, obj):
        _enum(obj, "Type", RULED_TYPES, "Type of ruled surface")
        _prop(obj, "App::PropertyLinkSubList", "Edges", "Model edges the surface runs from (Edge Selection)")
        _prop(obj, "App::PropertyLength", "Distance", "Distance: the width of the surface", 10.0)
        _prop(obj, "App::PropertyBool", "AlternateSide", "Alternate Side: the other way from the edges", False)
        _prop(obj, "App::PropertyBool", "AlternateFace", "Alternate Face: measure from the other face at each edge", False)
        _prop(obj, "App::PropertyLinkSubList", "Vector", "Reference Vector: an edge, axis or face normal")
        _prop(obj, "App::PropertyAngle", "Angle", "Angle to the reference vector (Tapered to Vector)", 10.0)
        _prop(obj, "App::PropertyBool", "TrimKnit", "Trim and knit the surfaces of neighboring edges", True)
        _prop(obj, "App::PropertyBool", "Connecting", "Connecting surface: fill the corner between neighboring strips", True)

    def execute(self, obj):
        picks = [(o, sub) for o, sub in items(obj.Edges) if sub]
        if not picks:
            raise ValueError("Pick the edges the ruled surface runs from.")
        vec = None
        if obj.Type in RULED_VECTOR:
            line = line_of(obj.Vector)
            if line is None:
                raise ValueError("Pick the Reference Vector: an edge, axis or face.")
            vec = V(line[1]).normalize()
        faces = []
        for o, sub in picks:
            edge = _shape(o, sub)
            beside = _whole(o).ancestorsOfType(edge, Part.Face)
            face = None
            if beside:
                face = beside[1] if obj.AlternateFace and len(beside) > 1 else beside[0]
            if face is None and obj.Type in RULED_TYPES[:2]:
                raise ValueError("%s needs an edge of a face." % obj.Type)
            faces.append((edge, self._strip(obj, edge, face, vec)))
        strips = [s_ for _e, s_ in faces]
        extra = []
        for i, (ea, sa) in enumerate(faces):
            for j, (eb, sb) in enumerate(faces):
                if j <= i:
                    continue
                shared = [v.Point for v in ea.Vertexes if any((v.Point - w.Point).Length < 1e-6 for w in eb.Vertexes)]
                if not shared:
                    continue
                if self._crosses(sa, sb, shared[0]):
                    if obj.TrimKnit:        # where the strips run into each other, each stops at the other
                        strips[i] = self._trim(strips[i], sb, ea)
                        strips[j] = self._trim(strips[j], sa, eb)
                elif obj.Connecting:
                    extra += self._connect(sa, sb, shared[0])
        all_faces = [f for s_ in strips for f in s_.Faces] + extra
        shape = _sew(all_faces) if obj.TrimKnit and len(faces) > 1 else Part.Compound(all_faces)
        ownframe.put(obj, shape)

    def _radial(self, strip, at):
        """The far end of the strip's side edge at vertex at (None if it has none there)."""
        for e in strip.Edges:
            a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
            if (a - at).Length < 1e-6 and (b - at).Length > 1e-6:
                return b
            if (b - at).Length < 1e-6 and (a - at).Length > 1e-6:
                return a
        return None

    def _crosses(self, sa, sb, at):
        """True where the two strips run into each other past their shared corner (an inside corner)."""
        try:
            common = sa.section(sb)
        except Exception:
            return False
        return any((v.Point - at).Length > 1e-4 for v in common.Vertexes)

    def _trim(self, strip, other, edge):
        """The part of strip that runs along its edge, cut where the other strip crosses it."""
        try:
            pieces = strip.generalFuse([other])[0]
        except Exception:
            return strip
        mine = [f for f in pieces.Faces if strip.distToShape(Part.Vertex(f.CenterOfMass))[0] < 1e-6]
        keep = [f for f in mine if any(e.Length > 1e-6 and edge.distToShape(Part.Vertex(e.CenterOfMass))[0] < 1e-6
                                       for e in f.Edges)]
        return Part.Compound([f.copy() for f in keep]) if keep else strip      # (copies: see sewtol.joined)

    def _connect(self, sa, sb, at):
        """A flat corner piece from the shared vertex across to the far ends of the two strips' side edges."""
        fa, fb = self._radial(sa, at), self._radial(sb, at)
        if fa is None or fb is None or (fa - fb).Length < 1e-6:
            return []
        return [Part.Face(Part.makePolygon([at, fa, fb, at]))]

    def _strip(self, obj, edge, face, vec):
        width = obj.Distance.Value
        if width <= 0:
            raise ValueError("The distance must be more than 0.")
        sign = -1 if obj.AlternateSide else 1
        n = max(12, min(60, int(edge.Length / 2) + 2))
        if isinstance(edge.Curve, (Part.Line, Part.LineSegment)) or edge.Curve.TypeId == "Part::GeomLine":
            n = 2
        params = [edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * i / (n - 1) for i in range(n)]
        points, ends = [], []
        for t in params:
            p = edge.valueAt(t)
            d = self._direction(obj.Type, edge, t, p, face, vec, obj.Angle.Value) * sign
            points.append(p)
            ends.append(p + d * width)
        first = ends[0] - points[0]
        if all((e - q - first).Length < 1e-7 for e, q in zip(ends, points)):
            return edge.extrude(first)          # one direction all along: an exact extrusion
        if (points[0] - points[-1]).Length < 1e-7:
            # a closed edge (a loft's round end): the far curve cannot start and end on one point, so the
            # strip is made in two halves and knit
            t0, t1 = edge.FirstParameter, edge.LastParameter
            tm = (t0 + t1) / 2.0
            halves = [Part.Edge(edge.Curve, a, b) for a, b in ((t0, tm), (tm, t1))]
            return _sew([f for h in halves for f in self._strip(obj, h, face, vec).Faces])
        far = Part.BSplineCurve()
        far.interpolate(ends)
        return Part.makeRuledSurface(edge, Part.Edge(far))

    def _direction(self, kind, edge, t, p, face, vec, angle):
        tangent = edge.tangentAt(t)
        if kind == "Sweep":
            return vec
        if kind == "Perpendicular to Vector":
            d = vec.cross(tangent)
            if d.Length < 1e-9:
                raise ValueError("The reference vector runs along the edge.")
            return d.normalize()
        if kind == "Tapered to Vector":
            r = App.Rotation(tangent, angle)
            return r.multVec(vec).normalize()
        u, v = face.Surface.parameter(p)
        normal = face.normalAt(u, v)
        if kind == "Normal to Surface":
            return normal.normalize()
        d = tangent.cross(normal).normalize()       # in the face's tangent plane, square to the edge
        probe = p + d * 1e-3
        if face.isInside(probe, 1e-6, True):
            d = -d                                  # out from the face, not back over it
        return d


FEATURES = {cls.__name__: cls for cls in (SurfaceExtrude, SurfaceRevolve, SurfaceSweep, SurfaceLoft,
                                          SurfaceKnit, SurfaceOffset, SurfaceRuled)}


def _waiting_execute(run):
    """Empty picks while the PM is open: no error, the PM waits (pickwait). The picks are read in the surface's
    own coordinates (ownframe)."""
    run = ownframe.worked(run)

    def execute(self, obj):
        from . import pickwait
        try:
            run(self, obj)
        except Exception as error:
            if not pickwait.waits(obj, error):
                raise
            obj.Shape = Part.Shape()
            return
        pickwait.done(obj)
    execute._fw_wait = True
    return execute


for _cls in FEATURES.values():
    if not getattr(_cls.execute, "_fw_wait", False):
        _cls.execute = _waiting_execute(_cls.execute)
ICONS = {"SurfaceRuled": "Part_RuledSurface", "SurfaceExtrude": "Part_Extrude", "SurfaceRevolve": "Part_Revolve", "SurfaceSweep": "Part_Sweep",
         "SurfaceLoft": "Part_Loft", "SurfaceKnit": "Part_Shapebuilder", "SurfaceOffset": "Part_Offset"}
# surfpmicon-1126: the PropertyManager header shows the picture the ribbon button has (the pack's, else FreeWorks' drawn
# FW_<key>), not FreeCAD's command icon: with no pack Part_Loft and the like resolve to nothing and the header fell back
# to a lettered tile ("SL")
PM_ICONS = {"SurfaceRuled": "FW_RuledSurface", "SurfaceExtrude": "FW_ExtrudedSurface", "SurfaceRevolve": "FW_RevolvedSurface",
            "SurfaceSweep": "FW_SweptSurface", "SurfaceLoft": "FW_LoftedSurface", "SurfaceKnit": "FW_KnitSurface",
            "SurfaceOffset": "FW_OffsetSurface"}
# the links whose whole sketches the feature uses up: hidden on OK and shown under it in the tree
CONSUMED = {"SurfaceExtrude": ("Profile",), "SurfaceRevolve": ("Profile",), "SurfaceSweep": ("Profile", "Path"),
            "SurfaceLoft": ("Profiles",), "SurfaceKnit": ("Surfaces",), "SurfaceOffset": (), "SurfaceRuled": ()}


def _consumed(obj):
    """The sketches and surface bodies the feature uses up: hidden while it has them (SolidWorks)."""
    kind = type(obj.Proxy).__name__
    # Knit absorbs whole surfaces even when they were picked as faces (SolidWorks: only the knit shows)
    return [o for prop in CONSUMED.get(kind, ()) for o, sub in items(getattr(obj, prop, None))
            if not sub or kind == "SurfaceKnit"]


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
                _fw_log("surfacepms.py:1850", _fw_err)
    return None


class View:
    def __init__(self, vobj):
        self.kind = type(vobj.Object.Proxy).__name__
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def onChanged(self, vobj, prop):
        # a reopened file: FreeCAD restores the view properties (and calls this), not attach()
        if getattr(self, "Object", None) is None:
            try:
                self.Object = vobj.Object
            except Exception as _fw_err:
                _fw_log("surfacepms.py:1868", _fw_err)

    def _kind(self):
        kind = getattr(self, "kind", "")
        if not kind:
            obj = _view_owner(self)
            kind = type(getattr(obj, "Proxy", None)).__name__ if obj is not None else ""
            if kind in ICONS:
                self.kind = kind
        return kind

    def getIcon(self):
        name = ICONS.get(self._kind(), "Part_Feature")
        try:
            import PartGui  # noqa: F401  (the Part icons are in its resources, under tools/)
            from PySide import QtGui
            if not QtGui.QIcon(":/icons/tools/%s.svg" % name).isNull():
                return ":/icons/tools/%s.svg" % name
        except ImportError:
            pass
        return ":/icons/%s.svg" % name

    def claimChildren(self):
        obj = _view_owner(self)
        if obj is None:
            return []
        out = []
        for prop in CONSUMED.get(type(obj.Proxy).__name__, ()):
            for o, sub in items(getattr(obj, prop, None)):
                if not sub and _is_sketch(o) and o not in out:
                    out.append(o)
        return out

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        obj = vobj.Object
        obj.Document.openTransaction("Edit " + obj.Label)
        try:
            Gui.Control.showDialog(PANELS[type(obj.Proxy).__name__](obj, False))
        except BaseException:
            try:
                obj.Document.abortTransaction()
            except Exception:
                pass
            raise
        return True

    def unsetEdit(self, vobj, mode=0):
        return True

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def onDelete(self, vobj, subelements):
        """What the feature had used up shows again when it is deleted (SolidWorks)."""
        try:
            from . import surfacefeatures
            surfacefeatures.begin(vobj.Object, _consumed(vobj.Object))      # made by an older version
            surfacefeatures.give_back(vobj.Object)
        except Exception as _fw_err:
            _fw_log("surfacepms.py:delete", _fw_err)
        return True

    def dumps(self):
        return getattr(self, "kind", None)

    def loads(self, state):
        self.kind = state


# --------------------------------------------------------------------------- PropertyManagers
_LAST = None
ACTIVE_STYLE = "QListWidget { background: #d6ecff; }"
IDLE_STYLE = "QListWidget { background: palette(base); }"


def _has_faces(obj):
    """A sketch, a plane, an axis or a folder picked whole in the tree is no body."""
    try:
        return bool(obj.Shape.Faces) and not _is_sketch(obj) and obj.TypeId not in PLANES
    except Exception:
        return False


def _fits(kinds, obj, sub):
    k = _kind(sub) if sub else ""
    if "Sketch" in kinds and (_is_sketch(obj) or _one_curve(kinds, obj, sub)):
        return True
    if "Body" in kinds and not sub:
        return _has_faces(obj)
    if "Body" in kinds and k == "Face" and not _is_sketch(obj):
        return True
    if "Line" in kinds and k == "Edge":
        e = _shape(obj, sub)
        return e.Curve.TypeId in ("Part::GeomLine", "Part::GeomLineSegment")
    if "Line" in kinds and obj.TypeId in ("PartDesign::Line", "App::Line"):
        return True
    if "Plane" in kinds and obj.TypeId in PLANES and not sub:
        return True
    return bool(sub) and k in kinds


def _one_curve(kinds, obj, sub):
    """A helix, a projected or a composite curve in a box for sketches and edges: one entity, picked whole."""
    from . import refgeom2
    return "Edge" in kinds and (not sub or _kind(sub) == "Edge") and refgeom2.one_curve(obj)


def _entry(kinds, obj, sub):
    """What a pick goes in a box as: a sketch or a curve as the whole of it where the box takes sketches, a face as
    its whole body where the box takes bodies."""
    if "Sketch" in kinds and (_is_sketch(obj) or _one_curve(kinds, obj, sub)):
        return obj, ""
    if "Body" in kinds and not ("Face" in kinds and sub):
        return obj, ""
    if obj.TypeId in ("PartDesign::Line", "App::Line") + PLANES:
        return obj, ""
    return obj, sub


def _name(obj, sub):
    if not sub:
        return obj.Label
    name = sub.split(".")[-1].lstrip("?")
    kind = _kind(sub)
    return "%s<%s>@%s" % (kind, name[len(kind):], obj.Label)


class Panel:
    """The PM frame: pages (SolidWorks' group boxes), pick boxes bound to LinkSubList properties (one
    active at a time), fields bound to properties, live rebuild, OK / Cancel."""
    TITLE = ""
    KIND = ""
    shown = None        # was the surface shown when a page with Show preview opened

    def __init__(self, obj, new):
        global _LAST
        _LAST = self
        self.obj, self.new, self.busy = obj, new, True
        self.showing = True
        from . import surfacefeatures
        surfacefeatures.begin(obj, () if new else _consumed(obj))
        self.saved = {p: getattr(obj, p) for p in obj.PropertiesList
                      if obj.getGroupOfProperty(p) == GROUP and p != "Gaps"}
        self.boxes, self.order, self.pages, self.fields = {}, [], [], {}
        self.active = None
        self.note = None
        self.build()
        for p in self.pages:
            # boxes have a fixed height: without a stretch at the foot a page shares its spare height out
            # as blank bands between its rows (look audit AA1/AA2); SolidWorks packs each group to the top
            p.layout().addStretch(1)
            # and its list boxes (vertically Expanding) must not make the whole group grow into the spare
            # height of the task pane: the group is as tall as its rows, as in SolidWorks
            p.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)
        first = self.pages[0]
        first.setProperty("swstyle_pm_title", self.TITLE)
        first.setProperty("swstyle_pm_icon", PM_ICONS.get(self.KIND, ICONS[self.KIND]))
        self.note = QtWidgets.QLabel("")
        self.note.setObjectName("SWSurfNote")
        self.note.setWordWrap(True)
        self.note.setStyleSheet("color: #c00000;")
        self.note.hide()
        first.layout().insertWidget(0, self.note)
        self.form = self.pages
        self.activate(next((p for p in self.order if not getattr(obj, p)), self.order[0]))
        self.busy = False
        self.sync()
        Gui.Selection.addObserver(self)

    # -- building
    def page(self, title, checkable=None):
        w = QtWidgets.QWidget()
        w.setWindowTitle(title)
        w.setObjectName("SWSurfPage" + title.replace(" ", ""))
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(4, 4, 4, 4)
        if checkable:
            box = QtWidgets.QCheckBox(title)
            box.setObjectName("SWSurf" + checkable)
            box.setChecked(bool(getattr(self.obj, checkable)))
            box.toggled.connect(lambda on, p=checkable: self.set(p, on))
            self.fields[checkable] = box
            lay.addWidget(box)
        self.pages.append(w)
        return lay

    def box(self, lay, prop, tip, kinds, single=False, height=70):
        lst = QtWidgets.QListWidget()
        lst.setObjectName("SWSurf" + prop)
        lst.setToolTip(tip)
        lst.setMaximumHeight(height)
        lst.installEventFilter(self._filter_for(prop))
        lst.kinds, lst.single = tuple(kinds), single
        from . import pmboxes           # right-click Clear Selections / Delete act on this box
        pmboxes.bind(lst, lambda row, p=prop: self._remove_row(p, row), lambda p=prop: self.clear_box(p))
        lay.addWidget(lst)
        self.boxes[prop] = lst
        self.order.append(prop)
        return lst

    def _filter_for(self, prop):
        panel = self

        class Filter(QtCore.QObject):
            def eventFilter(self, watched, event):
                if not isinstance(event, QtCore.QEvent):
                    return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
                t = event.type()
                if t in (QtCore.QEvent.FocusIn, QtCore.QEvent.MouseButtonPress):
                    panel.activate(prop)
                elif t == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
                    panel.remove_current(prop)
                    return True
                return False
        f = Filter()
        self.__dict__.setdefault("_filters", []).append(f)
        return f

    def combo(self, lay, prop, values, tip):
        c = QtWidgets.QComboBox()
        c.setObjectName("SWSurf" + prop)
        c.setToolTip(tip)
        c.addItems(list(values))
        c.setCurrentText(getattr(self.obj, prop))
        c.currentTextChanged.connect(lambda text, p=prop: self.set(p, text))
        lay.addWidget(c)
        self.fields[prop] = c
        return c

    def number(self, lay, prop, tip, suffix=" mm", lo=0.0, hi=1e6, decimals=2, step=1.0):
        s = QtWidgets.QDoubleSpinBox()
        s.setObjectName("SWSurf" + prop)
        s.setToolTip(tip)
        s.setRange(lo, hi)
        s.setDecimals(decimals)
        s.setSingleStep(step)
        s.setSuffix(suffix)
        value = getattr(self.obj, prop)
        s.setValue(getattr(value, "Value", value))
        s.valueChanged.connect(lambda v, p=prop: self.set(p, v))
        lay.addWidget(s)
        self.fields[prop] = s
        return s

    def check(self, lay, prop, text, tip=""):
        c = QtWidgets.QCheckBox(text)
        c.setObjectName("SWSurf" + prop)
        c.setToolTip(tip or text)
        c.setChecked(bool(getattr(self.obj, prop)))
        c.toggled.connect(lambda on, p=prop: self.set(p, on))
        lay.addWidget(c)
        self.fields[prop] = c
        return c

    def flip(self, prop, tip):
        b = QtWidgets.QToolButton()
        b.setObjectName("SWSurf" + prop)
        from . import pmvalues
        b.setIcon(pmvalues.reverse_icon())     # SolidWorks' Reverse Direction picture (PM thread, pkg83)
        b.setToolTip(tip)
        b.setCheckable(True)
        b.setChecked(bool(getattr(self.obj, prop)))
        b.toggled.connect(lambda on, p=prop: self.set(p, on))
        self.fields[prop] = b
        return b

    def row(self, lay, *widgets):
        r = QtWidgets.QHBoxLayout()
        for w in widgets:
            r.addWidget(w, 1 if isinstance(w, (QtWidgets.QDoubleSpinBox, QtWidgets.QComboBox)) else 0)
        lay.addLayout(r)
        return r

    # -- state
    def set(self, prop, value):
        if self.busy:
            return
        setattr(self.obj, prop, value)
        self.sync()
        self.rebuild()

    def sync(self):
        """Fill the boxes from the properties; subclasses also show/hide fields that depend on others."""
        before = {p for p, lst in self.boxes.items() if not lst.isHidden()}
        self.update_fields()
        for prop, lst in self.boxes.items():
            now = items(getattr(self.obj, prop))
            keep = [(o, sub) for o, sub in now if self.keeps(prop, o, sub)]
            if keep != now:         # a choice changed what the box takes: what no longer fits drops out
                self._store(prop, keep)
                if not keep:
                    before.discard(prop)        # and the emptied box is the one to fill
            lst.clear()
            for o, sub in keep:
                lst.addItem(_name(o, sub))
        shown = [p for p in self.order if p not in before and not self.boxes[p].isHidden() and not getattr(self.obj, p)]
        if shown:       # a box that a choice just brought up is the one to fill next, as in SolidWorks
            self.activate(shown[0])
        elif self.active in self.boxes and self.boxes[self.active].isHidden():
            self.activate(next(p for p in self.order if not self.boxes[p].isHidden()))

    def keeps(self, prop, obj, sub):
        """Does this pick stay in its box?"""
        return _fits(self.boxes[prop].kinds, obj, sub)

    def update_fields(self):
        pass

    def activate(self, prop):
        self.active = prop
        for p, lst in self.boxes.items():
            pmboxes.mark(lst, p == prop)

    def rebuild(self):
        doc = self.obj.Document
        if doc.Recomputing:
            QtCore.QTimer.singleShot(50, self.rebuild)
            return
        self.obj.touch()
        doc.recompute()
        self.show_state()
        if getattr(self, "curv", None) is not None:
            self.curv.refresh()

    def show_state(self, on_ok=False):
        bad = "Invalid" in self.obj.State or "Error" in self.obj.State
        message = ""
        if bad:
            try:
                message = self.obj.getStatusString()
            except Exception:
                message = "The surface cannot be made with these settings."
            if not on_ok and message.startswith("Pick "):
                # a pick still to make: SolidWorks' pink box asks for it, with no message in the page (a red
                # line above the Axis of Revolution box left a blank band, look audit AA1); OK says it
                message = ""
        else:
            from . import pickwait
            message = pickwait.message(self.obj)
        if self.note is not None:
            self.note.setText(message)
            self.note.setVisible(bool(message))
        return not bad

    # -- picks
    def addSelection(self, doc, name, sub, point):
        QtCore.QTimer.singleShot(0, lambda: self.picked(doc, name, sub))

    def picked(self, doc_name, name, sub):
        try:
            import shiboken6 as shiboken
        except ImportError:
            import shiboken2 as shiboken
        lst = self.boxes.get(self.active)
        if lst is None or not shiboken.isValid(lst):
            try:
                Gui.Selection.removeObserver(self)
            except Exception as _fw_err:
                _fw_log("surfacepms.py:2179", _fw_err)
            return
        try:
            Gui.Selection.clearSelection()
        except Exception as _fw_err:
            _fw_log("surfacepms.py:2184", _fw_err)
        doc = App.getDocument(doc_name)
        obj = doc.getObject(name) if doc else None
        if obj is None or obj is self.obj:
            return
        self.take(obj, sub)

    def take(self, obj, sub):
        """A pick goes in the active box when that box takes it, else in the first box that does."""
        for prop in [self.active] + [p for p in self.order if p != self.active and not self.boxes[p].isHidden()]:
            lst = self.boxes[prop]
            if _fits(lst.kinds, obj, sub):
                self.toggle(prop, *_entry(lst.kinds, obj, sub))
                return True
        return False

    def toggle(self, prop, obj, sub):
        lst = self.boxes[prop]
        now = items(getattr(self.obj, prop))
        if (obj, sub) in now:
            now.remove((obj, sub))
        elif lst.single:
            now = [(obj, sub)]
        else:
            now.append((obj, sub))
        self._store(prop, now)
        if lst.single and now and prop == self.active:       # on to the next empty box, as SolidWorks does
            nxt = next((p for p in self.order if p != prop and not getattr(self.obj, p)
                        and not self.boxes[p].isHidden()), None)
            if nxt:
                self.activate(nxt)
        self.sync()
        self.rebuild()

    def _store(self, prop, entries):
        setattr(self.obj, prop, [(o, [s]) for o, s in entries])

    def _remove_row(self, prop, row):
        now = items(getattr(self.obj, prop))
        if 0 <= row < len(now):
            self.toggle(prop, *now[row])

    def clear_box(self, prop):
        if items(getattr(self.obj, prop)):
            self._store(prop, [])
            self.sync()
            self.rebuild()

    def remove_current(self, prop):
        lst = self.boxes[prop]
        row = lst.currentRow()
        now = items(getattr(self.obj, prop))
        if 0 <= row < len(now):
            self.toggle(prop, *now[row])

    def move(self, prop, step):
        lst = self.boxes[prop]
        row = lst.currentRow()
        now = items(getattr(self.obj, prop))
        to = row + step
        if 0 <= row < len(now) and 0 <= to < len(now):
            now[row], now[to] = now[to], now[row]
            self._store(prop, now)
            self.sync()
            lst.setCurrentRow(to)
            self.rebuild()

    # -- OK / Cancel
    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel

    def _close(self):
        self.showing = False
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("surfacepms.py:2259", _fw_err)
        if getattr(self, "curv", None) is not None:
            self.curv.close()
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("surfacepms.py:2267", _fw_err)

    def accept(self):
        self.rebuild()
        if not self.show_state(on_ok=True) or self.obj.Shape.isNull():
            if not self.note.text():
                self.note.setText("Pick what the surface is made from.")
            self.note.show()
            return False
        try:
            self.obj.ViewObject.Visibility = True
        except Exception as _fw_err:
            _fw_log("surfacepms.py:2279", _fw_err)
        from . import surfacefeatures
        surfacefeatures.take(self.obj, _consumed(self.obj))
        if self.KIND == "SurfaceKnit" and getattr(self.obj, "CreateSolid", False):
            solid_into_body(self.obj)
        self.obj.Document.commitTransaction()
        self._close()
        return True

    def reject(self):
        doc = self.obj.Document
        name = self.obj.Name
        if not self.new:
            doc.abortTransaction()      # before the page closes: closing it ends the step, which left an empty one in Undo
        self._close()
        doc.abortTransaction()
        try:
            App.closeActiveTransaction(True)
        except Exception as _fw_err:
            _fw_log("surfacepms.py:2298", _fw_err)
        if self.new and doc.getObject(name) is not None:
            doc.removeObject(name)
        elif doc.getObject(name) is not None:
            for p, v in self.saved.items():     # an edit puts its values back even when the undo step closed
                try:
                    if p in self.obj.PropertiesList and getattr(self.obj, p) != v:
                        setattr(self.obj, p, v)
                except Exception as _fw_err:
                    _fw_log("surfacepms.py:2306", _fw_err)
            if self.shown is not None and self.obj.ViewObject.Visibility != self.shown:
                self.obj.ViewObject.Visibility = self.shown     # Show preview was off: the surface stayed hidden
        doc.recompute()
        return True


class ExtrudePanel(Panel):
    TITLE = "Surface-Extrude"
    KIND = "SurfaceExtrude"

    def build(self):
        lay = self.page("From")
        self.combo(lay, "From", EXTRUDE_FROM, "Start condition")
        self.box(lay, "FromEntity", "The face, plane or vertex the extrusion starts from", ("Face", "Plane"),
                 single=True, height=26)
        holder = QtWidgets.QVBoxLayout()
        self.row(lay, self.flip("FromReverse", "Reverse Direction"),
                 self.number(holder, "FromOffset", "Offset from the sketch plane"))
        lay = self.page("Direction 1")
        self.row(lay, self.flip("Reverse", "Reverse Direction"),
                 self._combo_only("Condition", EXTRUDE_ENDS, "End Condition"))
        self.box(lay, "Direction", "Direction of Extrusion: an edge or face (optional)", ("Line", "Face"), single=True,
                 height=26)
        self.box(lay, "UpTo", "The vertex, face or body the extrusion goes up to", ("Vertex", "Face", "Body"),
                 single=True, height=26)
        self.number(lay, "Depth", "Depth")
        self.number(lay, "Offset", "Offset Distance")
        self.check(lay, "ReverseOffset", "Reverse offset")
        self.check(lay, "TranslateSurface", "Translate surface")
        self._draft_row(lay, "")
        self.check(lay, "CapEnd", "Cap end", "Closes the end of Direction 1 (closed profile)")
        lay = self.page("Direction 2", checkable="Direction2")
        self.combo(lay, "Condition2", EXTRUDE_ENDS2, "End Condition")
        self.box(lay, "UpTo2", "The vertex, face or body Direction 2 goes up to", ("Vertex", "Face", "Body"),
                 single=True, height=26)
        self.number(lay, "Depth2", "Depth")
        self.number(lay, "Offset2", "Offset Distance")
        self.check(lay, "ReverseOffset2", "Reverse offset")
        self.check(lay, "TranslateSurface2", "Translate surface")
        self._draft_row(lay, "2")
        self.check(lay, "CapEnd2", "Cap end", "Closes the end of Direction 2 (closed profile)")
        lay = self.page("Selected Contours")
        self.box(lay, "Profile", "Sketch, edges or faces to extrude", ("Sketch", "Edge", "Face"), height=90)
        self.order.remove("Profile")
        self.order.insert(0, "Profile")

    def set(self, prop, value):
        if prop in ("Draft", "DraftAngle", "DraftOutward") and not self.busy:
            setattr(self.obj, SHARP_DRAFT, True)
        if prop in ("CapEnd", "CapEnd2") and not self.busy:
            setattr(self.obj, CAP_EACH, True)
        super().set(prop, value)

    def _draft_row(self, lay, n):
        """Boss-Extrude's draft row (look audit AA1): the Draft On/Off button at the left, the angle beside it,
        Draft outward under it. n: "" for Direction 1, "2" for Direction 2."""
        holder = QtWidgets.QVBoxLayout()
        draft = self.flip("Draft" + n, "Draft On/Off")
        from . import icons
        pic = icons.family("FEATURES_DRAFT")
        if pic.isNull():
            draft.setText("Draft")
        else:
            draft.setIcon(pic)
        r = self.row(lay, draft, self.number(holder, "DraftAngle" + n, "Draft Angle", suffix="°", hi=89.0))
        r.setAlignment(draft, QtCore.Qt.AlignLeft)
        self.check(lay, "DraftOutward" + n, "Draft outward")

    def _combo_only(self, prop, values, tip):
        holder = QtWidgets.QVBoxLayout()
        c = self.combo(holder, prop, values, tip)
        return c

    def update_fields(self):
        o, f = self.obj, self.fields
        up = o.Condition in ("Up To Vertex", "Up To Surface", "Offset From Surface", "Up To Body")
        self.boxes["UpTo"].setVisible(up)
        self.boxes["UpTo"].kinds = _upto_kinds(o.Condition)
        f["Depth"].setVisible(o.Condition in ("Blind", "Mid Plane"))
        for name in ("Offset", "ReverseOffset", "TranslateSurface"):
            f[name].setVisible(o.Condition == "Offset From Surface")
        f["FromOffset"].setVisible(o.From == "Offset")
        f["FromReverse"].setVisible(o.From == "Offset")
        self.boxes["FromEntity"].setVisible(o.From in ("Surface/Face/Plane", "Vertex"))
        self.boxes["FromEntity"].kinds = ("Vertex",) if o.From == "Vertex" else ("Face", "Plane")
        f["DraftAngle"].setVisible(o.Draft)
        f["DraftOutward"].setVisible(o.Draft)
        closed = bool(o.Profile) and all(w.isClosed() for w in _safe(wires, o.Profile))
        f["Draft"].setEnabled(True)            # open profiles draft too (SolidWorks)
        f["CapEnd"].setVisible(closed or o.CapEnd)     # only a closed profile can be capped (no greyed box)
        on2 = o.Direction2 and o.Condition != "Mid Plane"
        _show_group(f["Direction2"], lambda: o.Condition != "Mid Plane")
        for w in (f["Condition2"], f["Depth2"], f["Offset2"], f["ReverseOffset2"], f["TranslateSurface2"],
                  self.boxes["UpTo2"], f["Draft2"]):
            w.setVisible(on2)
        f["DraftAngle2"].setVisible(on2 and o.Draft2)
        f["DraftOutward2"].setVisible(on2 and o.Draft2)
        f["CapEnd2"].setVisible(on2 and (closed or o.CapEnd2))
        if on2:
            self.boxes["UpTo2"].setVisible(o.Condition2 != "Blind")
            self.boxes["UpTo2"].kinds = _upto_kinds(o.Condition2)
            f["Depth2"].setVisible(o.Condition2 == "Blind")
            for name in ("Offset2", "ReverseOffset2", "TranslateSurface2"):
                f[name].setVisible(o.Condition2 == "Offset From Surface")


def _upto_kinds(condition):
    return {"Up To Vertex": ("Vertex",), "Up To Body": ("Body",)}.get(condition, ("Face", "Plane"))


def _show_group(tick, wanted, later=True):
    """Show or hide the whole group the check box belongs to, as wanted() says. The box itself stays hidden: it is
    in the group's title. While the page is being built it is in no group yet."""
    try:
        group = tick.parentWidget()
        while group is not None and not group.inherits("QSint::ActionGroup"):
            group = group.parentWidget()
        if group is not None:
            if group.isHidden() == wanted():
                group.setVisible(wanted())
        elif later:
            QtCore.QTimer.singleShot(0, lambda: _show_group(tick, wanted, False))
    except (ReferenceError, RuntimeError):
        pass                        # the page was closed in between


def _safe(fn, *a):
    try:
        return fn(*a)
    except Exception as _fw_err:
        _fw_log("surfacepms.py:2402", _fw_err)
        return []


class RevolvePanel(Panel):
    TITLE = "Surface-Revolve"
    KIND = "SurfaceRevolve"

    def build(self):
        lay = self.page("Axis of Revolution")
        self.box(lay, "Axis", "Axis of Revolution: a centerline, line, edge or axis", ("Line",), single=True, height=26)
        lay = self.page("Direction1")      # SolidWorks' Surface-Revolve writes Direction1 / Direction2 (no space), as Revolve
        c = QtWidgets.QVBoxLayout()
        self.row(lay, self.flip("Reverse", "Reverse Direction"), self.combo(c, "Condition", REVOLVE_ENDS, "Revolve Type"))
        self.box(lay, "UpTo", "The vertex, face or plane the revolve goes up to", ("Vertex",), single=True, height=26)
        self.number(lay, "Angle", "Angle", suffix="°", hi=360.0)
        self.number(lay, "Offset", "Offset Distance")
        self.check(lay, "ReverseOffset", "Reverse offset")
        lay = self.page("Direction2", checkable="Direction2")
        self.combo(lay, "Condition2", REVOLVE_ENDS2, "Revolve Type")
        self.box(lay, "UpTo2", "The vertex, face or plane Direction 2 goes up to", ("Vertex",), single=True, height=26)
        self.number(lay, "Angle2", "Angle", suffix="°", hi=360.0)
        self.number(lay, "Offset2", "Offset Distance")
        self.check(lay, "ReverseOffset2", "Reverse offset")
        lay = self.page("Selected Contours")
        self.box(lay, "Profile", "Sketch, edges or faces to revolve", ("Sketch", "Edge", "Face"), height=90)
        self.order.remove("Profile")
        self.order.insert(0, "Profile")

    def _store(self, prop, entries):
        if prop in ("UpTo", "UpTo2"):
            setattr(self.obj, ENDS_ON_FACE, True)
        super()._store(prop, entries)

    def update_fields(self):
        o, f = self.obj, self.fields
        self.boxes["UpTo"].setVisible(o.Condition not in ("Blind", "Mid-Plane"))
        self.boxes["UpTo"].kinds = _upto_kinds(o.Condition)
        f["Angle"].setVisible(o.Condition in ("Blind", "Mid-Plane"))
        f["Offset"].setVisible(o.Condition == "Offset From Surface")
        f["ReverseOffset"].setVisible(o.Condition == "Offset From Surface")
        _show_group(f["Direction2"], lambda: o.Condition != "Mid-Plane")
        on2 = o.Direction2 and o.Condition != "Mid-Plane"
        f["Condition2"].setVisible(on2)
        self.boxes["UpTo2"].setVisible(on2 and o.Condition2 != "Blind")
        self.boxes["UpTo2"].kinds = _upto_kinds(o.Condition2)
        f["Angle2"].setVisible(on2 and o.Condition2 == "Blind")
        f["Offset2"].setVisible(on2 and o.Condition2 == "Offset From Surface")
        f["ReverseOffset2"].setVisible(on2 and o.Condition2 == "Offset From Surface")


class SweepPanel(Panel):
    TITLE = "Surface-Sweep"
    KIND = "SurfaceSweep"

    def build(self):
        lay = self.page("Profile and Path")
        kinds = QtWidgets.QWidget()        # its own parent, so the two radios are exclusive only together
        kl = QtWidgets.QVBoxLayout(kinds)
        kl.setContentsMargins(0, 0, 0, 0)
        self.radios = {}
        for name in SWEEP_PROFILES:
            r = QtWidgets.QRadioButton(name)
            r.setObjectName("SWSurf" + name.replace(" ", ""))
            r.setChecked(self.obj.ProfileType == name)
            r.toggled.connect(lambda on, n=name: on and self.set("ProfileType", n))
            self.radios[name] = r
            kl.addWidget(r)
        lay.addWidget(kinds)
        self.box(lay, "Profile", "Profile: a sketch, edges or a face", ("Sketch", "Edge", "Face"), single=True,
                 height=26)
        self.box(lay, "Path", "Path: a sketch or edges", ("Sketch", "Edge"), height=50)
        ways = QtWidgets.QWidget()
        wl = QtWidgets.QVBoxLayout(ways)
        wl.setContentsMargins(0, 0, 0, 0)
        self.ways = {}
        for name in SWEEP_DIRECTIONS:
            r = QtWidgets.QRadioButton(name)
            r.setObjectName("SWSurf" + name.replace(" ", ""))
            r.setToolTip("The profile is part way along the path: sweep one way, the other, or both")
            r.setChecked(self.obj.SweepDirection == name)
            r.toggled.connect(lambda on, n=name: on and self.set("SweepDirection", n))
            self.ways[name] = r
            wl.addWidget(r)
        lay.addWidget(ways)
        self.fields["SweepDirection"] = ways
        self.number(lay, "Diameter", "Diameter")
        lay = self.page("Guide Curves")
        self.box(lay, "Guides", "Guide curves: sketches or edges, each starting on the profile", ("Sketch", "Edge"),
                 height=60)
        up, down = QtWidgets.QPushButton("Move Up"), QtWidgets.QPushButton("Move Down")
        up.setObjectName("SWSurfGuideUp")
        down.setObjectName("SWSurfGuideDown")
        up.clicked.connect(lambda: self.move("Guides", -1))
        down.clicked.connect(lambda: self.move("Guides", 1))
        self.row(lay, up, down)
        self.check(lay, "MergeSmooth", "Merge smooth faces",
                   "Off: the sweep is split into faces where the path or a guide curve has a corner or joint")
        lay = self.page("Options")
        lay.addWidget(QtWidgets.QLabel("Profile orientation:"))
        self.combo(lay, "Orientation", SWEEP_ORIENTATIONS, "Profile orientation")
        lay.addWidget(QtWidgets.QLabel("Profile twist:"))
        self.combo(lay, "Twist", SWEEP_TWISTS, "Profile twist")
        self.box(lay, "DirectionVector", "Direction vector: a line, edge, face or plane", ("Line", "Face", "Plane"),
                 single=True, height=26)
        self.combo(lay, "TwistUnit", TWIST_UNITS, "Twist control")
        holder = QtWidgets.QVBoxLayout()
        self.row(lay, self.flip("TwistReverse", "Reverse Direction"),
                 self.number(holder, "TwistValue", "Direction 1: the twist along the path", suffix="", lo=-1e6,
                             decimals=3, step=15.0))
        holder = QtWidgets.QVBoxLayout()
        self.row(lay, self.flip("TwistReverse2", "Reverse Direction (Direction 2)"),
                 self.number(holder, "TwistValue2", "Direction 2: the twist along the path", suffix="", lo=-1e6,
                             decimals=3, step=15.0))
        self.check(lay, "MergeTangent", "Merge tangent faces")
        self._preview(lay)

    def _tangency(self):
        lay = self.page("Start and End Tangency")
        for end in ("Start", "End"):
            lay.addWidget(QtWidgets.QLabel("%s tangency type:" % end))
            self.combo(lay, end + "Tangency", SWEEP_TANGENCY, "%s tangency type" % end)

    def _preview(self, lay):
        c = QtWidgets.QCheckBox("Show preview")
        c.setObjectName("SWSurfShowPreview")
        c.setChecked(True)
        self.shown = self.obj.ViewObject.Visibility
        c.toggled.connect(lambda on: setattr(self.obj.ViewObject, "Visibility", on))
        lay.addWidget(c)
        if self.KIND == "SurfaceSweep":
            self._tangency()
        from . import curvdisplay
        self.curv = curvdisplay.CurvatureDisplay(lambda: curvdisplay.shown(self.obj))
        self.curv.setTitle("")           # the group's title already says Curvature Display (look audit AA4)
        self.curv.setFlat(True)
        self.page("Curvature Display").addWidget(self.curv)

    def set(self, prop, value):
        if prop == "TwistUnit" and not self.busy and value != self.obj.TwistUnit:
            per = {"Degrees": 1.0, "Radians": 180.0 / math.pi, "Turns": 360.0}     # the twist stays the same
            k = per[self.obj.TwistUnit] / per[value]
            self.busy = True
            for name in ("TwistValue", "TwistValue2"):
                v = getattr(self.obj, name) * k
                setattr(self.obj, name, v)
                self.fields[name].setValue(v)
            self.busy = False
        Panel.set(self, prop, value)

    def twists(self):
        """The Profile twist choices SolidWorks offers for this orientation and these guide curves."""
        o = self.obj
        out = ["None", "Specify Twist Value"]
        if o.Orientation == "Follow Path":
            out.append("Specify Direction Vector")
            if items(o.Path) and all(_kind(sub) == "Edge" for _src, sub in items(o.Path)):
                out.append("Tangent to Adjacent Faces")     # a path on the part's edges
            out.append("Natural")
        guides = len(items(o.Guides))
        if guides >= 1:
            out.append("Follow Path and 1st Guide Curve")
        if guides >= 2:
            out.append("Follow 1st and 2nd Guide Curves")
        return out

    def update_fields(self):
        o, f = self.obj, self.fields
        circular = o.ProfileType == "Circular Profile"
        self.boxes["Profile"].setVisible(not circular)
        f["Diameter"].setVisible(circular)
        if circular and self.active == "Profile":
            self.activate("Path")
        choices = self.twists()
        if o.Twist not in choices:
            o.Twist = "None"
        combo = f["Twist"]
        if [combo.itemText(i) for i in range(combo.count())] != choices:
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(choices)
            combo.blockSignals(False)
        combo.blockSignals(True)
        combo.setCurrentText(o.Twist)
        combo.blockSignals(False)
        value = o.Twist == "Specify Twist Value"
        halves = sweep_halves(o) if items(o.Path) and items(o.Profile) else None
        ways = halves is not None and None not in halves
        f["SweepDirection"].setVisible(ways)
        for name in ("TwistUnit", "TwistValue", "TwistReverse"):
            f[name].setVisible(value)
        for name in ("TwistValue2", "TwistReverse2"):
            f[name].setVisible(value and ways and o.SweepDirection != "Direction 1")
        for name in ("TwistValue", "TwistValue2"):
            f[name].setSuffix({"Degrees": "°", "Radians": " rad", "Turns": " turns"}[o.TwistUnit])
        self.boxes["DirectionVector"].setVisible(o.Twist == "Specify Direction Vector")


def _SurfaceDragSketch(box, obj, base):
    """loftsweep's Drag Sketch on a Surface-Loft: its profile sketches are the Profiles list (its Sections
    property is the centerline section count, not a list of profiles)."""
    class Drag(base):
        def profiles(self):
            f = self.feature()
            out = []
            for item in (getattr(f, "Profiles", None) or []) if f is not None else []:
                o = item[0] if isinstance(item, tuple) else item
                if o is not None and o.TypeId == "Sketcher::SketchObject" and o not in out:
                    out.append(o)
            return out
    return Drag(box, obj)


class LoftPanel(SweepPanel):
    TITLE = "Surface-Loft"
    KIND = "SurfaceLoft"

    def show_state(self, on_ok=False):
        fine = super().show_state(on_ok)
        warning = width_warning(self.obj) if fine and self.note is not None and not self.note.text() else ""
        if warning:
            self.note.setText(warning)
            self.note.setVisible(True)
        from . import joinhandles
        joinhandles.shown(self)
        return fine

    def __init__(self, obj, new):
        watch_width(obj)        # what an edit that was cancelled made of it
        places = list(getattr(obj, "ConnectorAt", None) or [])
        super().__init__(obj, new)
        self.saved["ConnectorAt"] = places      # with the Connectors, which are saved with the page's other settings
        if not new and not getattr(obj, "FwGuideRule", False):   # made by an older version: the present way from now on
            if _guide_runs(obj):
                self.rebuild()
        from . import joinhandles
        joinhandles.shown(self)

    def _close(self):
        super()._close()
        from . import joinhandles
        joinhandles.closed(self)

    def _changed(self):
        """After a change made in the view (joinhandles)."""
        self.sync()
        self.rebuild()

    def keeps(self, prop, obj, sub):
        # a connector that was set in the view can stand anywhere along an edge
        return prop == "Connectors" and _kind(sub) == "Edge" or super().keeps(prop, obj, sub)

    def build(self):
        lay = self.page("Profiles")
        self._group = []
        lst = self.box(lay, "Profiles", "Profiles in order: sketches, edges, faces, or a point at an end",
                       ("Sketch", "Edge", "Face", "Vertex"), height=110)
        lst.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        lst.customContextMenuRequested.connect(self._profile_menu)
        up, down = QtWidgets.QPushButton("Move Up"), QtWidgets.QPushButton("Move Down")
        up.setObjectName("SWSurfUp")
        down.setObjectName("SWSurfDown")
        up.clicked.connect(lambda: self.move("Profiles", -1))
        down.clicked.connect(lambda: self.move("Profiles", 1))
        # look-audit surflook-1120: no SelectionManager button in this row (SolidWorks has none; it made the page
        # 348 px wide and cut its right side off); SelectionManager is in the Profiles box's right-click menu
        self.row(lay, up, down)
        self.group_bar = QtWidgets.QFrame()
        bar = QtWidgets.QHBoxLayout(self.group_bar)
        bar.setContentsMargins(0, 0, 0, 0)
        self.group_buttons = QtWidgets.QButtonGroup(self.group_bar)
        self.group_buttons.setExclusive(True)
        for text, name, callback in (("Open Group", "SWSurfSMOpen", None),
                                     ("Closed Group", "SWSurfSMClosed", None),
                                     ("OK", "SWSurfSMOk", self._group_ok),
                                     ("Cancel", "SWSurfSMCancel", self._group_cancel)):
            button = QtWidgets.QToolButton()
            button.setText(text)
            button.setObjectName(name)
            if callback is None:
                button.setCheckable(True)
                self.group_buttons.addButton(button)
                if text == "Open Group":
                    self.group_open = button
                else:
                    self.group_closed = button
            else:
                button.clicked.connect(callback)
            bar.addWidget(button)
        lay.addWidget(self.group_bar)
        self.group_bar.hide()
        if connector_chains_on():
            # SolidWorks' Connectors (a corner on each profile; with more than one each, the loft is cut there)
            self.fields["ConnectorsLabel"] = QtWidgets.QLabel("Connectors:")
            lay.addWidget(self.fields["ConnectorsLabel"])
            self.box(lay, "Connectors", "Connectors: a corner on each profile, then another on each; the loft "
                     "joins the corners picked k-th on every profile", ("Vertex",), height=60)
        lay = self.page("Start/End Constraints")
        self.ends_note = QtWidgets.QLabel("The guide curves, the centerline or Close loft set the ends.")
        self.ends_note.setObjectName("SWSurfLoftEndsNote")
        self.ends_note.setWordWrap(True)
        self.ends_note.hide()
        lay.addWidget(self.ends_note)
        for end in ("Start", "End"):
            self.fields[end + "ConstraintLabel"] = QtWidgets.QLabel("%s constraint:" % end)
            lay.addWidget(self.fields[end + "ConstraintLabel"])
            self.combo(lay, end + "Constraint", LOFT_CONSTRAINTS, "%s constraint" % end)
            self.box(lay, end + "Vector", "%s direction vector: a line, edge, face or plane" % end, ("Line", "Face", "Plane"),
                     single=True, height=26)
            holder = QtWidgets.QVBoxLayout()
            self.row(lay, self.flip(end + "DraftReverse", "Reverse Direction (draft)"),
                     self.number(holder, end + "Draft", "Draft angle", suffix="°", hi=89.0))
            holder = QtWidgets.QVBoxLayout()
            self.row(lay, self.flip(end + "Reverse", "Reverse Direction"),
                     self.number(holder, end + "Length", "%s Tangent Length" % end, suffix="", hi=10.0, step=0.1))
            # SolidWorks' Apply to all under the tangent length: off, each segment of the profile has its own
            self.check(lay, end + "ApplyAll", "Apply to all", "One tangent length for the whole profile; clear it to "
                       "give each segment its own")
            table = QtWidgets.QTableWidget(0, 2)
            table.setObjectName("SWSurf%sLengths" % end)
            table.setHorizontalHeaderLabels(["Segment", "Tangent length"])
            table.verticalHeader().hide()
            table.horizontalHeader().setStretchLastSection(True)
            table.setMaximumHeight(110)
            table.itemChanged.connect(lambda item, e=end: self._segment_length(e, item))
            lay.addWidget(table)
            self.fields[end + "Lengths"] = table
        lay = self.page("Guide Curves")
        lay.addWidget(QtWidgets.QLabel("Guide curves influence:"))
        self.combo(lay, "GuideInfluence", GUIDE_INFLUENCE, "How far along the profile each guide curve pulls it")
        self.box(lay, "Guides", "Guide curves: sketches or edges crossing every profile", ("Sketch", "Edge"), height=60)
        up, down = QtWidgets.QPushButton("Move Up"), QtWidgets.QPushButton("Move Down")
        up.setObjectName("SWSurfGuideUp")
        down.setObjectName("SWSurfGuideDown")
        up.clicked.connect(lambda: self.move("Guides", -1))
        down.clicked.connect(lambda: self.move("Guides", 1))
        self.row(lay, up, down)
        if guide_tangency_on():
            for k in range(1, GUIDE_SLOTS + 1):
                self.fields["Guide%dTangencyLabel" % k] = QtWidgets.QLabel("Guide %d tangency type:" % k)
                lay.addWidget(self.fields["Guide%dTangencyLabel" % k])
                self.combo(lay, "Guide%dTangency" % k, GUIDE_TANGENCY,
                           "How the loft leaves guide curve %d: square to the guide's plane, along a direction "
                           "vector, or tangent to the face the guide is an edge of" % k)
            self.box(lay, "GuideVector", "Guide direction vector: a line, edge or flat face", ("Line", "Edge", "Face"),
                     single=True, height=26)
        lay = self.page("Centerline Parameters")
        self.box(lay, "Centerline", "Centerline: a sketch or edges the sections stay square to", ("Sketch", "Edge"),
                 single=True, height=26)
        # SolidWorks: Number of sections under the centerline (shown once a centerline is picked)
        label = QtWidgets.QLabel("Number of sections:")
        lay.addWidget(label)
        spin = QtWidgets.QSpinBox()
        spin.setObjectName("SWSurfSections")
        spin.setToolTip("Number of sections: more sections follow the centerline more closely")
        spin.setRange(2, 100)
        spin.setValue(int(getattr(self.obj, "Sections", 12) or 12))
        spin.setKeyboardTracking(False)
        spin.valueChanged.connect(lambda v: self.set("Sections", int(v)))
        lay.addWidget(spin)
        self.fields["Sections"], self.fields["SectionsLabel"] = spin, label
        # look-audit AA4: SolidWorks' Surface-Loft has the Sketch Tools group as the solid Loft does (Drag Sketch,
        # Undo sketch drag), between Centerline Parameters and Options
        lay = self.page("Sketch Tools")
        try:
            from . import loftsweep
            self.drag_sketch = _SurfaceDragSketch(lay.parentWidget(), self.obj, loftsweep._DragSketch)
        except Exception as _fw_err:
            _fw_log("surfacepms.py:loft sketch tools", _fw_err)
        lay = self.page("Options")
        self.check(lay, "MergeTangent", "Merge tangent faces")
        self.check(lay, "Close", "Close loft")
        self._preview(lay)
        self.check(lay, "MicroTolerance", "Micro tolerance")     # after Show preview, as SolidWorks lists them

    def _profile_entries(self):
        """The Profiles box's rows: [[(obj, sub)], ...], a SelectionManager group as one row."""
        return groups(self.obj.Profiles, getattr(self.obj, "ProfileGroups", None))

    def sync(self):
        super().sync()
        lst = self.boxes["Profiles"]
        lst.clear()
        number = 0
        for group in self._profile_entries():
            if len(group) > 1:
                number += 1
                try:
                    closed = group_wire(group)[1]
                except ValueError:
                    closed = False
                lst.addItem("%s Group<%d>" % ("Closed" if closed else "Open", number))
            else:
                lst.addItem(_name(*group[0]))
        from . import joinhandles
        joinhandles.tell_places(self)

    def _store(self, prop, entries):
        if prop == "Connectors" and not entries and hasattr(self.obj, "ConnectorAt"):
            self.obj.ConnectorAt = []
        if prop != "Profiles":
            return super()._store(prop, entries)
        if entries and all(isinstance(e, tuple) for e in entries):     # a flat list (the base sync's filter)
            keep = set(entries)
            rows = [[e for e in r if e in keep] for r in self._profile_entries()]
            rows = [r for r in rows if r]
        else:
            rows = [e if isinstance(e, list) else [e] for e in entries]
        sizes = [len(r) for r in rows]
        setattr(self.obj, "Profiles", [(o, [s]) for r in rows for o, s in r])
        self.obj.ProfileGroups = sizes if any(n > 1 for n in sizes) else []

    def toggle(self, prop, obj, sub):
        if prop != "Profiles":
            return super().toggle(prop, obj, sub)
        rows = self._profile_entries()
        if [(obj, sub)] in rows:
            rows.remove([(obj, sub)])
        else:
            rows.append([(obj, sub)])
        self._store(prop, rows)
        self.sync()
        self.rebuild()

    def _remove_row(self, prop, row):
        rows = self._profile_entries() if prop == "Profiles" else items(getattr(self.obj, prop))
        if 0 <= row < len(rows):
            if prop == "Connectors":
                from . import loftjoin
                loftjoin.removed(self.obj, row)     # its place on an edge goes with it
            del rows[row]
            self._store(prop, rows)
            self.sync()
            self.rebuild()

    def remove_current(self, prop):
        self._remove_row(prop, self.boxes[prop].currentRow())

    def move(self, prop, step):
        if prop != "Profiles":
            return super().move(prop, step)
        rows = self._profile_entries()
        lst = self.boxes[prop]
        row = lst.currentRow()
        to = row + step
        if 0 <= row < len(rows) and 0 <= to < len(rows):
            rows[row], rows[to] = rows[to], rows[row]
            self._store(prop, rows)
            self.sync()
            lst.setCurrentRow(to)
            self.rebuild()

    def _profile_menu(self, pos):
        lst = self.boxes["Profiles"]
        menu = QtWidgets.QMenu(lst)
        action = menu.addAction("SelectionManager")
        if menu.exec_(lst.mapToGlobal(pos)) == action:
            self._start_group()

    def _start_group(self):
        self.activate("Profiles")
        if self.group_bar.isHidden():
            self._group = []
            self.group_open.setChecked(True)
            self.group_bar.show()

    def take(self, obj, sub):
        if not self.group_bar.isHidden() and _kind(sub) == "Edge":
            entry = (obj, sub)
            if entry in self._group:
                self._group.remove(entry)
            else:
                self._group.append(entry)
            return True
        return super().take(obj, sub)

    def _group_ok(self):
        """SelectionManager OK: the picked edges go in Profiles as one Open/Closed Group."""
        group = list(self._group)
        try:
            if len(group) < 1 or any(o is not group[0][0] for o, sub in group):
                raise ValueError(GROUP_MESSAGE)
            closed = group_wire(group)[1]
            if self.group_closed.isChecked() and not closed:
                raise ValueError(GROUP_MESSAGE)
        except ValueError:
            if self.note is not None:
                self.note.setText(GROUP_MESSAGE)
                self.note.show()
            return False
        rows = self._profile_entries()
        rows.append(group)
        self._store("Profiles", rows)
        self._group_cancel()
        self.sync()
        self.rebuild()
        return True

    def _group_cancel(self):
        self._group = []
        self.group_bar.hide()
        if self.note is not None:
            self.note.clear()
            self.note.hide()

    def update_fields(self):
        o, f = self.obj, self.fields
        free = not (o.Guides or o.Centerline or o.Close)
        for name in ("Sections", "SectionsLabel"):
            if name in f:
                f[name].setVisible(bool(o.Centerline))
        if "Guide1Tangency" in f:
            try:
                count = len(wires(o.Guides))
            except Exception:
                count = 0
            for k in range(1, GUIDE_SLOTS + 1):
                f["Guide%dTangency" % k].setVisible(count >= k)
                f["Guide%dTangencyLabel" % k].setVisible(count >= k)
            if "GuideVector" in self.boxes:
                self.boxes["GuideVector"].setVisible(any(getattr(o, "Guide%dTangency" % k, "None") == "Direction Vector"
                                                         for k in range(1, min(count, GUIDE_SLOTS) + 1)))
        if getattr(self, "ends_note", None) is not None:
            self.ends_note.setVisible(not free)
        for end in ("Start", "End"):
            if not free and getattr(o, end + "Constraint") not in ("None", "Default"):
                setattr(o, end + "Constraint", "Default")   # guides, a centerline or Close loft set the ends
                f[end + "Constraint"].blockSignals(True)
                f[end + "Constraint"].setCurrentText("Default")
                f[end + "Constraint"].blockSignals(False)
            kind = getattr(o, end + "Constraint")
            # guides, a centerline or Close loft set the ends: the lists go and a note says so (no greyed lists)
            f[end + "Constraint"].setVisible(free)
            f[end + "ConstraintLabel"].setVisible(free)
            self.boxes[end + "Vector"].setVisible(kind == "Direction Vector")
            for name in ("Draft", "DraftReverse", "Length", "Reverse"):
                f[end + name].setVisible(kind not in ("None", "Default") and
                                         not (name in ("Draft", "DraftReverse") and kind.endswith("To Face")))
            if end + "ApplyAll" in f:
                f[end + "ApplyAll"].setVisible(kind not in ("None", "Default"))
                self._fill_lengths(end, kind)

    def _end_segments(self, end):
        """How many segments the end's profile has (0 when it cannot be told)."""
        try:
            ps = profiles(self.obj.Profiles, getattr(self.obj, "ProfileGroups", None))
            p = ps[0] if end == "Start" else ps[-1]
            return 0 if isinstance(p, Part.Vertex) else len(p.Edges)
        except Exception:
            return 0

    def _fill_lengths(self, end, kind):
        """The per-segment table: shown with Apply to all off, one row per segment of the end profile."""
        o, table = self.obj, self.fields.get(end + "Lengths")
        if table is None:
            return
        count = self._end_segments(end)
        show = kind not in ("None", "Default") and not getattr(o, end + "ApplyAll", True) and count > 0
        table.setVisible(show)
        if not show:
            return
        given = list(getattr(o, end + "Lengths", []) or [])
        whole = float(getattr(o, end + "Length"))
        values = [float(given[i]) if i < len(given) else whole for i in range(count)]
        if values != given:
            o.__setattr__(end + "Lengths", values)
        table.blockSignals(True)
        table.setRowCount(count)
        for i, v in enumerate(values):
            name = QtWidgets.QTableWidgetItem("Segment<%d>" % (i + 1))
            name.setFlags(name.flags() & ~QtCore.Qt.ItemIsEditable)
            table.setItem(i, 0, name)
            table.setItem(i, 1, QtWidgets.QTableWidgetItem("%g" % v))
        table.blockSignals(False)

    def _segment_length(self, end, item):
        """A tangent length typed for one segment."""
        if self.busy or item.column() != 1:
            return
        try:
            v = max(0.0, min(10.0, float(item.text().replace(",", "."))))
        except ValueError:
            self.sync()
            return
        values = list(getattr(self.obj, end + "Lengths", []) or [])
        while len(values) <= item.row():
            values.append(float(getattr(self.obj, end + "Length")))
        values[item.row()] = v
        setattr(self.obj, end + "Lengths", values)
        self.rebuild()


class KnitPanel(Panel):
    TITLE = "Knit Surface"        # the PropertyManager's title (SW read 11-20); the feature is Surface-Knit1
    KIND = "SurfaceKnit"

    def build(self):
        lay = self.page("Selections")
        self.box(lay, "Surfaces", "Surfaces and faces to knit", ("Body", "Face"), height=110)
        self.check(lay, "CreateSolid", "Create solid")
        self.solid_note = QtWidgets.QLabel("")
        self.solid_note.setObjectName("SWSurfCreateSolidNote")
        self.solid_note.setWordWrap(True)
        self.solid_note.setStyleSheet("color: #c00000;")
        self.solid_note.setVisible(False)
        lay.addWidget(self.solid_note)
        self.check(lay, "MergeEntities", "Merge entities")
        lay = self.page("Gap Control", checkable="GapControl")
        self.gap_labels = [QtWidgets.QLabel("Knitting tolerance:"), QtWidgets.QLabel("Show gaps in range:")]
        lay.addWidget(self.gap_labels[0])
        self.number(lay, "Tolerance", "Knitting tolerance", lo=1e-7, decimals=4, step=0.001)
        lay.addWidget(self.gap_labels[1])
        self.number(lay, "GapMin", "Smallest gap shown", decimals=4, step=0.001)
        self.number(lay, "GapMax", "Largest gap shown", decimals=4, step=0.01)
        for name in ("Tolerance", "GapMin", "GapMax"):
            # SolidWorks shows the knitting tolerance finer than the part's decimals (0.0025mm): the
            # page-wide unit pass would round it to 0.00
            self.fields[name].setProperty("fw_keep_mm", True)
        self.gaplist = QtWidgets.QListWidget()
        self.gaplist.setObjectName("SWSurfGapList")
        self.gaplist.setToolTip("Gaps in range: tick a gap to knit across it")
        self.gaplist.setMaximumHeight(90)
        self.gaplist.itemChanged.connect(self._gap_ticked)
        self.gaplist.setContextMenuPolicy(QtCore.Qt.CustomContextMenu)
        self.gaplist.customContextMenuRequested.connect(self._gap_menu)
        lay.addWidget(self.gaplist)
        self.gaps = QtWidgets.QLabel("")
        self.gaps.setObjectName("SWSurfGaps")
        lay.addWidget(self.gaps)

    def take(self, obj, sub):
        """A click on a surface body's face knits the whole surface (its Selections row is the surface, as
        SolidWorks lists it); a face of a solid stays one face."""
        if sub and _kind(sub) == "Face" and not _is_sketch(obj):
            try:
                whole = Part.getShape(obj)
                if not whole.Solids and len(whole.Faces) >= 1:
                    sub = ""
            except Exception as _fw_err:
                _fw_log("surfacepms.py:knit-take", _fw_err)
        return Panel.take(self, obj, sub)

    def _gap_ticked(self, item):
        if self.busy:
            return
        keys = list(self.obj.GapKeys)
        shown = set(keys)
        ticked = [k for k in self.obj.GapsKnit if k not in shown]       # ticks on gaps out of range stay
        ticked += [keys[i] for i in range(min(self.gaplist.count(), len(keys)))
                   if self.gaplist.item(i).checkState() == QtCore.Qt.Checked]
        self.set("GapsKnit", ticked)

    def _gap_menu(self, pos):
        """Right-click on a listed gap: Increase Tolerance (the knitting tolerance just past this gap, so it
        and every smaller gap are knit) and Decrease Tolerance (just under the largest gap the tolerance
        knits now, so that one opens again and is listed)."""
        item = self.gaplist.itemAt(pos)
        menu = QtWidgets.QMenu(self.gaplist)
        menu.setObjectName("SWSurfGapMenu")
        up = menu.addAction("Increase Tolerance")
        row = self.gaplist.row(item) if item is not None else -1
        up.setEnabled(0 <= row < len(self.obj.GapKeys))
        up.triggered.connect(lambda checked=False: self.increase_tolerance(row))
        down = menu.addAction("Decrease Tolerance")
        down.setEnabled(bool(self.closed_gaps()))
        down.triggered.connect(lambda checked=False: self.decrease_tolerance())
        menu.popup(self.gaplist.viewport().mapToGlobal(pos))
        self._menu = menu
        return menu

    def increase_tolerance(self, row):
        keys = list(self.obj.GapKeys)
        if not 0 <= row < len(keys):
            return None
        size = float(keys[row].split("|")[0])
        tol = size * 1.001 + 1e-6
        self.set("Tolerance", tol)
        return tol

    def closed_gaps(self):
        """Sizes of the gaps the knitting tolerance closes now (not ticks), smallest first."""
        try:
            faces = []
            for o, sub in items(self.obj.Surfaces):
                faces.extend(_shape(o, sub).Faces)
            if not faces:
                return []
            tol = self.obj.Tolerance.Value
            return [g[0] for g in _gaps(_sew(faces, 1e-4), 0.0, tol + 1e-9) if g[0] <= tol]
        except Exception:
            return []

    def decrease_tolerance(self):
        closed = self.closed_gaps()
        if not closed:
            return None
        below = [g for g in closed if g < closed[-1] - 1e-9]
        tol = max(closed[-1] * 0.999, (below[-1] * 1.001 + 1e-6) if below else 1e-7)
        tol = max(tol, 1e-7)
        self.set("Tolerance", tol)
        return tol

    def update_fields(self):
        o = self.obj
        for name in ("Tolerance", "GapMin", "GapMax"):
            self.fields[name].setVisible(o.GapControl)
        self.gaplist.setVisible(o.GapControl)
        was, self.busy = self.busy, True
        self.gaplist.clear()
        for k, text in enumerate(o.GapList, 1):
            item = QtWidgets.QListWidgetItem("Gap %d  %s" % (k, text))
            item.setFlags(item.flags() | QtCore.Qt.ItemIsUserCheckable)
            key = o.GapKeys[k - 1] if k <= len(o.GapKeys) else None
            item.setCheckState(QtCore.Qt.Checked if key in o.GapsKnit else QtCore.Qt.Unchecked)
            self.gaplist.addItem(item)
        self.busy = was
        self.gaps.setText("Open edges: %d" % o.Gaps)
        closed = o.Shape is not None and not o.Shape.isNull() and (o.Shape.ShapeType == "Solid" or (
            o.Shape.ShapeType == "Shell" and o.Shape.isClosed()))
        self.fields["CreateSolid"].setVisible(closed or o.CreateSolid)     # shown once the surfaces close a volume

    def rebuild(self):
        super().rebuild()
        self.update_fields()

    _fields_before = update_fields

    def update_fields(self):
        """SolidWorks: Create solid is always there and can be ticked; when the knit does not close a
        volume the page says so (the box was greyed or hidden until the surfaces closed: a dead
        control). With Gap Control off its headings go with its fields."""
        self._fields_before()
        o = self.obj
        for label in getattr(self, "gap_labels", []):
            label.setVisible(bool(o.GapControl))
        box = self.fields.get("CreateSolid")
        if box is not None:
            box.setVisible(True)
            box.setEnabled(True)
        note = getattr(self, "solid_note", None)
        if note is not None:
            closed = o.Shape is not None and not o.Shape.isNull() and (o.Shape.ShapeType == "Solid" or (
                o.Shape.ShapeType == "Shell" and o.Shape.isClosed()))
            note.setText("The surfaces do not close a volume, so no solid is made (%d open edges)." % o.Gaps)
            note.setVisible(bool(o.CreateSolid) and not closed)


def _wrap_check(check):
    """A check box whose long text wraps on two lines instead of widening the pane past 300 px:
    the box keeps no text and a word-wrapped label beside it toggles it when clicked."""
    text = check.text()
    holder = QtWidgets.QWidget()
    row = QtWidgets.QHBoxLayout(holder)
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(4)
    label = QtWidgets.QLabel(text)
    label.setWordWrap(True)
    label.setObjectName(check.objectName() + "Label")
    label.setToolTip(check.toolTip())
    label.mousePressEvent = lambda event, c=check: c.toggle()
    check.setText("")
    check.setAccessibleName(text)
    owner = _layout_holding(check)
    if owner is None:
        return check
    index = owner.indexOf(check)
    owner.removeWidget(check)
    row.addWidget(check, 0, QtCore.Qt.AlignTop)
    row.addWidget(label, 1)
    owner.insertWidget(index, holder)
    return check


def _layout_holding(widget):
    lay = widget.parentWidget().layout() if widget.parentWidget() is not None else None
    stack = [lay] if lay is not None else []
    while stack:
        l = stack.pop()
        if l.indexOf(widget) >= 0 and isinstance(l, QtWidgets.QBoxLayout):
            return l
        for i in range(l.count()):
            sub = l.itemAt(i).layout()
            if sub is not None:
                stack.append(sub)
    return None


class OffsetPanel(Panel):
    TITLE = "Offset Surface"      # the PropertyManager's title (SW read 11-20); the feature is Surface-Offset1
    KIND = "SurfaceOffset"

    def build(self):
        lay = self.page("Offset Parameters")
        self.box(lay, "Faces", "Surfaces or faces to offset", ("Face", "Body"), height=90)
        self.row(lay, self.flip("Flip", "Flip Offset Direction"), self._dist())
        c = self.check(lay, "SkipFailed", "Create offset surface without failed faces",
                       "Faces that cannot be offset by the distance are left out instead of failing the feature")
        _wrap_check(c)
        lay.setSpacing(4)
        lay.addStretch(1)        # SolidWorks packs the box, the Reverse + distance row and the check box

    def _dist(self):
        holder = QtWidgets.QVBoxLayout()
        return self.number(holder, "Distance", "Offset Distance", lo=0.0)


class RuledPanel(Panel):
    TITLE = "Ruled Surface"
    KIND = "SurfaceRuled"

    def build(self):
        lay = self.page("Type")
        kinds = QtWidgets.QWidget()        # its own parent: the radios are exclusive only with each other
        kl = QtWidgets.QVBoxLayout(kinds)
        kl.setContentsMargins(0, 0, 0, 0)
        self.radios = {}
        for name in RULED_TYPES:
            r = QtWidgets.QRadioButton(name)
            r.setObjectName("SWSurf" + name.replace(" ", ""))
            r.setChecked(self.obj.Type == name)
            r.toggled.connect(lambda on, n=name: on and self.set("Type", n))
            self.radios[name] = r
            kl.addWidget(r)
        lay.addWidget(kinds)
        lay = self.page("Distance/Direction")
        self.row(lay, self.flip("AlternateSide", "Alternate Side"), self._width())
        self.box(lay, "Vector", "Reference Vector: an edge, axis or face", ("Line", "Face"), single=True, height=26)
        self.number(lay, "Angle", "Angle", suffix="\u00b0", hi=180.0)
        lay = self.page("Edge Selection")
        self.box(lay, "Edges", "Edges the surface runs from", ("Edge",), height=90)
        alt = QtWidgets.QPushButton("Alternate Face")
        alt.setObjectName("SWSurfAlternateFace")
        alt.setToolTip("Measure from the other face at the edges")
        alt.setCheckable(True)
        alt.setChecked(bool(self.obj.AlternateFace))
        alt.toggled.connect(lambda on: self.set("AlternateFace", on))
        self.fields["AlternateFace"] = alt
        lay.addWidget(alt)
        lay = self.page("Options")
        self.check(lay, "TrimKnit", "Trim and knit")
        self.check(lay, "Connecting", "Connecting surface")
        self.order.remove("Edges")
        self.order.insert(0, "Edges")

    def _width(self):
        holder = QtWidgets.QVBoxLayout()
        return self.number(holder, "Distance", "Distance")

    def update_fields(self):
        t = self.obj.Type
        self.boxes["Vector"].setVisible(t in RULED_VECTOR)
        self.fields["Angle"].setVisible(t == "Tapered to Vector")
        self.fields["AlternateFace"].setVisible(t in RULED_TYPES[:2])


PANELS = {"SurfaceRuled": RuledPanel, "SurfaceExtrude": ExtrudePanel, "SurfaceRevolve": RevolvePanel, "SurfaceSweep": SweepPanel,
          "SurfaceLoft": LoftPanel, "SurfaceKnit": KnitPanel, "SurfaceOffset": OffsetPanel}


def _solid_features(body):
    skip = ("PartDesign::Body", "Sketcher::SketchObject", "PartDesign::Plane", "PartDesign::Line",
            "PartDesign::Point", "PartDesign::CoordinateSystem", "PartDesign::ShapeBinder", "PartDesign::SubShapeBinder")
    return [o for o in body.Group if o.TypeId.startswith("PartDesign::") and o.TypeId not in skip]


def _hide_row(obj):
    """ShowInTree off, now and once the tree has made the row (set before that, FreeCAD's tree still
    listed the row)."""
    if not App.GuiUp:
        return

    def hide(doc=obj.Document.Name, name=obj.Name):
        try:
            o = App.getDocument(doc).getObject(name)
            if o is not None and o.ViewObject is not None and o.ViewObject.ShowInTree:
                o.ViewObject.ShowInTree = False
        except Exception as _fw_err:
            _fw_log("surfacepms.py:hide_row", _fw_err)
    hide()
    try:
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, hide)
        QtCore.QTimer.singleShot(500, hide)
    except Exception as _fw_err:
        _fw_log("surfacepms.py:hide_row", _fw_err)


def solid_into_body(obj):
    """Knit with Create solid: SolidWorks' knitted solid is the part's solid body, so later features
    (Variable Size Fillet, Extruded Cut, Shell ...) work on it. Here the part's Body takes the knit
    as its base feature when the Body has no solid feature yet (a new part: a Body is made); with a
    solid already there the knit stays a body of its own, as SolidWorks' second solid body."""
    shape = obj.Shape
    if shape.isNull() or not shape.Solids:
        return None
    doc = obj.Document
    bodies = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    body = None
    try:
        body = Gui.ActiveDocument.ActiveView.getActiveObject("pdbody") if App.GuiUp else None
    except Exception:
        body = None
    if body is None and len(bodies) == 1:
        body = bodies[0]
    if body is None and not bodies:
        body = doc.addObject("PartDesign::Body", "Body")
    if body is None or body.BaseFeature is obj:
        return body
    if body.BaseFeature is not None or _solid_features(body):
        return None
    try:
        body.BaseFeature = obj
        doc.recompute()
        # FreeCAD lists the body's base as a "BaseFeature" row; SolidWorks shows only Surface-Knit1, and the
        # solid in Solid Bodies is named after it (surface run 11-27). The base row takes the knit's
        # name (invisible spaces keep it unique) and leaves the tree.
        for base in [o for o in body.Group if o.TypeId == "PartDesign::FeatureBase"]:
            try:
                from . import multibody
                multibody._set_label(base, obj.Label)
                _hide_row(base)
            except Exception as _fw_err:
                _fw_log("surfacepms.py:knit_base", _fw_err)
        if App.GuiUp:
            try:
                Gui.ActiveDocument.ActiveView.setActiveObject("pdbody", body)
            except Exception as _fw_err:
                _fw_log("surfacepms.py:3033", _fw_err)
            for o in (obj, body):
                try:
                    o.ViewObject.Visibility = o is body
                except Exception as _fw_err:
                    _fw_log("surfacepms.py:3038", _fw_err)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: knit solid into %s: %s\n" % (body.Label, error))
        return None
    return body


def make(doc, kind):
    from . import naming
    cls = FEATURES[kind]
    obj = doc.addObject("Part::FeaturePython", kind)
    cls(obj)
    if App.GuiUp:
        View(obj.ViewObject)
    obj.Label = naming.next_label(doc, cls.NAME)
    return obj


def start(kind):
    """The tool clicked: its PM opens with the first box active; picks made before go in."""
    doc = App.ActiveDocument
    if doc is None or Gui.Control.activeDialog():
        return None
    picks = []
    for s in Gui.Selection.getSelectionEx():
        for sub in s.SubElementNames or [""]:
            if sub or kind not in ("SurfaceKnit", "SurfaceOffset") or (_has_faces(s.Object) and not s.Object.Shape.Solids):
                picks.append((s.Object, sub))       # the feature made last often is still selected: a solid is no surface
    doc.openTransaction(FEATURES[kind].NAME)
    try:
        obj = make(doc, kind)
        panel = PANELS[kind](obj, True)
        Gui.Control.showDialog(panel)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    Gui.Selection.clearSelection()
    for o, sub in picks:
        if o is not obj:
            panel.take(o, sub)
    # SolidWorks: with the profile picked before the tool, the next empty box (Axis of Revolution, Path,
    # Direction) is the active one, so the next pick goes there (Alloy Wheel 2026, 5:10)
    if picks and panel.active == "Profile" and getattr(obj, "Profile", None):
        empty = next((p for p in panel.order if p != "Profile" and not panel.boxes[p].isHidden()
                      and not getattr(obj, p)), None)
        if empty is not None:
            panel.activate(empty)
    return obj


COMMANDS = {
    "SWStyle_SurfaceExtrude": ("SurfaceExtrude", "Extruded Surface", "A surface from an extruded sketch or edges."),
    "SWStyle_SurfaceRevolve": ("SurfaceRevolve", "Revolved Surface", "A surface from a sketch or edges revolved about an axis."),
    "SWStyle_SurfaceSweep": ("SurfaceSweep", "Swept Surface", "A surface swept along a path: a profile or a circle."),
    "SWStyle_SurfaceLoft": ("SurfaceLoft", "Lofted Surface", "A surface lofted through profiles in order."),
    "SWStyle_SurfaceKnit": ("SurfaceKnit", "Knit Surface", "Knits surfaces into one, into a solid when they close."),
    "SWStyle_SurfaceOffset": ("SurfaceOffset", "Offset Surface", "Offsets surfaces or faces by a distance."),
    "SWStyle_SurfaceRuled": ("SurfaceRuled", "Ruled Surface", "A strip of surface out from model edges: tangent or normal to the faces, or set by a vector."),
}


class _Cmd:
    def __init__(self, name):
        self.name = name

    def GetResources(self):
        kind, menu, tip = COMMANDS[self.name]
        return {"MenuText": menu, "ToolTip": tip, "Pixmap": ICONS[kind]}

    def Activated(self):
        kind = COMMANDS[self.name][0]
        sketch = _open_sketch() if kind in FROM_SKETCH else None
        if sketch is None and kind == "SurfaceExtrude" and not Gui.Selection.getSelectionEx():
            # SolidWorks (read 11-20): Extruded Surface with nothing picked opens "Extrude" with a message
            # and waits for a sketch, or a plane or flat face to sketch on, as Extruded Boss/Base does
            from . import sketchstart
            body = sketchstart._body()
            if body is not None:
                Gui.Control.showDialog(sketchstart.PlanePicker(body, title="Extrude", icon=EXTRUDE_ICON,
                                                               message=EXTRUDE_MESSAGE, feature=self.name))
                return
        if sketch is None:
            start(kind)
            return
        # SolidWorks: the tool clicked in an open sketch closes it and takes it as the profile
        doc = sketch.Document
        Gui.getDocument(doc.Name).resetEdit()
        doc.recompute()

        def go(tries=10):
            if Gui.Control.activeDialog() and tries > 0:
                QtCore.QTimer.singleShot(100, lambda: go(tries - 1))
                return
            Gui.Selection.clearSelection()
            Gui.Selection.addSelection(doc.Name, sketch.Name, "")
            start(kind)
        QtCore.QTimer.singleShot(0, go)

    def IsActive(self):
        if App.ActiveDocument is None:
            return False
        if COMMANDS[self.name][0] in FROM_SKETCH and _open_sketch() is not None:
            return True
        return not Gui.Control.activeDialog()


EXTRUDE_ICON = "Part_Extrude"          # as the Surface-Extrude page shows it (ICONS)
EXTRUDE_MESSAGE = ("Select:\n"
                   "1) An existing sketch to extrude.\n"
                   "2) A plane or a planar face to sketch the profile on.")


# the surface tools an open sketch is the profile of (Extruded/Revolved/Swept/Lofted Surface)
FROM_SKETCH = ("SurfaceExtrude", "SurfaceRevolve", "SurfaceSweep", "SurfaceLoft")


def _open_sketch():
    try:
        gdoc = Gui.ActiveDocument
        edit = gdoc.getInEdit() if gdoc is not None else None
        if edit is not None and editobj.type_id(edit) == "Sketcher::SketchObject":
            return editobj.of(edit)
    except Exception as _fw_err:
        _fw_log("surfacepms.py:3141", _fw_err)
    return None


def register():
    for name in COMMANDS:
        if Gui.Command.get(name) is None:
            Gui.addCommand(name, _Cmd(name))
    try:
        from . import radiatepm        # Radiate Surface's PropertyManager (parttools' feature)
        radiatepm.install()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Radiate Surface PM: %s\n" % error)
