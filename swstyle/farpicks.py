# SPDX-License-Identifier: LGPL-2.1-or-later
"""(0.5.5) Faces and edges a Shape Binder takes from another file, when that file was changed and saved on its own.

FreeCAD saves such a pick with the element's number and its history name, but on opening it goes by the number: a
pattern with one copy less in the other file, and the binder shows another copy's face, without a message (stock
FreeCAD too). Here the file is put right as it is opened, before anything is rebuilt from it:
- a file saved by this version has what the pick was with the binder (persistrefs FwPickMemory, as for a lost pick):
  the pick is followed as if both files had been open;
- another one has the history name in its Document.xml: the element with that name now, or the one in the same place as
  the shape the binder was saved with. An element that is gone is shown as missing (lostbind).
"""

import re

import FreeCAD as App

_kept = {}          # document -> the memory keys taken over from the file: not to be learned from the shapes now
_waiting = {}       # document -> its binders not yet put right: [(binder, Support as in the file, its picks, {memory key:
                    # history name} of those that persistrefs follows, its shape then when that is not the file's)]
_before = {}        # (document, binder) -> what its picks in other files were before Support changed: see before()
_asleep = {}        # the same for binders whose other file was closed while this one is open
_closing = set()    # files that are being closed at this moment
_locked = {}        # (document, binder) -> the shape of a locked reference before a file was opened: see lock()


def _log(site, err):
    App.Console.PrintLog("FreeCAD farpicks %s: %s\n" % (site, err))


def _pr():
    from . import persistrefs
    return persistrefs


def kept(doc):
    return _kept.get(doc.Name, ())


def far(obj):
    """obj is a binder with a pick in another file."""
    from . import lostbind
    try:
        return lostbind.is_binder(obj) and any(t is not None and t.Document != obj.Document for t, _s in obj.Support or [])
    except Exception:
        return False


def _same_file(a, b):
    """a and b name the same file. On Windows a file that was just saved can have \\ in its path, and / once it is opened again;
    a folder can be written short (ABCDEF~1) or in other capitals."""
    import os
    if a == b or not a or not b:
        return a == b
    a, b = (os.path.normcase(os.path.abspath(p)) for p in (a, b))
    if a == b:
        return True
    if os.path.basename(a) != os.path.basename(b) and "~" not in a + b:
        return False
    try:
        return os.path.normcase(os.path.realpath(a)) == os.path.normcase(os.path.realpath(b))
    except OSError:
        return False


def _same_picks(a, b):
    """[(file, feature, sub)], twice."""
    return len(a) == len(b) and all(x[1:] == y[1:] and _same_file(x[0], y[0]) for x, y in zip(a, b))


def _picks(obj):
    """Support in FreeCAD's order: [(target, sub)]."""
    out = []
    for target, subs in obj.Support or []:
        out += [(target, s) for s in ((subs,) if isinstance(subs, str) else tuple(subs or ("",)))]
    return out


def in_file(doc, names):
    """{binder: [(sub, history name or None)]} as the file has them."""
    out = {}
    try:
        import zipfile
        import xml.etree.ElementTree as ET
        if not doc.FileName or not zipfile.is_zipfile(doc.FileName):
            return out
        with zipfile.ZipFile(doc.FileName) as z:
            root = ET.fromstring(z.read("Document.xml"))
        for o in root.find("ObjectData").findall("Object"):
            if o.get("name") not in names:
                continue
            prop = next((p for p in o.iter("Property") if p.get("name") == "Support"), None)
            rows = out[o.get("name")] = []
            for link in prop.iter("XLink") if prop is not None else ():
                subs = link.findall("Sub")
                rows += [(s.get("value") or "", _bare_name(s.get("shadow"))) for s in subs] \
                    or [(link.get("sub") or "", _bare_name(link.get("shadow")))]
    except Exception as err:
        _log("read", err)
        return {}
    return out


def _bare_name(shadow):
    """The history name in "In.;#61:2;:H327,F.Face6": "#61:2;:H327,F"."""
    way, mark, name = (shadow or "").partition(";")
    return name.rpartition(".")[0] or None if mark else None


