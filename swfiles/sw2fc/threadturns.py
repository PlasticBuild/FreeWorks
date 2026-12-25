"""Divide the faces of a body that wind round their axis more than once: the crest and root of a thread.

OpenCASCADE's cuts work on one turn of a cylinder or cone. A face that goes on for more than a full turn comes out of a cut
in pieces that overlap, so the cut removes the wrong material, or everything, or gives a faulty body (AX-003, AX 106 B,
ValveTransparentPart2). Here such a face becomes several faces of less than one turn each, which meet along straight lines
of the same cylinder or cone. No surface and no edge moves.

The body is rewritten through FreeCAD's text form of a shape. That is the only way from Python to let the new faces share
their corners and lines without computing any curve again.
"""
import math

import FreeCAD
import Part

TURN = 2 * math.pi
MOST = 0.9                  # turns in one piece
KINDS = ("Part::GeomCylinder", "Part::GeomCone")


class _Entry:
    """One entry of the shape list: its kind, its own lines, its flags and its children [(entry, sign)]."""
    __slots__ = ("kind", "own", "flags", "kids", "parts", "lines", "place")

    def __init__(self, kind, own, flags, kids):
        self.kind, self.own, self.flags, self.kids = kind, own, flags, kids
        self.parts = None        # the entries that take its place, in its own direction
        self.lines = {}          # id of a face entry: the 2-D curve of this edge on that face
        self.place = 0


def turns(face):
    """How many turns a cylinder or cone face covers; 0 for any other face."""
    if face.Surface.TypeId not in KINDS:
        return 0.0
    a, b = face.ParameterRange[:2]
    return (b - a) / TURN


def split(shape, log=None):
    """(`shape` with every face of more than one turn divided, how many faces each of its faces became). The same shape
    and None come back when there is no such face, or when one can't be divided without a fault."""
    try:
        if not any(turns(f) > 1.0001 for f in shape.Faces):
            return shape, None
        work = _Splitter(shape)
        new = work.run()
        if (new.isValid() and new.ShapeType == shape.ShapeType and len(new.Solids) == len(shape.Solids)
                and not any(turns(f) > 1.0001 for f in new.Faces) and _same(new, shape)):
            if log:
                log.info("%d thread faces divided at each turn" % (len(new.Faces) - len(shape.Faces)))
            return new, [len(face.parts or [face]) for face in work.faces]
    except Exception as exc:
        if log:
            log.info("thread faces stay in one piece: %s" % exc)
    return shape, None


def _same(new, old):
    a, b = new.BoundBox, old.BoundBox
    return (abs(new.Area - old.Area) <= 1e-3 * old.Area
            and max(abs(getattr(a, k) - getattr(b, k)) for k in ("XMin", "XMax", "YMin", "YMax", "ZMin", "ZMax")) < 0.01)


def _parse(text):
    """(the lines before the shapes, the entries in file order)."""
    lines = text.split("\n")
    at = next(i for i, line in enumerate(lines) if line.startswith("TShapes "))
    count, out, k = int(lines[at].split()[1]), [], at + 1
    while len(out) < count:
        while not lines[k].strip():
            k += 1
        kind, start = lines[k].strip(), k + 1
        k = start
        while not (len(lines[k].strip()) == 7 and set(lines[k].strip()) <= {"0", "1"} and not lines[k - 1].strip()):
            k += 1
        own, flags, words = lines[start:k], lines[k], []
        while "*" not in words:
            k += 1
            words += lines[k].split()
        k += 1
        words = words[:words.index("*")]
        if any(w != "0" for w in words[1::2]):
            raise ValueError("a part of the body has a placement of its own")
        out.append(_Entry(kind, own, flags, [(out[count - abs(int(r))], -1 if r[0] == "-" else 1) for r in words[::2]]))
    if lines[k:k + 3][1].split() != ["+1", "0"]:
        raise ValueError("the body has a placement of its own")
    return lines[:at], out


