# SPDX-License-Identifier: LGPL-2.1-or-later
"""A second rebuild where FreeCAD lost an element name, as SolidWorks never shows it.

Suppress and unsuppress an early feature, change a sketch and change it back, or reorder and
reorder back: SolidWorks rebuilds the part as it was. FreeCAD sometimes keeps the old element
names of the features after the change, and a fillet or a cut then fails with "Invalid edge link:
;#3baf:8;:H26f,E.Edge1" or "Invalid shape name N_Axis" although the edge is there. Rebuilding
those features (and the ones after them) once more finds the edge again.

After a rebuild that leaves such errors this touches the failed features and everything after
them in their body and rebuilds once more, at most once per rebuild (no loop). What fails after
that is a real error, and What's Wrong says so.

SolidWorks also goes on past a failed feature. The part shows the model as it was before that
feature, and the features after it still rebuild on it: a configuration's suppressed features
are suppressed, and a pattern after a failed fillet follows the new sizes. FreeCAD stops. The
failed feature keeps its last good shape, so the part shows the old sizes, and the features after
it are not rebuilt at all. carry_on() does what SolidWorks does after such a rebuild: the failed
feature takes the shape of the feature before it, and the features after it, up to the rollback
bar, are rebuilt one by one.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import FreeCAD as App
import Part

from swfiles import kept_tolerances

WORDS = ("Invalid edge link", "Invalid face link", "Invalid vertex link", "Invalid shape name",
         "Invalid element", "Invalid link", "Base feature's TopoShape is invalid")

_busy = set()
_retries = [0]     # how many retries ran (for the checks)
_stuck = {}        # document name -> the failures a retry could not mend (not retried again)
RECOMPUTES = [0]   # document rebuilds seen (What's Wrong keys the messages it saved on it)


def lost_names(doc):
    """The features whose rebuild failed on a lost element name."""
    out = []
    for obj in doc.Objects:
        try:
            if "Invalid" in obj.State and any(w in (obj.getStatusString() or "") for w in WORDS):
                out.append(obj)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:53", _fw_err)
    return out


def moved_picks(doc):
    """Failed fillets, chamfers and drafts whose edges are no longer the ones picked: FreeCAD gave
    the names to other edges in this rebuild (after suppress and back it does so now and then, and
    the fillet then fails "due to the geometry"). The picked edges are still there, where they were."""
    out = []
    try:
        from . import picksgeo
    except Exception:
        return out
    for obj in doc.Objects:
        try:
            if "Invalid" not in obj.State or not obj.isDerivedFrom("PartDesign::DressUp"):
                continue
            sigs = picksgeo.remembered(obj)
            base, subs = obj.Base
            if not sigs or base is None or "Invalid" in base.State:
                continue
            want = picksgeo.found_again(obj, base.Shape, sigs)      # 1096: only the same elements
            if None not in want and want != list(subs):
                out.append(obj)
        except Exception:
            continue
    return out


def _failures(doc):
    seen = set()
    out = []
    for o in lost_names(doc) + moved_picks(doc):
        if o.Name not in seen:
            seen.add(o.Name)
            out.append(o)
    return out


def _sign(objs):
    out = []
    for o in objs:
        try:
            out.append((o.Name, (o.getStatusString() or "").split(":")[0]))   # without the changing ids
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:98", _fw_err)
    return tuple(sorted(out))


def _after(obj):
    """obj and the features after it in its body."""
    body = None
    try:
        body = obj.getParentGeoFeatureGroup()
    except Exception as _fw_err:
        _fw_log("rebuildretry.py:108", _fw_err)
    if body is None or body.TypeId != "PartDesign::Body":
        return [obj]
    group = list(body.Group)
    return group[group.index(obj):] if obj in group else [obj]


def retry(doc):
    """Rebuild the features that lost an element name (or whose picks moved), and those after them.
    True when it ran."""
    failed = _failures(doc)
    if not failed or doc.Name in _busy:
        return False
    sign = _sign(failed)
    if _stuck.get(doc.Name) == sign:
        return False            # a retry did not mend these: real errors, not rebuilt twice each time
    _busy.add(doc.Name)
    try:
        _repick_failed(doc, failed)
        seen = set()
        for obj in failed:
            for o in _after(obj):
                if o.Name not in seen:
                    seen.add(o.Name)
                    try:
                        o.touch()
                    except Exception as _fw_err:
                        _fw_log("rebuildretry.py:135", _fw_err)
        doc.recompute()
        _retries[0] += 1
        left = _failures(doc)
        _stuck[doc.Name] = _sign(left) if left else None
        return True
    finally:
        _busy.discard(doc.Name)


def _remember(doc):
    """The fillets', chamfers' and drafts' picks by geometry, where they were when picked: the first
    good rebuild after the file opened or the picks changed. Not on every rebuild: with an earlier
    feature suppressed a fillet can still build, on other edges of the same names."""
    try:
        from . import persistrefs, picksgeo
    except Exception:
        return
    new = []
    for o in doc.Objects:
        try:
            if "Invalid" in o.State or not o.isDerivedFrom("PartDesign::DressUp"):
                continue
            had = picksgeo.remembered(o)
            if had and [sub for sub, _sig in had] == list(o.Base[1]):
                continue
            if had and persistrefs.behind(o, "Base"):
                continue        # the numbers are from the rebuild before: these are the places of other edges
            new.append(o)
        except Exception:
            continue
    if new:
        try:
            picksgeo.dressups(new)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:168", _fw_err)
    try:                       # any feature's face/edge picks (Wrap, Split Line, Variable Fillet ...)
        fresh = [o for o in doc.Objects if "Invalid" not in o.State and "Error" not in o.State
                 and not o.isDerivedFrom("PartDesign::DressUp")]
        if fresh:
            picksgeo.remember_links(fresh)
    except Exception as _fw_err:
        _fw_log("rebuildretry.py:175", _fw_err)


def _repick_failed(doc, failed):
    """A fillet that lost its edges after suppress and back, or a change and back: SolidWorks keeps
    them. The edges are found again by where they were when it last built (same names picked
    fresh, or the names they have now)."""
    try:
        from . import picksgeo
    except Exception:
        return []
    saved = []
    for obj in failed:
        try:
            if not obj.isDerivedFrom("PartDesign::DressUp"):
                continue
        except Exception:
            continue
        sigs = picksgeo.remembered(obj)
        if sigs:
            saved.append((obj, None, sigs))
    done = picksgeo.repick(saved) if saved else []
    try:
        done += picksgeo.repick_links([o for o in failed if not o.isDerivedFrom("PartDesign::DressUp")])
    except Exception as _fw_err:
        _fw_log("rebuildretry.py:200", _fw_err)
    return done


def _solid(obj):
    try:
        return obj.isDerivedFrom("PartDesign::Feature")
    except Exception:
        return False


def _chain(body):
    """The body's features up to the rollback bar (its Tip), in tree order."""
    group = list(body.Group)
    tip = body.Tip
    return group[:group.index(tip) + 1] if tip in group else group


