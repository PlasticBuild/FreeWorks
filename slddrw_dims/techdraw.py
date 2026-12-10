# SPDX-License-Identifier: LGPL-2.1-or-later
"""Turn decoded drawing dimensions into TechDraw dimensions on the opened views (FreeCAD side).

The drawing file names each dimension's value, kind, owning view and label point, but not (yet, in a
decoded form) which model edge it is attached to. So each dimension is attached to the projected
geometry of its view that has exactly that value, choosing the candidate closest to the label:
  radius / diameter: a circle or arc of that radius;
  linear: a straight edge of that length, else two vertices that far apart (aligned, horizontal or
          vertical, picked by where the label sits);
  angular: two straight edges at that angle.
A dimension with no matching geometry is shown as a text annotation with SOLIDWORKS's displayed text
at the label point, and listed in the warnings.
"""

import math

TOL_MM = 1e-3          # geometry match tolerance in model mm (values are stored to 1e-15 m)
TOL_RAD = 1e-6


def _past_end(exc):
    """TechDraw 1.1 ends both lists with ValueError("Wrong edge index" / "Wrong vertex index")."""
    return isinstance(exc, (IndexError, ValueError)) and "index" in str(exc).lower()


def _geometry(view):
    """(index, edge) for every edge of the view's projected geometry (EdgeN numbering).

    TechDraw 1.1 returns these at model size (not multiplied by the view scale), centred, Y up."""
    out = []
    i = 0
    while True:
        try:
            e = view.getEdgeByIndex(i)
        except Exception as exc:   # fidelity D2: only the end of the list stops quietly
            if _past_end(exc):
                break
            import FreeCAD as App
            App.Console.PrintWarning("Drawing dimensions: getEdgeByIndex(%d) failed on %s (%s); stopped there\n"
                                     % (i, view.Label, exc))
            break
        if e is None:
            break
        out.append((i, e))
        i += 1
    return out


def _vertices(view):
    out = []
    i = 0
    while True:
        try:
            v = view.getVertexByIndex(i)
        except Exception as exc:   # fidelity D2: only the end of the list stops quietly
            if _past_end(exc):
                break
            import FreeCAD as App
            App.Console.PrintWarning("Drawing dimensions: getVertexByIndex(%d) failed on %s (%s); stopped there\n"
                                     % (i, view.Label, exc))
            break
        if v is None:
            break
        out.append((i, v.Point))
        i += 1
    return out


def _page_offset(point, scale):
    """View geometry point (model mm about the view centre; getEdgeByIndex is not Y inverted in 1.1)
    -> page mm offset from the view centre."""
    return point.x * scale, point.y * scale


