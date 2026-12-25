"""Fillet/Chamfer edges decoded from SOLIDWORKS' own edge references (filletedges r1).

A SOLIDWORKS Fillet stores each picked edge as a path of components {source feature id, stamp,
local id}; a 4-component path reads [face A, face B, end face C, end face D]. The faces of the
stored Parasolid body carry the attribute FACE_ID_2001 = (type, source, stamp, 0, local, ...),
so a component names stored faces. Those are matched to faces of our shape before the fillet
(points of our face lie on the stored surface), and the edge is the one our A and B faces share
whose ends touch C and D. The end faces of an extrusion (0 and 1) and its sides (their sketch
segments) can have the same number: the class of the name tells them apart. A component whose
face a later feature merged away is solved by the consensus of the feature's other references.

The rebuilder builds the Fillet on these edges and searches for others only when none of them can
be rounded or the solid gets worse. Param Mod/FreeWorks FilletDecodedEdges or env
FW_FILLET_DECODED_EDGES=0 turns it off. Pure reading: no files written, no processes started.
"""

import os
from collections import Counter

from .sldtree.face_names import canonical, maker_type

_CACHE = {}


def enabled():
    env = os.environ.get("FW_FILLET_DECODED_EDGES")
    if env is not None:
        return env == "1"
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletDecodedEdges", True)
    except Exception:
        return False


def _key(t):
    """((source, stamp, local), type) of a stored face id."""
    while t and t[0] == 65 and len(t) > 8:          # shell wrapper: (65, shell, stamp, 0, <inner id>)
        t = t[4:]
    if len(t) < 5:
        return None
    return (t[1], t[2], t[4]), t[0]


class _Stored:
    """FACE_ID_2001 of every stored face, and the stored faces as OCC faces (built on demand)."""

    def __init__(self, path):
        from .sldtree.container import read_streams
        from .sw2fc import partition, xt, build
        with open(path, "rb") as fh:
            _, streams = read_streams(fh.read())
        found = partition.candidates(streams)
        self.graph = xt.parse(found[0][3], binary=True)
        self.builder = build.Builder(self.graph)
        g = self.graph
        self.by_key = {}
        self.by_name = {}
        self.maker = {}
        self.sorts = None
        self.values = {}
        for node in g.nodes.values():
            if node.name != "ATTRIBUTE":
                continue
            try:
                d = g[node["definition"]]
                if g[d["identifier"]]["string"] != "FACE_ID_2001":
                    continue
                refs = [x for x in node["fields"] if x]
                values = tuple(g[refs[0]]["values"])
                k = _key(values)
                name = canonical(values)
            except Exception:
                continue
            if name is not None:
                self.by_name.setdefault(name, []).append(node["owner"])
                self.maker[node["owner"]] = maker_type(values)
            if k is not None:
                self.by_key.setdefault(k[0], []).append((node["owner"], k[1]))
                self.values[node["owner"]] = values
        self._faces = {}

    def types(self, names):
        """{class of a name: type of the stored face ids it goes with}, for the classes where only one fits: every
        name of a class has the same type, and two classes never share one."""
        fits = {}
        for name in names:
            found = {kind for _owner, kind in self.by_key.get(name[:3], ())}
            if found:
                have = fits.get(name[3])
                fits[name[3]] = found if have is None else have & found
        out = {}
        while True:
            sure = {c: next(iter(kinds)) for c, kinds in fits.items() if c not in out and len(kinds) == 1}
            if not sure:
                return out
            for c, kind in sure.items():
                if list(sure.values()).count(kind) > 1:
                    del fits[c]         # two classes with one type: not told apart, so neither is
                else:
                    out[c] = kind
                    fits = {other: kinds if other == c else kinds - {kind} for other, kinds in fits.items()}

    def learn(self, names):
        """The type of the stored ids that each class of a full name goes with, from all the names in the file: the one
        that its names with a single type have, else the only one that is left for it."""
        found = {}
        for name in names:
            kinds = {self.maker[owner] for owner in self.by_name.get(name[4:6], ())} if len(name) > 6 and not name[6] else None
            if kinds:
                found.setdefault(name[3], []).append(kinds)
        out = {}
        for kind, sets in found.items():
            clear = Counter(next(iter(kinds)) for kinds in sets if len(kinds) == 1).most_common(2)
            if clear and (len(clear) == 1 or clear[0][1] > 4 * clear[1][1]):
                out[kind] = clear[0][0]
        while True:
            left = {kind: set.intersection(*sets) - set(out.values()) for kind, sets in found.items() if kind not in out}
            once = Counter(next(iter(kinds)) for kinds in left.values() if len(kinds) == 1)
            sure = {kind: next(iter(kinds)) for kind, kinds in left.items() if len(kinds) == 1 and once[next(iter(kinds))] == 1}
            if not sure:
                break
            out.update(sure)
        self.sorts = out

    def named(self, kind, hops, numbers, runs_on):
        """The stored faces with this full name (sldtree/face_names.py). runs_on: more numbers follow than the name has.
        The inner and the outer wall of a thin extrusion share a name (Piston Pin: types 74 and 78), only the class of the
        name (kind) tells them apart: None when it does not."""
        hops, numbers = tuple(tuple(hop) for hop in hops), tuple(numbers)
        fits = [] if runs_on else [(hops, numbers)] if (hops, numbers) in self.by_name else []
        if not fits and (runs_on or len(hops) > 1):
            # (AX108B: two zeros behind the numbers of a mirrored face)
            fits = [name for name in self.by_name if name[0] == hops and numbers[:len(name[1])] == name[1]
                    and (runs_on or not any(numbers[len(name[1]):]))]
            fits = fits if len(fits) == 1 else []
        if not fits and not runs_on:        # a later Shell or pattern has put its own name around this one
            fits = [name for name in self.by_name if len(name[0]) > len(hops) and name[0][-len(hops):] == hops
                    and name[1][:len(numbers)] == numbers]
        owners = [owner for name in fits for owner in self.by_name[name]]
        if len({self.maker[owner] for owner in owners}) > 1:
            sort = (self.sorts or {}).get(kind)
            if sort is None:
                return None
            owners = [owner for owner in owners if self.maker[owner] == sort]
        return [self.shape(owner) for owner in owners if self.shape(owner) is not None]

    def faces(self, key, kind=None):
        out = []
        for idx, own in self.by_key.get(key[:3], ()):
            if kind is not None and own != kind:
                continue
            if self.shape(idx) is not None:
                out.append(self.shape(idx))
        return out

    def shape(self, idx):
        """The stored face as an OCC face, or None."""
        if idx not in self._faces:
            try:
                self._faces[idx] = self.builder.face_shape(self.graph[idx])
            except Exception:
                self._faces[idx] = None
        return self._faces[idx]


