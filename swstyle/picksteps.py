# SPDX-License-Identifier: LGPL-2.1-or-later
"""Undo, Redo and Cancel put a feature's picks back as they were (0.5.5, reliable edits).

The pick guard (persistrefs) looks at the picks after a rebuild, when the undo step of the edit is already closed: a
pick it moved, or took out because its edge is gone, is not in that step. Undo then put the old shapes back but left
the picks as the edit had made them: a fillet on four edges stayed on two, with no warning.

So the guard's result is kept here for each state of the model: the picks as written, the ones held out, and what the
guard knows about them. A state is told by the shapes the feature picks from. Undo and Redo bring back the very same
shapes (not equal ones), so the state they go back to is found for sure, and its picks are written back.

A change of the picks by the user (in the feature's page) is in the undo step: FreeCAD puts those back itself, and
they only choose which record of that state is meant. Kept in memory only, like the undo steps themselves.

Delete, Suppress and other commands rebuild the part after their undo step is closed. Undo then brings back no shapes:
the part is rebuilt, and gets equal shapes, not the same ones. again() finds the state by those. Unsuppress brings the
part back in the same way: back() asks for that, for picks the user has not made anew since. So does an edit that makes
the part again what it was (a size to the old value): on the way the pick may have stood for one of several pieces.
Switch Mod/FreeWorks RebuildAfterUndo (persistrefs.step_on)."""

import io
import itertools
import re
import zipfile
from xml.sax.saxutils import unescape

import FreeCAD as App

_RANDOM = re.compile(r";D[0-9a-f]+(?=;|$)")
_TAG = re.compile(r";:H(-?[0-9a-f]+)")
KEEP = 30           # states kept for each feature (FreeCAD keeps 20 undo steps)
TRIES = 4       # how often again() writes a feature's picks after one Undo, Redo or Unsuppress
_states = {}        # (document, feature) -> [state, ...], the newest last
_undone = {}        # document -> {(feature, property)} that the running Undo / Redo / Cancel put back
_put = {}           # document -> {feature: the state restore() put back}, until the guard has looked or an edit starts
_open = {}          # document -> {feature: ({property: its picks as the step put them back}, states tried)}: see again()
                    # (None in place of the picks: after Unsuppress, and after an edit)
_pick = {}          # (document, feature) -> the number of the user's pick that holds now: each new pick gets one, and
                    # Undo goes back to that of the state it finds. States of another pick count for Undo and Redo only
_whose = {}         # (document, feature) -> the ID of the object that pick is of: a new feature gets the name of one that was
                    # cancelled, undone or deleted
_loose = set()      # (document, feature) whose number was given with no undo step open (Delete rebuilds the part after its
                    # step), or by restore(): Undo does not put that pick back, so the number tells nothing about a state
_count = itertools.count(1)
repairing = set()   # documents whose picks Suppress / Unsuppress is writing: not the user's
_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _pr():
    from . import persistrefs
    return persistrefs


def _tables():
    from . import picksgeo as g
    p = _pr()
    return (p._memo, p._seen, p._picked, p._box, p._sides, p._draft_planes, p._was, p._kept_trail, p._prior, p._first_ends,
            p._rims, p._births, p._copies, p._copygone, p._copytip, p._ranks, p._extref, p._cidx, p._grown_rec,
            g._good, g._good_maps, g._links_good)


def _raw(obj, prop):
    """[(feature name, [picks as written])] of a link."""
    value = getattr(obj, prop)
    if value is None:
        return []
    items = [value] if isinstance(value, tuple) else list(value)
    return [(t.Name, list(subs) if isinstance(subs, (tuple, list)) else [subs]) for t, subs in items]


def _links(obj):
    """{property: [(feature name, its shape)]} of obj's picks. A sketch's external edges are not in it: FreeCAD
    keeps their numbers with the relations, and extrefs looks after them."""
    p = _pr()
    out = {}
    for prop in obj.PropertiesList:
        if prop in p.SKIP_PROPS or prop == "ExternalGeometry" or not p._link_prop(obj, prop):
            continue
        rows = []
        for name, _subs in _raw(obj, prop):
            target = obj.Document.getObject(name)
            if target is None or not p._target_ok(target):
                return {}
            rows.append((name, target.Shape))
        if rows:
            out[prop] = rows
    return out


def _marks(obj, name):
    return list(getattr(obj, name, []) or []) if name in obj.PropertiesList else None


