# SPDX-License-Identifier: LGPL-2.1-or-later
"""A sketch of the assembly (or a plane) that stands on a face of a component stays on that face when an assembly
cut or hole goes through the component.

FreeCAD keeps the face by its number. The shape a cut component shows has other numbers after each cut, and no history:
the sketch went to another face without a word, and its own cut with it. A cut can also take the whole face away, often
the sketch's own. So what the face is on the part WITHOUT the assembly's cuts is kept with the sketch, as for the mates
(asmfeature.PICK_PROP), and looked up again after each change:
- the cut component still has the face: the sketch is attached to it, by its number as it is now;
- the cuts took it away: the sketch holds its place on the part's own face (Attachment off, so nothing is in error);
- the part itself has the face no more: the sketch shows the missing face as an error and stays where it was.
A flat face that an earlier cut made (the floor of a pocket) is known by that cut (asmcutface); the same goes for it."""
import json
import re

import FreeCAD as App

from . import asmcore as ac
from . import asmcutface

# {"mode": the attachment's mode, "pick": as asmfeature._pick_of gives it, "offset": the attachment offset it needs to
# stand where it does once it is attached to the part's own face (FreeCAD can take another origin there)}.
# For a plane of the part the pick is [None, [its path], None, [""]]: a cut component has no planes in it.
# "had": the numbers the face has had on the component. On a face that a cut made there is also "cuts"
# (asmcutface.learn), "o": the face as it was then (point, normal), "p" and "f": the placement and the attachment offset
# the sketch had there, "r": its Map Reversed
PROP = "FwAsmCutPlane"
_LEARNT = {}        # (document, object, its ID) -> [the cut shape, {as PROP}]: a file from before PROP, as opened
_LOOKED = []        # [(component, what look() found)] not settled yet
_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _SEEN:
        _SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _attached(comp):
    """[(object, element name)] of what stands on one face, edge or point of a component."""
    from . import asmsubcut
    out, top = {}, asmsubcut.top(comp)
    for obj in top.InList:
        if obj.Name in out or not hasattr(obj, "AttachmentSupport"):
            continue
        support = obj.AttachmentSupport
        if len(support) == 1 and len(support[0][1]) == 1 and support[0][0].Name == top.Name and \
                support[0][0].Document.Name == top.Document.Name:
            on, names = asmsubcut.seen(support[0][0], list(support[0][1]))
            if on.Name == comp.Name:
                out[obj.Name] = (obj, names[0])
    return list(out.values())


def _on_cut(asm):
    """[(object, component, element name)] of what stands on the components that show an assembly cut."""
    from . import asmfeature as af
    return [(obj, comp, name) for comp in af._shown(asm) if af.cut_body(comp) is not None for obj, name in _attached(comp)]


def _known(obj, comp, name):
    """What was kept of the face, when obj still stands on that one (not after the user picked another)."""
    try:
        kept = json.loads(getattr(obj, PROP, "") or "{}")
    except ValueError:
        return None
    if not kept:
        learnt = _LEARNT.get((obj.Document.Name, obj.Name, obj.ID))
        kept = json.loads(learnt[1]) if learnt and learnt[0].isSame(comp.LinkedObject.Shape) else None
    if not kept or obj.MapMode not in (kept["mode"], "Deactivated") or \
            kept.get("r", obj.MapReversed) != obj.MapReversed:
        return None
    # a lost face can have a number it had before: after Undo the guard of the picks writes that one back (picksteps)
    same = kept["pick"][3] == [name.lstrip("?")] or name.startswith("?") and name[1:] in kept.get("had", [])
    return kept if same else None


def _new(obj, comp, name):
    """What obj stands on now, to be kept; None: that can't be told."""
    from . import asmfeature as af
    pick = af._pick_of(comp, af._local(comp.LinkedObject), [name])
    if not pick:
        return _new_on_cut(obj, comp, name)
    kept = {"mode": obj.MapMode, "pick": pick}
    if not _place(obj, comp, pick[1][0], obj.MapMode).isSame(obj.Placement, 1e-7):
        bare = _place(obj, comp, pick[1][0], obj.MapMode, App.Placement())
        offset = bare.inverse().multiply(obj.Placement)
        kept["offset"] = list(offset.Base) + list(offset.Rotation.Q)
    return kept


