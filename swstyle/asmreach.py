# SPDX-License-Identifier: LGPL-2.1-or-later
"""What an assembly hole or cut does not cut: a warning when it meets no part at all, and when it runs through a part in
a subassembly that is still whole: in a file from before 0.5.5 until it is rebuilt, or with asmsubcut switched off.

asmfeature tells the solid of each feature whenever it works the cuts out; an assembly just opened is looked at once.
Nothing is changed here."""
import FreeCAD as App

from . import asmcore as ac

NONE = "This feature cuts nothing: it does not meet any part of the assembly."
INNER = ("This feature runs through %s in a subassembly, which is not cut: an assembly feature cuts only the parts "
         "that stand in the assembly itself. Make the cut in the subassembly or in the part.")
SERIES = ("This Hole Series runs through %s in a subassembly, which has no hole: the series is from an earlier version. To "
          "make the hole there too, edit the feature and click OK.")
RENEW = ("The file was saved by an earlier version, which gave the copies of a Hole Series the wrong hole size in some parts. "
         "Rebuild the assembly (Ctrl+B).")
LATER = "This feature runs through %s in a subassembly, which is not cut yet. Rebuild the assembly (Ctrl+B)."
KINDS = ("Hole", "Wizard", "Extrude", "Revolve", "Sweep")

_FOUND = {}     # document -> {feature: (it cuts nothing, [(label, names on the way to it) of a part in a subassembly])}
_INNER = {}     # document -> the parts in its subassemblies, see _inner
_LATER = set()  # (document, feature) that are to cut a part in a subassembly at the next rebuild
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def forget(doc=None):
    for known in (_FOUND, _INNER):
        if doc is None:
            known.clear()
        else:
            known.pop(getattr(doc, "Name", doc), None)
    _LATER.difference_update([k for k in _LATER if doc is None or k[0] == getattr(doc, "Name", doc)])


def start(asm):
    """The cuts are about to be worked out: where the parts are is looked up again, once for all features."""
    _INNER.pop(asm.Document.Name, None)


def _inner(asm):
    """[(label, the names on the way to it, where it stands, its shape, its box there)] of the parts in
    subassemblies."""
    from . import asmfeature as af, asmholestart
    known = _INNER.get(asm.Document.Name)
    if known is None:
        known, shapes = [], {}
        subs = [c for c in ac.components(asm) if ac.is_subassembly(c)]
        for comp, at, way in asmholestart._parts(subs, App.Placement()):
            part = af.own_part(comp)
            key = (part.Document.Name, part.Name)
            if key not in shapes:
                shapes[key] = None if af._fastener(comp) else af._local(part)
            shape = shapes[key]
            if shape is not None and not shape.isNull():
                known.append((comp.Label, way, at, shape, shape.BoundBox.transformed(at.toMatrix())))
        _INNER[asm.Document.Name] = known
    return known


def _there(asm, way):
    """Is the part still shown? (Suppress does not work the cuts out again.)"""
    comps = ac.components(asm)
    for name in way:
        comp = next((c for c in comps if c.Name == name), None)
        if comp is None or _off(comp):
            return False
        comps = ac.sub_components(comp) if ac.is_subassembly(comp) else ()
    return True


def _off(comp):
    from . import asmcomp
    return asmcomp.is_suppressed(comp) or getattr(comp, "LinkedObject", comp) is None


def _runs_into(solids, at, shape, box):
    near = [s for s in solids if s.BoundBox.intersect(box)]
    if not near:
        return False
    there = shape.transformed(at.toMatrix())
    return any(s.common(there).Volume > 1e-6 for s in near)


def _in_a_part(feat, asm, solid):
    """Propagate feature to parts: the hole is in the part file already, so nothing is left to cut here."""
    from . import asmfeature as af
    key = af._cut_key(feat)
    for comp in ac.components(asm):
        part = af.own_part(comp) if comp.TypeId == "App::Link" else None
        cut = af.propagated(part.Document).get(key) if part is not None else None
        if cut is not None:
            whole = (getattr(cut, "BaseFeature", None) or part).Shape
            there = solid.transformed(comp.Placement.inverse().toMatrix())
            if _runs_into(there.Solids or [there], App.Placement(), whole, whole.BoundBox):
                return True
    return False


def _in_the_stack(feat, asm, pieces):
    """The parts in subassemblies that an older Hole Series would have to drill: between its first and its last part, or right
    behind that one. Not a part that has the hole already, and not a pin or a bolt that stands in it."""
    import json
    import Part
    from . import asmfeature as af
    spec = json.loads(feat.Spec or "{}")
    for key in ("existing", "subs"):
        spec.pop(key, None)
    radius = af.hole_dims(dict(spec, end="Through All"))["diameter"] / 2.0
    down = App.Vector(feat.Normal).normalize() * -1
    sides = []      # how far down each part of the series starts and ends
    for comp, _solids in pieces.values():
        box = af.global_shape(comp).BoundBox
        depths = [App.Vector(box.getPoint(i)).dot(down) for i in range(8)]
        sides.append((min(depths), max(depths)))
    blind = af.series_parts(feat)[1].get("end") == "Blind"
    end = max(low for low, _high in sides) if blind else max(high for _low, high in sides) + 0.5
    cores, rings = [], []
    for point, _normal, _hole in af.series_spots(feat):
        depth = end - point.dot(down)
        if depth > 0.01:
            cores.append(Part.makeCylinder(0.95 * radius, depth, point, down))
            rings.append(Part.makeCylinder(1.2 * radius, depth, point, down).cut(
                Part.makeCylinder(1.02 * radius, depth, point, down)))
    return [(label, way) for label, way, at, shape, box in _inner(asm)
            if any(_runs_into([core], at, shape, box) and _runs_into(ring.Solids, at, shape, box)
                   for core, ring in zip(cores, rings))]