def _failed_bodies(doc):
    out = []
    for body in doc.Objects:
        try:
            if body.TypeId == "PartDesign::Body" and any(_solid(o) and "Invalid" in o.State for o in _chain(body)):
                out.append(body)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:225", _fw_err)
    return out


def _keeps_place():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("FailedFeatureKeepsPlace", True)
    except Exception:
        return True


def _in_own_place(obj, want, place):
    """The shape want for a feature that keeps its own Placement. FreeCAD hands the Placement of a shape to the feature
    it is given to, and puts the feature's Placement on whatever a FreeWorks feature builds next: with the Placement of
    the feature before it, the whole part came back moved or turned once the failed feature could be built again."""
    inner = Part.Shape(want)
    inner.Placement = place.inverse().multiply(want.Placement)
    out = Part.makeCompound([inner])
    out.Placement = place
    return out


def _took_place(obj):
    """This body tool failed before this fix and still has the shape and the Placement of the feature before it."""
    from . import multibody
    if not isinstance(getattr(obj, "Proxy", None), multibody._BodyOp):
        return False            # the others set their Placement themselves
    base = getattr(obj, "BaseFeature", None)
    if base is None or obj.Placement.isIdentity() or base.Shape.isNull() or obj.Shape.isNull():
        return False
    mine, its = obj.Shape, base.Shape
    if not obj.Placement.isSame(its.Placement, 1e-9):
        return False
    if mine.isPartner(its):
        return True
    a, b = mine.BoundBox, its.BoundBox      # a file reads each feature's shape by itself
    return all(mine.countElement(k) == its.countElement(k) for k in ("Solid", "Face", "Edge", "Vertex")) \
        and (a.Center - b.Center).Length < 1e-6 and abs(a.DiagonalLength - b.DiagonalLength) < 1e-6 \
        and abs(mine.Volume - its.Volume) < 1e-9 * max(1.0, abs(its.Volume))