def _new_on_cut(obj, comp, name):
    """The same for a flat face that a cut made. name "?Face7": FreeCAD has lost the face, but the sketch still stands
    where it was, and only one cut has a face there."""
    from . import asmfeature as af
    if obj.MapMode != "FlatFace":
        return None
    if name.startswith("?"):
        at = obj.Placement.multiply(obj.AttachmentOffset.inverse())
        plane, points = (at.Base, at.Rotation.multVec(App.Vector(0, 0, -1 if obj.MapReversed else 1))), []
    else:
        face = af._local(comp.LinkedObject).getElement(name)
        if face.ShapeType != "Face" or face.Surface.TypeId != "Part::GeomPlane":
            return None
        points = [comp.Placement.multVec(v.Point) for v in face.Vertexes]
        plane = points[0], comp.Placement.Rotation.multVec(face.normalAt(0, 0))
    cuts = asmcutface.learn(asmcutface.Solids(ac.assembly_of(obj.Document)), obj, plane, points)
    if not cuts:
        return None
    name = name.lstrip("?")
    return {"mode": obj.MapMode, "pick": [None, [name], None, [name]], "cuts": cuts, "o": [list(v) for v in plane],
            "p": _numbers(obj.Placement), "f": _numbers(obj.AttachmentOffset), "r": obj.MapReversed}


def _numbers(at):
    return list(at.Base) + list(at.Rotation.Q)


def _placement(q):
    return App.Placement(App.Vector(*q[:3]), App.Rotation(*q[3:]))


def _on_cuts(obj, kept, solids):
    """Where obj stands on the face that its cuts have now, or None: it is gone."""
    plane = asmcutface.agreed(solids, kept["cuts"])
    if plane is None:
        return None
    at = asmcutface.shift([App.Vector(*v) for v in kept["o"]], plane).multiply(_placement(kept["p"]))
    offset = _placement(kept["f"])
    if not offset.isSame(obj.AttachmentOffset, 1e-9):       # the user gave it another one
        at = at.multiply(offset.inverse()).multiply(obj.AttachmentOffset)
    return at


def on_cuts(asm):
    """[(object, what was kept)] of what stands on faces that cuts made, also on a part that is being edited and has its
    cuts off for that long."""
    from . import asmfeature as af
    out = []
    for comp in af._links(asm):
        for obj, name in _attached(comp):
            kept = _known(obj, comp, name)
            if kept is not None and "cuts" in kept:
                out.append((obj, kept))
    return out


def place_on_cuts(obj, kept, solids):
    try:
        at = _on_cuts(obj, kept, solids)
        if at is not None and not obj.Placement.isSame(at, 1e-9):
            _settled(obj, lambda: setattr(obj, "Placement", at))
    except Exception as err:
        _fw_log("asmcutsketch place on cuts", err)


def _on_part(comp, kept):
    """The names of the face on the part, None: it is gone. On a face that a cut made: the one it had."""
    from . import asmfeature as af
    if "cuts" in kept:
        there = asmcutface.agreed(asmcutface.Solids(ac.assembly_of(comp.Document)), kept["cuts"])
        return None if there is None else kept["pick"][1]
    return kept["pick"][1] if kept["pick"][2] is None else af._on_part(comp, kept["pick"])


def _is_element(name):
    return re.match(r"(Face|Edge|Vertex)\d+$", name.rpartition(".")[2]) is not None


def _offset(kept):
    """The attachment offset obj is to get, or None: the one it has."""
    return _placement(kept["offset"]) if kept.get("offset") else None


