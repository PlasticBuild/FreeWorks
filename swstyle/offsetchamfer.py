# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Offset Face and Face Face chamfers.

- Offset Face: picked edges (or faces: their edges). The chamfer's two lines are where the two
  faces at each edge, moved inward by D1 and D2 (Symmetric: D for both), meet, brought back
  onto the faces at right angles. On faces at 90 degrees that is the Distance Distance chamfer;
  on other angles the distances along the faces follow from the offsets, edge by edge.
  Multi Distance gives every item its own distances, Partial Edge Parameters (setbackfillet) stop
  the chamfer short of the edge's ends.
- Face Face: Face Set 1 and Face Set 2. The chamfer goes on the edges the two sets share, D1 from
  the first set and D2 from the second (Symmetric: D). Chord Width gives the width of the flat
  instead, Hold Line runs it out on a picked line. Two flat faces that do not touch are joined by
  a flat across what lies between them.

FreeCAD's Chamfer has one pair of distances along the faces for all edges, so this is a
PartDesign::FeaturePython of its own (Chamfer1 in the tree, same page): every edge gets its own
pair of distances, made in one chamfer by FreeCAD's Part Chamfer (multiradius.per_edge).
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
from . import keepover
from .facemerge import tidy

TYPE = "PartDesign::FeaturePython"
MODES = ("Offset Face", "Face Face")
METHODS = ("Distances", "Chord Width", "Hold Line")
ICONS = {"Offset Face": "FEATURES_CHAMFER_OFFSET_FACE", "Face Face": "FEATURES_CHAMFER_FACE_FACE"}


def is_offset_chamfer(obj):
    try:
        return obj.TypeId == TYPE and isinstance(obj.Proxy, OffsetChamferFeature)
    except Exception:
        return False


def _normal(face, point):
    u, v = face.Surface.parameter(point)
    n = face.normalAt(u, v)
    n.normalize()
    return n


def along_faces(solid, edge, faces, d_a, d_b):
    """(distance along faces[0], distance along faces[1]) of the chamfer whose lines are the
    faces moved inward by d_a and d_b."""
    m = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
    n_a, n_b = _normal(faces[0], m), _normal(faces[1], m)
    phi = n_a.getAngle(n_b)                 # between the outward normals
    theta = math.pi - phi                   # the angle between the faces (convex or concave)
    if theta < math.radians(1) or theta > math.radians(179):
        raise RuntimeError("An edge between faces that are (almost) flat or folded back cannot be chamfered.")
    s_a = (d_b + d_a * math.cos(theta)) / math.sin(theta)
    s_b = s_a * math.cos(theta) + d_a * math.sin(theta)
    return s_a, s_b


def _resolve(solid, item, kind, same):
    """Prefer the exact owner. A detached copy needs a unique geometric match."""
    if solid.findSubShape(item)[0] == kind:
        return item
    candidates = solid.Faces if kind == "Face" else solid.Edges
    if kind == "Face" and same is _same_face:
        # Do not integrate a perforated reference face for every candidate.
        area, center = item.Area, item.CenterOfMass
        same = lambda face, target: _same_trim(face, target, area, center)
    match = None
    for candidate in candidates:
        if same(candidate, item):
            if match is not None:
                raise RuntimeError("More than one item matches. Select the edge or face on the current body.")
            match = candidate
    return match


def _shared(solid, set1, set2):
    """[(edge, True where set 1 has its first face)] of the edges the two face sets share."""
    import Part
    sets = [[_resolve(solid, f, "Face", _same_face) for f in faces] for faces in (set1, set2)]
    if None in sets[0] + sets[1] or any(f.isSame(g) for f in sets[0] for g in sets[1]):
        raise RuntimeError("Select two different faces on the current body.")
    out, seen = [], set()
    for f1 in sets[0]:
        for f2 in sets[1]:
            for e in f1.Edges:
                index = solid.findSubShape(e)[1]
                if index in seen or f2.findSubShape(e)[0] != "Edge":
                    continue
                seen.add(index)
                anc = solid.ancestorsOfType(e, Part.Face)
                if len(anc) != 2:
                    raise RuntimeError("A chamfer edge must be between two faces.")
                out.append((e, anc[0].isSame(f1)))
    return out


