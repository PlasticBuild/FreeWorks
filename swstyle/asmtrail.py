# SPDX-License-Identifier: LGPL-2.1-or-later
"""A mate stays on the face, edge or point it was picked on when its part is edited (0.5.5, reliable edits).

FreeCAD names a mate's picks by number (Face5) and follows them by its element history as long as the history name
stays the same. A slot cut into a plate, a hole taken away or a feature suppressed changes the names of faces that are
still there, and their mates were reported missing. After Undo in the part they stayed missing.

picktrail reads from those names what an element IS (the sketch line and the features that made it). That is kept here
for each pick of a mate, and saved with it (hidden property FwMatePicks). When the part changes, the pick is looked for
by it: found, wherever the edit moved it: the mate stays on it. A face cut in two: the mate stays on one of the pieces.
Not found: it is gone, and the mate says so and waits, until the face comes back (Undo, the feature unsuppressed) or
the user picks another one. A pick whose history does not tell (an imported body, a pattern whose counts changed) is
left to asmpersist's own rules, as before.

Undo and Redo in the part change the shape without a rebuild, and FreeCAD then leaves the mate's own point where the
edit had put it: the parts stood where no mate wanted them, with no sign. The points are renewed here too.

Undo, Redo and Cancel put the very same shape back. On a shape a mate has been on before, its pick is what it was then
(recall), and an undone pick takes what was known of it along (put_back).

Without picktrail (or with its PickHistoryFollow off) only what needs no history is left of this: a pick that is found
exactly where and as large as it was, the picks a mate keeps as text, copies of a Draft array, Undo and Redo.

Switch Mod/FreeWorks MatePickHistory (default on)."""

import json
import re
import uuid

import FreeCAD as App

from . import asmhome, asmplainpick

PROP = "FwMatePicks"        # hidden on a mate: per Reference1/2 a JSON record, "" when there is none
SWITCH = "MatePickHistory"
_MADE = {}      # a part standing in an assembly itself -> its last shapes, without the place the mates gave it
_ENTRY = {}     # (assembly document, mate, "Reference1"|"Reference2") -> what is known of the pick (see _learn)
_OLD = {}       # the same keys -> what was known of the picks before this one, for Undo and Redo (_put_away)
_TOLD = {}      # the same keys -> the record that an Undo or Redo brought back with the pick
_BACK = set()   # the same keys: an Undo or Redo wrote this pick, what is known may be of another one (put_back)
_CACHE = {}     # one part document's change count -> persistrefs' cache of read names
_ASK = (" mate", " mate", "Reference", " ", 0)      # persistrefs' tables are asked under this key, one pick at a time
_COPY_NO = re.compile(r"/_(\d+)@")       # in picktrail's records: the number of the pattern copy
GONE = ";gone;:Hffff,F."     # a history name no element has
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SWITCH, True)


def full():
    """picktrail is there and on. Without it a pick is known by its place, size and kind, its number on a pattern and
    FreeCAD's own names."""
    try:
        from . import picktrail, persistrefs
        return picktrail.on() and hasattr(persistrefs, "_by_history")
    except Exception:
        return False


def _pr():
    from . import persistrefs
    return persistrefs


# ---------------------------------------------------------------- the part under a pick
def split(sub):
    """("Body.", "Face3") of "Body.Face3", "Body.?Face3" or a mapped name."""
    s = str(sub)
    head, dot, name = s.rpartition(".")
    name = name.lstrip("?")
    head = head.lstrip("?")
    if ";" in head:                 # a mapped name in the path: ";g1;SKT;:H1,F.Face3"
        keep = [x for x in head.split(".") if ";" not in x]
        head = ".".join(keep)
    return (head + "." if head else ""), name


def _path(comp, sub):
    """The way to the body the pick is on, with the names of the part (asmhome)."""
    head = split(sub)[0]
    return asmhome.path_out(comp, head) if head else ""


def _way_there(e, comp, subs):
    """The pick with the way to its body as the component has it now: the copy of the part for another configuration has
    a body of another name, and the old name leads nowhere there, or to the body of another instance's copy. None: no
    other way."""
    if not e.get("path"):
        return None
    way = asmhome.path_in(comp, e["path"])
    if way == split(subs[0])[0]:
        return None
    target, _shape = leaf(comp, way)
    if target is None or _part_id(target) != e["part"]:
        return None
    lost = "?" if _lost(subs) else ""
    return [way + lost + split(x)[1] for x in subs]


def _lost(subs):
    return any("?" in str(x) for x in subs)


# A mate keeps its two picks as links (Reference1, Reference2). Some have more: a Path Mate its up vector, a Universal
# Joint its point, as links too; Width, Symmetric, Hinge, Angle and Cam the other faces picked, as text ("Component
# Face5") that nothing followed when the part changed. All are followed here, as "Reference1", "FwWidth/2".
LINKS = ("FwPathUp", "FwJointPoint")
TEXTS = {"FwWidth": 4, "FwSymmetric": 1, "FwHingePicks": 4, "FwHingeAngle": 2, "FwRoundPick": 1, "FwAngleRef": 1,
         "FwSlotEnd": 1, "CamPath": 999}
_MAIN = ("Reference1", "Reference2")


def others(j):
    """The picks of a mate besides its two references."""
    out = []
    have = set(j.PropertiesList)
    for prop in LINKS:
        if prop in have and getattr(j, prop, None):
            out.append(prop)
    for prop, n in TEXTS.items():
        if prop in have and getattr(j, prop):
            items = getattr(j, prop)
            out += ["%s/%d" % (prop, i) for i in range(1 if isinstance(items, str) else min(n, len(items)))]
    return out


def _get(j, prop):
    """(component, [sub-names]) of a pick, or None. On a part that its subassembly has cut: the names in the part, not
    those of the cut copy that the mate holds (asmsubmate)."""
    got = _held(j, prop)
    from . import asmsubmate
    return asmsubmate.seen(j, prop, got) if got is not None else None


def _held(j, prop):
    """The same with the names as the mate holds them."""
    name, _slash, n = prop.partition("/")
    v = getattr(j, name, None)
    if not v:
        return None
    if not n:
        return (v[0], [str(x) for x in v[1]]) if v[0] is not None and v[1] else None
    if name == "CamPath":                   # element names on the cam
        head, sub = "1", v[int(n)]
    else:
        head, _space, sub = (v if isinstance(v, str) else v[int(n)]).replace("\t", " ").partition(" ")
    comp = _held(j, "Reference" + head) if name in ("FwRoundPick", "FwSlotEnd", "CamPath") else \
        (j.Document.getObject(head), None)
    return (comp[0], [sub]) if sub and comp and comp[0] is not None else None


def _put(j, prop, comp, subs):
    name, _slash, n = prop.partition("/")
    if not n:
        setattr(j, name, (comp, list(subs)))
        return
    v = getattr(j, name)
    old = v if isinstance(v, str) else v[int(n)]
    new = old[:len(old) - len(_held(j, prop)[1][0])] + subs[0]
    if not isinstance(v, str):
        v = list(v)
        v[int(n)] = new
    setattr(j, name, new if isinstance(v, str) else v)


def lost_pick(j):
    """One of the mate's further picks is gone from its part."""
    try:
        return any(_lost(got[1]) for got in (_held(j, p) for p in others(j)) if got)
    except Exception as err:
        _fw_log("asmtrail lost", err)
        return False


def leaf(comp, sub):
    """(the part or body the pick is on, its shape), or (None, None)."""
    try:
        import UtilsAssembly
        path, _name = split(sub)
        obj = UtilsAssembly.getObject((comp, [path + "Face1"] * 2))
        target = obj.getLinkedObject(True) if obj is not None else None
        shape = target.Shape if target is not None else None
        if shape is None or shape.isNull():
            return None, None
        return target, as_made(target, shape)
    except Exception:
        return None, None


def _leaf(key, comp, sub):
    """The same for a name that _get has told."""
    from . import asmsubmate
    got = asmsubmate.on_part(key, comp, sub)
    return leaf(comp, sub) if got is None else (got[0], as_made(*got))


def in_assembly(target):
    """The part stands in an assembly itself, not through a link: the mates move it, and its shape with it."""
    up = target.getParentGeoFeatureGroup() if hasattr(target, "getParentGeoFeatureGroup") else None
    return up is not None and up.TypeId in ("Assembly::AssemblyObject", "Assembly::AssemblyLink")


def as_made(target, shape):
    """shape without the place the mates gave the part. Only for parts whose picks are told by where they are."""
    if not in_assembly(target) or _pr()._is_array(target) or \
            not shape.Placement.isSame(target.Placement, 1e-9) or \
            not (asmplainpick.is_plain(shape) or asmplainpick.imports(target, shape)):
        return shape
    key = (target.Document.Name, target.Name)
    held = _MADE.pop(key, [])
    _MADE[key] = held               # the last one used is the last one to go
    while len(_MADE) > 20:
        _MADE.pop(next(iter(_MADE)))
    made = next((x for x in held if x.isPartner(shape)), None)
    if made is None:
        made = asmplainpick.unplaced(shape)     # one for all places: isSame() goes on telling a new shape from an old
        held.append(made)
        del held[:-3]
    return made


def _part_id(target):
    """Which part it is: names of another part's elements mean nothing here. (A copy that shows another configuration of
    the part is that part.)"""
    return asmhome.part_id(target)


def _state(target):
    """The change count of the part's document, or -1 while that rebuilds: the count moves at the end of the rebuild, so
    what is read of the part before that can't be told from what is read after it, and is looked at again."""
    from . import asmgen
    return -1 if asmgen.recomputing(target.Document) else asmgen.gen(target.Document)


