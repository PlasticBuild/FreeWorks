# SPDX-License-Identifier: LGPL-2.1-or-later
"""The frame under a weldment changed: its members and trims are made again.

A weldment is built when one of its pages closes: how far a member is lengthened at a mitre or a trim, where a
structure system's member runs and where a connection element stands are worked out then. After the frame's sketch
was edited FreeCAD rebuilt only what the members are linked to, so those stayed as they were: a mitre came out
short, a member of a structure system did not move at all, until some weldment page was closed with OK.

Each feature keeps what it was built on (BuiltOn). When a rebuild of the document finds that changed, the weldment is
built again inside that same rebuild, so it is in the same Undo step as the edit.
"""
import json
import math
import re

import FreeCAD as App

BUILT, LOST = "BuiltOn", "LostMembers"
# features that follow their members by themselves
FOLLOW = ("Gusset", "WeldBead", "EndCap", "WeldmentChamfer", "WeldmentCut")
TOL = 1e-6


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


# ---------------------------------------------------------------- recompute inside a recompute
def _in_order(doc):
    """doc's objects, each after those it links to. FreeCAD's TopologicalSortedObjects leaves out the objects of a loop:
    a cut or chamfered member and its feature link to each other. Here the feature comes first."""
    done, out = set(), []

    def before(o):
        made = getattr(o, "Created", None) or []
        return [x for x in o.OutList if x.Document is doc and not (x in made and o in x.OutList)]
    for start in doc.Objects:
        stack = [(start, False)]
        while stack:
            o, ready = stack.pop()
            if ready:
                out.append(o)
            elif o.Name not in done:
                done.add(o.Name)
                stack.append((o, True))
                stack.extend((x, False) for x in before(o) if x.Name not in done)
    return out


def recompute(doc, objs=None):
    """doc.recompute(objs), also while doc is being rebuilt: FreeCAD refuses that call then."""
    if not doc.Recomputing:
        return doc.recompute(objs) if objs is not None else doc.recompute()
    wanted = None
    if objs is not None:
        wanted = {o.Name for x in objs for o in [x] + list(x.OutListRecursive)}
    for o in _in_order(doc):
        if wanted is not None and o.Name not in wanted or not ("Touched" in o.State or o.MustExecute):
            continue
        o.recompute()
        o.purgeTouched()
        for i in o.InList:
            if i.Document is doc and o not in (getattr(i, "Created", None) or []):
                i.touch()
    return 0


def settle(doc, done=None):
    """FreeCAD rebuilds a cut and the bodies that it cuts in any order, because they link to each other, and leaves them
    touched: it did it again at each command, with all that stands on them, and a file opened as changed. Here what is left
    is rebuilt in the right order. done: the names of what FreeCAD has just rebuilt (without: everything)."""
    from . import weattach, weplace
    left = {o.Name for o in doc.Objects if "Touched" in o.State and (done is None or o.Name in done)}
    if not any(o.Name in left for o in weplace._ours(doc)):
        return
    again = set()
    for o in _in_order(doc):
        if o.Name not in left or "Invalid" in o.State and o.Name not in again:
            continue
        was = getattr(o, "Shape", None)
        o.recompute()
        if "Invalid" in o.State:
            continue
        o.purgeTouched()
        if was is not None and not was.isNull() and not o.Shape.isNull() and weattach._same(was, o.Shape):
            continue
        for i in o.InList:
            if i.Document is not doc or o in (getattr(i, "Created", None) or []):
                continue
            if done is None or i.Name in done:
                left.add(i.Name)
                again.add(i.Name)
            else:
                i.touch()


# ---------------------------------------------------------------- which member is which
def _path_key(base):
    """What a profile stands on, as text: its line in the sketch by name, or a structure system's path by its ends."""
    if base.Target is None:
        return "?" + base.Name          # its sketch was deleted
    target, subs = base.Target
    if "PathFrame" in target.PropertiesList:
        return " ".join("%.5f" % (x + 0.0) for p in _segment(target.getSubObject(subs[0])) for x in p)
    return "%s.%s" % (target.Name, subs[0])