def _same(s, t):
    """The very same shape in the same place. Undo puts a shape back with a new location object, equal to the old
    one: isSame() says no then."""
    return s.isSame(t) or (s.isPartner(t) and s.Orientation == t.Orientation and s.Placement.isSame(t.Placement, 1e-12))


def _same_shapes(a, b):
    try:
        return a.keys() == b.keys() and all(
            len(a[k]) == len(b[k]) and all(m == n and _same(s, t) for (m, s), (n, t) in zip(a[k], b[k])) for k in a)
    except Exception:
        return False


def _helpers(doc):
    """{name: (tag, name of the step in front, its tag)} of the hidden steps that FreeWorks sets behind a boss or cut
    while bodies overlap (multibody.NoMerge)."""
    return {o.Name: ("%x" % o.ID, o.Source.Name, "%x" % o.Source.ID) for o in doc.Objects
            if type(getattr(o, "Proxy", None)).__name__ == "NoMerge" and o.Source is not None}


def _front(name, helpers):
    return helpers[name][1] if name in helpers else name


def _once(kept, key, ask, *args):
    """ask(*args), asked once: on a large shape each of these questions takes a millisecond or more."""
    if key not in kept:
        kept[key] = ask(*args)
    return kept[key]


def _counts(shape):
    return [shape.countElement(kind) for kind in ("Face", "Edge", "Vertex")]


def _tol(shape):
    return max(shape.BoundBox.DiagonalLength, 1.0) * 1e-7


def _size(shape):
    return shape.Area, shape.Volume


def _place(shape, sub):
    """What _same_place compares of an element: its kind, its middle, its length or area."""
    e = shape.getElement(sub)
    if e.ShapeType == "Vertex":
        return e.ShapeType, e.Point, 0.0
    return e.ShapeType, e.CenterOfMass, e.Length if e.ShapeType == "Edge" else e.Area


def _alike(state, at, helpers, sizes):
    """The part was rebuilt to what it was in state: the shapes in at are equal to those of state, and every pick of
    state is the same element of them, by its number, its place and its name (without helpers, see _same_name). A pick
    can be on such a helper now that was on the step in front of it. This is asked for many states after every rebuild:
    the quick questions come first, and the answers are kept (sizes: those of at)."""
    try:
        was, known = state["at"], state.setdefault("sizes", {})
        if was.keys() != at.keys():
            return False
        for prop, rows in at.items():
            if [_front(n, helpers) for n, _s in rows] != [_front(n, helpers) for n, _s in was[prop]]:
                return False
            for i, ((n, old), (m, new), (_t, subs)) in enumerate(zip(was[prop], rows, state["raw"][prop])):
                if _same(old, new):
                    continue
                k = (prop, i)
                if _once(known, ("n", k), _counts, old) != _once(sizes, ("n", k), _counts, new):
                    return False
                skip = {h[0] for h in helpers.values()} | {helpers[x][2] for x in (n, m) if n != m and x in helpers}
                tol = _once(known, ("t", k), _tol, old)
                subs = [_pr()._short(x) for x in subs if x and "?" not in x]
                if not all(_same_place(_once(known, (x, k), _place, old, x), _once(sizes, (x, k), _place, new, x), tol)
                           for x in subs):
                    return False
                (area, volume), (area1, volume1) = _once(known, k, _size, old), _once(sizes, k, _size, new)
                if abs(area - area1) > tol * tol + abs(area) * 1e-7 or \
                        abs(volume - volume1) > tol ** 3 + abs(volume) * 1e-7 or \
                        not all(_same_name(old, new, x, skip) for x in subs):
                    return False
        return True
    except Exception as err:
        _fw_log("picksteps.py:alike", err)
        return False


def _same_name(old, new, sub, skip):
    """The element has the same history in both shapes. Three things in a name can be new after a rebuild: the numbers of
    FreeCAD's name table; the random number FreeCAD puts into the names of elements that would have the same name
    (";D1bf9"; sheet metal has many): one of the two gets it, not always the same one, and it changes the order and the
    counts of the names joined in a name; and the hidden steps (their tags are in skip) that come while a Combine is
    suppressed and stay after it is back. So then the features named in it are compared, without those steps."""
    from . import picktrail
    a, b = _pr()._mapped(old, sub), _pr()._mapped(new, sub)
    if a == b or not a or not b:
        return a == b
    a, b = picktrail.expand(old.Hasher, a), picktrail.expand(new.Hasher, b)
    if a == b:
        return True
    was, now = set(_TAG.findall(a)), set(_TAG.findall(b))
    return bool(_RANDOM.search(a) or _RANDOM.search(b) or (was ^ now) & skip) and was - skip == now - skip


