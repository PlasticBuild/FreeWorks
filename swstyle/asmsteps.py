# SPDX-License-Identifier: LGPL-2.1-or-later
"""Undo and Redo in the assembly's window for what was changed in another file from there.

FreeCAD keeps a list of undo steps for each file, and a command writes into the list of the file in front. So with
Edit Component a Fillet or a Cut went into the part without any step: it could not be undone, neither here nor in the
part's own window, and Ctrl+Z took the component itself out of the assembly instead. Cancel on such a page left the
new feature in the part. A part deleted inside a subassembly had its step in the subassembly's file only.

Here the part (or the subassembly) gets its step together with the assembly's, under the same name. The assembly's
step holds a mark that says which step of which file it stands for: Undo and Redo of it run that one too. While a part
is edited, Undo ends at the first change made since Edit Component, as in SOLIDWORKS.

When FreeCAD's command opens its step nothing is sent. The first new object of a file is made before any signal, so the
step in the other file has to be open by then: Python tells it (sys.monitoring, only while a part is edited, and only
for the calls that open a step).

Switch: Mod/FreeWorks UndoInEditedPart (default on)."""
import json
import sys

import FreeCAD as App

from . import paths

PARAM = "UndoInEditedPart"
MARK = "FwStepElsewhere"        # the assembly's: which step of which file this one stands for; the other's: a number
KEEP = 4 | 8 | 16 | 32          # hidden, no rebuild because of it, never written into the file
OPENERS = ("openTransaction", "setActiveTransaction")

T_NOTHING = "Nothing to %s in this part. Click Edit Component to go back to the assembly."
T_CLOSED = "The file that was changed is closed. What was done in it stays."
T_LATER = "%s was changed in its own window since. %s it there."

_links = []         # the assembly in front and what is changed from it, the innermost last
_count = [0]
_undone = {}        # assembly document (Uid): what Undo took back there, the last one last


def _log(site, err):
    App.Console.PrintLog("FreeCAD asmsteps %s: %s\n" % (site, err))


def enabled():
    return paths.params().GetBool(PARAM, True)


def _tell(text):
    """A word in the status bar. A slow rebuild writes its own line there and clears it: said again after that."""
    if not App.GuiUp:
        return
    import FreeCADGui as Gui
    from PySide import QtCore
    from . import pmprompts
    bar = Gui.getMainWindow().statusBar()
    bar.showMessage(text, 8000)

    def again():
        try:
            now = bar.currentMessage()
            if not now or now != text and pmprompts._ours(now):
                bar.showMessage(text, 8000)
        except RuntimeError as err:     # FreeCAD is closing
            _log("status bar", err)
    for wait in (0, 800):
        QtCore.QTimer.singleShot(wait, again)


def _busy(doc):
    """A step is open in it, or will be with the next change."""
    return doc.HasPendingTransaction or bool(doc.getBookedTransactionID())


def _mark(obj):
    return getattr(obj, MARK, "")


def _read(mark):
    """What an assembly's mark says, or None. (A plain number: the step belongs to an assembly it is in.)"""
    return json.loads(mark) if mark.startswith("[") else None


def _markable(obj):
    if MARK in obj.PropertiesList:
        return
    gui = None
    if App.GuiUp:
        import FreeCADGui as Gui
        gui = Gui.getDocument(obj.Document.Name)
    changed = gui is not None and gui.Modified
    obj.addProperty("App::PropertyString", MARK, "FreeCAD", "", KEEP)
    if gui is not None and not changed:
        gui.Modified = False