def _give_back_place(doc):
    """Before a rebuild: such a feature may be built again now (a part saved while it failed)."""
    if not _keeps_place():
        return
    for obj in doc.findObjects("PartDesign::FeaturePython"):
        if _took_place(obj):
            obj.Shape = _in_own_place(obj, obj.BaseFeature.Shape, App.Placement())


def _note_saved(doc):
    """Steps that an earlier version saved turned stay so (simplefeature.take)."""
    try:
        from . import simplefeature
        simplefeature.note_saved(doc)
    except Exception as _fw_err:
        _fw_log("rebuildretry.py:saved", _fw_err)


def _fallback(obj):
    """A failed feature shows the model as it was before it (SolidWorks), not its old result."""
    base = getattr(obj, "BaseFeature", None)
    if base is None:
        return False
    try:
        want = base.Shape
        if want.isNull():
            return False
        have = obj.Shape
        if not have.isNull() and have.isPartner(want):
            return False
        if obj.TypeId == "PartDesign::FeaturePython" and _keeps_place() and not obj.Placement.isSame(want.Placement, 1e-9):
            inside = have.SubShapes if not have.isNull() and have.ShapeType == "Compound" else []
            if len(inside) == 1 and inside[0].isPartner(want) and inside[0].Placement.isSame(want.Placement, 1e-9):
                return False
            want = _in_own_place(obj, want, obj.Placement)
        obj.Shape = want
        return True
    except Exception:
        return False


def _shell_again(obj):
    """A Shell that FreeCAD can't make any more after an edit (a pocket that now runs out through the side):
    once more with the join or Intersection that does make it. True when it is built."""
    from . import multishell
    if not multishell.other_way(obj):
        return False
    if obj.recompute() and "Invalid" not in obj.State:
        obj.purgeTouched()
    return "Invalid" not in obj.State


_carried = [0]      # how many carry_on passes changed something (for the checks)


def _page_previewing(doc):
    """A Fillet or Chamfer page is open on doc and still previews: its failed preview feature is
    the page's to show, and rebuilding the whole body past it after every pick cost ~5 s on an
    806-face plate. The pass runs once the page is closed (OK rebuilds the full way, Cancel puts
    the feature back). Switch RebuildCarryAfterPage."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("RebuildCarryAfterPage", True):
            return False
        from . import filletpm
        pg = filletpm.current()
        if pg is None or getattr(pg, "_full", False):
            return False
        pdoc = getattr(pg, "doc", None)
        return pdoc is not None and getattr(pdoc, "Name", None) == doc.Name
    except Exception:
        return False


_deferred = set()   # documents whose pass waits for a page to close
_retry_after = set()    # documents whose retry (re-pick + rebuild) also waits for the page (RebuildRetryAfterPage)


def _retry_waits(doc):
    """The retry pass (re-pick moved edges, rebuild the failed features and what follows) waits too
    while a Fillet or Chamfer page previews on doc: the page's own preview feature "failed" with
    edges that "moved" was re-picked behind the person's back and the whole document rebuilt, 9 s a
    pick on an 806-face plate. Switch RebuildRetryAfterPage."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("RebuildRetryAfterPage", True):
            return False
    except Exception:
        return False
    return _page_previewing(doc)


