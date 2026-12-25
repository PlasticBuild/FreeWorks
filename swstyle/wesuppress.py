# SPDX-License-Identifier: LGPL-2.1-or-later
"""Suppress and Unsuppress for the features of a weldment.

A suppressed member feature still makes its members, so that it goes on knowing the lines of its sketch, but they are
hidden and nothing counts them: not the cut list, not a later feature. A suppressed feature on the members (a trim, an end
cap, a cut ...) makes nothing. What needs a suppressed feature is suppressed with it, as in SOLIDWORKS, and remembers for
which one: the bodies that could tell are gone by then.
"""
import json

import FreeCAD as App

SWITCH, BUILT, FOR, HAD, SHOWN, PARKED = ("Suppressed", "SuppressedBuilt", "SuppressedFor", "SuppressedBodies",
                                          "SuppressedShown", "SuppressedSource")


def off(obj):
    return bool(getattr(obj, SWITCH, False))


def can(obj):
    """True for a feature of a weldment that Suppress works on."""
    kind = type(getattr(obj, "Proxy", None)).__module__.rpartition(".")[2]
    if not kind.startswith("we") and getattr(obj, "TypeId", "") != "Part::Mirroring":
        return False
    from . import wedelete
    return wedelete.can_ask(obj) and not wedelete.is_system(obj)


def _all(doc):
    from . import webodycut, wecopies, wedelete
    return [o for o in wedelete.features(doc) + [c for c, _link in wecopies.copies(doc)] if not webodycut.is_follower(o)]


def _hidden(obj, kind, name, text):
    if name not in obj.PropertiesList:
        obj.addProperty(kind, name, "Base", text)
        obj.setEditorMode(name, 2)


def ready(doc):
    """Each feature gets the property that the menus look for. That is no reason to rebuild it."""
    if not concerned(doc):
        return
    for obj in _all(doc):
        if SWITCH not in obj.PropertiesList:
            still = "Touched" not in obj.State
            obj.addProperty("App::PropertyBool", SWITCH, "Base", "Suppress: the feature is left out")
            if still:
                obj.purgeTouched()


def due(doc):
    """True when a feature was suppressed or brought back and the weldment does not show it yet."""
    return any(off(o) != getattr(o, BUILT, False) for o in _all(doc))


# ---------------------------------------------------------------- who goes with whom
def _direct(cur, users):
    """What needs cur itself."""
    from . import confirmdelete, suppress, wedelete, wemix
    if can(cur):
        rows = [o for o, _used in wedelete.children(cur)]
        names = wedelete._names(cur)
        return rows + [o for o in cur.Document.Objects if wemix.takes(o) and any(names.search('"%s"' % r) for r in wemix.members(o))]
    rows = []
    for obj in suppress._children(cur, users):
        obj = wedelete.owner(obj) or obj
        if not wedelete.is_row(obj) and not wedelete.is_system(obj) and obj is not cur:
            rows.append(obj)
    return rows


def _below(objs):
    """{name: [the features among and under objs that it was found from]}, sketches and planes left out in between."""
    from . import suppress
    users = suppress._users(objs[0].Document)
    found, todo = {}, [(o, o) for o in objs]
    seen = {o.Name for o in objs}
    while todo:
        cur, parent = todo.pop(0)
        for obj in _direct(cur, users):
            known = suppress._suppressible(obj)
            if known and obj is not parent:
                rows = found.setdefault(obj.Name, [])
                if parent.Name not in rows:
                    rows.append(parent.Name)
            if obj.Name not in seen:
                seen.add(obj.Name)
                todo.append((obj, obj if known else parent))
    return found


def dependents(obj):
    """suppress.dependents for a part with a weldment."""
    doc = obj.Document
    names = [n for n in _below([obj]) if n != obj.Name]
    todo = [obj.Name] + names
    noted = [(o, json.loads(getattr(o, FOR) or "[]")) for o in doc.Objects if FOR in o.PropertiesList and off(o)]
    while todo:                                 # those whose place on obj can't be read while they are off
        cur = todo.pop()
        for o, parents_ in noted:
            if cur in parents_ and o.Name not in names and o is not obj:
                names.append(o.Name)
                todo.append(o.Name)
    return sorted((doc.getObject(n) for n in names), key=lambda o: o.ID)


def parents(obj):
    """The suppressed features that obj needs."""
    from . import wecopies, wedelete
    doc, out, todo = obj.Document, [], [obj]
    gone = [o for o in _all(doc) if off(o)]
    while todo:
        cur = todo.pop()
        rows = [doc.getObject(n) for n in json.loads(getattr(cur, FOR, "") or "[]")]
        if can(cur):
            rows += [g for g in gone if g is not cur and any(o is cur for o, _used in wedelete.children(g))]
        for o in rows:
            if o is not None and off(o) and o is not obj and o not in out:
                out.append(o)
                todo.append(o)
    return out


def whole(every, objs):
    """Unsuppress with Dependents of objs brings every back. A dependent that also needs another feature which stays
    suppressed can't be made: it stays suppressed too, and so does what needs that."""
    if not every or not concerned(every[0].Document):
        return every
    rest = [o for o in every if o not in objs and off(o)]
    needs = {o.Name: parents(o) for o in rest}
    every, again = list(every), True
    while again:
        again = False
        for obj in rest:
            if obj in every and any(off(p) and p not in every for p in needs[obj.Name]):
                every.remove(obj)
                again = True
    return every


