"""Fillet/Chamfer edges decoded from SOLIDWORKS' own edge references (filletedges r1).

A SOLIDWORKS Fillet stores each picked edge as a path of components {source feature id, stamp,
local id}; a 4-component path reads [face A, face B, end face C, end face D]. The faces of the
stored Parasolid body carry the attribute FACE_ID_2001 = (type, source, stamp, 0, local, ...),
so a component names stored faces. Those are matched to faces of our shape before the fillet
(points of our face lie on the stored surface), and the edge is the one our A and B faces share
whose ends touch C and D. A component whose face a later feature merged away is solved by the
consensus of the feature's other references.

Only used when the switch is on (param Mod/FreeWorks FilletDecodedEdges, env
FW_FILLET_DECODED_EDGES; default off). The rebuilder trial-builds the decoded set first; it is
kept only if it scores at least as well as the other candidates, so it cannot make a part worse.
Pure reading: no files written, no processes started.
"""

import os

_CACHE = {}


def enabled():
    env = os.environ.get("FW_FILLET_DECODED_EDGES")
    if env is not None:
        return env == "1"
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FilletDecodedEdges", False)
    except Exception:
        return False


def _key(t):
    while t and t[0] == 65 and len(t) > 8:          # shell wrapper: (65, shell, stamp, 0, <inner id>)
        t = t[4:]
    if len(t) < 5:
        return None
    return (t[1], t[2], t[4])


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
        for node in g.nodes.values():
            if node.name != "ATTRIBUTE":
                continue
            try:
                d = g[node["definition"]]
                if g[d["identifier"]]["string"] != "FACE_ID_2001":
                    continue
                refs = [x for x in node["fields"] if x]
                k = _key(tuple(g[refs[0]]["values"]))
            except Exception:
                continue
            if k is not None:
                self.by_key.setdefault(k, []).append(node["owner"])
        self._faces = {}

    def faces(self, key):
        out = []
        for idx in self.by_key.get(key, ()):
            if idx not in self._faces:
                try:
                    self._faces[idx] = self.builder.face_shape(self.graph[idx])
                except Exception:
                    self._faces[idx] = None
            if self._faces[idx] is not None:
                out.append(self._faces[idx])
        return out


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


def _on_surface(face, stored_face, tol=1e-3):
    u0, u1, v0, v1 = face.ParameterRange
    pts = []
    for a, b in ((.5, .5), (.3, .6), (.7, .4), (.2, .2), (.8, .8)):
        p = face.valueAt(u0 + a * (u1 - u0), v0 + b * (v1 - v0))
        if face.isInside(p, 1e-6, True):
            pts.append(p)
    if not pts:
        pts = [face.CenterOfMass]
    s = stored_face.Surface
    for p in pts:
        try:
            q = s.value(*s.parameter(p))
        except Exception:
            return False
        if (q - p).Length > tol:
            return False
    return True


def decode(shape, path, edge_paths, want=None):
    """Edge names ("EdgeN" of shape) for the edge paths (4 or more components), or None when not
    every path gives exactly one edge. edge_paths: [[(source, stamp, local), ...], ...]."""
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

    def ours(key):
        if key not in match:
            sfs = stored.faces(key)
            match[key] = {i for i, f in enumerate(faces) if any(_on_surface(f, s) for s in sfs)} if sfs else None
        return match[key]

    def touches(v, fset):
        return any(any(v.isSame(w) for w in face_verts[f]) for f in fset)

    def ends_ok(ei, C, D):
        vs = edges[ei].Vertexes
        if len(vs) < 2:
            return True
        ok1 = (not C or touches(vs[0], C)) and (not D or touches(vs[1], D))
        ok2 = (not C or touches(vs[1], C)) and (not D or touches(vs[0], D))
        return ok1 or ok2

    def candidates(p):
        A, B = ours(p[0]), ours(p[1])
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
        return {e for e in cand if ends_ok(e, C, D)}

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
                sets.append({f for e in qc for f in edge_faces.get(e, ()) if f not in known})
            common = set.intersection(*sets) if sets else set()
            match[k] = common if len(common) == 1 else set()
    picked = []
    alls = [candidates(p) for p in paths]
    if (want and os.environ.get("FW_DECODE_COPIES", "1") != "0" and all(alls)
            and any(len(c) != 1 for c in alls) and len(set().union(*alls)) == want):
        # decodecopies: the stored face ids name several faces (mirror/pattern copies share them: CrutchPart1
        # Fillet3, 12 references, each fits two edges, one per copy); when every reference fits some edges and
        # together they are exactly as many edges as SOLIDWORKS says the fillet has, all of them are taken
        return ["Edge%d" % (e + 1) for e in sorted(set().union(*alls))]
    for cand in alls:
        cand = set(cand)
        if len(cand) != 1:
            return None
        picked.append(cand.pop())
    # r4: two references may name one edge in different ways (PhoneStand Fillet1: 24 references, 22 edges)
    return ["Edge%d" % (e + 1) for e in sorted(set(picked))]