def _defer(doc, retry=False):
    if retry:
        _retry_after.add(doc.Name)
    if doc.Name in _deferred:
        return
    _deferred.add(doc.Name)

    def again(name=doc.Name):
        _deferred.discard(name)
        try:
            d = App.getDocument(name)
        except Exception:
            _retry_after.discard(name)
            return              # closed meanwhile
        if _page_previewing(d):
            _defer(d)           # still open: look again later, nothing else runs meanwhile
            return
        if name in _retry_after:
            _retry_after.discard(name)
            _later(name)        # retries if failures are left, else the carry-on pass
            return
        _carry_later(name)
    try:
        from PySide import QtCore
        QtCore.QTimer.singleShot(500, again)
    except Exception as _fw_err:
        _deferred.discard(doc.Name)
        _fw_log("rebuildretry.py:defer", _fw_err)


def _equations_now(doc):
    """FreeCAD left out the steps after a failed one, and carry_on() rebuilds them once the edit's Undo step is closed. A size
    that a new equation gives was set only then: Undo took the equation back and left its value. So it is set here."""
    for obj in doc.Objects:
        if "Touched" not in obj.State or "Invalid" in obj.State:
            continue
        for path, rule in obj.ExpressionEngine:
            name = path.lstrip(".")
            if name not in obj.PropertiesList:
                continue            # part of a property (a sketch's dimension, a placement)
            try:
                old, new = getattr(obj, name), obj.evalExpression(rule)
                if isinstance(old, int):        # a count (3.0 is refused), or a yes or no
                    new = type(old)(int(getattr(new, "Value", new) + 0.5))      # 2.5 is 3, as FreeCAD has it
                if isinstance(getattr(old, "Value", old), (int, float)) and \
                        abs(getattr(old, "Value", old) - getattr(new, "Value", new)) > 1e-9:
                    setattr(obj, name, new)
            except Exception as err:
                _fw_log("rebuildretry.py:equations", err)


def carry_on(doc):
    """Rebuild past the failed features of each body, as SolidWorks does. True when something changed."""
    if doc.Name in _busy:
        return False
    if _page_previewing(doc):
        _defer(doc)
        return False
    from . import arcfillet, seamturn
    changed = False
    _busy.add(doc.Name)
    try:
        for body in _failed_bodies(doc):
            chain = _chain(body)
            first = next(i for i, o in enumerate(chain) if _solid(o) and "Invalid" in o.State)
            here = False
            dirty = False       # something before changed: the rest is rebuilt on it
            for o in chain[first:]:
                try:
                    if o is not chain[first] and (dirty or "Touched" in o.State):
                        if arcfillet.recompute(o) and "Invalid" not in o.State:
                            o.purgeTouched()
                        here = dirty = True
                    if o.TypeId == "PartDesign::Thickness" and "Invalid" in o.State and _shell_again(o):
                        here = dirty = True
                    if "Invalid" in o.State and seamturn.made_again(o):
                        here = dirty = True
                    if _solid(o) and "Invalid" in o.State and _fallback(o):
                        here = dirty = True
                except Exception as _fw_err:
                    _fw_log("rebuildretry.py:271", _fw_err)
            if here:
                changed = True
                try:
                    body.recompute()
                except Exception as _fw_err:
                    _fw_log("rebuildretry.py:277", _fw_err)
        if changed:
            _carried[0] += 1
    finally:
        _busy.discard(doc.Name)
    if changed:
        try:
            from . import persistrefs       # picks on the model as it was before the failed feature
            persistrefs.after_rebuild(doc)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:287", _fw_err)
    return changed


