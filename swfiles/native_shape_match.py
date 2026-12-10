# SPDX-License-Identifier: LGPL-2.1-or-later
"""Does a solid written without SOLIDWORKS agree with the solid FreeCAD rebuilt? (first-Pad and Revolve writers)

FreeCAD's rebuilt shape is not a copy of the SOLIDWORKS solid: with Refine on (the PartDesign default) faces
that lie in one plane or surface are merged and the vertices between them go away, and OpenCascade adds a vertex
on the seam of a closed circle where Parasolid has none. So the test is one way round:
  - every FreeCAD vertex is a vertex of the written solid, or lies on one of its circles or on the round wall
    between two coaxial circles of one radius (a seam); a vertex that only closes a closed edge is a seam whatever
    the curve, and is left out, as is a vertex that only splits a straight edge in two;
  - every FreeCAD circle is a circle of the written solid;
  - the box spanned by FreeCAD's vertices and circles equals the written solid's.
explain() returns the problems in words (empty: they agree) and a few counts for the refusal text."""
from math import sqrt

MATCH_MM = 1e-4


def _close(a, b, tol):
    return all(abs(x - y) <= tol for x, y in zip(a, b))


def _on_circle(point, circle, tol):
    cx, cy, cz, r, normal = circle
    v = (point[0] - cx, point[1] - cy, point[2] - cz)
    h = sum(a * b for a, b in zip(v, normal))
    rho = sqrt(max(sum(a * a for a in v) - h * h, 0.))
    return abs(h) <= tol and abs(rho - r) <= tol


def _on_wall(point, circles, tol):
    """True when point lies on the round wall between two coaxial circles of one radius (a hole or boss of the
    written solid): OpenCascade's seam vertex where a hole meets a slanted face sits there, Parasolid has none
    (8020-bushing: (3.175, 11.197, 12.67), on the 6.35 mm cross hole between its ends at y 0 and 12.2)."""
    for i, (cx, cy, cz, r, normal) in enumerate(circles):
        for dx, dy, dz, s, other in circles[i + 1:]:
            if abs(s - r) > tol or any(abs(abs(a) - abs(b)) > 1e-9 for a, b in zip(normal, other)):
                continue
            gap = (dx - cx, dy - cy, dz - cz)
            span = sum(a * b for a, b in zip(gap, normal))
            if sum(a * a for a in gap) - span * span > tol * tol:      # not on one axis
                continue
            v = (point[0] - cx, point[1] - cy, point[2] - cz)
            h = sum(a * b for a, b in zip(v, normal))
            rho = sqrt(max(sum(a * a for a in v) - h * h, 0.))
            if abs(rho - r) <= tol and min(0., span) - tol <= h <= max(0., span) + tol:
                return True
    return False


def _box(points, circles):
    high, low = [float("-inf")] * 3, [float("inf")] * 3
    for p in points:
        for i in range(3):
            high[i], low[i] = max(high[i], p[i]), min(low[i], p[i])
    for cx, cy, cz, r, normal in circles:
        for i, c in enumerate((cx, cy, cz)):
            reach = r * sqrt(max(1. - normal[i] ** 2, 0.))
            high[i], low[i] = max(high[i], c + reach), min(low[i], c - reach)
    return high, low


def _seams(shape):
    """Vertices that only close a closed edge (OpenCascade's seam on a hole loop or ring): Parasolid has no vertex
    there, whatever the curve (a circle, or where a hole meets a slanted or curved face)."""
    closed, open_ = set(), set()
    try:
        import Part
        face_type = Part.Face
    except (ImportError, AttributeError):
        face_type = None
    for edge in getattr(shape, "Edges", ()):
        ends = getattr(edge, "Vertexes", None)
        if not ends:
            continue
        try:        # a cylinder's seam line (used twice by one face) is a seam too: it does not count as open,
            # and a vertex only a seam reaches is a seam vertex (a sphere's pole: SyringePart3 Dome1's apex)
            if face_type is not None and len(shape.ancestorsOfType(edge, face_type)) == 1:
                closed.update(tuple(round(x, 6) for x in v.Point) for v in ends)
                continue
        except Exception:
            pass
        keys = {tuple(round(x, 6) for x in v.Point) for v in ends}
        (closed if len(ends) == 1 else open_).update(keys)
    return closed - open_


def _same_plane(a, b, tol=1e-6):
    """True when faces a and b lie in one plane (Refine left them apart)."""
    try:
        sa, sb = a.Surface, b.Surface
        if type(sa).__name__ != "Plane" or type(sb).__name__ != "Plane":
            return False
        na, nb = sa.Axis, sb.Axis
        if abs(abs(na.dot(nb)) - na.Length * nb.Length) > 1e-9:
            return False
        return abs((sb.Position - sa.Position).dot(na)) <= tol * max(1., na.Length)
    except Exception:
        return False