def _same_place(a, b, tol):
    (kind, at, size), (kind1, at1, size1) = a, b
    return kind == kind1 and abs(size - size1) <= tol * max(1.0, abs(size)) and \
        at.isEqual(at1, tol if kind == "Vertex" else tol * 10)


def _gone_names(rec):
    """The names the guard blocks for the gone copies in rec, with their places."""
    lr = _pr()._lr()
    out = {}
    for mk, went in rec.get("copygone", {}).items():
        for name in (went[3], rec.get("copytip", {}).get(mk)):
            b = lr.birth(name) if name else None
            if b is not None and mk[0] in lr._gone_at.get(b, {}):
                out[b] = list(lr._gone_at[b][mk[0]])
    return out


def record(doc):
    """Keep the picks of every feature as they are now (called when the guard is done with a rebuild)."""
    p = _pr()
    _put.pop(doc.Name, None)
    try:
        tables = _tables()
        mine = {}
        for n, d in enumerate(tables):
            for k, v in d.items():
                if k[0] == doc.Name:
                    mine.setdefault(k[1], {}).setdefault(n, {})[k] = v
        doubt = {}
        for k in p._doubt:
            if k[0] == doc.Name:
                doubt.setdefault(k[1], set()).add(k)
        for obj in p._owners(doc):
            try:
                at = _links(obj)
                if not at or p._is_binder(obj):
                    continue
                know = mine.get(obj.Name, {})
                state = {"id": obj.ID, "at": at, "raw": {k: _raw(obj, k) for k in at}, "know": know,
                         "doubt": doubt.get(obj.Name, set()),
                         "held": _marks(obj, "FwHeldRefs"), "lost": _marks(obj, p.LOST_PICKS),
                         "pick": _pick.get((doc.Name, obj.Name)), "loose": (doc.Name, obj.Name) in _loose,
                         "shape": getattr(obj, "Shape", None), "bad": "Invalid" in obj.State, "edges": _edges(obj),
                         "items": {n: list(getattr(obj, n)) for n in p._ITEM_SIZES if n in obj.PropertiesList}}
                state["gone"] = _gone_names({"copygone": know.get(tables.index(p._copygone), {}),
                                             "copytip": know.get(tables.index(p._copytip), {})}) \
                    if p._copygone else {}
                rows = _states.setdefault((doc.Name, obj.Name), [])
                rows[:] = [s for s in rows if not (s["id"] == obj.ID and s["raw"] == state["raw"]
                                                   and _same_shapes(s["at"], at))][-(KEEP - 1):]
                rows.append(state)
            except Exception as err:
                _fw_log("picksteps.py:record", err)
    except Exception as err:
        _fw_log("picksteps.py:record_doc", err)


def changed(obj, prop):
    """An Undo, Redo or Cancel that is running put obj's prop back."""
    from . import picksgeo
    picksgeo.forget(obj)        # where its picks were belongs to the state it leaves; restore() has the one it goes to
    _undone.setdefault(obj.Document.Name, set()).add((obj.Name, prop))


def rebuilt(doc):
    """The part was rebuilt after an Undo or Redo: the same state has new shapes now. Kept at once: the next Undo can
    come before the guard has looked at them, and its Redo goes back to these."""
    for name, state in _put.pop(doc.Name, {}).items():
        try:
            obj = doc.getObject(name)
            rows = _states.get((doc.Name, name))
            at = _links(obj) if obj is not None and rows else None
            if at and state["id"] == obj.ID and not _same_shapes(state["at"], at) and state["raw"] == {k: _raw(obj, k) for k in at} and \
                    _alike(state, at, _helpers(doc), {}):
                rows[:] = rows[-(KEEP - 1):] + [dict(state, at=at, sizes={}, shape=getattr(obj, "Shape", None),
                                                     bad="Invalid" in obj.State)]
        except Exception as err:
            _fw_log("picksteps.py:rebuilt", err)


