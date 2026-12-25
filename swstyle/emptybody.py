"""A body whose features are all suppressed is empty.

FreeCAD shows nothing of it, but its Body keeps the solid it had before ("Tip shape is empty" is an error to it, and
an object that fails keeps its last shape). STEP, STL and IGES files, assemblies, drawings and Mass Properties read
that shape, so all of them still had the body. SOLIDWORKS has none then.

settle(doc) empties such a body after each rebuild, Undo and Redo, and once in every file that is opened. FreeCAD goes
on working such a body out at each rebuild, so its solid is back as soon as one of its features is.

FreeCAD skips whatever uses a body that failed (a Combine, a body derived from it, a boss up to its face): it kept
the old result without a word, also when it was suppressed itself. follow() works these out after all.
"""
import FreeCAD as App
import FreeCADGui as Gui


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def chain(item):
    """The features that item (a body, or a feature of one) is made of, the last one first."""
    feature, out, seen = item.Tip if item.TypeId == "PartDesign::Body" else item, [], set()
    while feature is not None and feature.Name not in seen:
        seen.add(feature.Name)
        out.append(feature)
        if feature.TypeId == "PartDesign::FeatureBase":     # what it starts from is another body
            break
        feature = getattr(feature, "BaseFeature", None)
    return out


def all_off(item, also=()):
    """Every feature of item up to the rollback bar is suppressed, or named in also. A body that starts from a shape
    of its own has one more, which stands for that shape."""
    features = chain(item)
    return bool(features) and all(getattr(f, "Suppressed", False) or f.Name in also for f in features)


def in_one(obj):
    """obj is in a body that has nothing left: it doesn't count by itself then (a feature below the rollback bar)."""
    return any(p.TypeId == "PartDesign::Body" and p.Shape.isNull() and all_off(p) for p in obj.InList)


def settle(doc, rebuilt=True):
    """Empties the bodies of doc that have nothing left; returns them."""
    done = []
    for binder in doc.findObjects("PartDesign::SubShapeBinder"):
        if getattr(binder, KEPT, None):
            try:
                _give_back(binder)
            except Exception as error:
                _fw_log("emptybody.py:binder", error)
    for body in doc.findObjects("PartDesign::Body"):
        try:
            if not all_off(body):
                continue
            if not body.Shape.isNull():
                _empty(body)
                done.append(body)
            if rebuilt and not doc.RecomputesFrozen:
                follow(body)
        except Exception as error:
            _fw_log("emptybody.py:settle", error)
    return done


def _waits(obj, body):
    """obj was skipped, or is made from body, which is empty now: then it fails, and What's Wrong says so."""
    if "Invalid" in obj.State:              # one that failed and was then suppressed has nothing to repair any more
        return bool(getattr(obj, "Suppressed", False)) and obj.isDerivedFrom("PartDesign::Feature")
    return "Touched" in obj.State or (not getattr(obj, "Suppressed", False) and obj.isDerivedFrom("Part::Feature")
                                      and obj.TypeId not in BINDERS and body in obj.OutList)


BINDERS = ("PartDesign::SubShapeBinder", "PartDesign::ShapeBinder")


KEPT = "FwPicksOfOffBody"       # hidden, on a binder: "body|Face3|what that face is" of a body that is off


def _word(body, shape, sub):
    """What the element sub of body's shape is (picktrail), in words that hold after any change; "" when unknown."""
    from . import picktrail
    trail = picktrail.Trails(body, shape).of(sub)
    return str(trail[0]) if trail else ""


def _empty(body):
    """Takes body's solid. A binder forgets then which face or edge it copies, and would copy the whole body for good
    (other links keep it): it gets its pick again, by number, and _give_back sees that it is the same one."""
    import Part
    shape, held = body.Shape, []
    for binder in {o.Name: o for o in body.InList if o.TypeId == "PartDesign::SubShapeBinder"}.values():
        picks = [sub for target, subs in binder.Support if target is body for sub in subs if sub and "." not in sub]
        if picks and binder not in body.Group:
            held.append((binder, binder.Support, ["%s|%s|%s" % (body.Name, sub, _word(body, shape, sub)) for sub in picks]))
    body.Shape = Part.Shape()
    for binder, support, picks in held:
        if KEPT not in binder.PropertiesList:
            binder.addProperty("App::PropertyStringList", KEPT, "Base", "Picks on a body that is suppressed")
            binder.setPropertyStatus(KEPT, ["Hidden", "Output", "NoRecompute"])
        setattr(binder, KEPT, [k for k in getattr(binder, KEPT) if not k.startswith(body.Name + "|")] + picks)
        binder.Support = support
        binder.purgeTouched()