def members_on(sm):
    """For each body of a member feature, the lines it is made on. FreeCAD keeps the names of a sketch's lines up to
    date in the profiles, so a body is known by its line also after another line of the sketch was deleted."""
    from . import wepick
    return [[_path_key(b) for b in wepick._bases(body)] for body in sm.Bodies]


def renumber(sm, before):
    """sm was built again; before: members_on(sm) until then. The later features name a member by its number
    (StructuralMember:2). A line taken out of the frame, or added to an earlier group, gives the members after it
    another number: the features go with their members."""
    now = members_on(sm)
    lost = json.loads(getattr(sm, LOST, "") or "{}")
    known = {str(k): keys for k, keys in enumerate(before)}
    known.update(lost)
    if now == before and not lost:
        return
    by_line = type(sm.Proxy).__name__ == "StructuralMember"
    if not by_line and len(now) == len(before):
        return              # the same members on moved paths
    where, taken = {}, set()
    for k, keys in known.items():
        found = [(len(set(keys) & set(new)), -i) for i, new in enumerate(now) if i not in taken and set(keys) & set(new)]
        if found:
            where[k] = -max(found)[1]
            taken.add(where[k])
    gone = 9000
    for k, keys in known.items():
        if k in where:
            continue
        if k in lost:
            where[k] = int(k)
            continue
        while str(gone) in known or gone in where.values():
            gone += 1
        where[k] = gone
        lost[str(gone)] = keys
    lost = {k: v for k, v in lost.items() if where.get(k, int(k)) == int(k)}
    text = json.dumps(lost) if lost else ""
    if text != getattr(sm, LOST, ""):
        if LOST not in sm.PropertiesList:
            sm.addProperty("App::PropertyString", LOST, "Base", "Members later features name that are gone (JSON)")
            sm.setEditorMode(LOST, 2)
        setattr(sm, LOST, text)
    if all(int(k) == v for k, v in where.items()):
        return
    _rename_refs(sm, {int(k): v for k, v in where.items()})


