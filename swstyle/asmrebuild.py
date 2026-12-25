# SPDX-License-Identifier: LGPL-2.1-or-later
"""After a rebuild in which a part of the assembly changed: every mate holds, or shows its error.

FreeCAD solves the assembly itself while it recomputes it. When its solver does not get there (a part changed so that
two mates fight, a mate its solver cannot reach from where the parts are) it left the parts half way or where they
were, and nothing told so: the mates stood in the tree as good as before. SOLIDWORKS leaves the parts where they were,
marks the mates that do not hold and lists them in What's Wrong. Once an edit lets them hold again their error goes
(asmcore._retry_errors)."""
import FreeCAD as App

from . import asmcore as ac

SWITCH = "MateErrorsAfterEdit"
_JUDGED = {}        # (document, assembly) -> state of its parts when every mate was last seen to hold or to be marked
_BEFORE = {}        # document -> {component's name: placement} before the recompute that runs
_FIXED = {}         # document -> {name of a Fixed component: its placement} before the recompute that runs
_ASTRAY = {}        # document -> {name: (placement before, placement after)} of those that FreeCAD's solve in it moved
_WAITING = set()
_BUSY = []
_STRAIGHT = set()   # documents with parts that _straighten has moved before the solve: looked at after it


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def _log(site, err):
    App.Console.PrintLog("FreeCAD: asmrebuild %s: %s\n" % (site, err))


def state(asm):
    """What the assembly's parts are now: the change count of each part file, the shape of each part kept in the
    assembly's own file, and of each sketch there that a component pattern goes by."""
    from . import asmcpattern, asmgen
    out = set()
    try:
        out.update(asmcpattern.drivers(asm))
    except Exception as err:
        _log("state: patterns", err)
    for comp in ac.components(asm):
        try:
            target = comp.getLinkedObject(True)
            doc = target.Document
            if doc is asm.Document:
                own = [target] if hasattr(target, "Shape") else \
                    [o for o in target.OutListRecursive if hasattr(o, "Shape")]   # a Part container has none
                out.update((o.Name, o.Shape.hashCode()) for o in own)
            else:
                out.add((doc.Name, asmgen.gen(doc)))
        except Exception as err:
            _log("state", err)
    return tuple(sorted(out))


def nested(asm):
    """The assemblies inside this one, each once, the innermost first."""
    out, seen = [], {(asm.Document.Name, asm.Name)}

    def walk(top):
        for comp in ac.components(top):
            sub = getattr(comp, "LinkedObject", None) if ac.is_subassembly(comp) else None
            if getattr(sub, "TypeId", "") == "Assembly::AssemblyObject" and _key(sub) not in seen:
                seen.add(_key(sub))
                walk(sub)
                out.append(sub)
    walk(asm)
    return out


def _key(asm):
    return asm.Document.Name, asm.Name


def _changed(asm):
    """A part of this assembly, or of one inside it, is not what it was when the mates were looked at."""
    return any(_JUDGED.get(_key(a)) != state(a) for a in nested(asm) + [asm])


def in_force(asm):
    return [j for j in ac.mates(asm) if not getattr(j, "Suppressed", False) and not ac.mate_error(j)]


def _off(asm):
    return [j for j in in_force(asm) if not ac.satisfied(j)]


def _off_inside(asm):
    """A mate of a flexible subassembly inside a flexible one does not hold: FreeCAD's own solve leaves those out."""
    return bool(ac._nested_flexible(asm)) and any(not getattr(j, "Suppressed", False) and not ac.satisfied(j)
                                                  for j in ac._inner_mates(asm))


def _here(asm, places):
    return all(ac.same_place(c.Placement, places.get(c.Name, c.Placement), 1e-7) for c in ac._movable(asm))


def _frames(asm):
    """The mates' picks and frames are those of the parts as they are now: a Lock's frames agree with each other
    also where FreeCAD's own solve has put its parts by an old one."""
    from . import asmhold, asmpersist
    try:
        asmpersist.install()
        asmpersist.keep(asm)
        ac.sync_parts(asm)
        asmhold.sync(asm)
    except Exception as err:
        _log("frames", err)


def _patterns(asm):
    """Component patterns, and what else goes with the components, follow the rebuilt parts."""
    from . import asmcpattern, asmfeature
    for do in (asmcpattern.follow, asmfeature.follow):
        try:
            do(asm)
        except Exception as err:
            _log("patterns", err)


