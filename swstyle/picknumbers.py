# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which "Edge2 of surface X" is which (0.5.5, reliable edits).

A shape whose elements have no history yet (a knitted or imported surface, the result of some features written in
Python) is numbered by FreeCAD, and everything made from it says "Edge2 of X". Made again, X can number the same edges
in another order: a file from an earlier version, a surface with one more line in its sketch. The number then names
another edge, and a pick that goes by it moves there without a word.

This module keeps the shapes such names come from and compares them when they are made again. label() gives an element
the number it had first. One that can't be told gets a number of its own, and trust() says so: the pick is then
looked for as if it had no history, or is reported missing when its number says one element and its place another.

A model's shapes are not all made again at once. Each is read with the numbers from when it was made (its turn).

A cut in a part with several bodies is told another way: cutnames says which wall of the cutting shape a face is.
"""

import bisect
import re

import FreeCAD as App

_FW_SEEN = set()
_shapes = {}        # (document, id) -> [_Version], the last one is how the object is now
_turn = {}          # document -> how often one of its numbered shapes was made again
_made = {}          # (document, hash of a shape) -> (the turn it was made in, the shape)
_KEEP = 60          # shapes of undone steps that are remembered
_BACK = 6           # versions of one shape that are kept to know it by when it is made as before again
_PLAIN = re.compile(r"(Face|Edge|Vertex)([0-9]+);(?:[^()|]*?;)??:H-?([0-9a-f]*)")
KINDS = ("Face", "Edge", "Vertex")


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _numbered(obj):
    """obj can hold a shape without history. FreeCAD's own features and primitives number theirs the same every time."""
    kind = obj.TypeId
    if kind.endswith("Python"):
        return not kind.startswith("App::")
    return not kind.startswith(("Sketcher::", "App::", "PartDesign::", "TechDraw::", "Spreadsheet::")) and \
        not obj.isDerivedFrom("Part::Primitive")


_BARE = re.compile(r"(Face|Edge|Vertex)([0-9]+)(?:;:M[0-9]*(?:#[0-9a-f:]+|\((?:[^()]|\([^()]*\))*\))?(?:;[A-Z]{2,4})?)*;:H(?![-0-9a-f])")


def _cuts():
    from . import cutnames
    return cutnames


def _head(shape, name):
    """name with the table's text for what it starts with."""
    for _i in range(60):
        m = re.match(r"#([0-9a-f]+)(?::([0-9a-f]+))?", name)
        if not m or shape.Hasher is None:
            break
        from . import picktrail
        name = picktrail._indexed(shape.Hasher.getID(int(m.group(1), 16)).Data, m.group(2)) + name[m.end():]
    return name


def _number(shape, kind, i):
    """The number an element without history goes by, None when it has a history. "Edge11;:M;FUS;:H:7,E" is the 11th edge
    of a shape made inside the feature (Thicken's wall before it joined the body): no history either, and seldom its
    own number."""
    sub = "%s%d" % (kind, i)
    name = shape.getElementMappedName(sub)
    if isinstance(name, (tuple, list)):
        name = name[0] if name else ""
    if not name or name == sub:
        return i
    m = _BARE.match(_head(shape, name))
    return int(m.group(2)) if m and m.group(1) == kind else None