def _keep(obj, kept):
    if PROP not in obj.PropertiesList:
        if kept is None:
            return
        obj.addProperty("App::PropertyString", PROP, "FreeCAD",
                        "What its face is on the part without the assembly's cuts")
        obj.setPropertyStatus(PROP, ["Hidden", "Output", "NoRecompute"])
    if kept and kept["pick"][3][0]:
        now = kept["pick"][3][0]
        kept = dict(kept, had=[n for n in kept.get("had", []) if n != now][-8:] + [now])
    text = json.dumps(kept) if kept else ""
    if getattr(obj, PROP) != text:
        setattr(obj, PROP, text)


def _settled(obj, change):
    """change() sets what a rebuild of obj would come to by itself: obj is not left to be rebuilt for it."""
    touched = "Touched" in obj.State
    change()
    if not touched and "Invalid" not in obj.State:
        obj.purgeTouched()


def renamed(comp):
    """True when a sketch on a cut component stands on a face that has another name on comp's part now."""
    for obj, name in _attached(comp):
        try:
            kept = _known(obj, comp, name)
            if kept is None:
                continue
            names = _on_part(comp, kept)
            if name.startswith("?") if names else not name.startswith("?"):
                return True             # it is back, or gone and not told yet
            if names and names != kept["pick"][1]:
                return True
        except Exception as err:
            _fw_log("asmcutsketch renamed", err)
    return False


def look(comp):
    """Before comp's shape changes: [(object, what was kept or None, its attachment's mode, the element's names on
    comp's own part as it is now, None: the part has it no more)]. What nothing is known of is left as it is. The others
    are taken off the component until settle(): FreeCAD would put them on the element that has their number then."""
    from . import asmfeature as af
    out = []
    for obj, name in _attached(comp):
        try:
            body = af.cut_body(comp)
            kept = _known(obj, comp, name)
            if body is None and not (kept and "cuts" in kept):
                if obj.MapMode != "Deactivated" and name and not name.startswith("?"):
                    out.append((obj, None, obj.MapMode, [name]))
                    _attach(obj, comp, "", "Deactivated", None)
                continue
            if (kept is None or "offset" in kept) and name and obj.MapMode != "Deactivated" and af._same_part(body):
                kept = _new(obj, comp, name)
            if kept is not None:
                names = _on_part(comp, kept)
                out.append((obj, kept, kept["mode"], names))
                if names is not None:
                    _attach(obj, comp, "", "Deactivated", None)
                    if "offset" in kept:
                        obj.AttachmentOffset = _offset(kept)
                        del kept["offset"]
        except Exception as err:
            _fw_log("asmcutsketch look", err)
    if out:
        _LOOKED.append((comp, out))
    return out


def settle(comp, looked):
    """After comp's shape changed: what look() found, on the shape as it is now."""
    from . import persistrefs
    _LOOKED[:] = [x for x in _LOOKED if x[1] is not looked]
    for obj, kept, mode, names in looked:
        try:
            _settle(comp, obj, kept, mode, names)
            _heal(obj)
            persistrefs.forget(obj, "AttachmentSupport")        # it looks for the face by what it was before the cut
        except Exception as err:
            _fw_log("asmcutsketch settle", err)
            _say_lost(comp, obj, kept, mode, names)


def _say_lost(comp, obj, kept, mode, names):
    """settle() stopped halfway: obj is off its component, and would stay where it is without a word when the part
    changes. A missing face is an error the user sees."""
    from . import asmsubcut
    try:
        if obj.MapMode != "Deactivated" and "Invalid" in obj.State or kept is None and not names:
            return              # (taken off its component again, it still has the error of the time before)
        name = (names or [kept["pick"][1][0]])[0].rpartition(".")[2]
        obj.AttachmentSupport = [asmsubcut.pick(comp, ["?" + name])]
        obj.MapMode = mode
        obj.touch()
    except Exception as err:
        _fw_log("asmcutsketch say lost", err)


def settle_left():
    """The cuts were left by an error between look() and settle(): no sketch may stay off its component."""
    for comp, looked in list(_LOOKED):
        settle(comp, looked)


