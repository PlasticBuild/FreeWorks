# SPDX-License-Identifier: LGPL-2.1-or-later
"""Picks kept as points follow their faces and edges, as SolidWorks' references do.

Sheet metal features (Unfold, Rip, Closed Corner, Corner Relief, Gusset, Vent, pressed forms...) keep each
pick as a point on the part (a point on the fixed face, in a bend's material, on an edge to rip, on a face
to extend) and some the face's direction there. An edit before the
feature that moves the face or edge (a longer base flange moves the flanges on its far edges) leaves
the point off the part: the feature then failed ("a picked edge is gone") or unfolded with another
face fixed. So each point is also kept as a link to its face or edge (FW<prop>Refs, a hidden link
FreeCAD renames with the part), with where on it the point sat (FW<prop>At: the points as linked;
FW<prop>Where: how far along the edge, or how deep under the face). follow() puts each point back on
its face or edge as they are now, before the feature is built. A change of the points themselves (a
new pick) links them again, and so does a link FreeCAD has lost (an earlier step suppressed: the face is there, cut in
pieces, under another name), as long as the point is still on a face or edge. follow_made() does the same for a point that is on no face, such as the corner
where two bends would meet: it is kept by the faces it is made from.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


import weakref

import FreeCAD as App
import Part

from . import picksgeo, picktrail

TOL = 1e-4


def _props(obj, prop):
    names = ("FW%sRefs" % prop, "FW%sAt" % prop, "FW%sWhere" % prop)
    if names[0] not in obj.PropertiesList:
        obj.addProperty("App::PropertyLinkSubListGlobal", names[0], "FreeCAD", "The faces or edges of %s" % prop)
        obj.addProperty("App::PropertyVectorList", names[1], "FreeCAD", "%s when they were linked" % prop)
        obj.addProperty("App::PropertyFloatList", names[2], "FreeCAD", "Where on its face or edge each point sat")
        for n in names:
            obj.setEditorMode(n, 2)
    sides = "FW%sSides" % prop
    if sides not in obj.PropertiesList:
        # an edge's two faces: FreeCAD can lose the edge itself (a Shell made wider renames its corner
        # edges to nothing), and SolidWorks then finds the edge again where its two faces meet
        obj.addProperty("App::PropertyLinkSubListGlobal", sides, "FreeCAD", "The two faces of each edge of %s" % prop)
        obj.setEditorMode(sides, 2)
    middles = "FW%sFrom" % prop
    if middles not in obj.PropertiesList:
        obj.addProperty("App::PropertyVectorList", middles, "FreeCAD", "The middle of each point's face then")
        obj.setEditorMode(middles, 2)
    return names


def _flat(value):
    out = []
    for item in list(value or []):
        src, subs = item
        for sub in (subs if isinstance(subs, (list, tuple)) else [subs]):
            out.append((src, sub.split(".")[-1]))
    return out


def _normal(face, p):
    u, v = face.Surface.parameter(p)
    n = face.normalAt(u, v)
    return n


def _find(shape, p, kind, normal=None):
    """(element name, where) for point p on shape: kind edge (straight edges only), anyedge, vertex, face (one square
    to normal there, when given), bend."""
    vp = Part.Vertex(p)
    best = None
    if kind == "vertex":
        near = min(((v.Point - p).Length, i) for i, v in enumerate(shape.Vertexes, 1)) if shape.Vertexes else (1.0, 0)
        return ("Vertex%d" % near[1], 0.0) if near[0] < TOL else None
    if kind in ("edge", "anyedge"):
        for i, e in enumerate(shape.Edges, 1):
            if e.Degenerated or kind == "edge" and e.Curve.TypeId != "Part::GeomLine":
                continue
            d = e.distToShape(vp)[0]
            if d < TOL and (best is None or d < best[0]):
                best = (d, "Edge%d" % i, e)
        if best is None:
            return None
        e = best[2]
        try:
            t = e.Curve.parameter(p)
            lo, hi = e.FirstParameter, e.LastParameter
            where = (t - lo) / (hi - lo) if hi > lo else 0.5
        except Exception:
            where = 0.5
        return best[1], where
    for i, f in enumerate(shape.Faces, 1):
        if kind == "bend" and "Cylinder" not in f.Surface.TypeId:
            continue
        d, pts, _info = f.distToShape(vp)
        if kind == "face" and d < TOL and normal is not None and abs(_normal(f, pts[0][0]).dot(normal)) < 0.999:
            continue
        if (kind == "face" and d < TOL or kind == "bend") and (best is None or d < best[0]):
            best = (d, "Face%d" % i, f, pts[0][0])
    if best is None:
        return None
    if kind == "face":
        return best[1], 0.0
    f, q = best[2], best[3]
    return best[1], (p - q).dot(_normal(f, q))


def _sides_of(shape, edge_name):
    """The names of the two faces that meet at the edge (or [])."""
    try:
        e = shape.getElement(edge_name)
    except Exception:
        return []
    out = ["Face%d" % i for i, f in enumerate(shape.Faces, 1) if any(x.isSame(e) for x in f.Edges)]
    return out if len(out) == 2 else []


def _link_sides(obj, source, prop, kind, names):
    """Links the two faces of each picked edge."""
    if kind in ("edge", "anyedge"):
        two = [_sides_of(source.Shape, n) for n in names]
        setattr(obj, "FW%sSides" % prop,
                [(source, f) for pair in two for f in pair] if all(len(t) == 2 for t in two) else [])


def _meet(shape, a, b):
    """The name of the edge where faces a and b of shape meet now, or None."""
    try:
        fa, fb = shape.getElement(a), shape.getElement(b)
    except Exception:
        return None
    for e in fa.Edges:
        if any(e.isSame(x) for x in fb.Edges):
            k = next((i for i, x in enumerate(shape.Edges, 1) if x.isSame(e)), None)
            if k is not None:
                return "Edge%d" % k
    return None


def _again(shape, p, kind, normal, where):
    """(element name, where) for a pick whose link is lost: the face, edge or vertex that is there now. None when there
    is none, or when it could be one of several that go different ways (a corner, a shared edge)."""
    vp = Part.Vertex(p)
    if kind == "vertex":
        return _find(shape, p, kind)
    if kind == "bend":
        found = _find(shape, p, kind)
        return found if found and abs(found[1] - where) < TOL and \
            abs(shape.getElement(found[0]).distToShape(vp)[0] - abs(where)) < TOL else None
    if kind in ("edge", "anyedge"):
        here = [e for e in shape.Edges if not e.Degenerated and e.distToShape(vp)[0] < TOL]
        return _find(shape, p, kind) if len(here) == 1 else None
    here = [("Face%d" % i, _normal(f, p)) for i, f in enumerate(shape.Faces, 1) if f.distToShape(vp)[0] < TOL]
    if normal is not None:
        here = [(name, n) for name, n in here if abs(n.dot(normal)) > 0.999]
    return (here[0][0], 0.0) if here and all(n.dot(here[0][1]) > 0.999 for _name, n in here) else None


_places = weakref.WeakKeyDictionary()   # the step's Proxy -> {property: [(model, points)]}: where the picks were on the last models
_looks = weakref.WeakKeyDictionary()    # the same -> {property: [(signature, history, model size)]} of the picks when last found


def _of(kept, obj):
    """What kept has of obj. By its Proxy, which goes with its document: a file closed without saving and opened again
    must not get the picks that were not saved."""
    return kept.setdefault(obj.Proxy, {}) if obj.Proxy is not None else {}


def _model(shape):
    b = shape.BoundBox
    return (len(shape.Faces), len(shape.Edges)) + tuple(
        round(x, 5) for x in (b.XMin, b.YMin, b.ZMin, b.XMax, b.YMax, b.ZMax))


def _was(obj, prop, shape, count):
    """The points the picks had on this very model before, or None. The steps after a failed one are rebuilt once the
    edit's Undo step is closed: Undo takes the sheet back, but not the points."""
    seen = _of(_places, obj).get(prop)
    model = _model(shape) if seen else None
    return next((p for m, p in reversed(seen or []) if m == model and len(p) == count), None)


