# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: the cutting line of an offset or aligned section ends a little outside its view, also after the part
grew or shrank.

TechDraw draws such a line as long as the wire it cuts along, which is made once. An aligned section stops where the wire
stops, so what the part had grown by was missing in the section.

FreeCAD 26.3 cuts with a sector around the last corner at each end, whose radius is the size of the part less the distance of
that corner from the middle between the wire's ends. With the corner far from the middle that is too small: an offset section showed a
notch at the other end of the part, and an aligned section stayed empty, as it does whenever a leg is longer than the radius.
So the wire has one more corner in such a leg (guarded).

An aligned section stays empty too when its wire is further from the model's origin, along the line of sight of the view it is
cut from, than the part is large. How deep the wire lies does not show, so it is laid nearer to the origin then (_depth). A
part that is all of twice its size away is out of reach of that. Its section is cut from a hidden twin of the view, as one with a
depth is (drawviews._rebuild_twin): the part there and a speck near the origin, which makes it large enough for FreeCAD. The
speck lies where the section takes the part away (speck).

FreeCAD closes the wire of an aligned section with an arc, on the side where a point lies that it takes for the section's normal
times the size of the part: from the model's origin, not from the wire. A part some way off got its arc on the wrong side when its
wire bends sharply, and each leg was drawn from the back, in the place of the other one. With a long normal the way to the origin
does not count (long_normal)."""

import math

import FreeCAD as App

from . import drawcut, drawings as D, drawplacing

NEAR_END = 0.01                 # model mm from the end of the wire
ONWARD = 0.05                   # how much of the way between its ends each outer leg goes along; at 0.01 the view was empty
IN_CUT = 5e-3                   # model mm from the end of the cut: with 1e-3 the piece beyond is nothing to FreeCAD at a slanted edge
REACH = 1.5                     # times its size, a part can be away from the origin
REACH_STEPS = 1.0               # the same for an offset section: its cut ends exactly that far from the origin
SLIVER = 0.05                   # model mm in front of the cut, for FreeCAD to cut away
LONG = 1e5                      # length of an aligned section's normal
FURTHER = (1, 1.3, 1.6, 2, 2.5)  # times as long, a leg of an aligned section that can't be cut otherwise
_SEEN = {}                      # (document, section): what the wire of an older drawing was first seen with


def _parts(s):
    """(the view that s is cut from, its wire), None when s has no wire that FreeWorks made."""
    from . import drawviews as DV
    if s.TypeId != "TechDraw::DrawComplexSection" or not getattr(s, "SWSectionKind", ""):
        return None
    wire, base = s.CuttingToolWireObject, DV.section_real_base(s)
    if wire is None or base is None or not wire.Name.startswith("SectionProfile") or DV.is_broken_view(base):
        return None
    return base, wire


def _up(base):
    return App.Vector(base.Direction).normalize()


def guarded(points, shapes, up, normal):
    """The wire that TechDraw cuts shapes along for the cutting line through model points: with one more corner near an end, from
    where the sector it cuts with is large enough. In an offset section (normal None) that corner is outside the part, where
    nothing shows. In an aligned one, whose SectionNormal is normal, each leg has to cut something: there it is as good as at the
    end of the cut, and only where it is needed."""
    import Part
    pts = [App.Vector(p) for p in points]
    if normal is None:
        reach = [(pts[end] - pts[corner]).Length - NEAR_END for end, corner in ((0, 1), (-1, -2))] if len(pts) > 2 else (0.0, 0.0)
        return Part.makePolygon(_with_corners(pts, *reach))
    if len(pts) > 2:
        pts = _in_sector(pts, shapes, up, normal)
    nearer = up * (_depth(pts[0].dot(up), shapes) - pts[0].dot(up))
    return Part.makePolygon([p + nearer for p in pts])


def _with_corners(pts, first, last):
    """pts with one more corner in the first and in the last leg, so far from the leg's other end; none for 0.0."""
    a, b = pts[0] - pts[1], pts[-1] - pts[-2]
    return (pts[:1] + ([pts[1] + a.normalize() * first] if IN_CUT < first < a.Length else []) + pts[1:-1]
            + ([pts[-2] + b.normalize() * last] if IN_CUT < last < b.Length else []) + pts[-1:])


