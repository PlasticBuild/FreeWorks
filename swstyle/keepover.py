# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep features: what happens to the bosses and cuts a fillet or chamfer runs into.

Ticked, they stay: the fillet is made on the part without them, and they go back on. A boss then reaches down to
the new face (it used to float above it), and a cut goes on up through what was filled in. Cleared, the ones the
fillet runs into are gone.

A part from an older version keeps its shape: its features do not have FLAG set (see on())."""
import functools
import FreeCAD as App


_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


FLAG = "BossesReachDown"
_ON = [False]
IN_THE_AIR = "A boss would be left standing in the air. Clear Keep features, or use a smaller size."
# what a page sets on its feature: while none of it changes, an older feature keeps its way
INPUTS = ("Base", "UseAllEdges", "Radius", "ItemRadii", "KeepFeatures", "RoundCorners", "StopAtTangent", "SetbackVertices",
          "SetbackEdges", "SetbackDistances", "Kind", "TangentPropagation", "Symmetric", "Distance1", "Distance2",
          "Distance3", "EqualDistance", "Reverse", "Profile", "Overflow", "Rho", "ConicRadius", "ChamferAngle", "Mode",
          "FlipDirection", "Method", "ChordWidth", "HoldLines", "FaceSet1Count", "ItemDistances", "ItemDistances2",
          "PartialStart", "PartialEnd", "PartialStartValue", "PartialEndValue", "PartialFlip", "PartialItems")


class Refused(RuntimeError):
    """The features could not go back on."""


def setup(obj, group):
    """The hidden mark of a feature that is made this way; a part from before does not get it set."""
    if FLAG not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", FLAG, group, "Kept bosses reach down to the new face")
        obj.setEditorMode(FLAG, 2)


def on(execute):
    """execute(self, obj) or build(obj, base) with the feature's own way of keeping features."""
    @functools.wraps(execute)
    def run(*args):
        obj = next(a for a in args if hasattr(a, "PropertiesList"))
        before = _ON[0]
        _ON[0] = bool(getattr(obj, FLAG, False))
        try:
            return execute(*args)
        finally:
            _ON[0] = before
    return run


def active():
    return _ON[0]


def inputs(obj):
    """What the page of obj has set, sizes to 0.01 micrometre (a box may give 0.793749 for 0.79375)."""
    def plain(x):
        x = getattr(x, "Value", x)
        if isinstance(x, float):
            return round(x, 5)
        if isinstance(x, (list, tuple)):
            return tuple(plain(y) for y in x)
        return getattr(x, "Name", x)
    return {p: plain(getattr(obj, p)) for p in INPUTS if p in obj.PropertiesList}


def _alike(a, b):
    if isinstance(a, float) and isinstance(b, float):
        return abs(a - b) < 2e-5
    if isinstance(a, tuple) and isinstance(b, tuple):
        return len(a) == len(b) and all(_alike(x, y) for x, y in zip(a, b))
    return a == b


def follow(obj, before):
    """obj, a feature on its page, is made this way once something on the page differs from before (inputs() when the
    page opened on it); None: the feature was made that way already, or is new."""
    if before is None or FLAG not in obj.PropertiesList:
        return
    now = inputs(obj)
    changed = any(k in now and not _alike(v, now[k]) for k, v in before.items())
    if getattr(obj, FLAG) != changed:
        setattr(obj, FLAG, changed)


def as_opened(obj):
    """inputs(obj) of a feature from before, whose page opens; None when it is made this way already."""
    return inputs(obj) if obj is not None and FLAG in obj.PropertiesList and not getattr(obj, FLAG) else None


def _inside(face):
    """A point in the middle of a face, not in one of its holes."""
    import Part
    p = face.CenterOfMass
    if face.isInside(p, 1e-6, True):
        return p
    a, b, c, d = face.ParameterRange
    for n in (3, 7, 15):
        for i in range(1, n + 1):
            for j in range(1, n + 1):
                u, v = a + (b - a) * i / (n + 1.0), c + (d - c) * j / (n + 1.0)
                if face.isPartOfDomain(u, v):
                    return face.valueAt(u, v)
    return Part.Vertex(face.Vertexes[0].Point).Point