def _followed(solid, set1, set2, shared):
    """shared and the edges that run on tangent from them, between faces tangent to the two sets."""
    from . import conicfillet, filletkinds
    wide = [[g for f in faces for g in filletkinds.tangent_faces(solid, _resolve(solid, f, "Face", _same_face))]
            for faces in (set1, set2)]
    if any(f.isSame(g) for f in wide[0] for g in wide[1]):
        return shared
    left = [(e, first) for e, first in _shared(solid, *wide) if not any(e.isSame(x) for x, _f in shared)]
    out = list(shared)
    for e, _first in out:           # grows as it goes
        for v in e.Vertexes:
            away = conicfillet._direction_at(e, v) * -1
            on = [row for row in left if any(v.isSame(w) for w in row[0].Vertexes)
                  and conicfillet._direction_at(row[0], v).getAngle(away) < 1e-3]
            out += on
            left = [row for row in left if row not in on]
    return out


def runs_on(obj):
    """Tangent propagation of a Face Face chamfer. One made before the choice was kept ran on along round
    edges (OpenCascade's chamfer) and stopped at the ends of straight ones."""
    if obj.FollowTangent or obj.StopAtTangent:
        return obj.FollowTangent
    from . import conicfillet
    try:
        faces = [obj.Base[0].Shape.getElement(s.split(".")[-1]) for s in obj.Base[1]]
        return not conicfillet.supported(obj.Base[0].Shape, [e for e, _f in _shared(obj.Base[0].Shape, faces[:1], faces[1:])])
    except Exception:
        return False


def chamfer_rows(solid, mode, edges, faces_set, d1, d2, sizes=None, width=0.0, split=1, follow=False):
    """[(edge index, distance along its first face, distance along its second)]. sizes: (d1, d2) of each
    of edges where they have their own. width: Face Face by the width of the flat. split: how many of
    faces_set are Face Set 1. follow: Face Face with Tangent propagation."""
    import Part
    work = []           # (edge, offset from its first face, offset from its second face)
    if mode == "Face Face":
        if not 0 < split < len(faces_set):
            raise RuntimeError("Select two faces.")
        shared = _shared(solid, faces_set[:split], faces_set[split:])
        if not shared:
            raise RuntimeError("The two faces must meet at an edge.")
        if follow:
            shared = _followed(solid, faces_set[:split], faces_set[split:], shared)
        for be, first_is_1 in shared:
            work.append((be, d1, d2) if first_is_1 else (be, d2, d1))
    else:
        for k, e in enumerate(edges):
            work.append((e,) + tuple(sizes[k] if sizes else (d1, d2)))
    swaps = set()
    if mode == "Offset Face" and any(abs(a - b) > 1.e-9 for _, a, b in work):
        from . import conicfillet
        swaps = conicfillet.rim_swaps(solid, [e for e, _, _ in work])
    rows = []
    for e, off_first, off_second in work:
        kind, i = solid.findSubShape(e)
        if kind != "Edge" or i <= 0:
            raise RuntimeError("Select the chamfer edge on the current body.")
        anc = solid.ancestorsOfType(e, Part.Face)
        if len(anc) != 2:
            raise RuntimeError("A chamfer edge must be between two faces.")
        if i in swaps:
            off_first, off_second = off_second, off_first
        if width:
            m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
            s_a = s_b = width / (2.0 * math.cos(_normal(anc[0], m).getAngle(_normal(anc[1], m)) / 2.0))
        else:
            # the offset of one face sets the distance along the other
            s_a, s_b = along_faces(solid, e, anc, off_first, off_second)
        rows.append((i, s_a, s_b))
    if not rows:
        raise RuntimeError("Select items to chamfer.")
    if min(min(a, b) for i, a, b in rows) <= 0:
        raise RuntimeError("Distances must be more than zero.")
    return rows


