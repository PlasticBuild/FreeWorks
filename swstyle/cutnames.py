# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a cut made in a part with several bodies (0.5.5, reliable edits).

FreeCAD 26.3 cuts the bodies of a part one after another and keeps the names of the last one only. A Pocket, a Hole or
another cut through a body that is not the last one leaves its new faces and edges without a name, and a pattern of it
too: "Edge14 of Pocket", which is another hole's edge when a hole is added or deleted before it. A chamfer went there
without a message.

The names are not gone altogether: the cutting shape (AddSubShape) has them. A new face lies on one of its faces, and an
edge is where two faces meet. version() keeps the cutting shape with the feature's shape, and called() says what an
element is: "Edge<the wall made by circle 2 & the plate's top>". picknumbers and picktrail read "Edge14 of Pocket" as that,
so such an edge is followed and missed as one with a name.

A cut that also joins faces (Refine: a pocket's floor that runs into an older step's) gives all numbers a second time. Its
11th edge can be called "Edge14", "Edge14;:M;RFI", or "Face7;:U2;RFI", an edge of face 7: numbers of the shape before the
faces were joined, which nobody has. They change as the others do, and are read in the same way.
"""

import re

import FreeCAD as App
import Part

from . import picknumbers

_FW_SEEN = set()
_PATTERNS = ("LinearPattern", "PolarPattern", "Mirrored", "MultiTransform", "Scaled")
_KIND = re.compile(r"PartDesign::(Pocket|Hole|Groove|Subtractive\w+|%s)$" % "|".join(_PATTERNS))
_START = re.compile(r"(Face|Edge|Vertex)([0-9]+)(?:;(_[0-9]+|D[0-9a-f]+))?(?=;|$)")
_FIRST = re.compile(r";:H(-?)([0-9a-f]+)")
_INNER = re.compile(r";:([A-Z])([0-9]*)(#[0-9a-f:]+|\()?(?:;([A-Z]{2,4}))?")
_OWN = re.compile(r"(Face|Edge|Vertex)([0-9]+)(?=;:[A-Z][^;]*;|$)")
KINDS = picknumbers.KINDS


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def on():
    """Switch Mod/FreeWorks CutNamesBodies (default on)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("CutNamesBodies", True)
    except Exception:
        return True


def is_cut(obj):
    """One of FreeCAD's own cuts, or a pattern (which may be one of cuts)."""
    kind = obj.TypeId
    return kind.startswith("PartDesign::") and _KIND.match(kind) is not None and on()


def _is_pattern(obj):
    return obj.TypeId[12:] in _PATTERNS


def _cuts_of(obj):
    """The cuts obj repeats, or obj itself."""
    if not _is_pattern(obj):
        return [obj]
    return [o for o in list(getattr(obj, "Originals", None) or [])
            if o is not None and is_cut(o) and not _is_pattern(o)]


def unnamed(obj):
    """obj cut a part with several bodies: what it made can be without names."""
    try:
        base = getattr(obj, "BaseFeature", None)
        if obj.Shape.countElement("Solid") < 2 and (base is None or base.Shape.countElement("Solid") < 2):
            return False
        return bool(_cuts_of(obj))
    except Exception as err:
        _fw_log("cutnames.py:unnamed", err)
        return False


def _point_on(face):
    """A point inside face, not on its rim, where another face begins."""
    rim = Part.Compound(face.Edges)
    size = face.BoundBox.DiagonalLength

    def room(p):
        """How far p is from the rim, 0 when it isn't on the face (isInside() only measures how far away the face is)."""
        return Part.Vertex(p).distToShape(rim)[0] if face.isInside(p, 1e-6, True) else 0.0
    u0, u1, v0, v1 = face.ParameterRange
    p = face.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
    if room(p) > 1e-3 * size:
        return p
    points, triangles = face.tessellate(max(size / 50.0, 1e-3))
    rows = [(points[a], points[b], points[c]) for a, b, c in triangles]
    rows.sort(key=lambda t: -(t[1] - t[0]).cross(t[2] - t[0]).Length)
    best = 1e-5, None
    for a, b, c in rows[:20]:
        p = face.Surface.value(*face.Surface.parameter((a + b + c) / 3.0))
        best = max(best, (room(p), p), key=lambda row: row[0])
    return best[1]


