# -*- coding: utf-8 -*-
"""SolidWorks' Tools > Reorganize Components...: components move between the top assembly and its
subassemblies, where they are in space. A component going into a subassembly is added to the
subassembly's file (saved) and leaves the top; one coming up out of a subassembly is taken out of
the subassembly's file and added to the top. Mates among the moved components go with them; a
mate that would join the two levels is removed (FreeCAD's joints join components of one assembly),
and the result says how many.

Also Tools > Component Selection > Advanced Select... (SolidWorks' Advanced Component Selection):
rows of Property / Condition / Value joined by And / Or; Apply selects the components that match."""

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

from PySide import QtCore, QtWidgets

from . import asmcore as ac
from . import asmundo


def _frame_of(sublink):
    from . import asmexplode as ax
    return ax.gplacement(sublink)


def _source(sublink):
    return getattr(sublink, "LinkedObject", None)


def _source_comp(sublink, inner):
    """The subassembly file's component that inner (this assembly's copy) shows."""
    src = _source(sublink)
    if src is None:
        return None
    return next((its for mine, its in ac.pair(ac.sub_components(sublink), ac.components(src)) if mine.Name == inner.Name),
                None)


def _resync(sublink):
    """FreeCAD's AssemblyLink copies its assembly's components when it recomputes: make it. Into a flexible one it
    copies the mates too, and solves after each value of each of them, with half of them there: not here."""
    try:
        sublink.touch()
        src = _source(sublink)
        with ac._frames_only():
            if src is not None:
                src.touch()
            sublink.Document.recompute()
            sublink.recompute()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: reorganize, subassembly update: %s\n" % error)


def settle(sublink, links=None, theirs=None):
    """FreeCAD puts a component that is new in a flexible subassembly at the origin of the assembly above. It goes where
    the subassembly has it. links: the new ones, in the subassembly's own assembly (None: all of them)."""
    free = ac.is_flexible(sublink)
    for mine, its in ac.pair(ac.sub_components(sublink), ac.components(_source(sublink)) if theirs is None else theirs):
        if links is None or its in links:
            if free:
                mine.Placement = its.Placement
            if ac.is_subassembly(mine):
                settle(mine, None, ac.sub_components(its))


def _part_of(comp):
    """(the part a component stands for, its configuration or None). An instance shown in its
    own configuration links a copy kept in its assembly's file: the move takes the part itself
    and shows the same configuration there (SolidWorks keeps the referenced configuration)."""
    if comp.TypeId != "App::Link":
        return comp, None
    try:
        from . import asmcfginst
        if asmcfginst.is_copy(comp):
            return asmcfginst.source(comp), asmcfginst.configuration(comp)
    except Exception as _fw_err:
        _fw_log("asmreorg.py:99", _fw_err)
    from . import asmfeature
    return asmfeature.behind(comp.LinkedObject), None


def bring(asm, comp, target, taken):
    """target, the part of comp, as a component of asm shows it: a virtual one is in the file of the assembly it was made
    in, and goes along into asm's file. Linked from there, a subassembly's file needed the assembly it is in: each opened
    the other, and holes in the subassembly were gone at the next opening.
    taken: {part: its copy} of the components moved together."""
    doc = asm.Document
    if target is None or target.Document is doc or target.Document is not comp.Document or ac.is_subassembly(target):
        return target
    if target not in taken:
        copies = doc.copyObject(target, True)
        copy = taken[target] = copies[0] if isinstance(copies, (list, tuple)) else copies
        copy.Label = "%s^%s" % (target.Label.partition("^")[0], doc.Label)
        if copy.ViewObject is not None:
            copy.ViewObject.Visibility = False
        try:
            from . import asmextref
            asmextref._remember_refs(doc)       # the copies have names of their own
        except Exception as _fw_err:
            _fw_log("asmreorg.py:bring", _fw_err)
    return taken[target]


def still_virtual(asm, link, comp, taken):
    """link, which stands for comp now, is marked virtual when its part is one in the file of asm."""
    from . import asmcfginst, asmcomp, asminsert
    if link.TypeId == "App::Link" and (asminsert.is_virtual(comp) and asmcfginst.source(link).Document is asm.Document
                                       or asmcfginst.source(link) in taken.values()):
        asmcomp.mark_virtual(asm, link)


