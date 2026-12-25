# SPDX-License-Identifier: LGPL-2.1-or-later
"""A drawing dimension on a pattern copy stays on that copy, as SOLIDWORKS keeps it by its instance.

A view numbers its lines anew at every change, and copies look alike: with one copy fewer, copy 2 can stand where copy 3
was. So a dimension remembers what its line is in the model: the pattern, the copy's numbers in it, and which element of
the copy (FreeCAD's history name). After a change that element is looked up in the model, then its line in the view.

FreeCAD 26.3 also changes a dimension's reference by itself, to a line that looks like the old one, before anything here
runs. References changed inside a rebuild are therefore taken as they were before it."""
import ast
import json
import math
import re

import FreeCAD as App

TOL = 2e-3
_BEFORE = {}        # (document, dimension) -> its references before FreeCAD changed them, since the last look
_NEW = []           # (document, name) of the dimensions that were not looked at yet
_SETTLED = {}       # (document, view) -> {(reference, its print, its copy): (the model's shape, the print there, the answer)}


def _fw_log(site, err):
    App.Console.PrintLog("FreeWorks: %s: %r\n" % (site, err))


def names_of(dim):
    out = []
    for view, subs in getattr(dim, "References2D", None) or []:
        out += [(view, s) for s in ([subs] if isinstance(subs, str) else subs)]
    return out


# --------------------------------------------------------------------------- what FreeCAD changed by itself
_MOVED = [None]         # the dimension that dimundo.find_again puts on the line now at its place, as FreeCAD does in a rebuild


def moved_as_in_rebuild(dim, refs):
    _MOVED[0] = dim.Document.Name, dim.Name
    try:
        dim.References2D = refs
    finally:
        _MOVED[0] = None


class _Observer:
    def slotBeforeChangeObject(self, obj, prop):
        if prop != "References2D" or not obj.isDerivedFrom("TechDraw::DrawViewDimension"):
            return
        key = obj.Document.Name, obj.Name
        if "Recompute" in obj.State or key == _MOVED[0]:
            _BEFORE.setdefault(key, names_of(obj))
        else:
            _BEFORE.pop(key, None)          # set by the user, or by FreeWorks

    def slotRecomputedObject(self, obj):
        """A new dimension: what it is on is noted as soon as it is drawn, not first when the sheet is looked over (the
        part could have changed by then)."""
        if not obj.isDerivedFrom("TechDraw::DrawViewDimension") or getattr(obj, "SWRefPrints", None) or \
                getattr(obj, "SWLinearOf", ""):
            return
        if not _NEW:
            from PySide import QtCore
            from . import drawready
            QtCore.QTimer.singleShot(0, lambda: drawready.when_drawn(_first_looks))
        _NEW.append((obj.Document, obj.Name))

    def slotDeletedDocument(self, doc):
        for table in (_BEFORE, _SETTLED):
            for key in [k for k in table if k[0] == doc.Name]:
                del table[key]


def _first_looks():
    from . import drawmaint
    new, _NEW[:] = list(_NEW), []
    for doc, name in new:
        dim = doc.getObject(name) if any(d is doc for d in App.listDocuments().values()) else None
        if dim is not None and all(v is not None and drawmaint.view_drawn(v) for v, _s in dim.References2D):
            drawmaint.keep_references(dim)


def before_rebuild(dim, names):
    """dim's references (names now) as they were before FreeCAD changed them in a rebuild."""
    was = _BEFORE.pop((dim.Document.Name, dim.Name), None)
    if was is None or len(was) != len(names) or any(a[0] is not b[0] for a, b in zip(was, names)):
        return names
    return was


def look_again(dim, names):
    """The view was not drawn yet: names (before the rebuild) count again at the next look, a second from now."""
    _BEFORE[dim.Document.Name, dim.Name] = names
    if not any("Touched" in view.State for view, _sub in names):        # (else its rebuild brings the next look)
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, _sheets_changed)


