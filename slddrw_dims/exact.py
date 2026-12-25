# SPDX-License-Identifier: LGPL-2.1-or-later
"""Dimensions attached at the very points SOLIDWORKS measures between.

techdraw.py finds the edge a dimension belongs to by its value and its label; two edges of one length are told apart only
by which is nearer. A drawing whose objects could be walked says more: every dimension holds its points on the sheet
(d["ends"]: a length's two ends, two points on each side of an angle, a radius's centre). They are looked up in the view's
geometry here. Where the view has nothing at such a point (the middle of a hidden line, a corner made by extending two
edges) the view gets a hidden cosmetic point there.
"""
import math
import re

TOL = 0.02                  # mm in the model: the file keeps the points of the model as it was drawn last


def _straight(e):
    return type(e.Curve).__name__ in ("Line", "LineSegment")


def _vertex(verts, p, tol=TOL):
    near = min(((math.hypot(q.x - p[0], q.y - p[1]), i) for i, q in verts), default=None)
    return "Vertex%d" % near[1] if near and near[0] <= tol else None


def _off(e, p):
    """How far a point is from an edge's line, and how far outside its ends."""
    a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
    ux, uy = b.x - a.x, b.y - a.y
    n = math.hypot(ux, uy)
    if n < 1e-9:
        return math.inf, math.inf
    ux, uy = ux / n, uy / n
    along = (p[0] - a.x) * ux + (p[1] - a.y) * uy
    return abs((p[0] - a.x) * uy - (p[1] - a.y) * ux), max(0.0, -along, along - n)


def _side(geo, p, axis, reach=TOL):
    """The straight edge through p (or ending within ``reach`` of it) across the direction ``axis`` ("x" / "y")."""
    best = None
    for i, e in geo:
        if not _straight(e):
            continue
        a, b = e.Vertexes[0].Point, e.Vertexes[-1].Point
        if abs(a.x - b.x if axis == "x" else a.y - b.y) > TOL:
            continue
        off, out = _off(e, p)
        if off <= TOL and (best is None or out < best[0]):
            best = (out, "Edge%d" % i)
    return best[1] if best and best[0] <= reach else None


def _new_point(view, p):
    """A hidden cosmetic point of the view at p -> "VertexN"."""
    import FreeCAD as App
    tag = view.makeCosmeticVertex(App.Vector(p[0], p[1], 0))
    try:
        view.getCosmeticVertex(tag).Show = False
    except Exception:
        pass
    n = 0
    while True:
        try:
            q = view.getVertexByIndex(n)
        except Exception:
            return "Vertex%d" % (n - 1) if n else None
        if q is None:
            return "Vertex%d" % (n - 1) if n else None
        n += 1


def _axis(p, q, want, label, lines=()):
    """Which way a length is measured: across, up or straight from p to q, None when it is none of them. ``lines``: the
    two ends of each thing it was measured from, one point twice for a point."""
    dx, dy = abs(p[0] - q[0]), abs(p[1] - q[1])
    x, y, d = abs(dx - want) <= TOL, abs(dy - want) <= TOL, abs(math.hypot(dx, dy) - want) <= TOL
    ways = {"x" if abs(a[0] - b[0]) <= TOL else "y" for a, b in lines
            if (abs(a[0] - b[0]) <= TOL) != (abs(a[1] - b[1]) <= TOL)}
    if x and y and len(ways) == 1:                          # as wide as high: square to the line it was measured from
        return ways.pop()
    if x and y:                 # or else the label stands beside the measured span, not over it
        lo, hi = sorted((p[0], q[0]))
        return "y" if label[0] < lo or label[0] > hi else "x"
    if d and not (x and dy <= TOL or y and dx <= TOL) and abs(math.hypot(dx, dy) - want) <= min(abs(dx - want), abs(dy - want)):
        return "d"              # (42.01 straight, 42 up: it is the one that gives the value)
    return "x" if x else "y" if y else None


