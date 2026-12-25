# SPDX-License-Identifier: LGPL-2.1-or-later
"""Mate references kept by geometry (SolidWorks' persistent references for mates).

A mate names the faces, edges and vertices it holds as plain numbers in the part (Face5). When a
change in the part renumbers them (a longer base, a feature suppressed and back), FreeCAD's mate
would hold whatever element has that number now, or break ("Broken link in Reference1"). In
SolidWorks the mate keeps its face.

Each reference is remembered by what it is (persistrefs' signature: kind, normal or axis, size,
place in the part's box). When the part changes and the named element is no longer that one,
the reference moves to the element that clearly matches, before the assembly solves. A pick the
user changes is learned again. Needs persistrefs (Features).

1096: a reference is only moved onto the SAME element (lostrefs: same birth in FreeCAD's element
history). When the face or edge was deleted (the hole taken away), the mate is not moved to a
look-alike (another hole's bore): it keeps the lost reference, errors, and waits for a new pick or
Auto Repair, as in SolidWorks."""

import re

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

from . import asmcore as ac

_MEMO = {}          # (document, joint, property) -> (part doc gen, shape hash, signature, element name)
moved = []          # (joint label, property, old element, new element) for the checks
_MAPS = {}          # same keys as _MEMO -> the element's history name when learned (lostrefs)


def _pr():
    try:
        from . import persistrefs
        return persistrefs
    except Exception:
        return None


def _part_shape(comp):
    target = getattr(comp, "LinkedObject", None)
    if target is None or comp.TypeId != "App::Link":
        return None, None
    try:
        shape = target.Shape
    except Exception:
        return None, None
    if shape is None or shape.isNull():
        return None, None
    return target, shape


def keep(asm):
    """Before a solve: every mate reference still on its element, moved to it when renumbered.
    Returns the number moved."""
    if _pr() is None or asm is None:
        return 0
    from . import asmtrail
    n = 0
    for j in list(ac.joint_items(asm)):
        if (j.Document.Name, j.Name) in _PENDING and not _learn_restored(j):
            continue                # (0.5.5) not known yet what its file says it was on
        n += keep_joint(j)
        if asmtrail.is_new(j):
            asmtrail.store(j)       # (0.5.5) with the pick, in its undo step: Undo brings the old record back too
            from . import asmfeature
            asmfeature.store_picks(j)
    return n


_CUT_MARK = re.compile(r";:M;CUT(;:H-?[0-9a-fA-F]+):7(?=,)")


def _lr():
    try:
        from . import lostrefs
        return lostrefs
    except Exception:
        return None


_COPIES = {}        # (F12b) same keys as _MEMO -> persistrefs.copy_info of a reference on a pattern copy
_GONE = {}          # (F12b) same keys -> (copy info, part document name, subs as learned): the copy it was on went
_SUBS = {}          # (F12 r3) same keys -> the reference's sub-names as last learned (put back when the copy returns)
_PENDING = set()    # (F12 r3) (document, joint) restored from a file and not learned yet
_setting = []       # (F12 r3) asmpersist itself is writing a reference


def _same(lr, old, shape, sub, target):
    """lostrefs.same, for a mate on a part an assembly cut goes through: the cut alone puts ";:M;CUT" into the name of
    every face it touches, before the feature the face was born from. A face the cut newly touches, or no longer
    touches, is still that face."""
    verdict = lr.same(old, shape, sub)
    if verdict is False and hasattr(target, "FwAsmCutBody"):
        was, now = (lr.birth(_CUT_MARK.sub(r"\1", x or "", count=1)) for x in (old, lr.mapped(shape, sub)))
        if was is not None and was == now and was not in lr._gone_at:
            return True
    return verdict


def _learn_map(key, shape, name, subs=None, owner=None, digits=True):
    lr = _lr()
    _MAPS[key] = lr.mapped(shape, name) if lr is not None else None
    _learn_copy(key, shape, name, owner)
    if subs is not None:
        _SUBS[key] = list(subs)
        if digits:
            _learn_digits(key, shape, subs, owner)


_CIDX = {}      # (0.5.5) key -> [persistrefs.copy_digits of each element of the reference] (None: not on a copy)
_DEFER = {}     # (0.5.5) part document -> joints to decide once its recompute ends
_NODEFER = []


def _learn_digits(key, shape, subs, owner):
    pr = _pr()
    try:
        from . import asmtrail
        cache = asmtrail._cache(owner)      # the same for all mates on the part, until it changes
        recs = [pr.copy_digits(owner, shape, pr._short(str(x).lstrip("?")), cache) if hasattr(pr, "copy_digits") else None
                for x in subs]
    except Exception:
        recs = []
    if any(r is not None for r in recs):
        _CIDX[key] = recs
    else:
        _CIDX.pop(key, None)


def _prefixed(old, new):
    """old sub "Body.Pad.Face10" (or "?Face10"), new short "Face7" -> "Body.Pad.Face7"; None if old has another form"""
    pr = _pr()
    s = str(old).lstrip("?")
    short = pr._short(s)
    if not s.endswith(short):
        return None
    pre = s[:len(s) - len(short)]
    if ";" in pre:
        return None             # a mapped name in the path: not rebuilt here
    return pre + new


def _digits_follow(recs, subs, shape, target, force=False):
    """(0.5.5) The reference's elements on the same pattern copy (copy digits, SOLIDWORKS): new subs, "gone" when the
    copy no longer exists, None when not proven (the older rules decide). Counts unchanged -> None."""
    pr = _pr()
    if pr is None or not hasattr(pr, "follow_digits") or not recs or len(recs) != len(subs):
        return None
    if all(r is None for r in recs) or \
            not (force or any(r is not None and pr.digits_changed(r, target) for r in recs)):
        return None     # (force: refused as gone; the counts may be back as they were learned)
    cache, out = {}, []
    for rec, x in zip(recs, subs):
        if rec is None:
            return None
        got = pr.follow_digits(rec, target, shape, pr._short(str(x).lstrip("?")), cache)
        if got == "gone":
            return "gone"
        if got is None:
            return None
        nx = _prefixed(x, got)
        if nx is None:
            return None
        out.append(nx)
    names = [pr._short(x) for x in out]
    if len(names) == 2 and names[0] != names[1] and names[0][:4] != names[1][:4]:
        try:
            if shape.getElement(names[0]).distToShape(shape.getElement(names[1]))[0] > 1e-7:
                return None     # a face and its vertex must still meet: one copy
        except Exception:
            return None
    return out


def _set_followed(j, prop, comp, key, shape, target, g, h, new, why):
    pr = _pr()
    try:
        if [str(x) for x in getattr(j, prop)[1]] != list(new):
            _setting.append(1)
            try:
                setattr(j, prop, (comp, list(new)))
            finally:
                _setting.pop()
            App.Console.PrintLog("FreeCAD: mate %s: %s follows its pattern copy (%s)%s\n"
                                 % (j.Label, prop, ", ".join(new), why))
        bname = pr._short(new[-1] if len(new) > 1 else new[0])
        _MEMO[key] = (g, h, pr.signature(shape, bname), bname)
        _learn_map(key, shape, bname, list(new), target, digits=False)      # the digits stay the picked copy's
        from . import asmtrail
        asmtrail.relearn(key)
        came_back(key)
        return 1
    except Exception as error:
        App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, error))
        return 0


def tables():
    """What the rules here know of a pick."""
    return _MEMO, _MAPS, _COPIES, _SUBS, _CIDX, _REMOVED, _BACKTO, _GONE


def came_back(key):
    """The pattern copy the mate was on is there again."""
    g0 = _GONE.pop(key, None)
    _BACKTO.pop(key, None)
    if g0 is not None and _lr() is not None:
        _lr().back(g0[0][3], g0[1])


def _learn_copy(key, shape, name, owner=None):
    try:
        info = _pr().copy_info(shape, name, None, owner)     # (r7) owner: copies seen after later features
    except Exception:
        info = None
    if info is not None:
        _COPIES[key] = info
    else:
        _COPIES.pop(key, None)


def _refuse(j, prop, comp, name, lost, cand, why_shape, key):
    """Not the same element: the mate keeps the lost reference (errors, as SolidWorks)."""
    from . import asmtrail
    if asmtrail._is_cut(j, prop):
        # what is known here can be of the shape before the cut (Redo): the pick kept with the cut tells
        from . import asmfeature
        if asmfeature.bring_back(j, prop):
            return 1
    lr = _lr()
    if lr is not None:
        lr.refuse("asmpersist", j.Label, prop, name, cand, why_shape)
    if lost:
        return 0
    try:
        _setting.append(1)
        try:
            setattr(j, prop, (comp, ["?" + name, "?" + name]))     # the number now names another element
        finally:
            _setting.pop()
        return 1
    except Exception as error:
        App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, error))
        return 0