class _Link:
    def __init__(self, asm, other, editing):
        self.top, self.asm = asm.Document.Name, asm.Name
        self.doc, self.other = other.Document.Name, other.Name
        self.editing = editing
        self.apart = self.doc != self.top   # (a virtual part is in the assembly's own file)
        self.follows = False    # the other file's step is open because the assembly's is
        self.leads = False      # the assembly's step is open because the other file's is
        self.before = None      # (assembly's mark, other's mark) before the step that is open
        self.done = self.undone = 0     # steps since Edit Component
        self.ended = None       # the assembly's step that was written down while the other file's was still open
        self.over = False       # a page's OK ended the other file's step, the assembly's is still open
        if self.apart:
            _markable(asm)
            _markable(other)

    def files(self):
        docs = App.listDocuments()
        return docs.get(self.top), docs.get(self.doc)

    def objects(self):
        top, doc = self.files()
        return top and top.getObject(self.asm), doc and doc.getObject(self.other)

    def follow(self):
        """The assembly's step is open or about to be: the other file's opens with it."""
        top, doc = self.files()
        if not self.apart or top is None or doc is None or App.ActiveDocument is not top:
            return
        if not _busy(top) or _busy(doc):
            return
        step = App.getActiveTransaction()
        self.follows = True
        doc.openTransaction(step[0] if step else "Edit Component")
        _release_later(self)

    def release(self):
        """True while it still has to be looked at: the assembly's step ended without a change, or goes on."""
        top, doc = self.files()
        if not self.follows or top is None or doc is None or doc.HasPendingTransaction:
            return False
        if _busy(top):
            return True
        self.follows = False
        if doc.getBookedTransactionID():
            doc.abortTransaction()
        return False

    def mark(self, name):
        asm, other = self.objects()
        if asm is None or other is None:
            return
        if self.before is None:
            self.before = _mark(asm), _mark(other)
        _count[0] += 1
        number = str(_count[0])
        setattr(asm, MARK, json.dumps(
            [number, other.Document.Uid, other.Name, self.before[1], asm.Document.UndoCount, name, other.Document.Name]))
        setattr(other, MARK, number)

    # what FreeCAD's observers tell
    def opened(self, doc, name):
        top, other = self.files()
        if doc is not other or not self.apart or App.ActiveDocument is not top:
            return
        step = App.getActiveTransaction()
        if self.over and _busy(top) and step and step[0] != name:
            self.follows = False
            top.commitTransaction()     # the next edit begins (the same name: FreeCAD's late preview of the last one)
        if not _busy(top):
            self.leads = True
            top.openTransaction(name)
        self.mark(name)

    def closed(self, doc, keep):
        top, other = self.files()
        if not self.apart:
            if doc is top and keep:
                self.done, self.undone = self.done + 1, 0
            return
        if doc is top:
            self.ended = None
            if keep:
                self.done, self.undone = self.done + 1, 0
                if self.before is not None and other is not None and other.HasPendingTransaction:
                    self.ended = getattr(top.getObject(self.asm), MARK, None)
            self.leads, self.before, self.over = False, None, False
            _release_later(self)
            if self.follows:
                self.follows = False
                if other is not None and _busy(other):
                    other.commitTransaction() if keep else other.abortTransaction()
        elif doc is other:
            self.follows = False
            if self.leads:
                self.leads = False
                top.commitTransaction() if keep else top.abortTransaction()
            elif not keep and self.before is not None and top is not None and top.HasPendingTransaction:
                top.abortTransaction()      # the assembly's step stood for this one
            elif keep and self.editing and top is not None and _busy(top):
                self.over = True        # OK of a page closed the part's step only: the next one is not to go into it
                _release_later(self, 5)
            elif not keep and self.ended is not None:
                _take_out_later(self, self.ended)
            self.ended = None


def _left_open(top):
    """FreeCAD ends the edit of a feature in the feature's own file only. Opened from the assembly it stayed in edit in
    the assembly's window after OK, and the assembly's step stayed open. True while a page is still there."""
    import FreeCADGui as Gui
    gui = Gui.getDocument(top.Name)
    obj = getattr(gui.getInEdit(), "Object", None)
    if obj is None or obj.Document is top:
        return False
    if Gui.Control.activeDialog(gui):
        return True
    gui.resetEdit()
    return False


def _release_later(link, tries=1):
    if not App.GuiUp:
        return
    from PySide import QtCore

    def look(left=tries - 1):
        if link not in _links:
            return
        if link.release():
            QtCore.QTimer.singleShot(200, lambda: look(left))
        elif link.editing:
            try:
                if _left_open(link.files()[0]) and left:
                    QtCore.QTimer.singleShot(200, lambda: look(left - 1))
            except Exception as err:
                _log("left open", err)
    QtCore.QTimer.singleShot(0, look)


