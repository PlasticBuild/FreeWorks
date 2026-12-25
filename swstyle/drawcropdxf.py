# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: a cropped view in DXF and DWG is where the sheet shows it, and cropped.

TechDraw writes a cropped view whole, at its X and Y as if they were places on the sheet. They are its place in its crop's
frame, so it came out near the sheet's corner, over whatever is there, and its dimensions with it.

crop_file changes the file TechDraw wrote: what belongs to a cropped view (TechDraw's layers are the objects' names) goes to its
place and is cut at the crop's edge. The lines FreeWorks adds or looks for by their place are cut the same way (cut_line,
cut_entities, cut_loops).
"""

import json
import math

from . import drawcrop

EPS = 1e-7


def ring_of(clip):
    """The crop's edge as sheet points: its profile, else its frame."""
    from . import drawviews as DV
    frame = DV.crop_ring(clip)
    if not any(getattr(o, "SWCropMaskOf", "") == clip.Name for o in clip.InList):
        return frame
    pts = json.loads(clip.SWCropProfile)        # noted when it was cropped; the frame round it has moved with the view since
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    dx, dy = float(clip.X) - (min(xs) + max(xs)) / 2, float(clip.Y) - (min(ys) + max(ys)) / 2
    return [(x + dx, y + dy) for x, y in pts]


def crops(page):
    """{view's name: (its crop, the crop's edge)} for the cropped views on page."""
    return {v.Name: (c, ring_of(c)) for c in page.Views if drawcrop.is_crop(c) for v in c.Views}


# --------------------------------------------------------------------------- cutting
def inside(p, ring):
    x, y = p
    got = False
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
            got = not got
    return got


def _spans(cuts, at, ring):
    """The parts between the sorted parameters cuts that are inside ring, joined; at(t): the point there."""
    out = []
    for a, b in zip(cuts, cuts[1:]):
        if b - a > EPS and inside(at((a + b) / 2), ring):
            if out and a - out[-1][1] < EPS:
                out[-1][1] = b
            else:
                out.append([a, b])
    return out


def cut_line(a, b, ring):
    """The pieces of line a-b inside ring."""
    dx, dy = b[0] - a[0], b[1] - a[1]
    cuts = [0.0, 1.0]
    for (x0, y0), (x1, y1) in zip(ring, ring[1:] + ring[:1]):
        ex, ey = x1 - x0, y1 - y0
        den = dx * ey - dy * ex
        if abs(den) < 1e-12:
            continue
        t = ((x0 - a[0]) * ey - (y0 - a[1]) * ex) / den
        s = ((x0 - a[0]) * dy - (y0 - a[1]) * dx) / den
        if 0 < t < 1 and -EPS <= s <= 1 + EPS:
            cuts.append(t)

    def at(t):
        return a[0] + t * dx, a[1] + t * dy
    return [(at(t0), at(t1)) for t0, t1 in _spans(sorted(cuts), at, ring)]


def _end(a0, a1):
    """The end of an arc that starts at a0: up to one turn after it (TechDraw's angles can be some turns away)."""
    turn = (a1 - a0) % (2 * math.pi)
    return a0 + (turn if turn > 1e-6 else 2 * math.pi)


def _cut_circle(a0, a1, point, ring, back):
    """The parts of angles a0 to a1 (radians, a1 > a0) inside ring. point(t): the place on the sheet; back(p): p where the curve
    is the unit circle."""
    cuts = [a0, a1]
    unit = [back(p) for p in ring]
    for (x0, y0), (x1, y1) in zip(unit, unit[1:] + unit[:1]):
        ex, ey = x1 - x0, y1 - y0
        a, b, c = ex * ex + ey * ey, 2 * (x0 * ex + y0 * ey), x0 * x0 + y0 * y0 - 1
        disc = b * b - 4 * a * c
        if a < 1e-18 or disc <= 0:
            continue
        for s in ((-b - math.sqrt(disc)) / (2 * a), (-b + math.sqrt(disc)) / (2 * a)):
            if -EPS <= s <= 1 + EPS:
                t = a0 + (math.atan2(y0 + s * ey, x0 + s * ex) - a0) % (2 * math.pi)
                if t < a1:
                    cuts.append(t)
    out = _spans(sorted(cuts), point, ring)
    if len(out) > 1 and a1 - a0 > 2 * math.pi - EPS and out[0][0] - a0 < EPS and a1 - out[-1][1] < EPS:
        out[0] = [out.pop()[0], out[0][1] + 2 * math.pi]        # a whole circle: the parts at its start are one
    return out


def _with(ent, values):
    """ent with other values for its codes."""
    done, out = set(), []
    for code, v in ent:
        out.append((code, values[code]) if code in values else (code, v))
        done.add(code)
    return out + [(c, v) for c, v in values.items() if c not in done]


