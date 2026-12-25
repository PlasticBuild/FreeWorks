# SPDX-License-Identifier: LGPL-2.1-or-later
"""The lines SOLIDWORKS keeps of each view, for a drawing that is opened without its part or assembly files.

Contents/VBLists holds one uiViewBucket_c for each view: the lines as they were last drawn, in the coordinates of the model
(metres), hidden parts already cut away, in lists by what they are. A view whose model is not there shows them: they become a hidden
object of the drawing ("Stored lines of ..."), which the view draws like a model, so its place, its dimensions and
its center marks go the usual way. Nothing here is written back to a .slddrw.

A bucket: 3 doubles (the model's Z axis in the view), u32 2 (0: with hidden lines), u32 0, double (1 : scale), u32 50 or 25, sixteen
lists of lines, the components (number, name), 20 bytes, a section's hatching once more, u32 0, the faces it cuts (28 bytes each),
60 bytes, 94 in a detail view. A line: u32 id, u32 component, u32 flags (0 in files since about 2023), u32 number of points, the
points, 1 and its own line format or 0, then the curve it lies on (1 a circle, 2 an ellipse, 0 neither), and bytes not needed here.
"""
import math
import struct

STREAM = "Contents/VBLists"
CLASS = b"uiViewBucket_c"
LISTS = 14                                                              # (and two more, always empty)
OUTLINE, OUTLINE_HIDDEN, EDGE, EDGE_HIDDEN, HATCH = 1, 2, 3, 4, 5      # outline: where a round face turns away
CROP, TANGENT, TANGENT_HIDDEN = 6, 7, 8                                 # crop: the outline of a detail view or a cropped view
SHOWN, HIDDEN = (EDGE, OUTLINE, TANGENT), (EDGE_HIDDEN, OUTLINE_HIDDEN, TANGENT_HIDDEN)
CIRCLE, ELLIPSE = (1, 12), (2, 17)                                      # (kind, how many numbers it has)
PROP = "SWStoredLines"
NEAR = 1e-3                                                             # mm


class Unread(ValueError):
    """The stream is not built as described above."""


class _Reader:
    def __init__(self, data):
        self.d, self.p = data, 0

    def take(self, n):
        out = self.d[self.p:self.p + n]
        if len(out) != n:
            raise Unread("ends at %d" % self.p)
        self.p += n
        return out

    def u16(self):
        return struct.unpack("<H", self.take(2))[0]

    def u32(self):
        return struct.unpack("<I", self.take(4))[0]

    def doubles(self, n):
        out = struct.unpack("<%dd" % n, self.take(8 * n))
        if not all(map(math.isfinite, out)):
            raise Unread("no number at %d" % self.p)
        return out

    def text(self):
        if self.take(3) != b"\xff\xfe\xff":
            raise Unread("no text at %d" % self.p)
        n = self.take(1)[0]
        return self.take(2 * (self.u16() if n == 0xFF else n)).decode("utf-16-le", "replace")


def _line(r):
    r.u32()                                                             # its number in the model
    part, flags, n = r.u32(), r.u32(), r.u32()
    if not 1 <= n <= 200000:
        raise Unread("%d points at %d" % (n, r.p))
    v = r.doubles(3 * n)
    out = {"part": part, "points": [v[i:i + 3] for i in range(0, 3 * n, 3)], "curve": None}
    if r.take(1) != b"\0":                                              # it has its own line format
        r.text()
        r.take(14)
    kind = r.u32()
    if kind:
        if (kind, r.u32()) not in (CIRCLE, ELLIPSE):
            raise Unread("curve %d at %d" % (kind, r.p))
        out["curve"] = (kind, r.doubles(dict((CIRCLE, ELLIPSE))[kind]))
    if flags:
        r.take(20)
        flat = flags & 0x20
    else:
        r.take(44)
        flat = r.u32()
    r.take((83 if flat else 0) + (0 if flags else 4) + 32)              # (flat: its ends once more, in the view's plane)
    return out