def _columns(piece, clean, room, down):
    """What piece (a boss, or the inside of a cut) needs to reach through room: its flat faces on the part without it,
    taken on square to them. down: into the part (a boss), else out of it (a cut)."""
    import Part
    out = []
    if not room.Solids:
        return out
    far = room.BoundBox.DiagonalLength + 1.0
    for face in piece.Faces:
        if not isinstance(face.Surface, Part.Plane) or face.distToShape(room)[0] > 1e-6:
            continue
        p = _inside(face)
        n = face.normalAt(*face.Surface.parameter(p))
        if clean.isInside(p + n * 1e-4, 1e-7, False) != down:
            continue
        for part in face.extrude(n * far).common(room).Solids:
            if part.Volume > 1e-9 and part.common(face).Area > 1e-9:
                out.append(part)
    return out


def _changes(clean, done):
    """(what done has lost of clean, what it has gained), as shapes. Along a round that ends very flat OpenCascade can give the
    whole part back as well."""
    import Part
    whole = min(clean.Volume, done.Volume) * (1.0 - 1e-6)
    for tolerance in (0.0, 1e-5, 1e-4):
        lost, gained = ([x for x in (a.cut([b], tolerance) if tolerance else a.cut(b)).Solids if x.Volume < whole]
                        for a, b in ((clean, done), (done, clean)))
        less, more = (sum(x.Volume for x in some) for some in (lost, gained))
        if abs(clean.Volume - less + more - done.Volume) < 1e-3 * (less + more) + 1e-6:
            return Part.makeCompound(lost), Part.makeCompound(gained)
    raise Refused("Keep features could not be done at this size. Try a smaller one.")


def _joined(shape, tools, cut):
    """shape with the tools added, or cut out. OpenCascade can leave one out without a word, where a corner of it lies some
    thousandths of a millimetre from the end of the round: with a little tolerance it does not."""
    if not tools:
        return shape
    spots = [p for tool in tools for p in _deep(tool)]
    for tolerance in (0.0, 1e-5, 1e-4):
        out = (shape.cut if cut else shape.fuse)(*([tools, tolerance] if tolerance else [tools]))
        if not out.isNull() and all(out.isInside(p, 1e-7, True) != cut for p in spots):
            return out
    raise Refused("Keep features could not be done at this size. Try a smaller one.")


def _deep(tool):
    """A point close under each of the largest faces of a boss or cut."""
    out = []
    for face in sorted(tool.Faces, key=lambda f: -f.Area)[:6]:
        p = _inside(face)
        q = p - face.normalAt(*face.Surface.parameter(p)) * 1e-3
        if tool.isInside(q, 1e-7, False):
            out.append(q)
    return out


def put_back(base, clean, done, keep=True):
    """done (the part without the features, rounded) with the features of base on it again, or without the ones the
    fillet ran into."""
    from .facemerge import tidy
    from . import soundshape
    added, taken = base.cut(clean).Solids, clean.cut(base).Solids
    lost, gained = _changes(clean, done)
    if keep:
        fuse, cut = list(added), list(taken)
        for boss in added:
            fuse += _columns(boss, clean, lost, True)
        for hole in taken:
            cut += _columns(hole, clean, gained, False)
    else:
        changes = lost.Solids + gained.Solids

        def clear(part):
            return all(part.distToShape(change)[0] > 1e-7 for change in changes)
        fuse, cut = [x for x in added if clear(x)], [x for x in taken if clear(x)]
        if not fuse and not cut:
            return done
    out = _joined(_joined(done, fuse, False), cut, True)
    try:
        out = tidy(out)
    except Exception as err:
        _fw_log("keepover.py:tidy", err)
    if len(out.Solids) > len(done.Solids):
        raise Refused(IN_THE_AIR)
    if out.isNull() or len(out.Solids) != len(done.Solids) or not soundshape.sound(out):
        raise Refused("Keep features could not be done at this size. Try a smaller one.")
    return out.Solids[0] if len(out.Solids) == 1 else out


def touched(panel):
    """Something changed on a page made from fields: an older feature is made this way from now on."""
    if panel.busy or getattr(panel.obj, FLAG, True):
        return
    setattr(panel.obj, FLAG, True)
    box = panel.widgets.get(FLAG)       # the page writes every box when one changes: this hidden one too
    if box is not None:
        box.blockSignals(True)
        box.setChecked(True)
        box.blockSignals(False)


def field(kind, box):
    """The mark as a hidden field of a feature made from fields."""
    return kind(FLAG, "bool", "Kept bosses reach down", True, legacy=False, box=box, shown=lambda o: False)


