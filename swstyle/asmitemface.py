# SPDX-License-Identifier: LGPL-2.1-or-later
"""The edges and faces an assembly Fillet, Chamfer, Weld Bead or Belt/Chain was put on, and the face or vertex a hole of
the Hole Wizard goes up to, stay the ones the user picked when their part changes.

These features know an edge by a point of it in its component ("Component|x,y,z"). When the part got thicker, that point
lay on no edge any more: the fillet was gone, without a word. So each point keeps what edge, face or vertex of its part
it was put on (known as for the mates on a cut component), and where on it. Before each rebuild the point goes to its
place on that edge as it is now. A change and its Undo give the very same point. What is gone is told (Lost)."""
import json

import FreeCAD as App

from . import asmcore as ac
from . import asmholeface as hole

# {the item as it is now: {"what": "Edge", "Face" or "Vertex", "was": the item as it was picked,
#   "pick": the part's names of it with their history, "at": how far along the edge the point is, 0 to 1 (an edge only)}}
# An edge that a cut or hole of the assembly made ("cut": [the feature, which of its holes]) has none in the part. It has
#   "frame": where that hole was, "q": where the point was in the assembly, "pick": the part's face the edge is on, if any
PROP = "FwAsmItems"
LISTS = ("Edges", "WeldFrom", "WeldTo", "Members")
PLAIN = ("UpToRef", "UpToRef2", "FromRef")
TEXTS = ("WeldSettings", "Spec", "SeriesLast", "SeriesMiddle")
NEAR = 1e-5         # mm: how far from its edge a point is still taken for one of it (asmfeature.edges_at)
_LEARNT = {}        # (document, feature, its ID) -> (what PROP was then, as PROP): not written yet
_fw_log = hole._fw_log


def _json(feat, prop):
    try:
        return json.loads(getattr(feat, prop, "") or "null")
    except ValueError:
        return None


def _items(feat):
    """{item: "Edge", "Face" or "Vertex"} of all the points the feature has."""
    from . import asmfeature as af
    kind = getattr(feat, af.FEATURE_PROP)
    out = {}
    if kind in af.EDGE_KINDS:
        corner = kind == "Chamfer" and getattr(feat, "ChamferType", "") == "Vertex"
        out.update(dict.fromkeys(feat.Edges, "Vertex" if corner else "Edge"))
    elif kind == "Weld":
        out.update(dict.fromkeys(list(feat.WeldFrom) + list(feat.WeldTo), "Face"))
        for path in (_json(feat, "WeldSettings") or {}).get("paths") or []:
            out.update(dict.fromkeys(list(path.get("from") or []) + list(path.get("to") or []), "Face"))
            out.update(dict.fromkeys(path.get("edges") or [], "Edge"))
    elif kind == "Belt":
        out.update(dict.fromkeys(feat.Members, "Face"))
    elif kind == "Extrude":
        from . import asmcutends
        out.update(asmcutends.items(feat))
    elif kind in ("Wizard", "Series"):
        for spec in (_json(feat, "Spec"), _json(feat, "SeriesLast")):
            if isinstance(spec, dict) and spec.get("end_ref") and spec.get("end") in af.UP_TO:
                out[spec["end_ref"]] = "Vertex" if spec["end"] == "Up To Vertex" else "Face"
    return {item: what for item, what in out.items() if _split(item)}


def _split(item):
    """(component's name, the point in its axes), or None"""
    name, _bar, xyz = item.partition("|")
    try:
        x, y, z = (float(v) for v in xyz.split(","))
    except ValueError:
        return None
    return name, App.Vector(x, y, z)


def _join(name, p):
    return "%s|%.9g,%.9g,%.9g" % (name, p.x + 0.0, p.y + 0.0, p.z + 0.0)


def _features(asm):
    from . import asmfeature as af
    return [f for f in af.features(asm) if _items(f)]


def _key(feat):
    return feat.Document.Name, feat.Name, feat.ID


def _kept(feat, items):
    was, kept = _LEARNT.get(_key(feat), (None, None))
    if was != getattr(feat, PROP, ""):          # (Undo and Redo bring back another one)
        kept = _json(feat, PROP) or {}
    return {item: k for item, k in kept.items() if items.get(item) == k["what"]}


# ------------------------------------------------------------------------------------------------ which one it is
def _component(asm, name):
    return next((c for c in ac.components(asm) if c.Name == name), None)


