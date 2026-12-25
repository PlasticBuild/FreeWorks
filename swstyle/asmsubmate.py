# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mates on a part that its subassembly has cut (a hole made in the subassembly's own file).

The part is shown as a cut copy then, and the copy's faces have other numbers than the part's: the mates of the assembly
above went to other faces, and FreeCAD lost them all when the file was opened. So what such a mate is on is kept as a face
of the part itself (asmtrail works with these names only), and the mate names it by the number that face has on the cut
copy at the moment. A face that only the cut has made is no face of the part: it is followed on the cut copy, as before.

seen(): the names in the part of what a mate names. show(): the mate names it as the component shows it now."""
import FreeCAD as App

from . import asmcore as ac

_SHOWN = {}     # a pick's key (asmtrail) -> (the names the mate has on the cut copy, the copy's document, its shape, lost)
_PART = set()   # the keys for which seen() told names in the part while a cut copy is shown
_WAS = {}       # a pick's key -> [(names on the cut copy, names in the part)], for Undo and Redo of the mate
_SHAPES = {}    # a cut copy -> (its shape, the part's shape, both without their places, {name: name on the other})
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _split(names):
    from . import asmtrail
    return [asmtrail.split(x) for x in names]


def place(comp, name):
    """(how a pick on the part begins: the way to it in the subassembly, the subassembly's cut copy of the part), or None:
    not a part in a subassembly, not cut by it, or cut by this assembly as well (asmfeature keeps those mates)."""
    if comp is None:
        return None
    from . import asmfeature as af, asmsubcut
    if ac.is_subassembly(comp):
        if "." not in str(name):
            return None
        comp, _names = asmsubcut.seen(comp, [_split([name])[0][0] + "Face1"])
        if not isinstance(comp, asmsubcut.Inner):
            return None
        link, head = comp.link, comp.head
    elif comp.TypeId == "App::Link":
        link, head = comp, ""               # (a flexible subassembly: its mates name the parts in it themselves)
    else:
        return None
    body = link.getLinkedObject(True)
    if not af.is_body(body) or body.Document == link.Document or af.cut_body(comp) is not None:
        return None
    return head, body


def own(at, name):
    """(the object of the part that name is an element of: the part, or a body in it; its shape)"""
    from . import asmfeature as af
    part, path = af.in_file(at[1]), _split([name])[0][0][len(at[0]):]
    if path:
        part = part.getSubObject(path, 1)
    target = part.getLinkedObject(True) if part is not None else None
    return (target, target.Shape) if target is not None else (None, None)


def _of_part(at, e):
    """The pick is known as an element of the part (not as one that only the cut has made)."""
    from . import asmtrail
    target, _shape = own(at, e["subs"][0])
    return target is not None and asmtrail._part_id(target) == e["part"]


def _known(e, comp):
    return e is not None and not e.get("stale") and bool(e.get("subs")) and e["comp"] == comp.Name


# ---------------------------------------------------------------------------------------- the two sets of names
def _shapes(at):
    from . import asmfeature as af
    body, part = at[1], af.in_file(at[1])
    key, cut, whole = (body.Document.Name, body.Name), body.Shape, part.Shape
    had = _SHAPES.get(key)
    if had is None or not had[0].isSame(cut) or not had[1].isSame(whole):
        had = _SHAPES[key] = (cut, whole, af._local(body), af._local(part), {})
        while len(_SHAPES) > 50:
            _SHAPES.pop(next(iter(_SHAPES)))
    return had[2:]


def _to_part(at, name):
    """The name in the part ("Face3", "Body.Face3") of an element of the cut copy, or None: the cut has made it."""
    from . import asmfeature as af
    cut, whole, told = _shapes(at)
    if ("part", name) not in told:
        found = af.match(cut, name, whole)
        told["part", name] = found and af._by_body(af._in_bodies(af.in_file(at[1])), whole, [found])[0]
    return told["part", name]


def _to_cut(at, name):
    """The name on the cut copy of an element of the part, or None: the cut has taken it away."""
    from . import asmfeature as af
    cut, whole, told = _shapes(at)
    if ("cut", name) not in told:
        told["cut", name] = af._uncut(af.in_file(at[1]), whole, name, cut)
    return told["cut", name]


def _by_point(j):
    """The mate is placed by the point of its face, too (the second of its two names)."""
    return getattr(j, "JointType", "") == "Distance"


def _pair(j, found):
    """A mate names a face and a point of it. The point can go with the cut while the face stays."""
    if len(found) == 2 and found[0] and not found[1] and not _by_point(j):
        return [found[0]] * 2
    return found


def _behind(at):
    """The part has changed and its subassembly has not been rebuilt since: the cut copy still is the old one."""
    from . import asmfeature as af
    note = str(getattr(at[1], af.SRC_PROP, "") or "").partition(" #")[0]
    return bool(note) and note != af._state_of(at[1])


# ---------------------------------------------------------------------------------------- for asmtrail
def seen(j, prop, got):
    """(component, names) of a pick, with the names in the part when a cut copy of it is shown."""
    try:
        from . import asmtrail
        comp, subs = got
        key, at = (j.Document.Name, j.Name, prop), place(comp, subs[0])
        _PART.discard(key)
        if at is None and key not in _SHOWN:
            return got
        names, there = _split(subs), None
        back = key in asmtrail._BACK        # an Undo or Redo brought it back: it is on what it was on
        e = asmtrail._entry(j, prop, key)
        if back and e is not None and _split(e.get("shown") or e.get("subs") or ()) != names:
            e = None
        if _known(e, comp) and (at is None or _of_part(at, e)):
            if at is not None:
                _PART.add(key)
            mark = "?" if e.get("gone") else ""
            return comp, [way + mark + name for way, name in _split(e["subs"])]
        if at is None or _known(e, comp) and e["part"] == asmtrail._part_id(at[1]):
            return got                      # (on a face that the cut has made)
        if back:
            there = next((x for was, x in reversed(_WAS.get(key, ())) if was == names), None)
        elif not asmtrail._lost(subs) and all(n for _way, n in names):
            found = _pair(j, [_to_part(at, n) for _way, n in names])
            if None not in found:
                there = [at[0] + n for n in found]
                _note(key, at, names, there)
        if there is None:
            return got
        _PART.add(key)
        return comp, list(there)
    except Exception as err:
        _fw_log("asmsubmate seen", err)
        return got


def _note(key, at, names, there, gone=False):
    _SHOWN[key] = (names, at[1].Document.Name, at[1].Shape, gone)
    pairs = _WAS.setdefault(key, [])
    pair = (names, there)
    if pair in pairs:
        pairs.remove(pair)
    pairs.append(pair)
    del pairs[:-20]


def on_part(key, comp, sub):
    """(object, shape) that a name told by seen() is an element of, or None: the one asmtrail.leaf finds."""
    try:
        at = place(comp, sub) if key in _PART else None
        target, shape = own(at, sub) if at is not None else (None, None)
        return (target, shape) if target is not None and not shape.isNull() else None
    except Exception as err:
        _fw_log("asmsubmate part", err)
        return None


def is_on(key):
    """show() writes the mate's names."""
    return key in _PART


def anew(key, e, raw):
    """The text of a pick is another one than the one that was written: None when no cut copy is shown."""
    was = _SHOWN.get(key)
    if was is None and key not in _PART:
        return None
    return _split(raw[1]) != (was[0] if was is not None else _split(e["subs"]))


def renamed(j, prop):
    """The mate's names were written while its cut copy has a shape that was not looked at yet: by FreeCAD, for that
    shape. None: no cut copy."""
    from . import asmtrail
    key, raw = (j.Document.Name, j.Name, prop), asmtrail._held(j, prop)
    at, e, was = place(raw[0], raw[1][0]) if raw else None, asmtrail._ENTRY.get(key), _SHOWN.get(key)
    if at is None and was is None or not _known(e, raw[0]):
        return None
    names = _split(raw[1])
    if was is None:                 # its first cut: FreeCAD leaves the numbers as they are
        return names == _split(e["subs"]) if _of_part(at, e) else None
    if at is None:
        return names == was[0]
    return names == was[0] or was[2] is not None and not at[1].Shape.isPartner(was[2])


def picked(key):
    """The mate names something else now."""
    _SHOWN.pop(key, None)
    _PART.discard(key)


def names(key):
    """The names on the cut copy, for the mate's record in the file."""
    was = _SHOWN.get(key)
    return [way + n for way, n in was[0]] if was else None


def loaded(key, there):
    _SHOWN[key] = (_split(there), None, None, None)


def show(j, prop, told):
    """The mate names its pick as the component shows it now. told: what asmtrail.follow says; one more for a change."""
    try:
        from . import asmtrail
        raw = asmtrail._held(j, prop)
        if raw is None:
            return told
        key, comp = (j.Document.Name, j.Name, prop), raw[0]
        e, was = asmtrail._ENTRY.get(key), _SHOWN.get(key)
        if not _known(e, comp):
            return told
        at, have, lost = place(comp, e["subs"][0]), _split(raw[1]), asmtrail._lost(raw[1])
        gone, there = bool(e.get("gone")), _split(e["subs"])
        if at is None:
            if was is None:
                return told
            _SHOWN.pop(key)
            if asmtrail._is_cut(j, prop):
                return told         # this assembly cuts it now
            want = there
        else:
            if not _of_part(at, e):
                return told
            told = told or 0                # (asmpersist's rules would read the names of the part on the cut copy)
            if _behind(at):
                return told
            if was is not None and was[0] == have and was[2] is not None and at[1].Shape.isPartner(was[2]) and \
                    lost == was[3]:
                return told
            inside = [way[len(at[0]):] + n for way, n in there]
            want = _pair(j, [_to_cut(at, n) for n in inside])
            if not lost and not gone and None not in want and [_to_part(at, n) for _way, n in have] == inside:
                want = have         # (the cut can have split the face in two: it stays on the piece it is on)
            elif None in want:
                gone, want = True, [(at[0], w or n) for w, (_way, n) in zip(want, there)]
            else:
                want = [(at[0], w) for w in want]
        if at is not None:
            _note(key, at, want, [way + n for way, n in there], gone)
        if want == have and lost == gone:
            return told
        front = "?" if gone else ""
        asmtrail._set(j, prop, comp, [front + way + n for way, n in want])
        App.Console.PrintLog("FreeCAD: mate %s: its %s is %s on the cut part%s\n"
                             % (j.Label, prop, ", ".join(way + n for way, n in want), ", which is gone" if gone else ""))
        return told + 1
    except Exception as err:
        _fw_log("asmsubmate show", err)
        return told


def on_body(body):
    """The mates of the assemblies above whose part shows this cut copy."""
    from . import asmfeature as af, asmtrail
    out = {}
    for dname, jname, _prop in [k for k in asmtrail._ENTRY if k[0] != body.Document.Name] if af.is_body(body) else ():
        e, doc = asmtrail._ENTRY[dname, jname, _prop], App.listDocuments().get(dname)
        if doc is None or not e.get("subs") or (dname, jname) in out:
            continue
        at = place(doc.getObject(e["comp"]), e["subs"][0])
        if at is not None and at[1] == body and doc.getObject(jname) is not None:
            out[dname, jname] = doc.getObject(jname)
    return list(out.values())


def mates_on(name):
    """The mates on cut copies in the document of that name (a subassembly's)."""
    return [key[:2] for key, was in _SHOWN.items() if was[1] == name]


def trade(a, b):
    """asmtrail._traded: the mate's two sides have changed places."""
    _PART.difference_update((a, b))
    for d in (_SHOWN, _WAS):
        x, y = d.pop(a, None), d.pop(b, None)
        if y is not None:
            d[a] = y
        if x is not None:
            d[b] = x


def forget(dname=None, jname=None):
    for d in (_SHOWN, _WAS):
        for key in [k for k in d if dname is None or k[0] == dname and jname in (None, k[1])]:
            d.pop(key)
            _PART.discard(key)
    if jname is None:                       # a document is closed: no shape of it is held
        for key in [k for k in _SHAPES if dname in (None, k[0])]:
            _SHAPES.pop(key)
        for key, was in list(_SHOWN.items()):
            if was[1] == dname:
                _SHOWN[key] = (was[0], None, None, None)
