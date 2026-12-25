# SPDX-License-Identifier: LGPL-2.1-or-later
"""One change of the user in two documents (a component moved from an assembly into its subassembly's file).

FreeCAD 26.3 keeps an Undo list for each document, and a step opened in one document records nothing of the others: Undo
in the assembly brought the component back there while the subassembly kept it too. run() records the change in every
document it touches; Undo of it in one document does the same in the others, as long as it is their latest step. The
steps are known by an invisible mark at the end of their name.

Such a step has no Redo. A subassembly in an assembly copies its file's components by itself, and deletes the copies by
itself while its file is redone; the assembly's own Redo then works on objects that are gone, and FreeCAD closes.
"""

import FreeCAD as App
from PySide import QtCore

MARKS = ("\u200b", "\u200c")
_COUNT = [0]
_OBSERVER = []
_FILES = {}             # {step name: the names of the documents it was made in}


def _marked(name):
    _COUNT[0] += 1
    return name + "".join(MARKS[int(bit)] for bit in bin(_COUNT[0])[2:]) + MARKS[1]


def _is_marked(name):
    return name[-1:] == MARKS[1]


def _carrier(doc):
    """The object of doc that carries a number which each step changes. FreeCAD writes no step for a document in which
    nothing changed (a component reordered in the subassembly only), and Undo there took back the step before."""
    from . import asmcore, asmsteps
    obj = asmcore.assembly_of(doc) or (doc.Objects or [None])[0]
    if obj is not None:
        asmsteps._markable(obj)
    return obj


def _count_up(obj):
    from . import asmsteps
    if obj is not None:
        asmsteps._count[0] += 1
        setattr(obj, asmsteps.MARK, str(asmsteps._count[0]))


def _with_holders(docs):
    """docs and the open assemblies that hold one of them as a subassembly: their copies of its components change with
    it, and without this step that made steps of their own there."""
    if len(docs) < 2:
        return docs
    out, more = list(docs), True
    while more:
        more = [d for d in App.listDocuments().values() if d not in out and any(
            o.LinkedObject is not None and o.LinkedObject.Document in out for o in d.findObjects("Assembly::AssemblyLink"))]
        out += more
    return out


def run(name, docs, work):
    """work() with the step name open in each of docs. An error takes back what was done, in all of them."""
    if not _OBSERVER:
        _OBSERVER.append(_Together())
        App.addDocumentObserver(_OBSERVER[0])
    docs = _with_holders(list({d.Name: d for d in docs}.values()))
    if len(docs) > 1:
        name = _marked(name)
        _FILES[name] = [d.Name for d in docs]
    marks = [_carrier(d) for d in docs] if len(docs) > 1 else []
    for d in docs:
        d.openTransaction(name)
    try:
        for obj in marks:
            _count_up(obj)
        out = work()
    except Exception:
        from . import asmundo
        for d in docs:
            asmundo.abort(d)
        raise
    for d in docs:
        d.commitTransaction()
    return out


def undo(doc):
    """The Undo command on such a step: the files of the subassemblies first, then the assemblies that hold them, none of
    which follows by itself in between. True when it was one."""
    step = (doc.UndoNames or [""])[0] if doc is not None else ""
    if not _is_marked(step) or not _OBSERVER or doc.HasPendingTransaction:
        return False
    from . import asmundo
    left, late, docs = [doc], [], App.listDocuments()
    for name in _FILES.get(step, ()):
        d = docs.get(name)
        if d is not None and d is not doc:
            (left if d.UndoNames[:1] == [step] else late).append(d)
    if late:            # half a step would lose the component, or leave it in both files
        _refuse(late)
        return True
    together, names = _OBSERVER[0], [d.Name for d in left]
    together.busy = True
    try:
        while left:
            held = {d.Name: [o.LinkedObject.Document for o in d.findObjects("Assembly::AssemblyLink") if o.LinkedObject]
                    for d in left}
            d = next((d for d in left if not any(o in left for o in held[d.Name] if o is not d)), left[0])
            left.remove(d)
            asmundo.run(d, d.undo, list(left))
    finally:
        together.busy = False
        together.strays.clear()
    _finish(names)
    return True


def _refuse(late):
    import FreeCADGui as Gui
    from PySide import QtWidgets
    QtWidgets.QMessageBox.information(Gui.getMainWindow(), "Undo", "This step moved a component between files, and %s "
                                      "changed after it. Nothing was undone.\n\nUndo the later changes there first."
                                      % " and ".join("\"%s\"" % d.Label for d in late))


class _Together:
    """What a subassembly deletes by itself while its file is undone makes an Undo step of its own (a stray one) above the
    step that is to be taken back."""

    def __init__(self):
        self.busy = False
        self.strays = {}                # {document name: the steps made that way since the last Undo}

    def slotOpenTransaction(self, doc, name):
        if any(d.Transacting for d in App.listDocuments().values() if d is not doc):
            self.strays[doc.Name] = self.strays.get(doc.Name, 0) + 1

    def slotUndoDocument(self, doc):
        step = (doc.RedoNames or [""])[0]
        if self.busy:
            return
        if not _is_marked(step):
            self.strays.clear()
            return
        self.busy = True            # at once: a rebuild of the one before the other has followed would copy the old state
        try:
            done = [doc]
            for d in App.listDocuments().values():
                steps = d.UndoNames
                if d is doc or step not in steps:
                    continue
                if steps.index(step) > self.strays.get(d.Name, 0):
                    App.Console.PrintWarning("%s was changed again after this step: undo it there too.\n" % d.Label)
                    continue
                for _i in range(steps.index(step) + 1):
                    d.undo()
                done.append(d)
            QtCore.QTimer.singleShot(0, lambda names=[d.Name for d in done]: _finish(names))
        finally:
            self.busy = False
            self.strays.clear()

    def slotRedoDocument(self, doc):
        self.strays.clear()


def _finish(names):
    docs = [App.getDocument(n) for n in names if n in App.listDocuments()]
    for d in docs:
        if d.Objects and not d.HasPendingTransaction:
            d.openTransaction("Undo")       # a new step ends the Redo list, and taken back it leaves nothing itself
            d.Objects[0].Label2 += " "
            d.abortTransaction()
    for d in docs:
        d.recompute()