def _astray(asm, before):
    """FreeCAD's own solve has moved a part by a mate whose face is not there any more, to what had its number then."""
    from . import asmtrail
    moved = [c for c in ac._movable(asm) if not ac.same_place(c.Placement, before.get(c.Name, c.Placement), 1e-7)]
    for j in ac.mates(asm) if moved else ():
        refs = [r for r in (getattr(j, "Reference1", None), getattr(j, "Reference2", None)) if r and r[0] is not None]
        if any(asmtrail._lost(r[1]) for r in refs) and any(r[0] in moved for r in refs) and \
                not getattr(j, "Suppressed", False):
            return True
    return False


def _racks(asm, before, now):
    """FreeCAD's own solve has slid a rack along with its edge, by the edge from before the change: the parts go back
    to where they were and are solved by the edge as it is. False (and nothing done) when that does not hold."""
    ac._restore_placements(asm, before)
    _frames(asm)
    for part in ac.rack_slides(asm):
        ac._rack_seat(part)
    if not any(ac.mate_error(j) for j in ac.mates(asm)) and ac.solve(asm, before) and not _off(asm):
        _patterns(asm)
        return True
    ac._restore_placements(asm, now)
    for part in ac.rack_slides(asm):
        ac._rack_seat(part)
    return False


def settle(asm, before=None):
    """Every mate holds or is marked. before: where the components were before the rebuild. Returns the mates marked."""
    now = ac._save_placements(asm)
    if before is not None and ac.rack_slides(asm) and not _here(asm, before) and _racks(asm, before, now):
        return []
    _frames(asm)
    errors = [j for j in ac.mates(asm) if ac.mate_error(j)]
    if not _off(asm) and not errors and not _off_inside(asm):
        _patterns(asm)      # a solve does it
        # The assembly's own cuts were made on the changed parts only now: until then the mates held on the old faces.
        _frames(asm)
        if not _off(asm):
            return []
    if before is not None and not _here(asm, before) and (_off(asm) or _astray(asm, before)):
        ac._restore_placements(asm, before)     # not from half way
        _straighten(asm)                        # nor from parts turned against each other
        if _STRAIGHT and asm.Document.Name in _STRAIGHT:
            before = ac._save_placements(asm)
    before = before or now
    if ac.solve(asm, before):
        return []
    marked = []
    bad = _off(asm)
    if not bad:                     # a mate holds a pattern's copy back: the copy goes with its pattern, the mate shows it
        _patterns(asm)
        bad = _off(asm)
    for j in bad:
        ac._mark(j, False)
    ac.solve(asm, before)
    for j in bad if len(bad) > 1 else ():       # those that do hold with the ones above them in the tree
        start = ac._save_placements(asm)
        ac._mark(j, True)
        if not (ac.solve(asm, start) and ac.satisfied(j)):
            ac._restore_placements(asm, start)
            ac._mark(j, False)
    marked = [j for j in bad if ac.mate_error(j)]
    for j in marked:
        App.Console.PrintLog("FreeCAD: mate %s does not hold after the change\n" % j.Label)
    return marked


def _waits(asm):
    """A cut of asm's own is still on its part as it was: state() sees the cut body then, not the part behind it."""
    from . import asmfeature
    try:
        return asmfeature.waits(asm)
    except Exception as err:
        _log("waits", err)
        return False


def after(asm, before=None):
    """settle() for the assemblies inside this one and then for itself: SOLIDWORKS rebuilds them all. Each is computed
    where its parts are then. Returns the mates marked."""
    if _BUSY or not on():
        return []
    _BUSY.append(1)
    try:
        marked = []
        for sub in nested(asm):
            if _follow(sub) or _waits(sub) or _JUDGED.get(_key(sub)) != state(sub):
                marked += _settled(sub)
        _follow(asm)
        return marked + _settled(asm, _with_subs(asm, before))
    except Exception as err:
        _log("after", err)
        return []
    finally:
        _BUSY.pop()


def _with_subs(asm, before):
    """before, with the components of rigid subassemblies where their subassembly has them now. A mate in the
    subassembly has moved them, the assembly around it can only hold it as it is: with their old places a solve that did
    not get there showed them as they were, and no mate said so."""
    if before is None:
        return None
    return dict(before, **{mine.Name: mine.Placement for c in ac.components(asm) if ac.is_subassembly(c)
                           for _theirs, mine in _pairs(c, c.LinkedObject) if mine.Name in before})


