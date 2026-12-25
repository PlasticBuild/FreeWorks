"""One working "a document finished opening" hook for the whole add-on.

FreeCAD 1.1 never sends slotStartRestoreDocument / slotFinishRestoreDocument to Python document
observers, so every module that waited for them did nothing when a file opened. This module watches
what FreeCAD does send: slotCreatedDocument (the document exists, Restoring is True while the file
is read), slotActivateDocument (the file may become active before it is done) and, should FreeCAD
ever send it, slotFinishRestoreDocument. From the first of those it polls the document every 100 ms
until Restoring is False and its Gui document exists, then calls every registered callback once per
document, in registration order, each in its own try. A document opened before install() ran (a
file given to FreeCAD at start) is reported when install() runs.

    from . import restorehook
    restorehook.on_restored(my_function)        # my_function(doc) after the file has opened
    restorehook.on_restored(other, delay=600)   # 600 ms later still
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

import time

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

POLL_MS = 100
GIVE_UP_S = 120          # a huge file: stop polling after this long and report it anyway
_callbacks = []          # [(callback, delay ms)]
_fired = {}              # document name -> reported document
_polling = {}            # document name -> (document, start time)
_observer = []
_timer = []


def on_restored(callback, delay=0):
    """Registers callback(doc) for every document that finishes opening; returns callback."""
    for cb, _d in _callbacks:
        if cb is callback:
            return callback
    _callbacks.append((callback, int(delay)))
    install()
    return callback


def later_in_document(doc, delay, callback, *args):
    """A delayed drawing refresh belongs to the instance that queued it."""
    name = doc.Name

    def run():
        if App.listDocuments().get(name) is doc:
            callback(name, *args)

    QtCore.QTimer.singleShot(delay, run)


def remove(callback):
    _callbacks[:] = [entry for entry in _callbacks if entry[0] is not callback]


def fired(name):
    return name in _fired


def _gui(name):
    try:
        return Gui.getDocument(name)
    except Exception:
        return None


def _ready(doc):
    try:
        if getattr(doc, "Restoring", False):
            return False
    except Exception as _fw_err:
        _fw_log("restorehook.py:73", _fw_err)
    return _gui(doc.Name) is not None or not App.GuiUp


def _report(doc):
    name = doc.Name
    if not _observer or _fired.get(name) is doc:
        return
    owner = _observer[0]
    _fired[name] = doc
    if name in _polling and _polling[name][0] is doc:
        _polling.pop(name)
    for registration in tuple(_callbacks):
        _, delay = registration
        if delay:
            QtCore.QTimer.singleShot(delay, lambda entry=registration: _call(owner, entry, name, doc))
        else:
            _call(owner, registration, name, doc)


def _call(owner, registration, name, doc):
    if (not _active(owner) or not any(entry is registration for entry in _callbacks)
            or App.listDocuments().get(name) is not doc):
        return
    cb, _ = registration
    try:
        cb(doc)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: after open, %s: %s\n" % (getattr(cb, "__name__", cb), error))


def _watch(doc):
    """A document that is opening (or may be): poll it until it is ready."""
    name = doc.Name
    previous = _polling.get(name)
    if not _observer or _fired.get(name) is doc or (previous is not None and previous[0] is doc):
        return
    _polling[name] = (doc, time.monotonic())
    _ensure_timer()


def opening(doc):
    """doc is a file that has not finished opening."""
    return doc.Name in _polling and _polling[doc.Name][0] is doc


def _active(owner):
    return bool(_observer) and _observer[0] is owner


def _tick(owner):
    if not _active(owner):
        return
    for name, entry in tuple(_polling.items()):
        if not _active(owner):
            return
        if _polling.get(name) is not entry:
            continue
        doc, start = entry
        if App.listDocuments().get(name) is not doc:
            _polling.pop(name)
        elif _ready(doc) or time.monotonic() - start > GIVE_UP_S:
            _report(doc)
    if _active(owner) and not _polling and _timer:
        _timer[0].stop()


def _ensure_timer():
    if not _timer:
        t = QtCore.QTimer()
        t.setInterval(POLL_MS)
        owner = _observer[0]
        t.timeout.connect(lambda: _tick(owner))
        _timer.append(t)
    if not _timer[0].isActive():
        _timer[0].start()


class _Observer:
    def slotCreatedDocument(self, doc):
        if not _active(self):
            return
        # a new empty document is not an opened file: only one that is restoring, or has a file
        try:
            restoring = bool(getattr(doc, "Restoring", False)) or bool(doc.FileName)
        except Exception:
            restoring = False
        if restoring:
            _watch(doc)
        elif App.GuiUp:         # (without a window nothing runs a delayed call: it waited until Python was gone, and FreeCAD ended with a crash)
            # FreeCAD sets Restoring right after creating the document: look again in a moment
            QtCore.QTimer.singleShot(0, lambda name=doc.Name: _late_check(self, name, doc))

    def slotActivateDocument(self, doc):
        if not _active(self):
            return
        # only a document still restoring: a new document that was just saved has a FileName too
        try:
            if getattr(doc, "Restoring", False) and _fired.get(doc.Name) is not doc:
                _watch(doc)
        except Exception as _fw_err:
            _fw_log("restorehook.py:150", _fw_err)

    def slotFinishRestoreDocument(self, doc):
        if _active(self):
            _report(doc)

    def slotDeletedDocument(self, doc):
        if not _active(self):
            return
        name = doc.Name
        if _fired.get(name) is doc:
            _fired.pop(name)
        entry = _polling.get(name)
        if entry is not None and entry[0] is doc:
            _polling.pop(name)


def _late_check(owner, name, doc):
    if not _active(owner) or App.listDocuments().get(name) is not doc:
        return
    try:
        if getattr(doc, "Restoring", False) or doc.FileName:
            _watch(doc)
    except Exception as _fw_err:
        _fw_log("restorehook.py:166", _fw_err)


def install():
    if _observer:
        return
    _observer.append(_Observer())
    try:
        App.addDocumentObserver(_observer[0])
    except Exception:
        _observer.clear()
        raise
    for doc in App.listDocuments().values():
        try:
            if doc.FileName:
                _watch(doc)
        except Exception as _fw_err:
            _fw_log("restorehook.py:179", _fw_err)


def remove_all():
    if _observer:
        owner = _observer.pop()
        try:
            App.removeDocumentObserver(owner)
        except Exception as _fw_err:
            _fw_log("restorehook.py:187", _fw_err)
    if _timer:
        timer = _timer.pop()
        try:
            timer.stop()
            timer.deleteLater()
        except RuntimeError as error:
            _fw_log("restorehook.py:remove-timer", error)
    _callbacks.clear()
    _fired.clear()
    _polling.clear()