def _settle_on_cut(comp, obj, kept, names):
    """The same on a face that a cut made: place_on_cuts() has put obj where it belongs."""
    from . import asmfeature as af, asmtools
    cut = af.cut_body(comp) is not None
    if names is None or not cut and comp not in asmtools._UNCUT:
        return _lost(comp, obj, kept)
    there = _flat_there(comp, obj, kept["mode"]) if cut else None
    kept["pick"] = [None, [there or names[0]], None, [there or ""]]
    _attach(obj, comp, there or "", kept["mode"] if there else "Deactivated", obj.Placement)
    _keep(obj, kept)


def _flat_there(comp, obj, mode):
    """The name of a flat face on which FreeCAD would put obj just where it stands, or None."""
    from . import asmfeature as af
    at = comp.Placement.inverse().multiply(obj.Placement).multiply(obj.AttachmentOffset.inverse())
    normal = at.Rotation.multVec(App.Vector(0, 0, -1 if obj.MapReversed else 1))
    for i, face in enumerate(af._local(comp.LinkedObject).Faces):
        if face.Surface.TypeId == "Part::GeomPlane" and abs((face.Surface.Position - at.Base).dot(normal)) < 1e-6 and \
                face.normalAt(0, 0).dot(normal) > 1 - 1e-9:
            name = "Face%d" % (i + 1)
            if _place(obj, comp, name, mode, shown=True).isSame(obj.Placement, 1e-7):
                return name
    return None


def _settle(comp, obj, kept, mode, names):
    from . import asmfeature as af
    if kept and "cuts" in kept:
        return _settle_on_cut(comp, obj, kept, names)
    body = af.cut_body(comp)
    if body is None:                    # no cut left: the part's own face, by its own name
        if names is None:
            return _lost(comp, obj, kept)
        _attach(obj, comp, names[0], mode, _place(obj, comp, names[0], mode))
        return _keep(obj, None)
    if names is None:
        return _lost(comp, obj, kept)
    if not _is_element(names[0]):
        _attach(obj, comp, "", "Deactivated", _place(obj, comp, names[0], mode))
        return _keep(obj, {"mode": mode, "pick": [None, names, None, [""]]})
    own = af.source(body)
    whole = af._local(own)
    there = af._uncut(own, whole, names[0], af._local(body))
    state = af._state_of(body)
    was = kept["pick"] if kept else None
    history = was[2] if was and was[:2] == [state, names] else af._history(comp, own, whole, names)
    place = _place(obj, comp, names[0], mode)
    if there and not _place(obj, comp, there, mode, shown=True).isSame(place, 1e-7):
        there = None            # FreeCAD would turn the sketch in its plane: it holds its place as well
    _attach(obj, comp, there or "", mode if there else "Deactivated", place)
    _keep(obj, {"mode": mode, "pick": [state, names, history, [there or ""]],
                "had": kept.get("had", []) if kept else []})


def _lost(comp, obj, kept):
    """The part has the face no more: FreeCAD shows the missing face at the sketch, which stays where it was."""
    from . import asmsubcut
    now = asmsubcut.seen(obj.AttachmentSupport[0][0], list(obj.AttachmentSupport[0][1]))[1]
    name = now[0].lstrip("?") or kept["pick"][1][0].rpartition(".")[2]
    obj.AttachmentSupport = [asmsubcut.pick(comp, ["?" + name])]
    if obj.MapMode != kept["mode"]:
        obj.MapMode = kept["mode"]
    _still(obj)
    kept["pick"][3] = [name]
    _keep(obj, kept)


def _attach(obj, comp, name, mode, place):
    from . import asmsubcut
    on, names = asmsubcut.pick(comp, [name])

    def change():
        if mode == "Deactivated" and obj.MapMode != mode:
            obj.MapMode = mode          # first: FreeCAD places the sketch at once on what is set next
        if [(c.Name, tuple(s)) for c, s in obj.AttachmentSupport] != [(on.Name, tuple(names))]:
            obj.AttachmentSupport = [(on, names)]
        if obj.MapMode != mode:
            obj.MapMode = mode
        if place is not None and not obj.Placement.isSame(place, 1e-9):
            obj.Placement = place
        if mode == "Deactivated":
            _still(obj)
    _settled(obj, change)