def keep_joint(j, force=False):
    pr = _pr()
    if pr is None:
        return 0
    from . import asmgen, asmtrail
    if _any_undoing():
        return 0                    # (0.5.5) half undone, names and shapes of two states: asmtrail.undone, undo_done
    if any(o.TypeId == "Assembly::AssemblyLink" for g in j.InList if g.TypeId == "Assembly::JointGroup" for o in g.InList):
        return 0                    # a flexible subassembly's copy of a mate: it has the picks of the mate in the file (asmcore)
    asmtrail.put_back(j)
    n = 0
    doc = j.Document
    for prop in ("Reference1", "Reference2"):
        ref = getattr(j, prop, None)
        if not ref or not ref[1]:
            continue
        comp, subs = ref[0], list(ref[1])
        name = pr._short(subs[-1] if len(subs) > 1 else subs[0])
        lost = any(str(x).startswith("?") for x in subs)    # FreeCAD lost the element's history
        if force and hasattr(j, "FwNativeMateSupport"):
            from swfiles.native_assembly_mate_restore import follow_grid

            followed = follow_grid(j, prop)
            if followed is not None:
                n += followed
                continue
        if lost and hasattr(j, "FwNativeMateSupport"):
            from swfiles.native_assembly_mate_restore import repair_lost

            repaired = repair_lost(j, prop)
            if repaired:
                n += 1
                continue
            if repaired is None:
                continue  # The original patterned cell is gone. Do not pick a nearby hole.
        if lost and asmtrail._is_cut(j, prop):
            from . import asmfeature
            back = asmfeature.bring_back(j, prop)
            if back is not None:
                n += back           # False: a cut of the assembly has taken it away, it waits for that cut to go
                continue
        key = (doc.Name, j.Name, prop)
        if key in _REMOVED and not lost:
            _REMOVED.pop(key, None)
        if key in _REMOVED and lost:
            target, shape = _part_shape(comp)
            if shape is not None:
                if getattr(target.Document, "Recomputing", False) and not _NODEFER:
                    _DEFER.setdefault(target.Document.Name, set()).add((doc.Name, j.Name))
                else:
                    try:
                        n += _restore_removed(j, int(prop[-1]) - 1, key, comp, shape, target, asmgen.gen(target.Document))
                    except Exception as error:
                        _fw_log("asmpersist.py:removed return", error)
            continue
        told = asmtrail.follow(j, prop)     # (0.5.5 reliable edits) by what the picked element is, where that tells
        if told is not None:
            n += told
            continue
        if len(set(subs)) > 1 and not hasattr(j, "JointType"):
            continue            # a path of several edges: the rules below know one element
        if "." in name or name[:4] not in ("Face", "Edge", "Vert"):
            continue        # a path into a subassembly: FreeCAD follows it by name
        target = getattr(comp, "LinkedObject", None)
        if target is None:
            continue
        memo = _MEMO.get(key)
        g = asmtrail._state(target)     # -1 while the part rebuilds: looked at again when it is through
        if not force and not lost and memo is not None and g >= 0 and memo[0] == g and memo[3] == name:
            continue        # the part did not change since
        target, shape = _part_shape(comp)
        if shape is None:
            continue
        if key in _CIDX and getattr(target.Document, "Recomputing", False) and not _NODEFER:
            # (0.5.5) the part is mid-rebuild (pattern and tip can disagree): decided when its recompute ends
            _DEFER.setdefault(target.Document.Name, set()).add((doc.Name, j.Name))
            continue
        h = pr._hash(shape)
        if not lost and memo is not None and memo[1] == h and memo[3] == name:
            _MEMO[key] = (g, h, memo[2], name)
            continue
        now = pr.signature(shape, name)
        lr = _lr()
        if key in _CIDX and (memo is not None or key in _GONE):
            # (0.5.5) a pattern count changed: the mate stays on its copy (copy digits, as SOLIDWORKS); gone -> the
            # older rules refuse it (missing, visible)
            # Returning to the saved grid also returns to the saved counts.
            # A rebuilt part can still have renamed the mate onto a different
            # row. Check the saved instance before learning the renamed pick.
            renamed = (memo is not None and memo[1] != h and key in _SUBS and _SUBS[key] != subs
                       and any(isinstance(rec, (tuple, list)) and len(rec) >= 7
                               and isinstance(rec[2], (tuple, list)) and len(rec[2]) > 1
                               for rec in _CIDX[key]))
            fol = _digits_follow(_CIDX[key], _SUBS.get(key) or subs, shape, target, force=key in _GONE or renamed)
            if fol not in (None, "gone"):
                n += _set_followed(j, prop, comp, key, shape, target, g, h, fol, "")
                continue
            if fol == "gone" and not lost and key not in _GONE:
                info = _COPIES.get(key)
                if info is not None:
                    went = (info[0], info[1], pr._middle(shape, name) or info[2], info[3])
                    try:
                        lr.gone_at(went[3], went[2], max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4,
                                   target.Document.Name)
                    except Exception as _fw_err:
                        _fw_log("asmpersist.py:gone_at", _fw_err)
                    _GONE[key] = (info, target.Document.Name, _SUBS.get(key))
                n += _refuse(j, prop, comp, name, lost, name, "the pattern copy it was on is gone", key)
                continue
        if lost and key in _GONE and lr is not None:
            # (F12 r3, G2) the gone copy is back (count changed back): the reference as learned names it again
            went, pdoc, old = _GONE[key]
            back = None
            if key in _CIDX and getattr(_pr(), "follow_on", lambda: False)():
                # (0.5.5) its copy digits are known: it comes back only by them (above), never because another
                # copy now stands at its old place (SOLIDWORKS instance rule)
                continue
            if old:
                oname = pr._short(old[-1] if len(old) > 1 else old[0])
                try:
                    m = pr._middle(shape, oname)
                    tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4
                    if m is not None and (m - went[2]).Length <= tol and \
                            lr.birth(pr.copy_name(shape, oname, went[0], None, target)) == lr.birth(went[3]):
                        back = old
                except Exception as _fw_err:
                    _fw_log("asmpersist.py:back", _fw_err)
            if back is None:
                back = _backto_find(key, went, shape, target)       # (N2) after a closed-edit refusal
            if back is not None:
                try:
                    _setting.append(1)
                    try:
                        setattr(j, prop, (comp, list(back)))
                    finally:
                        _setting.pop()
                    _GONE.pop(key, None)
                    _BACKTO.pop(key, None)
                    lr.back(went[3], pdoc)
                    bname = pr._short(back[-1])
                    _MEMO[key] = (g, h, pr.signature(shape, bname), bname)
                    # (review N2 r3, W1) learned like a pick: a later spacing change follows the copy again
                    _learn_map(key, shape, bname, list(back), target)
                    n += 1
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, error))
            continue        # still gone: stays lost until the copy is back or the user picks again
        if memo is not None and memo[3] != name and not lost and lr is not None and key in _COPIES:
            # (F12b) FreeCAD gave the reference another number while the part rebuilt. With the pattern's
            # copy count changed, that is the copy that took the gone copy's number, not a new pick.
            info = _COPIES[key]
            went = None
            try:
                if pr.family_count(shape, info[0], {}, target) != info[1]:
                    went = pr.copy_went(shape, info, name, None, target)
            except Exception as _fw_err:
                _fw_log("asmpersist.py:copy_renamed", _fw_err)
            if went is not None:
                try:
                    lr.gone_at(went[3], went[2], max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4,
                               target.Document.Name)
                except Exception as _fw_err:
                    _fw_log("asmpersist.py:gone_at", _fw_err)
                _GONE[key] = (went, target.Document.Name, _SUBS.get(key))
                n += _refuse(j, prop, comp, name, lost, name, "the pattern copy it was on is gone", key)
                continue
        if memo is None and lost:
            back = _from_ranks(j, prop, shape, target)
            if back is not None:
                # (F12 post-release) FreeCAD lost the names while the part's pattern only changed its spacing
                # (same count, same settings but the spacing): the copy saved with the mate, found by its rank
                try:
                    _setting.append(1)
                    try:
                        setattr(j, prop, (comp, list(back)))
                    finally:
                        _setting.pop()
                    bname = pr._short(back[-1])
                    _MEMO[key] = (g, h, pr.signature(shape, bname), bname)
                    _learn_map(key, shape, bname, list(back), target)
                    App.Console.PrintLog("FreeCAD: mate %s: reference found again on the same pattern copy (%s)\n"
                                         % (j.Label, ", ".join(back)))
                    n += 1
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, error))
            continue        # (F12 r9, review K4) a reference FreeCAD already lost is never learned as it is now
        if memo is None or memo[3] != name:
            if memo is not None and now is not None and memo[1] != h and tuple(memo[2][:2]) != tuple(now[:2]):
                # FreeCAD renamed it while the part changed (a configuration switched an assembly
                # cut on or off), onto another kind of element: no pick of the user's, not learned
                # (a Concentric's bore was learned as a plane, then moved off the bore)
                continue
            if now is not None:     # first seen, or picked anew: learned as it is
                _MEMO[key] = (g, h, now, name)
                _learn_map(key, shape, name, subs, target)
            continue
        lr = _lr()
        if not lost and lr is not None and key in _COPIES:
            went = None
            try:
                went = pr.copy_went(shape, _COPIES[key], name, None, target)
            except Exception as _fw_err:
                _fw_log("asmpersist.py:copy_went", _fw_err)
            if went is not None:
                # (F12b) the pattern count changed and the copy the mate was on is gone: FreeCAD gave its
                # number to another copy. The mate shows the missing reference instead of moving the part.
                try:
                    lr.gone_at(went[3], went[2], max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4,
                               target.Document.Name)
                except Exception as _fw_err:
                    _fw_log("asmpersist.py:gone_at", _fw_err)
                _GONE[key] = (went, target.Document.Name, _SUBS.get(key))
                n += _refuse(j, prop, comp, name, lost, name, "the pattern copy it was on is gone", key)
                continue
        s = pr.score(memo[2], now) if now is not None else None
        old_map = _MAPS.get(key)
        if lr is not None and now is not None and _same(lr, old_map, shape, name, target) is False:
            s = None            # 1096: the number now names another element, however alike
        agreed = s is not None and s <= pr.AGREE
        if agreed:
            _MEMO[key] = (g, h, now, name)
            if key in _GONE:            # (F12b) the copy is back where it was
                went, pdoc, _old = _GONE.pop(key)
                lr.back(went[3], pdoc)
            _learn_copy(key, shape, name, target)
            if not lost:
                continue
            new = name          # the same element under its number: the mate holds it again
        else:
            new = pr.find(shape, memo[2])
        # (a part without element history: only the element still at the pick's place and size counts)
        if new and lr is not None and not _same(lr, old_map, shape, new, target) and not lr.allow(
                old_map, shape, new, agreed and new == name, "asmpersist", j.Label, prop, name):
            # 1096: not the same element (or no history to prove it): never a look-alike
            n += _refuse(j, prop, comp, name, lost, new, "another element", key)
            continue
        if new is None and not lost and now is not None and lr is not None \
                and _same(lr, old_map, shape, name, target) is False:
            n += _refuse(j, prop, comp, name, lost, name, "another element under the same number", key)
            continue
        if new and (new != name or lost):
            try:
                _setting.append(1)
                try:
                    setattr(j, prop, (comp, [new, new]))
                finally:
                    _setting.pop()
                moved.append((j.Label, prop, name, new))
                App.Console.PrintLog("FreeCAD: mate %s keeps its %s: %s -> %s\n" % (j.Label, prop, name, new))
                _MEMO[key] = (g, h, pr.signature(shape, new), new)
                n += 1
                continue
            except Exception as error:
                App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, error))
        _MEMO[key] = (g, h, memo[2], name)     # no clear match: keep looking for the old one
    n += asmtrail.follow_others(j)
    asmtrail.remember(j)
    if n:
        try:
            # FreeCAD may have run the mate on the lost name already ("Broken link in"): run
            # it again on the element it holds now, so What's Wrong has nothing to show
            j.touch()
            j.recompute()
        except Exception as _fw_err:
            _fw_log("asmpersist.py:120", _fw_err)
    return n