def _cache(target):
    g, home = _state(target), asmhome.of(target)
    if g < 0 or (home is not None and not home.whole):
        return {"home": home}
    stamp = (target.Document.Name, g, home and home.top)
    if stamp not in _CACHE:
        kept = [k for k in _CACHE if bool(k[2]) == bool(home)]
        for k in kept[:-7] if home is None else kept[:-40]:
            _CACHE.pop(k)
        _CACHE[stamp] = {"home": home}
    return _CACHE[stamp]


def _print(shape, name):
    """Kind, size and place of an element: equal = nothing about it changed."""
    try:
        el = shape.getElement(name)
        if name.startswith("Vertex"):
            nums, kind = tuple(el.Point), "Vertex"
        elif name.startswith("Edge"):
            a, b = el.ParameterRange
            kind, nums = type(el.Curve).__name__, tuple(el.valueAt((a + b) / 2.0)) + (el.Length,)
        else:
            kind, nums = type(el.Surface).__name__, tuple(el.CenterOfMass) + (el.Area,) + tuple(el.normalAt(0, 0))
        return [kind] + [round(x, 7) + 0.0 for x in nums]
    except Exception:
        return None


def _same_print(a, b):
    return a is not None and b is not None and len(a) == len(b) and a[0] == b[0] and \
        all(abs(x - y) <= 2e-6 * max(1.0, abs(x)) for x, y in zip(a[1:], b[1:]))


def _raw(shape, name):
    """FreeCAD's history name of an element, or None."""
    try:
        m = shape.getElementMappedName(name)
    except Exception:
        return None
    m = m[0] if isinstance(m, (tuple, list)) and m else m
    return m if m and isinstance(m, str) and m != name and ";" in m else None


def _tags(hasher, name, seen):
    """The ids of the features that made an element, as its history name and the texts it points to hold them."""
    out = set(re.findall(";:H-?([0-9a-f]+)", name))
    for n in re.findall("#([0-9a-f]+)", name) if hasher is not None else ():
        if n not in seen:
            seen.add(n)
            try:
                out |= _tags(hasher, hasher.getID(int(n, 16)).Data, seen)
            except Exception as err:
                _fw_log("asmtrail tags", err)
    return out


_ALIKE = {}         # part -> [its state, {element or elements: what was read there}]: many mates sit on one part


def _alike(target, shape, g, h):
    """What was read of this part in this state, for the next mate on the same faces."""
    key = (target.Document.Name, target.Name)
    box = _ALIKE.get(key)
    if box is None or box[0] != (g, h) or h is None or not box[2].isSame(shape):
        box = _ALIKE[key] = [(g, h), {}, shape]
    return box[1]


def _facts(target, shape, g, h, name):
    """(print, history name, signature) of one element."""
    box = _alike(target, shape, g, h)
    if name not in box:
        pr = _pr()
        if "norm" not in box:
            box["norm"] = pr._norm(shape)
        box[name] = (_print(shape, name), _raw(shape, name), pr.signature(shape, name, box["norm"]))
    return box[name]


def _in_place(shape, was, memo):
    """The element that stands exactly where the pick was, of the same kind and size (a sketch line drawn anew), or
    None. FreeCAD goes on with it at the edit itself; Undo, Redo and a closed assembly do the same here."""
    if was is None or memo is None:
        return None
    try:
        kind = memo[0]
        n = len(shape.Edges if kind == "Edge" else shape.Faces if kind == "Face" else shape.Vertexes)
        there = [x for x in ("%s%d" % (kind, i + 1) for i in range(n)) if _same_print(was, _print(shape, x))]
        if len(there) > 1:
            there = [x for x in (_pr().find(shape, memo),) if x in there]
        return there[0] if there else None
    except Exception as err:
        _fw_log("asmtrail place", err)
        return None


# ---------------------------------------------------------------- what a pick is
def _record(was, cache):
    """What the element is, by its history (JSON-able), or None."""
    pr = _pr()
    shape, target, name = was
    if not name.startswith(("Face", "Edge", "Vertex")):
        return None
    if not hasattr(was, "ends") and full():
        was = pr.as_now(shape, target, name, cache)
    copy = pr._draft_index_of(target, shape, name, cache) if _arrays(target) else None
    if copy is not None:
        return json.loads(json.dumps({"k": "array", "a": copy}))
    if not full():
        return {"k": "array", "a": None} if _arrays(target) and _of_array(target, shape, name) else None
    try:
        pr._kept_trail.pop(_ASK, None)
        pr._was[_ASK] = was
        rec = _corner(pr._trails(target, shape, cache), shape, name) if name.startswith("Vertex") else \
            pr._trail_rec(_ASK, cache)
        if _arrays(target) and _of_array(target, shape, name):
            return {"k": "array", "a": None}
        return json.loads(json.dumps(pr._with_ends(rec, was, cache))) if rec is not None else None
    finally:
        pr._was.pop(_ASK, None)
        pr._kept_trail.pop(_ASK, None)


def _arrays(target):
    """The Draft arrays the part is made of. The history of their copies has a running number, or none: after an edit
    it is another copy's (the rings of a circular array get other counts). The copy's own place in the array tells."""
    cache = _cache(target)
    if "arrays" not in cache.setdefault("asmtrail", {}):
        made_by = {o: type(getattr(o, "Proxy", None)).__module__ for o in target.Document.Objects}
        found = [o for o, m in made_by.items() if m.startswith("draftobjects.") and "array" in m]
        used = set([target] + target.OutListRecursive) if found else ()
        cache["asmtrail"]["arrays"] = [o for o in found if o in used]
    return cache["asmtrail"]["arrays"]


def _of_array(target, shape, name):
    """The element is a copy's by its history name; which copy could not be told."""
    if not target.TypeId.startswith("PartDesign::") or target.TypeId == "PartDesign::SubShapeBinder":
        return True             # the array itself, or a Clone, a Part Mirror, a binder of it
    made = {"%x" % o.ID for array in _arrays(target) for o in [array] + array.OutListRecursive}
    return not made.isdisjoint(_tags(shape.Hasher, _raw(shape, name) or "", set()))


def _same_copy(rec, target, shape, name, cache):
    """The same element of the same copy of a Draft array."""
    got = _pr().follow_digits(rec["a"], target, shape, name, cache) if rec["a"] else None
    return ("is", got) if got and got != "gone" else ("gone", None)


def _corner(t, shape, name):
    """A point is where faces meet: the history of those faces, and the point's own name."""
    try:
        import Part
        faces = ["Face%d" % shape.findSubShape(f)[1] for f in shape.ancestorsOfType(shape.getElement(name), Part.Face)]
        trails = [t.of(f) for f in faces]
        if not trails or any(x is None for x in trails) or t.copied(name):
            return None
        rec = {"k": "Vertex", "f": sorted(set(x[0] for x in trails))}
        own = t.of(name)
        if own is not None and not own[2]:
            rec["p"] = own[0]
        rec["n"] = len(_corners(t, shape, rec["f"]))
        return rec
    except Exception as err:
        _fw_log("asmtrail corner", err)
        return None


def _copy_here(target, shape, name, cache):
    """[the pattern, the number of its copy, the pattern's counts] for the copy an element is on, ["", 0, []] when it is
    on none (what was copied too), None when it can't be told. The original and copy 1 have the same history."""
    pr = _pr()
    feats = pr._pat_feats(target, cache)
    if not feats:
        return ["", 0, []]
    if len(feats) == 1 and len(getattr(feats[0], "Originals", None) or ()) > 1:     # persistrefs does not count these
        feat, k = feats[0].Name, _copy_of(pr._trails(target, shape, cache), shape, name, _made(feats[0]), cache)
    else:
        got = pr._copy_no(target, shape, name, cache)
        feat, _colon, k = (got or "").rpartition(":")
        k = int(k or 0) if got is not None else None
    if not k:
        return None if k is None else ["", 0, []]
    counts = pr._radices(target.Document.getObject(feat))
    return [feat, k, list(counts)] if counts else None


def _same_copy_now(on, target):
    """_copy_here of that same copy after an edit: other counts give it another number. "gone": it is not made any more;
    None when it can't be told."""
    if on is None or not on[0]:
        return on
    pr, f = _pr(), target.Document.getObject(on[0])
    if f is None or getattr(f, "Suppressed", False):
        return "gone"
    counts = pr._radices(f)
    k = pr._same_digits(on[1], on[2], counts)
    return None if k is None else "gone" if k < 0 else [on[0], k, list(counts)]


def _corners(t, shape, faces):
    """The points where all these faces (or what is left of them) meet."""
    out = None
    for x in faces:
        here = set()
        for f in t.pieces("Face", x):
            here.update("Vertex%d" % shape.findSubShape(v)[1] for v in shape.getElement(f).Vertexes)
        out = here if out is None else out & here
    return sorted(out or (), key=lambda n: int(n[6:]))


def _find_corner(rec, t, shape, memo, target, cache, was=None):
    if not rec["f"]:
        return None
    read = _pr()._ends_read(was, rec, t, target, cache)
    if read is not None:
        rec = _pr()._en().now(rec, read, t)         # a boss or cut calls its ends in another way now
    if any(not t.pieces("Face", x) for x in rec["f"]):
        return ("gone", None) if t.readable("Face") else None
    got = _corners(t, shape, rec["f"])
    if not got:
        return ("gone", None) if t.readable("Face") else None
    copy = _same_copy_now(rec.get("on"), target)
    if copy == "gone":
        return "gone", None
    if (copy or [""])[0] or _pr()._pat_feats(target, cache):    # the same point of another copy is not the one picked
        if copy is None:
            return None
        got = [x for x in got if _copy_here(target, shape, x, cache) == copy]
        if not got:
            return "gone", None
    if len(got) > 1 and rec.get("p"):
        named = [x for x in t.pieces("Vertex", rec["p"]) if x in got]
        got = named or got
    if len(got) > 1:
        best = _pr()._closest(shape, got, memo, None)
        got = [best] if best is not None else got
    return ("is", got[0]) if len(got) == 1 else None