def _stored(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    tag = (path, st.st_mtime, st.st_size)
    if tag not in _CACHE:
        _CACHE.clear()
        try:
            _CACHE[tag] = _Stored(path)
        except Exception:
            _CACHE[tag] = None
    return _CACHE[tag]


_ELEMENTARY = ("Plane", "Cylinder", "Cone", "Sphere", "Toroid")


def _on_surface(face, stored_face, tol=1e-3):
    s = stored_face.Surface
    kinds = {type(face.Surface).__name__, type(s).__name__}
    if len(kinds) == 2 and kinds.issubset(_ELEMENTARY):
        return False        # a plane with one point to compare can touch a cylinder just there (cylindrical trunnion)
    u0, u1, v0, v1 = face.ParameterRange
    pts = []
    for a, b in ((.5, .5), (.3, .6), (.7, .4), (.2, .2), (.8, .8)):
        p = face.valueAt(u0 + a * (u1 - u0), v0 + b * (v1 - v0))
        if face.isInside(p, 1e-6, True):
            pts.append(p)
    if not pts:
        pts = [face.CenterOfMass]
    for p in pts:
        try:
            q = s.value(*s.parameter(p))
        except Exception:
            return False
        if (q - p).Length > tol:
            return False
    return True


def decode(shape, path, edge_paths, want=None, names=(), doubtful=None, made=None, drafted=None):
    """Edge names ("EdgeN" of shape) for the edge paths (4 or more components), or None when not
    every path gives exactly one edge. edge_paths: [[(source, stamp, local, class of the name), ...], ...].
    names: the full names in all the paths of the file.
    made: tells for a name which faces of shape it means by the feature that made them (named_faces.py), a set of
    indexes; asked where the stored body has no such face, or none of ours lies on it.
    drafted: the same for a wall that a Parting Line draft has turned into several faces; asked first, because the stored
    body often has the name on one of them only.
    doubtful: a list. The edges that are sure are then returned although some paths don't give one, and the list gets the
    edges that each of those paths can mean, [] when there is none: [[(EdgeN and its further pieces), ...], ...]."""
    # a component has the full name behind the first four when the file gives it: (..., hops, numbers, whether they run on)
    if not path or not edge_paths:
        return None
    paths = [[tuple(c) for c in p] for p in edge_paths]
    # r4: the same edge named twice counts once; a path longer than 4 names more end faces
    paths = [p for i, p in enumerate(paths) if p not in paths[:i]]
    if any(len(p) < 4 for p in paths):
        return None
    stored = _stored(path)
    if stored is None:
        return None
    if stored.sorts is None:
        stored.learn(names)
    faces = shape.Faces
    edges = shape.Edges
    # filletedges r3: one pass, keyed on hashCode with an isSame check (review F1: was faces x edges)
    by_hash = {}
    for ei, x in enumerate(edges):
        by_hash.setdefault(x.hashCode(), []).append(ei)
    edge_faces = {}
    for fi, face in enumerate(faces):
        for e in face.Edges:
            for ei in by_hash.get(e.hashCode(), ()):
                if edges[ei].isSame(e):
                    edge_faces.setdefault(ei, set()).add(fi)
                    break
    face_verts = [f.Vertexes for f in faces]

    match = {}
    unclear = set()
    types = stored.types({k for p in paths for k in p if len(k) == 4})

    def ours(key):
        if key not in match and drafted is not None and drafted(key):
            match[key] = drafted(key)
        if key not in match:
            sfs = stored.named(*key[3:]) if len(key) > 4 else stored.faces(key, types.get(key[3]) if len(key) > 3 else None)
            if sfs is None:
                unclear.add(key)
            match[key] = {i for i, f in enumerate(faces) if any(_on_surface(f, s) for s in sfs)} if sfs else None
            if not match[key] and made is not None:
                match[key] = made(key) or match[key]
                if match[key]:
                    unclear.discard(key)
        return match[key]

    def touches(v, fset):
        return any(any(v.isSame(w) for w in face_verts[f]) for f in fset or ())

    def ends_ok(ei, C, D):
        vs = edges[ei].Vertexes
        if len(vs) < 2:
            return True
        ok1 = (not C or touches(vs[0], C)) and (not D or touches(vs[1], D))
        ok2 = (not C or touches(vs[1], C)) and (not D or touches(vs[0], D))
        return ok1 or ok2

    def chains(cand):
        """[(edges, its two end points)] of the open chains these edges make: our shape has an edge in pieces where the
        round face beside it starts and ends."""
        left, out = sorted(cand), []
        while left:
            chain, ends = [left.pop(0)], []
            for v in edges[chain[0]].Vertexes:
                while True:
                    more = [e for e in left if any(v.isSame(w) for w in edges[e].Vertexes)]
                    if len(more) != 1:
                        break
                    left.remove(more[0])
                    chain.append(more[0])
                    other = [w for w in edges[more[0]].Vertexes if not w.isSame(v)]
                    if len(other) != 1:
                        break
                    v = other[0]
                ends.append(v)
            if len(chain) > 1 and len(ends) == 2 and not ends[0].isSame(ends[1]):
                out.append((tuple(sorted(chain)), ends))
        return out

    def candidates(p):
        """The edges a reference can mean, each as the tuple of its pieces."""
        A, B = ours(p[0]), ours(p[1])
        if unclear.intersection(p[:2]):
            return set()
        if len(p) == 4:
            C, D = ours(p[2]), ours(p[3])
        else:   # r4: either end may touch any of the faces named after the first two
            C = D = set().union(*[ours(k) or set() for k in p[2:]])
        if A and B:
            cand = {e for e, fs in edge_faces.items() if fs & A and fs & B}
        elif A or B:
            cand = {e for e, fs in edge_faces.items() if fs & (A or B)}
        else:
            return set()
        whole = {(e,) for e in cand if ends_ok(e, C, D)}
        whole = whole or {chain for chain, ends in chains(cand)
                          if (touches(ends[0], C) and touches(ends[1], D)) or (touches(ends[0], D) and touches(ends[1], C))}
        # the only edge between the two faces needs no end faces to tell it from others (AX108A Fillet1: the end of a
        # rib lies a little differently)
        return whole or ({(e,) for e in cand} if A and B and len(cand) == 1 else set())

    rows = [(p, candidates(p)) for p in paths]
    # a face a later feature merged away: the face every reference naming it can use
    for p, cand in rows:
        for k in p:
            if match.get(k):
                continue
            sets = []
            for q, qc in rows:
                if k not in q:
                    continue
                known = set().union(*[match[x] for x in q if match.get(x)])
                sets.append({f for chain in qc for e in chain for f in edge_faces.get(e, ()) if f not in known})
            common = set.intersection(*sets) if sets else set()
            match[k] = common if len(common) == 1 else set()
    alls = [candidates(p) for p in paths]
    every = {e for cand in alls for chain in cand for e in chain}
    if (want and os.environ.get("FW_DECODE_COPIES", "1") != "0" and all(alls)
            and any(len(c) != 1 for c in alls) and len(every) == want):
        # decodecopies: the stored face ids name several faces (mirror/pattern copies share them: CrutchPart1
        # Fillet3, 12 references, each fits two edges, one per copy); when every reference fits some edges and
        # together they are exactly as many edges as SOLIDWORKS says the fillet has, all of them are taken
        return ["Edge%d" % (e + 1) for e in sorted(every)]
    alike = {}
    for cand in alls:
        alike.setdefault(frozenset(cand), []).append(cand)
    # as many references as edges they all fit: one each (two edges between the same faces, named with their end
    # faces the other way round)
    unsure = [cand for cand, references in alike.items() if len(cand) != 1 and len(cand) != len(references)]
    if unsure:
        every = {e for cand in alike if cand not in unsure for chain in cand for e in chain}
        # as many references as edges that no other reference means: one each as well
        for cand in list(unsure):
            left = {chain for chain in cand if not every.intersection(chain)}
            if len(left) == len(alike[cand]) and all(not left & other for other in unsure if other is not cand):
                unsure.remove(cand)
                every |= {e for chain in left for e in chain}
        if unsure and doubtful is None or not every:
            return None
        for cand in unsure:
            free = [tuple("Edge%d" % (e + 1) for e in chain) for chain in sorted(cand) if not every.intersection(chain)]
            doubtful.extend(free for _reference in alike[cand])
    # r4: two references may name one edge in different ways (PhoneStand Fillet1: 24 references, 22 edges)
    return ["Edge%d" % (e + 1) for e in sorted(every)]