class _Watch:
    """A part's new shape: the mates on it move to their elements before they recompute
    (FreeCAD recomputes the assembly's mates with the part, and a lost name breaks them)."""

    def __init__(self):
        self._native_grids = set()

    def slotChangedDocument(self, doc, prop):
        if prop != "Meta":
            return
        from swfiles.native_grid_assembly import MARKER

        if doc.Meta.get(MARKER):
            self._native_grids.add(doc.Name)
        else:
            self._native_grids.discard(doc.Name)

    def slotBeforeRecomputeDocument(self, doc):
        try:
            from . import asmrebuild
            asmrebuild.starts(doc)
        except Exception as _fw_err:
            _fw_log("asmpersist.py:rebuild starts", _fw_err)

    def slotRecomputedDocument(self, doc):
        try:
            from . import asmrebuild
            asmrebuild.ended(doc)
        except Exception as _fw_err:
            _fw_log("asmpersist.py:rebuild ended", _fw_err)
        for dname, jname in sorted(_DEFER.pop(doc.Name, ())):
            try:
                jd = App.getDocument(dname) if dname in App.listDocuments() else None
                j = jd.getObject(jname) if jd is not None else None
                if j is not None:
                    _NODEFER.append(1)  # (its Recomputing flag is still set in this signal: the rebuild is done)
                    try:
                        keep_joint(j, force=True)      # (0.5.5) deferred during the part's recompute
                    finally:
                        _NODEFER.pop()
            except Exception as _fw_err:
                _fw_log("asmpersist.py:deferred", _fw_err)
        if _PENDING and not _timer:
            _schedule_pending()     # (F12 r4, G4) joints still waiting to be learned after a load

    def slotStartSaveDocument(self, doc, path):
        from . import asmhold, asmtrail
        for store in (_store_copy_counts, asmtrail.store_all, asmhold.store):
            try:
                store(doc)
            except Exception as _fw_err:
                _fw_log("asmpersist.py:%s" % store.__name__, _fw_err)

    def slotUndoDocument(self, doc):
        try:
            from . import asmtrail
            asmtrail.undo_done(doc)
        except Exception as _fw_err:
            _fw_log("asmpersist.py:undo", _fw_err)

    slotRedoDocument = slotAbortTransaction = slotUndoDocument

    def slotDeletedObject(self, obj):
        try:
            from . import asmdatumpick
            asmdatumpick.deleting(obj)      # (0.5.5) a plane, axis or point that a mate is on
        except Exception as _fw_err:
            _fw_log("asmpersist.py:deleted", _fw_err)

    def slotDeletedDocument(self, doc):
        from . import asmhold, asmrebuild, asmtrail
        asmtrail.forget(doc=doc)
        asmhold.forget(doc)
        asmrebuild.forget(doc)
        self._native_grids.discard(doc.Name)
        for key, (_, _, part_name) in list(_REMOVED.items()):
            if key[0] == doc.Name or part_name == doc.Name:
                _REMOVED.pop(key, None)
        # (F12b, H1) copy marks of a closed assembly or part must not reach a later document of that name
        for table in (_MEMO, _MAPS, _SUBS, _COPIES, _CIDX, _BACKTO):
            for key in [k for k in table if k[0] == doc.Name]:
                table.pop(key, None)
        _PENDING.difference_update([k for k in _PENDING if k[0] == doc.Name])
        _DEFER.pop(doc.Name, None)
        for waiting in _DEFER.values():
            waiting.difference_update([k for k in waiting if k[0] == doc.Name])
        for k in [k for k, g in _GONE.items() if k[0] == doc.Name or g[1] == doc.Name]:
            g = _GONE.pop(k)
            if _lr() is not None:
                _lr().back(g[0][3], g[1])

    def slotRecomputedObject(self, obj):
        if ac.is_subassembly(obj):
            try:
                ac.names_from_here(obj)
            except Exception as err:
                _fw_log("asmpersist.py:names in a flexible subassembly", err)

    def slotChangedObject(self, obj, prop):
        if prop in ("Reference1", "Reference2") and hasattr(obj, "JointType"):
            _learn_on_set(obj, prop)
        elif prop.startswith(("Fw", "CamPath", "Reference")) and hasattr(obj, "Reference1"):
            from . import asmtrail
            if prop in asmtrail.LINKS or prop in asmtrail.TEXTS or prop in ("Reference1", "Reference2"):
                asmtrail.changed(obj, prop)     # (0.5.5) the picks a mate keeps besides FreeCAD's joint's own two
            elif prop == asmtrail.PROP:
                asmtrail.text_back(obj)
        if prop == "Reference1" and hasattr(obj, "FwNativeMateSupport"):
            from . import asmgen
            from swfiles.native_assembly_mate_restore import detach_grid_pick

            if not App.isRestoring() and not asmgen.recomputing(obj.Document) and not _lost(obj.Reference1):
                detach_grid_pick(obj, prop)
            return
        if prop != "Shape":
            return
        # A restored FCStd already contains the native cell binding, even if
        # this process has not imported an assembly or learned any shape memo.
        if not _MEMO and not _REMOVED and (obj.TypeId != "PartDesign::Body" or obj.Document.Name not in self._native_grids
                          or App.isRestoring()):
            return
        try:
            for link in obj.InList:
                if link.TypeId != "App::Link":
                    continue
                for j in link.InList:
                    if (hasattr(j, "Reference1") and hasattr(j, "JointType")
                            and (link.Document is not obj.Document or hasattr(j, "FwNativeMateSupport"))):
                        keep_joint(j, force=True)
            from . import asmtrail
            asmtrail.shape_changed(obj)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: mate references: %s\n" % error)