def _sheets_changed():
    from . import drawsheet
    drawsheet.CHANGES[0] += 1


_OBSERVER = []


def install():
    if not _OBSERVER:
        _OBSERVER.append(_Observer())
        App.addDocumentObserver(_OBSERVER[0])


# --------------------------------------------------------------------------- the model's elements as the view shows them
def _numbers(pr):
    """(kind, size, places) of a print (drawmaint._print): a circle's (x, y, radius), a line's two ends, a point."""
    kind, size, rest = pr.split("|", 2)
    if kind == "Vertex":
        return kind, 0.0, ((float(size), float(rest)),)
    places = ast.literal_eval(rest)
    if kind == "Circle":
        return kind, float(size), (tuple(places),)
    if abs(float(size) - math.dist(*places)) <= TOL:        # (a circle seen from its side is a straight B-spline)
        kind = "Line"
    return kind, float(size), tuple(places)


def _near(a, b):
    return len(a) == len(b) and all(len(p) == len(q) and all(abs(x - y) <= TOL for x, y in zip(p, q)) for p, q in zip(a, b))


# how a model element is drawn: an edge as itself, by the middle of its circle (TechDraw draws a point there) or by an end of
# a circle seen from its side; a round face by one of its two outlines, or by an end of one
_HOWS = {"Vertex": ("point",), "Edge": ("line", "centre", "end+", "end-"),
         "Face": ("side+", "side-", "side+0", "side+1", "side-0", "side-1")}


def _kind_of(how):
    return next(kind for kind, hows in _HOWS.items() if how in hows)


def _outline(view, face, how):
    """_seen_as of a round face seen from its side."""
    from .drawmaint import _model_xy
    s = face.Surface
    if type(s).__name__ != "Cylinder" or abs(view.Direction.dot(s.Axis)) > 1e-9 * view.Direction.Length * s.Axis.Length:
        return None
    u0, u1, v0, v1 = face.ParameterRange
    across = s.Axis.cross(view.Direction).normalize() * (s.Radius if how[4] == "+" else -s.Radius)
    u = s.parameter(s.Center + across)[0]
    if u1 - u0 < 2 * math.pi - 1e-6 and (u - u0) % (2 * math.pi) > u1 - u0 + 1e-9:
        return None                             # the face does not reach round to there
    ends = [_model_xy(view, s.value(u, v)) for v in (v0, v1)]
    return ("Vertex", (ends[int(how[5])],)) if len(how) > 5 else ("Line", tuple(sorted(ends)))


def _seen_as(view, el, how):
    """(kind, places) of a model element in the view, in a print's terms, or None. how: see _HOWS."""
    from .drawmaint import _model_xy
    if how == "point":
        return "Vertex", (_model_xy(view, el.Point),)
    if how.startswith("side"):
        return _outline(view, el, how)
    curve = type(el.Curve).__name__
    if curve == "Line" and how == "line" and len(el.Vertexes) == 2:
        return "Line", tuple(sorted(_model_xy(view, w.Point) for w in el.Vertexes))
    if curve != "Circle":
        return None
    x, y = _model_xy(view, el.Curve.Center)
    if how == "centre":
        return "Vertex", ((x, y),)
    look, axis = view.Direction, el.Curve.Axis
    c = abs(look.dot(axis)) / (look.Length * axis.Length)
    if c > 1.0 - 1e-9 and how == "line":
        return "Circle", ((x, y, el.Curve.Radius),)
    if c < 1e-9 and len(el.Vertexes) == 1:              # a whole circle seen from its side is a line
        across = axis.cross(look).normalize() * el.Curve.Radius
        ends = [_model_xy(view, el.Curve.Center + s * across) for s in (1, -1)]
        return ("Line", tuple(sorted(ends))) if how == "line" else ("Vertex", (ends[how == "end-"],))
    return None