def _same_configuration(link, config):
    if not config:
        return
    try:
        from . import asmcfginst
        if asmcfginst.configuration(link) != config:
            asmcfginst.set_configuration(link, config)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: reorganize, configuration: %s\n" % error)


def same_look(link, comp, under=None):
    """link looks like comp, which it takes the place of: its colour, Change Transparency, Component Display, hidden or
    shown, suppressed, Exclude from bill of materials. under: the component comp shows, one level down: what comp has
    not got of its own shows from there."""
    from . import asmcomp, asmmenu
    given = [c for c in (comp, under) if c is not None]
    try:
        _same_display(link, given)
        above = _holders(comp)
        if any(map(asmcomp.is_suppressed, given + above)):      # before its mates are made: these are suppressed with it
            asmcomp.suppress(link, True)
        elif not all(map(asmmenu.shown, [comp] + above)):
            link.ViewObject.Visibility = False
        _same_inside(link, comp)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: the look of %s was not kept: %s\n" % (link.Label, error))


def _same_inside(link, comp):
    """The same for each component inside a subassembly, as comp's assembly has it: one hidden or suppressed there only
    came back when the subassembly went into another one or out of it."""
    from . import asmcomp, asmmenu
    if not (ac.is_subassembly(link) and ac.is_subassembly(comp)):
        return
    for mine, theirs in ac.pair(ac.sub_components(link), ac.sub_components(comp)):
        _same_display(mine, [theirs])
        if asmcomp.is_suppressed(theirs):
            asmcomp.suppress(mine, True)
        elif asmmenu.shown(mine) != asmmenu.shown(theirs):
            mine.ViewObject.Visibility = asmmenu.shown(theirs)
        if getattr(theirs, asmcomp.INSIDE_PROP, False):
            asmcomp.mark_inside(mine, True)
        _same_inside(mine, theirs)


def display_of(given):
    """What give_display takes: the look of the first of given that has one of its own."""
    from . import asmappearance, asmcomp, asminsert, asmmenu
    return (next((c for c in map(asmappearance.own, given) if c is not None), None), any(map(asmmenu.transparent, given)),
            next((d for d in (getattr(c, asmcomp.DISPLAY_PROP, "") for c in given) if d), ""),
            any(map(asminsert.is_excluded, given)))


def give_display(link, looks):
    from . import asmappearance, asmcomp, asminsert, asmmenu
    colour, clear, display, excluded = looks
    if colour is not None:
        asmappearance.set_colour(link, colour)
    if clear and not asmmenu.transparent(link):
        asmmenu.change_transparency(link)
        asmappearance.paint(link)           # see-through in its own colour
    if display:
        asmcomp.component_display(link, display)
    if excluded:
        asminsert.set_excluded(link)


def _same_display(link, given):
    give_display(link, display_of(given))


def _holders(comp):
    """The subassemblies comp is in, as its assembly shows them: hidden or suppressed, they hide it as well."""
    from . import asmexplode
    out, sub = [], asmexplode.holder(comp)
    while sub is not None:
        out.append(sub)
        sub = asmexplode.holder(sub)
    return out


def hidden_too(sublink, links):
    """Those of links (components of the subassembly itself) that are hidden are hidden in this assembly as well, and so
    are the components inside them: the rest of their look shows through."""
    from . import asmcomp

    def follow(mine, its):
        if not its.ViewObject.Visibility:
            mine.ViewObject.Visibility = False
            if asmcomp.is_suppressed(its) or getattr(its, asmcomp.INSIDE_PROP, False):
                asmcomp.mark_inside(mine, True)         # (else it stayed out of view after Set to Resolved)
        if ac.is_subassembly(mine) and ac.is_subassembly(its):
            for m, i in ac.pair(ac.sub_components(mine), ac.sub_components(its)):
                follow(m, i)
    for mine, its in ac.pair(ac.sub_components(sublink), ac.components(_source(sublink))):
        if its in links:
            follow(mine, its)


