# SPDX-License-Identifier: LGPL-2.1-or-later
"""Something fails beside the shapes: a mate that lost its face, a sketch no feature uses. The parts stay up to date.

FreeCAD leaves out of a rebuild all that uses an object that failed.
- An assembly with such a mate is never rebuilt again. The 3D view follows its parts all the same, but the shape FreeCAD keeps
  of the whole assembly stays the one from before, and Mass Properties, the slicers and whatever else reads it got the old
  parts. The same goes for a link or a folder with something failed in it. After each rebuild those kept shapes are thrown
  away (forget); FreeCAD works them out again when they are asked for.
- A body with such a sketch kept its old shape while its features changed. It takes the shape of its last feature (settle).
- The drawing views of either one kept their old lines. They are drawn again (redraw).
SolidWorks does the same: the error is marked in the tree, the rest is rebuilt."""
import FreeCAD as App

KEPT = "_Part_ShapeCache"
_FW_SEEN = set()
_OBSERVER = []
_BUSY = set()
_TAKEN = {}         # (document, body) -> the shape of its last feature that settle() gave it


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


def _failed(doc):
    return [o for o in doc.Objects if not o.isValid()]


def files(doc):
    """doc and the files it uses, each after the ones it uses. FreeCAD gives no order when two of them use each other
    (two parts made in an assembly on each other's faces): it raises, and what uses fewer files comes first then."""
    try:
        return list(doc.getDependentDocuments())
    except RuntimeError:
        return sorted(doc.getDependentDocuments(False), key=lambda d: (len(d.getDependentDocuments(False)), d is doc))


def _broken(doc):
    """doc and the files it shows, those with a failed object in them only."""
    return [d for d in {x.Name: x for x in files(doc) + [doc]}.values() if _failed(d)]


def forget(docs):
    """The kept shapes of what uses a failed object of docs thrown away. Returns their objects."""
    users = {}
    for d in docs:
        for o in _failed(d):
            users.update(((u.Document.Name, u.Name), u) for u in o.InListRecursive)
    out = [u for u in users.values() if KEPT in u.PropertiesList and "Shape" not in u.PropertiesList]
    for u in out:
        setattr(u, KEPT, None)
    return out


def _held(doc):
    """The objects of doc that use a failed one of doc, sources first."""
    users, todo = {}, _failed(doc)
    while todo:
        for u in todo.pop().InList:
            if u.Document is doc and u.Name not in users:
                users[u.Name] = u
                todo.append(u)
    out, seen = [], set()
    for first in users.values():        # (TopologicalSortedObjects leaves some out when another file uses doc)
        todo = [(first, False)]
        while todo:
            o, sources_done = todo.pop()
            if sources_done:
                out.append(o)
            elif o.Name not in seen:
                seen.add(o.Name)
                todo.append((o, True))
                todo += [(x, False) for x in o.OutList if x.Document is doc and x.Name in users]
    return out


def _mark(obj):
    """What FreeCAD does with the users of an object it has rebuilt: those in other files wait for their next rebuild."""
    for u in obj.InList:
        if u.Document is not obj.Document:
            u.touch()


def settle(doc):
    """What only seems to need a failed object of doc rebuilt: a body whose last feature is sound, then what uses the body.
    Returns the bodies that changed."""
    if doc.Name in _BUSY:
        return []
    held = _held(doc)
    if not any(o.TypeId == "PartDesign::Body" for o in held):
        return []
    _BUSY.add(doc.Name)
    out, new, bad = [], set(), {o.Name for o in _failed(doc)}
    try:
        for o in held:
            needs = {x.Name for x in o.OutList if x.Document is doc}
            if o.Name in bad:
                continue
            if o.TypeId == "PartDesign::Body":
                last = o.Tip or o.BaseFeature
                if last is None or last.Name in bad or "Touched" in last.State:
                    bad.add(o.Name)
                    continue
                key, shape = (doc.Name, o.Name), last.Shape
                if "Touched" not in o.State and key in _TAKEN and shape.isSame(_TAKEN[key]):
                    continue
                o.recompute()
                o.purgeTouched()
                _TAKEN[key] = shape
                out.append(o)
                new.add(o.Name)
            elif "Shape" not in o.PropertiesList and not o.TypeId.startswith("TechDraw::"):
                new.update([o.Name] if needs & new else [])     # an assembly, a folder, a link: no shape of its own
            elif needs & bad:
                bad.add(o.Name)
            elif needs & new:
                o.recompute()
                o.purgeTouched()
                (new if o.isValid() else bad).add(o.Name)
            if o.Name in new:
                _mark(o)
    finally:
        _BUSY.discard(doc.Name)
    return out


def _undrawn(doc):
    """What a drawing shows (views, dimensions, tables) and still waits, held up by something that failed: sources first."""
    out = {}
    for o in doc.Objects:
        if o.TypeId.startswith("TechDraw::") and "Touched" in o.State and o.isValid():
            uses = o.OutListRecursive
            if any(not x.isValid() for x in uses):
                out[o.Name] = (len(uses), o)        # (an object uses all that the ones it uses do, and them)
    return [o for _n, o in sorted(out.values(), key=lambda pair: pair[0])]


_OWN = {}           # drawing -> its excluded views that were to be drawn again before its rebuild began


def _excluded(view):
    """True for a view that keeps its lines when its model changes (Exclude from automatic update)."""
    if not getattr(view, "SWExcludeUpdate", False) or view.Name in _OWN.get(view.Document.Name, ()):
        return False
    from . import drawmaint
    can_exclude = getattr(drawmaint, "can_exclude", None)       # comes with drawing-options2
    return can_exclude is not None and can_exclude(view) and bool(view.getVisibleEdges())


def redraw(doc):
    """These drawn again, each once: FreeCAD marks them again only when something in the model was rebuilt."""
    out = _undrawn(doc)
    for o in out:
        try:
            if not _excluded(o):
                o.recompute()
            o.purgeTouched()
        except Exception as error:
            _fw_log("keptshapes.py:redraw", error)
    return out


def follow(doc):
    """All of it, for doc and the files it shows, right after a rebuild: who asked for it reads the shapes next."""
    broken = _broken(doc)
    if broken and doc.Name not in _BUSY:
        for d in broken:
            settle(d)
        forget(broken)
        redraw(doc)


class _AfterRebuild:
    def slotBeforeRecomputeDocument(self, doc):
        own = {o.Name for o in doc.findObjects("TechDraw::DrawViewPart")
               if getattr(o, "SWExcludeUpdate", False) and "Touched" in o.State}
        _OWN.pop(doc.Name, None)
        if own:
            _OWN[doc.Name] = own

    def slotRecomputedDocument(self, doc):
        try:
            follow(doc)
        except Exception as error:
            _fw_log("keptshapes.py:rebuilt", error)

    slotUndoDocument = slotRecomputedDocument
    slotRedoDocument = slotRecomputedDocument

    def slotDeletedDocument(self, doc):
        for key in [k for k in _TAKEN if k[0] == doc.Name]:
            del _TAKEN[key]
        _OWN.pop(doc.Name, None)


def install():
    if not _OBSERVER:
        _OBSERVER.append(_AfterRebuild())
        App.addDocumentObserver(_OBSERVER[0])