def _note(obj, prop, source, points, names):
    shape = source.Shape
    seen = _of(_places, obj).setdefault(prop, [])
    model = _model(shape)
    trails = picktrail.Trails(source, shape)
    _of(_looks, obj)[prop] = [(picksgeo.signature(shape, n), (trails.of(n) or (None,))[0], model[:2]) for n in names]
    seen[:] = [t for t in seen if t[0] != model][-7:] + [(model, [App.Vector(p) for p in points])]


def _look(obj, prop, k, count):
    """(signature, history, faces and edges of the model) of pick k when it was last found, or three times None."""
    looks = _of(_looks, obj).get(prop) or []
    return looks[k] if len(looks) == count else (None, None, None)


def _moved(source, look):
    """The name of a pick that is lost and has moved, or None: the element with its history (picktrail), when it is also
    the one clearly nearest to where the pick was, or when no step came or went in between (then a history can fit
    another piece: the model has as many faces and edges as before)."""
    sig, trail, size = look
    if not sig or not trail:
        return None
    same = picktrail.Trails(source, source.Shape).pieces(sig[0], trail)
    if len(same) == 1 and _model(source.Shape)[:2] == size:
        return same[0]
    near = picksgeo.match_near(source.Shape, sig) if same else None
    return near if near in same else None