def _text(head, root):
    order, seen, todo = [], set(), [(root, False)]
    while todo:                                                    # children first
        entry, ready = todo.pop()
        if ready:
            entry.place = len(order)
            order.append(entry)
        elif id(entry) not in seen:
            seen.add(id(entry))
            todo.append((entry, True))
            todo += [(c, False) for c, _sign in entry.kids]
    out, n = head + ["TShapes %d" % len(order)], len(order)
    for entry in order:
        out += [entry.kind] + entry.own + [entry.flags]
        out.append(" ".join("%s%d 0" % ("+" if sign > 0 else "-", n - c.place) for c, sign in entry.kids) + " *")
    return "\n".join(out + ["", "+1 0 ", ""])


def _now(kids):
    """Children with every divided entry replaced by its parts, in the order they are walked."""
    out = []
    for entry, sign in kids:
        if entry.parts is None:
            out.append((entry, sign))
        else:
            out += _now([(part, sign) for part in (entry.parts if sign > 0 else entry.parts[::-1])])
    return out


def _ends(edge, sign=1):
    first, last = (next(c for c, s in edge.kids if s == want) for want in (1, -1))
    return (first, last) if sign > 0 else (last, first)


def _range(edge):
    words = next(line.split() for line in edge.own[1:] if line.split()[0] == "1")
    return float(words[-2]), float(words[-1])


def _tolerance(entry, new=None):
    words = entry.own[0].split()
    if new is not None:
        entry.own[0] = " ".join(["%.6g" % new] + words[1:])
    return float(words[0])


def _off(surface, curve, line, a, b):
    """The largest distance between an edge and its line on the surface."""
    worst = 0.0
    n = 201 + int(5.37 * getattr(curve, "NbKnots", 0))        # not the same places between every two knots
    for i in range(n + 1):
        t = a + (b - a) * i / n
        q = line.value(t)
        worst = max(worst, (surface.value(q.x, q.y) - curve.value(t)).Length)
    return worst


def _exact_line(surface, curve, line, a, b, close=5e-8, most=4000):
    """The edge's line on a cylinder or cone, through as many points as it takes."""
    at = {}

    def point(t):
        if t not in at:
            u, v = surface.parameter(curve.value(t))[:2]
            near = line.value(t).x
            at[t] = FreeCAD.Vector(u + round((near - u) / TURN) * TURN, v, 0)
        return at[t]
    ts = {a + (b - a) * i / 32 for i in range(33)}
    if hasattr(curve, "getKnots"):
        ts |= {k for k in curve.getKnots() if a < k < b}
    ts = sorted(ts)
    ts = [t for i, t in enumerate(ts) if i == 0 or t - ts[i - 1] > 1e-7 * (b - a)]
    while True:
        new = Part.BSplineCurve()
        new.interpolate(Points=[point(t) for t in ts], Parameters=ts, Tolerance=1e-15)
        more = []
        for t0, t1 in zip(ts, ts[1:]):
            for part in (.21, .5, .79):
                t = t0 + (t1 - t0) * part
                p, q = new.value(t), point(t)
                if (surface.value(p.x, p.y) - surface.value(q.x, q.y)).Length > close:
                    more.append(0.5 * (t0 + t1))
                    break
        if not more or len(ts) + len(more) > most:
            return new
        ts = sorted(ts + more)