_watch = []


def _any_rebuilding():
    try:
        from . import asmgen
        return any(asmgen.recomputing(d) for d in App.listDocuments().values())
    except Exception:
        return True


def opening(doc=None):
    """A file is being opened. Not an Undo or Redo in an assembly with subassemblies: FreeCAD reads a small hidden document
    meanwhile (asmundo), and App.isRestoring() says so then as well."""
    from . import asmundo
    return App.isRestoring() and not asmundo.reading() or getattr(doc, "Restoring", False)


def _any_undoing():
    return any(getattr(d, "Transacting", False) for d in App.listDocuments().values())


def _learn_on_set(joint, prop):
    """(F12 r3, review G1) Learn a mate reference when it is set, not first at a solve: a mate made with
    stock Assembly tools, or opened from a file, is then known before its part changes. A reference set while a
    document rebuilds (FreeCAD renaming it) or by asmpersist itself is not a new pick."""
    if _setting:
        return
    try:
        doc = joint.Document
        if opening(doc):
            _PENDING.add((doc.Name, joint.Name))
            _schedule_pending()
            return
        from . import asmtrail
        if getattr(doc, "Transacting", False):
            asmtrail.undone(joint, prop)
        if _any_rebuilding() or _lost(getattr(joint, prop, None)):
            return
        if _any_undoing():
            return      # (F12 r4, N1) Undo/Redo puts an older reference back: not a pick; keep_joint checks it
                        # (0.5.5: in the part too, FreeCAD then renames the mate's reference)
        if asmtrail.renamed(joint, prop):
            return      # (0.5.5) written by FreeCAD for a shape set without a rebuild: looked at when the part tells
        key = (doc.Name, joint.Name, prop)
        asmtrail.picked(joint, prop)
        _REMOVED.pop(key, None)
        for d in (_MEMO, _MAPS, _COPIES, _SUBS):
            d.pop(key, None)
        g = _GONE.pop(key, None)
        if g is not None and _lr() is not None:
            _lr().back(g[0][3], g[1])
        keep_joint(joint)
    except Exception as error:
        _fw_log("asmpersist.py:learn_on_set", error)


_timer = []


def _schedule_pending():
    if _timer:
        return
    try:
        from PySide import QtCore
        _timer.append(1)
        QtCore.QTimer.singleShot(0, lambda: _learn_pending(3000))
    except Exception as error:
        _timer.clear()
        _fw_log("asmpersist.py:schedule", error)


def _learn_pending(tries):
    """Joints restored from a file: learn them as saved, once their documents (and linked parts) are loaded."""
    _timer.clear()
    wait = False
    for dn, jn in list(_PENDING):
        doc = App.listDocuments().get(dn)
        j = doc.getObject(jn) if doc is not None else None
        if j is None:
            _PENDING.discard((dn, jn))
            continue
        if not _learn_restored(j):
            wait = True
    if wait and tries > 0:
        # (F12 r4, G4) keep waiting while documents load or rebuild (about 5 min); slotRecomputedDocument also
        # learns what is still pending
        try:
            from PySide import QtCore
            _timer.append(1)
            QtCore.QTimer.singleShot(100, lambda: _learn_pending(tries - 1))
        except Exception:
            _timer.clear()


def _learn_restored(j):
    """One joint from a file: first what the file says it was on (a part can have changed since), then as it is now.
    False: not yet, documents are still loading or rebuilding."""
    if App.isRestoring() or getattr(j.Document, "Restoring", False) or _any_rebuilding():
        return False
    _PENDING.discard((j.Document.Name, j.Name))
    try:
        from . import asmhold, asmtrail
        asmhold.read(j)
        asmtrail.loaded(j)
        _check_saved_jcs(j)
        keep_joint(j)
        asmhold.note(j)
    except Exception as error:
        _fw_log("asmpersist.py:learn_pending", error)
    return True


_BACKTO = {}    # (F12 N2) key -> (went it was refused with, count saved with the mate, [(sub kind, copy family, spot)])


def _copy_rank(shape, sub, fam, target, cache):
    """(F12 N2 r2, review B1) The copy number of shape's sub in its pattern: its rank among its family's members in
    the shape the family is named in (the pattern feature's own shape after a later feature). FreeCAD numbers a
    pattern's elements copy by copy, so the rank is the copy number. None when not found."""
    pr, lr = _pr(), _lr()
    try:
        if getattr(pr, "_is_pat", None) is not None and pr._is_pat(fam):
            # (F12 r11, K5) a family told by its pattern feature: the rank among the elements of that feature's own
            # shape that are like this one (same kind, size, carrier; the original's included), in element order
            f = pr._pat_feat(target, fam)
            if f is None:
                return None
            fs = pr._fshape(f, cache)
            own = pr._twin(fs, shape, sub, cache, pr._unplace(target))
            if not own:
                return None
            if hasattr(pr, "_copy_id"):
                # (N2 r5, review N2 r4 R1) FreeCAD's own name of the copy in the pattern's shape: its copy number
                # does not swap with another copy's when a polar pattern's angle changes (the element order does)
                return pr._copy_id(fs, own, f, cache)
            kind = fam[2]
            els = {"Face": fs.Faces, "Vertex": fs.Vertexes}.get(kind, fs.Edges)
            def like(e):
                k = pr._like_key(fs, kind, e)
                if kind == "Vertex":
                    # a vertex: also the faces it is on (a boss's top and bottom rim vertices have the same edges)
                    import Part
                    try:
                        k = (k, tuple(sorted((type(f_.Surface).__name__, round(f_.Area, 3))
                                             for f_ in fs.ancestorsOfType(e, Part.Face))))
                    except Exception:
                        pass
                return k
            key = like(fs.getElement(own))
            members = [i for i in range(1, len(els) + 1) if like(els[i - 1]) == key]
            n = int(own[len(kind):])
            return members.index(n) + 1 if n in members else None
        fs = pr._fam_shape(shape, fam, cache, target)
        if fs is shape:
            own = sub
        else:
            own = pr._twin(fs, shape, sub, cache, pr._unplace(target))
        if not own:
            return None
        kind = "Face" if own.startswith("Face") else "Vertex" if own.startswith("Vertex") else "Edge"
        els = {"Face": fs.Faces, "Vertex": fs.Vertexes}.get(kind, fs.Edges)
        members = [i for i in range(1, len(els) + 1) if pr._family(lr.mapped(fs, "%s%d" % (kind, i))) == fam]
        n = int(own[len(kind):])
        return members.index(n) + 1 if n in members else None
    except Exception as _fw_err:
        _fw_log("asmpersist.py:copy_rank", _fw_err)
        return None


def _backto_learn(key, went, j, index, shape, subs, cname, delta, target):
    """(F12 N2) A mate refused at load (the part's copy count changed while the assembly was closed) can come back
    only when it is proven to be the same copy again: the pattern has the count the mate was SAVED with (FwCopyCounts,
    its JCS print still matching), and exactly one copy of the same family sits where the mate was saved. Copies are
    named by their number in the pattern, so with the same count the copy at the same spot is the same copy."""
    pr = _pr()
    n0 = _saved_count_jcs(j, index)
    if pr is None or not n0:
        _BACKTO.pop(key, None)
        return                  # no trusted saved count (stock or older save): stays lost until picked again
    parts = []
    for x in subs:
        short = pr._short(x)
        try:
            info = pr.copy_info(shape, short, None, target)
        except Exception:
            info = None
        m = pr._middle(shape, short)
        spot = (m + delta) if m is not None else None       # where it was when saved (the copy moved by delta)
        parts.append((short[:4], info[0] if info is not None else None, spot, short == cname))
    if not any(p[3] and p[1] is not None and p[2] is not None for p in parts):
        _BACKTO.pop(key, None)
        return
    # (r2, review B1) the copy number the reference names now: FreeCAD renames by number, so it is the number of
    # the copy the mate was saved on; only that number may come back (another copy can sit at the saved spot
    # when the spacing changed as well)
    anchor = next(p for p in parts if p[3] and p[1] is not None and p[2] is not None)
    rank = _copy_rank(shape, cname, anchor[1], target, {})
    if rank is None:
        _BACKTO.pop(key, None)
        return
    _BACKTO[key] = (went, n0, parts, rank)