def _across(pts, want, label):
    """The two ends of a length between two parallel lines that are neither level nor upright: the end of the first line
    nearest to the label, and the point of the second line straight across from it."""
    (a, b), (p, q) = (pts[0], pts[1]), (pts[2], pts[3])
    ux, uy, vx, vy = b[0] - a[0], b[1] - a[1], q[0] - p[0], q[1] - p[1]
    u, v = math.hypot(ux, uy), math.hypot(vx, vy)
    if u <= TOL or v <= TOL or abs(ux * vy - uy * vx) > 1e-4 * u * v:
        return None
    at = min((a, b), key=lambda e: math.hypot(e[0] - label[0], e[1] - label[1]))
    along = ((at[0] - p[0]) * vx + (at[1] - p[1]) * vy) / v
    foot = (p[0] + along * vx / v, p[1] + along * vy / v)
    return (at, foot) if abs(math.hypot(at[0] - foot[0], at[1] - foot[1]) - want) <= TOL else None


def _length(view, d, geo, verts, pts, label):
    p, q, want = pts[0], pts[2], abs(d["value"]) * 1000
    axis = _axis(p, q, want, label, (pts[:2], pts[2:4]))
    if axis is None:
        ends = _across(pts, want, label)
        if ends is None:
            return None
        axis, (p, q) = "d", ends
    typ = {"x": "DistanceX", "y": "DistanceY", "d": "Distance"}[axis]
    subs = []
    for at in (p, q):
        sub = _vertex(verts, at) or (_side(geo, at, axis) if axis != "d" else None)
        subs.append(sub)
    if subs[0] and subs[0] == subs[1]:
        return None
    # a corner a hair beside the point SOLIDWORKS measured from would show 73.01 for 73.00
    at = dict(("Vertex%d" % i, (v.x, v.y)) for i, v in verts)
    if all(s in at for s in subs):
        def span(a, b):
            dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
            return dx if axis == "x" else dy if axis == "y" else math.hypot(dx, dy)
        off = abs(span(at[subs[0]], at[subs[1]]) - want)
        if off > 1e-3 and abs(span(p, q) - want) < off / 2:
            subs = [s if math.hypot(at[s][0] - e[0], at[s][1] - e[1]) <= 1e-4 else None for s, e in zip(subs, (p, q))]
    return typ, [s or _new_point(view, e) for s, e in zip(subs, (p, q))]


def _round(view, d, geo, verts, centre, label):
    r = abs(d["value"]) * (500 if d["kind"] == "diameter" else 1000)
    way = math.atan2(label[1] - centre[1], label[0] - centre[0])
    hits = []
    for i, e in geo:
        c = e.Curve
        if hasattr(c, "Radius") and hasattr(c, "Center") and abs(c.Radius - r) <= TOL \
                and math.hypot(c.Center.x - centre[0], c.Center.y - centre[1]) <= TOL:
            mid = e.valueAt((e.FirstParameter + e.LastParameter) / 2)
            turn = abs((math.atan2(mid.y - centre[1], mid.x - centre[0]) - way + math.pi) % (2 * math.pi) - math.pi)
            whole = abs(abs(e.LastParameter - e.FirstParameter) - 2 * math.pi) < 1e-6
            hits.append((0.0 if whole else turn, i))
    if hits and d.get("as_length"):          # drawn as a length with extension lines: beside the circle upright, else level
        dx, dy = label[0] - centre[0], label[1] - centre[1]
        axis = "y" if abs(dx) > abs(dy) else "x"
        ends = [(centre[0] + (s * r if axis == "x" else 0.0), centre[1] + (s * r if axis == "y" else 0.0)) for s in (-1, 1)]
        subs = [_vertex(verts, at) or _side(geo, at, axis, 4 * r) for at in ends]
        if not all(subs) or subs[0] != subs[1]:
            return "Distance" + axis.upper(), [s or _new_point(view, at) for s, at in zip(subs, ends)]
    if hits:
        return ("Diameter" if d["kind"] == "diameter" else "Radius"), ["Edge%d" % min(hits)[1]]
    if d["kind"] != "diameter":
        return None
    for axis, typ in (("x", "DistanceX"), ("y", "DistanceY")):      # a hole seen from its side: between its two lines
        ends = [(centre[0] + s * r, centre[1]) if axis == "x" else (centre[0], centre[1] + s * r) for s in (-1, 1)]
        subs = [_side(geo, at, axis, 4 * r) for at in ends]
        if all(subs) and subs[0] != subs[1]:
            return typ, subs
    return None