def _in_sector(pts, shapes, up, normal):
    """The corners pts of an aligned section, with one more in a leg where FreeCAD's sector needs it: first where the sector is too
    small for the leg, then in the other ways, then with the ends further out. As they are when none will do."""
    size = _size(shapes)
    needed = short(pts, size, 0, 1), short(pts, size, -1, -2)
    if not any(needed) and sector_fits(pts, up, normal, size) and _onward(pts):
        return pts
    cut = [_cut_to(shapes, pts[corner], pts[end], up) - IN_CUT for end, corner in ((0, 1), (-1, -2))]
    ways = [_with_corners(pts, cut[0] if way[0] else 0.0, cut[1] if way[1] else 0.0)
            for way in dict.fromkeys((needed, (True, False), (False, True), (True, True), (False, False)))]
    for first, last in sorted(((a, b) for a in FURTHER for b in FURTHER if a + b > 2), key=sum):
        far = [pts[1] + (pts[0] - pts[1]) * first] + pts[1:-1] + [pts[-2] + (pts[-1] - pts[-2]) * last]
        ways.append(_with_corners(far, *cut))
    if not any(needed):
        ways.insert(0, pts)
    fit = [w for w in ways if sector_fits(w, up, normal, size)]
    return next((w for w in fit if _onward(w)), (fit or ways)[0])


def _onward(pts):
    """The way from the first of pts to the last goes along the last leg, and along the first. FreeCAD lays the legs side by side
    in the order of that way: with a sharp bend and one leg much shorter, they could stand in each other's place."""
    way = pts[-1] - pts[0]
    return all(way.dot(b - a) > ONWARD * way.Length * (b - a).Length for a, b in (pts[:2], pts[-2:]))


def sector_fits(pts, up, normal, size):
    """FreeCAD can cut a part of that size along the corners pts of an aligned section, and draws each leg from its right side.
    Its sector goes from the last corner at each end as far as that end's leg may reach, and is closed by an arc through a point
    on the side of the section's normal: that arc must not run through a leg, nor lie behind the legs."""
    import Part
    flat = [p - up * p.dot(up) for p in pts]
    middle = (flat[0] + flat[-1]) * 0.5
    ring, reach = flat[:], []
    for end, corner in ((0, 1), (-1, -2)):
        reach.append(size - (flat[corner] - middle).Length)
        if reach[-1] <= IN_CUT or (flat[end] - flat[corner]).Length > reach[-1]:
            return False
        ring[end] = flat[corner] + (flat[end] - flat[corner]).normalize() * reach[-1]
    top = middle + (App.Vector(normal) * size - middle).normalize() * size
    across = up.cross(ring[-1] - ring[0])
    try:
        circle = Part.Circle(ring[0], top, ring[-1])
    except Part.OCCError:                   # the three points are in one line
        return False
    side = (top - ring[0]).dot(across)
    for a, b in zip(ring, ring[1:]):        # where the circle meets the leg from a to b
        u, f = b - a, a - circle.Location
        h, q = f.dot(u) / u.dot(u), (f.dot(f) - circle.Radius ** 2) / u.dot(u)
        if h * h <= q:
            continue
        for t in (-h - math.sqrt(h * h - q), -h + math.sqrt(h * h - q)):
            p = a + u * t
            if (1e-6 < t < 1 - 1e-6 and (p - ring[0]).dot(across) * side > 0
                    and min((p - ring[0]).Length, (p - ring[-1]).Length) > IN_CUT):
                return False
    around = Part.Arc(ring[-1], top, ring[0]).toShape().discretize(30)[1:-1]
    around = [p - ring[0] for p in ring + around]
    area = sum(a.cross(b).dot(up) for a, b in zip(around, around[1:]))
    return (up.cross(ring[-1] - ring[-2]).dot(normal) > 0) == (area > 0)


