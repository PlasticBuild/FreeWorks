# SPDX-License-Identifier: LGPL-2.1-or-later
"""A part is one part, whichever of its configurations an instance shows (0.5.5, reliable edits).

An instance with a Referenced configuration of its own links a copy of the part that FreeCAD keeps in the assembly's
document (asmcfginst). The copy's features have ids of their own, mostly other names too, and FreeCAD makes the whole
copy anew when the part is edited. What is known of a mate's pick (asmtrail) is kept in the ids and names of the part
itself, so it still counts after the instance shows another configuration, and after the copy was made anew.

of(object) says how to read a copy as the part. What can't be read that way for certain has no history there: the pick
is then looked for by its place, or the mate says that it is missing."""
import json
import re

import FreeCAD as App

PROP = "FwCopyOf"       # on the instance: which part each object of its copy stands for, as text for the file
_HOMES = {}             # (document, name, id) of an object of a copy -> its Home
_NOW = {}               # document -> [its state, {the same key: a Home that is not whole, None for a part itself}]
_MOST = 4000
_QUOTED = re.compile(r"'([^']+)'")
_LINKS = ("Originals", "BaseFeature", "Direction", "Direction2", "Axis", "MirrorPlane", "Transformations")


def _fw_log(site, err):
    from . import asmtrail
    asmtrail._fw_log(site, err)


class Home(object):
    """Of one copy. ids: {id in the copy: id in the part}, hexadecimal as in FreeCAD's history names. loose: ids in the
    copy whose faces are only numbers, which another reading can number in another way. names: {name in the copy: name
    in the part}. parts: {id in the copy, as a number: [the part file's Uid, name, id]}."""

    def __init__(self, top, ids, loose, names, parts, whole):
        self.top, self.ids, self.loose, self.names, self.parts = top, ids, loose, names, parts
        self.whole = whole
        self.back = dict((b, a) for a, b in names.items())
        self.local = dict((b, a) for a, b in ids.items())


def is_copy(link):
    """The instance can show a configuration of its own."""
    return getattr(link, "LinkCopyOnChange", "Disabled") not in ("Disabled", 0) and \
        getattr(link, "LinkCopyOnChangeSource", None) is not None


def of(obj):
    """The Home of the copy obj is in, None for a part itself."""
    try:
        doc, key = obj.Document, (obj.Document.Name, obj.Name, obj.ID)
        got = _HOMES.get(key)
        if got is not None:
            return got
        from . import asmtrail
        g = asmtrail._state(obj)
        now = _NOW.get(doc.Name)
        if now is None or now[0] != g or g < 0:
            now = _NOW[doc.Name] = [g, {}]
        if key in now[1]:
            return now[1][key]
        link, top = _instance(obj)
        now[1][key] = None
        if link is None:
            return None
        home = _saved(link, top) or _pair(link.LinkCopyOnChangeSource, top, not link.LinkCopyOnChangeTouched)
        if obj.ID not in home.parts:
            return None
        if home.whole:
            if len(_HOMES) > _MOST:
                _HOMES.clear()
            _HOMES.update(((doc.Name, o.Name, o.ID), home) for o in _objects(top) if o.ID in home.parts)
        else:
            now[1].update(((doc.Name, o.Name, o.ID), home) for o in _objects(top) if o.ID in home.parts)
        return home
    except Exception as err:
        _fw_log("asmhome of", err)
        return None


def _objects(top):
    return [top] + [o for o in top.OutListRecursive if o.Document is top.Document]


def _instance(obj):
    """(the instance that shows the copy obj is in, the top object of that copy), or (None, None)."""
    top = obj
    for _step in range(8):
        for link in top.InList:
            if link.isDerivedFrom("App::Link") and is_copy(link) and link.getLinkedObject(False) is top and \
                    link.LinkCopyOnChangeSource is not top:
                return link, top
        top = top.getParentGeoFeatureGroup()
        if top is None:
            break
    return None, None