def cut_rows(solid, mode, rows):
    from . import multiradius
    if mode == "Face Face":
        # only where the two faces meet: OpenCascade's chamfer runs on along every edge tangent to
        # the picked one (round a filleted corner it chamfered the whole outline of the face,
        # 38 mm3 for an 8.5 mm3 chamfer). The flat-profile cut stops at the edge's ends.
        out = _prism_chamfer(solid, rows)
        if out is not None:
            return out
    try:
        return multiradius.per_edge(solid, "Chamfer", rows)
    except RuntimeError:
        # OpenCascade's chamfer leaves a bad solid where the edge runs into another chamfer (a
        # Vertex chamfer at its corner): SolidWorks makes it, so cut the chamfer's prism instead
        out = _prism_chamfer(solid, rows)
        if out is None:
            raise
        return out


def chamfer(solid, mode, edges, faces_set, d1, d2):
    """solid chamfered: Offset Face over edges, or Face Face between faces_set (two faces)."""
    return cut_rows(solid, mode, chamfer_rows(solid, mode, edges, faces_set, d1, d2))


def _over_features(solid, mode, rows, keep):
    """rows cut with the bosses and cuts inside the chamfer taken out first, then put back (Keep features)
    or left out; None when there are none."""
    import Part
    from . import conicfillet
    available = solid.Edges
    sizes = {}
    for i, a, b in rows:
        e = available[i - 1]
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        sizes[i] = (a, b, _normal(solid.ancestorsOfType(e, Part.Face)[0], m))
    order = sorted(sizes)
    clean, edges = conicfillet._without_features(solid, [available[i - 1] for i in order],
                                                 max(max(a, b) for _i, a, b in rows))
    if clean is solid or len(edges) != len(order):
        return None
    moved = []
    for i, e in zip(order, edges):
        a, b, first = sizes[i]
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        same = _normal(clean.ancestorsOfType(e, Part.Face)[0], m).dot(first) > 0.999
        moved.append((clean.findSubShape(e)[1],) + ((a, b) if same else (b, a)))
    return conicfillet._put_back(solid, clean, cut_rows(clean, mode, moved), keep=keep)


def hold_chamfer(solid, faces_set, split, lines, keep=True):
    """Face Face up to a hold line: the flat runs out on the picked line of one face, and as far from the
    edge on the other (or on the line picked there). A line that is not parallel to the edge makes the
    chamfer grow along it."""
    import Part
    from . import conicfillet
    shared = _shared(solid, faces_set[:split], faces_set[split:])
    if not shared:
        raise RuntimeError("The two faces must meet at an edge.")
    if any(h.Curve.TypeId not in ("Part::GeomLine", "Part::GeomLineSegment") for h in lines):
        raise RuntimeError("The hold line must be straight.")
    cuts, adds = [], []
    for e, _first in shared:
        faces = solid.ancestorsOfType(e, Part.Face)
        if e.Curve.TypeId not in ("Part::GeomLine", "Part::GeomLineSegment") or \
                any(f.Surface.TypeId != "Part::GeomPlane" for f in faces):
            raise RuntimeError("Hold Line works on straight edges between flat faces.")
        ends = [v.Point for v in e.Vertexes]
        t = ends[1] - ends[0]
        t.normalize()
        sides = [conicfillet._side(f, (ends[0] + ends[1]) * 0.5, t, f.normalAt(0, 0)) for f in faces]
        reach = []              # per face: how far the line is from the edge at its two ends
        for f, side in zip(faces, sides):
            n = f.normalAt(0, 0)
            line = next((h for h in lines if not h.isSame(e) and all(
                abs((v.Point - ends[0]).dot(n)) < 1e-6 for v in h.Vertexes)), None)
            if line is None:
                reach.append(None)
                continue
            p, d = line.Vertexes[0].Point, line.Vertexes[-1].Point - line.Vertexes[0].Point
            if abs(d.dot(t)) < 1e-9 * d.Length:
                raise RuntimeError("The hold line runs square to the edge. Pick one that runs along it.")
            reach.append([(p + d * ((q - p).dot(t) / d.dot(t)) - q).dot(side) for q in ends])
        if reach[0] is None and reach[1] is None:
            raise RuntimeError("Pick the hold line on one of the two faces.")
        reach = [reach[0] or reach[1], reach[1] or reach[0]]
        if min(reach[0] + reach[1]) < 1e-6:
            raise RuntimeError("The hold line touches the edge. Pick a line away from it.")
        ring = [Part.makePolygon([q, q + sides[0] * reach[0][k], q + sides[1] * reach[1][k], q])
                for k, q in enumerate(ends)]
        wedge = Part.makeLoft(ring, True, True)
        inside = sides[0] + sides[1]
        inside.normalize()
        probe = (ends[0] + ends[1]) * 0.5 + inside * (0.05 * min(reach[0] + reach[1]))
        (cuts if solid.isInside(probe, 1e-7, True) else adds).append(wedge)

    def make(out):
        if cuts:
            out = out.cut(cuts)
        if adds:
            out = out.fuse(adds)
        return _one(solid, out)
    near = [f for e, _first in shared for f in solid.ancestorsOfType(e, Part.Face)]
    return keepover.over(solid, near, Part.makeCompound(cuts + adds), make, keep, lines)