def _angle(view, d, geo, verts, pts, label):
    """Three points: one on each side and the corner. (FreeCAD takes the angle of two edges by their direction, which is as
    often the other angle.)"""
    (a, b), (p, q) = (pts[0], pts[1]), (pts[2], pts[3])
    ux, uy, vx, vy = b[0] - a[0], b[1] - a[1], q[0] - p[0], q[1] - p[1]
    u, v, cross = math.hypot(ux, uy), math.hypot(vx, vy), ux * vy - uy * vx
    if u <= TOL or v <= TOL or abs(cross) < 1e-6 * u * v:
        return None
    t = ((p[0] - a[0]) * vy - (p[1] - a[1]) * vx) / cross
    corner = (a[0] + t * ux, a[1] + t * uy)
    want, best = abs(d["value"]), None
    way = math.atan2(label[1] - corner[1], label[0] - corner[0])
    for su in (1, -1):
        for sv in (1, -1):
            one, two = math.atan2(su * uy, su * ux), math.atan2(sv * vy, sv * vx)
            turn = (two - one + math.pi) % (2 * math.pi) - math.pi
            if abs(abs(turn) - want) > 1e-4:
                continue
            off = abs((way - one - turn / 2 + math.pi) % (2 * math.pi) - math.pi)      # the label from the middle
            if best is None or off < best[0]:
                best = (off, su, sv, one + turn / 2)
    if best is None:
        return None

    def far(ends, sign, dx, dy, n):
        """The end of a side that lies furthest out from the corner, or a point on it when both lie the other way."""
        out, at = max((((e[0] - corner[0]) * dx + (e[1] - corner[1]) * dy) * sign / n, e) for e in ends)
        return at if out > TOL else (corner[0] + sign * dx, corner[1] + sign * dy)

    three = [far((a, b), best[1], ux, uy, u), corner, far((p, q), best[2], vx, vy, v)]
    scale = view.getScale() if hasattr(view, "getScale") else float(view.Scale)
    # on the sheet, m; how far the label is from the middle of the angle; which way that middle is
    d["corner"] = ((corner[0] * scale + view.X.Value) / 1000, (corner[1] * scale + view.Y.Value) / 1000, best[0], best[3])
    return "Angle3Pt", [_vertex(verts, at) or _new_point(view, at) for at in three]


def _found(geo, verts, pts, want, label):
    """How many of a length's points lie on the view's lines, 0 when no way of measuring between them gives its value."""
    if _axis(pts[0], pts[2], want, label) is None and _across(pts, want, label) is None:
        return 0
    return 1 + sum(1 for p in pts if _vertex(verts, p) or any(_straight(e) and max(_off(e, p)) <= TOL for _i, e in geo))


def find(view, d, geo, verts, scale, label):
    """(TechDraw type, [sub names]) of a dimension with d["ends"], or None. ``label``: page mm from the view's middle."""
    if not d.get("ends") or not d.get("value") or not (geo or verts):      # (no lines: the view's model was not found)
        return None
    pts = [((x * 1000 - view.X.Value) / scale, (y * 1000 - view.Y.Value) / scale) for x, y in d["ends"]]
    label = (label[0] / scale, label[1] / scale)
    if d.get("other_ends"):
        own = [((x * 1000 - view.X.Value) / scale, (y * 1000 - view.Y.Value) / scale) for x, y in d["other_ends"]]
        want = abs(d["value"]) * 1000
        if _found(geo, verts, own, want, label) > _found(geo, verts, pts, want, label):
            pts, d["ends"] = own, d["other_ends"]
    if d["kind"] == "linear":
        return _length(view, d, geo, verts, pts, label)
    if d["kind"] in ("radius", "diameter"):
        if d.get("cls") == "moDisplayDistanceDim_c":            # a diameter measured as a length
            return _length(view, d, geo, verts, pts, label)
        return _round(view, d, geo, verts, pts[0], label)
    if d["kind"] == "angular":
        return _angle(view, d, geo, verts, pts, label)
    return None