def _runs_alike(shape, name, sig):
    """The element runs the way the pick did where that was looked at (a side wall is not the top face)."""
    if not sig or name.startswith("Vertex"):
        return True
    el = shape.getElement(name)
    if name.startswith("Face"):
        return _normal(el, sig[1]).dot(sig[2]) > 0.999
    return abs(el.tangentAt(el.Curve.parameter(sig[1])).normalize().dot(sig[2].normalize())) > 0.999


def on_face(face, old, middle=None):
    """Where a point that was at old, on a face that had its middle at middle, is in the face as it is now: at the same
    place, straight above or below it when the face moved up or down, moved along when it moved sideways, else inside
    the face anywhere."""
    for p in (old,) if middle is None else (old, old + face.CenterOfMass - middle):
        d, pts, _info = face.distToShape(Part.Vertex(p))
        # not on its rim, where another face is just as near
        if min(w.distToShape(Part.Vertex(pts[0][0]))[0] for w in face.Wires) > TOL:
            return p if d < TOL else pts[0][0]
    from .smnormalcut import inside_point
    return inside_point(face)


def _place(shape, name, kind, where, old, middle=None):
    """The point on element name of shape as it is now, or None."""
    try:
        el = shape.getElement(name)
    except Exception:
        return None
    if kind == "vertex":
        return el.Point if (el.Point - old).Length > TOL else old
    vp = Part.Vertex(old)
    if kind in ("edge", "anyedge"):
        if el.distToShape(vp)[0] < TOL:
            return old
        lo, hi = el.FirstParameter, el.LastParameter
        return el.valueAt(lo + (hi - lo) * min(max(where, 0.0), 1.0))
    if kind == "face":
        return on_face(el, old, middle)
    # bend: the point as deep under the bend face as it was
    d, pts, _info = el.distToShape(vp)
    q = pts[0][0]
    if abs(d - abs(where)) < TOL and el.isInside(q, TOL, True):
        return old
    from .smnormalcut import inside_point
    q = inside_point(el)
    return q + _normal(el, q) * where


def put(obj, prop, value, single=False):
    """Sets a point, a list of points or of texts only where it changed: a change makes the document count as modified."""
    old = [getattr(obj, prop)] if single else list(getattr(obj, prop))
    if len(old) != len(value) or any(a != b if isinstance(a, str) else (a - b).Length > 1e-9 for a, b in zip(old, value)):
        setattr(obj, prop, value[0] if single else value)


def _label(text, sub):
    """The name a pick is listed by (Face5), kept up with the part."""
    return sub if text.rstrip("0123456789") == sub.rstrip("0123456789") else text