def _take_out_later(link, mark):
    """Cancel of FreeCAD's own Extrude, Cut or Revolve page: it leaves the assembly's edit mode first, which writes the
    assembly's step down as done, and then takes back the part's. The step in the assembly stands for nothing: it goes."""
    from PySide import QtCore

    def go():
        top, other = link.files()
        asm = top and top.getObject(link.asm)
        if (link not in _links or not asm or getattr(asm, MARK, None) != mark or not top.UndoCount
                or top.HasPendingTransaction or (other is not None and other.HasPendingTransaction)):
            return
        try:
            top.undo()
            top.openTransaction("Cancel")       # a new step takes the Redo list away, from its first change on
            asm.addProperty("App::PropertyBool", "FwCancel", "", "", KEEP)      # goes with the step
            top.abortTransaction()
            link.undone = 0
        except Exception as err:
            _log("take out", err)
    QtCore.QTimer.singleShot(0, go)


class _Watch:
    def _each(self, what, *args):
        for link in list(_links):
            try:
                getattr(link, what)(*args)
            except Exception as err:
                _log(what, err)

    def slotOpenTransaction(self, doc, name):
        self._each("opened", doc, name)

    def slotCommitTransaction(self, doc):
        self._each("closed", doc, True)

    def slotAbortTransaction(self, doc):
        self._each("closed", doc, False)

    def slotBeforeChangeObject(self, obj, prop):
        if prop != MARK and any(obj.Document.Name == link.doc for link in _links):
            self._each("follow")

    def slotUndoDocument(self, doc):
        for link in _links:
            if doc.Name == link.top:
                link.done, link.undone = link.done - 1, link.undone + 1

    def slotRedoDocument(self, doc):
        for link in _links:
            if doc.Name == link.top:
                link.done, link.undone = link.done + 1, link.undone - 1

    def slotDeletedDocument(self, doc):
        for link in [k for k in _links if doc.Name in (k.top, k.doc)]:
            _drop(link)


_watch = _Watch()
_tool = [None]      # our number with sys.monitoring


def _listen(on):
    """Python tells when a call opened a step, and when FreeCAD runs a line of a command's own."""
    monitoring = getattr(sys, "monitoring", None)
    if monitoring is None:
        return
    if not on:
        if _tool[0] is not None:
            monitoring.set_events(_tool[0], 0)
            monitoring.free_tool_id(_tool[0])
            _tool[0] = None
        return
    if _tool[0] is not None:
        return
    free = [i for i in (3, 4, 1, 2, 5, 0) if monitoring.get_tool(i) is None]
    if not free:
        return
    tool, off = free[0], monitoring.DISABLE

    def called(_code, _offset, function, _first):
        try:
            return None if getattr(function, "__name__", "") in OPENERS else off
        except Exception:
            return off

    def returned(_code, _offset, function, _first):
        try:
            if getattr(function, "__name__", "") in OPENERS:
                _watch._each("follow")
        except Exception as err:
            _log("follow", err)

    def started(code, _offset):
        if code.co_filename != "<string>":
            return off
        _watch._each("follow")
    monitoring.use_tool_id(tool, "FreeWorks undo steps")
    _tool[0] = tool
    events = monitoring.events
    monitoring.register_callback(tool, events.CALL, called)
    monitoring.register_callback(tool, events.C_RETURN, returned)
    monitoring.register_callback(tool, events.PY_START, started)
    monitoring.restart_events()
    monitoring.set_events(tool, events.CALL | events.PY_START)


def _add(asm, other, editing):
    link = _Link(asm, other, editing)
    if not _links:
        App.addDocumentObserver(_watch)
        _listen(True)
    _links.append(link)
    return link


def _drop(link):
    if link not in _links:
        return
    _links.remove(link)
    link.follows and link.release()
    if not _links:
        App.removeDocumentObserver(_watch)
        _listen(False)


def begin(asm, body):
    """Edit Component starts on this body."""
    end()
    if enabled():
        try:
            _add(asm, body, True)
        except Exception as err:
            _log("begin", err)


def end():
    for link in [k for k in _links if k.editing]:
        try:
            _drop(link)
        except Exception as err:
            _log("end", err)


def pick_in_front(obj):
    """A feature of the part that is edited in the assembly is to be opened: picked through the assembly. FreeCAD finds
    its way to a feature of another file by what is selected; without that its page did not open."""
    import FreeCADGui as Gui
    from . import asmtools
    editing = asmtools.editing()
    if not editing or App.ActiveDocument is not editing[0].Document or obj.Document is App.ActiveDocument:
        return
    asm, comp = editing[0], editing[1]
    path = "%s.%s." % (comp.Name, obj.Name)
    if asm.getSubObject(path, retType=1) is obj:
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(asm.Document.Name, asm.Name, path)


