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


def _bare(sub):
    """No element: the whole object, or the whole feature at the end of a way from a body, part or link ('Pad.')."""
    return not sub or sub.endswith(".")


def _way(sub):
    return sub[:len(sub) - len(sub.rpartition(".")[2])]


def _end(target, sub):
    """(feature, element name) of a pick: 'Pad.Face3' picked from another body, or through a part or a link, is Face3
    of Pad. The feature is None when it is gone."""
    way, dot, name = sub.rpartition(".")
    if not dot or sub.startswith(";"):
        return target, sub
    found = target.getSubObjectList(sub)
    return (found[-1] if len(found) == way.count(".") + 2 else None), name


def _ref(obj, target):
    """The name that finds target again from obj: its document too when it is another one."""
    if target is None:
        return ""               # its file is missing
    return target.Name if target.Document == obj.Document else "%s#%s" % (target.Document.Name, target.Name)


def _named(doc, ref):
    other, mark, name = ref.rpartition("#")
    try:
        return (App.getDocument(other) if mark else doc).getObject(name)
    except Exception:
        return None             # that document is closed


def _mapped(target, sub):
    try:
        target, sub = _end(target, sub)
        m = target.Shape.getElementMappedName(sub)
        if isinstance(m, (tuple, list)):
            m = m[0] if m else None
        return m if isinstance(m, str) and ";:" in m else None
    except Exception:
        return None


def _found(target, sub, mapped):
    """The element with this history name, sub before, in its feature's shape now ("" when it is gone)."""
    try:
        name = _end(target, sub)[0].Shape.getElementName(mapped)
        if isinstance(name, (tuple, list)):
            name = name[0] if name else ""
        return "" if not name or name == mapped or name.startswith("?") else name
    except Exception:
        return ""


def _support(obj, with_maps=False):
    out = []
    try:
        for item in obj.Support or []:
            target, subs = item[0], item[1]
            subs = (subs,) if isinstance(subs, str) else tuple(subs or ())
            row = (_ref(obj, target), getattr(target, "Label", ""), subs)
            if with_maps:
                row = row + (tuple(None if _bare(s) else _mapped(target, s) for s in subs),)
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
        return pr._cidx.get((doc.Name, key[1], "Support", n.rpartition("#")[2], i)) is not None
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
        picked = [(s, m) for s, m in zip(subs, maps) if not _bare(s)]
        left = [s for c in byname.get(n, []) for s in c]
        if not picked or not any(_bare(s) for s in left):
            continue
        target = _named(doc, n)
        for i, (s, m) in enumerate(picked):
            # (faces of two features of a body: the one that lost its face is 'Pad.' now, beside 'Boss.Face3')
            way = _way(s)
            mine = [x for x, _m in picked if _way(x) == way]
            if sum(1 for x in left if not _bare(x) and _way(x) == way) >= len(mine) or \
                    s in left and any(x not in left for x in mine):
                continue
            # (a way to a feature never ends in the whole feature by itself: a rebuild that did it lost the pick)
            if (m is not None and target is not None and not _found(target, s, m)) or (m is None and recomputing) \
                    or (recomputing and ("." in s or _by_copy(doc, key, n, i, s, target))):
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
        now = _support(obj)     # (empty: the file it copies from is closed, farpicks)
        if now and not any(_bare(s) or s.rpartition(".")[2].startswith("?") for _n, _l, subs in now for s in subs):
            return []
        return marks
    except Exception:
        return []


def held(obj):
    """(0.5.5) The guard's refused picks for a binder still marked lost with its Support emptied by FreeCAD, as
    [(target, ("?Face6",))]; None when there are none (the guard then reads the Support as it is)."""
    try:
        key = _key(obj)
        h = _held.get(key)
        if not h:
            return None
        if not lost(obj):
            _held.pop(key, None)
            return None
        rows = [(_named(obj.Document, n), subs) for n, subs in h]
        return [row for row in rows if row[0] is not None]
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
        if marks:
            _lost_on[_key(obj) + _targets(_support(obj))] = list(marks)
            _note_loss(obj, marks)
    except Exception as err:
        _fw_log("set", err)


