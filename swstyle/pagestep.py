# SPDX-License-Identifier: LGPL-2.1-or-later
"""Cancel gives back the part as it was when the PropertyManager opened, whatever else was done meanwhile.

A page works in one undo step: OK keeps the step, Cancel drops it. Some things can be done beside an open
page and make a step of their own: a rename, a delete, Suppress, Material and others in the tree's menu, Tab
over the part. FreeCAD holds one step at a time, so that finished the page's step. Cancel then had nothing
left to drop and kept what was typed on the page, and what was typed after it was in no step at all.

Now the page gets a step again as soon as the other one is done, and Cancel takes back every step made since
the page opened. The status bar names the ones that were not the page's own.
"""
import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

HOOKED = "swPageStep"
_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


class _Page:
    def __init__(self, doc, step, title, button):
        self.doc, self.step, self.title, self.button = doc.Name, step, title, button
        self.others = []        # names of the steps other tools made while the page was open
        self.done = 0           # finished steps since the page opened, the page's own too
        self.late = 0           # steps the page itself finished on Cancel: its own, or the delete of what it made
        self.closing = ""       # "ok" or "cancel" from the press until the page is gone
        self.ids = [_id(doc)]   # the number of the page's step, and of every step it got after another one

    def open(self):
        """Its Cancel is the Cancel of the page on the screen."""
        from . import pmconfirm
        try:
            self.button.objectName()
            return bool(Gui.Control.activeDialog()) and pmconfirm._button("cancel") == self.button
        except RuntimeError:        # the button went with its page
            return False


_pages = {}         # document name -> _Page


def _id(doc):
    if hasattr(doc, "getBookedTransactionID"):
        return doc.getBookedTransactionID() or None
    active = App.getActiveTransaction()
    return active[1] if active else None


def same_step(doc, first, now):
    """True when now is the step the page began in, or the one it went on in after another tool's step."""
    page = _pages.get(doc.Name)
    return first == now or (page is not None and first in page.ids and now in page.ids)


class _Watch:
    def slotOpenTransaction(self, doc, name):
        page = _pages.get(doc.Name)
        if page is None or page.closing:
            return
        if not page.step:
            # Edit Feature on Mid-Surface, Trim Surface and Boundary Surface: the step starts with the first change
            if name in (page.title, "Edit " + page.title) and Gui.getDocument(doc.Name).getInEdit() is not None:
                page.step = name
        elif page.done and name != page.step:
            page.others.append(name)

    def slotCommitTransaction(self, doc):
        page = _pages.get(doc.Name)
        if page is None or not page.step:
            return
        if page.closing:
            page.late += 1
        else:
            page.done += 1
            QtCore.QTimer.singleShot(0, lambda: _again(page))

    def slotAbortTransaction(self, doc):
        page = _pages.get(doc.Name)
        if page is not None and page.step and not page.closing:
            QtCore.QTimer.singleShot(0, lambda: _again(page))

    def slotUndoDocument(self, doc):
        page = _pages.get(doc.Name)
        if page is not None and not page.closing and page.done:
            page.done -= 1

    def slotRedoDocument(self, doc):
        page = _pages.get(doc.Name)
        if page is not None and not page.closing:
            page.done += 1

    def slotDeletedDocument(self, doc):
        _pages.pop(doc.Name, None)


_watch = None


def _again(page):
    """What is typed on the page from here on belongs to a step again."""
    try:
        if _pages.get(page.doc) is not page or page.closing or not page.open():
            return
        doc = App.getDocument(page.doc)
        if App.ActiveDocument is doc and not App.getActiveTransaction() and not doc.HasPendingTransaction:
            doc.openTransaction(page.step)
            page.ids.append(_id(doc))
    except Exception as err:
        _fw_log("pagestep.py:again", err)


def _pressed(page, cancel):
    page.closing = "cancel" if cancel else "ok"
    QtCore.QTimer.singleShot(0, settle)


def settle():
    """The OK or Cancel of a page was pressed: it closed, or it was refused and the page is still there."""
    for page in [p for p in _pages.values() if p.closing]:
        if page.open():
            page.closing, page.late = "", 0
            continue
        if page.closing == "cancel":
            _take_back(page)
        if _pages.get(page.doc) is page:
            del _pages[page.doc]


def _take_back(page):
    try:
        doc = App.listDocuments().get(page.doc)
        if doc is None or not page.done:
            return
        step = App.getActiveTransaction()
        if step and step[0] != page.step:
            _fw_log("pagestep.py:next tool", "%s started before the page was gone" % step[0])
            return
        from . import asmundo
        if step:
            asmundo.abort(doc)
        elif doc.HasPendingTransaction:
            page.late += 1          # the page deleted the new feature outside any step: Undo finishes that one first
        for _ in range(min(page.done + page.late, len(doc.UndoNames))):
            asmundo.run(doc, doc.undo)
        others = list(dict.fromkeys(page.others))
        if others:
            text = "Cancel also took back: %s" % ", ".join(others)
            # after the page's own last words and the hint that follows it
            QtCore.QTimer.singleShot(400, lambda: Gui.getMainWindow().statusBar().showMessage(text, 8000))
    except Exception as err:
        _fw_log("pagestep.py:cancel", err)


def watch(view, title):
    """Called on every refresh of an open page; does its work once per page."""
    from . import asmcore, contextbar, flyouttree, pmconfirm, pmlast, refnest
    if pmlast._skip(title) or refnest.busy():       # Plane over an Extrude page works in the step of that page
        return
    if contextbar.sketch_in_edit() is not None:
        return              # what is done in a sketch makes steps of its own, and these stay. With the sketch's first step open
                            # again after each of them (Hole Wizard positions), Smart Dimension took no second dimension
    button = pmconfirm._button("cancel")
    if button is None or button.property(HOOKED):
        return
    button.setProperty(HOOKED, True)
    doc, step = App.ActiveDocument, App.getActiveTransaction()
    if doc is None or asmcore.is_assembly(doc) or flyouttree.is_drawing(doc):
        return              # their pages place things one by one, each in its own step, and these stay
    global _watch
    if _watch is None:
        _watch = _Watch()
        App.addDocumentObserver(_watch)
    page = _pages[doc.Name] = _Page(doc, step[0] if step else "", title, button)
    button.pressed.connect(lambda: _pressed(page, True))
    button.clicked.connect(lambda *_a: settle())        # the page is gone by now, and no other tool has started
    for ok in pmlast._accept_buttons(view):
        ok.pressed.connect(lambda: _pressed(page, False))