def _find(rec, was, target, shape, name, memo, cache):
    """("is", element) | ("gone", None) | None: its history does not tell."""
    if rec is None or not full():
        return None
    pr = _pr()
    if rec["k"] == "Vertex":
        return _find_corner(rec, pr._trails(target, shape, cache), shape, memo, target, cache, was)
    try:
        pr._kept_trail[_ASK] = dict(rec)
        if was is not None:
            pr._was[_ASK] = was
        if hasattr(pr, "_told"):
            told = pr._told(_ASK, name, shape, memo, None, cache, target, False)
        elif rec.get("u") and not rec.get("c", True):
            told = pr._by_history(_ASK, name, shape, memo, None, cache, target, False)
        else:
            told = None
    finally:
        pr._was.pop(_ASK, None)
        pr._kept_trail.pop(_ASK, None)
    if told is None:
        return None
    if told[0] == "gone" or not told[1]:
        return "gone", None
    t = pr._trails(target, shape, cache)
    if name not in told[1] and rec.get("p") and name in t.pieces(rec["k"], rec["p"]) and not rec.get("w") \
            and not rec.get("o") and pr._one_carrier(shape, [name] + list(told[1])) \
            and (rec.get("b") is None or pr._on_its_copy(rec, [name], target, shape, cache)):
        return "is", name           # another piece of the same face: the mate is on that one already
    return "is", told[1][0]


def _learn(prop, comp, subs, target, shape):
    """The pick as it is now. Its history is read only when it is needed (_recs)."""
    names = [split(x)[1] for x in subs]
    pr = _pr()
    norm = pr._norm(shape)
    copies = _patterns(target) and _in_step(target, pr._hash(shape))
    digits = [asmhome.out(pr.copy_digits(target, shape, n, _cache(target)), target) if copies or "/" in prop else None
              for n in names]
    out = {"digits": digits, "subs": list(subs), "comp": comp.Name, "part": _part_id(target),
            "path": _path(comp, subs[0]), "pdoc": target.Document.Name, "g": _state(target), "h": pr._hash(shape),
            "print": [_print(shape, n) for n in names], "memo": [pr.signature(shape, n, norm) for n in names],
            "raw": [_raw(shape, n) for n in names], "recs": None,
            "was": [pr.as_now(shape, target, n, _cache(target)) for n in names],
            "pats": [asmhome.name(f) for f in _patterns(target)] if copies or not _patterns(target) else None,
            "at": (shape, target, asmplainpick.imports(target, shape)), "copy": asmhome.copy_id(target)}
    if copies or _arrays(target):
        # which copy it is on is told by the pattern's counts: now, while they are those of this shape
        for rec, dig, name in zip(_recs(out), digits, names):
            if rec is not None and dig is None and rec["k"] != "array":
                _number(rec, target, shape, name)
    if out["copy"]:                 # it is made anew when the part is edited, and this one is gone then
        _recs(out)
        asmplainpick.facts(out)
    return out


def _patterns(target):
    """The part's patterns, with the ones a MultiTransform is made of."""
    out = []
    for f in _pr()._pat_feats(target, _cache(target)):
        out += [f] + list(getattr(f, "Transformations", []) or [])
    return out


def _number(rec, target, shape, name):
    """rec["s"]: the number of the pattern copy, with the pattern's counts, for a pattern of several features at once,
    whose copies persistrefs does not count (copy_digits). Only where the part has no other pattern."""
    pr = _pr()
    cache = _cache(target)
    feats = pr._pat_feats(target, cache)
    if len(feats) != 1 or not (rec.get("c") or rec.get("b") is not None or (rec["k"] == "Vertex" and not rec["f"])):
        return
    t = pr._trails(target, shape, cache)
    what, k = _in_copy(t, name), _copy_of(t, shape, name, _made(feats[0]), cache)
    if what is not None and k is not None and pr._radices(feats[0]):
        rec["s"] = [asmhome.name(feats[0]), k, list(pr._radices(feats[0])), _setup(feats[0]), what]


def _in_copy(t, name):
    """What an element is in its copy; a point by its faces."""
    if not name.startswith("Vertex"):
        return t.in_copy(name)
    got = [t.in_copy(f) for f in t._faces_at(name)]
    return None if None in got or not got else sorted(set(x[0] for x in got))


def _copy_of(t, shape, name, made, cache):
    """The number of the copy an element is on, by its history names: 0 what was copied itself, None when they do not
    say. FreeCAD writes the number from copy 2 on. The names of what was copied, made after another feature, hold its
    own step (";:H-52d"); those of copy 1 hold neither. made: the ids of the features that were copied."""
    key = ("asmtrail copy", name)
    if key not in cache:
        cache[key] = None
        faces = [name] if name.startswith("Face") else sorted(t._faces_at(name))
        nums = set(int(k) for x in [t.of(n) for n in set([name] + faces)] if x for k in _COPY_NO.findall(x[0]))
        if len(nums) == 1:
            cache[key] = nums.pop()
        elif not nums:
            first = set(_first(t, shape, f, made) for f in faces) - {None}
            if len(first) == 1:
                cache[key] = first.pop()
    return cache[key]


def _first(t, shape, face, made):
    """0 for a face of what was copied, 1 for one of copy 1, None for another face or when it is not told."""
    got = t.of(face)
    own = got[0].rpartition("@")[2] if got else None
    if own not in made:
        return None

    if t.home is not None:
        own = t.home.local[own]

    def step(f):
        text = _pr()._pt().expand(shape.Hasher, _raw(shape, f))
        if re.search(r";:H-%s(?![0-9a-f])" % own, text) is None:
            return None
        # copy 1 of a primitive (a cylinder made without a sketch) holds that step too, and the pattern's behind it
        return 1 if re.search(r";:H-%s(:[0-9a-f]+)?,[A-Z];:H:" % own, text) else 0
    here = step(face)
    if here is not None:
        return here
    return 1 if any(step(f) == 0 for f in t.pieces("Face", got[0]) if f != face) else None


def _made(f):
    return set("%x" % asmhome.part_id(o)[2] for o in f.Originals)


def _setup(f):
    """What a pattern is made of besides its counts and spacing."""
    import hashlib
    sig = _pr()._pat_sig_nocount(f)
    if asmhome.of(f) is not None:
        sig = tuple(tuple(x) for x in asmhome.setup(sig, f))
    return hashlib.blake2b(repr(sig).encode("utf-8", "replace"), digest_size=12).hexdigest()


def _numbered(rec, target, shape, name, memo, cache):
    """_on_copy by that number."""
    pr = _pr()
    try:
        feat, k, was, setup, what = rec["s"]
        feats = pr._pat_feats(target, cache)
        if len(feats) != 1 or feats[0].Name != feat or getattr(feats[0], "Suppressed", False) or \
                _setup(feats[0]) != setup:
            return None
        to = pr._same_digits(k, was, pr._radices(feats[0]))
        if to is None or to < 0:
            return ("gone", None) if to is not None else None
        t = pr._trails(target, shape, cache)
        if not t.readable("Face" if rec["k"] == "Vertex" else rec["k"]):
            return None
        like = [x for x in ("%s%d" % (rec["k"], i + 1) for i in range(len(
            shape.Vertexes if rec["k"] == "Vertex" else getattr(shape, rec["k"] + "s")))) if _in_copy(t, x) == what]
        on = {x: _copy_of(t, shape, x, _made(feats[0]), cache) for x in like}
        there = [x for x in like if on[x] == to]
        if len(there) > 1:
            best = pr._closest(shape, there, memo, None) if rec["k"] != "Vertex" and pr._one_carrier(shape, there) \
                else None
            there = [best] if best is not None else []
        elif not there and None not in on.values():
            return "gone", None
        return ("is", there[0]) if there else None
    except Exception as err:
        _fw_log("asmtrail number", err)
        return None


def _in_step(target, h):
    """The part's patterns have the counts the shape h was made with."""
    return _state(target) >= 0 and _pr()._hash(as_made(target, target.Shape)) == h and \
        not any("Touched" in f.State for f in _patterns(target) + _arrays(target))


def _recs(e):
    if e["recs"] is None and asmplainpick.read_again(e):
        return [None] * len(e["was"])       # the import it is made on is another one: its numbers count no more
    if e["recs"] is None:
        done = {}
        for was in e["was"]:
            if was[2] not in done:
                pats = e.get("pats")        # the part's patterns when it was picked
                late = (_arrays(was[1]) or pats != [] and _patterns(was[1])) and not _in_step(was[1], e["h"])
                cache = _cache(was[1])
                rec = None if late else _record(was, cache if pats != [] else {("pfeats", id(was[1])): [],
                                                                               "home": cache["home"]})
                if not late and pats is not None and full() and (rec is None or rec["k"] != "array"):
                    rec = _with_copy(rec, was, pats)
                done[was[2]] = asmhome.out(rec, was[1])
        e["recs"] = [done[was[2]] for was in e["was"]]
    return e["recs"]


def _with_copy(rec, was, pats):
    """The record, with the patterns the part had ("t"), the copy the element is on ("on") and what it is there ("in").
    A point on copy 2 and on has these alone."""
    shape, target, name = was
    on = _copy_here(target, shape, name, _cache(target)) if pats else ["", 0, []]
    if rec is None:
        if not name.startswith("Vertex") or not on or not on[0]:
            return None
        rec = {"k": "Vertex", "f": [], "n": 0}
    rec["t"], rec["on"] = pats, on
    if on and on[0]:
        rec["in"] = _in_copy(_pr()._trails(target, shape, _cache(target)), name)
    return rec