def _line_splits(shape):
    """Vertices that only split a smooth edge: once the edges between two faces of one plane and the seams of a
    single face are left out, exactly two edges meet there and run on in the same direction. Parasolid has one
    edge there (or a ring with no vertex at all):
      - servo_micro_longrunner_sg90 Fillet1: Refine merged the faces of one plane but kept a vertex at
        (0, 15.75, 0), where the tab's lower edge stops at the old corner and runs on to the fillet;
      - CrutchPart2 (opens imported): the saved solid's ellipse and intersection rings have no vertex, the
        imported OpenCascade solid splits them in two (e.g. at (-60, -405, 0)).
    A real corner has a third edge or a bend, so it is still counted."""
    out = set()
    try:
        import Part
        edge_type, face_type = Part.Edge, Part.Face
    except (ImportError, AttributeError):
        return out
    for vertex in getattr(shape, "Vertexes", ()):
        try:
            kept = []
            for edge in shape.ancestorsOfType(vertex, edge_type):
                faces = shape.ancestorsOfType(edge, face_type)
                if len(faces) == 1 or (len(faces) == 2 and _same_plane(faces[0], faces[1])):
                    continue
                kept.append(edge)
            if len(kept) != 2 or kept[0].isSame(kept[1]):
                continue
            a, b = (e.tangentAt(e.parameterAt(vertex)) for e in kept)
            if a.Length < 1e-12 or b.Length < 1e-12 or abs(abs(a.dot(b)) - a.Length * b.Length) > 1e-7 * a.Length * b.Length:
                continue
            out.add(tuple(round(x, 6) for x in vertex.Point))
        except Exception:
            continue
    return out


def freecad_features(shape):
    """FreeCAD's vertices (seam-only and line-splitting vertices left out) and distinct circles (seam edges left
    out: a full Revolve keeps its profile's arcs as seams, CrutchPart3's r2/r4/r85 arcs), in mm:
    ([(x, y, z)], [(cx, cy, cz, r, unit normal)])."""
    seams = _seams(shape) | _line_splits(shape)
    points = [tuple(v.Point) for v in shape.Vertexes if tuple(round(x, 6) for x in v.Point) not in seams]
    circles = []
    try:
        import Part
        face_type = Part.Face
    except (ImportError, AttributeError):
        face_type = None
    for edge in shape.Edges:
        try:        # the seam of a revolved face (used twice by one face): Parasolid has no edge there
            if face_type is not None and len(shape.ancestorsOfType(edge, face_type)) == 1:
                continue
        except Exception:
            pass
        try:
            curve = edge.Curve
        except Exception:       # OCC: "undefined curve type" (offset and other curves FreeCAD does not wrap)
            continue
        if type(curve).__name__ != "Circle":
            continue
        try:        # a degenerate edge (sphere or cone apex, hs-485hb) carries an r 0 circle: not geometry
            if edge.isDegenerated() or curve.Radius < 1e-7:
                continue
        except Exception:
            pass
        axis = tuple(getattr(curve, "Axis", (0., 0., 1.)))
        n = sqrt(sum(a * a for a in axis)) or 1.
        c = tuple(curve.Center) + (curve.Radius, tuple(a / n for a in axis))
        if not any(_close(c[:4], u[:4], MATCH_MM) for u in circles):
            circles.append(c)
    return points, circles


def explain(shape, corners, circles, tol=MATCH_MM):
    """Problems (list of short texts) between FreeCAD's shape and a written solid's corners and circles (mm;
    circles as (cx, cy, cz, r, unit normal))."""
    mine, theirs = freecad_features(shape)
    problems = []
    stray = _strays(mine, corners, circles, tol)
    if stray:
        problems.append("%d of FreeCAD's %d vertices are not on the written solid, e.g. (%s) mm" % (
            len(stray), len(mine), ", ".join("%.4f" % x for x in stray[0])))
    unknown = [c for c in theirs if not any(_close(c[:4], u[:4], tol) for u in circles)]
    if unknown:
        problems.append("%d of FreeCAD's %d circles are not on the written solid, e.g. centre (%s) r %.4f mm" % (
            len(unknown), len(theirs), ", ".join("%.4f" % x for x in unknown[0][:3]), unknown[0][3]))
    shared = [c for c in circles if any(_close(c[:4], u[:4], tol) for u in theirs)]
    if not problems:
        a, b = _box(mine, theirs), _box(corners, shared)
        if not (_close(a[0], b[0], tol) and _close(a[1], b[1], tol)):
            problems.append("the box differs: FreeCAD %s..%s, written %s..%s mm" % tuple(
                "(%s)" % ", ".join("%.4f" % x for x in v) for v in (a[1], a[0], b[1], b[0])))
    return problems


def _strays(points, corners, circles, tol):
    return [m for m in points if not any(_close(c, m, tol) for c in corners)
            and not any(_on_circle(m, c, tol) for c in circles) and not _on_wall(m, circles, tol)]


def left_behind(shape, written, source, tol=MATCH_MM):
    """Why the closest candidate failed, when FreeCAD left part of the solid where it was.

    written and source are (corners, circles) of the closest candidate and of the part as opened. Returns a short
    text when every FreeCAD vertex missing from the written solid is exactly where it was before the edit (a later
    feature FreeCAD did not move with the face it was sketched on), else ''."""
    stray = _strays(freecad_features(shape)[0], *written, tol)
    if not stray or _strays(stray, *source, tol):
        return ""
    return ("all %d are where they were before the edit: FreeCAD kept a later feature in place, while SOLIDWORKS "
            "moves it with the face its sketch is on (the imported tree places that sketch, it does not attach it "
            "to the face)" % len(stray))


def summary(name, tried):
    """Refusal text for 'no candidate agrees': the closest candidate's problems. tried = [problems lists]."""
    if not tried:
        return name
    best = min(tried, key=len)
    return "%s (%d tried; closest: %s)" % (name, len(tried), "; ".join(best))
