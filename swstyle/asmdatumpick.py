# SPDX-License-Identifier: LGPL-2.1-or-later
"""A mate on a reference plane, axis, point or coordinate system of a part stays on that one, or shows that it is gone.

Such a pick has no face or edge number, only the object's name ("Plane."). When the plane was deleted in the part the
mate had nothing to stand on, nothing told so, and the part jumped to the origin. The next plane drawn in the part got
the same name and took the mate over. FreeCAD gives every object of a file a number (ID): the mate keeps that of the
one it was made on, in a property that is saved with it. Gone, or another one under the name: the mate waits, as one on
a lost face does (What's Wrong, View Mates). Undo of the deletion brings the object back, and the mate with it."""
import json

import FreeCAD as App

from . import asmhome

PROP = "FwMateDatums"
_KNOWN = {}         # (document, mate, pick) -> [component, "Plane.", the part it is in, its ID there]
_NEW = set()        # picked anew: written into the property with the pick


def _trail():
    from . import asmtrail
    return asmtrail


def _bare(sub):
    return str(sub).lstrip("?")


def _object(comp, sub):
    """The object the pick is on, or None."""
    try:
        got = comp.getSubObject(_bare(sub), 1)
    except Exception:
        return None
    if got is None or got is comp:
        return None
    return got if got.isAttachedToDocument() and got.ID not in _going(got.Document) else None


def _going(doc):
    return {i for name, i in _DELETING if name == doc.Name}


_DELETING = []      # FreeCAD tells of a deletion while the object can still be found


def _record(comp, sub, obj):
    """An instance in its own configuration shows a copy of the part, made anew with each change: asmhome tells which
    object of the part each one stands for."""
    uid, _name, ident = asmhome.part_id(obj)
    return [comp.Name, asmhome.path_out(comp, _bare(sub)), uid, 0 if _unread(comp, obj) else ident]


def _unread(comp, obj):
    """In a copy that can't be told object by object (it is not finished, or the part was edited since)."""
    if getattr(comp, "LinkCopyOnChange", "Disabled") == "Disabled" or obj.Document is not comp.Document:
        return False
    home = asmhome.of(obj)
    return home is None or not home.whole


def _saved(j, prop):
    try:
        return json.loads(getattr(j, PROP, "") or "{}").get(prop)
    except Exception:
        return None


def _known(j, prop, comp, sub):
    """(what was known of the pick, the name it has now), while the component shows that part."""
    key, found = (j.Document.Name, j.Name, prop), []
    for rec in (_KNOWN.get(key), None if key in _NEW else _saved(j, prop)):
        if rec is not None and rec[0] == comp.Name:
            way = asmhome.path_in(comp, rec[1])
            if _part(comp, way) in (None, rec[2]):
                found.append((rec, way))
    return next((x for x in found if x[1] == _bare(sub)), found[0] if found else (None, _bare(sub)))


def _part(comp, sub):
    """The Uid of the file the pick is in: that of the object, or (gone) of what holds it."""
    parts = _bare(sub).split(".")[:-1]
    while True:
        try:
            got = comp.getSubObject(".".join(parts) + ".", 1) if parts else comp.getLinkedObject(True)
        except Exception:
            got = None
        if got is not None and got is not comp:
            return asmhome.part_id(got.getLinkedObject(True))[0]
        if not parts:
            return None
        parts.pop()


def follow(j, prop, comp, subs):
    """asmtrail.follow() for a pick without a face, edge or point. None: not known; else the number of changes made."""
    if not str(subs[0]) or "." not in str(subs[0]):
        return None
    trail, key = _trail(), (j.Document.Name, j.Name, prop)
    lost, (rec, way) = trail._lost(subs), _known(j, prop, comp, subs[0])
    obj = _object(comp, way)
    if rec is None:
        if obj is None or lost:
            return None
        _KNOWN[key] = _record(comp, subs[0], obj)
        return 0
    _KNOWN[key] = rec
    if obj is not None and rec[3] and _unread(comp, obj):
        return 0                    # looked at again when that is through
    here = obj is not None and rec[3] in (0, asmhome.part_id(obj)[2])
    if here is not lost and way == _bare(subs[0]):
        return 0
    try:
        trail._set(j, prop, comp, [("" if here else "?") + way] * len(subs))
    except Exception as err:
        App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, err))
        return 0
    App.Console.PrintLog("FreeCAD: mate %s: its %s (%s) is %s\n"
                         % (j.Label, prop, way, "there" if here else "no longer in the part"))
    return 1