def long_normal(normal):
    """The SectionNormal of an aligned section that is seen from where normal points."""
    return App.Vector(normal).normalize() * LONG


def _depth(at, shapes):
    """Where along the line of sight the wire has to lie, that lies at at now."""
    most = 0.95 * _size(shapes)
    return max(-most, min(most, at))


def _size(shapes):
    box = App.BoundBox()
    for shape in shapes:
        box.add(shape.BoundBox)
    return box.DiagonalLength


def short(pts, size, end, corner):
    """The sector around pts[corner] doesn't take in the leg to pts[end]."""
    middle = (pts[0] + pts[-1]) * 0.5
    return (pts[end] - pts[corner]).Length > 0.95 * (size - (pts[corner] - middle).Length)


def _cut_to(shapes, start, end, up):
    """How far from start the leg to end cuts shapes; 0.0 when it doesn't."""
    from . import drawunfold
    u = (end - start).normalize()
    faces = [f for shape in shapes for f in drawunfold._cut(shape, [(start, end, u)], up, False)[0]]
    return max([(drawunfold._ends(f, u)[1] - start).dot(u) for f in faces] + [0.0])


def corners(wire):
    """The points of the cutting line along wire: without the ones that guarded adds."""
    pts = [App.Vector(q.Point) for q in wire.Shape.OrderedVertexes]
    for i in range(len(pts) - 2, 0, -1):
        a, b = pts[i] - pts[i - 1], pts[i + 1] - pts[i]
        if a.dot(b) > 0 and a.normalize().cross(b.normalize()).Length < 1e-6:
            del pts[i]
    return pts


def out_of_reach(s):
    """The part lies too far from the origin for FreeCAD to cut the aligned section s from the view itself."""
    from . import drawviews as DV
    if s.TypeId != "TechDraw::DrawComplexSection" or s.CuttingToolWireObject is None:
        return False
    base = DV.section_real_base(s) or s.BaseView
    shapes = [c["shape"] for c in DV.components(DV.source_shapes(base))]
    if not shapes:
        return False
    near, far = sorted(_along(_up(base), shapes))
    return max(-near, far) > (REACH_STEPS if s.ProjectionStrategy == "Offset" else REACH) * _size(shapes)


def needs_twin(s):
    """s has to be cut from a hidden twin of its view, and is not: the part has moved out of reach since it was made, or an older
    FreeWorks made it."""
    kinds, todo = set(), list(s.BaseView.Source) if getattr(getattr(s, "BaseView", None), "SWDepthTwinOf", "") else []
    while todo:
        o = todo.pop()
        kinds.add(getattr(o, "Kind", ""))
        todo += getattr(o, "Base", None) or []
    return "Reach" not in kinds and out_of_reach(s) or "Depth" not in kinds and shows_front(s)


def _along(up, shapes):
    """How far along up the box of shapes begins and ends."""
    box = App.BoundBox()
    for shape in shapes:
        box.add(shape.BoundBox)
    way = [box.getPoint(i).dot(up) for i in range(8)]
    return min(way), max(way)