class _Version(object):
    """One shape an object had, from one turn on. labels: {kind: {number: what it is called}}, an element that is not
    in it keeps its number; None: not looked at yet."""

    cut = False             # cutnames.Version

    def __init__(self, turn, shape, saved, drawn=None):
        """drawn: the sketch lines and the loose shapes it is made from (_drawn)."""
        self.turn, self.shape, self.saved = turn, shape, saved
        self.drawn, self.loose = drawn or ({}, {})
        self.labels = None
        self.unsure = set()     # what the elements were called that can't be found again
        self.doubt = set()      # those whose number says one element now and their place another
        self._has = None
        self._numbers = {}
        self._looks = None
        self._lines = None
        self._bare = None

    def plain(self):
        if self._has is None:
            sh = self.shape
            self._has = any(_number(sh, kind, i) is not None for kind in KINDS for i in range(1, sh.countElement(kind) + 1))
        return self._has

    def numbers(self, kind):
        """{element: the number its name has} where that is another one than its own."""
        got = self._numbers.get(kind)
        if got is None:
            sh = self.shape
            got = ((i, _number(sh, kind, i)) for i in range(1, sh.countElement(kind) + 1))
            got = self._numbers[kind] = {i: n for i, n in got if n not in (None, i)}
        return got

    def named(self, kind, n):
        """The elements that go by the number n."""
        other = self.numbers(kind)
        return [i for i, x in other.items() if x == n] + ([n] if n not in other else [])

    def looks(self):
        """{kind: [(size, points, type)]} of its elements, as they are without the object's own placement."""
        if self._looks is None:
            sh = _at_origin(self.shape)
            self._looks = {kind: _looks_of(sh, kind) for kind in KINDS}
        return self._looks

    def lines(self):
        """{edge: (sketch, line, height above the sketch)} of the edges that run as a line of one of its sketches does."""
        if self._lines is None:
            self._lines = _lines_of(self.shape, self.looks()["Edge"], self.drawn)
        return self._lines

    def call(self, kind, i):
        return (self.labels or {}).get(kind, {}).get(i) or self.first(kind, i)

    def first(self, kind, i):
        return "%s%d" % (kind, self.numbers(kind).get(i, i))


# ----------------------------------------------------------------------------- one shape against the same one before
def _at_origin(shape):
    import Part
    out = Part.Shape(shape)
    out.Placement = App.Placement()     # the object was moved: its elements were not
    return out


def _looks_of(shape, kind):
    """[(size, points, type)] of the elements of one kind."""
    out = []
    if kind == "Vertex":
        return [(0.0, (v.Point,), "") for v in shape.Vertexes]
    for e in shape.Edges if kind == "Edge" else shape.Faces:
        try:
            if kind == "Edge":
                ends = sorted((tuple(v.Point) for v in e.Vertexes)) if len(e.Vertexes) == 2 else []
                out.append((e.Length, (e.CenterOfMass,) + tuple(App.Vector(*p) for p in ends), type(e.Curve).__name__))
            else:
                out.append((e.Area, (e.CenterOfMass,), type(e.Surface).__name__))
        except Exception:
            out.append((0.0, (App.Vector(),), "none"))
    return out


def _along(look):
    """Where an element is along a slanting line: hardly two of a part have the same (many have the same size)."""
    p = look[1][0]
    return p.x + .618 * p.y + .377 * p.z


def _same(a, b, near):
    if a[2] != b[2] or len(a[1]) != len(b[1]) or abs(a[0] - b[0]) > near * 10:
        return False
    # the two ends either way round: sorted by x, a vertical edge's can swap by the last digit
    return any(all((p - q).Length <= near for p, q in zip(a[1], b[1][:1] + ends)) for ends in (b[1][1:], b[1][:0:-1]))


def _loose(obj, edges):
    """obj is made from nothing else (imported, or by a script): nothing says which of its holes was which. edges: which
    objects have some, as far as it was asked already. An assembly makes its shape anew each time it is asked for."""
    def has(o):
        key = (o.Document.Name, o.ID)
        if key not in edges:
            edges[key] = bool(getattr(getattr(o, "Shape", None), "Edges", None))
        return edges[key]
    return _numbered(obj) and hasattr(obj, "Shape") and not any(has(o) for o in obj.OutList) and len(obj.Shape.Faces) > 0


def _drawn(obj, lines):
    """What obj is made from: {sketch: (its placement, {line: how it runs})}, by the number a line keeps for life, and
    {name: shape} of the loose ones. lines: what was read of the document's sketches already, and which objects are
    loose: each of a drawing's hidden parts is made from the whole assembly."""
    out, loose, (known, edges) = {}, {}, lines.setdefault(None, ({}, {}))
    try:
        for o in [obj] + obj.OutListRecursive:
            if o.isDerivedFrom("Sketcher::SketchObject"):
                if o.Name not in lines:
                    lines[o.Name] = App.Placement(o.Placement), \
                        {g.Id: g.Geometry for g in o.GeometryFacadeList if not g.Construction}
                out[o.Name] = lines[o.Name]
            else:
                key = (o.Document.Name, o.ID)
                if key not in known:
                    known[key] = _loose(o, edges)
                if known[key]:
                    loose[o.Name] = o.Shape
    except Exception as err:
        _fw_log("picknumbers.py:drawn", err)
    return out, loose