def picked(j, prop):
    """The user picked anew, or the mate was made."""
    key = (j.Document.Name, j.Name, prop)
    _KNOWN.pop(key, None)
    _NEW.add(key)


def undone(j, prop):
    """Undo or Redo put an older reference back: what is saved with it counts."""
    key = (j.Document.Name, j.Name, prop)
    _KNOWN.pop(key, None)
    _NEW.discard(key)


def is_new(j):
    return any((j.Document.Name, j.Name, p) in _NEW for p in _picks(j))


def _picks(j):
    trail = _trail()
    return list(trail._MAIN) + trail.others(j)


def store(j):
    """What is known of the mate's picks, written into its property."""
    out = {}
    for prop in _picks(j):
        got, key = _trail()._get(j, prop), (j.Document.Name, j.Name, prop)
        if got is not None and not any(_trail().split(x)[1] for x in got[1]):
            follow(j, prop, *got)
            rec = _known(j, prop, got[0], got[1][0])[0]
            if rec is not None:
                out[prop] = rec
        _NEW.discard(key)
    if not out and PROP not in j.PropertiesList:
        return
    if PROP not in j.PropertiesList:
        j.addProperty("App::PropertyString", PROP, "FreeWorks", "Which plane, axis or point of a part the mate is on")
        j.setPropertyStatus(PROP, ["Hidden", "Output", "NoRecompute"])
    text = json.dumps(out, sort_keys=True) if out else ""
    if getattr(j, PROP) != text:
        setattr(j, PROP, text)


def describe(comp, sub):
    """What a pick without a face or edge number is on, to find it in another part: [type, role in an Origin or "",
    label, type of what holds it]. None for any other pick."""
    obj = _object(comp, sub) if str(sub).endswith(".") else None
    if obj is None:
        return None
    return [obj.TypeId, getattr(obj, "Role", ""), obj.Label, _holder(obj)]


def _holder(obj):
    box = obj.getParentGeoFeatureGroup()
    return box.TypeId if box is not None else ""


def same_in(comp, sub, told):
    """Replace Components: the pick on the new part that describe() told of the old one: the same plane or axis of its
    Origin, or a plane, axis or point of the same kind and name. None: it has none, or several to choose from."""
    root = comp.getLinkedObject(True)
    found = [path for path, obj in _datums(root) if [obj.TypeId, getattr(obj, "Role", "")] == told[:2]
             and (told[1] or obj.Label == told[2])]
    if _bare(sub) in found:
        return _bare(sub)
    if len(found) > 1:
        found = [p for p in found if _holder(root.getSubObject(p, 1)) == told[3]]
    return found[0] if len(found) == 1 else None


def _datums(box, path=""):
    """(pick, object) of every reference plane, axis, point and Origin element in a part."""
    origin = getattr(box, "Origin", None)
    if origin is not None:
        for obj in origin.OriginFeatures:
            yield "%s%s.%s." % (path, origin.Name, obj.Name), obj
    for obj in getattr(box, "Group", ()):
        if obj is origin:
            continue
        if getattr(obj, "Group", None) and path.count(".") < 8:
            yield from _datums(obj, path + obj.Name + ".")
        else:
            yield path + obj.Name + ".", obj


def mates_on(dname):
    """(document, name) of the mates known to be on something in this document."""
    doc = App.listDocuments().get(dname)
    return {k[:2] for k, rec in _KNOWN.items() if doc is not None and rec[2] == str(doc.Uid)}


def forget(dname, jname=None):
    for k in [k for k in _KNOWN if k[0] == dname and jname in (None, k[1])]:
        _KNOWN.pop(k, None)
    for k in [k for k in _NEW if k[0] == dname and jname in (None, k[1])]:
        _NEW.discard(k)


def deleting(obj):
    """An object is being deleted: the mates on it know it before anything is computed."""
    doc = obj.Document
    hit = [k for k, rec in _KNOWN.items() if rec[3] == obj.ID and rec[2] == str(doc.Uid)]
    if not hit or getattr(doc, "Transacting", False):
        return                          # (an Undo or Redo is looked at when it is through)
    from . import asmpersist
    _DELETING.append((doc.Name, obj.ID))
    try:
        for dname, jname in {k[:2] for k in hit}:
            home = App.listDocuments().get(dname)
            j = home.getObject(jname) if home is not None else None
            if j is not None:
                asmpersist.keep_joint(j, force=True)
    finally:
        _DELETING.pop()