def _learn(asm, feat, item, what, shapes):
    """What is to be kept of an item, or None: it is on nothing that can be told."""
    import Part
    from . import asmfeature as af
    name, p = _split(item)
    comp = _component(asm, name)
    own = hole._part(comp) if comp is not None else None
    if own is None:
        return None
    if name not in shapes:
        shapes[name] = af._local(own)
    shape, vertex = shapes[name], Part.Vertex(p)
    n = _number(shape, what, p, vertex)
    if n is None:
        return _learn_rim(asm, feat, item, comp, own, shape) if what == "Edge" else None
    names = af._by_body(af._in_bodies(own), shape, ["%s%d" % (what, n + 1)])
    out = {"what": what, "pick": [names, af._history(comp, own, shape, names)], "was": item}
    if what == "Edge":
        edge = shape.Edges[n]
        first, last = edge.ParameterRange
        out["at"] = (edge.Curve.parameter(p) - first) / (last - first)
    return out


def _number(shape, what, p, vertex):
    """Which edge, face or vertex of the shape the point is on, from 0, or None."""
    all_ = getattr(shape, {"Edge": "Edges", "Face": "Faces", "Vertex": "Vertexes"}[what])
    near = [(d, i) for i, d in enumerate(el.distToShape(vertex)[0] if _by(el, p) else 1.0 for el in all_) if d < NEAR]
    if what == "Edge" and len(near) > 1:
        from . import asmfeature as af
        near = [(d, i) for d, i in near if not af._ends_at(all_[i], p, NEAR)] or near
    return min(near)[1] if near else None


# ------------------------------------------------------------------------------ the edge of a hole of the assembly
def _frames(feat):
    """[where the cut is]: one for each of its holes, or the sketch's. None for a pattern of cuts."""
    from . import asmfeature as af, asmfpattern
    kind = getattr(feat, af.FEATURE_PROP)
    if asmfpattern.is_pattern(feat):
        return []
    if kind in hole.start.KINDS:
        return [App.Placement(p, App.Rotation(App.Vector(0, 0, 1), n)) for p, n in hole._holes(feat)]
    profile = getattr(feat, "Profile", None)
    return [profile.getGlobalPlacement()] if profile is not None else []


def _tools(asm, feat, comp):
    from . import asmfeature as af
    if getattr(feat, af.FEATURE_PROP) == "Series":
        return [solid for c, solid in af.series_tools(feat, asm) if c == comp]
    solid = af.tool(feat, asm)
    return [solid] if solid is not None else []


def _learn_rim(asm, feat, item, comp, own, shape):
    """The edge lies on the wall or the floor of a cut that was made before this feature."""
    import Part
    from . import asmfeature as af
    p = _split(item)[1]
    q = comp.Placement.multVec(p)
    vertex = Part.Vertex(q)
    for cut in af.features(asm):
        if cut is feat:
            return None
        frames = [] if af.is_suppressed(cut) else _frames(cut)
        if not frames or not any(_by(s, q) and min(f.distToShape(vertex)[0] for f in s.Faces) < NEAR
                                 for s in _tools(asm, cut, comp)):
            continue
        n = min(range(len(frames)), key=lambda i: frames[i].inverse().multVec(q).cross(App.Vector(0, 0, 1)).Length)
        out = {"what": "Edge", "was": item, "cut": [cut.Name, n], "frame": list(frames[n].toMatrix().A), "q": list(q),
               "pick": None}
        i = _number(shape, "Face", p, Part.Vertex(p))
        if i is not None:
            names = af._by_body(af._in_bodies(own), shape, ["Face%d" % (i + 1)])
            out["pick"] = [names, af._history(comp, own, shape, names)]
        return out
    return None


def _rim_now(asm, kept, comp):
    """The point on that edge as the cut and the part's face are now, in the component's axes, or None."""
    import Part
    cut = asm.Document.getObject(kept["cut"][0])
    frames = _frames(cut) if cut is not None else []
    if kept["cut"][1] >= len(frames):
        return None
    moved = frames[kept["cut"][1]].multiply(App.Placement(App.Matrix(*kept["frame"])).inverse())
    back = comp.Placement.inverse()
    q, way = back.multVec(moved.multVec(App.Vector(*kept["q"]))), back.Rotation.multVec(
        frames[kept["cut"][1]].Rotation.multVec(App.Vector(0, 0, 1)))
    walls = [face for solid in _tools(asm, cut, comp) for face in solid.transformed(back.toMatrix()).Faces]
    if kept["pick"] is None:
        edges = [e for face in walls for e in face.Edges]
    else:
        face = _element(comp, kept["pick"])
        if face is None:
            return None
        if face.Surface.TypeId == "Part::GeomPlane" and abs(face.normalAt(0, 0).dot(way)) > 1e-3:
            normal = face.normalAt(0, 0)
            q = q + way * ((face.Surface.Position - q).dot(normal) / way.dot(normal))      # along the hole, onto the face
        edges = [e for wall in walls for e in wall.section(face).Edges if e.Length > 1e-6]
    if not edges:
        return None
    return min((e.distToShape(Part.Vertex(q)) for e in edges), key=lambda d: d[0])[1][0][0]