def _lines_of(shape, looks, drawn):
    """_Version.lines(). An edge that runs as two lines do is left out."""
    import Part
    out, two = {}, set()
    size = max(shape.BoundBox.DiagonalLength, 1.0)
    near = size * 1e-5
    for name, (at, row) in drawn.items():
        flat, known = at.inverse().multiply(shape.Placement), []
        for ident, geo in row.items():
            try:
                known += [(ident, look) for look in _looks_of(Part.Compound([geo.toShape()]), "Edge")]
            except Exception as err:
                _fw_log("picknumbers.py:line", err)
        known = sorted(((_along(look), ident, look) for ident, look in known), key=lambda x: x[0])
        places = [x[0] for x in known]
        for i, (length, points, kind) in enumerate(looks, 1):
            points = [flat.multVec(p) for p in points]
            up = points[0].z
            if any(abs(p.z - up) > near for p in points):
                continue
            flats = tuple(App.Vector(p.x, p.y, 0) for p in points)
            look = (length, flats[:1] + tuple(sorted(flats[1:], key=tuple)), kind)
            lo, hi = bisect.bisect_left(places, _along(look) - near * 2), bisect.bisect_right(places, _along(look) + near * 2)
            for _p, ident, line in known[lo:hi]:
                if _same(look, line, near):
                    if i in out:
                        two.add(i)
                    out[i] = (name, ident, up)
    return {i: row for i, row in out.items() if i not in two}


def _jumped(old, new):
    """Of a loose shape's outlines and hole rims some are where they were and some are nowhere near: a hole may be gone
    and another one be there."""
    if old.isPartner(new):
        return False
    was, now = ([w.BoundBox for w in _at_origin(shape).Wires] for shape in (old, new))
    for box in was:
        box.enlarge(1e-4)
    near = [a.intersect(b) for a, b in zip(was, now)]
    return any(near) and not all(near)


def _built_alike(old, new):
    """Every face has the same edges, by number, and all are of the same type, made from the same sketch lines: only
    sizes changed. One hole deleted and another one drawn looks just like a hole that was moved."""
    import Part
    if {n: set(row) for n, (_at, row) in old.drawn.items()} != {n: set(row) for n, (_at, row) in new.drawn.items()}:
        return False
    old, new = old.shape, new.shape

    def plan(sh):
        return [(type(f.Surface).__name__, sorted(sh.findSubShape(e)[1] for e in f.Edges)) for f in sh.Faces], \
            [(type(getattr(e, "Curve", None)).__name__ if e.isDerivedFrom("Part::Edge") else "",
              sorted(sh.findSubShape(v)[1] for v in e.Vertexes)) for e in sh.Edges]
    try:
        return plan(old) == plan(new)
    except Exception as err:
        _fw_log("picknumbers.py:plan", err)
        return False


def _compare(a, b, near):
    """({number now: number before}, numbers before that are not found, numbers now that are new, one changed places)
    a, b: the looks of the elements of one kind, before and now"""
    if len(a) == len(b) and all(_same(x, y, near) for x, y in zip(a, b)):
        return {i: i for i in range(1, len(a) + 1)}, [], [], False
    order = sorted(range(len(b)), key=lambda j: _along(b[j]))
    places = [_along(b[j]) for j in order]
    pairs, claimed = {}, {}
    for i, x in enumerate(a):
        lo, hi = bisect.bisect_left(places, _along(x) - near * 2), bisect.bisect_right(places, _along(x) + near * 2)
        like = [order[k] for k in range(lo, hi) if _same(x, b[order[k]], near)]
        if i in like:
            like = [i]
        if len(like) == 1:
            pairs[i] = like[0]
            claimed.setdefault(like[0], []).append(i)
    back = {}
    for j, who in claimed.items():
        who = [j] if j in who else who
        if len(who) == 1:
            back[j + 1] = who[0] + 1
    found = set(back.values())
    return back, [i for i in range(1, len(a) + 1) if i not in found], \
        [j for j in range(1, len(b) + 1) if j not in back], any(j != i for j, i in back.items())