def put(asm, comp, placement, shown=None, taken=None):
    """comp's part, or the subassembly it is, once more in asm: in the same configuration, or as flexible as it is and
    with its components where they are. shown: comp as a flexible subassembly in asm holds it, whose parts have moved
    in asm and not in comp's own file. taken: as in bring()."""
    if not ac.is_subassembly(comp):
        target, config = _part_of(comp)
        taken = {} if taken is None else taken
        link = ac.insert(asm, bring(asm, comp, target, taken), placement)
        link.Placement = placement
        still_virtual(asm, link, comp, taken)
        _same_configuration(link, config)
        return link
    from . import asmcomp
    link = ac.insert(asm, comp.LinkedObject, placement)
    link.Placement = placement
    if asmcomp.is_virtual_sub(comp) and asm.Document is comp.LinkedObject.Document:
        asmcomp.mark_virtual(asm, link)
    asm.Document.recompute()
    comp = shown or comp
    if ac.is_flexible(comp):
        ac.set_flexible(asm, link, True)
        # a flexible one keeps its place in its components
        _place_kids(comp, link, link.Placement.inverse().multiply(placement))
    else:
        _place_inside(comp, link)
    return link


def _place_kids(comp, link, move, theirs=None):
    """theirs: the components of an assembly's own file, in place of those of comp.
    The components of the flexible subassembly link where those of comp are, moved. One of them that is a flexible
    subassembly itself keeps its place in its own components: they all lay on each other at the origin."""
    for mine, theirs in ac.pair(ac.sub_components(link), ac.sub_components(comp) if theirs is None else theirs):
        _as_flexible(theirs, mine)
        if ac.is_flexible(theirs):
            mine.Placement = theirs.Placement
            _place_kids(theirs, mine, theirs.Placement.inverse().multiply(move).multiply(theirs.Placement))
        else:
            mine.Placement = move.multiply(theirs.Placement)
            _place_inside(theirs, mine)


def _place_inside(comp, link):
    """The same for a rigid one, which shows its own components where its file has them: only a flexible one further
    inside needs its places."""
    for mine, theirs in ac.pair(ac.sub_components(link), ac.sub_components(comp)):
        _as_flexible(theirs, mine)
        if ac.is_flexible(theirs):
            _place_kids(theirs, mine, App.Placement())
        else:
            _place_inside(theirs, mine)


def _as_flexible(theirs, mine):
    if ac.is_subassembly(mine) and ac.is_flexible(mine) != ac.is_flexible(theirs):
        ac.set_rigid(mine, not ac.is_flexible(theirs))      # changed in this assembly only, not in comp's own file
        mine.Document.recompute()


def copies_in(comp):
    """The names of the copies a subassembly component holds, all the way down (none for a part). A copy comes before
    what it holds: one that lost a part of its own while it was still there got a new one, which then stayed behind."""
    return [n for g in getattr(comp, "Group", None) or [] for n in [g.Name] + copies_in(g)] if ac.is_subassembly(comp) else []


def remove_all(doc, names):
    for name in names:
        if doc.getObject(name) is not None:
            doc.removeObject(name)


def take_away(comp):
    """comp out of its assembly, with the copies FreeCAD leaves behind of what a subassembly holds."""
    remove_all(comp.Document, [comp.Name] + copies_in(comp))


def can_go(comps, to, title):
    """Those of comps that can be put in the assembly to (None: one in a new file). One that contains it cannot, and
    neither can a virtual subassembly go to another file: it is kept in the file it is in. They are named."""
    from . import asmcomp, asmhealth
    kept, inside = [], []
    for c in comps:
        if not ac.is_subassembly(c):
            continue
        if to is not None and asmhealth.contains(c.LinkedObject, to):
            inside.append(c)
        elif asmcomp.is_virtual_sub(c) and (to is None or to.Document is not c.Document):
            kept.append(c)
    text = []
    if inside:
        text.append("The target is inside of: %s." % ", ".join(c.Label for c in inside))
    if kept:
        text.append("Kept in the file of the assembly it is in: %s. Right-click it there and save it in an external "
                    "file first, then move it." % ", ".join(c.Label for c in kept))
    if text:
        asmcomp._tell(title, "Not moved.\n" + "\n".join(text))
    return [c for c in comps if c not in kept + inside]