def within(points, up, n, depth, shapes, aligned):
    """What lies no further than depth from the cutting line through points, behind it and in front, leg by leg, looked at along up.
    n points to the viewer of the section. The legs of an offset section that run along n, its steps, show nothing of their own;
    an aligned one has none of those: its viewer stays on the same side all along the line, also past a right angle. (The section
    takes away what lies in front.)"""
    import Part
    low, high = _along(up, shapes)
    far = 2 * _size(shapes) + depth + max((p - points[0]).Length for p in points)
    sides, parts, flat = _behind(points, up, n, aligned), [], []
    front = SLIVER if aligned and _sharp(points, up, n) else depth

    def face(corners):
        one = Part.Face(Part.makePolygon([_at(q, up, low - 1.0) for q in corners + corners[:1]]))
        return one if one.normalAt(0, 0).dot(up) > 0 else one.reversed()
    for i, (a, b, side) in enumerate(zip(points, points[1:], sides)):
        if side is None:
            continue
        way = App.Vector(b - a).normalize()
        a = a - way * far if i == 0 else a
        b = b + way * far if i == len(points) - 2 else b
        parts.append((way, side, [a - side * front, b - side * front, b + side * depth, a + side * depth]))
    for i, (way, side, edge) in enumerate(parts):
        band = face(edge)
        for k in (i - 1, i + 1):                                       # not past a leg that comes back so sharply
            if front == SLIVER and 0 <= k < len(parts) and _sharp(points[min(i, k):max(i, k) + 2], up, -parts[max(i, k)][1]):
                on, back, at = parts[k][0], parts[k][1], points[max(i, k)]
                band = band.common(face([at - on * far - back * front, at + on * far - back * front, at + on * far + back * far,
                                         at - on * far + back * far]))
        flat += band.Faces
    for p, a, one, two in zip(points[1:], points, sides, sides[1:]):
        if one and two and two.dot(p - a) > 1e-6 * (p - a).Length:     # a gap between two legs that turn away from each other
            half = App.Vector(one + two).normalize()
            gap = [p, p + one * depth] + [p + (u + w) * (depth / (1.0 + u.dot(w))) for u, w in ((one, half), (half, two))]
            flat.append(face(gap + [p + two * depth]))
    solids = [f.extrude(up * (high - low + 2.0)) for f in flat]
    return solids[0].fuse(solids[1:]).removeSplitter() if solids[1:] else solids[0]


def _at(point, up, height):
    return point + up * (height - point.dot(up))


def _behind(points, up, n, aligned):
    """For each leg of the cutting line the way from it away from the viewer; None for a step of an offset section."""
    legs = [App.Vector(b - a).normalize().cross(up) for a, b in zip(points, points[1:])]
    if aligned:                                                        # n is square to the last leg
        return [leg if legs[-1].dot(n) < 0 else -leg for leg in legs]
    return [None if abs(leg.dot(n)) < 0.01 else leg if leg.dot(n) < 0 else -leg for leg in legs]


def as_large(kept, points, up, n, shapes, aligned):
    """kept, what within left of shapes, and a speck in front of the cut that makes it as large as shapes were. FreeCAD takes the
    size of its cut from that: too small a one cut nothing, and the view kept the lines it had."""
    import Part
    box, wide = kept.BoundBox, _size(shapes)
    if box.DiagonalLength >= wide or not kept.Solids:
        return kept
    low, high = _along(up, [kept])
    more = math.sqrt(max(0.0, wide ** 2 - box.DiagonalLength ** 2 + (high - low) ** 2))
    at = _in_front(points, up, n, aligned)
    return Part.makeCompound([kept, Part.makeBox(0.01, 0.01, 0.01, _at(at, up, high - more if low + high > 0 else low + more))])


def speck_at(s):
    """A point in front of the last leg of s, next to it."""
    return _in_front(corners(s.CuttingToolWireObject), _up(s.BaseView), App.Vector(s.SectionNormal).normalize(),
                     s.ProjectionStrategy != "Offset")


def _in_front(points, up, n, aligned):
    a, b, side = next(leg for leg in reversed(list(zip(points, points[1:], _behind(points, up, n, aligned)))) if leg[2])
    if aligned and _sharp(points, up, n):       # not where the leg before would show it
        way, before = App.Vector(b - a).normalize(), App.Vector(points[-3] - points[-2]).normalize()
        return a - side * 0.5 + way * min(0.5, 0.1 * abs(side.dot(before)) / max(0.01, abs(way.dot(before))))
    return a * 0.7 + b * 0.3 - side * 0.5


def _sharp(points, up, n):
    """Two legs of an aligned section next to each other are less than 90 degrees apart and seen from outside. FreeCAD draws for
    each leg all there is behind it, so also what the other one has cut away."""
    sides = _behind(points, up, n, True)
    ways = [App.Vector(b - a).normalize() for a, b in zip(points, points[1:])]
    return any(one.dot(two) < -1e-6 and side.dot(two) > 0 for one, two, side in zip(ways, ways[1:], sides))


