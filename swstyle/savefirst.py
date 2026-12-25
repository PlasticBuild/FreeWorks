# SPDX-License-Identifier: LGPL-2.1-or-later
"""Tools that save a file on the way (Insert Components, Design Library, Derive Part, Insert into New Part, Save Assembly
in External File) never write over a file that is open in another document. FreeCAD's own box allows it: from then on two
open documents write the same file, a drawing of it loses its model, and FreeCAD ends when such a drawing is opened."""
import os

import FreeCAD as App
import FreeCADGui as Gui


def save(doc):
    """FreeWorks' Save As box for doc, the document in front before stays in front. True when it was saved."""
    from . import saveas
    front = App.ActiveDocument.Name if App.ActiveDocument is not None else ""
    try:
        App.setActiveDocument(doc.Name)
        Gui.ActiveDocument = Gui.getDocument(doc.Name)
        return bool(saveas.save_as(doc)) and bool(doc.FileName)
    finally:
        if front in App.listDocuments():
            App.setActiveDocument(front)
            Gui.ActiveDocument = Gui.getDocument(front)


def free(path, title="Save As"):
    """False, with a message, when another open document is the file at path."""
    from PySide import QtWidgets
    from . import saveas
    other = saveas._open_elsewhere(None, path)
    if other is None:
        return True
    text = ("%s is open in FreeCAD (%s). Close it first, or save under a different name."
            % (os.path.basename(path), other.Label))
    App.Console.PrintWarning("FreeCAD: %s: %s\n" % (title, text))
    QtWidgets.QMessageBox.warning(Gui.getMainWindow(), title, text)
    return False


class _OneFile:
    """Two open documents never keep one file. FreeWorks' own tools refuse it (free, save above), a macro's saveAs does not
    ask: the document that had the file until then becomes a document that is not saved yet."""

    def slotFinishSaveDocument(self, doc, path):
        try:
            if not path or not doc.FileName or not _same(doc.FileName, path):
                return                          # a copy or a recovery file
            for other in list(App.listDocuments().values()):
                if other is not doc and other.Name != doc.Name and other.FileName and _same(other.FileName, path):
                    self.part(other, doc, path)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: savefirst: %s\n" % error)

    def part(self, other, doc, path):
        from . import filelock
        other.FileName = ""
        if filelock.enabled():
            filelock.release(other.Name)
            filelock.take(doc)
        gui = Gui.getDocument(other.Name) if App.GuiUp else None
        if gui is not None:
            gui.Modified = True
        text = ("%s was open when another document was saved to that file. What was open before stays open (%s) but has no "
                "file any more: save it under a new name to keep it." % (os.path.basename(path), other.Label))
        App.Console.PrintWarning("FreeCAD: %s\n" % text)
        if App.GuiUp:
            Gui.getMainWindow().statusBar().showMessage(text, 10000)


def _same(one, two):
    """Asked for every open document at every save: the names first, they cost no visit to the disk."""
    if os.path.basename(one).lower() != os.path.basename(two).lower():
        return False
    try:
        if os.path.normcase(os.path.realpath(one)) == os.path.normcase(os.path.realpath(two)):
            return True
        first, second = os.stat(one), os.stat(two)
        # some network and cloud drives on Windows give every file the number 0
        return bool(first.st_ino) and os.path.samestat(first, second)
    except OSError:
        return False


_watch = _OneFile()
_installed = [False]


def install():
    if not _installed[0]:
        _installed[0] = True
        App.addDocumentObserver(_watch)