def into_subassembly(asm, comps, sublink):
    """Top-level comps move into sublink's assembly. Returns (moved count, mates removed)."""
    src = _source(sublink)
    comps = [c for c in comps if c in ac.components(asm) and c is not sublink]
    if src is not None:
        comps = can_go(comps, src, "Reorganize Components")
    if src is None or not comps:
        return 0, 0
    frame = _frame_of(sublink).inverse()
    fixed = ac.grounded(asm)
    mapping, taken = {}, {}
    for c in comps:
        mapping[c] = link = put(src, c, frame.multiply(c.Placement), taken=taken)
        same_look(link, c)
        if c in fixed and link not in ac.grounded(src):
            ac.fix(src, link)
        settle(sublink, [link])
    from . import asmcpattern, asmremake
    inside, across = asmremake.of(asm, [c.Name for c in mapping])
    lost = asmremake.make(src, inside, asmremake.onto(mapping))
    asmremake.delete(inside + across)
    doc = asm.Document
    for c in comps:
        if c in fixed:
            doc.removeObject(fixed[c].Name)
        asmcpattern.deleted(asm, c)
        take_away(c)
    src.Document.recompute()
    ac.solve(src)
    _resync(sublink)
    settle(sublink, list(mapping.values()))
    hidden_too(sublink, list(mapping.values()))
    doc.recompute()
    ac.solve(asm)
    return len(comps), len(across) + _told(lost)


def out_of_subassembly(asm, inners, sublink):
    """inners (sublink's components, as this assembly holds them) move up to asm."""
    from . import asmexplode as ax
    src = _source(sublink)
    if src is None:
        return 0, 0, []
    pairs = [(m, _source_comp(sublink, m)) for m in inners if m in ac.sub_components(sublink)]
    may = can_go([s for _m, s in pairs if s is not None], asm, "Reorganize Components")
    pairs = [(m, s) for m, s in pairs if s in may]
    if not pairs:
        return 0, 0, []
    sources = [s for _m, s in pairs]
    fixed_src = ac.grounded(src)
    left = [n for m, _s in pairs for n in copies_in(m)]
    mapping, taken = {}, {}
    for m, s in pairs:
        mapping[s] = put(asm, s, ax.gplacement(m), m if ac.is_flexible(sublink) else None, taken)
        same_look(mapping[s], m, s)
    from . import asmremake
    inside, across = asmremake.of(src, [s.Name for s in mapping])
    lost = asmremake.make(asm, inside, asmremake.onto(mapping))
    asmremake.delete(inside + across)
    sdoc = src.Document
    for s in sources:
        if s in fixed_src:
            sdoc.removeObject(fixed_src[s].Name)
        take_away(s)
    sdoc.recompute()
    ac.solve(src)
    _resync(sublink)
    remove_all(asm.Document, left)
    asm.Document.recompute()
    ac.solve(asm)
    links = [mapping[s] for s in sources]
    for link in links:                  # the subassembly's copy held the name until now
        want = ac._instance(asm, ac.part_name(link))
        if link.Label != want and not link.Label.startswith(want):
            continue
        link.Label = want
    return len(pairs), len(across) + _told(lost), links


def _told(lost):
    """How many of the mates are gone: the page shows that. One that only lost its equation is named here."""
    from . import asmremake
    gone = asmremake.deleted(lost)
    asmremake.tell("Reorganize Components", [x for x in lost if x not in gone])
    return len(gone)


def holder(asm, comp):
    """The subassembly component holding comp (this assembly's copy), or None at the top level."""
    for c in ac.components(asm):
        if ac.is_subassembly(c) and comp in ac.sub_components(c):
            return c
    return None


def reorganize(asm, comps, target):
    """Moves comps to target: asm itself (the top level) or a subassembly component of asm.
    Returns (moved, mates removed)."""
    moved = removed = 0
    top = [c for c in comps if c in ac.components(asm)]
    by_holder = {}
    for c in comps:
        h = holder(asm, c)
        if h is not None and h is not target:
            by_holder.setdefault(h, []).append(c)
    for h, inners in by_holder.items():
        n, r, links = out_of_subassembly(asm, inners, h)
        moved, removed = moved + n, removed + r
        top += links
    if target is asm or target is None:
        return moved, removed
    n, r = into_subassembly(asm, [c for c in top if c is not target], target)
    if by_holder:
        moved -= sum(len(v) for v in by_holder.values())     # counted once, at the end
    return moved + n, removed + r