_lost_on = {}       # binder and the features it copies from -> the marks it had there, for a Redo
_knew = {}          # (0.5.5) binder, the features it copies from and its marks -> what was known of its picks when they
                    # were lost: _which, _memo, _ways, _held, _back. None: two picks were lost with these marks


def _loss(key, support, marks):
    return key + (tuple(sorted(_targets(support))), tuple(marks))


def _picks(rows):
    """The picks in rows of _support(obj, True), in any order: FreeCAD changes it."""
    return set((n, s, m) for n, _lab, subs, maps in rows for s, m in zip(subs, maps))


def _which(key):
    """The picks known now, and which copies of a pattern they are on."""
    from . import persistrefs as pr
    return (_picks(_memo.get(key, [])),
            dict((k[3:], c) for k, c in pr._cidx.items() if k[:3] == (key[0], key[1], "Support")))


def _note_loss(obj, marks):
    key = _key(obj)
    at, known = _loss(key, _support(obj), marks), (_which(key),) + tuple(d.get(key) for d in (_memo, _ways, _held, _back))
    old = _knew.get(at, known)
    _knew[at] = known if old is not None and old[0] == known[0] else None


def _same_loss(obj, key, now):
    """Undo, Redo or Cancel left the binder with a lost pick. The one known now can be another: picked after the loss,
    and taken back in this step. Then what was known at the loss counts again, and the pick guard forgets the other,
    which it would find and put in without a word."""
    marks = lost(obj) or (_lost_on.get(key + _targets(now)) if _empty_pick(now) else None)
    if not marks:
        return
    was = _knew.get(_loss(key, now, marks))
    if was is not None and was[0] == _which(key):
        _hold(obj, key)         # found again when its feature comes back
        return
    from . import persistrefs
    persistrefs.forget(obj, "Support")
    for d, known in zip((_memo, _ways, _held, _back), was[1:] if was else (None,) * 4):
        if known is None:
            d.pop(key, None)
        else:
            d[key] = known


def _targets(support):
    return tuple(n for n, _lab, _subs in support)


def _empty_pick(support):
    return any(_bare(s) for _n, _lab, subs in support for s in subs)


def _put_back(obj, key, now):
    """Undo or Redo of a change that also moved the binder onto another feature (Edit made FreeWorks' own pattern of
    FreeCAD's). The pick guard learns the pick anew there: what it knew is about the other feature. True when the pick
    is a lost one, marked as before: the mark is made after the rebuild, when the undo step is closed."""
    if _targets(now) and sorted(_targets(now)) != sorted(row[0] for row in _memo.get(key, [])) or \
            not _empty_pick(now) and _picks(_support(obj, True)) != _picks(_memo.get(key, [])):
        # (0.5.5) also another face, or one of another feature of the same body: the step brings the names that are right
        # in the state it goes to, but what the guard knows of the picks is from the state it leaves
        from . import persistrefs
        persistrefs.forget(obj, "Support")
    elif _empty_pick(now):
        _remember_copy(obj, key)
    marks = _lost_on.get(key + _targets(now)) if _empty_pick(now) else None
    if marks:
        _set(obj, marks)
    return bool(marks)


def _key(obj):
    return (obj.Document.Name, obj.Name)


_ways = {}          # (0.5.5) binder -> its picks as the guard reads them: (feature, index, place in Support, linked
                    # object, way to the feature), the objects by _ref; and its whole objects, (place, object, sub)