class Version(picknumbers._Version):
    """The shape of a cut from one turn on, with what it was cut from and with."""

    cut = True

    def __init__(self, turn, shape, saved, name, ident):
        picknumbers._Version.__init__(self, turn, shape, saved)
        self.name, self.ident = name, ident
        self.base = None        # (the part before, its feature's id)
        self.tools = []         # [(cutting shape where it cut, feature id, which way it was drawn)]
        self.moves = [("", None)]       # [(copy, how it was moved there)]
        self.ids = set()        # the features a pattern repeats and the one before it, whose id FreeCAD puts on the
        #                         pattern's own numbers
        self._starts = None
        self._called = None
        self._frames = {}       # what a wall is -> the axes of the cut that made it, there
        self.partial = False    # what some of its elements are can't be told

    def starts(self):
        """{kind: {element: (kind, number, copy mark, id, step) its name starts with}} of the elements without a real
        name. step: see inner()."""
        if self._starts is None:
            sh, out = self.shape, {}
            for kind in KINDS:
                rows = out[kind] = {}
                for i in range(1, sh.countElement(kind) + 1):
                    sub = "%s%d" % (kind, i)
                    name = sh.getElementMappedName(sub)
                    if isinstance(name, (tuple, list)):
                        name = name[0] if name else ""
                    if not name or name == sub:
                        rows[i] = (kind, i, "", self.ident, "")
                        continue
                    head = picknumbers._head(sh, name)
                    own = _own(head)
                    if own is not None:
                        rows[i] = own[:2] + ("", self.ident, own[2])
                    elif self.ids:
                        got = _numbered(head)
                        if got is not None and got[0] == kind and got[3] in self.ids:
                            rows[i] = got
            self._starts = out
        return self._starts

    def plain(self):
        return any(self.starts().values())

    def _walls(self):
        """The cutting shapes, as they read in a part with one body, and the part before: two lists of ([(face, its box, what
        it is)], how far a point can be from the middle, [(pattern copy, its middle, how to get back from there)])."""
        from . import picktrail
        numbers = picknumbers.Numbers(self.name, self.turn)
        out = [], []

        def rows(shape, ident, moves):
            trails = picktrail.Trails(_Owner(ident), shape, [], numbers)
            faces = []
            # (0.5.5) once a shape has been shown, its boxes are those of the triangles drawn: a ball's is too small, and a
            # point on the ball was outside it. A copy has none.
            bare = shape.copy(False, False)
            for i, (f, plain) in enumerate(zip(shape.Faces, bare.Faces), 1):
                box = plain.BoundBox
                box.enlarge(1e-4)
                t = trails.of("Face%d" % i)
                faces.append((f, box, t[0] if t is not None else "Face%d?%x" % (i, self.turn)))
            whole = bare.BoundBox
            middle = whole.Center
            return faces, whole.DiagonalLength / 2.0 + 1e-3, [
                (copy, tuple(middle if m is None else m.multVec(middle)), None if m is None else m.inverse()) for copy, m in moves]
        for tool, ident, turned in self.tools:
            row = rows(tool, ident, self.moves)
            out[0].append(row)
            axes = [turned.multVec(App.Vector(*a)) for a in ((0, 0, 1), (1, 0, 0), (0, 1, 0))]
            for copy, m in self.moves:
                there = axes if m is None else [m.multVec(a) - m.multVec(App.Vector()) for a in axes]
                for _f, _box, text in row[0]:
                    self._frames[text + copy] = there
        if self.base is not None:
            out[1].append(rows(self.base[0], self.base[1], [("", None)]))
        return out

    def _face(self, n, walls):
        """What face n of the shape is, by the walls it lies on."""
        p = _point_on(self.shape.getElement("Face%d" % n))
        if p is None:
            return None
        x, y, z = p
        for shapes in walls:
            hit = set()
            for faces, far, copies in shapes:
                far *= far
                for copy, (a, b, c), back in copies:
                    if (x - a) * (x - a) + (y - b) * (y - b) + (z - c) * (z - c) > far:
                        continue
                    q = p if back is None else back.multVec(p)
                    for f, box, text in faces:
                        if box.isInside(q) and f.isInside(q, 1e-5, True):
                            hit.add(text + copy)
            if hit:
                return "+".join(sorted(hit))
        return None

    def _read(self):
        self._called = {k: {} for k in KINDS}
        try:
            if self.plain():
                self._name_all(self._called)
        except Exception as err:        # nothing is told then, and picks on it are asked for again
            _fw_log("cutnames.py:read", err)
            self._called = {k: {} for k in KINDS}
            self.partial = True

    def _name_all(self, got):
        sh, starts = self.shape, self.starts()
        walls, faces = self._walls(), {}

        def face(n):
            if n not in faces:
                faces[n] = self._face(n, walls)
            return faces[n]
        for n in starts["Face"]:
            if face(n) is None:
                self.partial = True
            else:
                got["Face"][n] = face(n)
        beside = {"Edge": {}, "Vertex": {}}
        for n, f in enumerate(sh.Faces, 1):
            for kind, parts in (("Edge", f.Edges), ("Vertex", f.Vertexes)):
                for e in parts if starts[kind] else ():
                    beside[kind].setdefault(sh.findSubShape(e)[1], set()).add(n)
        for kind in ("Edge", "Vertex"):
            same = {}
            for i in starts[kind]:
                texts = [face(n) for n in beside[kind].get(i, ())]
                if not texts or None in texts:
                    self.partial = True
                else:
                    same.setdefault(tuple(sorted(set(texts))), []).append(i)
            for texts, rows in same.items():
                for i, mark in self._ends(kind, texts, rows):
                    got[kind][i] = "%s{%s}%s@%s" % (kind, "&".join(texts), mark, self.ident)

    def _ends(self, kind, texts, rows):
        """[(element, mark)] of the elements where the same faces meet. A hole across a round bar meets it twice: the ends
        are counted along the cut. Pieces of one edge get no mark (persistrefs tells them by what lies beside them), and
        those that nothing tells apart are left out: they are asked for again."""
        from . import persistrefs
        axes = next((self._frames[t] for t in texts if t in self._frames), ())
        points = {}

        def told(rows, mark, left):
            if len(rows) == 1 or kind == "Edge" and persistrefs._one_carrier(self.shape, ["Edge%d" % i for i in rows]):
                return [(i, mark) for i in rows]
            if not left:
                return []
            for i in rows:
                if i not in points:
                    e = self.shape.getElement("%s%d" % (kind, i))
                    points[i] = [e.Point] if kind == "Vertex" else e.discretize(24)
            name, axis = left[0]
            heaps = []          # rows one behind the other along this axis, those side by side together
            for lo, hi, i in sorted((min(at), max(at), i) for at, i in (([p.dot(axis) for p in points[i]], i) for i in rows)):
                if heaps and (lo < heaps[-1][1] - 1e-4 or lo + hi < heaps[-1][0] + heaps[-1][1] + 2e-3):
                    heaps[-1][1] = max(heaps[-1][1], hi)
                    heaps[-1][2].append(i)
                else:
                    heaps.append([lo, hi, [i]])
            out = []
            for n, heap in enumerate(heaps, 1):
                out += told(heap[2], mark + "[%s%d/%d]" % (name, n, len(heaps)) if len(heaps) > 1 else mark, left[1:])
            return out
        return told(rows, "", list(zip("zxy", axes)))

    def call(self, kind, i):
        if self._called is None:
            self._read()
        return self._called[kind].get(i) or "%s%d?%x" % (kind, i, self.turn)

    def called(self, kind, n, mark, ident, step=""):
        """What the element is whose name starts with this number of the feature ident, None when it is none without a
        name. (A pattern and the cut before it both number theirs from 1.)"""
        got = set(self.call(k, i) for k, rows in self.starts().items() for i, start in rows.items()
                  if start == (kind, n, mark, ident, step) and (k == kind or k == "Edge"))
        if len(got) == 1 and step != "?":
            return got.pop()
        return "%s%d%s%s?%x" % (kind, n, mark, step, self.turn) if got or step else None

    def all(self):
        return set(self.call(k, i) for k, rows in self.starts().items() for i in rows)