def _name_now(shape, short):
    m = shape.getElementMappedName(short)
    m = (m[0] if m else "") if isinstance(m, (tuple, list)) else m or ""
    return m.lstrip(";") if ";:" in m else None


def row_name(target, short):
    """The history name that is saved with a pick's row: the row counts only while the file has the pick by this name."""
    try:
        return _name_now(target.Shape, short)
    except Exception:
        return None


def take(doc):
    """What the file says its picks in other files are, into persistrefs' memory, before anything is learned."""
    kept = _kept[doc.Name] = set()
    if not doc.FileName or not _pr()._pt().on():
        return
    objs = [o for o in doc.Objects if far(o)]
    saved = in_file(doc, set(o.Name for o in objs)) if objs else {}
    for obj in objs:
        try:
            _take(doc, obj, saved.get(obj.Name) or [], kept, getattr(obj, _pr().LOST_PICKS, []))
        except Exception as err:
            _log("take %s" % obj.Name, err)


def _take(doc, obj, saved, kept, known, shape=None):
    """known: the rows with what the picks were (persistrefs._rows). shape: the binder's shape then, when it is not the
    one in the file."""
    import json
    from . import lostbind
    pr = _pr()
    now = _picks(obj)
    if lostbind.lost(obj) or len(saved) != len(now) or any(t is None for t, _s in now):
        return                  # shown as missing already; or not the file this came from (a recovered one)
    rows = {}
    for text in known or []:
        row = json.loads(text)
        if "v" in row:
            rows[tuple(row["i"][1:])] = row
    support = []
    for (target, _sub), s in zip(now, saved):
        if not support or support[-1][0] != target:
            support.append((target, []))
        support[-1][1].append(s[0])
    support = [(target, tuple(subs)) for target, subs in support]
    items = lostbind.straight(obj, support)
    if items is support:
        flat = [(end, i, name) for end, names in items for i, name in enumerate(names)]
        picks = [(end, i, name, place) for place, (end, i, name) in enumerate(flat, 1) if name]
    else:
        places = {(ref, i): place for ref, i, place, _t, _w in lostbind._ways[(doc.Name, obj.Name)][0]}
        picks = [(end, i, name, places[(lostbind._ref(obj, end), i)]) for end, names in items for i, name in enumerate(names)]
    todo, rowed = [], {}
    order = [(target, s) for target, subs in support for s in sorted(set(subs))]        # as FreeCAD puts the binder together
    kinds = [s.rpartition(".")[2].rstrip("0123456789") for _t, s in order]
    for end, i, name, place in picks:
        was = saved[place - 1][1]
        mk = (doc.Name, obj.Name, "Support", end.Name, i)
        if end.Document != doc:
            kept.add(mk)        # its number may be another element's now: learned once it is put right
            row = rows.get((end.Name, i))
            # (saved while that file was closed, the pick has no history name: FreeCAD does not keep it then)
            if row and row["s"] == name and was in (row["v"], None) and pr.take_row(mk, row):
                rowed[mk], was = row["v"], ""
        target, sub = now[place - 1][0], saved[place - 1][0]
        k = order.index((target, sub))
        todo.append((end, name, was, target, sub, (kinds[:k].count(kinds[k]), kinds.count(kinds[k])) if "" not in kinds else None))
    _waiting.setdefault(doc.Name, []).append((obj.Name, support, todo, rowed, shape))