def _lists(r):
    b = {"z": r.doubles(3), "hidden": r.u32() == 0}
    r.u32()
    b["ratio"] = r.doubles(1)[0]
    r.u32()
    b["lists"] = []
    for _ in range(LISTS):
        n = r.u32()
        if n > 200000:
            raise Unread("%d lines at %d" % (n, r.p))
        b["lists"].append([_line(r) for _ in range(n)])
    _extra(r)
    r.take(6)
    b["parts"], b["flat"] = {}, bool(b["lists"][CROP])
    return b


def _extra(r):
    """Three records of 60 bytes that the whole of a broken view has, not needed here."""
    n = r.u16()
    if n not in (0, 6):
        raise Unread("%d at %d" % (n, r.p))
    r.take(30 * n)


def _bucket(r):
    b = _lists(r)
    for _ in range(r.u16()):
        i = r.u32()
        b["parts"][i] = r.text()
    r.take(20)
    n = r.u32()                                                         # a section's hatching once more
    if n > 200000:
        raise Unread("%d lines at %d" % (n, r.p))
    for _ in range(n):
        _line(r)
    r.take(4)
    r.take(28 * r.u32())                                                # the faces it cuts
    r.take(4)
    _extra(r)
    r.take(4)
    r.take(34 * _few(r))                                                # one in a detail view
    r.take(32)
    pieces = [_tagged(r) for _ in range(_few(r))]
    r.take(2)
    for _ in range(_few(r)):
        _inner(r)
    r.take(4)
    if pieces:                                                          # a broken view: its pieces, and the whole
        *pieces, whole = pieces
        if not whole or not all(pieces) or any(b["lists"]):
            raise Unread("a broken view at %d" % r.p)
        b.update(z=whole["z"], hidden=whole["hidden"], ratio=whole["ratio"], flat=True,
                 lists=[[e for p in pieces for e in p["lists"][k]] for k in range(LISTS)])
    return b


def _inner(r):
    """All lines of the parent view of a detail view: the start of a bucket, its faces."""
    b = _lists(r)
    r.take(30)
    r.take(28 * r.u32())
    r.take(6)
    return b


def _few(r):
    n = r.u32()
    if n > 100:
        raise Unread("%d parts at %d" % (n, r.p))
    return n


def _tagged(r):
    """A bucket with its class before it, or None."""
    tag = r.u16()
    if tag == 1 and not r.u16():                                        # (a u32 1 before the views without one, seen once)
        tag = r.u16()
    if tag == 0:
        return None
    if tag == 0xFFFF:
        r.u16()
        if r.take(r.u16()) != CLASS:
            raise Unread("another object at %d" % r.p)
    elif tag != 0x8001:                                                 # the first class of the stream once more
        raise Unread("another object at %d" % r.p)
    return _bucket(r)


def read(data):
    """The views' buckets of a VBLists stream (None for a view without one), in the order the views were made."""
    r = _Reader(data)
    out, n = [], r.u32()
    if n > 10000:
        raise Unread("%d views" % n)
    for _ in range(n):
        out.append(_tagged(r))
    return out


def _fits(v, b, named=False):
    """The bucket was drawn with this view's direction and scale. named: it names the view, so only the direction has to fit:
    Rotate View changes the view's axes only, not the bucket's, and the lines are the model's at any scale."""
    if not v.get("direction") or not v.get("x_direction") or not v.get("scale") or not b["ratio"]:
        return False
    x, y = _axes(v)
    z = (x[2], y[2], v["direction"][2])
    size = abs(v["scale"] * b["ratio"] - 1) < 1e-6
    if b["lists"][CROP]:                                                # (its direction is that of the plane its lines are in)
        return size
    return abs(z[2] - b["z"][2]) < 2e-3 and (named or size and all(abs(p - q) < 2e-3 for p, q in zip(z, b["z"])))


def _number(v):
    """The number of "Drawing View12", or 0."""
    digits = (v.get("internal_name") or "").rsplit("Drawing View", 1)[-1]
    return int(digits) if digits.isdigit() else 0