class _Owner(object):
    def __init__(self, ident):
        self.ID = int(ident, 16)


def inner(name, at, end):
    """What the cut itself did to a numbered element, name[at:end]: "" nothing, or it is the same element still, "URFI2"
    it is the 2nd edge around the numbered face, "?" more than that. (";:H:7" ends such a step: a step that is followed
    by an id was made by the next feature.)"""
    own = _INSIDE.search(name, at, end)
    if own is None and end < len(name):
        return ""
    end = own.start() if own else end
    out = ""
    while at < end:
        m = _INNER.match(name, at, end)
        if m is None or (m.group(3) == "(" and m.group(1) != "M"):
            return "?"
        if m.group(3) == "(":       # the faces that were joined with it
            from . import picktrail
            at = picktrail._balanced(name, m.end(3) - 1)
            code = _CODE.match(name, at)
            at = code.end() if code else at
            continue
        at = m.end()
        if m.group(1) != "M":
            out = "?" if out or m.group(3) else m.group(1) + (m.group(4) or "") + m.group(2)
    return out


_CODE = re.compile(r";[A-Z]{2,4}(?![a-z0-9])")
_INSIDE = re.compile(r";:H(?![-0-9a-f])")


def _own(name):
    """(kind, number, step) of a name with a number of the shape before the cut joined its faces, else None."""
    m = _OWN.match(name)
    if m is None:
        return None
    tag = name.find(";:H", m.end())
    if tag >= 0 and not _INSIDE.match(name, tag):
        return None             # another feature's
    return m.group(1), int(m.group(2)), inner(name, m.end(), len(name))