class _Place(object):
    """Where the binder's elements were when its file was saved: its shape is in the file (or is given)."""
    def __init__(self, obj, shape=None):
        self.obj, self.was, self.old, self.els = obj, shape, False, {}

    def _saved(self):
        import os, tempfile, zipfile
        import xml.etree.ElementTree as ET
        import Part
        shape = Part.Shape()
        with zipfile.ZipFile(self.obj.Document.FileName) as z:
            root = ET.fromstring(z.read("Document.xml"))
            head = next(o for o in root.find("Objects").findall("Object") if o.get("name") == self.obj.Name)
            self.old = head.get("Touched") == "1"       # its shape is from before its picks were given these names
            o = next(o for o in root.find("ObjectData").findall("Object") if o.get("name") == self.obj.Name)
            name = next(p for p in o.iter("Property") if p.get("name") == "Shape").find("Part").get("file")
            fd, path = tempfile.mkstemp(suffix=os.path.splitext(name)[1])
            try:
                with os.fdopen(fd, "wb") as out:
                    out.write(z.read(name))
                (shape.importBinary if name.endswith(".bin") else shape.importBrep)(path)
            finally:
                os.remove(path)
        return shape

    def at(self, target, sub, kind, nth):
        """The elements of the picked feature that are where the binder had this pick; none when that is not known.
        nth: which of the binder's faces (edges, points) it is, and of how many."""
        import Part
        try:
            if self.was is None:
                self.was = self._saved()
            way = sub[:len(sub) - len(sub.rpartition(".")[2])]
            key = (target.Name, way, kind, nth)
            if key not in self.els:
                els = _elements(Part.getShape(target, way, needSubElement=False), kind)
                was = _own(self.was, kind, self.obj)
                mine = was if nth == (0, 1) else [was[nth[0]]] if nth and len(was) == nth[1] and not self.old else []
                # the binder's shape was made again while opening, from the elements that have the numbers now: it
                # tells whether a feature's elements are in the binder where they are in the feature
                here = _own(self.obj.Shape, kind, self.obj)
                if here and not all(_is_in(e, was) for e in here):
                    known = any(_is_in(e, here) for e in els)
                else:
                    group = self.obj.getParentGeoFeatureGroup()
                    known = group is None or group.getGlobalPlacement().isIdentity(1e-9)
                self.els[key] = ["%s%d" % (kind, n) for n in _there_now(els, mine)] if known else []
            return self.els[key]
        except Exception as err:
            _log("place", err)
            return []