def shows_front(s):
    """The aligned section s is cut from a view without what lies in front of its cutting line (_sharp)."""
    if s.TypeId != "TechDraw::DrawComplexSection" or s.ProjectionStrategy == "Offset" or s.CuttingToolWireObject is None:
        return False
    return _sharp(corners(s.CuttingToolWireObject), _up(s.BaseView), App.Vector(s.SectionNormal).normalize())


def speck(at, up, shapes):
    """A tiny solid at at, so far from shapes along up, towards the origin, that they are large enough together and no larger: the
    larger, the wider the angle between two legs has to be."""
    import Part
    low, high = _along(up, shapes)
    wide, side = _size(shapes), max(0.0, _size(shapes) ** 2 - (high - low) ** 2)
    most = max(abs(low), abs(high))
    tall = max(high - low, math.sqrt(max(0.0, max(wide, most / (0.93 * REACH_STEPS)) ** 2 - side)))
    return Part.makeBox(0.01, 0.01, 0.01, _at(at, up, high - tall if low + high > 0 else low + tall))


def _shapes(s):
    """What s is cut from: with the speck of a part that is out of reach, FreeCAD's cut is as large as both together."""
    from . import drawunfold
    out = [c["shape"] for c in drawunfold._components(s)]
    for o in list(s.BaseView.Source) if getattr(s.BaseView, "SWDepthTwinOf", "") else []:
        if getattr(o, "Kind", "") == "Reach":
            out.append(speck(o.Origin, App.Vector(o.AxisU), [b.Shape for b in o.Base]))
    return out


def refit(s):
    """The wire of the aligned section s for the size of what it is cut from now; True when it is another one."""
    if _parts(s) is None or s.ProjectionStrategy == "Offset" or drawable(s):
        return False
    base, wire = _parts(s)
    wire.Shape = guarded(corners(wire), _shapes(s), _up(base), long_normal(s.SectionNormal))
    return True


def old_depths(s):
    """The Section Depth shapes of s that an older FreeWorks made: they know nothing of the corners of its cutting line."""
    todo, out = list(s.BaseView.Source) if getattr(s.BaseView, "SWDepthTwinOf", "") else [], []
    while todo:
        o = todo.pop()
        if getattr(o, "Kind", "") in ("Partial", "Solids", "Reach"):
            todo += o.Base
        elif getattr(o, "Kind", "") == "Depth" and not o.Profile:
            out.append(o)
    return out


def _failed(s):
    """FreeCAD could not cut s along the wire it has: the cutting line of an older drawing is made right then too."""
    if s.ProjectionStrategy != "Offset" and old_depths(s):      # it opened empty
        return True
    base, wire = _parts(s)
    pts, shapes = corners(wire), _shapes(s)
    at = pts[0].dot(_up(base))
    if s.ProjectionStrategy != "Offset" and (abs(_depth(at, shapes) - at) > 1e-6 or not drawable(s)):
        return True
    if len(pts) < 3 or len(pts) < len(wire.Shape.Vertexes):
        return False
    box = App.BoundBox()
    for shape in shapes:
        box.add(shape.BoundBox)
    for end, corner in ((0, 1), (-1, -2)):
        reach = pts[:]
        if s.ProjectionStrategy == "Offset":            # goes on to the end of the part
            u = (pts[end] - pts[corner]).normalize()
            reach[end] = pts[corner] + u * max(0.0, max((box.getPoint(i) - pts[corner]).dot(u) for i in range(8)))
        if short(reach, _size(shapes), end, corner):
            return True
    return False


def drawable(s):
    """FreeCAD draws the aligned section s right. Two legs less than 90 degrees apart can be beyond it, however they are cut."""
    base, wire = _parts(s)
    pts = [App.Vector(q.Point) for q in wire.Shape.OrderedVertexes]
    return len(pts) < 3 or _onward(pts) and sector_fits(pts, _up(base), s.SectionNormal, _size(_shapes(s)))