# ---------------------------------------------------------------- saved with the mate
def _text(e, subs, prop, shown=None):
    """subs: the names in the mate now, which the file will hold (a lost pick, or a part not looked at yet). shown: the
    names there when a cut copy of the part is shown (asmsubmate), subs are those in the part then."""
    recs, plain = _recs(e), asmplainpick.facts(e)
    if all(r is None for r in recs) and full() and not plain:
        return ""
    memo = [None if m is None else [m[0], m[1], list(m[2]), list(m[3]) if m[3] is not None else None, m[4], m[5],
                                    list(m[6])] for m in e["memo"]]
    more = {"f": plain} if plain else {}
    if e.get("copy"):
        more["w"] = e["copy"]
    if e.get("path") and e["path"] != split(subs[0])[0]:
        more["h"] = e["path"]
    if e.get("afar"):
        more["a"] = 1
    if shown:
        more["x"] = shown
    if e.get("id"):
        more["u"] = e["id"]
    return json.dumps({"s": subs, "c": e["comp"], "d": e["part"], "q": e["print"], "n": e["raw"], "i": e["digits"],
                       "m": memo, "r": recs, **more, "p": prop},
                      separators=(",", ":"))


def _parse(text):
    try:
        d = json.loads(text)
        memo = [None if m is None else (m[0], m[1], tuple(m[2]), App.Vector(*m[3]) if m[3] is not None else None, m[4],
                                        m[5], tuple(m[6])) for m in d["m"]]
        return {"subs": list(d["s"]), "comp": d["c"], "part": list(d["d"]), "pdoc": None, "g": None, "h": None,
                "print": d["q"], "raw": d["n"], "digits": d["i"], "memo": memo, "was": [None] * len(d["s"]),
                "recs": d["r"], "filed": True, "plain": d.get("f"), "copy": d.get("w", 0), "afar": bool(d.get("a")),
                "path": d.get("h", split(d["s"][0])[0]), "shown": d.get("x"), "gone": _lost(d["s"]),
                "id": d.get("u")}
    except Exception as err:
        _fw_log("asmtrail record", err)
        return None


def _saved(j, prop):
    try:
        if PROP not in j.PropertiesList:
            return ""
        texts = list(getattr(j, PROP))
        if prop in _MAIN:
            i = _MAIN.index(prop)
            return texts[i] if len(texts) > i else ""
        mark = '"p":%s}' % json.dumps(prop)
        return next((t for t in texts[2:] if t.endswith(mark)), "")
    except Exception:
        return ""


# ---------------------------------------------------------------- the part as it was
_PAST = {}      # a pick's key -> [(the part's shape, its document, component, names on that shape, entry, tables, stamp)]
_STATES = 21    # FreeCAD undoes 20 steps


def remember(j):
    """The mate's picks on the shapes its parts have now (Undo and Redo put the very same shape back: recall)."""
    from . import asmpersist
    if asmpersist._any_undoing():
        return                      # half undone: names and shapes of two states
    for prop in list(_MAIN) + others(j):
        got = _get(j, prop)
        if got is None:
            continue
        key = (j.Document.Name, j.Name, prop)
        held = not _lost(got[1]) and bool(split(got[1][0])[1])
        e, memo = _ENTRY.get(key) or {}, asmpersist._MEMO.get(key) or (None, None)
        stamp = [e.get("g"), e.get("h"), memo[0], memo[1], list(got[1])]
        if held and _PAST.get(key) and _PAST[key][-1][-1] == stamp and -1 not in stamp[:3:2] and any(stamp[:4]):
            continue                # nothing was found out since
        target, shape = _leaf(key, got[0], got[1][0])
        if target is None:
            continue
        past = [x for x in _PAST.get(key, ()) if not x[0].isPartner(shape)]
        if not full() and _waits(key, target, _state(target)):
            continue                # not decided yet which copy it is
        h = _pr()._hash(shape)
        told = _in_step(target, h) or not (_patterns(target) or _arrays(target))     # which copy it is can be read
        if held and not full() and told and e.get("subs") and [e["h"], e["subs"]] != [h, got[1]]:
            now = _learn(prop, got[0], got[1], target, shape)       # FreeCAD followed it: from here on it is this
            e.update(now, digits=[a or b for a, b in zip(now["digits"], e["digits"])])
        if held:
            past.append((shape, target.Document.Name, got[0].Name, list(got[1]),
                         dict(e) if e and not e.get("stale") else None, _tables(key), stamp))
        _PAST[key] = past[-_STATES:]


def _tables(key, put=None):
    """asmpersist's own knowledge of a pick; with put it is set to that."""
    from . import asmpersist
    tables = asmpersist.tables()
    if put is None:
        return [list(x) if isinstance(x, list) else x for x in (d.get(key) for d in tables)]
    if put[-1] is None:             # asmpersist._GONE: its pattern copy went
        asmpersist.came_back(key)
    for d, was in zip(tables, put):
        d.pop(key, None)
        if was is not None:
            d[key] = list(was) if isinstance(was, list) else was


def _put_away(key, e):
    """All that is known of a pick, kept under its names for the Undo that brings it back."""
    tables = _tables(key)
    subs = (e or {}).get("subs") or tables[3] or ([tables[0][3]] if tables[0] else None)
    if subs:
        old = _OLD.setdefault(key, [])
        old.append(([split(x) for x in subs], e, tables, _PAST.get(key)))
        del old[:-_STATES]


def put_back(j):
    """An Undo or Redo of the mate itself brought another pick back: what was known of that one counts again, not what
    is known of the pick that is undone. The properties whose pick is none of those known."""
    other = []
    for prop in list(_MAIN) + others(j):
        key = (j.Document.Name, j.Name, prop)
        told = _TOLD.pop(key, None)
        if key not in _BACK:
            continue
        got = _get(j, prop)
        _BACK.discard(key)
        now = [split(x) for x in got[1]] if got is not None else None
        old = [x for x in reversed(_OLD.get(key, ()))
               if now is not None and [x[0][min(i, len(x[0]) - 1)] for i in range(len(now))] == now]
        if told is not None:        # the same names can be those of another pick, and the pick can have other names now
            old = [x for x in reversed(_OLD.get(key, ())) if x[1] is not None and x[1].get("id") == told["id"]] or \
                [x for x in old if x[1] is None or not x[1].get("id")]
        for _names, e, tables, past in old:
            _tables(key, tables)
            text = _saved(j, prop)
            filed = _parse(text) if text else None
            if e is None and filed is not None and [split(x) for x in filed["subs"]] == now:
                e = filed
            _ENTRY[key] = dict(e) if e is not None else {"stale": True, "subs": None}
            if past:
                _PAST[key] = list(past)
            else:
                _PAST.pop(key, None)
            break
        else:
            _PAST.pop(key, None)        # (of the undone pick: the next Undo in the part would bring it back)
            other.append(prop)
    return other


def recall(j, other=()):
    """Undo, Redo or Cancel put a shape back that the mate's pick has been on: the same shape has the same faces under
    the same numbers, so the pick is what it was on it. No rule is asked. The number of picks put back."""
    n = 0
    for prop in list(_MAIN) + others(j):
        key, got = (j.Document.Name, j.Name, prop), _get(j, prop)
        for shape, _pdoc, comp, subs, e, tables, _stamp in reversed(_PAST.get(key, ()) if got is not None else ()):
            if got[0].Name != comp:
                continue
            target, now = _leaf(key, got[0], subs[0])
            if target is None or not now.isPartner(shape) or (prop in other and got[1] != subs):
                continue
            if got[1] != subs:
                _write(j, prop, got[0], subs)
                n += 1
            _ENTRY.pop(key, None)
            if e is not None:
                _ENTRY[key] = dict(e, g=_state(target))
            _tables(key, tables)
            break
        else:
            if got is not None:
                _rebuilt_alike(key, got)
    return n


def _rebuilt_alike(key, got):
    """The part an Undo puts back was rebuilt since the pick was last on it (a color does that): another shape, with
    the same names in its history. What is known now is still that of the assembly's cut copy, so what was known of the
    pick on the part itself counts again, as before any rebuild: follow() goes on from there."""
    e = _ENTRY.get(key)
    if _lost(got[1]):
        return
    target, now = _leaf(key, got[0], got[1][0])
    if target is None or (e is not None and e.get("pdoc") == target.Document.Name):
        return
    from . import lostrefs
    pr = _pr()
    names = [lostrefs.mapped(now, x) for x in got[1]]
    if None in names:
        return
    for shape, pdoc, comp, subs, e, tables, _stamp in reversed(_PAST.get(key, ())):
        if pdoc != target.Document.Name or comp != got[0].Name or subs != got[1] or \
                [lostrefs.mapped(shape, x) for x in subs] != names:
            continue
        if _patterns(target) or _arrays(target):    # there a name can go over to another copy: only at the same place
            pairs = [(pr.signature(shape, pr._short(x)), pr.signature(now, pr._short(x))) for x in subs]
            if any(None in p or pr.score(*p) > pr.AGREE for p in pairs):
                continue
        if e is None:
            _ENTRY.pop(key, None)
        else:
            _ENTRY[key] = dict(e)
        _tables(key, tables)
        return


def _is_cut(j, prop):
    """The pick is on a component that an assembly cut or hole gave its own shape (asmfeature)."""
    from . import asmfeature, asmsubcut
    got = _held(j, prop)
    return got is not None and asmfeature.cut_body(asmsubcut.seen(*got)[0]) is not None