def _backto_find(key, went, shape, target):
    """(F12 N2) The sub-names of the copy the mate was saved on, when it is back (see _backto_learn), else None."""
    got = _BACKTO.get(key)
    pr = _pr()
    if got is None or got[0] is not went or pr is None:
        return None
    _w, n0, parts, rank = got
    cache = {}
    try:
        import Part
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4
        anchor = next(p for p in parts if p[3] and p[1] is not None and p[2] is not None)
        if pr.family_count(shape, anchor[1], cache, target) != n0:
            return None             # not the count the mate was saved with: not proven
        kind = {"Face": "Face", "Edge": "Edge", "Vert": "Vertex"}[anchor[0]]
        els = {"Face": shape.Faces, "Edge": shape.Edges, "Vertex": shape.Vertexes}[kind]
        hits = []
        for i in range(1, len(els) + 1):
            nm = "%s%d" % (kind, i)
            m = pr._middle(shape, nm)
            if m is None or (m - anchor[2]).Length > tol:
                continue
            info = pr.copy_info(shape, nm, cache, target)
            if info is not None and info[0] == anchor[1]:
                hits.append(nm)
        if len(hits) != 1:
            return None
        a = hits[0]
        if _copy_rank(shape, a, anchor[1], target, cache) != rank:
            return None             # (r2, B1) another copy number at the saved spot: not the mate's copy
        out = []
        for k, fam, spot, is_anchor in parts:
            if is_anchor:
                out.append(a)
                continue
            kk = {"Face": "Face", "Edge": "Edge", "Vert": "Vertex"}[k]
            near = [shape.Faces, shape.Edges, shape.Vertexes][["Face", "Edge", "Vertex"].index(kk)]
            el = shape.getElement(a)
            if fam is None:
                # no copy family of its own (a rim vertex a later chamfer moved): the one element of that kind of
                # the anchor that is where it was saved
                if spot is None:
                    return None
                subs_ = {"Vertex": el.Vertexes, "Edge": el.Edges, "Face": el.Faces}[kk]
                names = []
                for c in subs_:
                    for i, e in enumerate(near, 1):
                        if e.isSame(c) and pr._middle(shape, "%s%d" % (kk, i)) is not None and \
                                (pr._middle(shape, "%s%d" % (kk, i)) - spot).Length <= tol:
                            names.append("%s%d" % (kk, i))
                names = sorted(set(names))
                if len(names) != 1:
                    return None
                out.append(names[0])
                continue
            if kk == kind:
                return None
            cands = shape.ancestorsOfType(el, {"Face": Part.Face, "Edge": Part.Edge}[kk]) if kk != "Vertex" else []
            names = []
            for c in cands:
                for i, e in enumerate(near, 1):
                    if e.isSame(c):
                        info = pr.copy_info(shape, "%s%d" % (kk, i), cache, target)
                        if info is not None and info[0] == fam:
                            names.append("%s%d" % (kk, i))
            names = sorted(set(names))
            if len(names) > 1 and spot is not None:
                # (r11, K5) a family told by the pattern feature holds all the copy's faces (top and side):
                # the one where it was saved
                names = [nm for nm in names if pr._middle(shape, nm) is not None and
                         (pr._middle(shape, nm) - spot).Length <= tol]
            if len(names) != 1:
                return None
            out.append(names[0])
        return out
    except Exception as _fw_err:
        _fw_log("asmpersist.py:backto", _fw_err)
        return None


def _check_saved_jcs(j):
    """(F12 r4, review G3) A part edited and saved while its assembly was closed: FreeCAD renames the mate's
    reference while the assembly loads, before anything of FreeWorks runs, so the reference may already name
    another pattern copy. The joint's saved Placement1/2 still holds where its element was. Where that is not
    where the named element is now, and the element is a pattern copy, the copy the mate was on is not proven:
    the mate shows the missing reference (Report line) instead of being learned. Elements that are not pattern
    copies follow as before (a hole moved while the assembly was closed)."""
    from . import asmtrail
    pr, lr = _pr(), _lr()
    if pr is None or lr is None or not hasattr(getattr(j, "Proxy", None), "findPlacement"):
        return
    for index, prop in enumerate(("Reference1", "Reference2")):
        ref = getattr(j, prop, None)
        if not ref or not ref[1] or getattr(j, "Detach%d" % (index + 1), False):
            continue
        comp, subs = ref[0], list(ref[1])
        key0 = (j.Document.Name, j.Name, prop)
        import json
        try:
            data = json.loads(getattr(j, DIGITS)[index] or "{}") if DIGITS in j.PropertiesList else {}
            if not isinstance(data, dict):
                data = {}
        except Exception:
            data = {}
        if "missing" in data and _lost(ref):
            _remember_missing(j, index, key0, data["missing"], True)
            continue
        if asmtrail.sure(key0) and asmtrail.follow(j, prop) is not None:
            continue            # what the pick is in its copy tells more than the copy's number
        back = _from_digits(j, index, prop, comp)
        if back == "gone":
            # A different row can now occupy the very same position, even
            # when the total count is unchanged. The saved instance wins.
            name = pr._short(str(subs[-1]).lstrip("?"))
            lost = any(str(sub).startswith("?") for sub in subs)
            _refuse(j, prop, comp, name, lost, name,
                    "the saved pattern instance no longer exists", key0)
            if not lost and "origin" in data:
                _remember_missing(j, index, key0, data, False)
            continue
        if back is not None:
            target, shape = _part_shape(comp)
            if _set_followed(j, prop, comp, key0, shape, target, -1, pr._hash(shape), back,
                             " (the part changed while the assembly was closed)"):
                _CIDX[key0] = _saved_digits(j, index)[2]
                continue
        # (r8, K2) FreeCAD may lose only the face ("?Face12") of a copy a later pocket changed, and keep the
        # vertex number, which now names the copy that took the gone copy's number: judged by what is left
        kept = [x for x in subs if not str(x).startswith("?")]
        if not kept:
            continue
        if len(kept) < len(subs):
            subs = [kept[-1], kept[-1]]
            ref = (comp, subs)
        name = pr._short(subs[-1] if len(subs) > 1 else subs[0])
        if "." in name or name[:4] not in ("Face", "Edge", "Vert"):
            continue
        target, shape = _part_shape(comp)
        if shape is None:
            continue
        try:
            saved = getattr(j, "Placement%d" % (index + 1))
            now = j.Proxy.findPlacement(j, ref, index)
        except Exception as error:
            _fw_log("asmpersist.py:saved_jcs", error)
            continue
        tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-5
        if (now.Base - saved.Base).Length <= tol:
            continue
        info, cname = None, name
        # (r7) also after later features; (r8, K2) a later chamfer/fillet/draft moves the rim's vertex off the
        # pattern's own one: the ref's other element (its face or edge) then tells whether it is on a copy
        for cand in [name] + [pr._short(x) for x in subs if pr._short(x) != name]:
            if "." in cand or cand[:4] not in ("Face", "Edge", "Vert"):
                continue
            info = pr.copy_info(shape, cand, None, target)
            if info is not None:
                cname = cand
                break
        if info is None:
            continue        # not on a pattern copy: FreeCAD's follow stands (as before r4)
        if _saved_count(j, index) == info[1]:
            continue        # (F12 r5) same number of copies as when saved: copies keep their numbers, so the
                            # name still names the copy the mate was on; only the copy moved: it follows
        key = (j.Document.Name, j.Name, prop)
        kept_rec = _stock_kept_copy(j, index, prop, subs, shape, target, now.Base - saved.Base)
        if kept_rec is not None:
            # (0.5.5) FreeCAD's rename at load is the same pattern copy (same history name): the mate follows it,
            # the way SOLIDWORKS keeps a mate on its pattern instance
            _CIDX[key] = kept_rec
            _MEMO.pop(key, None)
            _MAPS.pop(key, None)
            App.Console.PrintLog("FreeCAD: mate %s: follows its pattern copy (the part changed while the assembly "
                                 "was closed)\n" % j.Label)
            continue
        if _saved_count_jcs(j, index) == info[1]:
            # (F12 post-release) same count as saved with this JCS, but FreeCAD renamed the elements while it loaded
            # the part (a later feature renumbered them): the saved copy record finds the same copy again
            back = _from_ranks(j, prop, shape, target)
            if back is not None:
                try:
                    _setting.append(1)
                    try:
                        setattr(j, prop, (comp, list(back)))
                    finally:
                        _setting.pop()
                    bname = pr._short(back[-1])
                    _MEMO.pop(key, None)
                    _learn_map(key, shape, bname, list(back), target)
                    App.Console.PrintLog("FreeCAD: mate %s: reference found again on the same pattern copy (%s)\n"
                                         % (j.Label, ", ".join(back)))
                    continue
                except Exception as error:
                    App.Console.PrintLog("FreeCAD: mate reference %s: %s\n" % (j.Label, error))
        # the copy it was on: where the saved JCS says, with the birth the name has now (copies are named by number)
        went = (info[0], info[1], pr._middle(shape, cname) + (saved.Base - now.Base), info[3])
        try:
            lr.gone_at(went[3], went[2], max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4, target.Document.Name)
        except Exception as _fw_err:
            _fw_log("asmpersist.py:saved_gone_at", _fw_err)
        _GONE[key] = (went, target.Document.Name, list(subs))
        _backto_learn(key, went, j, index, shape, subs, cname, saved.Base - now.Base, target)
        _MEMO.pop(key, None)
        _MAPS.pop(key, None)
        _COPIES[key] = info
        _refuse(j, prop, comp, name, False, name,
                "the part changed while the assembly was closed: the pattern copy the mate was on is not where "
                "the mate was saved", key)


