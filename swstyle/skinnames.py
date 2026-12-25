# SPDX-License-Identifier: LGPL-2.1-or-later
"""Names that stay for the faces, edges and corners of a Loft, Sweep, Dome or Rib.

FreeWorks builds many of these face by face, and FreeCAD then calls each face "Face1". To tell them apart it puts numbers
behind the name that it draws anew at every rebuild. A sketch on such a face, a fillet on its edge or a plane found its
element only while nothing had moved, and asked to be picked again after any change of a size.

Here each element is named after what it comes from. An edge or corner that stands where a profile, path or guide curve has
one gets the name of that one in its sketch. The rest get theirs from their named neighbours: a side face from the profile's
line it starts at, the edge between two sides from the corner. Nothing is named by its number in the solid or by its size, so
another line in the profile cannot hand a name on to another face. What cannot be told apart in this way is named after its
place: a pick there still asks to be picked again when it moves.

A Dome and a Rib know what each of their faces is (the dome itself, the wall over a line of the face, the rib's two sides), so
there the faces are named first, and the edges and corners after the faces that meet in them (put_faces).
"""
import math
import re
import zlib

import FreeCAD as App
import Part

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


CHANCE = re.compile(r";D[0-9a-fA-F]+(;|$)")     # FreeCAD's number for an element whose name was taken
OWN = re.compile(r"[VEF][abio]?[0-9a-f]{8}")
KINDS = ("Vertex", "Edge", "Face")
NEAR = 1e-4


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("LoftSweepNames", True)


def _code(*parts):
    return "%08x" % zlib.crc32("|".join(parts).encode())


def _points(edge):
    """Its two ends and its middle."""
    a, b = edge.FirstParameter, edge.LastParameter
    middle = edge.getParameterByLength(edge.Length / 2.0) if edge.Length > NEAR else a
    return [tuple(edge.valueAt(u)) for u in (a, b, middle)]


def _same(one, other):
    (a, b, m), (c, d, n) = one, other
    return math.dist(m, n) < NEAR and (math.dist(a, c) < NEAR and math.dist(b, d) < NEAR
                                       or math.dist(a, d) < NEAR and math.dist(b, c) < NEAR)


def _places(shape):
    return {"Edge": [_points(e) for e in shape.Edges], "Vertex": [[tuple(v.Point)] for v in shape.Vertexes]}


def _lasting(shape, sub):
    """The name of a source's element, "" when it is only its number: another line in the source would change that."""
    name = shape.getElementMappedName(sub)
    return "" if not name or name == sub or CHANCE.search(name) else name


def _lying_on(line, at, but=()):
    """The tool's edges and corners that lie on line (an edge) from end to end, except the ones in but."""
    box = line.BoundBox
    x0, y0, z0 = box.XMin - NEAR, box.YMin - NEAR, box.ZMin - NEAR
    x1, y1, z1 = box.XMax + NEAR, box.YMax + NEAR, box.ZMax + NEAR
    for kind in ("Edge", "Vertex"):
        for k, points in enumerate(at[kind]):
            x, y, z = points[-1]
            if x0 < x < x1 and y0 < y < y1 and z0 < z < z1 and (kind, k) not in but \
                    and all(line.distToShape(Part.Vertex(*p))[0] < NEAR for p in points):
                yield kind, k


def _own_names(sources, at):
    """{(kind, index): name} of the tool's edges and corners that stand where a source has one, and another such dict of
    those that lie on a source's edge: a Loft splits the sides of a square to go with a triangle."""
    found, pieces = {}, {}
    for label, shape in sources:
        places = _places(shape)
        for kind, same in (("Edge", _same), ("Vertex", lambda p, q: math.dist(p[0], q[0]) < NEAR)):
            for i, place in enumerate(places[kind]):
                name = _lasting(shape, "%s%d" % (kind, i + 1))
                for k, here in enumerate(at[kind]) if name else ():
                    if same(place, here):
                        found.setdefault((kind, k), set()).add(label + "." + name)
        for i, line in enumerate(shape.Edges):
            name = _lasting(shape, "Edge%d" % (i + 1))
            for key in _lying_on(line, at, found) if name else ():
                pieces.setdefault(key, set()).add("%s.%s" % (label, name))
    return ({key: _code(*sorted(names)) for key, names in found.items()},
            {key: _code("on", *sorted(names)) for key, names in pieces.items() if key not in found})