def straight(obj, value):
    """(0.5.5) A binder's Support for the pick guard, which follows a feature's own names: a pick through a way
    ('Pad.Face3' of another body, a part or a link) as a pick on the feature at its end. While a pick is lost, what is
    left of the others' order says nothing: they wait for _come_back or a new pick."""
    if lost(obj):
        return []
    rows, picks, whole, place = [], [], [], 0
    for target, subs in value:
        if target is None:
            continue
        for sub in (subs,) if isinstance(subs, str) else tuple(subs or ("",)):
            place += 1
            if _bare(sub):
                whole.append((place, _ref(obj, target), sub))
                continue
            end, name = _end(target, sub)
            if end is None:
                end, name = target, sub
            row = next((r for r in rows if r[0] == end), None)
            if row is None:
                row = (end, [])
                rows.append(row)
            if name not in row[1]:      # (the same face through two links of a body is one pick with two ways)
                row[1].append(name)
            picks.append((_ref(obj, end), row[1].index(name), place, _ref(obj, target), sub[:len(sub) - len(name)]))
    _ways[_key(obj)] = picks, whole
    return rows if any(p[4] for p in picks) or any(w[2] for w in whole) else value


def winding(obj, items, src=None):
    """The guard's picks as Support has them: the way in front of each name, the whole objects in their places.
    src: for each of the guard's picks, the pick it was made from (a split edge is two), in the guard's order."""
    known, whole = _ways.get(_key(obj), ((), ()))
    order, used = [], set()
    for ref in dict.fromkeys(p[0] for p in known):
        for i in sorted(set(p[1] for p in known if p[0] == ref)):
            order.append([p for p in known if p[:2] == (ref, i)])
    out = list(whole)
    j = 0
    for target, subs in items:
        ref = _ref(obj, target)
        for i, name in enumerate(subs):
            old = order[src[j]] if src is not None and src[j] < len(order) else \
                next((ps for ps in order if ps[0][:2] == (ref, i)), None)
            j += 1
            if old is None or old[0][0] != ref:
                old = next((ps for ps in order if ps[0][0] == ref), [(ref, 0, 0, ref, "")])[:1]
            for p in old:
                out.append((p[2] if p not in used else len(known) + len(whole) + j, p[3], p[4] + name))
                used.add(p)
    rows = []
    for _place, ref, sub in sorted(out, key=lambda e: e[0]):
        if not rows or rows[-1][0] != ref:
            rows.append((ref, []))
        rows[-1][1].append(sub)
    return [(_named(obj.Document, ref), subs) for ref, subs in rows]


_back = {}          # (0.5.5) binder -> [(place, linked object, way, feature, name, history name, copy record,
                    # what it is in its copy)]: FreeCAD
                    # emptied a pick on a pattern or Draft array copy that went away; it comes back by its copy digits
                    # (Undo, the count going back)


def _remember_copy(obj, key):
    """(0.5.5) The copy records (persistrefs) of the picks FreeCAD just emptied, learned before the rebuild."""
    try:
        from . import persistrefs as pr
        was = [(sub, m) for _n, _lab, subs, maps in _memo.get(key, []) for sub, m in zip(subs, maps)]
        recs = []
        for ref, i, place, target, way in _ways.get(key, ((), ()))[0]:
            sub, m = was[place - 1]
            mk = (key[0], key[1], "Support", ref.rpartition("#")[2], i)
            rec = pr._cidx.get(mk)
            what = pr._what_in_copy(mk, {}) if rec is not None else None
            recs.append((place, target, way, ref, sub[len(way):], m, rec, what))
        if any(r[6] is not None for r in recs):
            _back[key] = recs
    except Exception as err:
        _fw_log("remember", err)


def _hold(obj, key):
    """FreeCAD emptied a pick. It does that also when it only spells the element's history name in
    another way now (a boss that no longer touches the part, a smaller hole): the guard looks for it as for one it
    refused itself, and the binder stays marked when it is not found."""
    was = [sub for _n, _lab, subs, _maps in _memo.get(key, []) for sub in subs]
    rows = {}
    for ref, i, place, _target, way in _ways.get(key, ((), ()))[0]:
        if place <= len(was) and not _bare(was[place - 1]):
            rows.setdefault(ref, {})[i] = "?" + was[place - 1][len(way):].lstrip("?")
    if rows and all(sorted(r) == list(range(len(r))) for r in rows.values()):
        _held[key] = [(ref, tuple(r[i] for i in sorted(r))) for ref, r in rows.items()]