def _hist_key(text):
    """A history name compared across saves. FreeCAD's string-hasher id numbers (":H71e", ":H-71e") change when a
    file is saved again, so each id is replaced by its order of first use in the name, keeping its sign. The ids
    are often the only thing that tells two elements apart (a pattern's original top face "H-824,F;H824,F;H825"
    and a plate side face "H823,F;H824,F;H825" differ only there), so they can't simply be left out: equal ids
    and signs must stay equal, and different ones different (review of r3, F1). Key "2|..." = this form; a
    record without it is not trusted (follows r2)."""
    import re
    h = _hist(text)
    if not h:
        return None
    seen = {}

    def tok(m):
        sign, num = m.group(1), m.group(2)
        seen.setdefault(num, len(seen))
        return "H%s%d" % (sign, seen[num])
    return "2|" + re.sub(r"H(-?)([0-9a-f]+)", tok, h)


def _hist(text):
    """A history name as saved in a shadow (";<history>.<Element>") or as the shape gives it, compared bare."""
    if not text:
        return None
    t = str(text)
    head, dot, tail = t.rpartition(".")
    if dot and tail[:4] in ("Face", "Edge", "Vert") and tail.lstrip("FacedgVrtx").isdigit():
        t = head
    return t.lstrip(";") or None


def _one_row_only(f):
    """(0.5.5) A Linear pattern whose second direction was never set up: one row of copies, and its second-direction
    settings at FreeCAD's defaults (the dialog fills Direction2 by itself; only the count and spacing tell use)."""
    try:
        if int(getattr(f, "Occurrences2", 1) or 1) != 1:
            return False
        if abs(float(getattr(f, "Length2", 100.0)) - 100.0) > 1e-9 or abs(float(getattr(f, "Offset2", 10.0)) - 10.0) > 1e-9:
            return False
        if str(getattr(f, "Mode2", "Extent")) != "Extent" or bool(getattr(f, "Reversed2", False)):
            return False
        if any(abs(float(x)) > 1e-12 for x in (getattr(f, "SpacingPattern2", []) or [])):
            return False
        if any(float(x) not in (0.0, -1.0) for x in (getattr(f, "Spacings2", []) or [])):
            return False
        return True
    except Exception as _fw_err:
        _fw_log("asmpersist.py:one_row_only", _fw_err)
        return False


def _stock_kept_copy(j, index, prop, subs, shape, target, moved=None):
    """(0.5.5, SOLIDWORKS instance rule) An assembly last saved by stock FreeCAD (no copy record of FreeWorks, or a
    stale one) whose part changed while it was closed: FreeCAD renamed the reference while it loaded. The rename
    stands, and the mate follows its copy, only where it is proven to be the same pattern copy: every element now
    named has exactly the history name saved with the reference (the copy number is part of that name), on a
    one-direction PartDesign Linear or Polar pattern with one original (copy numbers there are SOLIDWORKS instance
    numbers; MultiTransform and two-direction patterns renumber), and the element's copy is told by its name (not
    a fused rim). Returns the copy record, or None (the mate stays refused)."""
    pr = _pr()
    if pr is None or not getattr(pr, "follow_on", lambda: False)():
        return None
    shadows = _file_subs(j, prop, shadows=True)
    if not shadows or len(shadows) != len(subs):
        return None
    rec = None
    for sub, shadow in zip(subs, shadows):
        if str(sub).startswith("?"):
            return None
        want = _hist(shadow)
        name = pr._short(sub)
        if want is None or "." in name:
            return None
        if _hist(pr._mapped(shape, name)) != want:
            return None
        if name[:4] in ("Face", "Edge"):
            r = pr.copy_digits(target, shape, name)
            if r is None:
                return None
            f = target.Document.getObject(r[0]) if target is not None else None
            rad = tuple(r[2] or ())
            if f is None or f.TypeId not in ("PartDesign::LinearPattern", "PartDesign::PolarPattern") \
                    or not rad or any(x != 1 for x in rad[:-1]):
                return None         # a second direction in use: copies renumber across rows
            if f.TypeId == "PartDesign::LinearPattern" and not _one_row_only(f):
                return None         # second-direction settings were changed: it may have had more rows when the
                                    # assembly was saved, and copy numbers count across rows
            if f.TypeId == "PartDesign::LinearPattern" and moved is not None and r[1] >= 1:
                # one row only: the copy moved along the pattern's own line, never across it (a second direction
                # used when the assembly was saved would put the copy of that number in another row)
                orig = pr.follow_digits((r[0], 0) + tuple(r[2:]), target, shape, name)
                if not orig or orig == "gone":
                    return None
                try:
                    d = pr._middle(shape, name) - pr._middle(shape, pr._short(orig))
                except Exception:
                    return None
                tol = max(shape.BoundBox.DiagonalLength, 1.0) * 1e-5
                if d.Length < tol or moved.cross(d).Length / d.Length > tol * 10:
                    return None
            if rec is not None and (rec[0], rec[1]) != (r[0], r[1]):
                return None
            rec = r
    return rec


COUNTS = "FwCopyCounts"     # (F12 r5) hidden on a joint: [count1, count2, print1, print2, (N2) jcs1, jcs2]: copies in the family of
                            # Reference1/2 at save (0 = none), and (r6) a print of the Placement1/2 saved with them


def _ref_names(j, index):
    """(review r6r9, R1) the short element names the mate's reference names now ("?" dropped), sorted"""
    pr = _pr()
    ref = getattr(j, "Reference%d" % (index + 1), None)
    if pr is None or not ref or not ref[1]:
        return ""
    return "|".join(sorted({pr._short(str(x).lstrip("?")) for x in ref[1]}))


def _jcs_print(plc, names=""):
    """(F12 r6, review S1) a short print of a saved JCS: the count is trusted only while the joint's saved
    Placement is still the one it was written with (stock FreeCAD and older FreeWorks keep the property but
    never update it)."""
    import zlib
    b, q = plc.Base, plc.Rotation.Q
    text = ",".join("%.4f" % round(v, 4) + "" for v in (b.x, b.y, b.z)) + ";" + \
        ",".join("%.6f" % round(v, 6) for v in q)
    text = text.replace("-0.0000", "0.0000").replace("-0.000000", "0.000000")
    if names:
        text += "#" + names     # (review r6r9, R1) a re-pick onto another copy at the same spot keeps the JCS
    return zlib.crc32(text.encode()) & 0x7FFFFFFF


def _saved_count(j, index):
    try:
        counts = list(getattr(j, COUNTS))
        if len(counts) < 4 or index > 1:
            return None         # r5 files (no print): not proven, the r4 rule
        if int(counts[2 + index]) != _jcs_print(getattr(j, "Placement%d" % (index + 1)), _ref_names(j, index)):
            return None         # saved again by something that does not keep the count: stale
        return int(counts[index]) if int(counts[index]) >= 2 else None
    except Exception:
        return None


def _copy_counts(j):
    pr = _pr()
    out = []
    for prop in ("Reference1", "Reference2"):
        n = 0
        ref = getattr(j, prop, None)
        if pr is not None and ref and ref[1] and not _lost(ref):
            subs = list(ref[1])
            target, shape = _part_shape(ref[0])
            # (r6 on r8) as the load check judges it: the owner's pattern features (a later feature after the
            # pattern, r7) and the ref's other element when its vertex was moved by a chamfer/fillet (r8, K2)
            names = [pr._short(x) for x in reversed(subs)]
            for name in [x for i, x in enumerate(names) if x not in names[:i]]:
                if shape is None or "." in name or name[:4] not in ("Face", "Edge", "Vert"):
                    continue
                try:
                    info = pr.copy_info(shape, name, None, target)
                except Exception:
                    info = None
                if info is not None:
                    n = info[1]
                    break
        out.append(n)
    for index in (0, 1):
        try:
            out.append(_jcs_print(getattr(j, "Placement%d" % (index + 1)), _ref_names(j, index)) if out[index] else 0)
        except Exception:
            out.append(0)
    for index in (0, 1):
        # (F12 N2) a second print of the JCS alone: FreeCAD renames a mate's elements while it loads a changed
        # part, so the names print can't be checked after a count change; this one tells the count was written
        # with this saved JCS (a come-back puts the mate back exactly there, nothing moves)
        try:
            out.append(_jcs_print(getattr(j, "Placement%d" % (index + 1))) if out[index] else 0)
        except Exception:
            out.append(0)
    return out