def _numbered(name):
    """(kind, number, copy mark, id, step) of a name that starts with a number and the feature it was given to."""
    m = _START.match(name)
    tag = _FIRST.search(name, m.end()) if m else None
    if tag is None or tag.group(1):
        return None
    mark = m.group(3) or ""
    return m.group(1), int(m.group(2)), mark, tag.group(2), "" if mark else inner(name, m.end(), tag.start())


def starts(name):
    """All (kind, number, copy mark, id, step) a written out name is made of."""
    out = []
    for m in _START.finditer(name):
        if m.start() and name[m.start() - 1] not in "(|,":
            continue
        got = _numbered(name[m.start():])
        if got is not None:
            out.append(got)
    return out


def no_copy(text):
    return re.sub(r"/_[-0-9,]+", "", text)


def version(obj, turn, saved):
    v = Version(turn, obj.Shape, saved, obj.Document.Name, "%x" % obj.ID)
    try:
        cuts = _cuts_of(obj)
        for o in cuts:
            tool = o.AddSubShape
            if tool.isNull():
                v.tools = []
                break
            tool = tool.copy(False)
            tool.Placement = o.Placement.multiply(tool.Placement)
            drawn = getattr(o, "Profile", None)
            drawn = drawn[0] if isinstance(drawn, (tuple, list)) and drawn else o
            v.tools.append((tool, "%x" % o.ID, drawn.Placement.Rotation))
        base = getattr(obj, "BaseFeature", None)
        if base is not None and not base.Shape.isNull():
            v.base = (base.Shape, "%x" % base.ID)
        if _is_pattern(obj):
            from . import refpattern
            v.ids = set("%x" % o.ID for o in cuts + ([base] if base is not None else []))
            how, moves = refpattern.moves(obj)
            v.moves += [("/_" + str(name), move) for name, move in moves]
            _after[(v.name, obj.ID)] = (v.ids, set("%x" % o.ID for o in [obj] + obj.InListRecursive))
    except Exception as err:
        _fw_log("cutnames.py:version", err)
        v.tools = []
    return v


_after = {}         # (document, pattern id) -> (Version.ids, the ids of the pattern and what comes after it)


def context(name, owner):
    """((id, pattern id)): in the shapes of owner a number given to id is the pattern's."""
    out = {}
    for (doc, ident), (ids, after) in _after.items():
        if doc == name and owner in after:
            for i in ids:
                if i not in out or len(after) < len(_after[(name, int(out[i], 16))][1]):
                    out[i] = "%x" % ident
    return tuple(sorted(out.items()))


NAMED = "named"         # an element of a cut that has a real name


def settle(new, old):
    """What can't be told any more in new: what had a real name and has none now or the other way round, and all when the
    walls some elements lie on can't be found."""
    new.labels, new.unsure, new.doubt = {}, set(), set()
    if new.plain():
        new.unsure.add(NAMED)
    if old is None:
        return
    new.unsure |= (old.unsure | old.doubt) - {NAMED}
    before = old.all()
    if new.partial or old.partial or not new.plain():
        new.unsure |= before
    new.unsure -= new.all()


def forget_doc(name):
    for k in [k for k in _after if k[0] == name]:
        del _after[k]


def copy_of(numbers, pattern, name):
    """See picknumbers.copy_of."""
    v = picknumbers._version(numbers.name, int(pattern, 16), numbers.turn)
    got = _numbered(name)
    if v is None or not v.cut or got is None or got[3] not in v.ids:
        return False, None
    text = v.called(*got)
    if text is None:
        return False, None
    copies = set(re.findall(r"/_([0-9,]+)", text))
    if "?" in text or len(copies) > 1:
        return True, None
    n = copies.pop().split(",") if copies else ["0"]
    if len(n) == 1:             # the original, or a mirror's copy
        return True, int(n[0])
    # "3,1": the third in the first direction. FreeCAD numbers the copies of one direction only so
    return True, int(n[0]) - 1 if all(c.endswith(",1") for c, _m in v.moves[1:]) else None


def used(doc, numbers, context, name):
    """picknumbers.used of a written out name: (id, what the element is) of the elements without a name it starts from, and
    (id, NAMED) of the cuts that gave it a real one."""
    out, plain = set(), set()
    for kind, n, mark, first, step in starts(name):
        ident = context.get(first, first)
        v = picknumbers._version(doc.Name, int(ident, 16), numbers.turn)
        got = v.called(kind, n, mark, first, step) if v is not None and v.cut else None
        if got is not None:
            out.add((ident, got))
            plain.add(ident)
    for ident in set(m.group(2) for m in _FIRST.finditer(name)) - plain:
        obj = doc.getObject(int(ident, 16))
        if obj is not None and is_cut(obj):
            out.add((ident, NAMED))
    return out