def _decimals(text):
    """How many decimals show the number SOLIDWORKS shows: 2 for 63.00, 3 for .750, and as many as a fraction needs to stay
    exact (4 for 1 5/16). None when the text holds no number or several (45\u00b030')."""
    text = re.sub(r"<[^>]*>|\[[^\]]*\]", " ", text or "")        # (symbols, and the second unit's value in brackets)
    part = re.search(r"\d/(\d+)(?!\d|.*\d)", text)
    if part:
        n = int(part.group(1)).bit_length() - 1
        return n if 1 <= n <= 9 and int(part.group(1)) == 1 << n else None
    m = re.fullmatch(r"\D*?(?:\d+(?:[.,](\d+))?|[.,](\d+))\D*", text)
    return len(m.group(1) or m.group(2) or "") if m else None


def symbols(text):
    """SOLIDWORKS's codes in a dimension's text as the signs they stand for."""
    from swfiles.slddrw.walked import shown_text
    return shown_text(text or "").replace("\r\n", "\n")


SIGNS = {"": "", "R": "R", "<MOD-DIAM>": "\u2300"}


def texts(d):
    """(text before the value, after it, [what of them is neither prefix nor suffix: before, right after the value, at the
    end]). A drawing is saved with a changed prefix or suffix, not with a change of the rest (dimtextsave)."""
    lead = symbols(d["above"]) + "\n" if d.get("above") else ""
    fit = " %s" % d["follows"] if d.get("follows") else ""
    tail = "\n" + symbols(d["below"]) if d.get("below") else ""
    if d.get("brackets"):
        lead, tail = lead + "(", ")" + tail
    return lead + symbols(d.get("prefix")), fit + symbols(d.get("suffix")) + tail, [lead, fit, tail]