class along:
    """with along(asm, other, "Delete"): what is changed in other's file and in asm's is one step of the assembly."""

    def __init__(self, asm, other, name):
        self.asm, self.other, self.name, self.link = asm, other, name, None
        self.front = App.ActiveDocument.Name if App.ActiveDocument is not None else None

    def __enter__(self):
        if self.asm is None or not enabled():
            return self
        try:
            self.link = _add(self.asm, self.other, False)
            self.asm.Document.openTransaction(self.name)
        except Exception as err:
            _log("along", err)
        return self

    def __exit__(self, kind, _value, _trace):
        if self.link is None:
            return False
        try:
            from . import asmundo
            top = App.listDocuments().get(self.link.top)
            if top is not None and _busy(top):
                asmundo.abort(top) if kind is not None else top.commitTransaction()
            if self.front in App.listDocuments() and App.ActiveDocument.Name != self.front:
                App.setActiveDocument(self.front)       # Undo goes to the assembly in front, not to the other file
        finally:
            _drop(self.link)
        return False


# ----------------------------------------------------------------------------- Undo and Redo
def _file(value):
    """(the other file, its object that carries the number) of an assembly's mark."""
    doc = App.listDocuments().get(value[6])     # (a copy of a file made outside FreeCAD has the same Uid)
    doc = doc if doc is not None and doc.Uid == value[1] else None
    return doc, doc and doc.getObject(value[2])


def _go(value, back, top):
    """The other file's step or steps that this mark stands for. True when they were undone (redone)."""
    from . import asmundo
    doc, obj = _file(value)
    if doc is None:
        _tell(T_CLOSED)
        return False
    begin_, end_ = (value[0], value[3]) if back else (value[3], value[0])
    step, other_way = (doc.undo, doc.redo) if back else (doc.redo, doc.undo)
    ran = 0
    while obj is not None and _mark(obj) == begin_ or ran:
        here = _mark(obj)
        if here == end_:
            return True
        if not (doc.UndoCount if back else doc.RedoCount):
            break
        asmundo.run(doc, step, top)
        ran += 1
        obj = doc.getObject(value[2])
        if obj is None or _mark(obj) == here:
            break           # a step made in that file's own window
    for _ in range(ran):
        asmundo.run(doc, other_way, top)
    _tell(T_LATER % (doc.Label, "Undo" if back else "Redo"))
    return False


def _settled(top, doc):
    """The assembly after a step of the other file: its copies of it, its mates, the tree."""
    from . import asmcore as ac, asmmenu, asmui
    if ac.assembly_of(doc) is not None:
        asmmenu._after_inner(doc, top)
    asm = ac.assembly_of(top)
    ac.solve(asm)
    top.recompute()
    if App.GuiUp:
        from . import suppress
        suppress.show_built(doc.Name)       # only the assembly was rebuilt: the part shows its last feature again
        asmui.refresh()


def run(doc, back, step):
    """step(), one Undo (back) or Redo of this document, with the step of another file that it stands for."""
    if doc is None or not enabled():
        return step()
    link = next((k for k in _links if k.editing and k.top == doc.Name), None)
    if link is not None and (link.done if back else link.undone) <= 0:
        return _tell(T_NOTHING % ("undo" if back else "redo"))
    asm = next((o for o in doc.findObjects("Assembly::AssemblyObject") if MARK in o.PropertiesList), None)
    if asm is None:
        return step()
    name, before = asm.Name, _mark(asm)
    # The other file first: what comes back in the assembly finds what it shows, and what goes there goes with it.
    undone = _undone.setdefault(doc.Uid, [])
    value = _read(before) if back else (undone[-1] if undone else None)
    if value is not None:
        names, counts = (doc.UndoNames, (value[4], value[4] + 1)) if back else (doc.RedoNames, (value[4] - 1, value[4]))
        if not names or names[0] != value[5] or doc.UndoCount not in counts:
            value = None
    first = value is not None and _go(value, back, doc)
    result = step()
    asm = doc.getObject(name)
    after = _mark(asm) if asm is not None else ""
    told = _read(before if back else after) if after != before else None      # what this step stood for
    if first and told != value:
        _go(value, not back, doc)       # it was another step of the same name
        first = False
    if told is None:
        return result
    undone.append(told) if back else undone and undone.pop()
    if first or _go(told, back, doc):
        try:
            _settled(doc, _file(told)[0])
        except Exception as err:
            _log("settled", err)
    return result