def _rename_refs(sm, where):
    from . import weplace
    ref = re.compile(r"\b%s:(\d+)\b" % re.escape(sm.Name))

    def renamed(text):
        if not ref.search(text):
            return text
        return json.dumps(walk(json.loads(text))) if text[:1] in ("[", "{") else key(text)

    def new(text):
        return ref.sub(lambda m: "%s:%d" % (sm.Name, where.get(int(m.group(1)), int(m.group(1)))), text)

    def key(text):          # a corner: kind|its members in order
        kind, _bar, refs = new(text).partition("|")
        return kind + "|" + ",".join(sorted(refs.split(","))) if refs else new(text)

    def walk(value):
        if isinstance(value, dict):
            return {key(k): walk(v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(v) for v in value]
        return key(value) if isinstance(value, str) else value
    for o in weplace._ours(sm.Document):
        for prop in o.PropertiesList:
            kind = o.getTypeIdOfProperty(prop)
            if prop in (BUILT, LOST) or kind not in ("App::PropertyString", "App::PropertyStringList"):
                continue
            was = getattr(o, prop)
            now = renamed(was) if isinstance(was, str) else [renamed(text) for text in was]
            if now != was:
                setattr(o, prop, now)


def follow_lines(doc):
    """The frame's sketch was edited: the member features know its lines by the names they have now, and let go of the
    lines that are gone. A feature whose sketch was deleted remembers that."""
    from . import wemember, westructure
    for sm in wemember.structural_members(doc):
        if _sketch_gone(sm):
            _set_path_gone(sm, True)
        if westructure.is_primary(sm):
            if sm.MemberType == "Path Segment":
                kept = [(o, s) for o, s in westructure._subs(sm.Segments) if "?" not in s]
                if kept and len(kept) < len(westructure._subs(sm.Segments)):
                    sm.Segments = kept
            continue
        if westructure.is_secondary(sm):
            continue
        groups = _named_now(sm)
        for g in groups:
            g["segments"] = [x for x in g["segments"] if "?" not in x[1]]
        if groups != wemember.groups(sm):
            sm.Groups = json.dumps(groups)


def _named_now(sm):
    """The groups of sm, their lines by the names the sketch gives them now (one that is gone has a "?")."""
    from . import wemember
    groups = wemember.groups(sm)
    bases = [m for m in sm.Members if hasattr(m, "Target")]
    if len(bases) == sum(len(g["segments"]) for g in groups):
        for g in groups:
            for x in g["segments"]:
                link = bases.pop(0).Target
                if link is None:
                    x[1] = "?" + x[1]           # its sketch was deleted: another one can have the name by now
                elif link[0].Name == x[0] and link[1]:
                    x[1] = link[1][0]
    return groups


# ---------------------------------------------------------------- a member feature whose sketch is gone
PATH_GONE = "A sketch its members ran along is gone. Edit the feature and select the paths again."


def _picks(sm):
    """How many things are picked for the paths of a structure system's member feature."""
    from . import westructure
    return sum(len(westructure._subs(getattr(sm, p))) for p in sm.PropertiesList
               if sm.getTypeIdOfProperty(p) == "App::PropertyLinkSubListGlobal")


def _count(sm):
    """A structure system's member feature remembers how many things its paths are made on: see _sketch_gone."""
    if not hasattr(sm, "Problem"):
        return
    if "PathPicks" not in sm.PropertiesList:
        sm.addProperty("App::PropertyInteger", "PathPicks", "Base", "How many things the paths are made on")
        sm.setEditorMode("PathPicks", 2)
    if sm.PathPicks != _picks(sm):
        sm.PathPicks = _picks(sm)


def _sketch_gone(sm):
    """True when something the paths of sm were made on was deleted since it was built. (A line taken out of a sketch is an
    edit of the sketch: its member goes, and that is all.)"""
    if type(sm.Proxy).__name__ != "StructuralMember":
        return _picks(sm) < getattr(sm, "PathPicks", 0)
    return any(m.Target is None for m in sm.Members if hasattr(m, "Target"))


def _set_path_gone(sm, gone):
    if "PathGone" not in sm.PropertiesList:
        if not gone:
            return
        sm.addProperty("App::PropertyBool", "PathGone", "Base", "A sketch the members ran along was deleted")
        sm.setEditorMode("PathGone", 2)
    if sm.PathGone != gone:
        sm.PathGone = gone


def path_problem(sm):
    """Why members of sm are missing, or ""."""
    if getattr(sm, "Suppressed", False):
        return ""
    return PATH_GONE if getattr(sm, "PathGone", False) else getattr(sm, "Problem", "")


_EDITED = [None]        # the structure system's member feature whose page is open: (document, name)


def editing(sm):
    _EDITED[0] = (sm.Document.Name, sm.Name) if sm is not None else None


def path_known(sm):
    """OK on the page of sm: its members run along what the page shows, so a sketch that was deleted is dealt with."""
    if getattr(sm, "PathGone", False):
        sm.PathGone = False
        sm.recompute()


def check_path(sm):
    """Fails the rebuild of sm when members of it are missing. A structure system's page that is open says it itself."""
    from . import wemember
    text = path_problem(sm)
    if text and not wemember.refreshing() and (text == PATH_GONE or _EDITED[0] != (sm.Document.Name, sm.Name)):
        raise RuntimeError(text)


# ---------------------------------------------------------------- a feature whose member is gone
PICKS = ("Faces", "Paths", "Caps", "Picks", "Trimmed", "Boundary", "Targets", "CutMembers")
GONE = "A member selected in it is gone. Edit the feature and select another one."


def lost_member(obj):
    """True when a member that was selected in obj is no longer made."""
    from . import wetrim
    if getattr(obj, "Suppressed", False):
        return False
    needs = getattr(obj.Proxy, "needs", None)
    if needs is not None:
        return any(wetrim.current_tip(obj.Document, ref, obj) is None for ref in needs(obj))
    for prop in PICKS:
        if prop in obj.PropertiesList and obj.getTypeIdOfProperty(prop) == "App::PropertyString":
            for ref in re.findall(r'"([A-Za-z]\w*:\d+(?:/[^"]+)?)"', getattr(obj, prop)):
                if wetrim.current_tip(obj.Document, ref, obj) is None:
                    return True
    if "Caps" in obj.PropertiesList:
        from . import weends
        return weends.straightened(obj)
    return False


def check(obj):
    """Fails obj's rebuild when its member is gone (not while the members are being made again)."""
    from . import wemember
    if not wemember.refreshing() and lost_member(obj):
        raise RuntimeError(GONE)


_MARKING = [0]


def marking():
    """True while a feature is rebuilt only to get its error mark, after what stands on it was made."""
    return _MARKING[0] > 0


def mark(obj):
    """Rebuilds obj, which can't be made. FreeCAD forgets why at its next rebuild, unless obj takes part in that: so it
    stays to be rebuilt, as a feature that failed in FreeCAD's own rebuild does. That is no change of the file."""
    import FreeCADGui as Gui
    _MARKING[0] += 1
    try:
        obj.recompute()
    finally:
        _MARKING[0] -= 1
    if obj.isValid():
        return
    gui = Gui.getDocument(obj.Document.Name) if App.GuiUp else None
    was = gui.Modified if gui is not None else None
    obj.touch()
    if gui is not None and gui.Modified != was:
        gui.Modified = was


def flag(doc):
    """The weldment was built: a feature whose member is gone and a cut that cuts nothing get the tree's error mark, one
    that is right again loses the mark."""
    from . import weattach, wechamfer, wecopies, wemember, wetrim, weweld
    for sm in wemember.structural_members(doc):
        if path_problem(sm) or "Invalid" in sm.State:
            mark(sm)
    wecopies.flag(doc)
    for o in wetrim.chain(doc):
        empty = not getattr(o, "Suppressed", False) and (
            type(o.Proxy).__name__ == "WeldmentCut" and not o.Created or getattr(o, "Failed", "") or
            weweld.is_weld_bead(o) and weweld.lost(o) or wechamfer.too_large(o))
        if empty or lost_member(o) or "Invalid" in o.State:
            mark(o)
    weattach.flag(doc)


def _chamfers(doc):
    """A Chamfer gets or loses its mark after each rebuild: a new size makes the chamfered bodies again, not the weldment."""
    from . import wechamfer, wetrim
    for o in wetrim.chain(doc):
        if wechamfer.is_chamfer(o) and wechamfer.too_large(o) != ("Invalid" in o.State):
            mark(o)


# ---------------------------------------------------------------- what a feature is built on
def _numbers(vectors):
    return [round(x, 7) + 0.0 for v in vectors for x in v]


def _segment(edge):
    """The ends of a path's edge, and the middle of an arc."""
    points = [edge.Vertexes[0].Point, edge.Vertexes[-1].Point]
    if edge.Curve.TypeId != "Part::GeomLine":
        points.append(edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2))
    return points