class _Watch:
    def slotDeletedDocument(self, doc):
        try:
            from . import picksgeo          # a document opened later under the same name starts clean
            for k in [k for k in picksgeo._good if k[0] == doc.Name]:
                picksgeo._good.pop(k, None)
                picksgeo._good_maps.pop(k, None)
            for k in [k for k in picksgeo._links_good if k[0] == doc.Name]:
                picksgeo._links_good.pop(k, None)
            from . import stalepicks
            stalepicks.forget(doc.Name)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:300", _fw_err)
        _stuck.pop(doc.Name, None)
        try:
            from . import whatswrong
            whatswrong.forget(doc.Name)
        except Exception:
            pass

    def slotBeforeRecomputeDocument(self, doc):
        try:                    # before OpenCascade is asked for a pair of settings that can crash it
            from . import multishell
            for obj in doc.findObjects("PartDesign::Thickness"):
                multishell.drop_crash_pair(obj)
            multishell.note_place(doc)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:pair", _fw_err)
        try:                    # what its picks are on, before a rebuild can lose them
            from . import stalepicks
            stalepicks.before_rebuild(doc)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:picks", _fw_err)
        try:
            _give_back_place(doc)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:place", _fw_err)
        try:
            kept_tolerances.before_rebuild(doc)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:tolerances", _fw_err)
        _note_saved(doc)

    def slotStartSaveDocument(self, doc, *_):
        try:
            from . import stalepicks
            stalepicks.saving(doc)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:picks", _fw_err)

    def slotRecomputedObject(self, obj):
        try:                    # inside the rebuild, before the features after it are built on it
            if obj.TypeId == "PartDesign::Thickness" and "Invalid" not in obj.State:
                from . import multishell
                multishell.mend(obj)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:shell", _fw_err)
        try:
            kept_tolerances.rebuilt(obj)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:tolerances", _fw_err)

    def slotRecomputedDocument(self, doc):
        try:
            kept_tolerances.after_rebuild(doc)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:tolerances", _fw_err)
        RECOMPUTES[0] += 1
        if doc.Name in _busy or doc.Temporary:      # (a try in a hidden helper may fail: What's Wrong is not for it)
            return
        if _retry_waits(doc):
            _remember(doc)
            _defer(doc, retry=True)     # re-pick, rebuild and carry on once the page is closed
            return
        failed = _failures(doc)
        _remember(doc)
        later = _later if failed and _stuck.get(doc.Name) != _sign(failed) else _carry_later
        if later is _carry_later and not _failed_bodies(doc):
            return
        if doc.HasPendingTransaction:
            _equations_now(doc)
        # not inside FreeCAD's own recompute: right after it
        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda name=doc.Name: later(name))
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:317", _fw_err)


def _later(name):
    try:
        doc = App.getDocument(name)
    except Exception:
        return
    if retry(doc):
        carry_on(doc)
        try:
            from . import whatswrong
            getattr(whatswrong, "after_recompute", whatswrong.after_rebuild)(doc)
        except Exception as _fw_err:
            _fw_log("rebuildretry.py:331", _fw_err)
    else:
        _carry_later(name)


def _carry_later(name):
    try:
        doc = App.getDocument(name)
    except Exception:
        return
    changed = carry_on(doc)
    try:
        from . import whatswrong
        # a real error is shown even when no fallback shape changed; after_recompute keeps the box
        # from opening over and over (during a drag, or again for FreeWorks' own follow-up recomputes)
        getattr(whatswrong, "after_recompute", whatswrong.after_rebuild)(doc)
        if changed:
            box = whatswrong.dialog()
            if box is not None and box.isVisible() and box.doc_name == doc.Name:
                box.fill(doc, whatswrong.errors(doc))
    except Exception as _fw_err:
        _fw_log("rebuildretry.py:350", _fw_err)


_watch = []


def install():
    if not _watch:
        _watch.append(_Watch())
        App.addDocumentObserver(_watch[0])
        from . import restorehook
        restorehook.on_restored(_note_saved)