def one_step(asm, name, subs, work):
    """work() as one Undo step of asm and of the files of subs, the subassembly components it takes parts from or puts
    them in: Undo in one of them takes it back in all. Nothing is saved: the files get their star."""
    from . import pairedsteps
    docs = [asm.Document] + [_source(s).Document for s in subs if s is not None and s is not asm and _source(s) is not None]
    return pairedsteps.run(name, docs, work)


class ReorganizeBox(QtWidgets.QDialog):
    """Reorganize Components: Components to Move, Target Assembly, Move."""

    def __init__(self, asm, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.asm = asm
        self.setObjectName("SWReorganizeComponents")
        self.setWindowTitle("Reorganize Components")
        lay = QtWidgets.QVBoxLayout(self)
        lay.addWidget(QtWidgets.QLabel("Components to Move:"))
        self.tree = QtWidgets.QTreeWidget()
        self.tree.setObjectName("SWReorganizeTree")
        self.tree.setHeaderHidden(True)
        self.tree.setSelectionMode(QtWidgets.QAbstractItemView.ExtendedSelection)
        lay.addWidget(self.tree)
        lay.addWidget(QtWidgets.QLabel("Target Assembly:"))
        self.target = QtWidgets.QComboBox()
        self.target.setObjectName("SWReorganizeTarget")
        lay.addWidget(self.target)
        self.result = QtWidgets.QLabel()
        self.result.setObjectName("SWReorganizeResult")
        lay.addWidget(self.result)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        self.move_button = bb.addButton("Move", QtWidgets.QDialogButtonBox.ApplyRole)
        self.move_button.setObjectName("SWReorganizeMove")
        self.move_button.clicked.connect(self.move)
        bb.rejected.connect(self.reject)
        bb.button(QtWidgets.QDialogButtonBox.Close).clicked.connect(self.reject)
        lay.addWidget(bb)
        self.fill()

    def fill(self, keep=()):
        self.tree.clear()
        self.items = {}
        self.target.clear()
        self.target.addItem(self.asm.Label + " (top level)", None)
        for c in ac.components(self.asm):
            it = QtWidgets.QTreeWidgetItem([c.Label])
            self.tree.addTopLevelItem(it)
            self.items[id(it)] = c
            if c in keep:
                it.setSelected(True)
            if ac.is_subassembly(c):
                self.target.addItem(c.Label, c.Name)
                for m in ac.sub_components(c):
                    sub = QtWidgets.QTreeWidgetItem([m.Label])
                    it.addChild(sub)
                    self.items[id(sub)] = m
                it.setExpanded(True)

    def picked(self):
        return [self.items[id(it)] for it in self.tree.selectedItems() if id(it) in self.items]

    def pick(self, comps):
        # a plain walk: a QTreeWidgetItemIterator left alive crashes FreeCAD on the next clear()
        todo = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        while todo:
            item = todo.pop()
            item.setSelected(self.items.get(id(item)) in comps)
            todo += [item.child(i) for i in range(item.childCount())]

    def move(self):
        comps = self.picked()
        name = self.target.currentData()
        target = self.asm.Document.getObject(name) if name else self.asm
        if not comps:
            self.result.setText("Select the components to move.")
            return None
        try:
            moved, removed = one_step(self.asm, "Reorganize Components", [target] + [holder(self.asm, c) for c in comps],
                                      lambda: reorganize(self.asm, comps, target))
        except Exception as error:
            self.result.setText("Could not move: %s" % error)
            return None
        text = "%d component(s) moved to %s." % (moved, target.Label)
        if removed:
            text += " %d mate(s) between the levels were removed." % removed
        self.result.setText(text)
        self.fill()
        return moved, removed


class ReorganizePanel:
    """SolidWorks 2025's Reorganize Components PropertyManager (it was a dialog over the graphics
    area): Components to Move (picked in the FeatureManager or the graphics area, or in the list),
    Target Assembly, and OK to move them. The dialog's logic (ReorganizeBox) does the work."""

    def __init__(self, asm):
        from . import asmpm
        self.asm = asm
        self.box = ReorganizeBox(asm)
        b1, lay1 = asmpm._box("Components to Move", "Reorganize Components")
        self.message = QtWidgets.QLabel("Select the components to move, then the assembly they go into.")
        self.message.setWordWrap(True)
        lay1.addWidget(self.message)
        self.tree = self.box.tree
        self.tree.setStyleSheet(asmpm.PICK_STYLE)
        lay1.addWidget(self.tree)
        b2, lay2 = asmpm._box("Target Assembly")
        self.target = self.box.target
        lay2.addWidget(self.target)
        self.result = self.box.result
        self.result.setWordWrap(True)
        lay2.addWidget(self.result)
        b1.setObjectName("SWReorganizeComponents")
        self.form = [b1, b2]
        self.closed = False
        Gui.Selection.addObserver(self)

    def objectName(self):
        return "SWReorganizeComponents"

    def picked(self):
        return self.box.picked()

    def pick(self, comps):
        self.box.pick(comps)

    def move(self):
        return self.box.move()

    def fill(self, keep=()):
        self.box.fill(keep)

    # the FeatureManager or graphics area picks the components to move
    def _sync(self):
        if self.closed:
            return
        names = set()
        for s in Gui.Selection.getSelectionEx("", 0):
            if s.Object is None:
                continue
            for sub in (s.SubElementNames or [""]):
                names.add(sub.split(".")[0] if s.Object is self.asm and sub else s.Object.Name)
        comps = [c for c in ac.components(self.asm) if c.Name in names]
        for c in ac.components(self.asm):
            if ac.is_subassembly(c):
                comps += [m for m in ac.sub_components(c) if m.Name in names]
        if comps:
            try:
                self.box.pick(comps)
            except RuntimeError as _fw_err:
                _fw_log("asmreorg.py:372", _fw_err)

    def addSelection(self, *a):
        QtCore.QTimer.singleShot(0, self._sync)

    def removeSelection(self, *a):
        pass

    def setSelection(self, *a):
        QtCore.QTimer.singleShot(0, self._sync)

    def clearSelection(self, *a):
        pass

    def _close(self):
        if self.closed:
            return
        self.closed = True
        try:
            Gui.Selection.removeObserver(self)
        except Exception as _fw_err:
            _fw_log("asmreorg.py:393", _fw_err)
        Gui.Control.closeDialog()

    def accept(self):
        if self.picked():
            done = self.move()
            if done is None:
                return False        # the message says why; the PropertyManager stays
        self._close()
        return True

    def reject(self):
        self._close()
        return True

    def getStandardButtons(self):
        return QtWidgets.QDialogButtonBox.Ok | QtWidgets.QDialogButtonBox.Cancel


# ----------------------------------------------------------------------------- Advanced Select
PROPERTIES = ("Component name", "Part name", "Hidden", "Suppressed", "Lightweight", "Fixed", "Toolbox",
              "Subassembly", "Volume (mm^3)", "Size (mm)")
CONDITIONS = ("is (exactly)", "is not", "contains", "does not contain", "=", "<", ">")
YESNO = ("Hidden", "Suppressed", "Lightweight", "Fixed", "Toolbox", "Subassembly")


def value_of(asm, comp, prop):
    from . import asmcomp, toolbox, asmtools
    if prop == "Component name":
        return comp.Label
    if prop == "Part name":
        return ac.part_name(comp)
    if prop == "Hidden":
        return comp.ViewObject is not None and not comp.ViewObject.Visibility
    if prop == "Suppressed":
        return asmcomp.is_suppressed(comp)
    if prop == "Lightweight":
        return asmcomp.is_lightweight(comp)
    if prop == "Fixed":
        return comp in ac.grounded(asm)
    if prop == "Toolbox":
        return toolbox.is_fastener(comp) or asmtools.is_fastener(comp)
    if prop == "Subassembly":
        return ac.is_subassembly(comp)
    try:
        shape = asmtools._global_shape(comp)
    except Exception:
        return None
    if shape is None or shape.isNull():
        return None
    return shape.Volume if prop.startswith("Volume") else shape.BoundBox.DiagonalLength


def _yes(text):
    return str(text).strip().lower() in ("yes", "true", "1", "y")


def test(asm, comp, prop, cond, value):
    have = value_of(asm, comp, prop)
    if have is None:
        return False
    if prop in YESNO:
        want = _yes(value)
        return (have == want) if cond != "is not" else (have != want)
    if isinstance(have, float):
        try:
            v = float(str(value).replace(",", "."))
        except ValueError:
            return False
        return {"=": abs(have - v) < 1e-6 * max(1.0, abs(v)), "<": have < v, ">": have > v,
                "is (exactly)": abs(have - v) < 1e-6 * max(1.0, abs(v)), "is not": abs(have - v) >= 1e-6 * max(1.0, abs(v))}.get(cond, False)
    h, v = str(have).lower(), str(value).lower()
    return {"is (exactly)": h == v, "=": h == v, "is not": h != v, "contains": v in h,
            "does not contain": v not in h}.get(cond, False)


def matches(asm, rows):
    """rows: [(property, condition, value, "And"/"Or")], the join read before each row (the first's is ignored)."""
    out = []
    for c in ac.components(asm):
        ok = None
        for prop, cond, value, join in rows:
            r = test(asm, c, prop, cond, value)
            ok = r if ok is None else ((ok and r) if join == "And" else (ok or r))
        if ok:
            out.append(c)
    return out


class AdvancedSelectBox(QtWidgets.QDialog):
    """Advanced Component Selection: a table of criteria; Apply selects the matching components."""

    def __init__(self, asm, parent=None):
        super().__init__(parent or Gui.getMainWindow())
        self.asm = asm
        self.setObjectName("SWAdvancedSelect")
        self.setWindowTitle("Advanced Component Selection")
        lay = QtWidgets.QVBoxLayout(self)
        self.table = QtWidgets.QTableWidget(0, 4)
        self.table.setObjectName("SWAdvancedSelectTable")
        self.table.setHorizontalHeaderLabels(["And/Or", "Property", "Condition", "Value"])
        self.table.horizontalHeader().setStretchLastSection(True)
        lay.addWidget(self.table)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QPushButton("Add Row")
        add.setObjectName("SWAdvancedSelectAdd")
        add.clicked.connect(lambda: self.add_row())
        row.addWidget(add)
        rem = QtWidgets.QPushButton("Delete Row")
        rem.setObjectName("SWAdvancedSelectDelete")
        rem.clicked.connect(self.delete_row)
        row.addWidget(rem)
        row.addStretch(1)
        lay.addLayout(row)
        self.count = QtWidgets.QLabel()
        self.count.setObjectName("SWAdvancedSelectCount")
        lay.addWidget(self.count)
        bb = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.Close)
        self.apply_button = bb.addButton("Apply", QtWidgets.QDialogButtonBox.ApplyRole)
        self.apply_button.setObjectName("SWAdvancedSelectApply")
        self.apply_button.clicked.connect(self.apply)
        bb.button(QtWidgets.QDialogButtonBox.Close).clicked.connect(self.reject)
        lay.addWidget(bb)
        self.resize(560, 300)
        self.add_row()

    def add_row(self, prop="Component name", cond="contains", value="", join="And"):
        r = self.table.rowCount()
        self.table.insertRow(r)
        j = QtWidgets.QComboBox()
        j.addItems(["And", "Or"])
        j.setCurrentText(join)
        j.setEnabled(r > 0)
        p = QtWidgets.QComboBox()
        p.addItems(PROPERTIES)
        p.setCurrentText(prop)
        c = QtWidgets.QComboBox()
        c.addItems(CONDITIONS)
        c.setCurrentText(cond)
        v = QtWidgets.QLineEdit(str(value))
        for col, w in enumerate((j, p, c, v)):
            self.table.setCellWidget(r, col, w)
        return r

    def delete_row(self):
        r = self.table.currentRow()
        if r < 0:
            r = self.table.rowCount() - 1
        if r >= 0 and self.table.rowCount() > 1:
            self.table.removeRow(r)
            self.table.cellWidget(0, 0).setEnabled(False)

    def rows(self):
        out = []
        for r in range(self.table.rowCount()):
            j, p, c, v = (self.table.cellWidget(r, k) for k in range(4))
            out.append((p.currentText(), c.currentText(), v.text(), j.currentText()))
        return out

    def apply(self):
        picked = matches(self.asm, self.rows())
        Gui.Selection.clearSelection()
        for c in picked:
            Gui.Selection.addSelection(c.Document.Name, c.Name)
        self.count.setText("%d component(s) selected" % len(picked))
        return picked