def _by(el, p):
    box = App.BoundBox(el.BoundBox)
    box.enlarge(NEAR)
    return box.isInside(p)


# ------------------------------------------------------------------------------------------------ where it is now
def _element(comp, pick):
    from . import asmfeature as af
    own = hole._part(comp)
    names = af._names_on(own, pick) if own is not None else None
    if not names:
        return None
    el = af._in_part(own, names[0])
    return el if el is not None else af._local(own).getElement(names[0])


def _now(asm, item, kept):
    """The item on its edge, face or vertex as that is now, or None: it is gone."""
    import Part
    name, p = _split(kept["was"])
    comp = _component(asm, name)
    if comp is not None and "cut" in kept:
        q = _rim_now(asm, kept, comp)
        return None if q is None else item if (q - _split(item)[1]).Length < NEAR / 10 else _join(name, q)
    el = _element(comp, kept["pick"]) if comp is not None else None
    if el is None:
        return None
    if el.ShapeType == "Vertex":
        q = el.Point
    elif el.ShapeType == "Edge":
        first, last = el.ParameterRange
        q = el.Curve.value(first + (last - first) * min(1.0, max(0.0, kept["at"])))
    else:
        q = _on(el, p)
        if q is None:
            from . import asmweld
            q = asmweld.on_face(el)
    if (q - _split(item)[1]).Length < 1e-7:
        return item
    return _join(name, q)


def _on(face, p):
    """p brought onto the face straight, when it is inside its edges there."""
    q = face.Surface.value(*face.Surface.parameter(p))
    return q if face.isInside(q, 1e-6, False) else None


def place(asm):
    """Before the cuts are made again: every point goes to where its edge, face or vertex is now."""
    from . import asmcutsketch
    for feat in _features(asm):
        try:
            items = _items(feat)
            kept = _kept(feat, items)
            new = {item: now for item, now in ((i, _now(asm, i, k)) for i, k in kept.items()) if now and now != item}
            if new and len(set(new.values()) | (set(items) - set(new))) == len(items):
                kept = {new.get(item, item): k for item, k in kept.items()}
                asmcutsketch._settled(feat, lambda f=feat, n=new, k=kept: (_replace(f, n), _write(f, k)))
        except Exception as err:
            _fw_log("asmitemface place", err)


def _replace(feat, new):
    for prop in LISTS:
        old = list(getattr(feat, prop, None) or [])
        if any(item in new for item in old):
            setattr(feat, prop, [new.get(item, item) for item in old])
    for prop in PLAIN:
        if getattr(feat, prop, "") in new:
            setattr(feat, prop, new[getattr(feat, prop)])
    for prop in TEXTS:
        old = _json(feat, prop)
        if old is not None:
            now = _swap(old, new)
            if now != old:
                setattr(feat, prop, json.dumps(now, sort_keys=prop == "Spec"))


def _swap(value, new):
    if isinstance(value, dict):
        return {k: _swap(v, new) for k, v in value.items()}
    if isinstance(value, list):
        return [_swap(v, new) for v in value]
    return new.get(value, value) if isinstance(value, str) else value


# ------------------------------------------------------------------------------------------------ keeping it
def _write(feat, kept):
    if PROP not in feat.PropertiesList:
        feat.addProperty("App::PropertyString", PROP, "FreeCAD", "What the points of the feature are on")
        feat.setPropertyStatus(PROP, ["Hidden", "Output", "NoRecompute"])
    text = json.dumps(kept) if kept else ""
    if getattr(feat, PROP) != text:
        setattr(feat, PROP, text)
    _LEARNT.pop(_key(feat), None)


