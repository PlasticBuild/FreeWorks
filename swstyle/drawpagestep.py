# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Undo step of a drawing's open PropertyManager page.

A page opens its Undo step when it comes up. Undo, Redo and some commands end that step while the page is still there. What
was placed or changed on the page after that was in no step: the next Undo took back an older one, for example the
front view, and left the projected view without a sheet.

The next thing the user does on the page, or on the sheet for it, opens the step again. Not before: what FreeWorks does by
itself after an Undo would get into that step, and Redo would be lost. When Undo took away the view or the sheet the page
is about, the page closes.
"""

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

_OBSERVER = []


def _is_open(panel):
    from . import drawings as D
    return bool(D.SHOWN) and D.SHOWN[0] is panel and D.page_is_open(panel)


def _page_of(doc):
    """The page of doc that is open now, else None."""
    from . import drawings as D
    panel = D.SHOWN[0] if D.SHOWN else None
    return panel if panel is not None and getattr(panel, "doc", None) is doc and _is_open(panel) else None


def _alive(o):
    try:
        return bool(o.Name)
    except ReferenceError:
        return False


def book(panel):
    """What comes now on the open page is in its step."""
    if _is_open(panel) and not panel.doc.HasPendingTransaction:
        panel.doc.openTransaction(panel.TITLE)


def wait_behind(panel):
    """Another window is in front of panel's page. Its step, still empty, ends: what the drawing does when the part changes there
    is not the page's. The next thing done on the page opens it again."""
    if getattr(panel, "behind", False) or getattr(panel, "clicks", None) is None or panel.doc.HasPendingTransaction:
        return
    panel.behind = True
    panel.doc.abortTransaction()
    _ended(panel.doc)


def one_each(panel):
    """A page that stays for more views: each one is a step of its own, see place()."""
    panel.keep_placing = True
    if not panel.doc.HasPendingTransaction:
        panel.doc.abortTransaction()            # the page's own, still empty: the center marks of the view before go there


def place(panel, make):
    """make() places one more view on the page."""
    if not getattr(panel, "keep_placing", False):
        return make()
    panel.doc.openTransaction(panel.TITLE)
    try:
        return make()
    finally:
        panel.doc.commitTransaction()


class _Input(QtCore.QObject):
    """Watches the fields of a page whose step has ended."""

    def __init__(self, panel):
        super().__init__(panel.form)
        self.panel = panel
        for w in [panel.form] + panel.form.findChildren(QtWidgets.QWidget):
            w.installEventFilter(self)

    def eventFilter(self, obj, event):
        try:
            if event.type() in (QtCore.QEvent.MouseButtonPress, QtCore.QEvent.KeyPress, QtCore.QEvent.Wheel):
                book(self.panel)
        except Exception as _fw_err:
            _fw_log("drawpagestep.py:input", _fw_err)
        return False


def _ended(doc, tries=100):
    """doc's step has ended while a page of it is open."""
    try:
        panel = _page_of(doc) if doc.Name in App.listDocuments() else None
        if panel is None or panel.clicks.owner is None:
            return                              # no page, or one that is just closing
        if doc.Recomputing or doc.Transacting:
            if tries:
                QtCore.QTimer.singleShot(50, lambda: _ended(doc, tries - 1))
            return
        from . import drawings as D
        panel.made = [o for o in panel.made if _alive(o)]
        if getattr(panel, "last", None) is not None and not _alive(panel.last):
            panel.last = None                   # the note placed last
        about = [panel.page, getattr(panel, "parent", None)] + (D.PICKED[1:2] if D.PICKED[:1] == [panel] else [])
        if not all(_alive(o) for o in about if o is not None):
            panel.reject()
        elif getattr(panel, "_input", None) is None:
            panel._input = _Input(panel)
    except Exception as _fw_err:
        _fw_log("drawpagestep.py:ended", _fw_err)


class _Ends:
    def slotCommitTransaction(self, doc):
        try:
            if _page_of(doc) is not None:
                QtCore.QTimer.singleShot(0, lambda: _ended(doc))
        except Exception as _fw_err:
            _fw_log("drawpagestep.py:end", _fw_err)

    slotUndoDocument = slotRedoDocument = slotCommitTransaction


def follow(panel):
    """panel has come up."""
    if not _OBSERVER:
        _OBSERVER.append(_Ends())
        App.addDocumentObserver(_OBSERVER[0])
    accept = panel.accept

    def in_step():
        book(panel)
        return accept()
    panel.accept = in_step
