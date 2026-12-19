# SPDX-License-Identifier: LGPL-2.1-or-later
"""lostbind-r2 (post-release; r2: What's Wrong rows skip rolled-back / suppressed binders as the other rows do): a Sub-Shape Binder whose picked face or edge is gone is shown as an error.

Stock FreeCAD 1.1.4: when the face or edge a SubShapeBinder copies is deleted, the binder's Support sub
becomes "" (the whole object). The binder then silently copies the WHOLE solid and stays valid, and
everything built on it uses the whole part. SOLIDWORKS shows a missing reference as an error and waits
for a new pick. (Writing the pick back as "?Face11" does not help: FreeCAD strips it to "" again.)

Here each binder's picks are remembered. When a rebuild empties one, the binder gets FwLostRefs (saved
with the file), a warning in the Report view, a red error mark in the tree and an Error row in What's Wrong.
Any change of Support outside a rebuild (a new pick, Undo of the delete, a deliberate whole-object binder)
is the user's decision: the memory follows it and the mark goes. Sketches need nothing here: their lost
external edges are already shown as dangling (rebuilderrors).
"""

import FreeCAD as App

PROP = "FwLostRefs"
_memo = {}          # (doc, binder) -> [(target name, (subs...))] as last set by the user
_told = set()
_obs = [None]
_guard = set()      # (0.5.5) binders whose Support the pick guard (persistrefs) is writing as refused right now
_held = {}          # (0.5.5) binder -> the guard's refused Support [(target name, ("?Face6",))]: FreeCAD strips it to
                    # the whole part, the guard reads it back from here (come-back when the copy returns, Undo)


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD lostbind %s: %s\n" % (site, err))
    except Exception:
        pass


def is_binder(obj):
    try:
        return obj.TypeId.endswith("SubShapeBinder")
    except Exception:
        return False


def _mapped(target, sub):
    try:
        m = target.Shape.getElementMappedName(sub)
        if isinstance(m, (tuple, list)):
            m = m[0] if m else None
        return m if isinstance(m, str) and ";:" in m else None
    except Exception:
        return None


def _still_there(target, mapped):
    """True when the element with this history name is still in target's shape."""
    try:
        name = target.Shape.getElementName(mapped)
        if isinstance(name, (tuple, list)):
            name = name[0] if name else ""
        return bool(name) and name != mapped and not name.startswith("?")
    except Exception:
        return False


def _support(obj, with_maps=False):
    out = []
    try:
        for item in obj.Support or []:
            target, subs = item[0], item[1]
            subs = (subs,) if isinstance(subs, str) else tuple(subs or ())
            row = (getattr(target, "Name", ""), getattr(target, "Label", ""), subs)
            if with_maps:
                row = row + (tuple(_mapped(target, s) if s else None for s in subs),)
            out.append(row)
    except Exception as err:
        _fw_log("support", err)
    return out


def _by_copy(doc, key, n, i, sub, target):
    """(0.5.5) True when the pick is on a pattern / Draft array copy (persistrefs learned its copy digits) and a
    rebuild emptied it: the copy is gone, or FreeCAD lost it while it still exists (it comes back by its digits
    right after, _come_back). The history name alone can't tell: a Draft array's ";:C3" names another copy once a
    count changes."""
    if key is None or target is None:
        return False
    try:
        from . import persistrefs as pr
        return pr._cidx.get((doc.Name, key[1], "Support", n, i)) is not None
    except Exception:
        return False


def _gone(doc, was, now, recomputing, key=None):
    """'label sub' for each pick in `was` whose entry is emptied in `now` and whose element is gone from the target.
    An element with no history name counts as gone only when a rebuild emptied it."""
    lost = []
    byname = {}
    for n, lab, subs in now:
        byname.setdefault(n, []).append(subs)
    for n, lab, subs, maps in was:
        picked = [(s, m) for s, m in zip(subs, maps) if s]
        if not picked:
            continue
        if not any(all(not s for s in c) for c in byname.get(n, [])):
            continue
        target = doc.getObject(n)
        for i, (s, m) in enumerate(picked):
            if (m is not None and target is not None and not _still_there(target, m)) or (m is None and recomputing) \
                    or (recomputing and _by_copy(doc, key, n, i, s, target)):
                lost.append("%s %s" % (lab or n, s))
    return lost