class _Splitter:
    def __init__(self, shape):
        self.head, entries = _parse(shape.exportBrepToString())
        self.root, self.entries = entries[-1], entries
        self.new = {"Curve2ds ": [], "Curves ": []}
        self.jobs, self.uses, self.faces, seen = [], {}, [], set()

        def walk(entry, part):
            if entry.kind != "Fa":
                for (c, _sign), child in zip(entry.kids, part.childShapes(False, False)):
                    walk(c, child)
                return
            if id(entry) in seen:
                return
            seen.add(id(entry))
            self.faces.append(entry)
            if turns(part) > 1.0001:
                self.jobs.append((entry, part))
            for (wire, _sign), w in zip(entry.kids, part.childShapes(False, False)):
                for (edge, _s), e in zip(wire.kids, w.childShapes(False, False)):
                    self.uses.setdefault(id(edge), []).append((entry, part, e))
        walk(self.root, shape)

    def _count(self, name):
        return int(next(line for line in self.head if line.startswith(name)).split()[1]) + len(self.new[name])

    def run(self):
        for face, part in self.jobs:
            if len(face.kids) != 1:
                raise ValueError("a thread face with a hole")
            for (edge, _s), e in zip(face.kids[0][0].kids, part.childShapes(False, False)[0].childShapes(False, False)):
                if e.Degenerated:
                    raise ValueError("a thread face that ends in a point")
                edge.lines[id(face)] = part.curveOnSurface(e)[0]
                self._line_on_face(edge, e, face, part)
        for face, part in self.jobs:
            self._divide(face, part)
        for entry in self.entries:
            entry.kids = _now(entry.kids)
        for face, _part in self.jobs:
            for piece in face.parts:
                piece.kids[0][0].kids = _now(piece.kids[0][0].kids)
        for name, after in (("Curves ", "Polygon3D "), ("Curve2ds ", "Curves ")):
            count = self._count(name)
            here = next(i for i, line in enumerate(self.head) if line.startswith(after))
            self.head[here:here] = [line for curve in self.new[name] for line in curve]
            self.head[next(i for i, line in enumerate(self.head) if line.startswith(name))] = "%s%d" % (name, count)
        new = Part.Shape()
        new.importBrepFromString(_text(self.head, self.root))
        return new

    def _line_on_face(self, edge, e, face, part):
        """OpenCASCADE takes an edge's line on a face from some 20 points. On a face of many turns it is then up to 0.003 mm
        off the edge, more than the edge's tolerance says, and a short piece of such a face counts as faulty."""
        surface, (a, b) = part.Surface, _range(edge)
        off = _off(surface, e.Curve, edge.lines[id(face)], a, b)
        if off <= 1e-6:
            return
        new = _exact_line(surface, e.Curve, edge.lines[id(face)], a, b)
        poles, knots, much = new.getPoles(), new.getKnots(), new.getMultiplicities()
        words = next(line.split() for line in face.own if line.strip())
        here = [i for i, line in enumerate(edge.own) if i and line.split()[:1] == ["2"] and line.split()[2] == words[2]]
        if len(here) != 1 or _off(surface, e.Curve, new, a, b) > off:
            return
        self.new["Curve2ds "].append([
            "7 0 0  %d %d %d  %s " % (new.Degree, len(poles), len(knots),
                                      "  ".join("%.17g %.17g" % (p.x, p.y) for p in poles)),
            " " + " ".join("%.17g %d" % pair for pair in zip(knots, much))])
        old = edge.own[here[0]].split()
        edge.own[here[0]] = "2  " + " ".join([str(self._count("Curve2ds "))] + old[2:])
        edge.lines[id(face)] = new
        need = 1e-7
        for other, there, same in self.uses[id(edge)]:             # what the edge needs on both its faces
            line = edge.lines.get(id(other)) or there.curveOnSurface(same)[0]
            need = max(need, 1.2 * _off(there.Surface, same.Curve, line, a, b))
        _tolerance(edge, need)
        for corner in _ends(edge):
            if _tolerance(corner) < need:
                _tolerance(corner, need)

    def _divide(self, face, part):
        surface, wire, sign = part.Surface, *face.kids[0]
        a, b = part.ParameterRange[:2]
        n = int(math.ceil((b - a) / TURN / MOST))
        loops = [self._loop(_now(wire.kids))]
        for i in range(1, n):
            loops += self._cut(loops.pop(), face, surface, a + (b - a) * i / n)
        face.parts = [_Entry("Fa", face.own, face.flags, [(_Entry("Wi", wire.own, wire.flags, loop), sign)])
                      for loop in loops]

    @staticmethod
    def _loop(kids):
        """The edges of a closed wire in the order they follow each other."""
        left, out = list(kids), []
        while left:
            end = _ends(*out[-1])[1] if out else None
            i = next((i for i, kid in enumerate(left) if end is None or _ends(*kid)[0] is end), None)
            if i is None:
                raise ValueError("an open outline")
            out.append(left.pop(i))
        if _ends(*out[-1])[1] is not _ends(*out[0])[0]:
            raise ValueError("an open outline")
        return out

    def _cut(self, loop, face, surface, wanted):
        """[the part of the loop below angle `wanted`, the part above], closed with a new straight edge."""
        for nudge in (0, .013, -.017, .029, -.037):
            angle = wanted + nudge * TURN
            hits = [(k, self._crossing(edge, id(face), angle)) for k, (edge, _s) in enumerate(loop)]
            hits = [hit for hit in hits if hit[1] is not None]
            if len(hits) == 2 and hits[0][1] != "corner" != hits[1][1]:
                break
        else:
            raise ValueError("no place to divide a thread face")
        ends = []
        for k, t in hits:
            v = loop[k][0].lines[id(face)].value(t).y
            ends.append((v, surface.value(angle, v), self._split_edge(loop[k][0], t, surface.value(angle, v))))
        (v1, p1, c1), (v2, p2, c2) = sorted(ends, key=lambda end: end[0])
        along = (p2 - p1).normalize()
        self.new["Curves "].append(["1 %.17g %.17g %.17g %.17g %.17g %.17g " % (*p1, *along)])
        self.new["Curve2ds "].append(["1 %.17g %.17g 0 1 " % (angle, v1)])
        on = next(line.split() for line in face.own if line.strip())[2]
        line = _Entry("Ed", [" 1e-07 1 1 0", "1  %d 0 0 %.17g" % (self._count("Curves "), v2 - v1),
                             "2  %d %s 0 0 %.17g" % (self._count("Curve2ds "), on, v2 - v1), "0", ""],
                      loop[0][0].flags, [(c1, 1), (c2, -1)])
        (i, _t), (j, _t) = hits
        one, two = _now([loop[i]]), _now([loop[j]])
        parts = [one[1:] + loop[i + 1:j] + two[:1], two[1:] + loop[j + 1:] + loop[:i] + one[:1]]

        def middle(part):
            where = [edge.lines[id(face)].value(0.5 * sum(_range(edge))).x for edge, _s in part]
            return sum(where) / len(where)
        parts.sort(key=middle)
        for part in parts:
            part.append((line, 1 if _ends(*part[-1])[1] is c1 else -1))
        middle_line = Part.LineSegment(FreeCAD.Vector(angle, v1, 0), FreeCAD.Vector(angle, v2, 0))
        line.lines[id(face)] = middle_line
        return parts

    @staticmethod
    def _crossing(edge, face, angle):
        """Where the edge passes the angle: its parameter, None, or "corner" when it does so too near one of its ends."""
        line, (a, b) = edge.lines[face], _range(edge)
        n = 4 * max(4, int(abs(line.value(b).x - line.value(a).x) / TURN * 8) + 1)
        ts = [a + (b - a) * i / n for i in range(n + 1)]
        side = [line.value(t).x < angle for t in ts]
        hits = [i for i in range(n) if side[i] != side[i + 1]]
        if not hits:
            return None
        if len(hits) > 1:
            return "corner"
        low, high = ts[hits[0]], ts[hits[0] + 1]
        for _ in range(80):
            t = 0.5 * (low + high)
            if (line.value(t).x < angle) == side[hits[0]]:
                low = t
            else:
                high = t
        return "corner" if min(low - a, b - low) < 1e-4 * (b - a) / n else low

    @staticmethod
    def _split_edge(edge, t, point):
        """Divide an edge at parameter t: two entries on the same curves. Returns the new corner between them."""
        def between(first, last):
            own = [edge.own[0]]
            for line in edge.own[1:]:
                words = line.split()
                if words and words[0] in ("1", "2", "3"):          # in space, on a face, on both sides of a seam
                    line = words[0] + "  " + " ".join(words[1:-2] + [first or words[-2], last or words[-1]])
                elif words and words[0] not in ("0", "4"):         # 4: how smoothly two faces meet
                    raise ValueError("an edge with a mesh")
                own.append(line)
            return own
        first, last = _ends(edge)
        mark = "%.17g" % t
        corner = _Entry("Ve", ["%.6g" % (1.05 * _tolerance(edge) + 1e-7), "%.17g %.17g %.17g" % tuple(point), "0 0", ""],
                        first.flags, [])
        edge.parts = [_Entry("Ed", between(None, mark), edge.flags, [(first, 1), (corner, -1)]),
                      _Entry("Ed", between(mark, None), edge.flags, [(corner, 1), (last, -1)])]
        for part in edge.parts:
            part.lines = edge.lines
        return corner
