# SPDX-License-Identifier: LGPL-2.1-or-later
"""Open Subassembly on a virtual subassembly ([Assem1^Top]): its own window, as SolidWorks opens it.

FreeCAD has one window per file and the virtual subassembly lives in the top assembly's file, so
the window is a temporary document that mirrors it: the same parts at the same places, the same
mates. What is done there (a component moved, added or deleted, a mate added, changed or deleted)
is written back to the virtual subassembly each time that window rebuilds, and the top assembly
follows, as SolidWorks applies a virtual component's edits to the assembly that holds it. The
window is not a file: closing it asks nothing (its work is already in the assembly; save that)."""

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
import FreeCADGui as Gui
from PySide import QtCore

from . import asmcfginst, asmcomp, asmfeature, asmsubcut
from . import asmcore as ac

OPEN = {}       # temporary document name -> {"top": doc name, "src": object name, "map": {tmp comp: src comp}, "key": ...}
_observer = []


def _plain(label):
    import re
    return re.sub(r"(<\d+>)\d{3}$", r"\1", label)


def window_of(link):
    src = link.LinkedObject
    for name, e in OPEN.items():
        if e["top"] == link.Document.Name and e["src"] == src.Name and name in App.listDocuments():
            return App.getDocument(name)
    return None


def _show_as(mine, other):
    """mine shows the part of other, in the same configuration. (Each has a copy of the part of its own for that: the one
    in the window's document is gone when the window is closed.)"""
    part, config = asmcfginst.source(other), asmcfginst.configuration(other)
    if asmcfginst.source(mine) is not part:
        asmfeature.show_part(mine, part)
    if asmcfginst.configuration(mine) != config:
        asmcfginst.set_configuration(mine, config, recompute=False)


def _look(c):
    """What a component looks like in its assembly: (shown, its own colour, see-through, its display, out of the BOM)."""
    from . import asmappearance, asminsert, asmmenu
    return (asmcomp.is_suppressed(c) or asmmenu.shown(c), asmappearance.own(c), asmmenu.transparent(c),
            getattr(c, asmcomp.DISPLAY_PROP, ""), asminsert.is_excluded(c))


def _give_look(c, look):
    from . import asmappearance, asminsert, asmmenu
    was = _look(c)
    if look[0] != was[0]:
        c.ViewObject.Visibility = look[0]
    if look[1] != was[1]:
        asmappearance.clear_colour(c) if look[1] is None else asmappearance.set_colour(c, look[1])
    if look[2] != was[2]:
        asmmenu.change_transparency(c)
        asmappearance.paint(c)
    if look[3] != was[3]:
        asmcomp.component_display(c, look[3])
    if look[4] != was[4]:
        asminsert.set_excluded(c, look[4])


def open_virtual(link):
    """The virtual subassembly in a window of its own; returns that document."""
    if not asmcomp.is_virtual_sub(link):
        return None
    have = window_of(link)
    if have is not None:
        Gui.setActiveDocument(have.Name)
        return have
    _install()
    src = link.LinkedObject
    top = link.Document
    label = src.Label
    try:
        tmp = App.newDocument(label.replace("^", "_").replace(" ", "_"), label, False, True)   # temporary: no save prompt
    except TypeError:
        tmp = App.newDocument(label.replace("^", "_").replace(" ", "_"))
        tmp.Label = label
    asm = ac.make_assembly(tmp)
    asm.Label = label
    mp = {}
    for c in ac.components(src):
        n = asm.newObject("App::Link", "Component")
        n.LinkedObject = asmcfginst.source(c)       # (c can link a copy of the part that only c has)
        n.Placement = c.Placement
        n.Label = _plain(c.Label)
        mp[n] = c
        _show_as(n, c)
    tmp.recompute()
    back = {v: k for k, v in mp.items()}
    fixed = ac.grounded(src)
    for c in ac.components(src):
        if c in fixed:
            ac.fix(asm, back[c])
    from . import asmremake
    was = asmremake.of(src, [c.Name for c in back])[0]
    asmremake.make(asm, was, asmremake.onto(back))
    for t, c in mp.items():     # the places the subassembly has, not where a solve put them
        t.Placement = c.Placement
        if asmcomp.is_suppressed(c):
            asmcomp.suppress(t, True)
        _give_look(t, _look(c))
    tmp.recompute()
    OPEN[tmp.Name] = {"top": top.Name, "src": src.Name, "map": {t.Name: c.Name for t, c in mp.items()},
                      "key": _key(asm), "looks": {t.Name: _look(t) for t in mp}}
    mine = _mates(asm)      # what each one is here, and which of the subassembly's it stands for
    OPEN[tmp.Name]["mates"] = {r["name"]: (mine[r["name"]], r["joint"]) for r in was if r["name"] in mine}
    try:
        from . import asmui
        Gui.setActiveDocument(tmp.Name)
        asmui.activate(asm)
    except Exception as _fw_err:
        _fw_log("asmvirtualwin.py:93", _fw_err)
    return tmp