def _faces_now(obj, shape, prop, names, points, normals, single):
    """The faces' directions at the points, as they are now."""
    faces = [shape.getElement(n) if n and not n.startswith("?") else None for n in names]
    middles = list(getattr(obj, "FW%sFrom" % prop))
    middles = middles if len(middles) == len(points) else [App.Vector()] * len(points)
    put(obj, "FW%sFrom" % prop, [f.CenterOfMass if f is not None else m for f, m in zip(faces, middles)])
    if normals:
        old = [getattr(obj, normals)] if single else list(getattr(obj, normals))
        if len(old) == len(points):
            now = [_normal(f, p) if f is not None else n for f, p, n in zip(faces, points, old)]
            put(obj, normals, [n if n.dot(o) >= 0 else n * -1 for n, o in zip(now, old)], single)


def follow(obj, source, prop, kind, normals=None, labels=None):
    """Puts the points of obj.prop (a vector or a vector list) back on their faces or edges of
    source (an object) as they are now. A zero vector (no pick) is left as it is. normals: the property with the faces'
    directions at the points, labels: the one with the names they are listed by, both kept up with them."""
    try:
        if source is None or source.Shape.isNull():
            return
        single = not isinstance(getattr(obj, prop), (list, tuple))
        points = [getattr(obj, prop)] if single else list(getattr(obj, prop))
        if single and points[0].Length < 1e-12 and not normals:
            points = []
        aims = [getattr(obj, normals)] if normals and single else list(getattr(obj, normals)) if normals else []
        aims = aims if len(aims) == len(points) else [None] * len(points)
        if normals and any(n is None or n.Length < 1e-9 for n in aims):
            points = []
        refs_name, at_name, where_name = _props(obj, prop)
        refs, at, where = _flat(getattr(obj, refs_name)), list(getattr(obj, at_name)), list(getattr(obj, where_name))
        shape = source.Shape
        same = len(at) == len(points) == len(refs) == len(where) and \
            all((a - p).Length < 1e-9 for a, p in zip(at, points)) and all(s is source for s, _n in refs)
        sides = _flat(getattr(obj, "FW%sSides" % prop))
        middles = list(getattr(obj, "FW%sFrom" % prop))
        middles = middles if len(middles) == len(points) else [None] * len(points)
        if same and points:
            new, names, was = [], [name for _s, name in refs], None
            for k, (name, p, w, m) in enumerate(zip(list(names), points, where, middles)):
                q = _place(shape, name, kind, w, p, m) if name and not name.startswith("?") else None
                if q is None and kind in ("edge", "anyedge") and len(sides) == 2 * len(points):
                    (_s1, a), (_s2, b) = sides[2 * k], sides[2 * k + 1]
                    if a and b and not a.startswith("?") and not b.startswith("?"):
                        met = _meet(shape, a, b)
                        q = _place(shape, met, kind, w, p) if met else None
                        names[k] = met if q is not None else name
                if q is None:
                    look = _look(obj, prop, k, len(points))
                    was = was or _was(obj, prop, shape, len(points)) or points
                    for spot in (p, was[k]):
                        found = _again(shape, spot, kind, aims[k], w)
                        if found and _runs_alike(shape, found[0], look[0]):
                            q, (names[k], where[k]) = spot, found
                            break
                    else:
                        moved = _moved(source, look)
                        q = _place(shape, moved, kind, w, p, m) if moved else None
                        names[k] = moved if q is not None else name
                new.append(q if q is not None else p)
            put(obj, prop, new, single)
            put(obj, at_name, new)
            if names != [name for _s, name in refs]:
                refs = [(source, name) for name in names]
                setattr(obj, refs_name, refs)
                setattr(obj, where_name, [float(w) for w in where])
                _link_sides(obj, source, prop, kind, names)
            if not any(name.startswith("?") for name in names):
                _note(obj, prop, source, new, names)
            if kind == "face":
                _faces_now(obj, shape, prop, [n for _s, n in refs], new, normals, single)
            old = [getattr(obj, labels)] if labels and single else list(getattr(obj, labels)) if labels else []
            if old and len(old) == len(new):
                put(obj, labels, [_label(t, n) if n and not n.startswith("?") else t for t, (_s, n) in zip(old, refs)],
                    single)
            return
        if same:
            return
        # new or changed picks: link them
        found = [_find(shape, p, kind, n) for p, n in zip(points, aims)]
        if not all(found):
            if getattr(obj, refs_name):
                setattr(obj, refs_name, [])
                setattr(obj, at_name, [])
                setattr(obj, where_name, [])
            return
        setattr(obj, refs_name, [(source, n) for n, _w in found])
        setattr(obj, at_name, points)
        setattr(obj, where_name, [float(w) for _n, w in found])
        if kind == "face":
            _faces_now(obj, shape, prop, [n for n, _w in found], points, None, single)
        _link_sides(obj, source, prop, kind, [n for n, _w in found])
        _note(obj, prop, source, points, [n for n, _w in found])
    except Exception as _fw_err:
        _fw_log("pointrefs.follow", _fw_err)