def cut_entity(ent, ring):
    """The pieces of a DXF entity (sheet mm) inside ring."""
    from . import drawdxf as X
    f, g, kind = X._fmt, X._codes(ent), ent[0][1]
    x, y = g.get(10, 0.0), g.get(20, 0.0)
    if kind == "LINE":
        return [_with(ent, {10: f(a[0]), 20: f(a[1]), 11: f(b[0]), 21: f(b[1])})
                for a, b in cut_line((x, y), (g[11], g[21]), ring)]
    if kind in ("CIRCLE", "ARC"):
        r, turned = g[40], g.get(230, 1.0) < 0
        a0, a1 = (math.radians(g[50]), math.radians(g[51])) if kind == "ARC" else (0.0, 2 * math.pi)
        a1 = _end(a0, a1)
        m = -1 if turned else 1                     # seen from behind: mirrored in x
        got = _cut_circle(a0, a1, lambda t: (m * (x + r * math.cos(t)), y + r * math.sin(t)), ring,
                          lambda p: ((m * p[0] - x) / r, (p[1] - y) / r))
        if len(got) == 1 and got[0][1] - got[0][0] > a1 - a0 - EPS:
            return [ent]
        base = [(c, "ARC" if c == 0 else "AcDbCircle" if v == "AcDbCircle" else v) for c, v in ent if c not in (50, 51)]
        if any(c == 100 for c, _v in base) and (100, "AcDbArc") not in base:
            base.append((100, "AcDbArc"))
        return [base + [(50, f(math.degrees(t0) % 360)), (51, f(math.degrees(t1) % 360))] for t0, t1 in got]
    if kind == "ELLIPSE":
        mx, my, k, m = g[11], g[21], g[40], -1 if g.get(230, 1.0) < 0 else 1
        a0, a1 = g.get(41, 0.0), g.get(42, 2 * math.pi)
        a1 = _end(a0, a1)
        q = mx * mx + my * my

        def point(t):
            return x + mx * math.cos(t) - m * my * k * math.sin(t), y + my * math.cos(t) + m * mx * k * math.sin(t)

        def back(p):
            u, w = p[0] - x, p[1] - y
            return (u * mx + w * my) / q, m * (w * mx - u * my) / (q * k)
        got = _cut_circle(a0, a1, point, ring, back)
        if len(got) == 1 and got[0][1] - got[0][0] > a1 - a0 - EPS:
            return [ent]
        return [_with(ent, {41: f(t0), 42: f(t1)}) for t0, t1 in got]
    if kind in ("SPLINE", "LWPOLYLINE"):
        if kind == "SPLINE":
            pts, closed = X._spline_points(ent)
        else:
            pts, _bulge, closed = X._lw_points(ent)
            pts = pts + pts[:1] if closed else pts
        runs = []
        for a, b in zip(pts, pts[1:]):
            for p, q in cut_line(a, b, ring):
                if runs and math.hypot(runs[-1][-1][0] - p[0], runs[-1][-1][1] - p[1]) < 1e-6:
                    runs[-1].append(q)
                else:
                    runs.append([p, q])
        if len(runs) == 1 and len(runs[0]) == len(pts) and all(math.hypot(a[0] - b[0], a[1] - b[1]) < 1e-6
                                                               for a, b in zip(runs[0], pts)):
            return [ent]
        return [e for run in runs for e in X._lwpolyline(X._common(ent), run, False)]
    return [ent] if inside((x, y), ring) else []


def cut_entities(page, ents):
    """ents (their layers are the views' names) without what the crops of page's views take away."""
    from . import drawdxf as X
    edge = crops(page)
    return [piece for e in ents
            for piece in (cut_entity(e, edge[X._tag(e, 8)][1]) if X._tag(e, 8) in edge else [e])]


def cut_loops(v, loops):
    """The closed outlines of a hatched area of view v (the first round the others) inside its crop: [loops]."""
    import FreeCAD as App
    import Part
    clip = drawcrop.mover(v)
    if clip is v:
        return [loops]

    def face(pts):
        return Part.Face(Part.makePolygon([App.Vector(x, y, 0) for x, y in pts + pts[:1]]))
    area = face(loops[0])
    for hole in loops[1:]:
        area = area.cut(face(hole))
    out = []
    for f in area.common(face(ring_of(clip))).Faces:
        wires = [f.OuterWire] + [w for w in f.Wires if not w.isSame(f.OuterWire)]
        out.append([[(p.Point.x, p.Point.y) for p in w.OrderedVertexes] for w in wires])
    return out


# --------------------------------------------------------------------------- the file
def _moved(ent, dx, dy):
    from . import drawdxf as X
    kind = ent[0][1]
    keep = X._VECTORS.get(kind, ())
    if kind in ("CIRCLE", "ARC", "LWPOLYLINE") and X._codes(ent).get(230, 1.0) < 0:
        dx = -dx                                # seen from behind: mirrored in x
    out = []
    for code, v in ent:
        f = X._num(v) if (10 <= code <= 18 or 20 <= code <= 28) and code % 10 + 10 not in keep else None
        out.append((code, X._fmt(f + (dx if code < 20 else dy))) if f is not None else (code, v))
    return out


def crop_file(path, page):
    """path, the DXF TechDraw wrote of page: the cropped views at their place and cropped, their dimensions with them."""
    from . import drawdxf as X
    edge = crops(page)
    if not edge:
        return
    dims = {}                       # a dimension's name -> its crop, None when nothing it measures is left
    for o in page.Views:
        v = drawcrop._view_of(o)
        if v is not None and v.Name in edge:
            dims[o.Name] = edge[v.Name][0] if drawcrop._inside(o, v, edge[v.Name][0]) else None

    def ent(e, name):
        if name in edge:
            c, ring = edge[name]
            return cut_entity(_moved(e, float(c.X), float(c.Y)), ring)
        if name in dims:
            return [_moved(e, float(dims[name].X), float(dims[name].Y))] if dims[name] is not None else []
        return [e]
    out, section, block = [], None, None
    for e in X.split(X.read(path)):
        kind = e[0][1]
        if kind == "SECTION":
            section = X._tag(e, 2)
        elif section == "ENTITIES" and kind != "ENDSEC":
            out += ent(e, X._tag(e, 8))
            continue
        elif section == "BLOCKS" and kind == "BLOCK":
            block = (X._tag(e, 2) or "").lstrip("*")
        elif section == "BLOCKS" and kind != "ENDBLK" and dims.get(block) is not None:
            out += ent(e, block)
            continue
        out.append(e)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for e in out:
            for code, v in e:
                f.write("%3d\n%s\n" % (code, v))