def names_of(b):
    """The view a bucket names, in a list: the one component of a part's view is called "<part>-<n>@<view>"."""
    return [n.rsplit("@", 1)[-1] for n in b["parts"].values() if len(b["parts"]) == 1 and "/" not in n]


def of_views(views, buckets):
    """{view name: bucket}. The one component of a part's view is called "<part>-<n>@<view>". In a section and in a view of an
    assembly no name says which view it is: there the direction and the scale must fit one view only, or the views
    that fit must be as many as the buckets, and then they are in the order of both."""
    out, left = {}, [b for b in buckets if b and any(b["lists"][k] for k in SHOWN)]
    for v in views:
        mine = [b for b in left if v.get("detail") and _is_detail(v, b)]
        if len(mine) == 1:
            out[v["name"]] = mine[0]
    left = [b for b in left if not any(b is o for o in out.values())]
    owner = [(n, b) for b in left for n in names_of(b)]
    named = dict(owner)
    for v in views:
        b = named.get(v["name"]) or named.get(v.get("internal_name"))
        read = not (v.get("internal_name") or "*").startswith("*")      # else its direction is a guess by its orientation
        if b is not None and _fits(v, b, read) and not any(b is o for o in out.values()):
            out[v["name"]] = b
    names = {n for v in views for n in (v["name"], v.get("internal_name"))}
    others = [b for n, b in owner if n in names]                        # they name their view: they are no other view's
    left = [b for b in left if not any(b is o for o in [*out.values(), *others])]
    rest = [v for v in views if v["name"] not in out and v.get("kind") not in ("detail", "alternate")]

    def alike(v, b, sure):
        cut = "-SectionAssembly-" in "".join(b["parts"].values())
        stem = (v.get("model_file") or "").rsplit(".", 1)[0].casefold()
        return _fits(v, b) and (cut == (v.get("kind") == "section") or cut and not sure) and all(
            stem in n.casefold() for n in b["parts"].values())
    # a view with a broken-out section shows a cut assembly as well: then the view and the cut lines that are left
    for sure in (True, False):
        for v, b in [(v, b) for v in rest for b in left if alike(v, b, sure)]:
            if sum(alike(v, o, sure) for o in left) == 1 and sum(alike(w, b, sure) for w in rest) == 1:
                out[v["name"]] = b
        rest = [v for v in rest if v["name"] not in out]
        left = [b for b in left if not any(b is o for o in out.values())]
    # views that look the same: the buckets are in the order the views were made in, and so are their numbers
    order = {id(b): i for i, b in enumerate(buckets)}
    for v in sorted(rest, key=_number):
        done = [(_number(w), order[id(out[w["name"]])]) for w in views if w["name"] in out]
        fit = [b for b in left if alike(v, b, True) and all((n < _number(v)) == (i < order[id(b)]) for n, i in done)]
        overlaid = sum(w.get("kind") == "alternate" and w.get("parent") == v["name"] for w in views)
        if _number(v) and len(fit) == 1 + overlaid:                     # (its Alternate Positions come right after it)
            out[v["name"]] = fit[0]
            left = [b for b in left if not any(b is o for o in fit)]
    named = {v["name"]: v for v in views}
    return {name: _in_model(named[name], named.get(named[name].get("parent")), b) if b["flat"] else b
            for name, b in out.items()}


def _is_detail(v, b):
    """The bucket is this detail view's own: its scale and direction, and its outline is on the view's circle."""
    if not b["lists"][CROP] or not _fits(v, b):
        return False
    k, (x, y), radius = v["scale"], v["detail"]["anchor"], v["detail"]["radius"] * v["scale"]
    far = [math.hypot(p[0] - k * x, p[1] - k * y) for e in b["lists"][CROP] for p in e["points"]]
    return max(far) < 1.001 * radius + 1e-6 and max(far) > 0.99 * radius


