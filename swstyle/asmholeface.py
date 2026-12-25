# SPDX-License-Identifier: LGPL-2.1-or-later
"""An assembly hole (Simple Hole, Hole Wizard, Hole Series) goes with the face it starts on, as in SolidWorks.

A hole keeps its points in the assembly's axes. SolidWorks draws them in a sketch on the picked face: when the part gets
thicker or moves, that sketch goes with the face, and the points keep their place in it, counted from the assembly's
origin. Moved along its own face the part passes under the hole.
So each hole keeps which face of which part it starts on (what the face is, as for the mates on a cut component), and
the point as the user placed it. Every rebuild works the point out anew from that one: a change and its Undo give the
very same place. A face that is gone leaves the hole where it is; asmholestart tells the user."""
import json

import FreeCAD as App

from . import asmcore as ac
from . import asmcutface
from . import asmholestart as start

# [{"at": [the component, or the way to it through subassemblies], "pick": [the part's state, [names], history],
#   "p": the point and "n": the way out as placed, "o": the face as it was then (a point on it, its normal; none: round),
#   "q", "m": point and way out as they are now}, or null] of each hole. On a face that a cut of the assembly made there
#   is "cuts" (asmcutface.learn) instead of "at" and "pick"
PROP = "FwAsmHoleFaces"
# (document, feature, its ID) -> (what PROP was then, [as PROP]): not written yet. Undo and Redo bring back another PROP
_LEARNT = {}
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _features(asm):
    """The holes; none while the assembly is exploded: its parts are away from their places for show only."""
    from . import asmexplode, asmfeature as af
    if asmexplode.apart(asm) is not None:
        return []
    return [f for f in af.features(asm) if getattr(f, af.FEATURE_PROP) in start.KINDS]


def _kept(feat):
    try:
        text = getattr(feat, PROP, "")
        was, learnt = _LEARNT.get(_key(feat), (None, None))
        return learnt if was == text else json.loads(text or "[]")
    except ValueError:
        return []


def _key(feat):
    return feat.Document.Name, feat.Name, feat.ID


def _same(a, b, tol=1e-7):
    return all(abs(x - y) < tol for x, y in zip(a, b))


def _valid(feat, holes):
    """What is kept of each hole that is still where place() left it (not placed anew by the user since)."""
    kept = _kept(feat)
    if len(kept) != len(holes):
        kept = [None] * len(holes)
    return [k if k and _same(k["q"], p) and _same(k["m"], n) else None for k, (p, n) in zip(kept, holes)]


def _holes(feat):
    """[(point, the normal of the face it was placed on)], whatever way Reverse Direction sends the hole."""
    from . import asmfeature as af
    return [(p, n * -1 if feat.Reversed and getattr(feat, af.FEATURE_PROP) != "Series" else n)
            for p, n in start._starts(feat, getattr(feat, af.FEATURE_PROP))]


# ------------------------------------------------------------------------------------------------ which face it is
def _component(asm, way):
    """(the component a way leads to, where it stands in the assembly), or None"""
    comps, place = ac.components(asm), App.Placement()
    for name in way:
        comp = next((c for c in comps if c.Name == name), None)
        if comp is None:
            return None
        place = place.multiply(comp.Placement)
        comps = ac.sub_components(comp) if ac.is_subassembly(comp) else []
    return comp, place


def _part(comp, cut=False):
    """A component's own part, in its own file. cut: as the subassembly has it that cut it in a file of its own."""
    from . import asmfeature as af
    own = af.own_part(comp)
    while own is not None and (own.TypeId == "App::Link" or af.is_body(own) and not cut):
        own = own.getLinkedObject(True) if own.TypeId == "App::Link" else af.source(own)
    return own