def lost(obj):
    """The picks a binder lost in a rebuild, still lost now ([] when none)."""
    try:
        if not is_binder(obj):
            return []
        marks = list(getattr(obj, PROP, []) or [])
        if not marks:
            return []
        if not any(all(not s or s.startswith("?") for s in subs) for _n, _l, subs in _support(obj)):
            return []
        return marks
    except Exception:
        return []


def held(obj):
    """(0.5.5) The guard's refused picks for a binder still marked lost with its Support emptied by FreeCAD, as
    [(target name, ("?Face6",))]; None when there are none (the guard then reads the Support as it is)."""
    try:
        key = _key(obj)
        h = _held.get(key)
        if not h:
            return None
        if not lost(obj):
            _held.pop(key, None)
            return None
        return h
    except Exception:
        return None


def text(obj):
    marks = lost(obj)
    if not marks:
        return ""
    return ("The face or edge this binder copies is gone or moved to another pattern copy (%s). It now copies the whole part: "
            "select the face or edge again in the binder's Support." % ", ".join(marks))


def _set(obj, marks):
    try:
        if PROP not in obj.PropertiesList:
            if not marks:
                return
            obj.addProperty("App::PropertyStringList", PROP, "Base",
                            "Picks that were lost in a rebuild: select them again", 0, False, True)
        if list(getattr(obj, PROP)) != list(marks):
            setattr(obj, PROP, list(marks))
    except Exception as err:
        _fw_log("set", err)


def _key(obj):
    return (obj.Document.Name, obj.Name)


_back = {}          # (0.5.5) binder -> [(target name, pick index, copy record)]: FreeCAD emptied a pick on a pattern or
                    # Draft array copy that went away; it comes back by its copy digits (Undo, the count going back)


def _remember_copy(obj, key):
    """(0.5.5) The copy records (persistrefs) of the picks FreeCAD just emptied, learned before the rebuild."""
    try:
        from . import persistrefs as pr
        recs = []
        for n, _lab, subs, _maps in _memo.get(key, []):
            for i, sub in enumerate(subs):
                rec = pr._cidx.get((key[0], key[1], "Support", n, i))
                if rec is not None and sub:
                    recs.append((n, i, rec, sub))
        if recs:
            _back[key] = recs
    except Exception as err:
        _fw_log("remember", err)


def _come_back(docname):
    """(0.5.5) A lost binder pick whose copy exists again (same copy digits) is put back, as SOLIDWORKS does."""
    try:
        doc = App.getDocument(docname)
    except Exception:
        return
    try:
        from . import persistrefs as pr
    except Exception:
        return
    if _recomputing(doc):
        return
    redo = False
    for key in [k for k in _back if k[0] == docname]:
        obj = doc.getObject(key[1])
        if obj is None or not lost(obj) or key in _held:
            _back.pop(key, None)
            continue
        try:
            sup = list(obj.Support or [])
            if len(sup) != 1:
                continue
            new, ok = {}, True
            for n, i, rec, sub in _back[key]:
                target = doc.getObject(n)
                if target is None or sup[0][0] is not target:
                    ok = False
                    break
                fol = pr._follow_rec(rec, target.Shape, sub, {}, target)
                if fol in (None, "gone"):
                    ok = False
                    break
                new[i] = fol
            if not ok or not new:
                continue
            subs = [new[i] for i in sorted(new)]
            obj.Support = [(sup[0][0], tuple(subs))]      # outside a rebuild: learned, the mark goes
            _back.pop(key, None)
            App.Console.PrintLog("FreeCAD: %s: its pattern copy is back (%s)\n" % (obj.Label, ", ".join(subs)))
            redo = True
        except Exception as err:
            _fw_log("come back", err)
    if redo:
        try:
            doc.recompute()
        except Exception as err:
            _fw_log("come back recompute", err)