def _give_back(binder):
    """The body that binder copies is back: its picks are on the elements they were on, or lost and named as such."""
    doc, left, new, gone = binder.Document, [], {}, []
    for kept in getattr(binder, KEPT):
        name, sub, word = kept.split("|", 2)
        body = doc.getObject(name)
        if body is None or body.Shape.isNull() or all_off(body):
            left.append(kept)
            continue
        kind, shape = sub.rstrip("0123456789"), body.Shape
        if not word or _word(body, shape, sub) == word:
            continue
        same = [s for s in ("%s%d" % (kind, i + 1) for i in range(shape.countElement(kind)))
                if _word(body, shape, s) == word]
        new[name, sub] = same[0] if len(same) == 1 else ""
        if len(same) != 1:
            gone.append("%s %s" % (body.Label, sub))
    if new:
        binder.Support = [(target, tuple(new.get((target.Name, s), s) for s in subs)) for target, subs in binder.Support]
        if gone:
            from . import lostbind
            lostbind._set(binder, gone)
    setattr(binder, KEPT, left)
    if new:
        binder.recompute()
        binder.purgeTouched()
        _work_out(doc, {o.Name for o in binder.InListRecursive if o.Document is doc}, None, [binder.Name])


def _off_source(binder):
    """The body with nothing left that binder copies from, or None."""
    return next((o for o in binder.OutList if o.TypeId == "PartDesign::Body" and all_off(o)
                 and binder not in o.Group), None)


def stale(obj):
    """What's Wrong's words for a binder that still shows a body which is off now, while something uses it; or ""."""
    if obj.TypeId not in BINDERS:
        return ""
    body = _off_source(obj)
    if body is None:
        return ""
    look, seen, used = list(obj.InList), set(), False
    while look:
        user = look.pop()
        if user.Name in seen or user.TypeId == "PartDesign::Body":
            continue
        seen.add(user.Name)
        if "Suppressed" in user.PropertiesList:
            used = True
            if not user.Suppressed:
                return "The body it copies (%s) is suppressed: this is its last shape." % body.Label
        elif user.isDerivedFrom("Part::Feature"):       # a sketch on it, or another copy
            look += user.InList
    if not used and obj.ViewObject is not None and obj.ViewObject.Visibility:
        return "The body it copies (%s) is suppressed: this is its last shape." % body.Label
    return ""


def follow(body):
    """Works out what FreeCAD skipped in this rebuild because body, which is empty, counts as failed there."""
    doc = body.Document
    using = {o.Name for o in body.InListRecursive if o.Document is doc}
    if not any(_waits(doc.getObject(name), body) for name in using):
        return
    _work_out(doc, using, body)


def _work_out(doc, using, body=None, done=()):
    """Rebuilds the objects of doc named in using, in their order: those that wait, and what uses one of done."""
    from . import werebuild
    done = set(done)
    failed = set()              # ... and what uses these: skipped for a reason that What's Wrong names
    for obj in werebuild._in_order(doc):        # (TopologicalSortedObjects names a few only while an assembly uses doc)
        if obj.Name not in using:
            if "Invalid" in obj.State and not (obj.TypeId == "PartDesign::Body" and all_off(obj)):
                failed.add(obj.Name)
            continue
        if any(o.Name in failed for o in obj.OutList):
            failed.add(obj.Name)
        elif obj.TypeId in BINDERS and _off_source(obj) is not None:
            if "Invalid" not in obj.State:
                obj.purgeTouched()          # worked out from nothing it would lose the face it copies, see stale()
        elif obj.TypeId == "PartDesign::Body" and all_off(obj):
            if not obj.Shape.isNull():
                _empty(obj)
            if "Invalid" not in obj.State:
                obj.purgeTouched()          # FreeCAD skipped it and left it marked: an export would wait for it for good
            done.add(obj.Name)
        elif body is not None and _waits(obj, body) or any(o.Name in done for o in obj.OutList):
            obj.recompute()
            done.add(obj.Name)
            if "Invalid" in obj.State:
                failed.add(obj.Name)
            else:
                obj.purgeTouched()
        elif "Invalid" in obj.State:
            failed.add(obj.Name)


class _Watch:
    def __init__(self):
        self._opened = {}       # {document that was looked at once: its file}

    def slotRecomputedDocument(self, doc):
        if not getattr(doc, "Restoring", False):
            settle(doc)

    slotUndoDocument = slotRedoDocument = slotRecomputedDocument

    def slotActivateDocument(self, _doc):
        # files saved before; FreeCAD tells nothing of the parts that it reads for an assembly
        new = []
        for d in App.listDocuments().values():
            try:
                if d.FileName and self._opened.get(d.Name) != d.FileName:
                    new.append(d)
            except ReferenceError:      # it is just being closed and still in FreeCAD's list
                continue
        if not new:
            return
        for doc in new:
            self._opened[doc.Name] = doc.FileName
        clean = []
        for name in App.listDocuments():
            try:
                gui = Gui.getDocument(name)
            except NameError:           # it is being closed
                continue
            if not gui.Modified:
                clean.append(gui)
        if any([settle(doc, False) for doc in new]):
            for gui in clean:           # opening a file is no edit
                gui.Modified = False

    def slotDeletedDocument(self, doc):
        self._opened.pop(doc.Name, None)


_WATCH = []


def install():
    if not _WATCH:
        _WATCH.append(_Watch())
        App.addDocumentObserver(_WATCH[0])