def _entry(j, prop, key):
    e = _ENTRY.get(key)
    if e is None:
        text = _saved(j, prop)
        e = _parse(text) if text else None
        if e is not None and full() and all(r is None for r in e["recs"]) and not e.get("plain"):
            e = None                # saved without picktrail: learned as it is now, with its history
        if e is not None and _is_cut(j, prop):
            e = None                # an assembly cut's shape has no history that a file keeps: learned as it is now
        if e is not None:
            _ENTRY[key] = e
    return e


def store(j):
    """The mate's picks as they are known now, written into its property (before a save, after a new pick)."""
    if not on():
        return
    try:
        from . import asmdatumpick, asmsubmate
        asmdatumpick.store(j)
        texts, props = [], list(_MAIN) + others(j)
        for prop in props:
            e = _ENTRY.get((j.Document.Name, j.Name, prop))
            got = _get(j, prop)
            text = ""
            if e is not None and not e.get("stale") and got is not None and got[0].Name == e["comp"]:
                text = _text(e, got[1], prop, asmsubmate.names((j.Document.Name, j.Name, prop)))
            if text or prop in _MAIN:
                texts.append(text)
        if PROP not in j.PropertiesList:
            if not any(texts):
                return
            j.addProperty("App::PropertyStringList", PROP, "FreeWorks",
                          "What the mate's faces, edges or points are, to find them again after an edit")
            j.setPropertyStatus(PROP, ["Hidden", "Output", "NoRecompute"])
        if list(getattr(j, PROP)) != texts:
            setattr(j, PROP, texts)
        for prop in props:
            e = _ENTRY.get((j.Document.Name, j.Name, prop))
            if e is not None:
                e.pop("new", None)
    except Exception as err:
        _fw_log("asmtrail store", err)


def store_all(doc):
    """Before the assembly is saved. Only what is known is written: a save moves nothing."""
    if not on():
        return
    asmhome.store(doc)
    from . import asmcutsketch, asmfeature, asmholeface, asmitemface
    asm = asmcutsketch.ac.assembly_of(doc)
    if asm is not None:
        asmcutsketch.store(asm)
        asmholeface.store(asm)
        asmitemface.store(asm)
    for j in doc.Objects:
        if hasattr(j, "Reference1") and hasattr(j, "Reference2"):
            put_back(j)
            try:
                asmfeature.store_picks(j)
            except Exception as err:
                _fw_log("asmtrail cut picks", err)
            for prop in list(_MAIN) + others(j):
                e = _entry(j, prop, (doc.Name, j.Name, prop))
                if e is None or e.get("stale"):
                    follow(j, prop)         # not known yet: learned as it is
            store(j)


def _file_picks(doc):
    """{(mate, property): (component, [element names])} as the assembly's file holds them (FreeCAD renames them while
    it loads a part that changed)."""
    import xml.etree.ElementTree as ET
    import zipfile
    out = {}
    try:
        with zipfile.ZipFile(doc.FileName) as z:
            root = ET.fromstring(z.read("Document.xml"))
        for o in root.find("ObjectData").findall("Object"):
            for p in o.iter("Property"):
                if p.get("name") in ("Reference1", "Reference2"):
                    x = p.find("XLink")
                    x = x if x is not None else p.find("LinkSub")
                    if x is not None:
                        out[(o.get("name"), p.get("name"))] = (x.get("name") or x.get("value"),
                                                               [s.get("value") for s in x.findall("Sub")]
                                                               or ([x.get("sub")] if x.get("sub") else []))
    except Exception as err:
        _fw_log("asmtrail file", err)
    return out


_CHECKED = {}       # assembly document -> its file's picks


def known(j):
    """Every pick of the mate was found again by what its file says it is."""
    if not full():
        return False
    for prop in list(_MAIN) + others(j):
        e = _ENTRY.get((j.Document.Name, j.Name, prop))
        if e is None or e.get("stale") or not e.get("filed"):
            return False
    return True


def sure(key):
    """The file tells enough to find the pick on the part as it is now: which copy of a pattern it is on and what it is
    there, or its history, when it is on no copy and nothing else in the part has the same."""
    e = _ENTRY.get(key)
    if e is None or e.get("stale") or not e.get("filed"):
        return False
    if _copy_known(e) and (any(d is not None for d in e["digits"]) or e["recs"][0]["k"] == "array"):
        return True
    if e.get("plain") and "b" not in e["plain"]:
        return True
    return full() and all(r is not None and (r.get("in") or (r.get("u") and not r.get("c", True)))
                          for r in e["recs"] or [None])


def loaded(j):
    """A mate from a file: its record counts only when the file holds the pick it was written for (another program can
    have picked anew and left the property as it was)."""
    doc = j.Document
    for prop in _MAIN:
        key = (doc.Name, j.Name, prop)
        e = _entry(j, prop, key)
        if e is None or not e.get("filed"):
            continue
        if doc.Name not in _CHECKED:
            _CHECKED[doc.Name] = _file_picks(doc)
        got = _CHECKED[doc.Name].get((j.Name, prop))
        if got is None or got[0] != e["comp"] or \
                [split(x) for x in got[1]] != [split(x) for x in e.get("shown") or e["subs"]]:
            _ENTRY[key] = {"stale": True, "subs": None}
        elif e.get("shown"):
            from . import asmsubmate
            asmsubmate.loaded(key, e["shown"])


# ---------------------------------------------------------------- following a pick
def picked(joint, prop, ours=False):
    """The user picked anew (or the mate was made): what was known of the old pick no longer counts. ours: it is not a
    new pick, the program looks for the old one in another way."""
    key = (joint.Document.Name, joint.Name, prop)
    e = _ENTRY.pop(key, None)
    if e is None:
        e = _parse(_saved(joint, prop)) if _saved(joint, prop) else None
    _put_away(key, e if e is not None and not e.get("stale") else None)
    if not ours:
        _PAST.pop(key, None)
    _BACK.discard(key)
    _ENTRY[key] = {"stale": True, "subs": None, "new": True}
    from . import asmdatumpick, asmsubmate
    asmsubmate.picked(key)
    asmdatumpick.picked(joint, prop)


def renamed(joint, prop):
    """The reference was written and it is not a pick: a part was given a new shape without a rebuild (a macro reads a
    file in again), FreeCAD wrote the mate's reference anew for it, and we have not looked at that shape yet."""
    from . import asmpersist, asmsubmate
    key = (joint.Document.Name, joint.Name, prop)
    e, got = _ENTRY.get(key), _get(joint, prop)
    if e is None or e.get("stale") or e.get("seen") is None or got is None or got[0].Name != e["comp"] or \
            key in asmpersist._REMOVED or key in asmpersist._GONE:
        return False
    told = asmsubmate.renamed(joint, prop)
    if told is not None:
        return told
    target, shape = _leaf(key, got[0], got[1][0])
    return target is not None and _part_id(target) == e["part"] and not shape.isPartner(e["seen"]) and \
        not asmplainpick.same_body(shape, e["seen"])        # only built once more: nothing was renamed, it is a pick


def relearn(key):
    """asmpersist's rules moved the mate (to where its pattern copy is now): learned anew there."""
    if key in _ENTRY:
        _ENTRY[key] = {"stale": True, "subs": None, "id": _ENTRY[key].get("id")}


def shape_changed(obj):
    """A part has a new shape: mates that reach it through a Part container or a sub-assembly (asmpersist's own
    observer finds the ones on the part itself)."""
    from . import asmpersist, asmsubmate
    for j in asmsubmate.on_body(obj):
        asmpersist.keep_joint(j, force=True)
    ident = None
    for (dname, jname, prop), e in list(_ENTRY.items()):
        if e.get("pdoc", "") not in (None, obj.Document.Name) or not e["subs"] or "." not in str(e["subs"][0]):
            continue
        ident = ident or _part_id(obj)
        doc = App.listDocuments().get(dname) if e["part"] == ident else None
        j = doc.getObject(jname) if doc is not None else None
        if j is not None:
            asmpersist.keep_joint(j, force=True)


def undone(joint, prop):
    """Undo or Redo of the mate puts a pick back, and its record with it (put_back, when it is through)."""
    key = (joint.Document.Name, joint.Name, prop)
    if key not in _BACK:
        e = _ENTRY.get(key)
        _put_away(key, e if e is not None and not e.get("stale") else None)
        _BACK.add(key)
    _ENTRY.pop(key, None)
    from . import asmdatumpick, asmsubmate
    asmsubmate.picked(key)
    asmdatumpick.undone(joint, prop)


def text_back(j):
    """Undo or Redo wrote the mate's records. FreeCAD tells of a pick only when its names change, and another pick can have
    had the same number while the part was another one: the record tells which pick it is."""
    if not getattr(j.Document, "Transacting", False):
        return
    for prop in list(_MAIN) + others(j):
        key, text = (j.Document.Name, j.Name, prop), _saved(j, prop)
        filed = _parse(text) if text else None
        if filed is None:
            continue
        _TOLD[key] = filed
        e = _ENTRY.get(key)
        # (a pick in a file from before 0.5.5's last build has no id, each new one has)
        if key not in _BACK and e is not None and not e.get("stale") and e.get("id") != filed["id"]:
            undone(j, prop)


def is_new(j):
    from . import asmdatumpick
    return (asmdatumpick.is_new(j)
            or any((_ENTRY.get((j.Document.Name, j.Name, p)) or {}).get("new") for p in list(_MAIN) + others(j)))