def _paths(sm):
    """The points each path of a member feature goes through, in the document's coordinates."""
    from . import wemember, weplace, westructure
    if westructure.is_secondary(sm):
        return [list(line) for line in westructure.secondary_paths(sm)]
    if westructure.is_primary(sm):
        return [list(line) for line in westructure.paths(sm)] + [_segment(e) for e in westructure.arc_edges(sm)]
    out = []
    for group in _named_now(sm):
        for name, edge in group["segments"]:
            sketch = sm.Document.getObject(name)
            try:
                out.append(_segment(weplace.shape_of(sketch, edge)))
            except Exception:
                out.append([])          # the line is gone from the sketch
    return out


def _state(obj, still):
    """What obj is built on (JSON). still takes the document's coordinates to those that move with the weldment."""
    from . import wemember, weconnection, wetrim, wetrimkeep
    if wemember.is_structural_member(obj):
        return [_numbers(still.multVec(p) for p in path) for path in _paths(obj)]
    out = []
    kind = type(obj.Proxy).__name__
    if hasattr(obj.Proxy, "outside"):
        return [_numbers(p) for p in obj.Proxy.outside(obj)]
    if kind == "TrimExtend":
        for b in json.loads(obj.Boundary or "[]"):
            if b.get("kind") == "face" and not b.get("ref"):
                plane = wetrim.source_plane(*wetrimkeep.face_source(obj.Document, b, None))
                if plane is not None:
                    n = still.Rotation.multVec(plane[1])
                    out.append(_numbers([n]) + [round(still.multVec(plane[0]).dot(n), 7) + 0.0])
    elif kind == "ConnectionElement":
        for t in json.loads(obj.Targets or "[]"):
            if t and t.get("kind") == "face":
                g = weconnection.resolve(obj.Document, t)
                if g:
                    out.append(_numbers([still.multVec(App.Vector(*g["point"])),
                                         still.Rotation.multVec(App.Vector(*(g.get("normal") or g.get("dir"))))]))
    return out