def outline(face):
    """A flat face without the holes and bosses in it: a round may end where one stands."""
    import Part
    return Part.Face(face.OuterWire) if _ON[0] and len(face.Wires) > 1 else face


def across(base, face1, face2):
    """face1, face2 and the faces that touch both of them (the chamfer between them)."""
    import Part

    def beside(face):
        return [f for e in face.OuterWire.Edges for f in base.ancestorsOfType(e, Part.Face) if not f.isSame(face)]
    second = beside(face2)
    out = [face1, face2]
    for f in beside(face1):
        if _is_one_of(f, second) and not _is_one_of(f, out):
            out.append(f)
    return out


def _is_one_of(face, faces):
    return any(face.isSame(f) for f in faces)


def under(base, near, region):
    """The faces of the bosses and cuts that stand in the faces near, where region (the piece a chamfer cuts or
    fills) meets them."""
    import Part
    out = []
    for f in near:
        for wire in f.Wires:
            if wire.isSame(f.OuterWire):
                continue
            for e in wire.Edges:
                if e.distToShape(region)[0] > 1e-6:
                    continue
                out += [g for g in base.ancestorsOfType(e, Part.Face) if not _is_one_of(g, list(near) + out)]
    return out


def without(base, seeds, near, spare=()):
    """base without the whole features the faces seeds belong to; base itself when there are none. near: the faces
    they stand in. spare: edges whose feature must stay (the hold line)."""
    import Part
    from . import setbackfillet as sb
    if spare and seeds:
        held = [f for x in base.Edges if any(x.isSame(e) for e in spare)
                for f in base.ancestorsOfType(x, Part.Face) if not _is_one_of(f, near)]
        held = sb._whole_features(base, held, near) if held else []
        seeds = [f for f in seeds if not _is_one_of(f, held)]
    if not seeds:
        return base
    if sb.QUICK[0] and base.countElement("Face") > 200:
        sb.quick_skip("keep")       # the live preview of a big part leaves it for OK
        return base
    groups = [g for g in _groups(base, seeds, near) if not _is_wall(base, g)]
    # last the walls in reach alone: a slot that is open to a side of the part has no end of its own
    for some in ([groups] if groups else []) + ([[g] for g in groups] if len(groups) > 1 else []) + [[seeds]]:
        clean = _taken_out(base, [f for g in some for f in g], near)
        if clean is not None:
            return clean
    return base


FACES = 60      # more faces than this are no boss or cut


def _is_wall(base, faces):
    """More than a boss or cut: the part's own walls are among these faces."""
    return len(faces) > FACES or sum(f.Area for f in faces) > 0.25 * base.Area


def _groups(base, seeds, near):
    """The whole boss or cut of each seed, every one once."""
    from . import setbackfillet as sb
    out = []
    for f in seeds:
        if not any(_is_one_of(f, g) for g in out):
            whole = sb._whole_features(base, [f], near)
            out.append(_up_to_the_far_side(base, f, near) if _is_wall(base, whole) else whole)
    return out


def _up_to_the_far_side(base, seed, near):
    """The faces of a hole that goes through to another side of the part, without the face it comes out of: there its
    edge is an inner outline."""
    import Part
    out, todo = [seed], [seed]
    while todo and len(out) <= FACES:
        for e in todo.pop().Edges:
            for g in base.ancestorsOfType(e, Part.Face):
                if _is_one_of(g, out) or _is_one_of(g, near) or \
                        any(x.isSame(e) for w in g.Wires if not w.isSame(g.OuterWire) for x in w.Edges):
                    continue
                out.append(g)
                todo.append(g)
    return out


def _taken_out(base, faces, near):
    from . import setbackfillet as sb, soundshape
    clean = None
    try:
        clean = sb._without_outlines(base, faces, False, near)
    except Exception as err:
        _fw_log("keepover.py:outlines", err)
    if clean is None:
        if sb._too_much(base, faces, near, FACES):
            return None
        try:
            clean = base.defeaturing(faces)
        except Exception as err:
            _fw_log("keepover.py:defeaturing", err)
            return None
    if clean.isNull() or not soundshape.sound(clean) or len(clean.Faces) >= len(base.Faces):
        return None
    if any(f.cut(clean).Area > 1e-6 * f.Area + 1e-6 for f in near):
        return None         # no boss or cut: a wall that the faces beside the edge end at
    return clean.Solids[0] if len(clean.Solids) == 1 else clean