def note(objs, on):
    """objs are about to be suppressed or brought back: each remembers for which other one it goes, and a feature on
    the members which bodies it had changed."""
    from . import suppress, wetrim
    if not objs or not concerned(objs[0].Document):
        return
    ready(objs[0].Document)
    found = _below([o for o in objs if suppress._suppressible(o)]) if on else {}
    names = {o.Name for o in objs}
    for obj in objs:
        text = json.dumps([n for n in found.get(obj.Name, []) if n in names]) if on else ""
        if text not in ("", "[]") or getattr(obj, FOR, ""):
            _hidden(obj, "App::PropertyString", FOR, "The features it was suppressed with (JSON)")
            setattr(obj, FOR, text)
        if on and can(obj) and not off(obj):
            had = [r for r in wetrim._outputs(obj)]
            if had:
                _hidden(obj, "App::PropertyString", HAD, "The bodies that it changes (JSON)")
                setattr(obj, HAD, json.dumps(had))


def concerned(doc):
    from . import wemember
    return bool(wemember.structural_members(doc))


def bodies(doc):
    """The names of the bodies that are only kept, hidden, while their feature is suppressed: no command counts them."""
    if not concerned(doc):
        return set()
    return {b.Name for o in _all(doc) if off(o) for b in [o] + list(getattr(o, "Bodies", None) or []) if b is not None}


# ---------------------------------------------------------------- a sketch or plane on a face that is not there now
def _hides(doc, pick):
    from . import wetrim
    ref = pick.get("ref", "")
    return any(ref.startswith(o.Name + ":") or "/%s." % o.Name in ref or ref in json.loads(getattr(o, HAD, "") or "[]")
               for o in _all(doc) if off(o) and wetrim.order(o) < pick.get("at", 0))


def paused(stay):
    """True for a face that is missing because a feature is suppressed: no error."""
    from . import weattach
    doc, pick = stay.Document, json.loads(stay.Pick)
    return _hides(doc, pick) and weattach._shape(doc, pick, weattach._tip(doc, pick)) is None


def holds(sketch):
    """suppress._sketches_follow: the sketch waits for such a face."""
    from . import suppress, weattach
    todo, seen = suppress._supports(sketch), set()
    while todo:
        obj = todo.pop()
        if weattach.is_stay(obj):
            if paused(obj):
                return True
        elif weattach.hands_on(obj) and obj.Name not in seen:
            seen.add(obj.Name)
            todo += obj.OutList
    return False


# ---------------------------------------------------------------- while the weldment is built
def empty(obj):
    """What a suppressed feature is built as."""
    from . import wetrim
    for name in ("Sources", "Created"):
        if name in obj.PropertiesList and getattr(obj, name):
            setattr(obj, name, [])
    if wetrim._load(obj.Outputs, {}):
        obj.Outputs = "{}"
    if getattr(obj, "Failed", ""):
        obj.Failed = ""
    if "Shape" in obj.PropertiesList and not obj.Shape.isNull():
        obj.touch()


def without(obj):
    """execute() of a feature with a shape of its own: True when it is suppressed, and has none."""
    import Part
    if not off(obj):
        return False
    obj.Shape = Part.Shape()
    if "CutShape" in obj.PropertiesList:
        obj.CutShape = Part.Shape()
    return True


def park(copy, link):
    """A suppressed copy: FreeCAD's mirror needs something to mirror also while it is hidden."""
    from . import wecopies, wemember
    source = getattr(copy, link)
    if link != "Source" or source is not None and not source.Shape.isNull():
        return
    if source is not None and not getattr(copy, wecopies.MEMBER, ""):
        _hidden(copy, "App::PropertyLink", PARKED, "What this mirrors")
        setattr(copy, PARKED, source)
    body = next((b for sm in wemember.structural_members(copy.Document) for b in sm.Bodies if not b.Shape.isNull()), None)
    if body is not None:
        copy.Source = body
        copy.recompute()
        copy.purgeTouched()


def unpark(copy):
    """A copy that is back mirrors what it did, unless wecopies.relink finds that."""
    from . import wecopies
    source = getattr(copy, PARKED, None)
    if source is not None:
        copy.Source = source
        setattr(copy, wecopies.MIRROR, source)
        setattr(copy, PARKED, None)


def settle(doc):
    """The weldment was built: its features remember whether they were in it, and a suppressed copy is hidden."""
    from . import wecopies
    for obj in _all(doc):
        now = off(obj)
        if now == getattr(obj, BUILT, False):
            continue
        still = "Touched" not in obj.State
        _hidden(obj, "App::PropertyBool", BUILT, "The feature was left out")
        setattr(obj, BUILT, now)
        if App.GuiUp and wecopies.is_copy(obj):
            _hidden(obj, "App::PropertyBool", SHOWN, "The copy was shown")
            if now:
                setattr(obj, SHOWN, obj.ViewObject.Visibility)
            obj.ViewObject.Visibility = False if now else getattr(obj, SHOWN)
        if still:
            obj.purgeTouched()