def _dist(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _straight(e):
    c = e.Curve
    return type(c).__name__ in ("Line", "LineSegment")


def _candidates(d, geo, verts, scale, label):
    kind, want = d.get("kind"), d.get("value")
    if not want:
        return []
    want_mm = want * 1000 if kind != "angular" else want
    out = []
    if kind in ("diameter", "radius"):
        r_want = want_mm / 2 if kind == "diameter" else want_mm
        for i, e in geo:
            c = e.Curve
            if hasattr(c, "Radius") and abs(c.Radius - r_want) <= TOL_MM:
                centre = _page_offset(c.Center, scale)
                gap = abs(_dist(centre, label) - c.Radius * scale)
                out.append((gap, {"Diameter": "Diameter", "Radius": "Radius"}[kind.title()], ["Edge%d" % i]))
    elif kind == "linear":
        for i, e in geo:
            if _straight(e) and abs(e.Length - want_mm) <= TOL_MM:
                mid = _page_offset(e.valueAt(e.FirstParameter + 0.5 * (e.LastParameter - e.FirstParameter)), scale)
                a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point   # fidelity R3: horizontal / vertical as drawn
                typ = "DistanceX" if abs(a.y - b.y) < 1e-9 else "DistanceY" if abs(a.x - b.x) < 1e-9 else "Distance"
                out.append((_dist(mid, label), typ, ["Edge%d" % i]))
        if not out:
            pts = [(i, _page_offset(p, scale)) for i, p in verts]
            for a in range(len(pts)):
                for b in range(a + 1, len(pts)):
                    (ia, pa), (ib, pb) = pts[a], pts[b]
                    mid = ((pa[0] + pb[0]) / 2, (pa[1] + pb[1]) / 2)
                    dx, dy = abs(pa[0] - pb[0]) / scale, abs(pa[1] - pb[1]) / scale  # back to model mm
                    for typ, length in (("Distance", math.hypot(dx, dy)), ("DistanceX", dx), ("DistanceY", dy)):
                        if abs(length - want_mm) <= TOL_MM:
                            out.append((_dist(mid, label), typ, ["Vertex%d" % ia, "Vertex%d" % ib]))
    elif kind == "angular":
        lines = [(i, e) for i, e in geo if _straight(e)]
        for a in range(len(lines)):
            for b in range(a + 1, len(lines)):
                (ia, ea), (ib, eb) = lines[a], lines[b]
                da, db = ea.Curve.Direction, eb.Curve.Direction
                cos = max(-1.0, min(1.0, (da.x * db.x + da.y * db.y) / (math.hypot(da.x, da.y) * math.hypot(db.x, db.y))))
                ang = math.acos(cos)
                if min(abs(ang - want), abs(math.pi - ang - want)) <= TOL_RAD:
                    ends = [_page_offset(v.Point, scale) for v in ea.Vertexes] + [_page_offset(v.Point, scale) for v in eb.Vertexes]
                    # the corner the two edges meet at (closest end pair), scored by its distance to the label
                    shared, p, q = min((_dist(p, q), p, q) for p in ends[:2] for q in ends[2:])
                    corner = ((p[0] + q[0]) / 2, (p[1] + q[1]) / 2)
                    out.append((shared * 10 + _dist(corner, label), "Angle", ["Edge%d" % ia, "Edge%d" % ib]))
    out.sort(key=lambda c: c[0])
    return out


def place(doc, layout, views, warnings):
    """Create TechDraw dimensions for layout["dimensions"] on the views made by the drawing bridge.

    views: owning view name -> TechDraw::DrawViewPart. Sets d["object"] (and d["attached"]) per dimension.
    """
    dims = layout.get("dimensions") or []
    if not dims:
        return 0
    doc.recompute()
    made = 0
    cache = {}
    for d in dims:
        view = views.get(d.get("view"))
        if view is None:
            warnings.append("Dimension %s: its view %r is not open" % (d.get("name"), d.get("view")))
            continue
        if view.Name not in cache:
            cache[view.Name] = (_geometry(view), _vertices(view))
        geo, verts = cache[view.Name]
        scale = view.getScale() if hasattr(view, "getScale") else float(view.Scale)
        lx, ly = d["text_xy"]
        label = (lx * 1000 - view.X.Value, ly * 1000 - view.Y.Value)
        page = view.findParentPage()
        cands = _candidates(d, geo, verts, scale, label)
        if not cands:
            note = doc.addObject("TechDraw::DrawViewAnnotation", "DimensionText")
            note.Label = "%s (not attached)" % d.get("name")
            note.Text = [(d.get("text") or "").replace("<MOD-DIAM>", "⌀").replace("<MOD-DEG>", "°")]
            page.addView(note)
            note.X, note.Y = lx * 1000, ly * 1000
            d["object"], d["attached"] = note.Name, False
            warnings.append("Dimension %s (%s %s) found no matching edge in %s; shown as text"
                            % (d.get("name"), d.get("kind"), d.get("text"), d.get("view")))
            continue
        _, typ, subs = cands[0]
        dim = doc.addObject("TechDraw::DrawViewDimension", "Dimension")
        dim.Type = typ
        dim.MeasureType = "Projected"
        dim.References2D = [(view, subs)]
        dim.Label = d.get("full_name") or d.get("name") or dim.Label
        page.addView(dim)
        dim.X, dim.Y = label
        d["object"], d["attached"] = dim.Name, subs
        made += 1
    doc.recompute()
    return made