def habit(dims):
    """(most decimals, are zeros at the end left out, shown length for a metre) of a drawing's lengths, or None."""
    known = [(_decimals(d["number"]), float(d["number"].replace(",", ".")) / d["value"]) for d in dims
             if d.get("number") and "/" not in d["number"] and d.get("value") and d["kind"] != "angular"]
    if not known:
        return None
    places = [n for n, _k in known]
    return max(places), min(places) < max(places), sorted(k for _n, k in known)[len(known) // 2]


def dress(dim, d, usual=None):
    """The value with the decimals SOLIDWORKS shows and the texts round it. ``usual``: habit() of the drawing, for a dimension
    that keeps no text of its own."""
    if not dim.FormatSpec:
        return
    before, after, d["text_frame"] = texts(d)
    if d.get("no_value"):               # a hole callout: all of it is text
        dim.Arbitrary = True
        dim.FormatSpec = before + after
        _callout_look(dim)
        return
    sign = before.replace("%", "%%") if (before, after) != ("", "") else ""
    n = _decimals(d.get("number") or d.get("text"))
    if n is None and not d.get("text") and usual and d["kind"] != "angular":
        n, shown = usual[0], d["value"] * usual[2]
        while usual[1] and n and abs(round(shown, n) - round(shown, n - 1)) < 1e-9:
            n -= 1
    number = "%%.%df" % n if n is not None else dim.FormatSpec[dim.FormatSpec.find("%"):]
    dim.FormatSpec = sign + number + after.replace("%", "%%")
    if n is None or after or d.get("prefix", "") not in SIGNS or (d.get("tolerance") or {}).get("type"):
        return
    try:
        import FreeCAD as App
        if not App.GuiUp:
            return
        from swstyle import drawdimpm, drawdocprops
        # Document Properties write a plain dimension again with the document's decimals: one with other decimals (an
        # angle: 45 beside 63.00) keeps them as options of its own
        document = drawdimpm._digits(drawdocprops.prop(dim.Document, "dim_precision"))
        value = math.degrees(d["value"]) if d["kind"] == "angular" else d["value"] * 1000
        shown = drawdimpm._spec(value, document, drawdimpm.trailing_zeroes(dim))
        if shown.endswith("w") and n == 0 or shown == "%%.%df" % n:
            return
        drawdimpm.apply(dim, precision="." + "123456789"[:n] if n else "None", text=sign + drawdimpm.DIM)
    except Exception as exc:
        App.Console.PrintLog("FreeCAD: dimension decimals: %s\n" % exc)


def _callout_look(dim):
    """A hole callout's text is level at the end of a broken leader, whatever the other diameters of the drawing do."""
    try:
        import FreeCAD as App
        if not App.GuiUp:
            return
        look = dim.ViewObject
        dim.addProperty("App::PropertyString", "SWTextPosition", "FreeCAD", "Custom text position")
        dim.setPropertyStatus("SWTextPosition", "Hidden")
        dim.SWTextPosition = "Broken leader, horizontal text"
        look.StandardAndStyle = "ISO Referencing"
        if dim.Type == "Diameter":
            look.RenderingExtent = "Confined"           # its leader ends at the arrow on the hole
    except Exception as exc:
        App.Console.PrintLog("FreeCAD: hole callout: %s\n" % exc)


ARROW, HEIGHT = 3.56, 3.5       # mm on the page: a drawing's usual arrow length and text height


def _sizes(dim):
    """(arrow length, text height) of the drawing's dimensions, mm."""
    from swstyle import drawdocprops
    known = drawdocprops.stored(dim.Document)
    return float(known.get("dim_arrow_size") or ARROW), float(known.get("dim_height") or HEIGHT)


def _width(text, height=HEIGHT):
    """About how wide SOLIDWORKS writes a dimension's text (its usual font, Century Gothic), mm."""
    text = re.sub(r"<[^>]*>", "O", text)
    return height * 1.19 * sum(0.554 if c.isdigit() else 0.277 if c in " .,'()" else 0.87 if c == "O" else 0.6 for c in text)


def arrows(dim, d, scale):
    """Where SOLIDWORKS draws arrows and leaders. Those of a length go outside when there is less than one arrow length left
    beside each arrow, those of an angle when they don't fit (measured on its own PDFs). The leader of a diameter or
    radius with its text outside ends at its one arrow."""
    import FreeCAD as App
    if not getattr(App, "GuiUp", False) or not d.get("ends"):
        return
    kind = str(dim.Type)
    at = d["text_xy"]
    if kind in ("Diameter", "Radius"):
        away = 1000 * math.hypot(at[0] - d["ends"][0][0], at[1] - d["ends"][0][1])
        if away > abs(d["value"]) * (500 if kind == "Diameter" else 1000) * scale and dim.ViewObject.RenderingExtent != "Minimal":
            dim.ViewObject.RenderingExtent = "Confined"
        return
    arrow, height = _sizes(dim)
    spare = 4 * arrow
    if kind.startswith("Distance"):
        p, q = d["ends"][0], d["ends"][2]
        if d.get("as_length"):                  # (a radial one holds the circle's middle)
            r = abs(d["value"]) * scale / (2 if d["kind"] == "diameter" else 1)
            p, q = (p[0] - r, p[1] - r), (p[0] + r, p[1] + r)
        ux, uy = {"DistanceX": (1.0, 0.0), "DistanceY": (0.0, 1.0)}.get(kind, (q[0] - p[0], q[1] - p[1]))
        n = math.hypot(ux, uy)
        if n < 1e-9:
            return
        ux, uy = ux / n, uy / n
        a, b, t = (1000 * (e[0] * ux + e[1] * uy) for e in (p, q, at))
        room, between = abs(d["value"]) * 1000 * scale, min(a, b) < t < max(a, b)
    elif kind == "Angle3Pt" and d.get("corner"):
        rx, ry = 1000 * (at[0] - d["corner"][0]), 1000 * (at[1] - d["corner"][1])
        n = math.hypot(rx, ry)
        if n < 1e-9:
            return
        ux, uy = -ry / n, rx / n
        room, between, spare = abs(d["value"]) * n, d["corner"][2] < abs(d["value"]) / 2, 2 * arrow
        a = b = 0.0                             # (t: on which side of the middle the text is, the way the angle turns)
        t = (math.atan2(ry, rx) - d["corner"][3] + math.pi) % (2 * math.pi) - math.pi
    else:
        return
    need = spare
    if between:
        need += (1 + max(_width(t, height) for t in _shown(dim, d).split("\n"))) * abs(ux) + height * abs(uy)
    d["arrows_out"] = need > room           # (swfiles.slddrw.arrowside draws them so)
    if not between:
        _knee(dim, d, ux, uy, t < min(a, b))


ABOVE = 0.772       # of the text's height: from the middle of a text to the dimension line under it, as TechDraw draws them


def on_its_line(dim, d):
    """A drawing whose texts stand on the dimension line (all standards but ANSI) stores the point of the line under the
    text's middle (measured on SOLIDWORKS' own pictures of its sheets); TechDraw's place is the text's middle."""
    import FreeCAD as App
    if not getattr(App, "GuiUp", False) or not d.get("ends") or d.get("text_off") or d.get("no_value"):
        return
    from swstyle import drawdocprops
    kind, standard = str(dim.Type), drawdocprops.prop(dim.Document, "standard")
    page = drawdocprops.TEXT_PAGES.get(kind, "Linear")
    if standard == "ANSI" or drawdocprops.text_default(page, standard) != "Solid leader, aligned text":
        return
    at = d["text_xy"]
    if kind.startswith("Distance"):
        p, q = d["ends"][0], d["ends"][2]
        x, y = {"DistanceX": (1.0, 0.0), "DistanceY": (0.0, 1.0)}.get(kind, (q[0] - p[0], q[1] - p[1]))
    elif kind in ("Diameter", "Radius"):
        x, y = at[0] - d["ends"][0][0], at[1] - d["ends"][0][1]
    elif kind == "Angle3Pt" and d.get("corner"):
        x, y = d["corner"][1] - at[1], at[0] - d["corner"][0]
    else:
        return
    n = math.hypot(x, y)
    if n < 1e-9:
        return
    x, y = x / n, y / n
    if x < -1e-3 or abs(x) <= 1e-3 and y < 0:       # texts are read from below or from the right
        x, y = -x, -y
    far = ABOVE * _sizes(dim)[1] + (0.3 if d.get("brackets") else 0.0)
    d["text_off"] = (-y * far, x * far)             # (fcbridge takes it off again)
    dim.X, dim.Y = dim.X.Value + d["text_off"][0], dim.Y.Value + d["text_off"][1]


def chamfer(page, view, d, scale):
    """The chamfer dimension d as FreeWorks' own one: its text on a leader to the chamfer's edge, following view and
    model. None when the view hasn't both of its edges, or they would give another text than the file's."""
    import FreeCAD as App
    ends = d.get("ends")
    if d.get("cls") != "moDisplayChamferDim_c" or not ends or len(ends) != 4 or not getattr(App, "GuiUp", False):
        return None
    from swstyle import drawdimtools as T
    x0, y0 = T.D.view_position(view)
    p, q, r, s = ((1000 * e[0] - x0, 1000 * e[1] - y0) for e in ends)
    p, q, r, s = ((x / scale, y / scale) for x, y in (p, q, r, s))
    for pair in (((p, q), (r, s)), ((r, s), (p, q))):          # (the chamfer's edge is one of the view's, so is the other)
        there = T.follow_chamfer(view, *pair)
        if there and all(min(math.dist(a, b) for b in new) < 0.02 for old, new in zip(pair, there) for a in old):
            break
    else:
        return None
    text = d.get("text") or ""
    places = len(re.match(r"[^\d]*\d*\.?(\d*)", text).group(1))
    how = next((f for f in ("1 X 45\u00b0", "45\u00b0 X 1", "1 X 1", "C1") if T.chamfer_text(*there, f, places) == text), None)
    if how is None:
        return None
    x, y = (1000 * v for v in d["text_xy"])
    tip = x0 + scale * (there[0][0][0] + there[0][1][0]) / 2
    middle = getattr(T, "chamfer_text_middle", None)
    # (its bend is its place; the file has the text's middle)
    off = (middle(page.Document, text) if middle else T.DA._text_width(text) / 2 + 5) * (1 if tip > x else -1)
    sign = T.make_chamfer_dimension(page, view, *there, (x + off, y), how, places)
    for axis, v in (("X", x + off - x0), ("Y", y - y0)):       # (more digits than its maker writes, or it looks moved)
        sign.setExpression(axis, "%s.%s + %.9f mm" % (view.Name, axis, v))
    d["text_off"] = (off, 0.0)
    return sign


CAPITALS = 0.73                 # a font's capital height: TechDraw's font size of a dimension is that of its capitals


def ordinates(page, view, row, verts, scale):
    """A row of ordinate dimensions (its dimensions' dicts) as FreeWorks' own ordinate set: the texts where the file has
    them, from the same zero. None when the points don't give the file's values, or their texts don't stand in one line."""
    import FreeCAD as App
    if not getattr(App, "GuiUp", False) or not all(d.get("ends") and d.get("value") is not None for d in row):
        return None
    from swstyle import drawdimtools as T
    from swstyle import drawdocprops
    zero = [d for d in row if abs(d["value"]) < 1e-9]
    if len(zero) != 1 or len(row) < 2:
        return None
    row = zero + [d for d in row if d is not zero[0]]           # (each other one has the zero's two points, then its own)
    x0, y0 = T.D.view_position(view)
    ends = [[((1000 * x - x0) / scale, (1000 * y - y0) / scale) for x, y in e]
            for e in [row[1]["ends"][:2]] + [d["ends"][2:] for d in row[1:]]]
    texts = [(1000 * d["text_xy"][0] - x0, 1000 * d["text_xy"][1] - y0) for d in row]
    for axis in (1, 0):
        if all(abs(abs(p[axis] - ends[0][0][axis]) - 1000 * d["value"]) <= TOL for d, e in zip(row, ends) for p in e) \
                and max(t[1 - axis] for t in texts) - min(t[1 - axis] for t in texts) < 0.5:
            break
    else:
        return None
    line = texts[0][1 - axis]
    points = [min(e, key=lambda p: abs(p[1 - axis] * scale - line)) for e in ends]       # (the end next to the texts)
    height = float(drawdocprops.prop(page.Document, "dim_height") or T.DA.TEXT_SIZE) / CAPITALS
    places = max(_decimals(d.get("number") or d.get("text")) or 0 for d in row)
    refs = [int((_vertex(verts, p) or "Vertex-1")[6:]) for p in points]
    direction = "v" if axis else "h"
    s = T.make_ordinate(page, view, points[0], points[1:], direction, line, places, True, False, refs)
    s.addProperty("App::PropertyString", "SWOrdinateLook", "FreeCAD", "Ordinate dimension")
    s.setPropertyStatus("SWOrdinateLook", "Hidden")
    s.SWOrdinateLook = "%g|%.12g|%s|%s" % (height, scale, direction, ";".join(
        "%.9g:%.9g" % (p[axis] - points[0][axis], t[axis]) for p, t in zip(points, texts)))
    T.redraw_ordinate(s)
    return s


KNEE = 6.35                     # the level piece of a bent leader, mm


def _knee(dim, d, ux, uy, back):
    """Level text past the end of a dimension line that isn't level itself stands beside a bent leader, and its stored
    place is the bend (45 degrees, 3.00 and 8.00 of two drawings, measured on SOLIDWORKS' own PDFs). ux, uy: the line's
    direction; back: the text is past its start. The leader goes on the way the line points there, or right."""
    from swstyle import drawdocprops
    if abs(uy) < 0.02 or drawdocprops.prop(dim.Document, "standard") != "ANSI":        # (the others write along the line)
        return
    side = -1 if (-ux if back else ux) < -0.02 else 1
    off = side * (KNEE + 1 + max(_width(t, _sizes(dim)[1]) for t in _shown(dim, d).split("\n")) / 2)
    d["text_off"] = (off, 0.0)                      # (fcbridge takes it off again)
    dim.X = dim.X.Value + off
    if "SWTextPosition" not in dim.PropertiesList:
        dim.addProperty("App::PropertyString", "SWTextPosition", "FreeCAD", "Custom text position")
        dim.setPropertyStatus("SWTextPosition", "Hidden")
    dim.SWTextPosition = "Broken leader, horizontal text"
    dim.ViewObject.StandardAndStyle = "ASME Referencing"


def _shown(dim, d):
    """The dimension's text, for its width: the file's own, else the value the way FreeCAD is told to write it."""
    if d.get("text"):
        return d["text"]
    value = math.degrees(d["value"]) if str(dim.Type) == "Angle3Pt" else d["value"] * 1000
    spec = re.search(r"%(?:\.(\d+))?([a-zA-Z])", dim.FormatSpec)
    if not spec:
        return "%.2f" % value
    number = "%.*f" % (int(spec.group(1) or 2), abs(value))
    if spec.group(2) == "w" and "." in number:        # (w: without the zeros at the end)
        number = number.rstrip("0").rstrip(".")
    return dim.FormatSpec[:spec.start()] + number + dim.FormatSpec[spec.end():]