class guard_refusal(object):
    """(0.5.5) The pick guard refuses a binder pick that FreeCAD moved to another element (a pattern copy that went
    away, a count change): it writes "?Face9", which FreeCAD turns into the whole part. The binder is marked lost
    here, and the write is not taken for the user's whole-part choice."""
    def __init__(self, obj, refused, items=None):
        self.obj, self.refused, self.items = obj, list(refused), items

    def __enter__(self):
        try:
            key = _key(self.obj)
            _guard.add(key)
            if self.items is not None:
                _held[key] = [(getattr(t, "Name", t), tuple(subs)) for t, subs in self.items]
            # name the user's own pick (Face9), not the name FreeCAD gave the other copy (Face6)
            mine = []
            for n, lab, subs, _maps in _memo.get(key, []):
                mine += ["%s %s" % (lab or n, x) for x in subs if x]
            self.refused = mine or self.refused
            _set(self.obj, sorted(set(list(getattr(self.obj, PROP, []) or []) + self.refused)))
            if (key, tuple(self.refused)) not in _told:
                _told.add((key, tuple(self.refused)))
                App.Console.PrintWarning("FreeCAD: %s: the face or edge it copies moved to another pattern copy or is "
                                         "gone (%s). Select it again in the binder's Support.\n"
                                         % (self.obj.Label, ", ".join(self.refused)))
        except Exception as err:
            _fw_log("guard", err)
        return self

    def __exit__(self, *exc):
        try:
            _guard.discard(_key(self.obj))
        except Exception:
            pass
        return False


def _learn(obj):
    _memo[_key(obj)] = _support(obj, True)
    _held.pop(_key(obj), None)


def _recomputing(doc):
    try:
        return bool(doc.Recomputing)
    except Exception:
        return False


def _restoring(doc):
    try:
        return bool(doc.Restoring)
    except Exception:
        return False


_loading = set()     # (0.5.5) documents being read: learnt once loaded (Python observers get no finish-restore signal
                    # on FreeCAD 1.1.4 / 26.3, so slotFinishRestoreDocument alone never ran)


def _learn_loaded(docname):
    _loading.discard(docname)
    try:
        doc = App.getDocument(docname)
    except Exception:
        return
    if _restoring(doc):
        _later(docname)
        return
    _tries.pop(docname, None)
    for obj in doc.Objects:
        if is_binder(obj) and _key(obj) not in _memo and not lost(obj):
            _learn(obj)


_tries = {}          # (r3, review N1) document -> how many times learning waited for its load to end
_TRY_FAST, _TRY_MAX = 20, 400       # first 20 at once, then every 50 ms: at most ~20 s, then given up (logged)


def _later(docname):
    try:
        from PySide import QtCore
        n = _tries.get(docname, 0) + 1
        if n > _TRY_MAX:
            _tries.pop(docname, None)
            _loading.discard(docname)
            _fw_log("later", RuntimeError("%s still loading after %d tries: binders not learnt" % (docname, _TRY_MAX)))
            return
        _tries[docname] = n
        QtCore.QTimer.singleShot(0 if n <= _TRY_FAST else 50, lambda n=docname: _learn_loaded(n))
    except Exception as err:
        _fw_log("later", err)


