# SPDX-License-Identifier: LGPL-2.1-or-later
"""Undo and Redo in an assembly that has subassemblies.

FreeCAD 26.3 brings a subassembly component's copies up to date whenever the list of what an assembly holds changes, in
the middle of an Undo or Redo too. The copies that step was about to take away or bring back are then made and deleted
under it. What came of it:
- Insert a subassembly that holds another one, Undo, Redo: FreeCAD closed. So did Undo of its Delete and of a Replace
  Components, with whatever was not saved.
- Form New Subassembly, Undo: the parts that went into it did not come back.

FreeCAD leaves the copies alone while it reads a file. So the step runs here while a small hidden document is read. A
subassembly kept in the assembly's own file (a virtual one) is brought up to date all the same, so its component lets go
of it for that moment.

Switch: Mod/FreeWorks AssemblyUndoGuard (default on)."""
import os

import FreeCAD as App

from . import paths

PARAM = "AssemblyUndoGuard"
LINK = "Assembly::AssemblyLink"
COMMANDS = ("Std_Undo", "Std_Redo")

_had = set()        # documents a subassembly component was deleted from: Undo can bring it back
_virtual = {}       # document: {subassembly component (its ID, a name is used again): the virtual assembly it shows}
_outside = {}       # document: {component (its ID): (name and Uid of another file, the object in it that it shows)}
_file = [None]


def _log(site, err):
    App.Console.PrintLog("FreeCAD asmundo %s: %s\n" % (site, err))


def enabled():
    return paths.params().GetBool(PARAM, True)


def _links(doc):
    return doc.findObjects(LINK)


def _own(link):
    """The virtual assembly a subassembly component shows, None for one in a file of its own."""
    source = link.LinkedObject
    if source is not None and source.Document is link.Document and source.TypeId == "Assembly::AssemblyObject":
        return source
    return None


class _LetGo:
    """While a step of doc runs: a component that it brings back, or that shows another virtual assembly after it, lets go
    of that one too. The assembly gets its own parts back after its component: with a hole of this assembly in one of
    them the component's copy was made anew there, and FreeCAD closed."""

    def __init__(self, doc):
        self.doc, self.shown = doc, {}

    def slotChangedObject(self, obj, prop):
        if prop == "LinkedObject" and obj.TypeId == LINK and obj.Document is self.doc and _own(obj) is not None:
            self.shown[obj.ID] = _own(obj).Name
            obj.LinkedObject = None


_reading = [False]


class _Step:
    """Runs a step once, as soon as FreeCAD reads the document name."""

    def __init__(self, name, step):
        self.name, self.step, self.error = name, step, None

    def slotChangedDocument(self, doc, prop):
        if self.step is None or doc.Name != self.name or not App.isRestoring():
            return
        step, self.step = self.step, None
        try:
            step()
        except Exception as error:
            self.error = error


def _small_file():
    """An empty document's file, made once a session and always under the same name."""
    if _file[0] is None or not os.path.exists(_file[0]):
        folder = os.path.join(App.getUserCachePath(), "FreeWorks")
        os.makedirs(folder, exist_ok=True)
        path, new = os.path.join(folder, "undo-empty.FCStd"), os.path.join(folder, "undo-empty-%d.FCStd" % os.getpid())
        doc = App.newDocument("FwUndo", "FwUndo", True, True)
        try:
            doc.saveCopy(new)
        finally:
            App.closeDocument(doc.Name)
        try:
            os.replace(new, path)
        except OSError:                     # another FreeCAD reads it at this moment
            os.remove(new)
        _file[0] = path
    return _file[0]


def reading():
    """The hidden document of an Undo comes or goes: a window that gets active now was in front all the time."""
    return _reading[0]


def while_reading(step):
    """step() while FreeCAD reads a small hidden document."""
    was, _reading[0] = _reading[0], True
    try:
        _while_reading(step)
    finally:
        _reading[0] = was


def _while_reading(step):
    path = _small_file()
    active = App.ActiveDocument.Name if App.ActiveDocument is not None else None
    hidden = App.newDocument("FwUndo", "FwUndo", True, True)
    once = _Step(hidden.Name, step)
    App.addDocumentObserver(once)
    try:
        hidden.load(path)
    except Exception as error:
        _log("load", error)
    finally:
        App.removeDocumentObserver(once)
        App.closeDocument(hidden.Name)
        if active is not None and (App.ActiveDocument is None or App.ActiveDocument.Name != active):
            App.setActiveDocument(active)
    if once.error is not None:
        raise once.error
    if once.step is not None:
        _file[0] = None                     # the file is damaged: made again next time
        once.step()


def _remember(doc):
    """What the components of doc show in other files. One that such a file loses shows nothing from then on, and comes
    back from Undo like that."""
    known = _outside.setdefault(doc.Name, {})
    for link in doc.findObjects("App::Link") + _links(doc):
        source = link.LinkedObject
        if source is not None and source.Document is not doc:
            known[link.ID] = (source.Document.Name, source.Document.Uid, source.Name)