def _in_model(v, parent, b):
    """The bucket of a broken, a cropped or a detail view with its lines in the model, in the plane through its origin. The file
    has them as they stand on the sheet, in the view's plane, from the middle of the whole view (a detail: of its parent)."""
    whole = parent if v.get("kind") == "detail" else v
    turn, k = tuple(zip(*_axes(v), v["direction"])), 1 / v["scale"]
    x, y = _middle(whole) if whole else (0.0, 0.0)

    def points(numbers):
        return [_flat(turn, (x + k * numbers[i], y + k * numbers[i + 1], 0.0)) for i in range(0, len(numbers), 3)]

    def ways(numbers):
        return [_flat(turn, numbers[i:i + 3]) for i in range(0, len(numbers), 3)]

    def line(e):
        curve = e["curve"]
        if curve:
            kind, n = curve
            n = [*points(n[:9]), *ways(n[9:12])] if kind == CIRCLE[0] else \
                [*points(n[:3]), *ways(n[3:9]), (k * n[9], k * n[10]), *points(n[11:])]
            curve = kind, tuple(c for part in n for c in part)
        return {**e, "points": [q for p in e["points"] for q in points(p)], "curve": curve}
    return {**b, "lists": [[line(e) for e in lines] for lines in b["lists"]]}


def _middle(v):
    """The middle of a view's model box, along the view's axes (metres), as far as its frame tells it."""
    if not v.get("frame"):
        return 0.0, 0.0
    origin, scale = v["frame"][0], v["frame"][3]
    return tuple((v["position"][n] - origin[n]) / scale for n in (0, 1))


# ---------------------------------------------------------------- FreeCAD
def _edge(line, look):
    """The line as an edge in mm, or None (no length). look: the view's direction. FreeCAD draws nothing of a curve seen
    exactly from its side: that is the straight line it looks like."""
    import FreeCAD as App
    import Part
    pts = [App.Vector(*p) * 1000 for p in line["points"]]
    if line["curve"]:
        v = [App.Vector(*line["curve"][1][i:i + 3]) for i in range(0, 12, 3)]
        axis = v[3] if line["curve"][0] == CIRCLE[0] else v[1].cross(v[2])
        if abs(axis.dot(look)) < 1e-3:
            return _from_the_side(line, pts, look.cross(axis).normalize())
    pts = [p for i, p in enumerate(pts) if not i or (p - pts[i - 1]).Length > 1e-7]
    if len(pts) < 2:
        return None
    if line["curve"]:
        kind, v = line["curve"]
        at = [App.Vector(*v[i:i + 3]) for i in range(0, 9, 3)]
        if kind == CIRCLE[0]:                                           # middle, start, end, axis
            c, a, b, axis = at[0] * 1000, at[1] * 1000, at[2] * 1000, App.Vector(*v[9:12])
            if (a - b).Length < 1e-7:
                return Part.Circle(c, axis, (a - c).Length).toShape()
            turn = math.atan2((a - c).cross(b - c).dot(axis), (a - c).dot(b - c)) % (2 * math.pi)
            return Part.Arc(a, c + App.Rotation(axis, math.degrees(turn / 2)).multVec(a - c), b).toShape()
        c, x, y = at[0] * 1000, at[1], at[2]                            # middle, the two axes, their lengths, start, end
        r1, r2 = v[9] * 1000, v[10] * 1000
        a, b = (App.Vector(*v[i:i + 3]) * 1000 - c for i in (11, 14))
        if r1 < r2:
            x, y, r1, r2, turned = y, x * -1, r2, r1, True
        curve = Part.Ellipse(c + x * r1, c + y * r2, c)
        if (a - b).Length < 1e-7:
            return curve.toShape()
        p, q = (math.atan2(e.dot(y) / r2, e.dot(x) / r1) for e in (a, b))
        return Part.ArcOfEllipse(curve, p, q if q > p else q + 2 * math.pi).toShape()
    chord = pts[-1] - pts[0]
    if chord.Length > 1e-7 and all((p - pts[0]).cross(chord).Length < 1e-6 * chord.Length for p in pts[1:-1]):
        return Part.makeLine(pts[0], pts[-1])
    bends = [(q - p).getAngle(r - q) for p, q, r in zip(pts, pts[1:], pts[2:])]
    curve = Part.BSplineCurve()
    if max(bends, default=0) < 0.4:                                     # points on a smooth curve
        curve.interpolate(pts)
    else:
        curve.buildFromPoles(pts, False, 1)
    return curve.toShape()