def _one(solid, out):
    out = tidy(out)
    if len(out.Solids) != len(solid.Solids) or not out.isValid():
        raise RuntimeError("The chamfer could not be made at this size.")
    return out.Solids[0] if len(out.Solids) == 1 else out


def gap_chamfer(solid, face1, face2, d1, d2, width=0.0, keep=True):
    """Face Face between two flat faces that do not touch: a flat from one to the other, measured from
    where their planes would meet. What stands out past it is cut away, a gap under it is filled."""
    import Part
    if any(f.Surface.TypeId != "Part::GeomPlane" for f in (face1, face2)):
        raise RuntimeError("Faces that do not touch must both be flat.")
    (p1, n1), (p2, n2) = ((f.CenterOfMass, f.normalAt(0, 0)) for f in (face1, face2))
    phi = n1.getAngle(n2)
    if phi < math.radians(1) or phi > math.radians(179):
        raise RuntimeError("The two faces are parallel.")
    if width:
        s1 = s2 = width / (2.0 * math.cos(phi / 2.0))
    else:
        theta = math.pi - phi
        s1 = (d2 + d1 * math.cos(theta)) / math.sin(theta)
        s2 = s1 * math.cos(theta) + d1 * math.sin(theta)
    axis = n1.cross(n2)
    axis.normalize()
    k = n1.dot(n2)
    det = 1.0 - k * k
    a, b = p1.dot(n1), p2.dot(n2)
    corner = n1 * ((a - b * k) / det) + n2 * ((b - a * k) / det)
    into = [axis.cross(n1), axis.cross(n2)]
    into = [d if (p - corner).dot(d) > 0 else d * -1.0 for d, p in zip(into, (p1, p2))]
    spans = [sorted(v.Point.dot(axis) for v in f.Vertexes) for f in (face1, face2)]
    lo, hi = max(s[0] for s in spans), min(s[-1] for s in spans)
    if hi - lo < 1e-6:
        raise RuntimeError("The two faces do not run alongside each other.")
    corner = corner + axis * (lo - corner.dot(axis))
    ends = [corner + into[0] * s1, corner + into[1] * s2]
    middle = axis * (0.5 * (hi - lo))
    for q, f in zip(ends, (face1, face2)):
        if keepover.outline(f).distToShape(Part.Vertex(q + middle))[0] > 1e-6:
            raise RuntimeError("The chamfer does not reach both faces at this size.")
    run = axis * (hi - lo)
    outer = Part.Face(Part.makePolygon([corner, ends[0], ends[1], corner])).extrude(run)
    convex = (p2 - p1).dot(n1) < 0

    def make(part):
        if not convex:
            return _one(solid, part.fuse(outer))
        out = part.cut(outer)
        # under the flat: only what is open right below it (a groove between the faces)
        flat = Part.Face(Part.makePolygon([ends[0], ends[1], ends[1] + run, ends[0] + run, ends[0]]))
        under = Part.Face(Part.makePolygon([ends[0], ends[0] + ends[1] - corner, ends[1], ends[0]])).extrude(run).cut(out)
        fill = [x for x in under.Solids if any(x.common(flat).Faces)]
        if fill:
            out = out.fuse(fill)
        return _one(solid, out)
    return keepover.over(solid, keepover.across(solid, face1, face2), outer, make, keep)