def _come_back(docname):
    """(0.5.5) A lost binder pick whose copy exists again (same copy digits) is put back, as SOLIDWORKS does, with the
    binder's other picks: they are found by their history, and when one is not there, the binder stays marked."""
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
        if obj is None or not lost(obj):
            _back.pop(key, None)
            continue
        try:
            now = set(n for n, _lab, _subs in _support(obj))
            out = list(_ways[key][1])
            for place, target, way, ref, name, m, rec, what in _back[key]:
                end = _named(doc, ref)
                if end is None or target not in now:
                    break
                fol = _found(end, name, m) if rec is None and m else \
                    pr._follow_rec(rec, end.Shape, name, {}, end, what=what, named=False)
                if not fol or fol == "gone":
                    break
                out.append((place, target, way + fol))
            else:
                sup = []
                for _place, target, sub in sorted(out):
                    if not sup or sup[-1][0] != target:
                        sup.append((target, []))
                    sup[-1][1].append(sub)
                # outside a rebuild: learned, and the mark goes
                obj.Support = [(_named(doc, t), tuple(subs)) for t, subs in sup]
                _back.pop(key, None)
                App.Console.PrintLog("FreeCAD: %s: its pattern copy is back (%s)\n"
                                     % (obj.Label, ", ".join(sub for _place, _t, sub in sorted(out))))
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
                _held[key] = [(_ref(self.obj, t), tuple(subs)) for t, subs in self.items]
            # name the user's own pick (Face9), not the name FreeCAD gave the other copy (Face6)
            mine = []
            for n, lab, subs, _maps in _memo.get(key, []):
                mine += ["%s %s" % (lab or n, x) for x in subs if not _bare(x)]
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
    straight(obj, obj.Support or [])
    _held.pop(_key(obj), None)


def _recomputing(doc):
    try:
        return bool(doc.Recomputing)
    except Exception:
        return False


def elsewhere(obj):
    """(0.5.5) True while another file the binder copies from rebuilds, or takes back a step: what FreeCAD writes into
    Support then is its own new name for the pick, not a pick."""
    try:
        return any(t.Document != obj.Document and (t.Document.Recomputing or t.Document.Transacting)
                   for t, _subs in obj.Support or [])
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
        _guard_mirror(obj)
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


def _guard_mirror(obj):
    # A missing binder face becomes a whole solid in native Mirror. Only discard
    # the derived output. Keep the link and its recovery data for Undo and repick.
    if obj.TypeId != "Part::Mirroring" or not lost(obj.Source) or obj.Shape.isNull():
        return
    import Part
    obj.Shape = Part.Shape()


_undone = {}         # (0.5.5) document -> binders whose Support an Undo, Redo or Cancel is writing now