def picked(obj, prop):
    """The user picked again: what obj's picks were in earlier states only counts for Undo and Redo now."""
    if obj.Document.Name in repairing or prop == "ExternalGeometry":     # a sketch's external edges are in no state (_links)
        return
    helpers, rows = _helpers(obj.Document), _states.get((obj.Document.Name, obj.Name))
    if helpers and rows:
        was, now = [n for n, _s in rows[-1]["raw"].get(prop, ())], [n for n, _s in _raw(obj, prop)]
        if was != now and was == [_front(n, helpers) for n in now]:
            return          # a helper went in front of obj, and took the picks: not the user
    _number(obj, next(_count), not obj.Document.HasPendingTransaction)
    if getattr(obj, "SWPickedGeometry", ""):
        obj.SWPickedGeometry = ""       # suppress.KEPT: where the picks were, for Unsuppress. These are others
    if _open.get(obj.Document.Name, {}).get(obj.Name, ({},))[0] is None:
        del _open[obj.Document.Name][obj.Name]


def picked_same_number(obj, prop):
    """Has a lost pick (?Edge18) been picked again on another element, which has the lost one's number now? The names read the
    same then, but it is a new pick. FreeCAD takes the "?" off as well, when the old element is there again: that has the
    name it had when it was picked (or, without a name, its place), and stays the old pick."""
    rows = [s for s in _states.get((obj.Document.Name, obj.Name), ()) if s["id"] == obj.ID and prop in s["raw"]]
    if not rows:
        return False
    was = _all(rows[-1], prop)
    now = _all({"raw": {prop: _raw(obj, prop)}, "held": _marks(obj, "FwHeldRefs")}, prop)   # links() emptied it for other picks
    if len(was) != len(now):
        return False
    for i, ((_n, _k, old), (name, _m, new)) in enumerate(zip(was, now)):
        if "?" not in old or "?" in new:
            continue
        shape, known = obj.Document.getObject(name).Shape, None
        for s in reversed(rows):
            flat = _all(s, prop)
            if s["pick"] == rows[-1]["pick"] and len(flat) == len(now) and "?" not in flat[i][2]:
                known = s["at"][prop][flat[i][1]][1], flat[i][2]
                break
        if known is None:       # lost since the file was opened: a pick made in an undo step is the user's
            if obj.Document.HasPendingTransaction:
                return True
        elif not _is_old(known[0], _pr()._short(known[1]), shape, _pr()._short(new)):
            return True
    return False


def _flat(raw):
    """[(feature name, its row, pick)] of _raw()."""
    return [(name, k, sub) for k, (name, subs) in enumerate(raw) for sub in subs]


def _all(state, prop):
    """_flat() of state's picks, with the lost ones that a fillet or chamfer is built without (dressheld) in their places."""
    out = _flat(state["raw"][prop])
    for mark in (state["held"] or ()) if prop == "Base" and out else ():
        at, _tab, sub = mark.partition("\t")
        if at.isdigit() and sub.startswith("?"):
            out.insert(min(int(at), len(out)), out[0][:2] + (sub.split("\t", 1)[0],))
    return out


def _is_old(shape, sub, now, new):
    """Is new, on the shape there is now, the element that sub was on shape?"""
    from . import picktrail
    a, b = _pr()._mapped(shape, sub), _pr()._mapped(now, new)
    if a and b:
        return a == b or picktrail.expand(shape.Hasher, a) == picktrail.expand(now.Hasher, b)
    return _same_place(_place(shape, sub), _place(now, new), _tol(shape))


def moves(obj, prop):
    """{step: the helper behind it} for obj's picks that FreeCAD has just moved onto a helper (see _helpers)."""
    was = _pr()._picked.get((obj.Document.Name, obj.Name, prop))
    helpers = _helpers(obj.Document) if was else {}
    if not helpers:
        return {}
    now = [n for n, _s in _raw(obj, prop)]
    if [t for t, _s in was] == now or [t for t, _s in was] != [_front(n, helpers) for n in now]:
        return {}
    return {_front(n, helpers): n for n in now if n in helpers}


def _number(obj, number, loose=False):
    key = (obj.Document.Name, obj.Name)
    _pick[key], _whose[key] = number, obj.ID
    (_loose.add if loose else _loose.discard)(key)


def _of_pick(obj):
    """Is a state one of obj itself (not of another feature that had its name), with the pick that holds now?"""
    key = (obj.Document.Name, obj.Name)
    if key in _loose or _whose.get(key, obj.ID) != obj.ID:  # (another one's: obj came back with an Undo or Redo)
        return lambda s: s["id"] == obj.ID
    return lambda s: s["id"] == obj.ID and s["pick"] == _pick.get(key)