def _prism_chamfer(solid, rows):
    """The chamfers of rows (edge index, size on its first face, size on its second) cut one by one
    as flat-profile prisms (conicfillet's "Line"), for straight edges between flat faces."""
    import Part
    from . import bodynames, conicfillet
    solids = solid.Solids
    if len(solids) > 1:
        # Cutting a touching compound can merge its solids or trim a neighbour.
        # Restrict the prism to its owner, preserving the original solid order.
        if len(solid.Faces) != sum(len(part.Faces) for part in solids):
            return None
        by_owner = {}
        available = solid.Edges
        for i, a, b in rows:
            edge = available[i - 1]
            owners = []
            for k, part in enumerate(solids):
                kind, index = part.findSubShape(edge)
                if kind == "Edge":
                    owners.append((k, index))
            if len(owners) != 1:
                return None
            k, index = owners[0]
            by_owner.setdefault(k, []).append((index, a, b))
        for k, local in by_owner.items():
            result = _prism_chamfer(solids[k], local)
            if result is None or len(result.Solids) != 1:
                return None
            solids[k] = result.Solids[0]
        combined = bodynames.compound(solids)
        return combined if combined.isValid() else None
    work = []
    for i, a, b in rows:
        e = solid.Edges[i - 1]
        faces = solid.ancestorsOfType(e, Part.Face)
        if e.Curve.__class__.__name__ not in ("Line", "LineSegment") or len(faces) != 2 or \
                any(f.Surface.__class__.__name__ != "Plane" for f in faces):
            return None
        mid = e.valueAt(0.5 * (e.FirstParameter + e.LastParameter))
        first = faces[0].normalAt(*faces[0].Surface.parameter(mid))
        work.append((e, mid, e.Length, first, a, b))
    out = solid
    try:
        for original, mid, length, first, a, b in work:
            e = _resolve(out, original, "Edge",
                         lambda x, _: abs(x.Length - length) < 1e-6
                         and x.distToShape(Part.Vertex(mid))[0] < 1e-6)
            if e is None:
                return None
            faces = out.ancestorsOfType(e, Part.Face)
            n0 = faces[0].normalAt(*faces[0].Surface.parameter(mid))
            reverse = n0.dot(first) < 0.999
            out = conicfillet.conic_fillet(out, [e], a, b, "Line", 0.5, 1.0, None, reverse)
    except Exception:
        return None
    return out if out.isValid() else None


def _same_face(a, b):
    if a.isSame(b):
        return True
    try:
        return _same_trim(a, b, b.Area, b.CenterOfMass)
    except Exception:
        return False


def _same_trim(a, b, area, center):
    # Equal mass properties alone also match perpendicular faces and
    # plates with different hole layouts. Compare their occupied surface.
    try:
        if abs(a.Area - area) >= 1e-7 or (a.CenterOfMass - center).Length >= 1e-7:
            return False
        common = a.common(b)
        return bool(common.Faces) and abs(common.Area - area) < 1e-7
    except Exception:
        return False


