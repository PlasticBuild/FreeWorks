# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a half section and a removed section show beside their lines: the hatch on the cut and the cutting line on the view
they were cut from, with arrows and letters.

Both views are drawn from a shape that the drawing makes of the model (drawviews.DrawingShape, Half and Slice), so TechDraw
does not know them as sections. The hatch and the line are symbols tied to their views; drawcut draws them again when the
part, the scale or the letter changes. Views of older drawings have no hatch and keep the line they have."""
import FreeCAD as App

from . import drawings as D, drawviews as DV, drawcut

V = App.Vector
KINDS = ("Half", "Slice")
ON = "SWCutOn"                  # on the section: the view it was cut from
HATCH_OF = "SWCutHatchOf"       # on a hatch: its section
LINE_OF = "SWCutLineOf"         # on a cutting line: its section
MARGIN = {"Half": 4.0, "Slice": 3.0}    # sheet mm the cutting line runs past the part
TICK, STEM, HEAD, LETTER = 4.0, 9.0, 3.5, 7.0       # sheet mm, as TechDraw draws a section's cutting line


def cut_of(v):
    """The shape made for the half or removed section v, None for every other view."""
    if getattr(v, "TypeId", "") != "TechDraw::DrawViewPart":
        return None
    todo = list(getattr(v, "Source", None) or []) + list(getattr(v, "XSource", None) or [])     # pasted from another drawing
    while todo:
        o = todo.pop()
        if DV.is_drawing_shape(o):
            if o.Kind in KINDS:
                return o
            if o.Kind == "Mirror":          # Mirror View on the section
                todo += list(o.Base or [])
    return None


def parent_of(v):
    return v.Document.getObject(getattr(v, ON, "") or "")


def begin(v, base):
    """The new section v, cut from base, gets its hatch, its cutting line and its label (in the caller's undo step)."""
    v.addProperty("App::PropertyString", ON, "FreeCAD", "the view this section was cut from")
    v.setPropertyStatus(ON, ["Hidden"])
    setattr(v, ON, base.Name)
    page = D.page_of(v)
    hatch(page, v)
    line(page, v)
    from . import drawdocprops as DDP
    DDP.label_view(v, dict(DDP.defaults(), **DDP.stored(v.Document)))


def pasted(page, pairs):
    """pairs: (a view that was copied, its copy). A copied section gets its hatch, and its cutting line on the copy of the view
    it was cut from, as the first one has them; so does one that was cut out and made again (in the paste's undo step)."""
    copies = [c for _o, c in pairs]
    for o, c in pairs:
        if hasattr(c, ON) and cut_of(c) is not None:
            if (o is c or hatches_of(o)) and not hatches_of(c):
                hatch(page, c)
            if (o is c or lines_of(o)) and not lines_of(c) and parent_of(c) in copies:
                line(page, c)


def _of(v, prop):
    return [o for o in v.Document.Objects if getattr(o, prop, "") == v.Name]


# --------------------------------------------------------------------------- the hatch
def hatches_of(v):
    return _of(v, HATCH_OF)


def hatch_sig(v):
    cut = cut_of(v)
    sig = drawcut.signature([cut] + list(cut.Base or []) + DV.source_shapes(v), v.Direction, v.XDirection, DV.view_scale(v),
                            cut.Origin, cut.Normal, list(cut.Rect or []))
    return DV.with_far(sig, lambda: (DV.components(cut.Base or [], cut.Placed), cut.Origin))


def hatch(page, v):
    again = drawcut.Redraw(page, hatches_of(v), hatch_sig(v))
    _hatches(v, cut_of(v), again)
    return again.done()


def cut_faces(cut):
    """[(component, the faces of it that the section cuts)] in the model."""
    import Part
    n, u = D._unit(cut.Normal), D._unit(cut.AxisU)
    side = None
    if cut.Kind == "Half":
        # only the side that was taken out in front of the cut
        u0, v0, u1, v1 = list(cut.Rect)[:4]
        side = Part.makeBox(abs(u1 - u0), abs(v1 - v0), 2.0)
        side.Placement = App.Placement(cut.Origin + App.Rotation(u, n.cross(u), n, "ZXY").multVec(V(min(u0, u1), min(v0, v1), -1.0)),
                                       App.Rotation(u, n.cross(u), n, "ZXY"))
    out = []
    for c in DV.components(cut.Base or [], cut.Placed):
        faces = DV._cut_faces(c["shape"], cut.Origin, n)
        if side is not None:
            faces = [g for f in faces for g in f.common(side).Faces]
        out.append((c, faces))
    return out


def _hatches(v, cut, again):
    from .drawannot import on_sheet
    k, (_d, x, y), centre, mirrors = DV.view_scale(v), D.view_frame(v), DV.placed_centre(v), DV.mirrors_of(v)
    for i, (c, faces) in enumerate(cut_faces(cut)):
        polys = []
        for f in faces:
            for ring in DV.face_rings(f):
                at = [DV.across(mirrors, q) - centre for q in ring]
                polys.append([(q.dot(x) * k, q.dot(y) * k) for q in at])
        if not polys:
            continue
        xs, ys = [p[0] for q in polys for p in q], [p[1] for q in polys for p in q]
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        angle, step = DV._auto_hatch_step(v, i, c)
        body = '<path d="%s" stroke="#000" stroke-width="0.18" fill="none"/>' % " ".join(
            "M%g %g L%g %g" % (a[0] - cx, cy - a[1], b[0] - cx, cy - b[1])
            for a, b in DV.hatch_segments(polys, angle, DV.AUTO_HATCH_GAP * step))
        again.put("AutoHatch", body, max(max(xs) - min(xs), max(ys) - min(ys)) / 2 * 1.5 + 1, on_sheet(v, (cx, cy)),
                  "%s hatch %s" % (v.Label, c["label"]), "AutoHatch",
                  {HATCH_OF: ("App::PropertyString", v.Name, "its section view")}, v, tied=True)


# --------------------------------------------------------------------------- the cutting line
def lines_of(v):
    return _of(v, LINE_OF)


def line_sig(v):
    cut, base = cut_of(v), parent_of(v)
    return drawcut.signature([cut] + DV.source_shapes(base), DV.placed_centre(base), base.Direction, base.XDirection,
                             DV.view_scale(base), cut.Origin, cut.Normal, cut.AxisU, list(cut.Rect or []), v.SectionSymbol,
                             *([_broken(base).plan.steps] if DV.is_broken_view(base) else []))


def _broken(base):
    from . import drawbrokenlines
    return drawbrokenlines.Place(base)


def _box(shapes, x, y, z):
    """The tight box of shapes along the axes x, y, z."""
    box = App.BoundBox()
    m = App.Matrix(x.x, x.y, x.z, 0, y.x, y.y, y.z, 0, z.x, z.y, z.z, 0, 0, 0, 0, 1)
    for s in shapes:
        if not s.isNull():
            t = s.copy()
            t.Placement = App.Placement(m) * t.Placement
            box.add(t.optimalBoundingBox(False))
    return box


def path(v):
    """The cutting line on the parent view: points in sheet mm from the view's centre before the view is turned, and the way
    from the line to the viewer there."""
    cut, base = cut_of(v), parent_of(v)
    k, (d, x, y), centre, mirrors = DV.view_scale(base), D.view_frame(base), DV.placed_centre(base), DV.mirrors_of(base)
    n, u, o, past = D._unit(cut.Normal), D._unit(cut.AxisU), cut.Origin, MARGIN[cut.Kind] / k
    if cut.Kind == "Half":
        r = list(cut.Rect)
        side = u if r[0] + r[2] > 0 else u * -1.0
        shapes = [DV.placed_shape(s) for s in DV.source_shapes(base) if hasattr(s, "Shape")]
        model = [o + n * (_far(shapes, n, o) + past), o, o + side * (_far(shapes, side, o) + past)]
    else:
        ends = _box([cut.Shape], u, n.cross(u), n)
        at = o.dot(u)
        model = [o + u * (ends.XMin - at - past), o + u * (ends.XMax - at + past)]

    def flat(p):
        q = DV.across(mirrors, p) - centre
        return q.dot(x) * k, q.dot(y) * k
    a, b = flat(o), flat(o + n)
    way = V(b[0] - a[0], b[1] - a[1], 0)
    if DV.is_broken_view(base):
        place, model, pts = _broken(base), [DV.across(mirrors, p) for p in model], []
        for p, q in zip(model, model[1:]):
            pts += place.way(p, q)[1 if pts else 0:]
    else:
        pts = [flat(p) for p in model]
    return pts, way.normalize() if way.Length > 1e-9 else V(0, 1, 0)


def _far(shapes, way, o):
    """How far the shapes reach from o along way."""
    side = D._unit(way.cross(V(0, 0, 1)) if abs(way.z) < 0.9 else way.cross(V(1, 0, 0)))
    return max(0.0, _box(shapes, way, side, way.cross(side)).XMax - o.dot(way))


def line(page, v):
    """The cutting line of v on the view it was cut from."""
    base = parent_of(v)
    if base is None:
        return []
    pts, way = path(v)
    return symbol(page, base, pts, [], [way, way], v.SectionSymbol, lines_of(v), line_sig(v),
                  {LINE_OF: ("App::PropertyString", v.Name, "its section view")})


def symbol(page, base, pts, corners, ways, letters, old, sig, props, upright=False):
    """A cutting line on the view base: a chain line, heavy at its ends and corners, with arrows the way one looks. pts: its
    points, sheet mm from the view's centre before the view is turned; corners: those of them that are heavy too. ways: to the
    viewer, at its two ends. old, sig, props: as drawcut.Redraw has them. upright: the letters are, on a turned view as well."""
    from .drawannot import on_sheet
    from xml.sax.saxutils import escape
    font = App.ParamGet("User parameter:BaseApp/Preferences/Mod/TechDraw/Labels").GetString("LabelFont", "osifont")
    body, ends = "", []
    for p, q, way in ((pts[0], pts[1], ways[0]), (pts[-1], pts[-2], ways[1])):
        t = V(q[0] - p[0], q[1] - p[1], 0)
        t = t.normalize() if t.Length > 1e-9 else V(1, 0, 0)
        a, b, tail = V(p[0], p[1], 0) - t * (TICK / 2), V(p[0], p[1], 0) + t * (TICK / 2), V(p[0], p[1], 0) + way * STEM
        ends.append((V(p[0], p[1], 0), a, b, tail, V(p[0], p[1], 0) + way * (STEM + 3.5), way))
    every = [e for q in ends for e in q[:5]] + [V(q[0], q[1], 0) for q in pts]
    cx, cy = (min(q.x for q in every) + max(q.x for q in every)) / 2, (min(q.y for q in every) + max(q.y for q in every)) / 2
    put = lambda q: (q[0] - cx, cy - q[1])
    body += '<polyline points="%s" fill="none" stroke="#000" stroke-width="0.25" stroke-dasharray="6 1.5 1.5 1.5"/>' % " ".join(
        "%g,%g" % put(q) for q in pts)
    for before, q, after in zip(pts, pts[1:], pts[2:]):
        if q not in corners:
            continue
        legs = [V(e[0] - q[0], e[1] - q[1], 0) for e in (before, after)]
        turn = [put(q + e * min(1.0, TICK / 2 / e.Length)) if e.Length > 1e-9 else put(q) for e in legs]
        body += '<polyline points="%g,%g %g,%g %g,%g" fill="none" stroke="#000" stroke-width="0.5"/>' % (turn[0] + put(q) + turn[1])
    for tip, a, b, tail, letter, way in ends:
        across = V(-way.y, way.x, 0) * (HEAD / 7)
        body += '<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="0.5"/>' % (put(a) + put(b))
        body += '<line x1="%g" y1="%g" x2="%g" y2="%g" stroke="#000" stroke-width="0.18"/>' % (put(tip) + put(tail))
        neck = tip + way * HEAD
        body += '<path d="M%g %g L%g %g L%g %g Z" fill="#000" stroke="none"/>' % (put(tip) + put(neck + across) + put(neck - across))
        x, y = put(letter)
        turned = ' transform="rotate(%g %g %g)"' % (float(base.Rotation), x, y) if upright and base.Rotation else ""
        body += ('<text x="%g" y="%g" font-family="%s" font-size="%g" text-anchor="middle"%s>%s</text>'
                 % (x, y + LETTER * 0.36, font, LETTER, turned, escape(letters)))
    reach = max(max(abs(q.x - cx), abs(q.y - cy)) for q in every) + LETTER
    again = drawcut.Redraw(page, old, sig)
    again.put("SectionLine", body, reach, on_sheet(base, (cx, cy)), "Section Line %s-%s" % (letters, letters),
              "SectionLine", props, base, tied=True)
    return again.done()


def jobs(page, v):
    """drawcut's list for a half or removed section: what of it is drawn over the views, when it is out of date and how."""
    if not hasattr(v, ON) or cut_of(v) is None:
        return []
    out = [("cut hatch", hatches_of(v), hatch_sig(v), lambda: hatch(page, v))]
    if parent_of(v) is not None and lines_of(v):
        out.append(("cut line", lines_of(v), line_sig(v), lambda: line(page, v)))
    return out