def _beside(sources, end, off):
    """[(name, edge)] of an end profile that was grown or shrunk by off: each edge of it runs beside the line it is
    made from."""
    out = []
    for edge in end.Edges:
        at = App.Vector(*_points(edge)[2])
        along = edge.tangentAt(edge.Curve.parameter(at))
        found = set()
        for label, shape in sources:
            for i, line in enumerate(shape.Edges):
                name = _lasting(shape, "Edge%d" % (i + 1))
                if not name:
                    continue
                gap, pairs, _info = line.distToShape(Part.Vertex(at))
                if abs(gap - abs(off)) < NEAR and line.tangentAt(line.Curve.parameter(pairs[0][0])).cross(along).Length < 1e-3:
                    found.add(label + "." + name)
        if len(found) == 1:
            out.append((found.pop(), edge))
    return out


def _neighbours(shape):
    """{(kind, index): the elements next to it}: a face's edges, an edge's corners and faces, a corner's edges."""
    index = {kind: {e.hashCode(): i for i, e in enumerate(getattr(shape, many))}
             for kind, many in (("Vertex", "Vertexes"), ("Edge", "Edges"))}
    beside = {(kind, i): set() for kind, n in zip(KINDS, (len(shape.Vertexes), len(shape.Edges), len(shape.Faces)))
              for i in range(n)}
    for kind, many, lower, below in (("Edge", shape.Edges, "Vertex", "Vertexes"), ("Face", shape.Faces, "Edge", "Edges")):
        for i, element in enumerate(many):
            for part in getattr(element, below):
                k = index[lower].get(part.hashCode())
                if k is not None:
                    beside[kind, i].add((lower, k))
                    beside[lower, k].add((kind, i))
    return beside


def _single(named):
    """named without the names that more than one element of a kind has."""
    count = {}
    for (kind, _i), name in named.items():
        count[kind, name] = count.get((kind, name), 0) + 1
    return {key: name for key, name in named.items() if count[key[0], name] == 1}


def _from_neighbours(named, beside, pieces, caps):
    """Names the elements that can be told from the ones they touch, and then the ones next to those. A name is given only
    if no other element touches the same ones. An element that is just the one left over is named after the others too: when
    they change, it could be any of them.
    The pieces of a split line come and go with the corners across from it. So what a piece ends at is named from the
    other side if it can be, and from the piece only if not."""
    # a strip between two such corners: which lines it lies along, for it changes sides when the corners pass each other
    lines = dict(pieces)
    lines.update({key: "+".join(sorted({pieces[k] for k in near if k in pieces}))
                  for key, near in beside.items() if key[0] == "Face"})
    told_by = {}
    split = False
    while True:
        known = {key: {k for k in near if k in named and k not in caps and (split or k not in pieces)}
                 for key, near in beside.items() if key not in named}
        more = {}
        for key, by in known.items():
            label = lines.get(key, "")
            if not by and not label:
                continue
            around = {x for k in by for x in beside[k]} if by else set(lines)
            like = [x for x in around if x != key and x[0] == key[0] and lines.get(x, "") == label]
            if any(known[x] >= by for x in like if x in known):
                continue
            others = [named[x] for x in like if x in told_by and told_by[x] & by == by]
            more[key] = _code("by", label, *sorted(k[0] + named[k] for k in by), "not", *sorted(others))
        if not more and split:
            return
        split = not more
        named.update(more)
        told_by.update({key: known[key] for key in more})