def _traded(j):
    """FreeCAD's solver trades a mate's two sides by itself (a plane beside a cylinder, also for the moment in which a
    part that was rebuilt has another face under the old number): what is known goes with the picks. Else each side
    would be learned anew, by a number that is another face's now."""
    from . import asmpersist
    keys, got = [(j.Document.Name, j.Name, p) for p in _MAIN], [_get(j, p) for p in _MAIN]
    if None in got or got[0][0].Name == got[1][0].Name:
        return
    known = [_entry(j, p, key) for p, key in zip(_MAIN, keys)]
    if any(e is None or e.get("stale") for e in known) or \
            [e["comp"] for e in known] != [got[1][0].Name, got[0][0].Name]:
        return
    a, b = keys
    from . import asmsubmate
    asmsubmate.trade(a, b)
    for d in (_ENTRY,) + tuple(asmpersist.tables()):
        x, y = d.pop(a, None), d.pop(b, None)
        if y is not None:
            d[a] = y
        if x is not None:
            d[b] = x
    past = [_PAST.get(key, []) for key in keys]     # (recall takes those of the component that is there)
    for key, states in zip(keys, (past[0] + past[1], past[1] + past[0])):
        if states:
            _PAST[key] = states[-2 * _STATES:]


def changed(j, name):
    """A property with a pick was written: by an Undo or Redo, or with a new pick in it."""
    from . import asmpersist, asmsubmate
    if asmpersist._setting or asmpersist.opening(j.Document):
        return
    if name in _MAIN and not asmpersist._any_undoing():
        _traded(j)
    for prop in list(_MAIN) + others(j):
        if prop.partition("/")[0] != name:
            continue
        key = (j.Document.Name, j.Name, prop)
        if asmpersist._any_undoing():
            if getattr(j.Document, "Transacting", False):
                undone(j, prop)
            _ENTRY.pop(key, None)
            continue
        e, got, raw = _ENTRY.get(key), _get(j, prop), _held(j, prop)
        if "/" not in prop and (asmpersist._any_rebuilding() or got is None or _lost(raw[1]) or renamed(j, prop)):
            continue                # FreeCAD renamed the link while a part was rebuilt
        if e is None or e.get("stale") or got is None or got[0].Name != e["comp"]:
            picked(j, prop)
            continue
        other = asmsubmate.anew(key, e, raw)
        if got[1] != e["subs"] if other is None else other:
            picked(j, prop)


def _set(j, prop, comp, subs):
    from . import asmpersist
    asmpersist._setting.append(1)
    try:
        _put(j, prop, comp, subs)
    finally:
        asmpersist._setting.pop()


def _write(j, prop, comp, subs):
    """The mate's pick is subs, as _get tells it. On a cut copy of the part asmsubmate.show() writes the names."""
    from . import asmsubmate
    if not asmsubmate.is_on((j.Document.Name, j.Name, prop)):
        _set(j, prop, comp, subs)


def _tell_old(key, subs, target, shape, g, h):
    """asmpersist's own memory goes with the pick, so its rules do not judge it by an older state."""
    from . import asmpersist
    name = _pr()._short(split(subs[-1])[1])
    was = asmpersist._MEMO.get(key)
    asmpersist._MEMO[key] = (g, h, _facts(target, shape, g, h, name)[2], name)
    if was is not None and h is not None and was[1] == h and was[3] == name and key in asmpersist._MAPS:
        return          # the same shape: a pattern's new count can be set already while its copies are not made yet
    box, names = _alike(target, shape, g, h), tuple(split(x)[1] for x in subs)
    learned = (asmpersist._MAPS, asmpersist._COPIES, asmpersist._CIDX)
    if names not in box:
        asmpersist._learn_map(key, shape, name, list(subs), target)
        box[names] = [d.get(key) for d in learned]
        return
    asmpersist._SUBS[key] = list(subs)
    for d, was in zip(learned, box[names]):
        if was is None and d is not asmpersist._MAPS:
            d.pop(key, None)
        else:
            d[key] = list(was) if isinstance(was, list) else was


def _waits(key, target, g):
    """A part with patterns in the middle of its rebuild (their counts and its shape can disagree)."""
    from . import asmpersist
    return g < 0 and not asmpersist._NODEFER and \
        bool(key in asmpersist._CIDX or _patterns(target) or _arrays(target))


def _newer_import(e, shape):
    """Another file took the place of an imported part while the assembly was closed: a newer version of it, so its
    picks are looked for there."""
    return bool(e["pdoc"] is None and e.get("plain") and asmplainpick.is_plain(shape))


def follow(j, prop):
    """The mate's pick on the part as it is now. None: not decided here (asmpersist's rules go on); else the number of
    changes made."""
    if not on():
        return None
    from . import asmpersist, asmsubmate
    if asmpersist._any_undoing():
        return None if _held(j, prop) is None else 0        # half undone: looked at when it is through (undo_done)
    return asmsubmate.show(j, prop, _follow(j, prop))


def _follow(j, prop):
    from . import asmpersist
    got = _get(j, prop)
    if got is None:
        return None
    if prop in _MAIN:
        _traded(j)
    comp, subs = got
    key = (j.Document.Name, j.Name, prop)
    if key in asmpersist._REMOVED or (key in asmpersist._GONE and not _copy_known(_entry(j, prop, key))):
        return None                 # its pattern copy went: asmpersist waits for that copy
    names = [split(x)[1] for x in subs]
    bare = prop in _MAIN and not any(names) and split(subs[0])[0]
    if bare:                        # a rebuild of the part took our lost mark away (_missing) and left "Body."
        e = _entry(j, prop, key) or {}
        was, ways = e.get("subs"), [e.get("path") and asmhome.path_in(comp, e["path"])] * 2
        if not was or len(was) != len(subs) or any(bare not in (split(x)[0], way) for x, way in zip(was, ways)):
            from . import asmdatumpick
            return asmdatumpick.follow(j, prop, comp, subs)     # a plane, an axis or a point of the part
        names = [split(x)[1] for x in was]
        subs = [bare + "?" + n for n in names]
    elif not any(names):
        from . import asmdatumpick
        return asmdatumpick.follow(j, prop, comp, subs)
    if any(n[:4] not in ("Face", "Edge", "Vert") for n in names):
        return None
    lost = _lost(subs)
    e = _entry(j, prop, key)
    known = e is not None and not e.get("stale")
    if known and e["comp"] == comp.Name:
        subs = _way_there(e, comp, subs) or subs
        if split(subs[0])[0] and asmhome.is_copy(comp) and comp.getSubObject(split(subs[0])[0], 1) is None:
            # FreeCAD would take the body of that name in the assembly's file: another instance's
            return 0 if _state(comp) < 0 else _missing(j, prop, comp, subs, lost and not bare, e, -1)
    target, shape = _leaf(key, comp, subs[0])
    if target is None:
        return None
    if e is not None:
        e["seen"] = shape
    g = _state(target)
    copy = asmhome.copy_id(target)
    if known and not lost and e["g"] == g and g >= 0 and e["subs"] == subs == got[1] and e["copy"] == copy and \
            e["comp"] == comp.Name and not asmplainpick.replaced(e, shape):
        return 0
    if _waits(key, target, g) or asmplainpick.waits(e, target, shape, g) or \
            (copy and g < 0 and not asmpersist._NODEFER):
        # a part with patterns, mid-rebuild (their counts and its shape can disagree): decided when that ends
        asmpersist._DEFER.setdefault(target.Document.Name, set()).add((j.Document.Name, j.Name))
        return 0
    if known and (e["comp"] != comp.Name or e["part"] != _part_id(target) and not _newer_import(e, shape)
                  or e["pdoc"] not in (None, target.Document.Name) and e["copy"] == copy):
        known = False               # another part stands there now
        _by_place(key, e)
        if not lost:
            e = {"stale": True, "new": True}
    if not known:
        if lost:
            return None
        new, ident = bool(e and e.get("new")), (e or {}).get("id")
        e = _ENTRY[key] = _learn(prop, comp, subs, target, shape)
        e["seen"] = shape
        e["id"] = uuid.uuid4().hex[:12] if new else ident
        if new:
            e["new"] = True
        return None
    if e["copy"] != copy:
        _elsewhere(e, target, copy)
    pr = _pr()
    h = pr._hash(shape)
    here = [_facts(target, shape, g, h, n) for n in names] if not lost else []
    still = not lost and all(_same_print(p, f[0]) for p, f in zip(e["print"], here))
    # then the same name in the same place can be another copy (3 x 2 to 3 x 1; copy 1 of a pattern that is new)
    counts = _counts_changed(e, target) or _new_pattern(e, target)
    if still and not counts and e["raw"] == [f[1] for f in here]:
        _keep(e, j, prop, key, comp, subs, target, shape, g, h)
        return 0
    if key in asmpersist._CIDX and not hasattr(pr, "_told") and \
            any(r is None or r.get("c", r["k"] == "Vertex") or not r.get("u", True) for r in _recs(e)):
        return None                 # on a pattern's copy: told by its number in the pattern
    if e.get("afar"):
        found = _look_afar(e, target, shape, names)
    elif asmplainpick.counts(e, target, shape):
        found = asmplainpick.look(e, target, shape)     # an imported part: there is no history to tell by
    else:
        found = _look(e, target, shape, names)
    if prop not in _MAIN and not e.get("afar"):
        found = [x or _by_name(e, k, target, shape) for k, x in enumerate(found)]
    if not counts:
        found = [x or _untouched(e, k, shape) for k, x in enumerate(found)]
    if None in found and (counts or not still) and prop in _MAIN and full() and (copy or asmplainpick.facts(e)):
        found = _sure(e, target, shape, found)      # FreeCAD can have left the old number, another element's now
    first, last = found[0], found[-1]
    if prop in _MAIN and hasattr(j, "JointType") and first is not None and first[0] != "gone" and \
            (last is None or last[0] == "gone"):
        # the point of the face the mate was placed by is gone: that matters only to a mate that uses it
        if j.JointType == "Distance" or e["subs"][0] == e["subs"][-1]:
            found = [first] * len(found)
    if None in found:
        if still and not counts:
            _keep(e, j, prop, key, comp, subs, target, shape, g, h)
            return 0
        _by_place(key, e)
        return None
    if any(x[0] == "gone" for x in found):
        if _is_cut(j, prop):
            return None             # the assembly's cuts made this shape: asmfeature knows what they took away
        e["part"] = _part_id(target)        # (another file, a newer version of an imported part)
        return _missing(j, prop, comp, subs, lost and not bare, e, g)
    new = [split(x)[0] + f[1] for x, f in zip(subs, found)]
    asmpersist.came_back(key)
    moved = lost or [split(x) for x in new] != [split(x) for x in got[1]]
    if moved:
        try:
            _write(j, prop, comp, new)
        except Exception as err:
            App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, err))
            return 0
        App.Console.PrintLog("FreeCAD: mate %s keeps its %s: %s -> %s\n"
                             % (j.Label, prop, ", ".join(subs), ", ".join(new)))
    if any(x[0] == "new" for x in found):   # what it was is no more: from here on it is what stands in its place
        ident = e.get("id")
        e.clear()
        e.update(_learn(prop, comp, new, target, shape), seen=shape, id=ident)
    _keep(e, j, prop, key, comp, new, target, shape, g, h)
    return 1 if moved else 0