def _mates(asm):
    """{name: all there is to the mate}, to see which one changed."""
    from . import asmremake
    out = {}
    for j in ac.mates(asm):
        rec = asmremake.read(j)
        out[rec["name"]] = repr(sorted((k, str(v)) for k, v in rec.items() if k not in ("doc", "joint", "name", "shapes")))
    return out


def _key(asm):
    return _mates(asm), sorted(c.Name for c in ac.grounded(asm))


def sync(tmp):
    """The window's assembly written back to its virtual subassembly; the top solves again. In a step of the top
    assembly's own: its earlier steps still name what is taken away here."""
    e = OPEN.get(tmp.Name)
    top = App.listDocuments().get(e["top"]) if e is not None else None
    if top is None or top.HasPendingTransaction or (_same_as_top(tmp, e) and _key(ac.assembly_of(tmp)) == e["key"]):
        return _sync(tmp)       # (a rebuild that changed nothing is no step)
    top.openTransaction("Edit Subassembly")
    try:
        return _sync(tmp)
    finally:
        top.commitTransaction()


def _kids(top, src):
    """[(subassembly component, its own link of one of the components in it)] of the top assembly, for the virtual one."""
    return [(o, k) for o in top.Objects if o.TypeId == "Assembly::AssemblyLink" and o.LinkedObject is src
            for k in getattr(o, "Group", []) or [] if k.TypeId == "App::Link" and asmsubcut.component(k) is not None]


def _sync(tmp):
    e = OPEN.get(tmp.Name)
    if e is None or e["top"] not in App.listDocuments():
        return False
    top = App.getDocument(e["top"])
    src = top.getObject(e["src"])
    asm = ac.assembly_of(tmp)
    if src is None or asm is None:
        return False
    mp = e["map"]
    comps = ac.components(asm)
    live = {c.Name for c in comps}
    in_view = {(h.Name, asmsubcut.component(k).Name): (k.Name, k.ViewObject.Visibility) for h, k in _kids(top, src)}
    # one that was deleted leaves the subassembly first: while it was still in it, FreeCAD made a new copy of it in the
    # top assembly for each one that went, and could end at once when it took the component itself away
    for s in [top.getObject(n) for t, n in mp.items() if t not in live]:
        if s is not None:
            src.removeObject(s)
    # FreeCAD keeps the subassembly component's copy of a deleted component: it goes too
    stay = set(ac.components(src))
    for holder in [o for o in top.Objects if o.TypeId == "Assembly::AssemblyLink" and o.LinkedObject is src]:
        for kid in list(getattr(holder, "Group", []) or []):
            if kid.TypeId == "App::Link" and asmsubcut.component(kid) not in stay:      # (a cut one links its cut body)
                try:
                    top.removeObject(kid.Name)
                except Exception as _fw_err:
                    _fw_log("asmvirtualwin.py:145", _fw_err)
    # components: deleted, added, moved
    for tname, sname in list(mp.items()):
        if tname not in live:
            s = top.getObject(sname)
            if s is not None:
                for j in [j for j in ac.mates(src) if any(getattr(j, p, None) and getattr(j, p)[0] is s
                                                         for p in ("Reference1", "Reference2"))]:
                    top.removeObject(j.Name)
                g = ac.grounded(src).get(s)
                if g is not None:
                    top.removeObject(g.Name)
                top.removeObject(sname)
            mp.pop(tname)
    for c in comps:
        s = top.getObject(mp.get(c.Name, "")) if c.Name in mp else None
        if s is None:
            s = src.newObject("App::Link", "Component")
            s.LinkedObject = asmcfginst.source(c)
            s.Label = c.Label
            mp[c.Name] = s.Name
            e["looks"].pop(c.Name, None)        # (one that Undo brought back)
        if not s.Placement.isSame(c.Placement, 1e-9):
            s.Placement = c.Placement
        _show_as(s, c)
    key = _key(asm)
    if key != e["key"]:
        to_src = {c: top.getObject(mp[c.Name]) for c in comps}
        _write_mates(asm, src, e, key[0], to_src)
        fixed, had = {to_src[c] for c in ac.grounded(asm)}, ac.grounded(src)
        for s in had:
            if s not in fixed:
                top.removeObject(had[s].Name)
        for s in fixed:
            if s not in had:
                ac.fix(src, s)
        for c in comps:
            to_src[c].Placement = c.Placement
        e["key"] = key
    seen = []
    for c in comps:
        s = top.getObject(mp[c.Name])
        turned = asmcomp.is_suppressed(s) != asmcomp.is_suppressed(c)
        if turned:
            asmcomp.suppress(s, asmcomp.is_suppressed(c), solve=False)
        look = _look(c)
        if turned or look != e["looks"].get(c.Name):
            e["looks"][c.Name] = look
            _give_look(s, look)
            if not asmcomp.is_suppressed(c):
                seen.append((s, look[0]))
    top.recompute()
    for holder, kid in _kids(top, src):     # (one with an assembly hole FreeCAD has made anew, in view)
        name, shown = in_view.get((holder.Name, asmsubcut.component(kid).Name), (kid.Name, True))
        if name != kid.Name and kid.ViewObject.Visibility != shown:
            kid.ViewObject.Visibility = shown
    for s, shown in seen:           # the top assembly has a switch of its own for each
        for kid in [k for o in top.Objects if o.TypeId == "Assembly::AssemblyLink" and o.LinkedObject is src
                    for k in o.Group if asmsubcut.component(k) is s]:
            asmcomp.mark_inside(kid, False)
            if not asmcomp.is_suppressed(kid):
                kid.ViewObject.Visibility = shown
    top_asm = ac.assembly_of(top)
    if top_asm is not None:
        ac.solve(top_asm)
        top.recompute()
    return True