class OffsetChamferFeature:
    def __init__(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def setup(self, obj):
        props = obj.PropertiesList
        if "Base" not in props:
            obj.addProperty("App::PropertyLinkSub", "Base", "Chamfer", "Items to chamfer")
        if "Mode" not in props:
            obj.addProperty("App::PropertyEnumeration", "Mode", "Chamfer", "Chamfer type")
            obj.Mode = list(MODES)
        for name, tip in (("Distance1", "Distance 1 (offset of the first face)"),
                          ("Distance2", "Distance 2 (offset of the second face)")):
            if name not in props:
                obj.addProperty("App::PropertyLength", name, "Chamfer", tip)
                setattr(obj, name, 1.0)
        if "Symmetric" not in props:
            obj.addProperty("App::PropertyBool", "Symmetric", "Chamfer", "Distance 1 for both")
            obj.Symmetric = True
        if "FlipDirection" not in props:
            obj.addProperty("App::PropertyBool", "FlipDirection", "Chamfer", "Swap Distance 1 and 2")
        if "KeepFeatures" not in props:
            obj.addProperty("App::PropertyBool", "KeepFeatures", "Chamfer",
                            "Off takes out the bosses and cuts the chamfer runs into")
            obj.KeepFeatures = True
        for name in ("ItemDistances", "ItemDistances2"):
            if name not in props:
                obj.addProperty("App::PropertyFloatList", name, "Chamfer",
                                "Multi Distance: each item's distance, in mm, in the order of Base")
        if "Method" not in props:
            obj.addProperty("App::PropertyEnumeration", "Method", "Chamfer", "What sets the size of a Face Face chamfer")
            obj.Method = list(METHODS)
            obj.addProperty("App::PropertyLength", "ChordWidth", "Chamfer", "Width of the flat (Chord Width)")
            obj.ChordWidth = 1.0
            obj.addProperty("App::PropertyLinkSub", "HoldLines", "Chamfer", "Lines the chamfer runs out on (Hold Line)")
            obj.addProperty("App::PropertyInteger", "FaceSet1Count", "Chamfer", "How many of the items are Face Set 1")
            obj.FaceSet1Count = 1
            obj.setEditorMode("FaceSet1Count", 2)
        if "FollowTangent" not in props:
            obj.addProperty("App::PropertyBool", "FollowTangent", "Chamfer",
                            "Face Face: the chamfer runs on along the faces tangent to the picked ones")
            obj.setEditorMode("FollowTangent", 2)
        from . import setbackfillet
        setbackfillet.setup_partial(obj)
        keepover.setup(obj, "Chamfer")

    @keepover.on
    def execute(self, obj):
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
        if base is None or base.isNull():
            raise RuntimeError("Chamfer needs a part")
        if "StopAtTangent" not in obj.PropertiesList:
            self.setup(obj)
        from . import multiradius, setbackfillet
        source = obj.Base[0].Shape if obj.Base else base
        subs = multiradius.feature_subs(obj)
        d1 = obj.Distance1.Value
        d2 = d1 if obj.Symmetric else obj.Distance2.Value
        if obj.FlipDirection:
            d1, d2 = d2, d1
        edges, faces, sizes = [], [], []
        seen = {}
        own = list(obj.ItemDistances)
        own2 = list(obj.ItemDistances if obj.Symmetric else obj.ItemDistances2)
        if obj.FlipDirection:
            own, own2 = own2, own

        def include(edge, size):
            kind, index = base.findSubShape(edge)
            if kind != "Edge" or index <= 0:
                raise RuntimeError("Select the chamfer edge on the current body.")
            if index not in seen:
                seen[index] = len(edges)
                edges.append(edge)
                sizes.append(size)
            elif own:
                sizes[seen[index]] = size       # a later pick wins, as in a Multi Radius Fillet

        if obj.Base and not subs and obj.Mode == "Offset Face" and getattr(obj, "UseAllEdges", False):
            edges = list(base.Edges)
            sizes = [(d1, d2)] * len(edges)
        for k, sub in enumerate(subs):
            size = (own[k], own2[k]) if k < min(len(own), len(own2)) else (d1, d2)
            name = sub.split(".")[-1].lstrip("?")
            try:
                g = source.getElement(name)
            except Exception as err:
                raise RuntimeError("Select %s again. Its reference has changed." % sub) from err
            if name.startswith("Face"):
                f = _resolve(base, g, "Face", _same_face)
                if f is None:
                    raise RuntimeError("Select %s again on the current body." % sub)
                faces.append(f)
                if obj.Mode == "Offset Face":
                    for e in f.Edges:
                        include(e, size)
            elif name.startswith("Edge") and obj.Mode == "Offset Face":
                b = _resolve(base, g, "Edge", multiradius._same_edge)
                if b is None:
                    raise RuntimeError("Select %s again on the current body." % sub)
                include(b, size)
            else:
                raise RuntimeError("Select the items for this chamfer again.")
        width = obj.ChordWidth.Value if obj.Mode == "Face Face" and obj.Method == "Chord Width" else 0.0
        split = obj.FaceSet1Count
        if obj.Mode == "Face Face" and obj.Method == "Hold Line":
            shape = hold_chamfer(base, faces, split, self._hold_lines(obj), obj.KeepFeatures)
        elif obj.Mode == "Face Face" and len(faces) == 2 and split == 1 and not _shared(base, faces[:1], faces[1:]):
            shape = gap_chamfer(base, faces[0], faces[1], d1, d2, width, obj.KeepFeatures)
        else:
            rows = chamfer_rows(base, obj.Mode, edges, faces, d1, d2, sizes, width, split, obj.FollowTangent)

            def make(some):
                wanted = rows if some is None else [r for r in rows if r[0] in some]
                try:
                    out = _over_features(base, obj.Mode, wanted, obj.KeepFeatures)
                except keepover.Refused:
                    raise
                except RuntimeError as err:
                    _fw_log("offsetchamfer.py:keep features", err)
                    out = None
                return out if out is not None else cut_rows(base, obj.Mode, wanted)
            # Face Face has no partial edges: its items are faces
            shape = setbackfillet.with_partial(obj, base, source, subs, {i: max(a, b) for i, a, b in rows}, make,
                                               stop=obj.StopAtTangent)
        if hasattr(shape, "Placement"):    # a failed rebuild may have left the base's placement here
            obj.Placement = shape.Placement
        obj.Shape = shape

    @staticmethod
    def _hold_lines(obj):
        link = obj.HoldLines
        out = []
        for sub in (link[1] if link else ()):
            try:
                out.append(link[0].Shape.getElement(sub.split(".")[-1]))
            except Exception as err:
                raise RuntimeError("Select the hold line again. Its reference has changed.") from err
        if not out:
            raise RuntimeError("Select the hold line: an edge on one of the two faces.")
        return out

    def onDocumentRestored(self, obj):
        self.setup(obj)
        obj.Proxy = self
        from . import multiradius
        multiradius.restored_rims(obj)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class OffsetChamferView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            for name in (ICONS.get(self.Object.Mode, ""), "FEATURES_CHAMFER"):
                if not name:
                    continue
                icon = icons.family(name)
                if not icon.isNull():
                    return icon
        except Exception as _fw_err:
            _fw_log("offsetchamfer.py:236", _fw_err)
        return ""

    def claimChildren(self):
        return []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        import FreeCADGui as Gui
        from . import filletpm
        if Gui.Control.activeDialog():
            return False
        return bool(filletpm.open_page(vobj.Object))

    def unsetEdit(self, vobj, mode=0):
        return True

    def doubleClicked(self, vobj):
        import FreeCADGui as Gui
        from . import filletpm
        if not Gui.Control.activeDialog():
            filletpm.open_page(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def setup_new(obj):
    OffsetChamferFeature(obj)
    obj.BossesReachDown = True
    if App.GuiUp:
        OffsetChamferView(obj.ViewObject)
    return obj


def new(body, name="Chamfer"):
    label = None
    try:
        from . import naming
        # counted before the object exists: its own FreeCAD label ("Chamfer001" once a removed
        # one held "Chamfer") read as Chamfer1 and made it Chamfer2
        label = naming.next_label(body.Document, "Chamfer")
    except Exception as _fw_err:
        _fw_log("offsetchamfer.py:283", _fw_err)
    obj = body.newObject(TYPE, name)
    setup_new(obj)
    if label:
        obj.Label = label
    return obj