def look(feat, asm, solid, reached, pieces=()):
    """solid: what the feature takes away (None: not known), reached: the components it cuts, pieces: those that get a
    piece of their own (Hole Series)."""
    from . import asmfeature as af
    auto, inner = getattr(feat, "AutoSelect", True), []
    nothing = not pieces and not reached
    try:
        if auto and solid is not None:
            solids = solid.Solids or [solid]
            cut = {c.Name for c in reached}
            inner = [(label, way) for label, way, at, shape, box in _inner(asm)
                     if way[-1] not in cut and _runs_into(solids, at, shape, box)]
        elif pieces and getattr(feat, af.FEATURE_PROP) == "Series":
            if not af.json_spec(feat).get("subs"):
                inner = _in_the_stack(feat, asm, pieces)
        elif not auto and nothing is False and not pieces:
            nothing = not any(af.reaches(solid, c) for c in reached)        # chosen, and it misses them
        if nothing and solid is not None and getattr(feat, "Propagate", False):
            nothing = not _in_a_part(feat, asm, solid)
    except Exception as err:
        _fw_log("asmreach.py:look", err)
    _FOUND.setdefault(asm.Document.Name, {})[feat.Name] = (nothing, inner)
    _LATER.discard((asm.Document.Name, feat.Name))


def waits(asm):
    """Is there a part in a subassembly that is still to be cut, or a copy of a Hole Series still to be made again?"""
    from . import asmfeature as af
    known = _FOUND.setdefault(asm.Document.Name, {})
    for f in af.features(asm):
        if f.Name not in known and not af.is_suppressed(f):
            start(asm)
            _first(f, asm)
    return any(doc == asm.Document.Name for doc, _feat in _LATER) \
        or any(_old_copies(f, asm) for f in af.features(asm) if not af.is_suppressed(f))


def quiet(feat):
    """It has an error of its own."""
    _FOUND.setdefault(feat.Document.Name, {})[feat.Name] = (False, [])


def warnings(asm):
    """{feature: text}"""
    from . import asmfeature as af
    known, out = _FOUND.setdefault(asm.Document.Name, {}), {}
    start(asm)
    for f in af.features(asm):
        if af.is_suppressed(f):
            continue
        if f.Name not in known and not ("Touched" in f.State and asm.Document.HasPendingTransaction):
            _first(f, asm)          # (else it is just being made: look() comes)
        why = af._NOTHING.get((f.Document.Name, f.Name))
        if why:                         # it is an error of the feature only when the feature itself was rebuilt
            if "Invalid" not in f.State:
                out[f.Name] = why
            continue
        nothing, inner = known.get(f.Name, (False, ()))
        if _old_copies(f, asm):
            out[f.Name] = RENEW
            continue
        names = list(dict.fromkeys(label for label, way in inner if _there(asm, way)))
        if names:
            more = " and %d more" % (len(names) - 3) if len(names) > 3 else ""
            text = LATER if (asm.Document.Name, f.Name) in _LATER else SERIES if _series(f) else INNER
            out[f.Name] = text % (", ".join(names[:3]) + more)
        elif nothing:
            out[f.Name] = NONE
    return out


def _series(feat):
    from . import asmfeature as af, asmfpattern
    return getattr(feat, af.FEATURE_PROP) == "Series" or asmfpattern.is_pattern(feat) and asmfpattern.has_series(feat)


def _old_copies(feat, asm):
    """A pattern or mirror of a Hole Series in a file from before 0.5.5: its copies had the clearance size also where the
    series is tapped. (Read from the file, not remembered: it goes with Undo. Every rebuild of the cuts writes PLACES_PROP.)"""
    from . import asmfeature as af, asmfpattern
    return not getattr(asm, af.PLACES_PROP, None) and asmfpattern.is_pattern(feat) and asmfpattern.has_series(feat)


def _first(feat, asm):
    """A feature of an assembly just opened. (A Hole Series and its patterns: at the first rebuild.)"""
    from . import asmexplode, asmfeature as af, asmfpattern, asmsubcut
    pattern = asmfpattern.is_pattern(feat)
    if asmexplode.apart(asm) is not None or not pattern and getattr(feat, af.FEATURE_PROP) not in KINDS \
            or pattern and asmfpattern.has_series(feat):
        return
    solid = af.tool(feat, asm)
    if solid is not None:
        reached = af.scope_of(feat, asm, solid)
        now = [c for c in reached if not isinstance(c, asmsubcut.Inner) or af.cut_body(c) is not None]
        look(feat, asm, solid, now)
        if len(now) != len(reached):
            _LATER.add((asm.Document.Name, feat.Name))
    else:
        af._NOTHING[feat.Document.Name, feat.Name] = af._why_nothing(feat)