def follow_others(j):
    """The mate's further picks (others), then a reference that was taken from one of them: a Hinge, or a Distance on a
    round face, names a circular edge of the round face picked. That edge can go (a chamfer on the hole) and the face
    stay: another edge of the face is as good."""
    n = 0
    from . import asmcore as ac
    names = others(j)
    for prop in names:
        n += follow(j, prop) or 0
    for i, main in enumerate(_MAIN):
        got = _held(j, main)
        if got is None or not _lost(got[1]):
            continue
        for prop in names:
            pick = _held(j, prop) if prop in ("FwHingePicks/%d" % i, "FwRoundPick/0") else None
            if pick is None or pick[0] is not got[0] or _lost(pick[1]) or \
                    (prop == "FwRoundPick/0" and not j.FwRoundPick.startswith(str(i + 1))):
                continue
            edge = ac.circle_edge(pick[0], pick[1][0])
            if edge:
                picked(j, main, ours=True)
                _set(j, main, got[0], [edge, edge])
                follow(j, main)
                renew(j)
                n += 1
    return n


def _copy_known(e):
    """Which copy of a pattern the pick is on, and what it is in that copy."""
    return e is not None and not e.get("stale") and \
        all(r is not None and (r.get("s") or r["k"] == "array" or (r.get("q") and d is not None))
            for r, d in zip(e["recs"] or [None], e["digits"]))


def _counts_changed(e, target, k=None):
    """The pattern the pick is on has other counts than when its copy's number was read. k: this element's only."""
    changed = getattr(_pr(), "digits_changed", None)
    rows = e["digits"] if k is None else e["digits"][k:k + 1]
    return changed is not None and any(d is not None and changed(asmhome.into(d, target), target) for d in rows)


def _look(e, target, shape, names):
    """What each element of the pick is on this shape (_find's answers). names: their names now."""
    recs, cache, found, out = [asmhome.into(r, target) for r in _recs(e)], _cache(target), {}, []
    digits = [asmhome.into(d, target) for d in e["digits"]]
    for k, name in enumerate(names):
        was = e["was"][k]
        old = was[2] if was is not None else split(e["subs"][k])[1]
        if old not in found:
            if recs[k] is not None and recs[k]["k"] == "array":
                got = _same_copy(recs[k], target, shape, name, cache)
            elif not full():        # exactly as it was, or of the same name; a pattern's copy goes by its number
                spot = _named(shape, e["raw"][k], old) or _in_place(shape, e["print"][k], e["memo"][k]) \
                    if e["digits"][k] is None else None
                got = ("is", spot) if spot is not None else None
            elif recs[k] is not None and recs[k].get("s"):
                got = _numbered(recs[k], target, shape, name, e["memo"][k], cache)
            elif _patterned_since(recs[k], target, cache):
                got = _not_copied(recs[k], was, target, shape, name, e["memo"][k], cache)
            elif _counts_changed(e, target, k) and (recs[k] or {}).get("on") != ["", 0, []]:
                # its name can be another copy's now: only its number tells
                got = _on_copy(recs[k], digits[k], target, shape, name, e["memo"][k], cache)
            else:
                got = None
                if _numbers_as_before(recs[k], target):
                    got = _find(recs[k], was, target, shape, name, e["memo"][k], cache)
                got = got or _on_copy(recs[k], digits[k], target, shape, name, e["memo"][k], cache)
            if got is None and full():
                got = _same_in_copy(recs[k], target, shape, e["memo"][k], cache)
            if got is not None and got[0] == "gone":
                spot = _in_place(shape, e["print"][k], e["memo"][k])
                if spot is not None and _of_that_copy(recs[k], target, shape, spot, cache):
                    got = "new", spot
            found[old] = got
        out.append(found[old])
    return out


def _elsewhere(e, target, copy):
    """The component shows another copy of the part now (asmhome), or the part itself: what the pick is counts there
    too, its element name and FreeCAD's history name do not."""
    _recs(e)
    asmplainpick.facts(e)
    n = len(e["subs"])
    e.update(copy=copy, pdoc=target.Document.Name, g=None, h=None, afar=True, was=[None] * n, raw=[None] * n, at=None)


def _look_afar(e, target, shape, names):
    """The pick on another copy of the part: by its history; what has none by what can be seen of it; or else it is what
    stands exactly where it was. A number says nothing here."""
    return _sure(e, target, shape, _look(e, target, shape, names))


def _sure(e, target, shape, found):
    """found, with an answer for every pick whose history says nothing: by what can be seen of it on an import, or else
    what stands exactly where it was. Its number alone is no answer."""
    if None in found and asmplainpick.facts(e):
        found = [x or y for x, y in zip(found, asmplainpick.look(e, target, shape))]
    recs, cache = [asmhome.into(r, target) for r in _recs(e)], _cache(target)
    for k, x in enumerate(found):
        if x is None:
            spot = _in_place(shape, e["print"][k], e["memo"][k])
            sure = spot is not None and (not (_patterns(target) or _arrays(target)) or
                                         recs[k] is not None and _of_that_copy(recs[k], target, shape, spot, cache))
            found[k] = ("is", spot) if sure else ("gone", None)
    return found


def _numbers_as_before(rec, target):
    """The pick is on no copy, or its copy has the number it had: then its history still says which one it is."""
    on = rec.get("on") if rec is not None and rec["k"] != "array" else None
    if not on or not on[0]:
        return True
    now = _same_copy_now(on, target)
    return now is not None and (now == "gone" or now[1] == on[1])