def back(doc):
    """Features came back (Unsuppress): where the part is again what it was, the picks are to be as they were too."""
    _open[doc.Name] = {name: (None, set()) for d, name in _states if d == doc.Name}


def edited(doc):
    """An undo step starts: what comes is another state, or one that was there before."""
    _put.pop(doc.Name, None)
    back(doc)


def _put_marks(obj, name, value):
    if name in obj.PropertiesList and list(getattr(obj, name) or []) != (value or []):
        setattr(obj, name, value or [])
        return True
    return False


def _edges(obj):
    """The list that a Part workbench Chamfer or Fillet is rebuilt from: (edge number, size, size) for each pick."""
    return [tuple(e) for e in obj.Edges] if obj.TypeId in ("Part::Chamfer", "Part::Fillet") else None


def _put_edges(obj, was):
    """The edge numbers as they were, with the sizes of now. When there are more or fewer edges now, the sizes as well."""
    now = _edges(obj)
    if not was or now is None:
        return False
    new = [(w[0],) + n[1:] for w, n in zip(was, now)] if len(was) == len(now) else was
    if new == now:
        return False
    obj.Edges = new
    return True


def _later_name(obj, prop, raw):
    """Whether one of these picks, right by its number, was left with the lasting name of a later state. FreeCAD puts a
    pick under its new name outside the undo step; it would follow that name to another face at the next rebuild."""
    p = _pr()
    subs = [(name, sub) for name, picks in raw for sub in picks]
    try:
        xml = zipfile.ZipFile(io.BytesIO(bytes(obj.dumpPropertyContent(prop)))).read("Persistence.xml").decode("utf-8")
        rows = re.findall(r"<(?:Sub|Link)\s[^>]*>", xml)
        if len(rows) != len(subs):
            return False
        for row, (name, sub) in zip(rows, subs):
            kept = re.search(r'\sshadow="([^"]*)"', row)
            if not kept or not sub or "?" in sub:
                continue
            here = p._mapped(obj.Document.getObject(name).Shape, p._short(sub))
            kept = unescape(kept.group(1), {"&quot;": '"'}).rpartition(".")[0]
            if here and kept and here.lstrip(";") != kept.lstrip(";"):
                return True
    except Exception as err:
        _fw_log("picksteps.py:later_name", err)
    return False


def _write_state(obj, state, now):
    """obj's picks and marks as they were in state. True when something changed."""
    p = _pr()
    wrote = _put_edges(obj, state["edges"])
    count = sum(len(subs) for _n, subs in state["raw"].get("Base", ()))
    for name, sizes in state["items"].items():
        if len(sizes) == count != len(getattr(obj, name)):      # the guard gave the pieces of a pick its size
            wrote = _put_marks(obj, name, sizes) or wrote
    for prop, raw in state["raw"].items():
        if raw != now[prop] or _later_name(obj, prop, raw):
            p._write_back(obj, prop, [(obj.Document.getObject(n), subs) for n, subs in raw])
            wrote = True
    wrote = _put_marks(obj, "FwHeldRefs", state["held"]) or wrote
    wrote = _put_marks(obj, p.LOST_PICKS, state["lost"]) or wrote
    _recall(obj.Document.Name, obj.Name, state)
    return wrote