def _state_now(obj, still):
    try:
        return _state(obj, still)
    except Exception:
        return None             # what it was built on is gone


def _features(doc):
    from . import wemember, wetrim
    return wemember.structural_members(doc) + list(wetrim.chain(doc))


def _still(doc):
    """From the document's coordinates to those of the part the first member was made on: a part that is moved with its
    weldment is no change of the frame."""
    from . import wemember, weplace, westructure
    sm = wemember.structural_members(doc)[0]
    if hasattr(sm, "Problem"):
        frame = westructure._frame(sm)
    else:
        frame = next((doc.getObject(s) for g in wemember.groups(sm) for s, _e in g["segments"]), None)
    return weplace.place_of(frame).inverse()


def built(doc):
    """The weldment of doc was built: its features remember on what."""
    from . import wesuppress
    try:
        features = _features(doc)
        if not features:
            return
        wesuppress.ready(doc)
        still = _still(doc)
        for o in features:
            if BUILT not in o.PropertiesList:
                o.addProperty("App::PropertyString", BUILT, "Base", "What this was built on (JSON)")
                o.setEditorMode(BUILT, 2)
            _count(o)
            text = json.dumps(_state_now(o, still))
            if getattr(o, BUILT) != text:
                setattr(o, BUILT, text)
                o.purgeTouched()
    except Exception as _fw_err:
        _fw_log("werebuild.py:built", _fw_err)


def restored(doc):
    """The file of a weldment was opened: what has the error mark keeps its reason (see mark), and a weldment made before
    this remembers what it was built on. That is no change of the file."""
    from . import weattach, wecopies, wesuppress
    import FreeCADGui as Gui
    weattach.opened(doc)
    gui = Gui.getDocument(doc.Name)
    was = gui.Modified
    for o in _features(doc) + [c for c, _link in wecopies.copies(doc)]:
        if "Invalid" in o.State:
            o.touch()
    if not any(BUILT in o.PropertiesList for o in _features(doc)):
        built(doc)
    for o in _features(doc):
        if hasattr(o, "Problem") and "PathPicks" not in o.PropertiesList and "Invalid" not in o.State:
            _count(o)                   # from 0.5.5: else its first deleted sketch goes unnoticed
            o.purgeTouched()
    wesuppress.ready(doc)
    gui.Modified = was


def _same(a, b):
    if a is None or b is None:
        return a is b
    return len(a) == len(b) and all(len(x) == len(y) and all(abs(p - q) < TOL for p, q in zip(x, y))
                                    for x, y in zip(a, b))