class _Observer(object):
    def slotRecomputedObject(self, obj):
        _guard_mirror(obj)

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
        if obj.Document.Transacting:
            # (0.5.5) FreeCAD fills the list one feature at a time, and the shapes come back in any order: what it says
            # on the way is not a pick. With faces of two features the lost one was taken for a whole feature chosen on
            # purpose, and the mark went
            _undone.setdefault(obj.Document.Name, set()).add(obj.Name)
            return
        self._changed(obj)

    def _taken_back(self, doc):
        for name in _undone.pop(doc.Name, ()):
            obj = doc.getObject(name)
            if obj is not None:
                self._changed(obj, True)

    slotUndoDocument = slotRedoDocument = slotAbortTransaction = _taken_back

    def _changed(self, obj, undone=False):
        try:
            key = _key(obj)
            if key in _guard:
                return          # (0.5.5) the pick guard's refusal: marked lost in guard_refusal, memory kept
            now = _support(obj)
            rebuilding = _recomputing(obj.Document) or elsewhere(obj)
            if undone:
                _same_loss(obj, key, now)
                if _put_back(obj, key, now) or lost(obj):
                    return      # (lost: its mark came back with the step)
            gone = _gone(obj.Document, _memo.get(key, []), now, rebuilding, key)
            if gone:            # a rebuild, or a Redo of one, emptied a pick whose element is gone
                _remember_copy(obj, key)
                if rebuilding:
                    _hold(obj, key)
                _set(obj, sorted(set(list(getattr(obj, PROP, []) or []) + gone)))
                if (key, tuple(gone)) not in _told:
                    _told.add((key, tuple(gone)))
                    App.Console.PrintWarning("FreeCAD: %s: %s\n" % (obj.Label, text(obj) or "picks lost"))
                return          # the memory keeps the user's picks
            if _empty_pick(now) and getattr(obj, PROP, None) and rebuilding:
                return          # still lost (a later rebuild): keep the mark and the memory
            if rebuilding and _memo.get(key) is not None:
                # (0.5.5) FreeCAD renamed the pick in a rebuild (Face9 -> Face6 when a pattern count drops). That is
                # not the user's pick: keep the memory, so the guard's refusal ("?Face9" -> whole part) is seen as
                # lost above and not taken for a deliberate whole-part binder
                return
            _learn(obj)         # a pick, Undo, a whole-object binder chosen on purpose: the user's decision
            if not undone:
                _lost_on.pop(key + _targets(now), None)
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
            _guard_mirror(obj)
            if is_binder(obj) and not lost(obj):
                _learn(obj)

    def slotDeletedObject(self, obj):
        try:
            _held.pop(_key(obj), None)
            _back.pop(_key(obj), None)
            _memo.pop(_key(obj), None)
            _ways.pop(_key(obj), None)
        except Exception:
            pass

    def slotDeletedDocument(self, doc):
        _undone.pop(doc.Name, None)
        for k in [k for k in _memo if k[0] == doc.Name]:
            _memo.pop(k, None)
        for k in [k for k in _held if k[0] == doc.Name]:
            _held.pop(k, None)
        for k in [k for k in _back if k[0] == doc.Name]:
            _back.pop(k, None)
        for d in (_lost_on, _knew, _ways):
            for k in [k for k in d if k[0] == doc.Name]:
                d.pop(k, None)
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


def _mirror_error(obj, whatswrong):
    """A Part Mirror accepts a solid when its binder lost the intended face."""
    try:
        if obj.TypeId != "Part::Mirroring":
            return ""
        source = obj.Source
        if not lost(source) or not _row_wanted(whatswrong, obj) or not _row_wanted(whatswrong, source):
            return ""
        return ("Mirror lost its reference. The whole part must not replace a missing selection. Edit %s and select the missing face or edge "
                "again in Support before using the mirror." % source.Label)
    except Exception as err:
        _fw_log("mirror", err)
        return ""


def _patch():
    """The red mark, the tooltip and What's Wrong's Error row know lost binder picks."""
    try:
        from . import fmtree, whatswrong, rebuilderrors
    except Exception as err:
        _fw_log("patch import", err)
        return
    if not getattr(fmtree._failed, "_fw_lostbind", False):
        def failed(obj, _old=fmtree._failed):
            return _old(obj) or bool(lost(obj)) or bool(_mirror_error(obj, whatswrong))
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
                elif obj.Name not in have:
                    message = _mirror_error(obj, whatswrong)
                    if message:
                        found.append((obj, message))
            order = {o.Name: i for i, o in enumerate(doc.Objects)}
            found.sort(key=lambda r: order.get(r[0].Name, 0))
            return found
        errors._fw_lostbind = True
        whatswrong.errors = errors
    if not getattr(rebuilderrors.tooltip, "_fw_lostbind", False):
        def tooltip(obj, _old=rebuilderrors.tooltip):
            t = text(obj) if is_binder(obj) else _mirror_error(obj, whatswrong)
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