def restored(obj, link):
    """A part made before its picks were kept as links gets them when it is opened: link(obj) follows them once, while
    they still fit. For the others the look of each pick is taken now, as after every rebuild: when the first edit after
    opening makes FreeCAD lose a link, the pick was not found again (see _moved)."""
    try:
        if getattr(obj, "BaseFeature", None) is None and not getattr(obj, "baseObject", None):
            return
        kept = [n[2:-4] for n in obj.PropertiesList if n.startswith("FW") and n.endswith("Refs")]
        if not kept:
            link(obj)
        for prop in kept:
            refs = _flat(getattr(obj, "FW%sRefs" % prop))
            points = list(getattr(obj, "FW%sAt" % prop, []))
            if refs and len(points) == len(refs) and len({s.Name for s, _n in refs}) == 1 and \
                    not refs[0][0].Shape.isNull() and all(n and not n.startswith("?") for _s, n in refs):
                _note(obj, prop, refs[0][0], points, [n for _s, n in refs])
    except Exception as _fw_err:
        _fw_log("pointrefs.restored", _fw_err)


def follow_made(obj, source, prop, faces_of, point_of):
    """Like follow() for the points of obj.prop that are on no face themselves. faces_of(point): the names of the faces
    of source it is made from. point_of(faces, old point): the point they make now, or None."""
    try:
        if source is None or source.Shape.isNull():
            return
        points = list(getattr(obj, prop))
        refs_name, at_name, where_name = _props(obj, prop)
        refs, at, counts = _flat(getattr(obj, refs_name)), list(getattr(obj, at_name)), \
            [int(n) for n in getattr(obj, where_name)]
        if points and len(at) == len(points) == len(counts) and sum(counts) == len(refs) and \
                all((a - p).Length < 1e-9 for a, p in zip(at, points)) and all(s is source for s, _n in refs):
            new, k, groups, count = [], 0, [], len(refs)
            for p, n in zip(points, counts):
                names, k = [name for _s, name in refs[k:k + n]], k + n
                q = None
                if any(not x or x.startswith("?") for x in names):
                    first = k - n
                    names = faces_of(p) or [
                        x if x and not x.startswith("?") else _moved(source, _look(obj, prop, first + i, count)) or x
                        for i, x in enumerate(names)]       # lost: linked again where the corner is
                if not any(not x or x.startswith("?") for x in names):
                    q = point_of([source.Shape.getElement(x) for x in names], p)
                groups.append(names)
                new.append(p if q is None or (q - p).Length < 1e-6 else q)
            if [x for g in groups for x in g] != [name for _s, name in refs]:
                setattr(obj, refs_name, [(source, x) for g in groups for x in g])
                setattr(obj, where_name, [float(len(g)) for g in groups])
            put(obj, prop, new)
            put(obj, at_name, new)
            names = [x for g in groups for x in g]
            if not any(x.startswith("?") for x in names):
                _note(obj, prop, source, new, names)
            return
        made = [faces_of(p) for p in points]
        if not all(made):
            points, made = [], []
        setattr(obj, refs_name, [(source, n) for names in made for n in names])
        setattr(obj, at_name, points)
        setattr(obj, where_name, [float(len(names)) for names in made])
        if made:
            _note(obj, prop, source, points, [n for names in made for n in names])
    except Exception as _fw_err:
        _fw_log("pointrefs.follow_made", _fw_err)