def _saved_count_jcs(j, index):
    """(F12 N2) The copy count saved with the mate when the saved JCS is still the one it was written with
    (element names not checked: see _copy_counts), else None. Only for a come-back to the saved spot."""
    try:
        counts = list(getattr(j, COUNTS))
        if len(counts) < 6 or index > 1:
            return None
        if int(counts[4 + index]) != _jcs_print(getattr(j, "Placement%d" % (index + 1))):
            return None
        return int(counts[index]) if int(counts[index]) >= 2 else None
    except Exception:
        return None


RANKS = "FwCopyRanks"       # (F12 post-release) hidden on a joint: per Reference1/2 "jcs~last name~record|record" (persistrefs
                            # copy_record of each element of the reference), written at save with FwCopyCounts


def _rank_text(j, index):
    pr = _pr()
    ref = getattr(j, "Reference%d" % (index + 1), None)
    if pr is None or not hasattr(pr, "copy_record") or not ref or not ref[1] or _lost(ref):
        return ""
    target, shape = _part_shape(ref[0])
    if shape is None:
        return ""
    recs, cache = [], {}
    for x in ref[1]:
        short = pr._short(x)
        if "." in short or short[:4] not in ("Face", "Edge", "Vert"):
            return ""
        r = pr.copy_record(target, shape, short, cache)
        if r is None:
            return ""
        recs.append(r)
    try:
        jcs = _jcs_print(getattr(j, "Placement%d" % (index + 1)))
    except Exception:
        return ""
    return "%d~%s~%s" % (jcs, "|".join(pr._short(x) for x in ref[1]), "|".join(recs))


def _file_subs(j, prop, shadows=False):
    """The element names the reference had when its assembly file was saved (FreeCAD renames them while it loads
    a changed part), read from the file itself; None when not readable. (0.5.5) shadows=True: their saved history
    names instead (None for a sub saved without one)."""
    try:
        import zipfile
        import xml.etree.ElementTree as ET
        path = j.Document.FileName
        if not path:
            return None
        with zipfile.ZipFile(path) as z:
            root = ET.fromstring(z.read("Document.xml"))
        data = root.find("ObjectData")
        for o in data.findall("Object"):
            if o.get("name") != j.Name:
                continue
            for p in o.iter("Property"):
                if p.get("name") == prop:
                    x = p.find("XLink")
                    if x is None:
                        x = p.find("LinkSub")
                    if x is None:
                        return None
                    if shadows:
                        return [s.get("shadow") for s in x.findall("Sub")]
                    return [s.get("value") for s in x.findall("Sub")]
        return None
    except Exception as _fw_err:
        _fw_log("asmpersist.py:file_subs", _fw_err)
        return None


def _from_ranks(j, prop, shape, target):
    """(F12 post-release) The reference's elements again when FreeCAD lost all their names at load (a later
    feature's cut on a moved copy renumbers everything) but the pattern only changed its spacing: the saved record
    must go with this saved JCS and the lost last name, and each element must be found again unambiguously on the
    same copy (persistrefs.copy_from_record). Else None: the mate stays lost (visible)."""
    pr = _pr()
    try:
        if pr is None or not hasattr(pr, "copy_from_record") or RANKS not in j.PropertiesList:
            return None
        index = 0 if prop == "Reference1" else 1
        texts = list(getattr(j, RANKS))
        if len(texts) <= index or not texts[index]:
            return None
        jcs, names, recs = texts[index].split("~", 2)
        if int(jcs) != _jcs_print(getattr(j, "Placement%d" % (index + 1))):
            return None             # saved again by something that does not keep the record: stale
        if _file_subs(j, prop) != names.split("|"):
            return None             # the file holds another pick (picked anew by stock tools, then saved): stale
        cache, out = {}, []
        for rec in recs.split("|"):
            name = pr.copy_from_record(target, shape, rec, cache)
            if name is None:
                return None
            out.append(name)
        if not out or len(set(out)) != len(out):
            return None
        # the elements found must still meet (a face and its vertex): one copy, not two
        if len(out) == 2 and out[0][:4] != out[1][:4]:
            a, b = shape.getElement(out[0]), shape.getElement(out[1])
            if a.distToShape(b)[0] > 1e-7:
                return None
        return out
    except Exception as _fw_err:
        _fw_log("asmpersist.py:from_ranks", _fw_err)
        return None


DIGITS = "FwCopyDigits"     # (0.5.5) hidden on a joint: per Reference1/2 a JSON {"jcs", "names", "recs"}: the copy
                            # digits (persistrefs.copy_digits) of each element, the JCS and names they were saved with


_REMOVED = {}


def _mate_source(j, index, recs):
    """Only a face and vertex on the same two-direction, single-seed body tip."""
    comp = getattr(j, "Reference%d" % (index + 1))[0]
    body, _ = _part_shape(comp)
    if (body is None or body.TypeId != "PartDesign::Body" or body.Document is j.Document
            or hasattr(j, "FwNativeMateSupport") or getattr(j, "Detach%d" % (index + 1), False)):
        return None
    pattern = body.Tip
    if (pattern is None or pattern.TypeId != "PartDesign::LinearPattern" or len(pattern.Originals) != 1
            or len(recs) != 2 or any(not r or len(r) != 8 or r[0] != pattern.Name or len(r[2]) != 2 for r in recs)
            or recs[0][:4] != recs[1][:4]
            or pattern.Originals[0].Document is not body.Document or comp.Document is not j.Document):
        return None
    objects = (j, comp, body, pattern, pattern.Originals[0])
    if not all(o.ID > 0 and o.Document.Uid and str(o.Document.Uid).strip("0-{}") for o in objects):
        return None
    return [index, [[str(o.Document.Uid), o.Name, o.ID, o.TypeId] for o in objects]], objects


def _remember_missing(j, index, key, data, reopening):
    """Carry only a freshly proven removal, never an arbitrary missing selection."""
    try:
        ref = getattr(j, key[2])
        lost = list(ref[1])
        names, recs = data["names"], data["recs"]
        source = _mate_source(j, index, recs)
        if (not source or data.get("origin") != source[0] or len(names) != 2
                or not names[0].startswith("Face") or not names[1].startswith("Vertex")
                or len(lost) != 2 or not all(s.startswith("?") for s in lost)
                or data["jcs"] != _jcs_print(getattr(j, "Placement%d" % (index + 1)))
                or _file_subs(j, key[2]) != (lost if reopening else names)
                or (reopening and data.get("lost") != lost)):
            return
        _REMOVED[key] = (source[1], dict(data, lost=lost), source[1][2].Document.Name)
    except Exception as error:
        _fw_log("asmpersist.py:removed source", error)


def _missing_record(j, index, key):
    if key not in _REMOVED:
        return None
    try:
        import json
        objects, data, _ = _REMOVED[key]
        stored = json.loads(getattr(j, DIGITS)[index])
        if stored.get("missing", dict(stored, lost=data["lost"])) != data:
            return None
        source = _mate_source(j, index, data["recs"])
        if (source and source[0] == data["origin"] and all(a is b for a, b in zip(source[1], objects))
                and data["jcs"] == _jcs_print(getattr(j, "Placement%d" % (index + 1)))
                and list(getattr(j, key[2])[1]) == data["lost"]):
            return data
    except Exception as error:
        _fw_log("asmpersist.py:removed identity", error)
    return None


def _restore_removed(j, index, key, comp, shape, target, g):
    import json
    data = _missing_record(j, index, key)
    pr = _pr()
    if not data or not pr.follow_on() or not target.isValid() or not target.Tip.isValid():
        return 0
    recs = data["recs"]
    if any(pr.digits_changed(r, target) for r in recs):
        return 0
    new = _digits_follow(recs, data["names"], shape, target, force=True)
    if not new or new == "gone":
        return 0
    saved = getattr(j, "Placement%d" % (index + 1))
    now = j.Proxy.findPlacement(j, (comp, new), index)
    if ((now.Base - saved.Base).Length > 1e-7 or not now.Rotation.isSame(saved.Rotation, 1e-7)
            or not all(data.get("hist") or [None])
            or [_hist_key(pr._mapped(shape, pr._short(s))) for s in new] != data["hist"]):
        return 0
    cache = {}
    actual = [pr.copy_digits(target, shape, pr._short(s), cache) for s in new]
    if json.loads(json.dumps(actual)) != recs:
        return 0
    if _set_followed(j, key[2], comp, key, shape, target, g, pr._hash(shape), new, ""):
        _CIDX[key] = recs
        _REMOVED.pop(key, None)
        return 1
    return 0