def _elements(view, cache):
    """[(owner, name, how, kind, places, length, depth)] of every model edge and point the view can show."""
    key = "elements", view.Document.Name, view.Name
    if key in cache:
        return cache[key]
    from . import drawviews
    out, look = [], view.Direction
    for owner in drawviews.source_shapes(view):
        shape = getattr(owner, "Shape", None)
        if shape is None or shape.isNull():
            continue
        shape = drawviews.placed_shape(owner)
        for kind, elements in (("Edge", shape.Edges), ("Vertex", shape.Vertexes), ("Face", shape.Faces)):
            for i, el in enumerate(elements, 1):
                for how in _HOWS[kind]:
                    try:
                        got = _seen_as(view, el, how)
                    except Exception:
                        break                   # an edge without a curve (a cone's tip)
                    if got:
                        middle = el.Point if kind == "Vertex" else el.CenterOfMass
                        out.append((owner, "%s%d" % (kind, i), how) + got + (getattr(el, "Length", 0.0), middle.dot(look)))
    dx, dy = cache["shift", view.Document.Name, view.Name] = _shift(out, _lines(view, cache))
    if dx or dy:
        out = [e[:4] + (_moved(e[4], dx, dy),) + e[5:] for e in out]
    cache[key] = out
    return out


def _moved(places, dx, dy):
    return tuple((p[0] + dx, p[1] + dy) + tuple(p[2:]) for p in places)