def _pairs(comp, source):
    """[(component of the subassembly source, the same one as comp shows it here)], all the way down. A flexible one
    has its components where this assembly's mates put them."""
    if ac.is_flexible(comp) or source is None:
        return []
    from . import asmsubcut
    out, own, shown = [], ac.components(source), ac.sub_components(comp)
    for i, mine in enumerate(shown):
        theirs = asmsubcut.component(mine)
        if theirs not in own:
            theirs = own[i] if len(own) == len(shown) else None
        if theirs is None:
            continue
        out.append((theirs, mine))
        if ac.is_subassembly(theirs) and ac.is_subassembly(mine):
            out += _inner(mine, theirs)
    return out


def _inner(mine, theirs):
    """_pairs() of a subassembly inside a subassembly: a flexible one has its components where the subassembly around it
    put them."""
    if not ac.is_flexible(theirs):
        return _pairs(mine, theirs.LinkedObject)
    out = []
    for m, t in ac.pair(ac.sub_components(mine), ac.sub_components(theirs)):
        out.append((t, m))
        if ac.is_subassembly(t) and ac.is_subassembly(m):
            out += _inner(m, t)
    return out


def _follow(asm):
    """The subassemblies in asm show their components where they are in the subassembly now. True when one did not.
    An exploded view that moves parts of a subassembly keeps them where it shows them."""
    from . import asmexplode
    home = asmexplode.homes(asm)
    off = [c for c in ac.components(asm) if ac.is_subassembly(c) and not _shown(c, home)]
    if not off:
        return False
    view = asmexplode.apart(asm)
    if view is not None:
        asmexplode.collapse(asm, view)
    for comp in off:
        for _theirs, mine in _pairs(comp, comp.LinkedObject):
            if ac.is_subassembly(mine):
                mine.touch()
        comp.touch()
    asm.Document.recompute()
    for comp in off:
        for theirs, mine in _pairs(comp, comp.LinkedObject):
            if not ac.same_place(mine.Placement, theirs.Placement, 1e-7):
                mine.Placement = theirs.Placement
    if view is not None:
        asmexplode.explode(asm, view)
    return True


def _shown(comp, home):
    """home: the mated positions while the assembly is exploded."""
    return all(ac.same_place(home.get(mine.Name, mine.Placement), theirs.Placement, 1e-7)
               for theirs, mine in _pairs(comp, comp.LinkedObject))


def _marked(asm):
    """What FreeCAD would work out at a rebuild."""
    return {o.Name for o in asm.Document.Objects if "Touched" in o.State}


_PLAIN = ("Coincident", "Concentric", "Parallel", "Perpendicular", "Distance", "Angle", "Tangent")     # told by their two picks


def _inner_off(asm):
    """The flexible subassemblies in asm whose own mates hold in their file and not here."""
    def off(joints):
        return [j for j in joints if hasattr(j, "JointType") and not hasattr(j, "ObjectToGround")
                and ac.mate_type(j) in _PLAIN and not getattr(j, "Suppressed", False) and "Invalid" not in j.State
                and not ac.satisfied(j)]
    out = []
    for sub in ac._flexible_subs(asm):
        src = getattr(sub, "LinkedObject", None)
        here = [c for g in sub.Group if g.TypeId == "Assembly::JointGroup" for c in g.Group]
        if src is not None and (off(here) or _askew(sub)) and not off(ac.mates(src)):
            out.append(sub)
    if not out and _off_inside(asm):        # in one inside a flexible one: any of those around it
        out = [sub for sub in ac._flexible_subs(asm) if getattr(sub, "LinkedObject", None) is not None
               and any(ac.is_flexible(c) for c in ac.sub_components(sub)) and not _off_inside(sub.LinkedObject)
               and not off(ac._inner_mates(sub.LinkedObject))]
    return out