def _from_the_side(line, pts, along):
    """The straight line that a circle, an ellipse or an arc of one is when its plane is seen as a line (along)."""
    import FreeCAD as App
    import Part
    kind, v = line["curve"]
    middle = App.Vector(*v[:3]) * 1000
    if kind == CIRCLE[0]:
        reach = (App.Vector(*v[3:6]) * 1000 - middle).Length
    else:
        reach = 1000 * math.hypot(v[9] * App.Vector(*v[3:6]).dot(along), v[10] * App.Vector(*v[6:9]).dot(along))
    at = [(p - middle).dot(along) for p in pts]
    ends = []
    for sign in (-1, 1):
        k = max(range(len(at)), key=lambda i: sign * at[i])
        # between the ends of the arc its outermost point is the curve's own, not the nearest of the points on it
        ends.append(sign * reach if 0 < k < len(at) - 1 or (pts[0] - pts[-1]).Length < 1e-7 else at[k])
    if ends[1] - ends[0] < 1e-6:
        return None
    return Part.makeLine(middle + along * ends[0], middle + along * ends[1])


def _axes(v):
    d, x = v["direction"], v["x_direction"]
    return x, (d[1] * x[2] - d[2] * x[1], d[2] * x[0] - d[0] * x[2], d[0] * x[1] - d[1] * x[0])


def _flat(axes, p):
    return tuple(sum(a * b for a, b in zip(axis, p)) for axis in axes)


def part_shown(v, parent, bucket):
    """What a detail view shows of its parent's lines: (the parent's axes, middle in them, radius), in metres."""
    axes = _axes(parent)
    if parent.get("frame"):
        x, y = _middle(parent)
    else:                                                               # a view stands on the middle of what it draws
        xs, ys = zip(*(_flat(axes, p) for k in SHOWN for e in bucket["lists"][k] for p in e["points"]))
        x, y = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
    return axes, (x + v["detail"]["anchor"][0], y + v["detail"]["anchor"][1]), v["detail"]["radius"]


def _inside(line, axes, middle, radius):
    """The pieces of a line inside a detail view's circle, as lines."""
    pts, out, run = line["points"], [], []
    flat = [tuple(a - m for a, m in zip(_flat(axes, p), middle)) for p in pts]
    if all(math.hypot(*p) <= radius for p in flat):
        return [line]
    for p, q, (a, b), (c, d) in zip(pts, pts[1:], flat, flat[1:]):
        dx, dy = c - a, d - b
        k, h = dx * dx + dy * dy, a * dx + b * dy
        root = h * h - k * (a * a + b * b - radius * radius)
        if k < 1e-24:
            t0, t1 = (0.0, 1.0) if math.hypot(a, b) <= radius else (1.0, 0.0)
        elif root <= 0:
            t0, t1 = 1.0, 0.0
        else:
            t0, t1 = max(0.0, (-h - math.sqrt(root)) / k), min(1.0, (-h + math.sqrt(root)) / k)
        if t0 >= t1 or t0 > 0:                                          # it was outside before this
            out.append(run)
            run = []
        if t0 < t1:
            s, e = (tuple(i + t * (j - i) for i, j in zip(p, q)) for t in (t0, t1))
            run = (run or [s]) + [e]
    out.append(run)
    return [{**line, "points": r, "curve": None} for r in out if len(r) > 1]