def _learn(feat, holes, parts, inside, solids):
    """What is to be kept of each hole: the face of a part it starts on, or the cuts that made it, or None: it starts on
    none, or on faces of two parts. inside: the parts can have the hole in them already."""
    import Part
    from . import asmfeature as af
    out = []
    for p, n in holes:
        found = {}
        for q in parts:
            if q.shown or not q.box().isValid():
                continue                # as cut in the assembly: its own part comes by itself
            at, way = q.to.multVec(p), q.to.Rotation.multVec(n)
            if not start._in(q.box(), at, start.NEAR) or q.way in found:
                continue
            near = start.NEAR + (start._radius(q, at, way) if inside else 0.0)
            for i, (face, box) in enumerate(q.faces()):
                if start._in(box, at, near) and face.distToShape(Part.Vertex(at))[0] < near and _under(face, at, way):
                    found[q.way] = (q, i, face)
                    break
        if len(found) != 1:
            cuts = asmcutface.learn(solids, feat, (p, n), [p]) if not found else []
            out.append({"cuts": cuts, "p": list(p), "n": list(n), "o": [list(p), list(n)], "q": list(p), "m": list(n)}
                       if cuts else None)
            continue
        q, i, face = list(found.values())[0]
        own, cut, name = _part(q.comp), _part(q.comp, True), "Face%d" % (i + 1)
        if own is not cut:
            # the face as the part itself has it: of the features in that file the shape with the cut knows nothing
            whole = af.match(af._local(cut), name, af._local(own))
            own, name = (own, whole) if whole else (cut, name)      # else the subassembly's cut has made this face
        names = af._by_body(af._in_bodies(own), af._local(own), [name])
        out.append({"at": list(q.way), "pick": [names, af._history(q.comp, own, af._local(own), names)],
                    "p": list(p), "n": list(n), "o": _plane(face, q.to.inverse()), "q": list(p), "m": list(n)})
        if af.is_body(own):
            out[-1]["cut"] = True
    return out


def _under(face, at, way):
    """The face goes through at, square to way (at can lie in a hole of it)."""
    uv = face.Surface.parameter(at)
    return (face.Surface.value(*uv) - at).Length < start.NEAR and face.normalAt(*uv).dot(way) > 1 - 1e-6


def _plane(face, place):
    """[a point of the face, its normal] in the assembly, None for a round one."""
    if face.Surface.TypeId != "Part::GeomPlane":
        return None
    return [list(place.multVec(face.Surface.Position)), list(place.Rotation.multVec(face.normalAt(0, 0)))]


def _face(asm, kept):
    """(the hole's face on its part as that is now, its place in the assembly), or None: gone."""
    from . import asmfeature as af
    there = _component(asm, kept["at"])
    own = _part(there[0], kept.get("cut", False)) if there else None
    if own is None:
        return None
    names = af._names_on(own, kept["pick"])
    if not names:
        return None
    shape = af._in_part(own, names[0])
    face = shape if shape is not None else af._local(own).getElement(names[0])
    return face, there[1]


# ------------------------------------------------------------------------------------------------ where it goes
def _foot(plane):
    """The assembly's origin, straight onto the plane: where SolidWorks counts a sketch on it from."""
    point, normal = App.Vector(*plane[0]), App.Vector(*plane[1])
    return normal * point.dot(normal)


def _now(asm, kept):
    """(point, way out) of the hole on its face as that is now, or None (also on a cut's: place_on_cuts)."""
    there = _face(asm, kept) if "at" in kept else None
    if there is None:
        return None
    face, place = there
    p, n = App.Vector(*kept["p"]), App.Vector(*kept["n"])
    if kept["o"] is None:
        at = place.inverse().multVec(p)
        uv = face.Surface.parameter(at)
        return place.multVec(face.Surface.value(*uv)), place.Rotation.multVec(face.normalAt(*uv))
    plane = _plane(face, place)
    return None if plane is None else _to(kept, plane)


def _to(kept, plane):
    """(point, way out) of the hole on its flat face, that is at plane now."""
    p, n = App.Vector(*kept["p"]), App.Vector(*kept["n"])
    if _same(plane[1], kept["o"][1], 1e-9):         # not turned: straight up or down, to the last digit
        return p + n * (App.Vector(*plane[0]) - App.Vector(*kept["o"][0])).dot(n), n
    turn = App.Rotation(App.Vector(*kept["o"][1]), App.Vector(*plane[1]))
    return _foot(plane) + turn.multVec(p - _foot(kept["o"])), turn.multVec(n)


def place(asm):
    """Before the cuts are made again: every hole goes to where its face is now."""
    for feat in _features(asm):
        try:
            _place(feat, lambda k: _now(asm, k))
        except Exception as err:
            _fw_log("asmholeface place", err)
    asmcutface.place(asm)


def _place(feat, where):
    holes = _holes(feat)
    kept = _valid(feat, holes)
    now = [where(k) if k else None for k in kept]
    if not all(new is None or _same(new[0], p) and _same(new[1], n) for new, (p, n) in zip(now, holes)):
        _move(feat, holes, kept, now)