def _corners(paths):
    """Which straight paths touch, at which ends and at what angle: a member's mitre depends on nothing else."""
    out = []
    ends = [(App.Vector(*p[:3]), App.Vector(*p[3:6])) if len(p) == 6 else None for p in paths]
    for i, a in enumerate(ends):
        for j in range(i + 1, len(ends)):
            b = ends[j]
            for m in (0, 1) if a and b else ():
                for n in (0, 1):
                    if (a[m] - b[n]).Length < TOL:
                        angle = (a[1 - m] - a[m]).getAngle(b[1 - n] - b[n])
                        out.append([i, j, m, n, math.degrees(angle)])
    return out + [[len(p)] for p in paths]


def changed(doc):
    """True when the weldment of doc must be built again, None when FreeCAD's own rebuild has done it (but see others)."""
    from . import wemember, wesuppress
    features = _features(doc)
    if not any(wemember.is_structural_member(o) for o in features):
        return False
    if wesuppress.due(doc):
        return True
    still = _still(doc)
    moved = []
    for o in features:
        text = getattr(o, BUILT, "")
        if not text:
            continue
        old, new = json.loads(text), _state_now(o, still)
        if not _same(old, new):
            moved.append((o, old, new))
    if not moved:
        return False
    if any(type(o.Proxy).__name__ not in FOLLOW for o in features if not wemember.is_structural_member(o)):
        return True
    return any(type(o.Proxy).__name__ != "StructuralMember" or not _same(_corners(old), _corners(new)) or
               any(m.Name.startswith(("MemberEnd", "MemberFill")) for m in o.Members) for o, old, new in moved) or None


def others(doc):
    """True when a cut reaches other bodies now."""
    from . import wecut
    return any(wecut.others(o) for o in _features(doc) if type(o.Proxy).__name__ == "WeldmentCut")


def _later(doc):
    """Builds the weldment again once FreeCAD's own rebuild is over."""
    from PySide import QtCore
    from . import wemember
    name = doc.Name

    def again():
        d = App.listDocuments().get(name)
        if d is not None:
            wemember.refresh(d)
    QtCore.QTimer.singleShot(0, again)


def solids(doc):
    """The weldment was built: the solid features that end at its bodies, or take them in, follow. The pages of the
    weldment build it without after_recompute()."""
    from . import weldnext, wemix
    try:
        weldnext.follow(doc)
        wemix.follow(doc)
    except Exception as _fw_err:
        _fw_log("werebuild.py:solids", _fw_err)


def after_recompute(doc, done=None):
    """doc was rebuilt (weplace's observer), or the objects named in done: the weldment is built again when its frame
    changed, or a cut of the part's solid body was made or deleted."""
    from . import weattach, webodycut, wecut, wecutlist, wemember, weplace, wesuppress
    if wemember.refreshing() or doc.Transacting or doc.Restoring:
        return
    try:
        wesuppress.ready(doc)
        cuts, gone = webodycut.missing(doc)
        again = changed(doc) if not cuts and not gone else True
        if not again:
            settle(doc, done)
            again = again is None and others(doc) or wecut.drawn_anew(doc) or weattach.behind(doc)
        if not again and (done is None or any(o.Name in done and hasattr(o, "Shape") for o in weplace._ours(doc))):
            wecutlist.follow(doc)       # (FreeCAD rebuilt members by itself: only their lengths are new)
        if not again:
            weattach.notice(doc)
            if doc.HasPendingTransaction and weattach.hold(doc, old=False):
                recompute(doc)
            solids(doc)
            _chamfers(doc)
            return
    except Exception as _fw_err:
        _fw_log("werebuild.py:changed", _fw_err)
        return
    own = not doc.HasPendingTransaction
    if own:
        doc.openTransaction("Rebuild")
    try:
        webodycut.follow(doc, cuts, gone)
        follow_lines(doc)
        wemember.refresh(doc)
        weattach.notice(doc)
        solids(doc)
    except Exception as _fw_err:
        _fw_log("werebuild.py:refresh", _fw_err)
        _later(doc)
    if own:
        doc.commitTransaction()