def _as_in_file(asm, sub, was):
    """[(part, place)]: the parts of the flexible subassembly sub to each other as in its file, where sub stands in asm. (They
    have their places in asm, not in sub: with those of the file itself the subassembly went to the origin.) was: the
    places before the rebuild; a solve that ends half way can have pushed all of it aside."""
    def walk(theirs, mine, to):
        twins = ac._twins(theirs, mine)
        for t in theirs:
            m = twins.get(t)
            if m is None:
                continue
            if ac.is_flexible(m):
                loose = ac.is_flexible(t)       # (rigid in the file: its parts have their places in it)
                src = m.LinkedObject.LinkedObject if ac.is_subassembly(m.LinkedObject) else m.LinkedObject
                yield from walk(ac.sub_components(t) if loose else ac.components(src), ac.sub_components(m),
                                to if loose else to.multiply(t.Placement))
            elif not ac.is_flexible(t):
                yield m, to.multiply(t.Placement)
    parts = list(walk(ac.components(sub.LinkedObject), ac.sub_components(sub), App.Placement()))
    if not parts:
        return []
    # from the part that a mate of asm holds, else the first one
    held = {n for j in ac.mates(asm) if not getattr(j, "Suppressed", False) for p in ("Reference1", "Reference2")
            for ref in [getattr(j, p, None)] if ref and ref[0] for text in ref[1]
            for n in [ref[0].Name] + text.split(".")[:-1]}
    first, its = next(((m, q) for m, q in parts if m.Name in held), parts[0])
    move = _facing(asm, first, was.get(first.Name, first.Placement)).multiply(its.inverse())
    return [(m, move.multiply(q)) for m, q in parts]


def _facing(asm, part, place):
    """place for part, a part of a flexible subassembly, turned (where it stands) until the pick of the mate of asm that
    holds it is along the other one, the nearer way round. The part can have been thrown over itself, and from a whole
    subassembly turned against its mate FreeCAD's solver went on without an end as well."""
    import UtilsAssembly
    from . import asmpose
    z = App.Vector(0, 0, 1)
    for joint in ac.mates(asm):
        if getattr(joint, "Suppressed", False) or "Invalid" in joint.State or ac.mate_error(joint) or \
                ac.mate_type(joint) not in _ALONG or not hasattr(joint, "Placement1"):
            continue
        refs = (joint.Reference1, joint.Placement1), (joint.Reference2, joint.Placement2)
        mine = [bool(ref and ref[0] and any(part.Name in [ref[0].Name] + text.split(".")[:-1] for text in ref[1]))
                for ref, _plc in refs]
        if mine[0] == mine[1]:
            continue
        try:        # two faces or two axes: an edge on a face, or a plane on a cylinder, can be right at any angle
            kinds = {asmpose.element_kind(ac.element(ref[0], ref[1][0])) for ref, _plc in refs}
        except Exception:
            continue
        if ac.mate_type(joint) in ("Lock", "Tangent") or not (kinds == {"plane"} or kinds <= {"cylinder", "cone", "circle"}):
            continue
        ways = [UtilsAssembly.getJcsGlobalPlc(plc, ref).Rotation.multVec(z) for ref, plc in refs]
        own, other = ways if mine[0] else ways[::-1]
        own = place.Rotation.multiply(part.Placement.Rotation.inverted()).multVec(own)
        along = own.dot(other)
        if abs(along) < 1 - 1e-12:
            return App.Placement(place.Base, App.Rotation(own, other if along >= 0 else other * -1).multiply(place.Rotation))
        return place
    return place


_ALONG = ("Coincident", "Concentric", "Parallel", "Distance", "Tangent", "Hinge", "Lock")


def _tilts(joint):
    """One of the mate's picks is a ball, a point or a shape without a direction of its own: the part may stand at any angle
    there, and stays where it was put."""
    from . import asmpose
    try:
        return any(asmpose.element_kind(ac.element(ref[0], ref[1][0])) in ("ball", "point", None)
                   for ref in (joint.Reference1, joint.Reference2))
    except Exception:
        return True