def _missing_text(j, index):
    import json
    key = (j.Document.Name, j.Name, "Reference%d" % (index + 1))
    data = _missing_record(j, index, key)
    return json.dumps({"missing": data}) if data else ""


def _digits_text(j, index):
    import json
    pr = _pr()
    ref = getattr(j, "Reference%d" % (index + 1), None)
    if pr is None or not hasattr(pr, "copy_digits") or not ref or not ref[1] or _lost(ref):
        return ""
    target, shape = _part_shape(ref[0])
    if shape is None:
        return ""
    key = (j.Document.Name, j.Name, "Reference%d" % (index + 1))
    recs = _CIDX.get(key)
    if recs is None or _SUBS.get(key) != list(ref[1]):
        recs = [pr.copy_digits(target, shape, pr._short(str(x)), {}) for x in ref[1]]
    if not any(r is not None for r in recs):
        return ""
    try:
        jcs = _jcs_print(getattr(j, "Placement%d" % (index + 1)))
    except Exception:
        return ""
    # (multi-row) the history names the subs have now, without FreeCAD's id numbers: an assembly saved again by stock
    # FreeCAD keeps them as long as nobody picked another element (FreeCAD renames by them)
    hist = [_hist_key(pr._mapped(shape, pr._short(str(x)))) for x in ref[1]]
    data = {"jcs": jcs, "names": [str(x) for x in ref[1]], "recs": recs, "hist": hist}
    try:
        source = _mate_source(j, index, recs)
        if source:
            data["origin"] = source[0]
    except Exception as error:
        _fw_log("asmpersist.py:save origin", error)
    return json.dumps(data)


def _saved_digits(j, index):
    """(jcs print, names, recs) saved with the joint, or None"""
    import json
    try:
        texts = list(getattr(j, DIGITS))
        if len(texts) <= index or not texts[index]:
            return None
        d = json.loads(texts[index])
        return int(d["jcs"]), list(d["names"]), list(d["recs"]), list(d.get("hist") or [])
    except Exception:
        return None


def _from_digits(j, index, prop, comp):
    """(0.5.5, limit 2) The part's pattern changed while the assembly was closed: the copy the mate was saved on,
    by its copy digits (SOLIDWORKS). The record must go with this saved JCS and the names in the file (else stale:
    saved again by something that does not keep it). New subs, "gone", or None (older rules)."""
    try:
        if DIGITS not in j.PropertiesList:
            return None
        sd = _saved_digits(j, index)
        if sd is None:
            return None
        jcs, names, recs, hist = sd
        fresh = jcs == _jcs_print(getattr(j, "Placement%d" % (index + 1))) and _file_subs(j, prop) == names
        if not fresh:
            # (multi-row) saved again by stock FreeCAD since: the record still holds when the reference was not
            # picked again, i.e. the history names saved in the file are the ones FreeWorks saved (stock FreeCAD
            # only renamed by them, even onto another copy when rows were renumbered: the copy digits undo that)
            shadows = _file_subs(j, prop, shadows=True)
            if not hist or not shadows or len(shadows) != len(hist) or len(recs) != len(hist) \
                    or any(h is None for h in hist) or [_hist_key(x) for x in shadows] != hist:
                return None
            names = _file_subs(j, prop) or names
        target, shape = _part_shape(comp)
        if shape is None:
            return None
        return _digits_follow(recs, names, shape, target, force=not fresh)
    except Exception as _fw_err:
        _fw_log("asmpersist.py:from_digits", _fw_err)
        return None


def _store_copy_counts(doc):
    """(F12 r5) Saving an assembly: each mate on a pattern copy keeps how many copies its pattern had, so that
    on the next open a copy that only moved (same count, the part edited while the assembly was closed) can
    follow, while a changed count still refuses (_check_saved_jcs). Written only into joints on a copy (or
    that had one), so other assemblies save as before."""
    for j in doc.Objects:
        if not (hasattr(j, "Reference1") and hasattr(j, "JointType")):
            continue
        counts = _copy_counts(j)
        has = COUNTS in j.PropertiesList
        if not has and not any(counts[:2]):
            continue
        if not has:
            j.addProperty("App::PropertyIntegerList", COUNTS, "FreeWorks",
                          "Pattern copies under Reference1/2 when saved, and a print of the JCS they go with (F12)")
            j.setPropertyStatus(COUNTS, ["Hidden", "Output", "NoRecompute"])
        if list(getattr(j, COUNTS)) != counts:
            setattr(j, COUNTS, counts)
        ranks = [_rank_text(j, 0) if counts[0] else "", _rank_text(j, 1) if counts[1] else ""]
        if RANKS not in j.PropertiesList:
            if not any(ranks):
                continue
            j.addProperty("App::PropertyStringList", RANKS, "FreeWorks",
                          "Which pattern copy Reference1/2 were on when saved (F12)")
            j.setPropertyStatus(RANKS, ["Hidden", "Output", "NoRecompute"])
        if list(getattr(j, RANKS)) != ranks:
            setattr(j, RANKS, ranks)
        digits = [_digits_text(j, i) if counts[i] else _missing_text(j, i) for i in (0, 1)]
        if DIGITS not in j.PropertiesList:
            if not any(digits):
                continue
            j.addProperty("App::PropertyStringList", DIGITS, "FreeWorks",
                          "Which pattern copy Reference1/2 were on when saved, by copy number in each direction (0.6.0)")
            j.setPropertyStatus(DIGITS, ["Hidden", "Output", "NoRecompute"])
        if list(getattr(j, DIGITS)) != digits:
            setattr(j, DIGITS, digits)


def learn_now():
    """Learn the joints restored from files now (tests, scripts without an event loop)."""
    _learn_pending(0)


def _lost(ref):
    return bool(ref) and any(str(x).startswith("?") for x in ref[1])


def _catch_lost():
    """FreeCAD renames a mate's reference to "?Face51" when a part's new shape loses the face's
    history, and runs the mate at once ("Broken link in: Reference2" in the Report view). The mate
    goes back on its face first, as SolidWorks' mate keeps its face, and runs on that."""
    import JointObject
    cls = JointObject.Joint
    from . import fcupdate
    if getattr(cls, "_fw_lost", False) or not fcupdate.fits("Mates find a lost face again"):
        return
    original = cls.onChanged

    def onChanged(self, joint, prop):
        if prop in ("Reference1", "Reference2") and (_MEMO or hasattr(joint, "FwNativeMateSupport")):
            try:
                if _lost(getattr(joint, prop, None)):
                    keep_joint(joint, force=True)
                    if not _lost(getattr(joint, prop, None)):
                        return      # set again on its face: that change ran the mate
            except Exception as error:
                App.Console.PrintLog("FreeCAD: mate references: %s\n" % error)
        return original(self, joint, prop)
    cls.onChanged = onChanged
    cls._fw_lost = True


def install_observer():
    if not _watch:
        observer = _Watch()
        _watch.append(observer)
        App.addDocumentObserver(observer)
        for doc in App.listDocuments().values():
            observer.slotChangedDocument(doc, "Meta")


def install():
    install_observer()
    try:
        _catch_lost()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: mate references: %s\n" % error)


def forget_key(k):
    """What is known of one reference: (document, mate, property)."""
    for d in (_MEMO, _MAPS, _COPIES, _SUBS, _CIDX, _REMOVED):
        d.pop(k, None)
    g = _GONE.pop(k, None)
    if g is not None and _lr() is not None:
        _lr().back(g[0][3], g[1])


def matched(joint, prop):
    """An assembly cut or hole gave the part under a mate another shape and found the picked element in it by its
    geometry (asmfeature): what is known of the reference is of the shape before, and is learned anew."""
    from . import asmtrail
    key = (joint.Document.Name, joint.Name, prop)
    if _lost(getattr(joint, prop, None)):
        return
    forget_key(key)
    asmtrail._BACK.discard(key)
    asmtrail.relearn(key)


def forget(joint=None):
    from . import asmtrail
    asmtrail.forget(joint)
    for key in list(_REMOVED):
        if joint is None or key[:2] == (joint.Document.Name, joint.Name):
            _REMOVED.pop(key, None)
    if joint is None:
        _MEMO.clear()
        _MAPS.clear()
        return
    for k in [k for k in _MEMO if k[1] == joint.Name and k[0] == joint.Document.Name]:
        forget_key(k)