def names(shape, sources, ends=(), off=0.0, rows=()):
    """{(kind, index): (name, whether it stays when the size changes)} for all elements of shape."""
    at = _places(shape)
    beside = _neighbours(shape)
    own, pieces = _own_names(sources, at)
    for end in ends if abs(off) > NEAR else ():
        for name, edge in _beside(sources, end, off):
            place = _points(edge)
            own.update({("Edge", k): _code(name) for k, here in enumerate(at["Edge"]) if _same(here, place)})
    for side, row, width, stands in rows:
        for end, corner in stands:
            found = {label + "." + _lasting(source, "Vertex%d" % (i + 1)) for label, source in sources
                     for i, v in enumerate(source.Vertexes) if (v.Point - end).Length < NEAR}
            for k, here in enumerate(at["Vertex"]) if len(found) == 1 and not min(found).endswith(".") else ():
                if math.dist(here[0], corner) < NEAR:
                    own["Vertex", k] = _code(*found, side)
        for name, edge in _beside(sources, row, width):
            place = _points(edge)
            own.update({("Edge", k): _code(name, side) for k, here in enumerate(at["Edge"]) if _same(here, place)})
    named = _single(own)
    # the flat ends: a line more in the profile leaves them the same faces
    caps = {}
    for number, end in enumerate(ends):
        if not hasattr(end, "Edges") or not end.Edges:
            continue
        lines = [_points(line) for line in end.Edges]
        rim = {("Edge", k) for k, here in enumerate(at["Edge"]) if any(_same(here, line) for line in lines)}
        if len(rim) < len(lines):               # a Loft can split them
            rim.update(key for line in end.Edges for key in _lying_on(line, at, rim) if key[0] == "Edge")
        if len(rim) == 1:                       # a circle: the only edge there
            named.setdefault(next(iter(rim)), _code("rim", str(number)))
        for key, near in beside.items():
            if key[0] == "Face" and near and near <= rim:
                caps.setdefault(key, set()).add(_code("end", str(number)))
    named.update(_single({key: next(iter(c)) for key, c in caps.items() if len(c) == 1}))
    _from_neighbours(named, beside, pieces, caps)
    out = {key: (name, True) for key, name in named.items()}
    for key in beside:
        if key not in out:
            out[key] = (_code("at", *_where(shape, key)), False)
    return out


def _where(shape, key):
    kind, i = key
    element = getattr(shape, {"Vertex": "Vertexes", "Edge": "Edges", "Face": "Faces"}[kind])[i]
    c = element.Point if kind == "Vertex" else element.CenterOfMass
    size = 0.0 if kind == "Vertex" else element.Length if kind == "Edge" else element.Area
    return ["%.5f" % (v + 0.0) for v in (c.x, c.y, c.z, size)]


def _keeps_others(before):
    """Whether a feature was built with names of FreeCAD's that stay, by a version without this file: they are kept, for
    what stands on it. before: the shape it added or cut at the last rebuild."""
    known = before.ElementMap if before is not None and not before.isNull() else {}
    return bool(known) and not any(OWN.match(name) or CHANCE.search(name) for name in known)


def _free(obj, shape):
    """Whether shape, which obj is about to add or cut, takes names of this file's."""
    now = shape.ElementMap
    lasting = bool(now) and not any(CHANCE.search(name) for name in now)
    return on() and not (lasting and (any(OWN.match(name) for name in now) or _keeps_others(getattr(obj, "AddSubShape", None))))


def _write(obj, shape, named, mark=""):
    """named: {(kind, index): name} for all elements of shape."""
    own, seen = {}, set()
    for (kind, i), name in sorted(named.items()):
        name = "%s%s%s" % (kind[0], mark, _code(obj.Name, name))      # two Lofts can share a profile
        while name in seen:
            name += "x"
        seen.add(name)
        own[name] = "%s%d" % (kind, i + 1)
    shape.ElementMap = {}
    shape.ElementMap = own


def put(obj, shape, sources, ends=(), off=0.0, mark=""):
    """shape, which obj is about to add or cut, with such names. sources(obj): [(label, shape)]. ends: its end profiles,
    off: how far they are grown. mark: tells the two shapes of a wall apart."""
    try:
        if _free(obj, shape):
            _write(obj, shape, {key: name for key, (name, _stays) in names(shape, sources(obj), ends, off).items()}, mark)
    except Exception as _fw_err:
        _fw_log("skinnames.py:put", _fw_err)
    return shape