def store(asm, write=True):
    """The edges and faces of points that are new. write=False: only remembered, a file just opened is not changed."""
    from . import asmcutsketch
    shapes = {}
    for feat in _features(asm):
        try:
            items = _items(feat)
            kept = _kept(feat, items)
            for item, what in items.items():
                if item not in kept:
                    new = _learn(asm, feat, item, what, shapes)
                    if new is not None:
                        kept[item] = new
            if write:
                if kept or getattr(feat, PROP, ""):
                    asmcutsketch._settled(feat, lambda f=feat, k=kept: _write(f, k))
            elif kept:
                _LEARNT[_key(feat)] = getattr(feat, PROP, ""), kept
        except Exception as err:
            _fw_log("asmitemface store", err)


def part_moved(asm, names):
    """asmfeature.part_moved for the edges and faces of features. One that was gone before keeps what it knew."""
    from . import asmcutsketch
    shapes = {}
    for feat in _features(asm):
        items = _items(feat)
        kept = _kept(feat, items)
        mine = [item for item in kept if _split(item)[0] in names]
        for item in mine:
            kept[item] = _learn(asm, feat, item, items[item], shapes) or kept[item]
        if mine:
            asmcutsketch._settled(feat, lambda f=feat, k=kept: _write(f, k))


# ------------------------------------------------------------------------------------------------ what is gone
_TOLD = {}          # (document, feature) -> (True: all of its edges or faces are missing, the text)


class Lost:
    """Counts, in one rebuild, the edges and faces that are nowhere to be found."""

    def __init__(self, asm):
        self.asm, self.left, self.failed = asm, {}, set()       # failed: their edges are there, but it can't be made

    def expect(self, feat):
        self.left[feat.Name] = [feat, len(feat.Edges), len(feat.Edges)]

    def found(self, feat, shape, points):
        """shape: the component as the feature gets it, with the cuts before it."""
        import Part
        els = shape.Vertexes if getattr(feat, "ChamferType", "") == "Vertex" and feat.Edges and \
            set(_items(feat).values()) == {"Vertex"} else shape.Edges
        for p in points:
            vertex = Part.Vertex(p)
            if any(_by(el, p) and el.distToShape(vertex)[0] < NEAR for el in els):
                self.left[feat.Name][1] -= 1

    def weld(self, feat):
        """The faces of a weld are those of the parts, without the assembly's cuts."""
        import Part
        from . import asmfeature as af
        bad, all_, shapes = 0, _items(feat), {}
        for item, what in all_.items():
            name, p = _split(item)
            comp = _component(self.asm, name)
            if comp is not None and name not in shapes:
                shapes[name] = af._local(af.own_part(comp))
            els = [] if comp is None else shapes[name].Faces if what == "Face" else shapes[name].Edges
            vertex = Part.Vertex(p)
            bad += not any(_by(el, p) and el.distToShape(vertex)[0] < NEAR for el in els)
        self.left[feat.Name] = [feat, bad, len(all_)]

    def tell(self):
        """All are gone: an error; some: a warning. Both name what to do."""
        from . import asmfeature as af
        for feat, bad, all_ in self.left.values():
            key = feat.Document.Name, feat.Name
            _TOLD.pop(key, None)
            if feat.Name in self.failed:
                _TOLD[key] = True, "This %s could not be made on every part. Edit the feature and try a smaller size." % \
                    getattr(feat, af.FEATURE_PROP).lower()
            elif bad:
                kinds, name = set(_items(feat).values()), getattr(feat, af.FEATURE_PROP).lower()
                what = "corners" if kinds == {"Vertex"} else "edges" if kinds == {"Edge"} else "faces"
                if bad < all_:
                    _TOLD[key] = False, "%d of the %d %s of this %s %s missing. Edit the feature and pick %s again." % (
                        bad, all_, what, name, *(("is", "it") if bad == 1 else ("are", "them")))
                else:
                    _TOLD[key] = True, "The %s of this %s %s missing. Edit the feature and pick %s again." % (
                        *((what[:-1], name, "is", "it") if all_ == 1 else (what, name, "are", "them")),)


def told(asm, all_):
    """{name of a feature: text}; all_: those with nothing left to work on, else those that miss some."""
    from . import asmfeature as af
    names = {f.Name for f in af.features(asm) if not af.is_suppressed(f)}
    return {name: text for (doc, name), (whole, text) in _TOLD.items()
            if doc == asm.Document.Name and name in names and whole == all_}


def forget(doc):
    """A document was closed."""
    for key in [k for k in _TOLD if k[0] == doc.Name]:
        del _TOLD[key]
    for key in [k for k in _LEARNT if k[0] == doc.Name]:
        del _LEARNT[key]