def _pair(part, top, fresh):
    """The copy was made object by object: the links of the two lead to the same things in the same order. fresh: the
    part has not been edited since, or what is third in it now need not be what was third in it then."""
    pairs, taken, todo, whole = {}, {}, [(part, top)], fresh
    while todo:
        a, b = todo.pop()
        if a is b:
            continue                    # neither was copied (it is in a third file)
        if a.TypeId != b.TypeId or pairs.get(b, a) is not a or taken.get(a, b) is not b:
            whole = False
            continue
        if b in pairs:
            continue
        pairs[b], taken[a] = a, b
        have = set(b.PropertiesList)
        for prop in a.PropertiesList:
            kind = a.getTypeIdOfProperty(prop)
            if "Link" not in kind or prop not in have:
                continue
            there, here = _linked(getattr(a, prop, None)), _linked(getattr(b, prop, None))
            if len(there) == len(here):
                todo += zip(there, here)
            elif "Hidden" not in kind:
                whole = False
    solid = [o for o in _objects(top) if o.isDerivedFrom("Part::Feature")]
    whole = whole and all(o in pairs for o in solid)
    return _made(top, dict((b, _home_of(a)) for b, a in pairs.items()), whole)


def _linked(value):
    if hasattr(value, "TypeId") and hasattr(value, "Document"):
        return [value]
    if isinstance(value, (tuple, list)):
        return [x for v in value for x in _linked(v)]
    return []


def _home_of(obj):
    """[Uid, name, id] of the part's object; a subassembly's instance can show a copy itself, and be copied again."""
    home = of(obj)
    return home.parts[obj.ID] if home is not None else [str(obj.Document.Uid), obj.Name, obj.ID]


def _made(top, parts, whole):
    from . import picknumbers
    ids = dict(("%x" % b.ID, "%x" % a[2]) for b, a in parts.items()) if whole else {}
    whole = whole and len(set(ids.values())) == len(ids)
    names = dict((b.Name, a[1]) for b, a in parts.items())
    loose = set("%x" % b.ID for b in parts if picknumbers._numbered(b))
    return Home((top.Document.Name, top.Name, top.ID), ids if whole else {}, loose, names,
                dict((b.ID, a) for b, a in parts.items()), whole)


# ---------------------------------------------------------------- names in what is known of a pick
def part_id(obj):
    """[the file's Uid, name, id] of the object of the part that obj is, or is a copy of."""
    home = of(obj)
    return list(home.parts[obj.ID]) if home is not None else [str(obj.Document.Uid), obj.Name, obj.ID]


def part_of(obj):
    """The object of the part that obj, one of a copy, stands for, or None when that file is not open."""
    home = of(obj)
    uid, name_, ident = home.parts[obj.ID] if home is not None else (None, "", 0)
    for doc in App.listDocuments().values() if home is not None else ():
        found = doc.getObject(name_) if str(doc.Uid) == uid else None
        if found is not None and found.ID == ident:
            return found
    return None


def copy_id(obj):
    """Which copy it is, 0 for the part itself."""
    return obj.ID if of(obj) is not None else 0


def name(obj):
    """Its name in the part."""
    home = of(obj)
    return home.names.get(obj.Name, "?" + obj.Name) if home is not None else obj.Name


def path_out(comp, path):
    """The way from a component to a body or a plane in it ("Body.", "Origin.XY_Plane."), in the names of the part."""
    return _way(comp, path, True)


def path_in(comp, path):
    """The same with the names in what the component shows now."""
    return _way(comp, path, False)


def _way(comp, path, back):
    there, here = "", ""
    for n in (x for x in path.split(".") if x):
        holder = comp.getSubObject(here, 1) if here else comp
        home = of(holder.getLinkedObject(True)) if holder is not None else None
        to = n if home is None else (home.names if back else home.back).get(n, n)
        there += to + "."
        here += (n if back else to) + "."
    return there


def out(rec, target):
    """A record of asmtrail, or the digits of a pattern's copy (persistrefs.copy_digits), with the names of the part for
    those in the copy."""
    home = of(target)
    return rec if home is None or rec is None else _renamed(rec, lambda n: home.names.get(n, "?" + n))


def into(rec, target):
    """The other way. A name the copy has not is no name there: another part's feature can have it."""
    home = of(target)
    return rec if home is None or rec is None else _renamed(rec, lambda n: home.back.get(n, "?" + n))