def same_faces(base, edges, faces, clean, there):
    """The faces of clean, along its edges there, that go on from faces of base along edges."""
    import Part
    out = []
    for e in edges:
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        g = min(there, key=lambda g: g.distToShape(Part.Vertex(m))[0])
        for f in base.ancestorsOfType(e, Part.Face):
            if _is_one_of(f, faces):
                n = f.normalAt(*f.Surface.parameter(m))
                out += [h for h in clean.ancestorsOfType(g, Part.Face) if h.normalAt(*h.Surface.parameter(m)).dot(n) > 0.9999]
    return out


def over(base, near, region, make, keep, spare=()):
    """make(shape), on the part without the features that region meets where the feature is made this way."""
    from . import setbackfillet as sb
    if not _ON[0]:
        return make(base)
    clean = without(base, under(base, near, region), near, spare)
    if clean is base:
        out = make(base)
        if len(out.Solids) > len(base.Solids) and not sb.QUICK[0]:
            raise Refused(IN_THE_AIR)
        return out
    return put_back(base, clean, make(clean), keep)


def reach(base, edges, r):
    """How far from these edges a round of radius r goes along their faces: r at a square corner, more at a sharp one."""
    import math
    import Part
    out = [r]
    for e in edges:
        faces = base.ancestorsOfType(e, Part.Face)
        if len(faces) == 2:
            m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
            a, b = (f.normalAt(*f.Surface.parameter(m)) for f in faces)
            out.append(r * math.tan(min(a.getAngle(b), 3.0) / 2.0))
    return max(out)


def _turned(base, edge, clean, there):
    """The picked edge belongs to what was taken off: the one that lies there now is an inside edge and was an outside one, or
    the other way round (the floor of a counterbore, with its hole filled up). A round on that one is no round on the part."""
    from .filletrescue import convex
    before, now = convex(base, edge), convex(clean, there)
    return before is not None and now is not None and before is not now


def without_pairs(base, pairs, rounds=False):
    """(base without the bosses and cuts in reach, pairs on its edges) for [(edge number, size)]; base and pairs when
    there are none. rounds: the sizes are radii, else distances along the faces."""
    import Part
    from . import setbackfillet as sb
    all_edges = base.Edges
    edges = [all_edges[i - 1] for i, _r in pairs]
    near = [f for e in edges for f in base.ancestorsOfType(e, Part.Face)]
    clean = without(base, sb.engulfed_faces(base, edges, [reach(base, [e], r) if rounds else r
                                                              for e, (_i, r) in zip(edges, pairs)], whole=False), near)
    if clean is base:
        return base, pairs
    out = {}
    for e, (_i, r) in zip(edges, pairs):
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        there = [(k, g) for k, g in enumerate(clean.Edges, 1) if sb._goes_through(g, m)]
        if any(_turned(base, e, clean, g) for _k, g in there):
            return base, pairs
        out.update((k, r) for k, _g in there)
    return clean, sorted(out.items())


def down_to(base, edges, reach, done):
    """done, made on base itself where its bosses could not be taken off (a wall that runs to the side of the part): those
    beside the straight edges reach down to it."""
    from . import conicfillet
    if not _ON[0]:
        return done
    bosses = [b for e in edges if conicfillet.supported(base, [e]) for b in conicfillet.stands_on(base, e, reach, reach)]
    return conicfillet.reach_down(base, done, bosses) if bosses else done


def over_edges(base, edges, reach, make, keep, spare=()):
    """make(shape, edges) for a size that runs along edges, reach mm far."""
    import Part
    from . import setbackfillet as sb
    if not _ON[0]:
        return make(base, edges)
    near = [f for e in edges for f in base.ancestorsOfType(e, Part.Face)]
    seeds = sb.engulfed_faces(base, edges, [reach * (1 - 1e-6)] * len(edges), whole=False)
    clean = without(base, seeds, near, spare)
    if clean is base:
        return down_to(base, edges, reach, make(base, edges))
    there = []
    for e in edges:
        m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
        g = next((g for g in clean.Edges if sb._goes_through(g, m)), None)
        if g is None or _turned(base, e, clean, g):
            return make(base, edges)
        if not any(g.isSame(x) for x in there):
            there.append(g)
    return put_back(base, clean, make(clean, there), keep)