def lines_of(v, bucket):
    """[(line, hidden, hatch)] this view shows of its bucket."""
    hidden, off = v.get("style") in ("hlv", "wireframe"), (TANGENT, TANGENT_HIDDEN) if v.get("tangent") == "hidden" else ()
    out = [(e, False, False) for k in SHOWN if k not in off for e in bucket["lists"][k]]
    out += [(e, True, False) for k in HIDDEN if k not in off for e in bucket["lists"][k]] if hidden else []
    return out + [(e, False, True) for k in (HATCH, CROP) for e in bucket["lists"][k]]


def add(doc, v, bucket, detail=None):
    """The hidden object with the lines of a view, or None. detail: its part_shown."""
    import FreeCAD as App
    import Part
    look = App.Vector(*v["direction"]).normalize()
    edges, kinds = [], []
    for line, hidden, hatch in lines_of(v, bucket):
        for piece in _inside(line, *detail) if detail else (line,):
            try:
                edge = _edge(piece, look)
            except Exception:                                           # this one line is left out
                continue
            if edge is not None and edge.Length > 1e-6:
                edges.append(edge)
                kinds.append("H" if hidden else "h" if hatch else "e")
    if not edges:
        return None
    if detail:                                                          # with its circle, and so on its middle
        (x, y), (a, b), radius = detail
        x, y = App.Vector(*x), App.Vector(*y)
        near = sum((e.BoundBox.Center for e in edges), App.Vector()) * (1 / len(edges))
        axis = x.cross(y)
        edges.append(Part.Circle((x * a + y * b) * 1000 + axis * near.dot(axis), axis, radius * 1000).toShape())
        kinds.append("h")
    obj = doc.addObject("Part::Feature", "StoredLines")
    obj.Label = "Stored lines of %s" % v["name"]
    obj.addProperty("App::PropertyString", PROP, "FreeCAD", "What each line is: e an edge, H hidden, h hatching")
    obj.setPropertyStatus(PROP, "Hidden")
    setattr(obj, PROP, "".join(kinds))
    obj.Shape = Part.makeCompound(edges)
    obj.Visibility = False
    return obj


def _flat_middle(edge):
    a, b = edge.ParameterRange
    return edge.valueAt((a + b) / 2)


def style(view):
    """Hidden lines dashed and hatching thin, once the view has its lines (the formats of the Line Format toolbar)."""
    import FreeCAD as App
    sources = [o for o in view.Source if getattr(o, PROP, "").strip("e")]
    if not sources:
        return
    look = App.Vector(view.Direction).normalize()
    x = App.Vector(view.XDirection).normalize()
    y = look.cross(x)
    from .fcbridge import _drawn_middle
    c = _drawn_middle(view)
    wanted = {}
    for obj in sources:
        for edge, kind in zip(obj.Shape.Edges, getattr(obj, PROP)):
            if kind != "e":
                p = _flat_middle(edge) - c
                wanted.setdefault((round(p.dot(x), 2), round(p.dot(y), 2)), []).append((p.dot(x), p.dot(y), kind))
    vo = view.ViewObject
    thin = float(getattr(vo, "HiddenWidth", 0) or 0.18)
    table = {}
    for i in range(100000):
        try:
            edge = view.getEdgeByIndex(i)
        except Exception:
            break
        if edge is None:
            break
        m = _flat_middle(edge)
        for dx in (-0.01, 0, 0.01):
            for dy in (-0.01, 0, 0.01):
                for px, py, kind in wanted.get((round(m.x + dx, 2), round(m.y + dy, 2)), ()):
                    if abs(px - m.x) < NEAR * 5 and abs(py - m.y) < NEAR * 5:
                        table[i] = (2 if kind == "H" else 1, thin, (0.0, 0.0, 0.0))
    if not table:
        return
    if getattr(App, "GuiUp", False):
        from swstyle import drawlineformat                              # (kept on the view, so its buttons can change them)
        drawlineformat._store(view, table)
        drawlineformat.apply_view(view)
    else:
        for i, (pen, width, colour) in table.items():
            view.formatGeometricEdge(i, pen, width, (*colour, 1.0), True)