def _stayed(looks, missing, near):
    """The elements before that can't have changed places: every one of that size and type is where it was. A row that
    moved by its own pitch leaves its first place empty."""
    gone = [looks[i - 1] for i in missing]
    return set(i for i, x in enumerate(looks, 1) if i not in missing and x[0] > near and
               not any(x[2] == y[2] and abs(x[0] - y[0]) <= near * 20 for y in gone))


def _near(old, new):
    return max(old.shape.BoundBox.DiagonalLength, new.shape.BoundBox.DiagonalLength, 1.0) * 1e-5


def _touching(shape):
    """{(kind, other kind): {number: the others it touches}}"""
    all_ = {"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}
    index, out = {}, {}
    for kind, rows in all_.items():
        for i, e in enumerate(rows, 1):
            index.setdefault((kind, e.hashCode()), []).append((i, e))
    for kind, by in (("Face", "Edge"), ("Edge", "Vertex")):
        there = out[kind, by] = {}
        back = out[by, kind] = {i: set() for i in range(1, len(all_[by]) + 1)}
        for i, e in enumerate(all_[kind], 1):
            there[i] = set(next(n for n, y in index[by, x.hashCode()] if y.isSame(x)) for x in (e.Edges if by == "Edge" else e.Vertexes))
            for n in there[i]:
                back[n].add(i)
    return out


def _by_lines(old, new):
    """{kind: {number now: number before}} by the lines of the sketches: an edge is the one that the same line made,
    whatever stands in its place now, and what lies between such edges is told by them."""
    near, rows = _near(old, new), []
    for v in (old, new):
        rows.append({})
        for i, (name, ident, up) in v.lines().items():
            rows[-1].setdefault((name, ident), []).append((up, i))
    was, now = rows
    out = {k: {} for k in KINDS}
    for line, there in now.items():
        had = was.get(line, [])
        for up, j in there:
            same = [i for x, i in had if abs(x - up) <= near]
            if len(same) == 1 and sum(abs(x - up) <= near for x, _j in there) == 1:
                out["Edge"][j] = same[0]
        there = [j for _up, j in there if j not in out["Edge"]]
        had = [i for _up, i in had if i not in out["Edge"].values()]
        if len(there) == len(had) == 1:
            out["Edge"][there[0]] = had[0]          # the other end of what has another depth now
    if not out["Edge"]:
        return out
    a, b = _touching(old.shape), _touching(new.shape)
    of = [{i: row[:2] for i, row in v.lines().items()} for v in (old, new)]
    for kind, by in (("Face", "Edge"), ("Edge", "Face"), ("Vertex", "Edge"), ("Edge", "Vertex"), ("Face", "Edge"), ("Vertex", "Edge")):
        got, used = {}, set(out[kind].values())
        for j, touch in b[kind, by].items():
            told = [out[by][x] for x in touch if x in out[by]]
            # the last one left on a face is no proof: one hole can have gone and another come
            if j in out[kind] or not told or len(told) < 2 and (len(touch) > 1 or (kind, by) == ("Edge", "Face")):
                continue
            left = [i for i in set.intersection(*(a[by, kind][x] for x in told)) - used
                    if old.looks()[kind][i - 1][2] == new.looks()[kind][j - 1][2]
                    and (kind != "Edge" or of[0].get(i) == of[1].get(j))]
            if len(left) == 1:
                got.setdefault(left[0], []).append(j)
        out[kind].update({js[0]: i for i, js in got.items() if len(js) == 1})
    return out


def _with_lines(got, old, new):
    """_against() put right by the lines: (the same, {kind: numbers now that are told for certain}, the edges before
    whose line is gone and that another line's edge took the place of)"""
    if not old.drawn or not new.drawn or not old.lines() or not new.lines():
        return got, {k: set() for k in KINDS}, set()
    told, was, now, taken = _by_lines(old, new), old.lines(), new.lines(), set()
    out = {}
    for k in KINDS:
        sure, had = told[k], set(told[k].values())
        back = {j: i for j, i in got[k][0].items() if j not in sure and i not in had}
        if k == "Edge":
            for j, i in list(back.items()):
                x, y = was.get(i, (None,))[:2], now.get(j, (None,))[:2]
                # deleted and drawn again in the same place, it is taken for the same
                if len(x) == len(y) == 2 and x != y and (_has_line(new, x) or _has_line(old, y)):
                    del back[j]
                    taken.add(i)
        back.update(sure)
        found = set(back.values())
        out[k] = (back, [i for i in range(1, len(old.looks()[k]) + 1) if i not in found],
                  [j for j in range(1, len(new.looks()[k]) + 1) if j not in back], any(j != i for j, i in back.items()))
    return out, {k: set(told[k]) for k in KINDS}, taken


def _has_line(v, line):
    return line[0] in v.drawn and line[1] in v.drawn[line[0]][1]


def _against(old, new):
    """{kind: _compare()} of two versions."""
    a, b, near = old.looks(), new.looks(), _near(old, new)
    return {k: _compare(a[k], b[k], near) for k in KINDS}


def _is_whole(got):
    return not any(missing or fresh for _back, missing, fresh, _moved in got.values())


def _settle(had, at):
    """Fill in what version at calls its elements, from what the ones before it called them."""
    new, old = had[at], had[at - 1] if at else None
    if new.cut:
        _cuts().settle(new, old)
        return
    new.labels, new.unsure, new.doubt = {}, set(), set()
    if old is None:
        return
    new.unsure |= old.unsure
    new.doubt |= old.doubt
    if not old.plain():
        return
    if not new.plain():
        # it has a history now: nothing says "Edge2 of X" any more
        new.unsure |= set(old.call(k, i) for k in KINDS for i in range(1, old.shape.countElement(k) + 1))
        return
    got, sure, taken = _with_lines(_against(old, new), old, new)
    if not _is_whole(got):
        for v in reversed(had[max(0, at - _BACK):at - 1]):
            if v.labels is None or not v.plain() or \
                    any(v.shape.countElement(k) != new.shape.countElement(k) for k in KINDS):
                continue
            again = _with_lines(_against(v, new), v, new)
            if _is_whole(again[0]):         # Undo, or the old size typed back: it is as it was then
                old, (got, sure, taken) = v, again
                new.unsure, new.doubt = old.unsure | new.unsure, old.doubt | new.doubt
                break
    whole = _is_whole(got)
    alike = not whole and _built_alike(old, new)
    jumped = alike and any(_jumped(old.loose[n], new.loose[n]) for n in old.loose if n in new.loose)
    if alike and not jumped and not any(g[3] for g in got.values()):
        # another size, the same make: numbered the same way
        got = {k: ({i: i for i in range(1, new.shape.countElement(k) + 1)}, [], [], False) for k in KINDS}
        whole = True
    for k in KINDS:
        back, missing, fresh, _moved = got[k]
        if alike and not jumped and missing == fresh and len(fresh) == 1:
            back[fresh[0]] = fresh[0]       # all others are told
            missing = fresh = []
        names = {}
        still = set() if whole or not (alike or old.saved) else \
            _stayed(old.looks()[k], got[k][1], max(old.shape.BoundBox.DiagonalLength, 1.0) * 1e-5)
        for j, i in back.items():
            if whole or i == j or i in still or j in sure[k] or not (alike or old.saved):
                names[j] = old.call(k, i)
                continue
            # Alike, but where one was there is another number now: either one came to where another was, or they are
            # numbered another way. From the file: both its make and its numbers changed. Not told.
            names[j] = "%s%d'%x" % (k, j, new.turn)
            (new.doubt if alike else new.unsure).add(old.call(k, i))
        for j in fresh:
            names[j] = "%s%d'%x" % (k, j, new.turn)
        if fresh:
            (new.doubt if alike and not jumped else new.unsure).update(old.call(k, i) for i in missing)
        if k == "Edge":
            new.doubt.update(old.call(k, i) for i in missing if i in taken)
        new.labels[k] = {j: n for j, n in names.items() if n != new.first(k, j)}
    there = set(new.call(k, j) for k in KINDS for j in range(1, new.shape.countElement(k) + 1))
    new.unsure -= there
    new.doubt -= there


# ----------------------------------------------------------------------------- the document's numbered shapes
def look(doc, remembered, saved=False):
    """See which numbered shapes of doc were made again. remembered(): the shapes picks were learned on, which still
    have the numbers from before. saved: the file was just opened."""
    try:
        name = doc.Name
        turn = _turn.get(name, 0)
        changed, lines = [], {}
        cuts = _cuts()
        for obj in doc.Objects:
            key = (name, obj.ID)
            had = _shapes.get(key)
            cut = cuts.is_cut(obj)
            if not (cut and (had or cuts.unnamed(obj)) or _numbered(obj)):
                continue
            shape = getattr(obj, "Shape", None)
            if shape is None or shape.isNull() or ("Invalid" in obj.State and not saved):
                continue
            if had is None:
                _shapes[key] = [cuts.version(obj, turn, saved) if cut else _Version(turn, shape, saved, _drawn(obj, lines))]
            elif not had[-1].shape.isPartner(shape):
                changed.append((key, shape, cuts.version(obj, turn + 1, False) if cut else _drawn(obj, lines)))
        if not changed:
            return
        remembered = list(remembered())
        for sh in remembered:
            _made.setdefault((name, sh.hashCode()), (turn, sh))
        _turn[name] = turn + 1
        for key, shape, new in changed:
            _shapes[key].append(_Version(turn + 1, shape, False, new) if isinstance(new, tuple) else new)
        _drop_old(name, set(sh.hashCode() for sh in remembered))
    except Exception as err:
        _fw_log("picknumbers.py:look", err)


def seen(name, shape):
    """A pick was learned on this shape, as it is now. Undo and Redo bring it back turns later, and it still has the
    numbers of its own turn."""
    if any(k[0] == name for k in _shapes):
        _made.setdefault((name, shape.hashCode()), (_turn.get(name, 0), shape))


def _drop_old(name, wanted):
    """Forget the shapes nothing is read from any more."""
    rest = [k for k in _made if k[0] == name and k[1] not in wanted]
    for k in rest[:-_KEEP]:
        del _made[k]
    turns = sorted(set(t for k, (t, _s) in _made.items() if k[0] == name) | {_turn.get(name, 0)})
    for key, had in _shapes.items():
        if key[0] != name or len(had) < 3:
            continue
        used = set()
        for t in turns:
            used.add(max((i for i, v in enumerate(had) if v.turn <= t), default=0))
        used |= set(range(max(0, len(had) - _BACK), len(had)))
        used.add(max((i for i, v in enumerate(had) if v.labels is not None), default=0))
        _shapes[key] = [v for i, v in enumerate(had) if i in used]
    for k in [k for k in _numbers if k[0] == name and k[1] not in turns]:
        del _numbers[k]


def _version(name, ident, turn):
    had = _shapes.get((name, ident))
    if not had:
        return None
    at = max((i for i, v in enumerate(had) if v.turn <= turn), default=0)
    first = at
    while first > 0 and had[first].labels is None:
        first -= 1
    for i in range(first, at + 1):
        if had[i].labels is None:
            _settle(had, i)
    return had[at]


class Numbers(object):
    """What the numbered elements are called in the shapes made in one turn."""

    def __init__(self, name, turn):
        self.name, self.turn = name, turn

    def read(self, ident, text, mark, copies, first, step=""):
        """(what an element without a name of a cut is, how many copy numbers after it are said by it), (None, 0) for any
        other. copies: with the pattern's copy in it. first: the id behind the number in its name. step: see
        cutnames.inner."""
        try:
            v = _version(self.name, int(ident, 16), self.turn)
            m = re.match("(Face|Edge|Vertex)([0-9]+)$", text) if v is not None and v.cut else None
            got = v.called(m.group(1), int(m.group(2)), mark, first, step) if m else None
            if got is not None:
                return got if copies else _cuts().no_copy(got), 1 if mark else 0
        except Exception as err:
            _fw_log("picknumbers.py:read", err)
        return None, 0

    def label(self, ident, text):
        """text ("Edge2") of the shape of the object with this id (hex) as it was called first."""
        try:
            v = _version(self.name, int(ident, 16), self.turn)
            m = re.match("(Face|Edge|Vertex)([0-9]+)$", text)
            if v is None or not m or v.cut:
                return text
            kind, n = m.group(1), int(m.group(2))
            who = set(v.call(kind, i) for i in v.named(kind, n) if i <= v.shape.countElement(kind)
                      and _number(v.shape, kind, i) == n)       # several: pieces of one, or two that can't be told
            return who.pop() if len(who) == 1 else text if not who else "%s?%x" % (text, self.turn)
        except Exception as err:
            _fw_log("picknumbers.py:label", err)
            return text


    def context(self, owner):
        """Which numbers are a pattern's in the shapes of the feature with this id (cutnames)."""
        return _cuts().context(self.name, owner) if owner else ()

    def cut_name(self, owner, sub, shape=None):
        """The name an element without one goes by in the features after it, "Edge14;:H4d,E"; None when it is no cut's.
        shape: the element has a name there, which can be a number too (cutnames._own) if this is the cut's own shape."""
        try:
            v = _version(self.name, int(owner, 16), self.turn) if owner else None
            if v is None or not v.cut or (shape is not None and not shape.isPartner(v.shape)):
                return None
            kind = sub.rstrip("0123456789")
            row = v.starts().get(kind, {}).get(int(sub[len(kind):]))
            if row is None or row[3] != v.ident:
                return None
            head, n, _mark, _ident, step = row
            if step:
                m = re.match("([A-Z])([A-Z]+)([0-9]*)$", step)
                if m is None or kind == "Vertex":
                    return "%s?%x" % (sub, self.turn)       # not told: a new name each time, which no pick has
                step = ";:%s%s;%s;:H:0,%s" % (m.group(1), m.group(3), m.group(2), kind[0])
            return "%s%d%s;:H%s,%s" % (head, n, step, owner, kind[0])
        except Exception as err:
            _fw_log("picknumbers.py:cut_name", err)
            return None


_numbers = {}


def of(doc, shape):
    """The Numbers to read shape with, or None while no numbered shape of the document was made again."""
    try:
        name = doc.Name
        if not _turn.get(name) and not any(k[0] == name and had[-1].cut for k, had in _shapes.items()):
            return None
        turn = _made.get((name, shape.hashCode()), (_turn.get(name, 0),))[0]
        return _numbers.setdefault((name, turn), Numbers(name, turn))
    except Exception as err:
        _fw_log("picknumbers.py:of", err)
        return None


def any_in(doc):
    return any(k[0] == doc.Name for k in _shapes)


def copy_of(pattern, shape, name):
    """(True, the copy: 0 the original, None when that can't be told) of an element of the pattern's shape whose name
    (written out) is only a number of a cut in a part with several bodies (cutnames), (False, None) of any other."""
    try:
        numbers = of(pattern.Document, shape)
        return _cuts().copy_of(numbers, "%x" % pattern.ID, name) if numbers is not None else (False, None)
    except Exception as err:
        _fw_log("picknumbers.py:copy_of", err)
        return False, None


def _unnamed(name, ident, b):
    """Version b without its history, told from the ones before it: a feature that gave its elements no names until now (a
    file of an earlier FreeWorks, rebuilt for the first time) still makes them in the same order. None: not told so."""
    had = _shapes.get((name, ident)) or []
    at = next((i for i, v in enumerate(had) if v is b), 0)
    if not at or not had[at - 1].plain() or any(v.cut for v in had[:at + 1]):
        return None
    if b._bare is None:
        shape = b.shape.copy()
        shape.ElementMap = {}
        b._bare = _Version(b.turn, shape, b.saved, (b.drawn, b.loose))
        _settle(had[:at] + [b._bare], at)
    return b._bare


def follow(was, shape):
    """Where an element that had no name at all is now: ("is", [element]), ("gone", []) when that can't be told, None
    when it had a name or its number says enough. was: (the shape it was picked on, the feature, the element)."""
    try:
        old, owner, sub = was
        kind = sub.rstrip("0123456789")
        doc, name = owner.Document, old.getElementMappedName(sub)
        name = name[0] if isinstance(name, (tuple, list)) else name
        if kind not in KINDS or (name and name != sub) or not _numbered(owner):
            return None
        had = _made.get((doc.Name, old.hashCode()))
        a = _version(doc.Name, owner.ID, had[0]) if had else None
        b = _version(doc.Name, owner.ID, _turn.get(doc.Name, 0))
        if a is None or b is None or a is b or a.cut or b.cut or not a.shape.isPartner(old) or not b.shape.isPartner(shape):
            return None
        if not b.plain():       # each element has a history now, and says nothing about the ones without
            b = _unnamed(doc.Name, owner.ID, b)
            if b is None:
                return "gone", []
        called = a.call(kind, int(sub[len(kind):]))
        now = [j for j in range(1, b.shape.countElement(kind) + 1)
               if b.call(kind, j) == called and _number(b.shape, kind, j) is not None]
        if len(now) == 1:
            return "is", ["%s%d" % (kind, now[0])]
        return ("gone", []) if called in b.unsure or called in b.doubt else None
    except Exception as err:
        _fw_log("picknumbers.py:follow", err)
        return None


def used(doc, shape, names, owner):
    """[[id, what it is called]] of the numbered elements these mapped names of shape start from."""
    out = set()
    numbers = of(doc, shape) or Numbers(doc.Name, 0)
    context = dict(numbers.context("%x" % owner.ID))
    for name in names:
        out.update(_cuts().used(doc, numbers, context, name))
        for kind, n, ident in _PLAIN.findall(name):
            ident = ident or "%x" % owner.ID
            had = _shapes.get((doc.Name, int(ident, 16)))
            if had and not had[-1].cut:
                out.add((ident, numbers.label(ident, kind + n)))
    return [list(x) for x in sorted(out)]


def trust(doc, rows):
    """Can the numbered elements a pick starts from (used) be told in the shapes as they are now? True, False: no, look
    for the pick as if it had no history; None: no, and its place can be another element's by now."""
    out = True
    try:
        for ident, called in rows or ():
            v = _version(doc.Name, int(ident, 16), _turn.get(doc.Name, 0))
            if v is not None and called in v.doubt:
                return None
            if v is not None and called in v.unsure:
                out = False
    except Exception as err:
        _fw_log("picknumbers.py:trust", err)
    return out


# ----------------------------------------------------------------------------- with the file
def kept(doc):
    """What the elements are called that do not have their first number now, and what can't be told any more, to be
    saved with the picks; None while all have their numbers."""
    out = {}
    for (name, ident), had in _shapes.items():
        v = had[-1]
        if name == doc.Name and not v.cut and (v.labels or v.unsure or v.doubt):
            names = {"%s%d" % (k, j): n for k, row in (v.labels or {}).items() for j, n in row.items()}
            if names or v.unsure or v.doubt:
                out["%x" % ident] = [names, sorted(v.unsure), sorted(v.doubt)]
    return out or None


def restore(doc, rows):
    """kept() back from the file, right after look(saved=True)."""
    try:
        for ident, (names, unsure, doubt) in rows.items():
            had = _shapes.get((doc.Name, int(ident, 16)))
            if not had:
                continue
            labels = {}
            for sub, called in names.items():
                kind = sub.rstrip("0123456789")
                labels.setdefault(kind, {})[int(sub[len(kind):])] = called
            had[-1].labels, had[-1].unsure, had[-1].doubt = labels, set(unsure), set(doubt)
            _turn[doc.Name] = max(_turn.get(doc.Name, 0), 1)
    except Exception as err:
        _fw_log("picknumbers.py:restore", err)


def forget_doc(name):
    _cuts().forget_doc(name)
    for d in (_shapes, _made, _numbers):
        for k in [k for k in d if k[0] == name]:
            del d[k]
    _turn.pop(name, None)