def _write_mates(asm, src, e, now, to_src):
    """The mates changed, added or deleted in the window. The others are left alone in the subassembly: an equation that
    reads something in the top assembly's file is only there."""
    from . import asmremake
    top, had = src.Document, e["mates"]
    stay = {n for n, (what, joint) in had.items() if now.get(n) == what and top.getObject(joint) is not None}
    for n in list(stay):            # a range goes with the mate whose limits it sets
        host = (ac.limit_values(top.getObject(had[n][1])) or [None])[0]
        if host is not None and host.Name not in {had[m][1] for m in stay}:
            stay.discard(n)
    gone = [{"doc": top.Name, "joint": joint} for n, (_what, joint) in had.items() if n not in stay]
    recs = [r for r in asmremake.of(asm, [c.Name for c in to_src])[0] if r["name"] not in stay]
    asmremake.delete(gone)
    lost = asmremake.make(src, recs, asmremake.onto(to_src))
    asmremake.tell("Edit Subassembly", lost)
    made = {j.Label.split(" (")[0]: j.Name for j in ac.mates(src)}
    e["mates"] = {n: (what, made[n]) for n, what in now.items() if n in made}


def _same_as_top(tmp, e):
    top, asm = App.getDocument(e["top"]), ac.assembly_of(tmp)
    src = top.getObject(e["src"])
    if src is None or asm is None:
        return False
    pairs = [(c, top.getObject(e["map"].get(c.Name, ""))) for c in ac.components(asm)]
    return {s for _c, s in pairs} == set(ac.components(src)) and all(
        c.Placement.isSame(s.Placement, 1e-6) and asmcfginst.source(c) is asmcfginst.source(s)
        and asmcfginst.configuration(c) == asmcfginst.configuration(s) and _look(c) == _look(s)
        and asmcomp.is_suppressed(c) == asmcomp.is_suppressed(s) for c, s in pairs) \
        and {j.Name for j in ac.mates(src)} == {joint for _what, joint in e["mates"].values()}


def _follow_top(name):
    e = OPEN.get(name)
    if e is None or e["top"] not in App.listDocuments() or _same_as_top(App.getDocument(name), e):
        return
    top, front = App.getDocument(e["top"]), Gui.ActiveDocument
    front = front.Document.Name if front is not None else ""
    src = top.getObject(e["src"])
    App.closeDocument(name)
    link = next((o for o in top.Objects if src is not None and o.TypeId == "Assembly::AssemblyLink"
                 and o.LinkedObject is src and asmcomp.is_virtual_sub(o)), None)
    if link is not None:
        open_virtual(link)
    if front in App.listDocuments():
        Gui.setActiveDocument(front)


class _Watch:
    def slotChangedObject(self, obj, prop):
        """Hide and Show rebuild nothing."""
        name = obj.Document.Name if prop == "Visibility" and OPEN else ""
        if name in OPEN and not _busy and obj.Name in OPEN[name]["map"]:
            QtCore.QTimer.singleShot(0, lambda: name in OPEN and not App.getDocument(name).HasPendingTransaction
                                     and self.slotRecomputedDocument(App.getDocument(name)))

    def slotRecomputedDocument(self, doc):
        if doc.Name in OPEN and not _busy:
            _busy.append(doc.Name)
            try:
                sync(doc)
            except Exception as error:
                App.Console.PrintLog("FreeCAD: virtual window write-back: %s\n" % error)
            finally:
                _busy.remove(doc.Name)

    def slotUndoDocument(self, doc):
        """Undo in the top assembly's window can take back what was done in this one: it is opened anew then. (It wrote
        what it still had into the assembly again at its next change.)"""
        for name, e in list(OPEN.items()):
            if e["top"] == doc.Name:
                QtCore.QTimer.singleShot(0, lambda name=name: _follow_top(name))

    slotRedoDocument = slotUndoDocument

    def slotDeletedDocument(self, doc):
        OPEN.pop(doc.Name, None)


_busy = []


def _install():
    if not _observer:
        _observer.append(_Watch())
        App.addDocumentObserver(_observer[0])