class _Observer(object):
    def slotCreatedObject(self, obj):
        if not is_binder(obj):
            return
        if not _restoring(obj.Document):
            _learn(obj)
        elif obj.Document.Name not in _loading:
            _loading.add(obj.Document.Name)
            _later(obj.Document.Name)

    def slotChangedObject(self, obj, prop):
        if prop != "Support" or not is_binder(obj) or _restoring(obj.Document):
            return              # a file being read: learnt at slotFinishRestoreDocument
        try:
            key = _key(obj)
            if key in _guard:
                return          # (0.5.5) the pick guard's refusal: marked lost in guard_refusal, memory kept
            now = _support(obj)
            gone = _gone(obj.Document, _memo.get(key, []), now, _recomputing(obj.Document), key)
            if gone:            # a rebuild, or a Redo of one, emptied a pick whose element is gone
                _remember_copy(obj, key)
                _set(obj, sorted(set(list(getattr(obj, PROP, []) or []) + gone)))
                if (key, tuple(gone)) not in _told:
                    _told.add((key, tuple(gone)))
                    App.Console.PrintWarning("FreeCAD: %s: %s\n" % (obj.Label, text(obj) or "picks lost"))
                return          # the memory keeps the user's picks
            if any(all(not s for s in subs) for _n, _l, subs in now) and getattr(obj, PROP, None) \
                    and _recomputing(obj.Document):
                return          # still lost (a later rebuild): keep the mark and the memory
            if _recomputing(obj.Document) and _memo.get(key) is not None:
                # (0.5.5) FreeCAD renamed the pick in a rebuild (Face9 -> Face6 when a pattern count drops). That is
                # not the user's pick: keep the memory, so the guard's refusal ("?Face9" -> whole part) is seen as
                # lost above and not taken for a deliberate whole-part binder
                return
            _learn(obj)         # a pick, Undo, a whole-object binder chosen on purpose: the user's decision
            if getattr(obj, PROP, None):
                _set(obj, [])
        except Exception as err:
            _fw_log("changed", err)

    def slotRecomputedDocument(self, doc):
        if any(k[0] == doc.Name for k in _back):
            try:
                from PySide import QtCore
                QtCore.QTimer.singleShot(0, lambda n=doc.Name: _come_back(n))
            except Exception as err:
                _fw_log("recomputed", err)

    def slotFinishRestoreDocument(self, doc):
        for obj in doc.Objects:
            if is_binder(obj) and not lost(obj):
                _learn(obj)

    def slotDeletedObject(self, obj):
        try:
            _held.pop(_key(obj), None)
            _back.pop(_key(obj), None)
            _memo.pop(_key(obj), None)
        except Exception:
            pass

    def slotDeletedDocument(self, doc):
        for k in [k for k in _memo if k[0] == doc.Name]:
            _memo.pop(k, None)
        for k in [k for k in _held if k[0] == doc.Name]:
            _held.pop(k, None)
        for k in [k for k in _back if k[0] == doc.Name]:
            _back.pop(k, None)
        _tries.pop(doc.Name, None)
        _loading.discard(doc.Name)


def _row_wanted(whatswrong, obj):
    """r2 (review L1): the same skips as What's Wrong's own Error rows: a body with every feature suppressed,
    a feature under the rollback bar, and a part row whose failing feature already has the row."""
    for name in ("_all_suppressed", "_rolled_back", "_failed_inside"):
        check = getattr(whatswrong, name, None)
        try:
            if check is not None and check(obj):
                return False
        except Exception as err:
            _fw_log("row %s" % name, err)
    return True


def _patch():
    """The red mark, the tooltip and What's Wrong's Error row know lost binder picks."""
    try:
        from . import fmtree, whatswrong, rebuilderrors
    except Exception as err:
        _fw_log("patch import", err)
        return
    if not getattr(fmtree._failed, "_fw_lostbind", False):
        def failed(obj, _old=fmtree._failed):
            return _old(obj) or bool(lost(obj))
        failed._fw_lostbind = True
        fmtree._failed = failed
    if not getattr(fmtree._any_failed_now, "_fw_lostbind", False):
        def any_failed_now(doc, _old=fmtree._any_failed_now):
            return _old(doc) or any(lost(o) for o in doc.Objects if is_binder(o))
        any_failed_now._fw_lostbind = True
        fmtree._any_failed_now = any_failed_now
    if not getattr(whatswrong.errors, "_fw_lostbind", False):
        def errors(doc, _old=whatswrong.errors):
            found = list(_old(doc))
            have = {o.Name for o, _t in found}
            for obj in doc.Objects:
                if obj.Name not in have and is_binder(obj) and lost(obj) and _row_wanted(whatswrong, obj):
                    found.append((obj, text(obj)))
            order = {o.Name: i for i, o in enumerate(doc.Objects)}
            found.sort(key=lambda r: order.get(r[0].Name, 0))
            return found
        errors._fw_lostbind = True
        whatswrong.errors = errors
    if not getattr(rebuilderrors.tooltip, "_fw_lostbind", False):
        def tooltip(obj, _old=rebuilderrors.tooltip):
            t = text(obj) if is_binder(obj) else ""
            return ("Rebuild error: " + t) if t else _old(obj)
        tooltip._fw_lostbind = True
        rebuilderrors.tooltip = tooltip


def install(gui=True):
    if _obs[0] is not None:
        return
    _obs[0] = _Observer()
    App.addDocumentObserver(_obs[0])
    for doc in App.listDocuments().values():
        _obs[0].slotFinishRestoreDocument(doc)
    if gui:
        _patch()