def put_wall(obj, shape, sources, ends, rows, older):
    """put() for the wall of open profiles. ends: the outlines of the wall. rows: [(side, its lines on that side, how far
    they are from the profile, [(an end of the profile, the corner beside it)])]. older: the open profiles at its ends;
    builds up to 0.6.0 named such a wall after them alone, and one of theirs keeps its names, for what stands on it."""
    try:
        if _free(obj, shape):
            before = getattr(obj, "AddSubShape", None)
            before = before.ElementMap if before is not None and not before.isNull() else {}
            told = []
            for found in (names(shape, sources(obj), ends, rows=rows), names(shape, sources(obj), older) if before else {}):
                found = {key: name for key, (name, _stays) in found.items()}
                told.append((sum(k[0][0] + _code(obj.Name, name) in before for k, name in found.items()), found))
            _write(obj, shape, max(told, key=lambda one: one[0])[1])
    except Exception as _fw_err:
        _fw_log("skinnames.py:put_wall", _fw_err)
    return shape


def _by_faces(shape, labels):
    """{(kind, index): name} for all elements of shape after labels, {face index: what the face is}. An edge is told by
    the faces beside it, where that is not enough by those at its ends too; a corner by the faces around it. What two
    share is no name, and an element beside a face without one has none either: it is named after its place."""
    beside = _neighbours(shape)
    named = _single({("Face", i): label for i, label in labels.items() if label})
    around = {key: {f for e in near if e[0] == "Edge" for f in beside[e] if f[0] == "Face"} if key[0] == "Vertex"
              else {f for f in near if f[0] == "Face"} for key, near in beside.items() if key[0] != "Face"}

    def told(faces):
        return "+".join(sorted(named[f] for f in faces)) if all(f in named for f in faces) else None

    first = {key: told(faces) for key, faces in around.items()}
    out = _single({key: name for key, name in first.items() if name})
    more = {}
    for key, name in first.items():
        if name and key not in out:
            ends = [told(around[v] - around[key]) for v in beside[key] if v[0] == "Vertex"]
            if None not in ends:
                more[key] = name + "|" + "|".join(sorted(ends))
    out.update(_single(more))
    out.update(named)
    for key in beside:
        if key not in out:
            out[key] = _code("at", *_where(shape, key))
    return out


def put_faces(obj, shape, labels):
    """shape, which obj is about to add or cut, with names after what its faces are. labels(): {face index: label}, or
    None to leave it the names it has."""
    try:
        told = labels() if _free(obj, shape) else None
        if told is not None:
            _write(obj, shape, _by_faces(shape, told))
    except Exception as _fw_err:
        _fw_log("skinnames.py:put_faces", _fw_err)
    return shape


def element_name(shape, sub):
    """The name of an element of an earlier feature or a sketch, "" when it has none that stays."""
    return _lasting(shape, sub)


def inner_point(face):
    """A point on the face, not at its rim."""
    points, triangles = face.tessellate(max(face.BoundBox.DiagonalLength * 0.01, 1e-3))
    middle = max(((points[a], points[b], points[c]) for a, b, c in triangles),
                 key=lambda t: (t[1] - t[0]).cross(t[2] - t[0]).Length)
    middle = (middle[0] + middle[1] + middle[2]) * (1.0 / 3.0)
    return face.Surface.value(*face.Surface.parameter(middle))


def face_under(shape, point, tol=1e-6):
    """The one face of shape with this point on it, by its index; None without one or between two."""
    probe = Part.Vertex(point)
    found = []
    for i, face in enumerate(shape.Faces):
        box = face.BoundBox
        box.enlarge(tol)
        if box.isInside(point) and face.distToShape(probe)[0] < tol:
            found.append(i)
    return found[0] if len(found) == 1 else None
