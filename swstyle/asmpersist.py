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
    return sum(keep_joint(j) for j in list(ac.joint_items(asm)))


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


def _learn_map(key, shape, name, subs=None, owner=None):
    lr = _lr()
    _MAPS[key] = lr.mapped(shape, name) if lr is not None else None
    _learn_copy(key, shape, name, owner)
    if subs is not None:
        _SUBS[key] = list(subs)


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
    from . import asmgen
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
        if "." in name or name[:4] not in ("Face", "Edge", "Vert"):
            continue        # a path into a subassembly: FreeCAD follows it by name
        target = getattr(comp, "LinkedObject", None)
        if target is None:
            continue
        key = (doc.Name, j.Name, prop)
        memo = _MEMO.get(key)
        g = asmgen.gen(target.Document)
        if not force and not lost and memo is not None and g >= 0 and memo[0] == g and memo[3] == name:
            continue        # the part did not change since
        target, shape = _part_shape(comp)
        if shape is None:
            continue
        h = pr._hash(shape)
        if not lost and memo is not None and memo[1] == h and memo[3] == name:
            _MEMO[key] = (g, h, memo[2], name)
            continue
        now = pr.signature(shape, name)
        lr = _lr()
        if lost and key in _GONE and lr is not None:
            # (F12 r3, G2) the gone copy is back (count changed back): the reference as learned names it again
            went, pdoc, old = _GONE[key]
            back = None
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
            if back is not None:
                try:
                    _setting.append(1)
                    try:
                        setattr(j, prop, (comp, list(back)))
                    finally:
                        _setting.pop()
                    _GONE.pop(key, None)
                    lr.back(went[3], pdoc)
                    _MEMO[key] = (g, h, pr.signature(shape, pr._short(back[-1])), pr._short(back[-1]))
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
        if lr is not None and now is not None and lr.same(old_map, shape, name) is False:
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
        if new and lr is not None and not lr.allow(old_map, shape, new, agreed and new == name,
                                                   "asmpersist", j.Label, prop, name):
            # 1096: not the same element (or no history to prove it): never a look-alike
            n += _refuse(j, prop, comp, name, lost, new, "another element", key)
            continue
        if new is None and not lost and now is not None and lr is not None \
                and lr.same(old_map, shape, name) is False:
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

    def slotRecomputedDocument(self, doc):
        if _PENDING and not _timer:
            _schedule_pending()     # (F12 r4, G4) joints still waiting to be learned after a load

    def slotDeletedDocument(self, doc):
        self._native_grids.discard(doc.Name)
        # (F12b, H1) copy marks of a closed assembly or part must not reach a later document of that name
        for k in [k for k in _COPIES if k[0] == doc.Name]:
            _COPIES.pop(k, None)
        for k in [k for k, g in _GONE.items() if k[0] == doc.Name or g[1] == doc.Name]:
            g = _GONE.pop(k)
            if _lr() is not None:
                _lr().back(g[0][3], g[1])

    def slotChangedObject(self, obj, prop):
        if prop in ("Reference1", "Reference2") and hasattr(obj, "JointType"):
            _learn_on_set(obj, prop)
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
        if not _MEMO and (obj.TypeId != "PartDesign::Body" or obj.Document.Name not in self._native_grids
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
        except Exception as error:
            App.Console.PrintLog("FreeCAD: mate references: %s\n" % error)


_watch = []


def _any_rebuilding():
    try:
        from . import asmgen
        return any(asmgen.recomputing(d) for d in App.listDocuments().values())
    except Exception:
        return True


def _learn_on_set(joint, prop):
    """(F12 r3, review G1) Learn a mate reference when it is set, not first at a solve: a mate made with
    stock Assembly tools, or opened from a file, is then known before its part changes. A reference set while a
    document rebuilds (FreeCAD renaming it) or by asmpersist itself is not a new pick."""
    if _setting:
        return
    try:
        doc = joint.Document
        if App.isRestoring() or getattr(doc, "Restoring", False):
            _PENDING.add((doc.Name, joint.Name))
            _schedule_pending()
            return
        if _any_rebuilding() or _lost(getattr(joint, prop, None)):
            return
        if getattr(doc, "Transacting", False):
            return      # (F12 r4, N1) Undo/Redo puts an older reference back: not a pick; keep_joint checks it
        key = (doc.Name, joint.Name, prop)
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
        if App.isRestoring() or getattr(doc, "Restoring", False) or _any_rebuilding():
            wait = True
            continue
        try:
            _check_saved_jcs(j)
            keep_joint(j)
        except Exception as error:
            _fw_log("asmpersist.py:learn_pending", error)
        _PENDING.discard((dn, jn))
    if wait and tries > 0:
        # (F12 r4, G4) keep waiting while documents load or rebuild (about 5 min); slotRecomputedDocument also
        # learns what is still pending
        try:
            from PySide import QtCore
            _timer.append(1)
            QtCore.QTimer.singleShot(100, lambda: _learn_pending(tries - 1))
        except Exception:
            _timer.clear()


def _check_saved_jcs(j):
    """(F12 r4, review G3) A part edited and saved while its assembly was closed: FreeCAD renames the mate's
    reference while the assembly loads, before anything of FreeWorks runs, so the reference may already name
    another pattern copy. The joint's saved Placement1/2 still holds where its element was. Where that is not
    where the named element is now, and the element is a pattern copy, the copy the mate was on is not proven:
    the mate shows the missing reference (Report line) instead of being learned. Elements that are not pattern
    copies follow as before (a hole moved while the assembly was closed)."""
    pr, lr = _pr(), _lr()
    if pr is None or lr is None or not hasattr(getattr(j, "Proxy", None), "findPlacement"):
        return
    for index, prop in enumerate(("Reference1", "Reference2")):
        ref = getattr(j, prop, None)
        if not ref or not ref[1] or getattr(j, "Detach%d" % (index + 1), False):
            continue
        comp, subs = ref[0], list(ref[1])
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
        key = (j.Document.Name, j.Name, prop)
        # the copy it was on: where the saved JCS says, with the birth the name has now (copies are named by number)
        went = (info[0], info[1], pr._middle(shape, cname) + (saved.Base - now.Base), info[3])
        try:
            lr.gone_at(went[3], went[2], max(shape.BoundBox.DiagonalLength, 1.0) * 1e-4, target.Document.Name)
        except Exception as _fw_err:
            _fw_log("asmpersist.py:saved_gone_at", _fw_err)
        _GONE[key] = (went, target.Document.Name, list(subs))
        _MEMO.pop(key, None)
        _MAPS.pop(key, None)
        _COPIES[key] = info
        _refuse(j, prop, comp, name, False, name,
                "the part changed while the assembly was closed: the pattern copy the mate was on is not where "
                "the mate was saved", key)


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
    if getattr(cls, "_fw_lost", False):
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


def forget(joint=None):
    if joint is None:
        _MEMO.clear()
        _MAPS.clear()
        return
    for k in [k for k in _MEMO if k[1] == joint.Name and k[0] == joint.Document.Name]:
        _MEMO.pop(k, None)
        _MAPS.pop(k, None)
        _COPIES.pop(k, None)
        _SUBS.pop(k, None)
        g = _GONE.pop(k, None)
        if g is not None and _lr() is not None:
            _lr().back(g[0][3], g[1])