def _askew(sub):
    """A mate of the flexible subassembly sub has its two picks turned against each other, compared with the file: by more
    than 5 degrees, or by more than half a degree while they are also more than 1 mm off each other. (Moved without a turn,
    as after a changed Distance, FreeCAD's solver gets there, and what may slide or turn freely stays where it is.)"""
    import UtilsAssembly
    src, z = sub.LinkedObject, App.Vector(0, 0, 1)
    if getattr(src, "TypeId", "") == "Assembly::AssemblyLink":
        src = src.LinkedObject
    if src is None:
        return False
    twins = ac._twins(ac.components(src), ac.sub_components(sub))
    for joint in ac.mates(src):
        kind = ac.mate_type(joint)
        if getattr(joint, "Suppressed", False) or "Invalid" in joint.State or kind not in _ALONG or \
                not hasattr(joint, "Placement1"):
            continue
        if kind != "Lock" and _tilts(joint):
            continue
        there, here = [], []
        for ref, plc in ((joint.Reference1, joint.Placement1), (joint.Reference2, joint.Placement2)):
            mine = twins.get(ref[0]) if ref else None
            if mine is None:
                break
            frame = UtilsAssembly.getJcsGlobalPlc(plc, ref)
            there.append(frame)
            here.append(mine.Placement.multiply(ref[0].Placement.inverse()).multiply(frame))
        if len(here) < 2:
            continue
        ways = [[f.Rotation.multVec(z) for f in pair] for pair in (there, here)]
        along, now = [a.dot(b) for a, b in ways]
        if abs(along) < 0.999:
            continue
        now = now if along > 0 else -now
        if now < 0.99619:       # 5 degrees
            return True
        if now < 0.99996 and kind != "Parallel":        # half a degree
            gaps = [pair[1].Base - pair[0].Base for pair in (there, here)]
            if kind in ("Concentric", "Hinge"):         # across the axis, else along the normal
                off = abs(gaps[0].cross(ways[0][0]).Length - gaps[1].cross(ways[1][0]).Length)
            else:
                off = abs(gaps[0].dot(ways[0][0]) - gaps[1].dot(ways[1][0]))
            if off > 1:
                return True
    return any(_askew(m) for m in ac.sub_components(sub) if ac.is_flexible(m))


def _straighten(asm):
    """Before FreeCAD solves: a flexible subassembly whose parts stand turned against each other gets them as in its file.
    From there FreeCAD's solver went on without an end (FreeCAD stood still, and what was not saved was lost), or it
    left a part turned over."""
    subs = ac._flexible_subs(asm)
    if not subs:
        return
    from . import asmexplode
    views = [asm.Document.getObject(view) for name, view in list(asmexplode.EXPLODED) if name == asm.Document.Name]
    if any(view is not None and asmexplode.is_exploded(view) for view in views):
        return
    for sub in subs:
        try:
            if _askew(sub):
                for mine, place in _as_in_file(asm, sub, {}):
                    if not ac.same_place(mine.Placement, place, 1e-9):
                        mine.Placement = place
                _STRAIGHT.add(asm.Document.Name)
        except Exception as err:
            _log("straighten", err)


def _inner_settled(asm, was):
    """A flexible subassembly's own mates changed in its file, and FreeCAD's solver did not get there from where the parts
    stood here: it left them half way, turned as well, and no mate said so. In the file they hold: from there it goes."""
    off = _inner_off(asm)
    if not off:
        return
    there = ac._save_placements(asm)
    for sub in off:
        for mine, place in _as_in_file(asm, sub, was):
            if not ac.same_place(mine.Placement, place, 1e-9):
                mine.Placement = place
    if ac.solve(asm) and not _inner_off(asm):
        return
    ac._restore_placements(asm, there)
    App.Console.PrintWarning("FreeCAD: mates in %s do not hold in this assembly. Move its parts near to where they belong, "
                             "then Rebuild.\n" % ", ".join(c.Label for c in off))


def _still(asm):
    """{name: placement} of the Fixed components, which no recompute is to move. Not in an exploded view, and not one whose
    place an equation gives. (A flexible subassembly has its place in its own components.)"""
    from . import asmexplode
    if asmexplode.apart(asm) is not None:
        return {}
    return {c.Name: App.Placement(c.Placement) for c in ac.grounded(asm)
            if c.TypeId == "App::Link" or c.TypeId == "Assembly::AssemblyLink" and not ac.is_flexible(c)
            if not any(path.lstrip(".").startswith("Placement") for path, _text in c.ExpressionEngine)}


def _strayed(asm):
    """Looks, when a recompute is through, whether FreeCAD's own solve in it has moved a Fixed component: its solver holds
    it by a constraint like the others, and stops with it turned or pushed aside when another part stood far off."""
    name = asm.Document.Name
    was, now, astray = _FIXED.pop(name), _still(asm), _ASTRAY.get(name, {})
    for n, place in was.items():
        if n in now and not ac.same_place(now[n], place, 1e-9):
            first = astray.get(n)
            astray[n] = (first[0] if first and ac.same_place(first[1], place, 1e-9) else place), now[n]
    if astray:
        _ASTRAY[name] = astray
    return bool(astray)