def _same_in_copy(rec, target, shape, memo, cache):
    """The same element of the same copy, whatever number that has now, or of what was copied, also when the pattern is
    no more; "gone" when the copy is not made any more. None: not told."""
    if rec is None or not rec.get("on") or rec["k"] == "array":
        return None
    now, kind, pr = _same_copy_now(rec["on"], target), rec["k"], _pr()
    if now is None or now == "gone":
        return now and ("gone", None)
    t, key = pr._trails(target, shape, cache), ("asmtrail in", kind)
    if not now[0]:
        like = t.pieces(kind, rec["p"]) if kind != "Vertex" else []
    elif rec.get("in"):
        if key not in cache:
            count = len({"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}[kind])
            cache[key] = [(x, _in_copy(t, x)) for x in ("%s%d" % (kind, i + 1) for i in range(count))]
        like = [x for x, what in cache[key] if what == rec["in"]]
    else:
        return None
    there = [x for x in like if _copy_here(target, shape, x, cache) == now]
    if len(there) > 1 and kind != "Vertex" and pr._one_carrier(shape, there):
        there = [x for x in (pr._closest(shape, there, memo, None),) if x is not None]
    return ("is", there[0]) if len(there) == 1 else None


def _of_that_copy(rec, target, shape, spot, cache):
    """The element that stands where a lost pick was is on the same copy of a pattern: with fewer copies over the same
    length another one can stand there."""
    if rec["k"] == "array":
        return rec.get("a") is None or _pr()._draft_index_of(target, shape, spot, cache) == rec["a"]
    want = _same_copy_now(rec.get("on", ["", 0, []]), target)
    return want is not None and _copy_here(target, shape, spot, cache) == want


def _new_pattern(e, target):
    """The part has a pattern now that it did not have when the pick was made."""
    then = e.get("pats")
    if then is None:
        then = next((r["t"] for r in e.get("recs") or () if r is not None and "t" in r), None)
    return then is not None and any(asmhome.name(f) not in then for f in _pr()._pat_feats(target, _cache(target)))


def _patterned_since(rec, target, cache):
    """The pick was on no pattern's copy, and the part has a pattern now that it did not have then."""
    return rec is not None and "t" in rec and rec["k"] != "Vertex" and rec["on"] == ["", 0, []] and \
        any(f.Name not in rec["t"] for f in _pr()._pat_feats(target, cache))


def _not_copied(rec, was, target, shape, name, memo, cache):
    """_find for that pick: what was copied, not its copy 1, which has the same history and can stand just where the
    pick was."""
    pr = _pr()
    feats = pr._pat_feats(target, cache)
    if not any(len(getattr(f, "Originals", None) or ()) > 1 for f in feats):
        return _find(dict(rec, b=""), was, target, shape, name, memo, cache)
    if len(feats) > 1:
        return None
    t = pr._trails(target, shape, cache)        # several features at once: persistrefs does not count these
    made = _made(feats[0])
    there = [x for x in t.pieces(rec["k"], rec["p"]) if not _copy_of(t, shape, x, made, cache)]
    if len(there) > 1 and pr._one_carrier(shape, there):
        there = [x for x in (pr._closest(shape, there, memo, None),) if x is not None]
    return ("is", there[0]) if len(there) == 1 else None


def _on_copy(rec, digits, target, shape, name, memo, cache):
    """On a pattern's copy after the pattern changed: the same element of the same copy (as SolidWorks: told by the
    copy's number in each direction), "gone" when that copy is not made any more, None when it can't be told."""
    pr = _pr()
    if rec is None or not full() or not rec.get("q") or digits is None or not hasattr(pr, "_follow_rec"):
        return None
    try:
        got = pr._follow_rec(pr._rec_in(digits), shape, name, cache, target, multi=True, what=rec["q"])
        if isinstance(got, tuple):          # in pieces (copies that run into each other): one of them, the nearest
            got = name if name in got else pr._closest(shape, list(got), memo, None)
    except Exception as err:
        _fw_log("asmtrail copy", err)
        return None
    return None if got is None else ("gone", None) if got == "gone" else ("is", got)


def _named(shape, raw, old):
    """The element FreeCAD's history name stands for on this shape, of the kind of the old one, or None. FreeCAD goes by
    it at a rebuild of the part, not at an Undo."""
    name = shape.getElementIndexedName(raw) if raw else None
    name = name[0] if isinstance(name, tuple) else name
    return name if name and name != raw and split(name)[1][:4] == old[:4] else None


def _untouched(e, k, shape):
    """The element of the same history name, when it is also exactly where and as large as it was. (After Undo and Redo
    in a part, FreeCAD can write another number into the mate though nothing in the part is different.)"""
    old = split(e["subs"][k])[1]
    name = _named(shape, e["raw"][k], old)
    return ("is", name) if name and _same_print(e["print"][k], _print(shape, name)) else None


def _by_name(e, k, target, shape):
    """A pick kept as text whose history does not tell: FreeCAD renames links only, so its rule is applied here (the
    element with the same history name), and on a pattern's copy the copy's number."""
    pr = _pr()
    try:
        digits = asmhome.into(e["digits"][k], target)
        if digits is not None and pr.digits_changed(digits, target):
            name = pr.follow_digits(digits, target, shape, split(e["subs"][k])[1], {})
        else:
            name = _named(shape, e["raw"][k], split(e["subs"][k])[1]) if e["raw"][k] else \
                _in_place(shape, e["print"][k], e["memo"][k])
        name = name[0] if isinstance(name, tuple) else name
        if name and name != "gone" and split(name)[1][:4] == split(e["subs"][k])[1][:4]:
            return "is", name
    except Exception as err:
        _fw_log("asmtrail name", err)
    return "gone", None


def _by_place(key, e):
    """A part without history that changed while the assembly was closed: judged by asmpersist as one that changed
    before its eyes, by where the pick was when the assembly was saved."""
    from . import asmpersist
    if key[2] in _MAIN and e["pdoc"] is None and e["raw"][-1] is None and e["memo"][-1] is not None and \
            key not in asmpersist._MEMO:
        asmpersist._MEMO[key] = (-1, None, e["memo"][-1], split(e["subs"][-1])[1])


def carry(j, prop):
    """What the mate's pick is, to be found on another version of its part (Replace Components), or None."""
    try:
        put_back(j)
        key = (j.Document.Name, j.Name, prop)
        if follow(j, prop) is None and (_ENTRY.get(key) or {"stale": True}).get("stale"):
            return None
        e = _ENTRY[key]
        _recs(e)
        return dict(e, was=[None] * len(e["was"]))
    except Exception as err:
        _fw_log("asmtrail carry", err)
        return None


def on_version(e, comp):
    """The pick e (carry) on the part comp shows now: its sub-names, "gone", or None when that is another part or its
    history does not tell. A part saved under another name and changed there is the same part, a version of it."""
    if e is None or not on():
        return None
    target, shape = leaf(comp, e["subs"][0])
    if target is None or _part_id(target) != e["part"]:
        return None
    names = [split(x)[1] for x in e["subs"]]
    found = _look(e, target, shape, names)
    if None in found:
        return None
    if any(x[0] == "gone" for x in found):
        return "gone"
    return [split(x)[0] + f[1] for x, f in zip(e["subs"], found)]


def _keep(e, j, prop, key, comp, subs, target, shape, g, h):
    """The pick was found: where it is now. What it IS stays as it was when it was picked."""
    if e["recs"] is None and all(w is not None for w in e["was"]) and e["h"] != h:
        if _patterns(target):
            e.update(_learn(prop, comp, subs, target, shape))       # it could not be read in time: as it is now
        else:
            _recs(e)                # read while the shape it was picked on is at hand
    if e.get("filed") and not e.get("ends") and full():
        # a record from before 0.6.0 does not say which end of a boss is which: they are called as it says now
        e["ends"], cache, pr = True, _cache(target), _pr()
        e["recs"] = [pr._with_ends(r, pr.as_now(shape, target, split(x)[1], cache), cache)
                     if r is not None and r["k"] != "array" and "en" not in r else r for r, x in zip(e["recs"], subs)]
    here = [_facts(target, shape, g, h, split(x)[1]) for x in subs]
    at = asmplainpick.taken(e, target, shape)
    e.update(subs=list(subs), g=g, h=h, pdoc=target.Document.Name, afar=False, gone=False, print=[f[0] for f in here],
             raw=[f[1] for f in here], memo=[f[2] for f in here], at=at,
             plain=None if at is not e.get("at") else e.get("plain"))
    if prop in _MAIN:
        _tell_old(key, subs, target, shape, g, h)
        renew(j)


def _missing(j, prop, comp, subs, lost, e, g):
    """The face is gone: the mate keeps the lost pick, shows an error and waits for it (or for a new one)."""
    e["g"] = g
    if lost:
        return 0
    path, name = split(subs[0])
    # FreeCAD drops "Body.?Face3" ("Body." is left), and makes it itself from a history name that is not there
    mark = path + GONE if path and "/" not in prop else path + "?"
    try:
        _write(j, prop, comp, [mark + split(x)[1] for x in subs])
        e["gone"] = True
    except Exception as err:
        App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, err))
        return 0
    App.Console.PrintLog("FreeCAD: mate %s: its %s (%s) is no longer in the part\n" % (j.Label, prop, name))
    return 1


# ---------------------------------------------------------------- the mate's own points
def renew(j):
    """FreeCAD works out a mate's two points when the mate is rebuilt. A part changed by Undo or Redo does not make it
    rebuild, and the solver went on with the points of the undone edit."""
    from . import asmcore as ac
    try:
        refs = (j.Reference1, j.Reference2)
        if any(not r or r[0] is None or len(r[1]) < 2 or _lost(r[1]) for r in refs) or \
                not hasattr(getattr(j, "Proxy", None), "findPlacement"):
            return False
        for i, r in enumerate(refs):
            if getattr(j, "Detach%d" % (i + 1), False):
                continue
            now, had = j.Proxy.findPlacement(j, r, i), getattr(j, "Placement%d" % (i + 1))
            if not ac.same_place(now, had, 1e-9):
                j.Proxy.updateJCSPlacements(j)
                j.touch()
                return True
    except Exception as err:
        _fw_log("asmtrail renew", err)
    return False


def _mates_on(pdoc):
    """The mates whose picks are on a part of this document."""
    out = {k[:2]: 1 for k, e in _ENTRY.items() if e.get("pdoc") == pdoc}
    out.update((k[:2], 1) for k, past in _PAST.items() if any(x[1] == pdoc for x in past))
    from . import asmdatumpick, asmsubmate
    out.update(dict.fromkeys([*asmdatumpick.mates_on(pdoc), *asmsubmate.mates_on(pdoc)], 1))
    for dname, jname in out:
        doc = App.listDocuments().get(dname)
        j = doc.getObject(jname) if doc is not None else None
        if j is not None:
            yield j


def undo_done(doc):
    """Undo, Redo or Cancel in a part: the mates on it look again."""
    from . import asmgen, asmpersist
    if any(True for _j in _mates_on(doc.Name)):
        asmgen.bump(doc, rebuilt=True)          # the part has another shape, with no rebuild to tell of it
    for j in list(_mates_on(doc.Name)):
        try:
            back = recall(j, put_back(j))
            if not asmpersist.keep_joint(j, force=True) and back:
                j.touch()
                j.recompute()           # FreeCAD may have run it on the lost name already
            renew(j)
        except Exception as err:
            _fw_log("asmtrail undo", err)


def forget(joint=None, doc=None):
    from . import asmsubmate
    if joint is None and doc is None:
        for d in (_ENTRY, _OLD, _PAST, _TOLD, _BACK, _CACHE, _CHECKED, _ALIKE):
            d.clear()
        asmhome.forget()
        asmsubmate.forget()
        return
    dname = joint.Document.Name if joint is not None else doc.Name
    from . import asmdatumpick
    asmdatumpick.forget(dname, joint.Name if joint is not None else None)
    asmsubmate.forget(dname, joint.Name if joint is not None else None)
    for d in (_ENTRY, _OLD, _PAST, _TOLD):
        for k in [k for k in d if k[0] == dname and (joint is None or k[1] == joint.Name)]:
            d.pop(k, None)
            _BACK.discard(k)
    if joint is None:
        _CHECKED.pop(dname, None)
        asmhome.forget(doc)
        for d in (_CACHE, _ALIKE):
            for k in [k for k in d if k[0] == dname]:
                d.pop(k, None)
        for k, past in _PAST.items():
            _PAST[k] = [x for x in past if x[1] != dname]
        for e in _ENTRY.values():           # a closed part's shapes are let go; what the picks are is read before
            if e.get("pdoc") == dname and e.get("recs") is not None:
                e["was"] = [None] * len(e["was"])