def _shift(elements, lines):
    """How far the view's lines lie from where the model has them. TechDraw centres a view on the box around its shape, and
    the box of a round outline is some hundredths too large, by how finely the shape was meshed then. So a view with a round
    end stands a little beside its place: by what most lines agree on."""
    def size(kind, places):
        return round(100 * (places[0][2] if kind == "Circle" else math.dist(*places)))
    by_size, points = {}, []
    for _owner, _name, how, kind, places, _length, _depth in elements:
        points += places
        if how == "line" and kind in ("Line", "Circle"):
            by_size.setdefault((kind, size(kind, places)), []).append(places)
    if not points:
        return 0.0, 0.0
    far = max(0.05, 2e-3 * max(max(p[i] for p in points) - min(p[i] for p in points) for i in (0, 1)))
    drawn = [(kind, places) for _n, _pr, kind, _size, places in lines if kind in ("Line", "Circle")]
    votes = {}
    for kind, places in drawn[::max(1, len(drawn) // 60)]:
        found = set()
        for near in (-1, 0, 1):
            for there in by_size.get((kind, size(kind, places) + near), ()):
                d = [(a[0] - b[0], a[1] - b[1]) for a, b in zip(places, there)]
                if max(abs(x) for p in d for x in p) <= far and math.dist(d[0], d[-1]) <= TOL:
                    found.add((round(d[0][0], 3) + 0.0, round(d[0][1], 3) + 0.0))
        for at in found:
            votes[at] = votes.get(at, 0) + 1
    if not votes:
        return 0.0, 0.0

    def round_it(at):
        return [(v, n) for v, n in votes.items() if math.dist(v, at) <= TOL]
    best = max(votes, key=lambda at: (sum(n for _v, n in round_it(at)), -math.hypot(*at)))
    near = round_it(best)
    count = sum(n for _v, n in near)
    return tuple(sum(v[i] * n for v, n in near) / count for i in (0, 1))


def _behind(view, pr, cache):
    """The model's elements drawn as the line or point with print pr, the nearest to the viewer first."""
    kind, size, places = _numbers(pr)
    hits = [e for e in _elements(view, cache) if e[3] == kind and _near(e[4], places)]
    if kind == "Circle":                        # an arc is not another arc of the same circle
        hits = [e for e in hits if abs(e[5] - size) <= max(TOL, 1e-4 * size)] or hits
    return sorted(hits, key=lambda e: (e[2] not in ("line", "point"), -e[6]))


def _lines(view, cache):
    """[(name, print, kind, size, places)] of the view's lines and points as drawn now."""
    key = "lines", view.Document.Name, view.Name
    if key not in cache:
        from . import drawmaint
        out, origin = [], drawmaint._origin(view)
        for what, get in (("Edge", view.getEdgeByIndex), ("Vertex", view.getVertexByIndex)):
            i = misses = 0
            while misses < 16:                  # a number can be missing between others
                try:
                    there = get(i) is not None
                except Exception:
                    there = False
                misses = 0 if there else misses + 1
                pr = drawmaint._print(view, "%s%d" % (what, i), origin) if there else None
                if pr:
                    out.append(("%s%d" % (what, i), pr) + _numbers(pr))
                i += 1
        cache[key] = out
    return cache[key]


# --------------------------------------------------------------------------- which copy, and what in it
# FreeCAD's history name of a copied element: what its original's is made of, then ";_3;:H12f:3,E" on copy 3 (from the second
# on), then what the pattern did with it; in brackets the names of the others it was made from. 12f is an object's id.
_ID = re.compile(r"#([0-9a-f]+)(?::([0-9a-f]+))?")
_TAG = re.compile(r";:H-?([0-9a-f]+)")
_NUMBER = re.compile(r";_(\d+);:H-?([0-9a-f]*)(?::[0-9a-f]+)?,[FEV]")
_CHANGES = (                                    # what a name has more or less of on another copy or with another count
    (_NUMBER, ""),
    (re.compile(r";:M\d*(?:;[A-Z]+)?;:H-?[0-9a-f]*(?::[0-9a-f]+)?,[FEV]"), ""),        # changed by a copy beside it
    (re.compile(r";:H(?::[0-9a-f]+)?,[FEV]"), ""),                                      # the pattern's own step
    (re.compile(r"(;:[GMU]|K-?|;:H-?[0-9a-f]*:)[0-9a-f]+"), r"\1"))                      # counters, lengths of names


def _written_out(hasher, name, depth=0):
    """name with the numbers of FreeCAD's name table written out."""
    if hasher is None or "#" not in name or depth > 60:
        return name

    def one(m):
        data, idx = hasher.getID(int(m.group(1), 16)).Data, m.group(2)
        if idx is not None:                     # "#174:9d": 9d goes behind "Edge" as 157, behind "#1e3:" as it is
            head, more = data.partition(";")[0], data[len(data.partition(";")[0]):]
            n = str(int(idx, 16))
            if head.startswith("#"):
                n = idx if head.endswith(":") else "" if head[1:] == n else n if head == "#" else ":" + idx
            data = head + n + more
        return _written_out(hasher, data, depth + 1)
    return _ID.sub(one, name)


def _history(shape, name, cache):
    """FreeCAD's history name of a feature's element, or ""."""
    from . import persistrefs
    key = "history", id(shape), name
    if key not in cache:
        cache[key] = _written_out(shape.Hasher, persistrefs._mapped(shape, name) or "")
    return cache[key]


def _names_in(text):
    """The names a name is made of: itself without its brackets, then each one in brackets the same way."""
    main, inner, depth, start = [], [], 0, 0
    for i, c in enumerate(text):
        if c == "(":
            if depth == 0:
                main.append(text[start:i])
                start = i + 1
            depth += 1
        elif depth and (c == ")" or c == "|" and depth == 1):
            depth -= c == ")"
            if depth == 0 or c == "|":
                inner.append(text[start:i])
                start = i + 1
    main.append(text[start:])
    return ["".join(main)] + [x for part in inner for x in _names_in(part)]


def _made_by(f):
    """[(an original of pattern f, the ids its elements' names start with)]."""
    out = []
    for o in getattr(f, "Originals", None) or []:
        profile = getattr(o, "Profile", None)
        profile = profile[0] if isinstance(profile, (tuple, list)) and profile else profile
        out.append((o.Name, {"%x" % x.ID for x in (o, profile) if hasattr(x, "ID")}))
    return out


_BARE = re.compile(r"(?:Edge|Face|Vertex)\d+(?:;D[0-9a-f]+)?(?:;:H-?[0-9a-f]*(?::[0-9a-f]+)?,[EFV])*")


def names_tell(f, cache):
    """FreeCAD's names tell the copies of pattern f apart. Not after a cut in a part with several bodies: what it makes
    gets a new name there, without a history."""
    from . import persistrefs as PR
    key = "names tell", f.Document.Name, f.Name
    if key not in cache:
        cache[key] = f.BaseFeature is None or len(PR._fshape(f.BaseFeature, cache).Solids) < 2 or _any_history(f, cache)
    return cache[key]


def _any_history(f, cache):
    """A copy of pattern f has an element that is named after what it is a copy of."""
    from . import persistrefs as PR
    psh, ids = PR._fshape(f, cache), {x for _original, some in _made_by(f) for x in some}
    for kind, many in (("Edge", len(psh.Edges)), ("Face", len(psh.Faces))):
        for name in ("%s%d" % (kind, i) for i in range(1, many + 1)):
            for text in _names_in(_history(psh, name, cache)):
                tag = _TAG.search(text)
                if tag and tag.group(1) in ids and not _BARE.fullmatch(text) and \
                        PR._copy_id(psh, name, f, cache) != "@orig":
                    return True
    return False


def _copy_of(psh, name, f, cache):
    """(copy, original) of the element in pattern f: 0 on the original itself. None when it is on none, or on several."""
    from . import persistrefs as PR
    key = "copy", id(psh), name
    if key in cache:
        return cache[key]
    names = [(x, _TAG.search(x)) for x in _names_in(_history(psh, name, cache))]
    of, numbers = set(), set()
    for original, ids in _made_by(f):
        mine = [x for x, tag in names if tag and tag.group(1) in ids]
        if mine:
            of.add(original)
        for x in mine:
            for mark in _NUMBER.finditer(x):    # the id is left out when it is the one before
                if (mark.group(2) or _TAG.findall(x, 0, mark.start())[-1]) in ids:
                    numbers.add(int(mark.group(1)))
    got = None
    if len(of) == 1 and len(numbers) < 2:
        copy = numbers.pop() if numbers else 1
        if PR._copy_id(psh, name, f, cache) == "@orig":         # it was there before the pattern: another one's copy, or
            copy = 0 if copy == 1 else None
        if not names_tell(f, cache) and (copy or all(_BARE.fullmatch(x) for x, _tag in names)):
            copy = None                         # (the original can have its name from before there were several bodies)
        got = None if copy is None else (copy, of.pop())
    cache[key] = got
    return got


def _in_copy(shape, name, owner, cache):
    """What the element is in its copy: the same text on every copy and with every count."""
    text = _history(shape, name, cache)
    for pattern, by in _CHANGES:
        text = pattern.sub(by, text)
    ids = {"%x" % o.ID: o.Name for o in owner.Document.Objects} if text else {}
    return re.sub(r"(;:H-?)([0-9a-f]+)", lambda m: m.group(1) + ids.get(m.group(2), m.group(2)), text)


def _identity(owner, name, cache):
    """(record, what it is in its copy, the original) of the model's element name, None when it is on no copy and is
    not what a pattern copies."""
    from . import drawcopyplaces, persistrefs as PR
    shape = PR._fshape(owner, cache)
    key = "identity", id(shape), name
    if key not in cache:
        got = _plain(owner, shape, name, cache)
        if got is None:
            got = drawcopyplaces.identity(owner, name, cache)
            got = got and got + (None,)
        if got is None:                         # changed after the pattern (a fillet on it), a Draft array
            rec = PR.copy_digits(owner, shape, name, cache)
            got = (rec, None, None) if rec is not None and (PR._is_hist_rec(rec) or PR._is_draft_rec(rec)) else None
        cache[key] = got
    return cache[key]


def _plain(owner, shape, name, cache):
    from . import persistrefs as PR
    kind = name.rstrip("0123456789")
    for f in PR._pat_feats(owner, cache):
        if PR._radices(f) is None:
            continue
        psh = PR._fshape(f, cache)
        there = PR._twin(psh, shape, name, cache, PR._unplace(owner))
        copy = _copy_of(psh, there, f, cache) if there is not None else None
        if copy is not None:
            key = PR._like_full(psh, kind, psh.getElement(there))
            return (f.Name, copy[0], PR._radices(f), PR._pat_sig_nocount(f), key, None, None, None), \
                _in_copy(psh, there, owner, cache), copy[1]
    return None


def record(view, sub, pr, cache):
    """What the view's line or point sub (print pr) is in the model, to save with the dimension; "" when it is on no
    pattern copy."""
    for owner, name, how, _kind, _places, _length, _depth in _behind(view, pr, cache):
        got = _identity(owner, name, cache)
        if got is not None:
            text = json.dumps([owner.Name, got[0], sub, pr, {"how": how, "in": got[1], "of": got[2]}])
            _settled(view)[sub, pr, _which(json.loads(text))] = _shape_key(owner), pr, None
            return text
    return ""


def _settled(view):
    return _SETTLED.setdefault((view.Document.Name, view.Name), {})


def _which(saved):
    """The copy a saved record is about."""
    return json.dumps(saved[:2] + [saved[4].get("of") if len(saved) > 4 else None])


def _shape_key(owner):
    return owner.Document.Name, owner.Name, owner.Shape.hashCode()


# --------------------------------------------------------------------------- where it is now
_MEANING = ("Originals", "Transformations")          # (skipped instances leave the numbers of the others as they are)


def _candidates(rec, inside, of, how, owner, cache):
    """The names in owner's shape of the element that rec, inside and of describe (several when they can't be told apart),
    "gone" when that copy is no longer made, None when it can't be told; the elements themselves (a tuple) when a later
    feature changed them."""
    from . import drawcopyplaces, persistrefs as PR
    shape = PR._fshape(owner, cache)
    kind = _kind_of(how)
    if rec[0] == drawcopyplaces.MARK:
        return drawcopyplaces.names(rec, inside, kind, owner, cache)
    if PR._is_hist_rec(rec) or PR._is_draft_rec(rec):
        got = PR.follow_digits(rec, owner, shape, kind if kind != "Edge" else "", cache)
        return got if got in (None, "gone") else [got]
    rec = PR._rec_in(rec)
    f = owner.Document.getObject(rec[0]) if rec else None
    if f is None or not f.isDerivedFrom("PartDesign::Transformed") or getattr(f, "Suppressed", False):
        return "gone" if rec and rec[1] else None       # the original stays without its pattern
    same = [[tuple(x) for x in sig if x[1] in _MEANING] for sig in (rec[3], PR._pat_sig_nocount(f))]
    counts = PR._radices(f)
    if same[0] != same[1] or counts is None or len(counts) != len(rec[2]):
        return None
    at, left, step = 0, rec[1], 1
    for was, now in zip(rec[2], counts):
        digit, left = left % was, left // was
        if digit >= now:
            return "gone"
        at, step = at + digit * step, step * now
    psh = PR._fshape(f, cache)
    every = ["%s%d" % (kind, i) for i in range(1, len(getattr(psh, {"Vertex": "Vertexes"}.get(kind, kind + "s"))) + 1)]

    def on_copy(names):
        found = [(n, _copy_of(psh, n, f, cache)) for n in names]
        return [n for n, copy in found if copy and copy[0] == at and of in (None, copy[1])]

    def told(names):
        """Those of names that are, by their history, the very element."""
        return [n for n in names if inside and _in_copy(psh, n, owner, cache) == inside]
    alike = on_copy("%s%d" % (kind, i) for i in PR._pat_likes(f, psh, kind, rec[4], cache))
    mine = told(alike)
    if not mine:                                # its size changed too: by its history alone
        mine = told(on_copy(every))
    if not mine:
        mine = alike if at else []              # (the original has no copy number to tell it from a hole like it)
    if not mine:                                # an instance skipped now, or None
        return "gone" if at and not on_copy(every) else None
    if shape.isSame(psh):
        return mine
    back = PR._unplace(owner)
    many = len(shape.Vertexes if kind == "Vertex" else shape.Faces if kind == "Face" else shape.Edges)
    key = "twins", id(psh), id(shape), kind          # the same for every dimension on the pattern
    if key not in cache:
        cache[key] = {}
        for n in ("%s%d" % (kind, i) for i in range(1, many + 1)):
            cache[key].setdefault(PR._twin(psh, shape, n, cache, back), []).append(n)
    return [n for there in mine for n in cache[key].get(there, ())] or tuple(_placed(psh.getElement(n), back) for n in mine)


def _placed(el, back):
    """A feature's element where the owner has it. back: see persistrefs._unplace."""
    if back is None:
        return el
    el = el.copy()
    el.transformShape((back.matrix() if hasattr(back, "matrix") else back.toMatrix()).inverse())
    return el


def _owner(view, name):
    from . import drawviews
    return next((o for o in drawviews.source_shapes(view) if o.Name == name), None)


def follow(view, sub, pr, text, cache):
    """Where the dimension's line or point (sub, print pr, record text) is now: its name in the view, "gone" when its
    copy is, "wait" while the view is not drawn, None when nothing changed or nothing is known (the older rules then
    decide)."""
    from . import drawmaint, persistrefs
    saved = json.loads(text)
    owner = _owner(view, saved[0])
    if owner is None:
        return None
    done, model, which = _settled(view), _shape_key(owner), _which(saved)
    here = drawmaint._print(view, sub)
    was = done.get((sub, pr, which))
    if was is not None and was[:2] == (model, here):
        return was[2]                           # nothing changed since the last look
    if not drawmaint.view_drawn(view):
        return "wait"
    found = _now(view, sub, pr, saved, owner, here, cache)
    if found not in ("gone", None):
        done[found, drawmaint._print(view, found), which] = model, drawmaint._print(view, found), None
    elif found == "gone":
        done[sub, pr, which] = model, here, found
    return found


def _now(view, sub, pr, saved, owner, here, cache):
    from . import drawcopyplaces, persistrefs
    extra = saved[4] if len(saved) > 4 else {}
    how = extra.get("how") or ("point" if sub.startswith("Vertex") else "line")
    names = _candidates(saved[1], extra.get("in"), extra.get("of"), how, owner, cache)
    if names == "gone":
        return "gone"
    kind, elements = _numbers(pr)[0], _elements(view, cache)
    if isinstance(names, tuple):                # a later feature changed it (a chamfer): what is drawn in its place
        dx, dy = cache["shift", view.Document.Name, view.Name]
        seen = [_moved(got[1], dx, dy) for got in (_seen_as(view, el, how) for el in names) if got and got[0] == kind]
    else:
        seen = [e[4] for e in elements if names and e[0].Name == owner.Name and e[1] in names and e[2] == how and e[3] == kind]
    lines = [(n, p) for n, p, k, _size, places in _lines(view, cache) if k == kind and any(_near(places, at) for at in seen)]
    if names is None or isinstance(names, tuple) and not lines:
        own = saved[1][0] == drawcopyplaces.MARK
        return "gone" if not own and persistrefs.digits_changed(saved[1], owner) else None
    if len({p for _n, p in lines}) != 1:
        return "gone"                           # not drawn in this view now, or not to be told from another of its copy
    return sub if here == lines[0][1] else lines[0][0]