def again(doc):
    """The part was rebuilt after an Undo or Redo that brought back no shapes (its command had closed the undo step
    before it rebuilt the part), or after Unsuppress: the picks of the features that pick from equal shapes now, as they
    were with those.
    Returns the features that must be rebuilt."""
    out, helpers = [], _helpers(doc)
    for name, (by_user, tried) in list(_open.get(doc.Name, {}).items()):
        try:
            obj, rows = doc.getObject(name), _states.get((doc.Name, name))
            at = _links(obj) if obj is not None and rows else None
            if not at:
                continue
            now, sizes, held = {k: _raw(obj, k) for k in at}, {}, _of_pick(obj)
            state = next((s for s in reversed(rows)
                          if (held(s) if by_user == {} else s["id"] == obj.ID and (
                              s["pick"] == _pick.get((doc.Name, name)) if by_user is None else
                              all(s["raw"].get(k) == v for k, v in by_user.items())))
                          and (_same_shapes(s["at"], at) or _alike(s, at, helpers, sizes))), None)
            names = {}
            if state is not None:           # on the steps that are there now, see _alike
                names = {k: {o: n for (n, _now), (o, _was) in zip(now[k], raw) if n != o}
                         for k, raw in state["raw"].items()}
                _number(obj, state["pick"], state["loose"])
                state = dict(state, raw={k: [(n, subs) for (n, _now), (_was, subs) in zip(now[k], raw)]
                                         for k, raw in state["raw"].items()})
            # each set of picks once after a step: another repair can put its own back every time, and the part would
            # be rebuilt without an end (record() makes a new state of the same picks after each rebuild)
            what = state and repr((sorted(state["raw"].items()), state["held"], state["lost"]))
            if state is None or what in tried or len(tried) >= TRIES:
                continue
            if state["raw"] == now and all(n not in obj.PropertiesList or list(getattr(obj, n) or []) == (state[k] or [])
                                           for n, k in (("FwHeldRefs", "held"), (_pr().LOST_PICKS, "lost"))):
                if by_user is not None:
                    continue
                # Unsuppress wrote these very picks: what the guard knew about them was forgotten then
                tried.add(what)
                _recall(doc.Name, name, state)
            else:
                tried.add(what)
                if _write_state(obj, state, now):
                    out.append(obj)
            for prop, other in names.items():
                if other:
                    _pr().renamed(obj, prop, other)     # what that state knew is by the names of its own steps
        except Exception as err:
            _fw_log("picksteps.py:again", err)
    return out


def restore(doc, rebuild=False):
    """Write the picks of the state the model is in now. Returns the features that must be rebuilt. rebuild: the part
    may be rebuilt to that state only after this (see again)."""
    p = _pr()
    undone = _undone.pop(doc.Name, set())
    put = _put[doc.Name] = {}
    later = _open[doc.Name] = {}
    again = []
    for obj in list(p._owners(doc)):
        rows = _states.get((doc.Name, obj.Name))
        if not rows:
            continue
        try:
            if rebuild:
                props = set().union(*[s["raw"] for s in rows])
                later[obj.Name] = ({k: _raw(obj, k) for n, k in undone if n == obj.Name and k in props}, set())
            at = _links(obj)
            if not at:
                continue
            now = {k: _raw(obj, k) for k in at}
            # picks that this step put back say which record is meant; else it is the last one of these shapes with the
            # pick that holds now. There is none when the part was not looked at since that pick (a part edited in an
            # assembly): nothing to put back then, and never another pick, or that of a cancelled feature of this name
            by_user = [k for k in at if (obj.Name, k) in undone]
            held = _of_pick(obj)
            state = next((s for s in reversed(rows) if _same_shapes(s["at"], at) and
                          (s["id"] == obj.ID and all(s["raw"][k] == now[k] for k in by_user) if by_user else held(s))), None)
            if state is None:
                if by_user:
                    _number(obj, next(_count), True)        # an earlier pick of the user's perhaps: see again()
                continue
            _number(obj, state["pick"], state["loose"])
            rows.remove(state)
            rows.append(state)
            put[obj.Name] = state
            waiting = "Touched" in obj.State
            wrote = _write_state(obj, state, now)
            fine = state["shape"] is not None and _same(obj.Shape, state["shape"]) and not state["bad"]
            if fine and "Invalid" not in obj.State:
                if wrote and not waiting:
                    obj.purgeTouched()      # its shape came back with the step: nothing to rebuild
            elif wrote:
                again.append(obj)
        except Exception as err:
            _fw_log("picksteps.py:restore", err)
    return again


def _recall(doc, name, state):
    """What the guard knew about the feature's picks in this state."""
    p = _pr()
    lr = p._lr()
    for k in [k for k in p._copygone if k[0] == doc and k[1] == name]:
        lr.back(p._copygone[k][3], doc)
        p._unveto(k)
    for n, d in enumerate(_tables()):
        for k in [k for k in d if k[0] == doc and k[1] == name]:
            del d[k]
        d.update(state["know"].get(n, {}))
    for k in [k for k in p._doubt if k[0] == doc and k[1] == name]:
        p._doubt.discard(k)
    p._doubt.update(state["doubt"])
    for b, places in state["gone"].items():
        lr._gone_at.setdefault(b, {})[doc] = list(places)


def forget_doc(name):
    _undone.pop(name, None)
    _put.pop(name, None)
    _open.pop(name, None)
    for d in (_states, _pick, _whose):
        for k in [k for k in d if k[0] == name]:
            del d[k]
    _loose.difference_update([k for k in _loose if k[0] == name])