def _still(obj):
    """FreeCAD's assembly holds what has a read-only placement, and deletes its hold (a step of its own, which takes
    Redo away) once it has not: a sketch that is held here stands as firmly as an attached one."""
    if "ReadOnly" not in obj.getPropertyStatus("Placement"):
        obj.setPropertyStatus("Placement", "ReadOnly")


def _heal(obj):
    """FreeCAD tried to rebuild obj before its face was back, and does not try again: the error would stay."""
    if "Invalid" in obj.State and not obj.AttachmentSupport[0][1][0].startswith("?") and obj.recompute():
        obj.purgeTouched()


def after_step(doc):
    """After an Undo, Redo or Cancel (asmundo) that put a sketch's support back before its component's shape: FreeCAD
    could not place the sketch then and took it for one that is not attached."""
    try:
        objects = doc.Objects
    except (ReferenceError, RuntimeError):      # the step closed it
        return
    for obj in objects:
        try:
            if "MapMode" in obj.PropertiesList and obj.AttachmentSupport and (
                    obj.MapMode != "Deactivated" or getattr(obj, PROP, "")):
                _still(obj)
                if getattr(obj, PROP, ""):
                    _heal(obj)
        except Exception as err:
            _fw_log("asmcutsketch after_step", err)


def _place(obj, comp, name, mode, offset=None, shown=False):
    """Where obj stands on an element of comp's own part (shown: of comp as it shows), worked out by FreeCAD's own
    attachment."""
    import Part
    from . import asmfeature as af, asmsubcut
    own = af.own_part(comp)
    on, names = asmsubcut.pick(comp, [name]) if shown else (own, [name])
    engine = Part.AttachEngine(obj.AttacherType)
    engine.readParametersFromFeature(obj)
    engine.References = [(on, names[0])]
    engine.Mode = mode
    engine.AttachmentOffset = obj.AttachmentOffset if offset is None else offset
    engine.Reverse = obj.MapReversed
    engine.Parameter = obj.MapPathParameter
    at = engine.calculateAttachedPlacement(obj.Placement)
    return at if shown else comp.Placement.multiply(own.Placement.inverse()).multiply(at)


def place(asm):
    """Before the cuts are made again: every sketch on a cut component goes to where its face is on the part as it is
    now, so that the cut is right at once."""
    from . import asmfeature as af
    for obj, comp, name in _on_cut(asm):
        try:
            kept = _known(obj, comp, name)
            if kept is None or "cuts" in kept or "offset" in kept and af._same_part(comp.LinkedObject):
                continue                # (nothing is known, it has its turn later, or it stands where it was drawn)
            names = _on_part(comp, kept)
            if names is None:
                continue
            at = _place(obj, comp, names[0], kept["mode"], _offset(kept))
            if not obj.Placement.isSame(at, 1e-9):
                _settled(obj, lambda o=obj, p=at: setattr(o, "Placement", p))
        except Exception as err:
            _fw_log("asmcutsketch place", err)


def store(asm, write=True):
    """What every sketch on a cut component stands on, while the part is still the one the cut was made from. Before the
    assembly is saved and with a new sketch; write=False: only remembered, a file just opened is not changed."""
    from . import asmfeature as af
    for obj, comp, name in _on_cut(asm):
        try:
            body = comp.LinkedObject
            if not name and getattr(obj, PROP, ""):
                _still(obj)             # (a file does not say so)
            if not name or obj.MapMode == "Deactivated" or getattr(obj, PROP, "") and \
                    _known(obj, comp, name) or not af._same_part(body):
                continue
            kept = _new(obj, comp, name)
            if kept and write:
                _settled(obj, lambda o=obj, k=kept: _keep(o, k))
            elif kept:
                _LEARNT[(obj.Document.Name, obj.Name, obj.ID)] = [body.Shape, json.dumps(kept)]
        except Exception as err:
            _fw_log("asmcutsketch store", err)


def forget(doc):
    """A document was closed."""
    for key in [k for k in _LEARNT if k[0] == doc.Name]:
        del _LEARNT[key]