def way_out(s):
    """What to do in place of the aligned section s, that FreeCAD can't draw."""
    base, wire = _parts(s)
    up, shapes = _up(base), _shapes(s)
    at = corners(wire)[0].dot(up)
    box = App.BoundBox()
    for shape in shapes:
        box.add(shape.BoundBox)
    if max(abs(x) for x in up) < 0.9999:
        return "cut it from a front, top or side view: an isometric or turned view can't be cut with two legs"
    if min(abs(box.getPoint(i).dot(up) - at) for i in range(8)) > 1 and abs(box.Center.dot(up)) > box.DiagonalLength:
        return "draw one straight section for each leg: the part lies too far from the origin of its file for a cut with two legs"
    return "draw it with a wider angle between its legs"


def signature(s):
    """What the ends depend on."""
    from . import drawviews as DV
    base, _wire = _parts(s)
    side = [] if s.ProjectionStrategy == "Offset" else [App.Vector(s.Direction).normalize()]    # Flip Direction: other corners
    side += ["old depth"] if side and old_depths(s) else []
    return drawcut.signature(DV.source_shapes(base), base.Direction, base.XDirection, DV.view_scale(base), DV.section_scope(s)[0],
                             *side)


def note(s):
    """The ends of the new section s are right for the part as it is now."""
    drawcut._keep(_parts(s)[1], drawcut.DRAWN_FOR, signature(s), "what it was drawn for")


def _on_sheet(view, p):
    """The sheet place of model point p in view (what drawviews.to_model turns back)."""
    from . import drawviews as DV
    _d, right, up = D.shown_frame(view)
    (x, y), k, out = D.view_position(view), DV.view_scale(view), p - DV.placed_centre(view)
    return x + k * out.dot(right), y + k * out.dot(up)


def fit(s):
    """Both ends of s's cutting line just outside its view; its corners stay. Returns its wire."""
    from . import drawviews as DV
    base, wire = _parts(s)
    if drawcut.DRAWN_FOR not in wire.PropertiesList and (s.Document.Name, s.Name) not in _SEEN and not _failed(s):
        _SEEN[(s.Document.Name, s.Name)] = True         # an older drawing stays as it was saved until its part changes
        return []
    model = corners(wire)
    sheet = [_on_sheet(base, q) for q in model]
    ends = drawplacing.to_ends(sheet, DV.view_box(base, fresh=True))
    for end, other in ((0, 1), (-1, -2)):
        was, new = (((q[0] - sheet[other][0]) ** 2 + (q[1] - sheet[other][1]) ** 2) ** .5 for q in (sheet[end], ends[end]))
        if was > 1e-6:
            model[end] = model[other] + (model[end] - model[other]) * (new / was)
    normal = None if s.ProjectionStrategy == "Offset" else long_normal(s.SectionNormal)
    new, old = guarded(model, _shapes(s), _up(base), normal), wire.Shape.OrderedVertexes
    if len(new.Vertexes) != len(old) or any((a.Point - b.Point).Length > 1e-6 for a, b in zip(new.OrderedVertexes, old)):
        wire.Shape = new
    if normal and s.SectionNormal.Length < 0.5 * LONG:          # made before
        s.SectionNormal = normal
    for o in old_depths(s):
        o.AxisU, o.Profile = _up(base), model
    note(s)
    if out_of_reach(s) and needs_twin(s):       # (drawcut.follow may not make the twin)
        App.Console.PrintWarning("FreeCAD: %s no longer shows the cut: the part has moved far from the origin of its file. "
                                 "Pick the view and click Update View.\n" % s.Label)
    return [wire]


def jobs(s):
    """drawcut's list for section s."""
    if _parts(s) is None:
        return []
    wire = _parts(s)[1]
    known = [wire] if drawcut.DRAWN_FOR in wire.PropertiesList else []
    return [("cutting line ends", known, signature(s), lambda: fit(s))]