def _renamed(rec, to):
    if isinstance(rec, dict):
        rec = dict(rec)
        if rec.get("t"):
            rec["t"] = [to(n) for n in rec["t"]]                # the part's patterns
        for k in ("on", "s"):                                   # the pattern with the copy that the pick is on
            if rec.get(k) and rec[k][0]:
                rec[k] = [to(rec[k][0])] + list(rec[k][1:])
        if rec.get("b"):
            n, colon, copy = rec["b"].rpartition(":")
            rec["b"] = to(n) + colon + copy
        if rec.get("v"):
            rec["v"] = [[to(x[0])] + list(x[1:]) if isinstance(x, (tuple, list)) else x for x in rec["v"]]
        if rec.get("a"):
            rec["a"] = _renamed(rec["a"], to)
        return rec
    rec = list(rec)
    if rec[0] == "@draft":
        rec[4] = to(rec[4])
    elif rec[0] == "@hist":
        rec[1], rec[4], rec[5] = to(rec[1]), _setup(rec[4], to), [to(rec[5][0])] + list(rec[5][1:])
    else:
        rec[0], rec[3] = to(rec[0]), _setup(rec[3], to)
        rec[5] = None                                           # a history name, only good in its own document
    return rec


def setup(rows, f):
    """The settings of the pattern f in a copy, with the names of the part."""
    home = of(f)
    return _setup(rows, lambda n: home.names.get(n, "?" + n))


def _setup(rows, to):
    """A pattern's settings (persistrefs._pat_sig): the names in "['Peg001']" too."""
    return [[to(r[0]), r[1], _QUOTED.sub(lambda m: "'%s'" % to(m.group(1)), r[2])
             if r[1] in _LINKS else r[2]] for r in rows]


# ---------------------------------------------------------------- for the file
def store(doc):
    """Before the assembly is saved: a part that is edited while the assembly is closed no longer tells how the copy was
    made."""
    for link in doc.Objects:
        if not (link.isDerivedFrom("App::Link") and is_copy(link)):
            continue
        try:
            top = link.getLinkedObject(False)
            home = of(top) if top is not None and top is not link.LinkCopyOnChangeSource else None
            text = json.dumps({"saved": _saved_at(link.LinkCopyOnChangeSource.Document), "made": [
                [o.Name, o.ID] + home.parts[o.ID] for o in _objects(top) if o.ID in home.parts]},
                              separators=(",", ":")) if home is not None and home.whole else ""
            if PROP not in link.PropertiesList:
                if not text:
                    continue
                link.addProperty("App::PropertyString", PROP, "FreeWorks",
                                 "Which features of the part the copy for this configuration was made from")
                link.setPropertyStatus(PROP, ["Hidden", "Output", "NoRecompute"])
            if getattr(link, PROP) != text:
                setattr(link, PROP, text)
        except Exception as err:
            _fw_log("asmhome store", err)


def _saved_at(doc):
    """When the part's file was saved as it is now, "" while it has changes that are not in the file."""
    try:
        import FreeCADGui as Gui
        if not doc.FileName or Gui.getDocument(doc.Name).Modified:
            return ""
    except Exception as err:
        _fw_log("asmhome modified", err)
    return str(doc.LastModifiedDate)


def outdated(link):
    """In a file just opened: the part has been saved since the copy was made. FreeCAD sees an edit of the part only
    while both are open, and the instance went on showing the part as it had been."""
    part = getattr(link, "LinkCopyOnChangeSource", None)
    if part is None or part.Document is link.Document:
        return False
    text = getattr(link, PROP, "")
    now = str(part.Document.LastModifiedDate)
    if text:
        return json.loads(text).get("saved") != now
    return now > str(link.Document.LastModifiedDate)


def _saved(link, top):
    """The Home the file tells of this very copy, or None."""
    text = getattr(link, PROP, "")
    if not text:
        return None
    rows = dict(((r[0], r[1]), r[2:]) for r in json.loads(text)["made"])
    objs = _objects(top)
    if (top.Name, top.ID) not in rows or \
            any((o.Name, o.ID) not in rows for o in objs if o.isDerivedFrom("Part::Feature")):
        return None
    return _made(top, dict((o, rows[(o.Name, o.ID)]) for o in objs if (o.Name, o.ID) in rows), True)


def forget(doc=None):
    if doc is None:
        _HOMES.clear()
        _NOW.clear()
        return
    _NOW.pop(doc.Name, None)
    for k in [k for k in _HOMES if k[0] == doc.Name]:
        del _HOMES[k]