def _show_again(doc):
    known = _outside.get(doc.Name, {})
    files = {(name, d.Uid): d for name, d in App.listDocuments().items()}   # a copy of a file has the same Uid
    for link in doc.findObjects("App::Link") + _links(doc):
        *file, name = known.get(link.ID, ("", "", "")) if link.LinkedObject is None else ("", "", "")
        source = files[tuple(file)].getObject(name) if tuple(file) in files else None
        if source is not None:
            link.LinkedObject = source


def run(doc, step, top=None):
    """step(), one Undo or Redo of doc. top: an assembly's document (or several) whose own part of the step comes after
    it: its subassemblies must not follow doc by themselves (what they delete then would be a step of its own there)."""
    try:
        return _run(doc, step, top)
    finally:
        if doc is not None:
            from . import asmcutsketch
            asmcutsketch.after_step(doc)


def _run(doc, step, top):
    tops = [t for t in (top if isinstance(top, list) else [top]) if t is not None and t is not doc]
    shown = [(t, o.Name, o.LinkedObject.Name) for t in tops for o in _links(t) if o.LinkedObject is not None and
             o.LinkedObject.Document is doc] if enabled() else []
    if doc is None or not enabled() or not (doc.Name in _had or _links(doc) or shown):
        return step()
    known = _virtual.setdefault(doc.Name, {})
    now = {o.Name: _own(o) for o in _links(doc) if _own(o) is not None}
    known.update({doc.getObject(name).ID: source.Name for name, source in now.items()})
    _remember(doc)
    if shown:
        for t in tops:
            _remember(t)

    def quiet():
        for name in now:
            doc.getObject(name).LinkedObject = None
        for t, name, _source in shown:
            t.getObject(name).LinkedObject = None
        back = _LetGo(doc)
        App.addDocumentObserver(back)
        try:
            step()
        finally:
            App.removeDocumentObserver(back)
            known.update(back.shown)
            for t, name, source in shown:
                link = t.getObject(name)
                if link is not None and doc.getObject(source) is not None:
                    link.LinkedObject = doc.getObject(source)
            for link in _links(doc):
                source = doc.getObject(known.get(link.ID, "")) if link.LinkedObject is None else None
                if source is not None:
                    link.LinkedObject = source
            _show_again(doc)
    while_reading(quiet)


def abort(doc):
    """doc.abortTransaction(): it takes the pending step back like an Undo, and closed FreeCAD the same way."""
    run(doc, doc.abortTransaction)


class _Watch:
    def slotDeletedObject(self, obj):
        if obj.TypeId == LINK:
            _had.add(obj.Document.Name)

    def slotDeletedDocument(self, doc):
        _had.discard(doc.Name)
        _virtual.pop(doc.Name, None)
        _outside.pop(doc.Name, None)


_watch = _Watch()
_installed = [False]


def _hook_command():
    import FreeCADGui as Gui
    original = Gui.runCommand

    def run_command(name, *args, **kw):
        if name not in COMMANDS:
            return original(name, *args, **kw)
        from . import asmsteps, pairedsteps, pmundo, quickpattern, redoguard
        doc = None if pmundo.page_open() else App.ActiveDocument        # a page's own step is no step of the document
        with quickpattern.meshing(doc):
            return asmsteps.run(doc, name == "Std_Undo", lambda: name == "Std_Undo" and pairedsteps.undo(doc) or run(
                doc, lambda: redoguard.step(name, lambda: original(name, *args, **kw))))
    Gui.runCommand = run_command


def _hook_actions():
    """The key, the Edit menu and FreeCAD's own buttons: through the same command."""
    import FreeCADGui as Gui
    from PySide import QtCore
    from . import fmtree
    for name in COMMANDS:
        for action in Gui.Command.get(name).getAction() or []:
            if action is None or action.property("fw_asmundo"):
                continue
            signal = action.metaObject().indexOfSignal("triggered(bool)")
            if not QtCore.QMetaObject.disconnect(action, signal, action.parent(), -1):     # FreeCAD's own slot only
                continue
            action.triggered.connect(lambda *_args, name=name: Gui.runCommand(name, 0))
            action.setProperty("fw_asmundo", True)
            for tree in Gui.getMainWindow().findChildren(fmtree.FeatureTree):       # the tree's own part comes after the step
                if action in tree._step_actions:
                    action.triggered.disconnect(tree._finish_tree_step)
                    action.triggered.connect(tree._finish_tree_step)


def install():
    from PySide import QtCore
    if not _installed[0]:
        _installed[0] = True
        App.addDocumentObserver(_watch)
        _hook_command()
    _hook_actions()
    QtCore.QTimer.singleShot(3000, _hook_actions)       # the ones FreeCAD makes after the start
