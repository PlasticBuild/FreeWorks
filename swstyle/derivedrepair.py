# SPDX-License-Identifier: LGPL-2.1-or-later
"""A part that was derived, inserted or mirrored with an earlier version gets lasting names when it is opened.

Up to 0.5.5 the faces and edges that came in kept the names of the part they came from. Those hold numbers from that part's
table, and in another document they mean something else: after a change of the original a sketch could end up on the
neighbouring boss. insertpart._own_names gives names that last, but a pick made on the old ones has to be brought over,
and that is only certain while the shape is still the one that the picks were made on. So, once, on opening:

- the original gives the same shape as before: the shape gets the new names, and nothing else changes;
- the original has changed in the meantime: the shape as it was gets the names that its elements have in the changed
  original, all picks are read on it, and only then the changed original is read. A pick that is not certain asks.
"""
try:
    from .fwlog import caught as _fw_log
except Exception:
    def _fw_log(where, err=None):
        return

import os

import FreeCAD as App
import Part

KINDS = ("Face", "Edge", "Vertex")
TOL = 1e-6
UNKNOWN = "PartUnknown"     # begins the names of elements that can't be told in the changed original (persistrefs reads it)


def old(obj):
    """obj still has the names of an earlier version, and its original can be read."""
    try:
        have = obj.PropertiesList
        path = (obj.File or "").strip()
        return "Cached" in have and "OwnNames" not in have and not obj.Cached.isNull() and not obj.BreakLink \
            and not getattr(obj, "FwRefLocked", False) and path.lower().endswith(".fcstd") and os.path.isfile(path)
    except Exception as _fw_err:
        _fw_log("derivedrepair.py:old", _fw_err)
        return False


def _elements(shape, kind):
    return {"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}[kind]


def _look(kind, e):
    """What an element looks like, for a comparison: its form, middle and size."""
    if kind == "Vertex":
        return "", e.Point, 0.0
    try:
        form = (e.Surface if kind == "Face" else e.Curve).TypeId
    except Exception:           # an edge without a curve (the tip of a cone)
        form = "?"
    try:
        middle = e.CenterOfMass
    except Exception:
        middle = e.BoundBox.Center
    return form, middle, e.Area if kind == "Face" else e.Length


def _same(a, b):
    return a[0] == b[0] and (a[1] - b[1]).Length < TOL and abs(a[2] - b[2]) < TOL * max(1.0, abs(a[2]))


def _by_size(looks):
    """{(form, size): middles} of them."""
    out = {}
    for form, middle, size in looks:
        out.setdefault((form, round(size * 1e4)), []).append(middle)
    return out


def _moved_on(look, left, new):
    """One just like it is gone on one side of it and one is new on the other: they may all have moved on by one place."""
    def like(sizes):
        n = round(look[2] * 1e4)
        return [m for k in (n - 1, n, n + 1) for m in sizes.get((look[0], k), ())]
    gone = like(left)
    return bool(gone) and any((look[1] - g).dot(m - look[1]) > 0 for m in like(new) for g in gone)


def _only_in_plane(old, new):
    """{face: face} of the flat faces that are the only one in their plane, before and now, and still cover most of each other.
    A new hole in a side of the part gives the side another name, size and middle."""
    def planes(faces):
        out = {}
        for i, f in enumerate(faces):
            if f.Surface.TypeId == "Part::GeomPlane":
                n = f.normalAt(0, 0)
                out.setdefault(tuple(round(x, 4) + 0.0 for x in (n.x, n.y, n.z, n.dot(f.CenterOfMass))), []).append(i)
        return out
    a, b, out = planes(old), planes(new), {}
    for plane, (i, *others) in a.items():
        if not others and len(b.get(plane, ())) == 1:
            j = b[plane][0]
            if old[i].common(new[j]).Area > 0.5 * max(old[i].Area, new[j].Area):
                out[i] = j
    return out


def renamed(cached, plain, named):
    """cached with the names that its elements have in the original as it is now, or None: the original gives the same
    shape. plain and named: what the original gives now, with FreeCAD's names and with lasting ones.

    An element that can't be told for certain gets a name that nothing in the original has, so that a pick on it asks."""
    from . import insertpart
    looks = {k: ([_look(k, e) for e in _elements(cached, k)], [_look(k, e) for e in _elements(plain, k)]) for k in KINDS}
    if all(len(a) == len(b) and all(map(_same, a, b)) for a, b in looks.values()):
        return None
    before, words = ({sub: name for name, sub in shape.ElementMap.items()} for shape in (cached, named))
    now = plain.ElementMap
    out, flat = {}, None
    for kind in KINDS:
        a, b = looks[kind]
        spots = {}
        for j, look in enumerate(b):
            spots.setdefault(tuple(round(x, 4) for x in look[1]), []).append(j)
        place, name = {}, {}            # element of cached -> of plain: at the same place, by FreeCAD's name
        for i, look in enumerate(a):
            near = [j for j in spots.get(tuple(round(x, 4) for x in look[1]), []) if _same(look, b[j])]
            if len(near) == 1:
                place[i] = near[0]
            raw = before.get("%s%d" % (kind, i + 1), "")
            sub = now.get(raw) or now.get(raw.rpartition(";:H")[0], "")     # the property adds its feature's mark at the end
            if sub.startswith(kind) and b[int(sub[len(kind):]) - 1][0] == look[0]:
                name[i] = int(sub[len(kind):]) - 1
        # FreeCAD gives a number again that is no longer used. Then some names say another element than the place does.
        trusted = all(place.get(i, j) == j for i, j in name.items())
        stayed = set(place.values())
        new = _by_size(look for j, look in enumerate(b) if j not in stayed)
        left = _by_size(look for i, look in enumerate(a) if i not in place)
        for i, look in enumerate(a):
            j = name.get(i) if trusted else None
            if j is None and i in place:
                if not _moved_on(look, left, new):
                    j = place[i]
            elif j is None and kind == "Face":
                if flat is None:
                    named_now = set(name.values()) if trusted else ()       # a face that has its owner by name is not free
                    flat = {f: g for f, g in _only_in_plane(cached.Faces, plain.Faces).items() if g not in named_now}
                j = flat.get(i)
            word = words.get("%s%d" % (kind, j + 1)) if j is not None else None
            if word is None or word in out:
                word = "%s%s%s" % (UNKNOWN, kind, str(i).translate(insertpart._LETTERS))
            out[word] = "%s%d" % (kind, i + 1)
    shape = cached.copy()
    shape.Hasher = None
    shape.ElementMap = out
    return shape


def repair(doc, objs):
    """New names for these features of the document. Returns those whose original has changed: they are to be read again."""
    from . import insertpart
    changed = []
    for obj in objs:
        try:
            plain, named = insertpart.both(obj)
            shape = renamed(obj.Cached, plain, named)
            insertpart.own(obj)
            obj.Cached = shape or named
        except Exception as _fw_err:
            _fw_log("derivedrepair.py:repair", _fw_err)
            continue
        insertpart.GIVEN.add((doc.Name, obj.Name))
        obj.touch()
        if shape is not None:
            changed.append(obj.Name)
    try:
        doc.recompute()
        from . import persistrefs
        persistrefs.after_rebuild(doc)      # the picks are read on this shape now, not after the next rebuild
    finally:
        insertpart.GIVEN.clear()
    return changed