def _back(asm):
    """Those go back, and what is mated to them with them as one. (Not one that was given another place since.)"""
    now = _still(asm)
    stand = {n: (asm.Document.getObject(n), was) for n, (was, then) in _ASTRAY.pop(asm.Document.Name, {}).items()
             if n in now and ac.same_place(now[n], then, 1e-9)}
    if stand and not ac._turn_back(asm, stand):
        ac.solve(asm)


def _settled(asm, before=None):
    _back(asm)
    was, due = ac._save_placements(asm), _marked(asm)
    marked = settle(asm, before)
    _inner_settled(asm, before or was)
    # (due: a cut made anew on a part that has changed marks its component, and nothing after it clears that mark in an
    # assembly without mates: every Save asked for one more rebuild)
    if not _here(asm, was) or _marked(asm) - due:
        there = ac._save_placements(asm)
        asm.Document.recompute()
        if _off(asm):               # FreeCAD's own solve in it moved them again
            ac._restore_placements(asm, there)
            for c in ac._movable(asm):
                c.purgeTouched()
    _JUDGED[_key(asm)] = state(asm)
    return marked


def rebuilt(doc, before=None):
    """Rebuild was pressed."""
    asm = ac.assembly_of(doc)
    if asm is not None:
        _WAITING.discard(doc.Name)
        from . import asmfeature
        try:
            asmfeature.ask(asm)
        except Exception as err:
            _log("ask", err)
        after(asm, before or _BEFORE.pop(doc.Name, None))


# ---------------------------------------------------------------- FreeCAD's own recomputes
def _busy_page():
    from . import whatswrong
    return whatswrong._page_open() or whatswrong._hands_busy()


def starts(doc):
    """A recompute starts: where the components are."""
    asm = ac.assembly_of(doc) if on() and not _BUSY else None
    if asm is not None:
        _FIXED[doc.Name] = _still(asm)
    if _BUSY or doc.Name in _WAITING or not on():
        return
    _note(doc)
    asm = ac.assembly_of(doc)
    if asm is not None:
        _straighten(asm)


def _note(doc):
    asm = ac.assembly_of(doc)
    if asm is not None:
        _BEFORE[doc.Name] = ac._save_placements(asm)


def ended(doc):
    """A recompute is through. When a part has changed since the mates were last looked at, they are looked at now."""
    if _BUSY or App.isRestoring():
        return
    name, asm = doc.Name, ac.assembly_of(doc)
    astray = asm is not None and name in _FIXED and _strayed(asm)
    if name in _WAITING or name not in _BEFORE:
        return
    turned = name in _STRAIGHT
    _STRAIGHT.discard(name)
    if asm is None or not (turned or astray or _changed(asm) or ac.rack_slides(asm) and not _here(asm, _BEFORE[name])):
        _BEFORE.pop(name, None)
        return
    _look_soon(name)


def part_driven(doc):
    """An equation in the assembly has just changed a part, at the end of the assembly's own recompute (FreeCAD does not
    run another one in there): the mates on the part are looked at right after it."""
    if not _BUSY and doc.Name not in _WAITING and on():
        _note(doc)
        _look_soon(doc.Name)


def _look_soon(name):
    _WAITING.add(name)

    def look(active):
        if name not in _WAITING:
            return                      # Rebuild did it
        _WAITING.discard(name)
        from . import safetimer
        if safetimer.rebuilding() or getattr(active, "Transacting", False) or _busy_page():
            return                      # at the next recompute
        asm = ac.assembly_of(active)
        before = _BEFORE.pop(name, None)
        if asm is not None and after(asm, before):
            from . import whatswrong
            whatswrong.after_recompute(active)
    from . import asmgen
    asmgen.after_load(name, look)


def forget(doc):
    for kept in (_BEFORE, _FIXED, _ASTRAY):
        kept.pop(doc.Name, None)
    for key in [k for k in _JUDGED if k[0] == doc.Name]:
        del _JUDGED[key]
    _WAITING.discard(doc.Name)