def on_cuts(asm):
    """The features with holes on a face that a cut of the assembly made."""
    return [f for f in _features(asm) if any(k and "cuts" in k for k in _kept(f))]


def place_on_cuts(feat, solids):
    def where(kept):
        if "cuts" not in kept:
            return None
        plane = asmcutface.lowest(solids, kept["cuts"], lambda at: _to(kept, at)[0])
        return None if plane is None else _to(kept, plane)
    try:
        _place(feat, where)
    except Exception as err:
        _fw_log("asmholeface place on cuts", err)


def _move(feat, holes, kept, now):
    from . import asmcutsketch, asmholekinds
    from . import asmfeature as af
    kind = getattr(feat, af.FEATURE_PROP)
    spec = start._spec(feat)
    own_ways = kind == "Wizard" and bool(spec.get("normals"))
    if not own_ways and len({tuple(round(x, 6) for x in (new or old)[1]) for new, old in zip(now, holes)}) > 1:
        if kind != "Wizard":
            return                      # one of them turned: a Hole Series has one way for all its holes
        own_ways = True
    placed = [new or old for new, old in zip(now, holes)]
    slots = kind == "Wizard" and asmholekinds.slot(spec)
    if slots:
        asmholekinds.turn(spec, [(App.Vector(*k["n"]) if k else n, n, new[1] if new else n)
                                 for k, (_p, n), new in zip(kept, holes, now)])
    for k, (p, n) in zip(kept, placed):
        if k:
            k["q"], k["m"] = list(p), list(n)

    def change():
        if kind == "Hole":
            feat.Point = placed[0][0]
        else:
            feat.Points = [p for p, _n in placed]
        feat.Normal = placed[0][1]
        if own_ways:
            spec["normals"] = [[round(x, 9) for x in n] for _p, n in placed]
        if own_ways or slots:
            feat.Spec = json.dumps(spec, sort_keys=True)
        _write(feat, kept)
    asmcutsketch._settled(feat, change)


# ------------------------------------------------------------------------------------------------ keeping it
def _write(feat, kept):
    if PROP not in feat.PropertiesList:
        feat.addProperty("App::PropertyString", PROP, "FreeCAD", "The faces the holes start on")
        feat.setPropertyStatus(PROP, ["Hidden", "Output", "NoRecompute"])
    text = json.dumps(kept) if any(kept) else ""
    if getattr(feat, PROP) != text:
        setattr(feat, PROP, text)
    _LEARNT.pop(_key(feat), None)


def store(asm, write=True):
    """The faces of holes that are new, or were placed anew. write=False: only remembered, a file just opened is not
    changed."""
    from . import asmcutsketch
    from . import asmfeature as af
    parts = solids = None
    for feat in _features(asm):
        try:
            holes = _holes(feat)
            kept = _valid(feat, holes)
            if None in kept:
                if parts is None:
                    parts, solids = start._shapes(asm), asmcutface.Solids(asm)
                inside = getattr(feat, "Propagate", False) or getattr(feat, af.FEATURE_PROP) == "Series"
                new = _learn(feat, [h for h, k in zip(holes, kept) if k is None], parts, inside, solids)
                kept = [k or new.pop(0) for k in kept]
            if write:
                if any(kept) or getattr(feat, PROP, ""):
                    asmcutsketch._settled(feat, lambda f=feat, k=kept: _write(f, k))
            elif any(kept):
                _LEARNT[_key(feat)] = getattr(feat, PROP, ""), kept
        except Exception as err:
            _fw_log("asmholeface store", err)


def part_moved(asm, names):
    """asmfeature.part_moved for the holes. One whose face was gone before keeps what it knew."""
    from . import asmcutsketch
    parts = None
    for feat in _features(asm):
        holes = _holes(feat)
        kept = _valid(feat, holes)
        mine = [i for i, k in enumerate(kept) if k and k.get("at", [""])[0] in names]
        if mine:
            parts = parts or start._shapes(asm)
            for i, new in zip(mine, _learn(feat, [holes[i] for i in mine], parts, True, None)):
                kept[i] = new if new and "at" in new else kept[i]
            asmcutsketch._settled(feat, lambda f=feat, k=kept: _write(f, k))


def forget(doc):
    """A document was closed."""
    for key in [k for k in _LEARNT if k[0] == doc.Name]:
        del _LEARNT[key]