def _elements(shape, kind):
    return {"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}[kind]


def _own(shape, kind, obj):
    """A binder's own faces, edges or points: not the edges of the faces it holds."""
    if kind == "Face" or not any(s.rpartition(".")[2].startswith("Face") for _t, s in _picks(obj)):
        return _elements(shape, kind)
    return [e for x in shape.SubShapes if x.ShapeType != "Face" for e in ([x] if x.ShapeType == kind else _elements(x, kind))] \
        if shape.ShapeType == "Compound" else []


def _is_in(e, others):
    return any(_same_place(e, x) for x in others)


def _there_now(els, was):
    """The numbers of the elements that are where those of was were: equal ones, or the only one there of its kind (made
    larger, say)."""
    out = [n for n, e in enumerate(els, 1) if _is_in(e, was)]
    for x in was:
        if not any(_same_place(els[n - 1], x) for n in out):
            near = [n for n, e in enumerate(els, 1) if _same_place(e, x, False)]
            out += near if len(near) == 1 and near[0] not in out else []
    return out


def _same_place(a, b, size=True):
    if a.ShapeType == "Vertex":
        return (a.Point - b.Point).Length < 1e-5
    if size and abs(a.Mass - b.Mass) > 1e-6 * max(1.0, a.Mass) or (a.CenterOfMass - b.CenterOfMass).Length > 1e-5:
        return False
    try:
        return type(a.Surface) is type(b.Surface) if a.ShapeType == "Face" else type(a.Curve) is type(b.Curve)
    except TypeError:           # (a curve FreeCAD has no Python type for)
        return size


def _find(picks, place):
    """The names now of a binder's picks [(feature, name, history name, picked object, way and name, which of the
    binder's elements)] that were saved by another version: "?name" for one that is gone, or can't be told from the other copies of its pattern."""
    from . import lostrefs
    pr = _pr()
    out, cache, taken = [None] * len(picks), {}, set()
    left = []
    for n, (end, name, was, target, sub, nth) in enumerate(picks):
        shape, kind = end.Shape, name.rstrip("0123456789")
        if was is None:                     # no history: its number is all that is known
            out[n] = name if _there(shape, name) else "?" + name
            continue
        same = shape.getElementName(";" + was)
        same = (same[0] if same else "") if isinstance(same, (tuple, list)) else same or ""
        same = same if same.startswith(kind) and _name_now(shape, same) == was else ""
        # with a second direction or several features in a pattern, a change of its count gives the names to other copies
        numb = _numbered(end, was)
        stay = not numb and all(pr._numbers_stay(f) for f in pr._pat_feats(end, cache))
        if same and (stay or same in place.at(target, sub, kind, nth) or not numb and pr._copy_no(end, shape, same, cache) == ""):
            out[n] = same
            taken.add((end, same))
        else:
            left.append((n, stay))
    for n, stay in left:
        end, name, was, target, sub, nth = picks[n]
        shape, kind = end.Shape, name.rstrip("0123456789")
        there = [x for x in place.at(target, sub, kind, nth) if (end, x) not in taken]
        if there:
            out[n] = there[0]               # the same place
            taken.add((end, there[0]))
            continue
        born = lostrefs.birth(was) if stay else None
        like = [x for x in ("%s%d" % (kind, k) for k in range(1, shape.countElement(kind) + 1))
                if born is not None and lostrefs.birth(_name_now(shape, x)) == born]
        out[n] = like[0] if len(like) == 1 else "?" + name
    return out


_PRIMITIVE = re.compile(r"PartDesign::(Additive|Subtractive)(Box|Cylinder|Sphere|Cone|Ellipsoid|Torus|Prism|Wedge)$")


def _numbered(end, was):
    """was goes back to an element that FreeCAD lost the history of in a feature that has one for the others
    ("Face12;:H6e8,F"): its number there, which another element has after any change before it. The faces of an imported
    solid or of a primitive have no history at all: their numbers stay."""
    shape = end.Shape
    text = _pr()._pt().expand(shape.Hasher, was) if shape.Hasher is not None else was
    for m in _pr()._pn()._PLAIN.finditer(text):
        f = end.Document.getObject(int(m.group(3), 16)) if m.group(3) else None
        if f is None or getattr(getattr(f, "Shape", None), "ElementMapSize", 0) and not _PRIMITIVE.match(f.TypeId):
            return True
    return False


def _there(shape, name):
    kind = name.rstrip("0123456789")
    return 0 < int(name[len(kind):] or 0) <= shape.countElement(kind)


def settle(doc, rebuilding=False):
    """Put the picks right that FreeCAD took by their number. rebuilding: a rebuild of doc is about to start."""
    from . import arcfillet, lostbind
    pr = _pr()
    if doc.Name in pr._busy:
        return
    todo = _waiting.pop(doc.Name, None)
    if not todo:
        _still_locked()
        return
    pr._busy.add(doc.Name)
    try:
        moved = []
        for name, support, picks, _rowed, shape in todo:
            obj = doc.getObject(name)
            if obj is not None and _picks(obj) and _put(obj, support, picks, shape):
                moved.append(obj)
        names = set(t[0] for t in todo)
        for key in [k for k in pr._seen if k[0] == doc.Name and k[1] in names]:
            del pr._seen[key]
        moved += [o for o in pr.check(doc, names) if o not in moved]
        for name, _support, _picks_, rowed, _shape in todo:
            obj = doc.getObject(name)
            if obj is not None and _only_numbers(obj, rowed) and obj not in moved:
                moved.append(obj)
        for obj in moved:
            if lostbind.lost(obj):
                App.Console.PrintWarning("FreeCAD: %s: %s\n" % (obj.Label, lostbind.text(obj)))
            if not rebuilding:
                arcfillet.recompute(obj)         # shown right; what is made from it is rebuilt with the next rebuild
            obj.touch()
        _kept.pop(doc.Name, None)
        pr.learn(doc)
    except Exception as err:
        _log("settle", err)
    finally:
        _kept.pop(doc.Name, None)
        _still_locked()
        pr._busy.discard(doc.Name)


def _put(obj, support, picks, shape=None):
    """Support with the names from the file, or what they are called now. True when that changed it."""
    from . import lostbind
    pr, items, given = _pr(), [], []
    told = [p for p in picks if p[2] != "" and p[0].Document != obj.Document]
    found = dict(zip([id(p) for p in told], _find(told, _Place(obj, shape)))) if told else {}
    for pick in picks:
        end, name, was, target, sub, _nth = pick
        # (one with its row: persistrefs.check follows it from the name it had)
        new = found.get(id(pick)) or (name if end.Document == obj.Document or _there(end.Shape, name) else "?" + name)
        if not items or items[-1][0] != end:        # (as links gives them)
            items.append((end, []))
        items[-1][1].append(new)
        given.append((target.Label, sub))
    now = [n for _t, subs in lostbind.straight(obj, obj.Support) for n in subs if n and not n.endswith(".")]
    if now == [n for _t, names in items for n in names]:
        return False
    lostbind.straight(obj, support)
    key = lostbind._key(obj)
    lostbind._memo[key] = [(lostbind._ref(obj, t), t.Label, s, (None,) * len(s)) for t, s in support]
    lostbind._told.add((key, tuple("%s %s" % g for g in given)))        # told once it is sure (settle)
    pr._write(obj, "Support", items)
    return True


def _only_numbers(obj, rowed):
    """A pick that persistrefs could neither follow nor find keeps the name FreeCAD gave it. Here that is only the number it
    had: it counts as gone, unless its history name is still the one saved. True when Support was changed."""
    from . import lostbind
    pr = _pr()
    if not any(mk in pr._doubt for mk in rowed) or lostbind.lost(obj):
        return False
    items, lost = [], False
    for end, names in lostbind.straight(obj, obj.Support):
        row = []
        for i, name in enumerate(names):
            mk = (obj.Document.Name, obj.Name, "Support", end.Name, i)
            gone = mk in rowed and mk in pr._doubt and "?" not in name and row_name(end, name) != rowed[mk]
            row.append("?" + name if gone else name)
            lost |= gone
        items.append((end, row))
    if lost:
        pr._write(obj, "Support", items)
    return lost


def follow(doc):
    """doc was rebuilt: binders in other open files that hold its faces or edges are followed now, step by step. After
    two changes the names alone can tell no more which copy was meant."""
    pr = _pr()
    for other in list(App.listDocuments().values()):
        try:
            if other.Name in (doc.Name,) + tuple(pr._busy) or other.Name not in pr._learned or other.Name in _waiting \
                    or other.Restoring or other.Recomputing or other.Transacting:
                continue
            names = set(o.Name for o in other.Objects if far(o) and any(t is not None and t.Document == doc for t, _s in o.Support))
            if not names:
                continue
            pr._busy.add(other.Name)
            try:
                for obj in pr.check(other, names):
                    obj.touch()
            finally:
                pr._busy.discard(other.Name)
        except Exception as err:
            _log("follow", err)


def opened(doc):
    """Put the picks right as soon as the file is open (or when its first rebuild starts, if that is sooner)."""
    if doc.Name in _waiting and App.GuiUp:
        _later(doc.Name)


def _later(name):
    from PySide import QtCore

    def run():
        if name not in _waiting:
            return
        doc = App.listDocuments().get(name)
        if doc is None:
            forget(name)
        elif App.isRestoring() or doc.Restoring or doc.Recomputing or doc.Transacting:
            _later(name)
        else:
            settle(doc)
    QtCore.QTimer.singleShot(0 if not App.isRestoring() else 50, run)


def before(obj):
    """Support of a binder is about to change. When another file is closed, FreeCAD empties its picks there, and gives them
    back by their numbers as that file is opened again: closed without saving, say, or changed by someone else since."""
    if not far(obj) or obj.Document.Name in _pr()._busy or not _pr()._pt().on() or \
            any(t is not None and (t.Document.Recomputing or t.Document.Transacting) for t, _s in obj.Support):
        return
    from . import lostbind
    key = (obj.Document.Name, obj.Name)
    keep = _asleep if any(t is not None and _same_file(t.Document.FileName, p) for t, _s in obj.Support for p in _closing) \
        else _before
    if key in keep:
        return                  # (told twice for one change)
    picks = [(t.Document.FileName, t.Name, s) for t, s in _picks(obj)]
    marks = lostbind.lost(obj)
    if marks:                   # a pick is gone already: that is still so afterwards
        keep[key] = (picks, None, [], (marks, [(d, d[key]) for d in (lostbind._memo, lostbind._held, lostbind._back) if key in d]))
    else:
        ends = [lostbind._end(t, s) for t, s in _picks(obj)]
        keep[key] = (picks, [row_name(end, n) if end is not None and n else None for end, n in ends], _pr()._rows(obj, {}),
                     obj.Shape.copy())
    if keep is _before and len(_before) == 1:
        _soon(_before.clear)            # the file is closed in the same moment, or not at all


def _soon(what, ms=0):
    if App.GuiUp:
        from PySide import QtCore
        QtCore.QTimer.singleShot(ms, what)


def closed(doc):
    """doc is being closed. (FreeCAD empties the picks before or after it says so.)"""
    path = doc.FileName
    if path:
        _closing.add(path)
        _soon(_closing.clear)
    for key, was in list(_before.items()):
        if path and key[0] != doc.Name and any(_same_file(p, path) for p, _t, _s in was[0]):
            _asleep[key] = was
    _before.clear()
    forget(doc.Name)
    _soon(_marks)


def _marks():
    """FreeCAD emptied the picks of these binders just now, which looks like a new choice: those that were marked still are."""
    from . import lostbind
    for (name, binder), was in _asleep.items():
        doc = App.listDocuments().get(name)
        obj = doc.getObject(binder) if doc is not None and was[1] is None else None
        if obj is not None and not getattr(obj, lostbind.PROP, None):
            lostbind._set(obj, was[3][0])


def asleep(obj):
    """What the picks of obj were in a file that is closed now, to be saved with obj."""
    was = _asleep.get((obj.Document.Name, obj.Name))
    if was:
        _marks()
    return list(was[2]) if was else []


def wake(doc):
    """doc is open: the binders of other files that had faces or edges of it when it was closed."""
    for path in [p for p in _closing if _same_file(p, doc.FileName)]:
        _closing.discard(path)
    for key, (picks, names, rows, shape) in list(_asleep.items()):
        if not any(_same_file(p, doc.FileName) for p, _t, _s in picks):
            continue
        try:
            other = App.listDocuments().get(key[0])
            obj = other.getObject(key[1]) if other is not None else None
            now = [(t.Document.FileName, t.Name, s) for t, s in _picks(obj) if t is not None] if obj is not None else []
            same = _same_picks(now, picks)
            if not same and len(now) < len(picks) and obj is not None:
                continue        # one more file is not open yet
            del _asleep[key]
            if same and names is None:
                from . import lostbind
                for memory, was in shape[1]:
                    memory[key] = was
                lostbind._set(obj, shape[0])
            elif same and other.Name in _pr()._learned:
                _take(other, obj, [(s, n) for (_p, _t, s), n in zip(picks, names)], _kept.setdefault(other.Name, set()), rows, shape)
                opened(other)
        except Exception as err:
            _log("wake %s" % (key,), err)


def lock(obj):
    """The shape of a locked binder (List External References, Lock All) is about to change while a file is opened:
    FreeCAD makes it again there when its element has another name or number by now, although it is locked."""
    key = (obj.Document.Name, obj.Name)
    if key not in _locked and obj.Support and not obj.Shape.isNull():       # (no Support yet: the file is still being read)
        _locked[key] = obj.Shape
        if len(_locked) == 1:
            _soon(_still_locked)


def give_back(obj, shape):
    """A locked binder's shape, as if it had never changed."""
    if obj.Shape.isSame(shape):
        return
    touched, gui = "Touched" in obj.State, None
    if App.GuiUp:
        import FreeCADGui as Gui
        gui = Gui.getDocument(obj.Document.Name)
        changed = gui.Modified
    obj.Shape = shape
    if not touched:
        obj.purgeTouched()
    if gui is not None:
        gui.Modified = changed


def _still_locked():
    """Give the locked binders the shape back that they had. Those whose picks are not put right yet come after that."""
    for key, shape in list(_locked.items()):
        doc = App.listDocuments().get(key[0])
        obj = doc.getObject(key[1]) if doc is not None else None
        try:
            if obj is not None and (doc.Restoring or key[0] in _waiting):
                continue
            if obj is not None and obj.BindMode == "Frozen":
                give_back(obj, shape)
        except Exception as err:
            _log("locked %s" % (key,), err)
        if not App.isRestoring() or obj is None:
            del _locked[key]
    if _locked:
        _soon(_still_locked, 50)


def forget(name):
    for key in [k for k in _asleep if k[0] == name]:
        del _asleep[key]
    for key in [k for k in _locked if k[0] == name]:
        del _locked[key]
    _kept.pop(name, None)
    _waiting.pop(name, None)
