# SPDX-License-Identifier: LGPL-2.1-or-later
"""infoleak r2: FreeCAD.listDocuments() without its string leak.

ApplicationPy::sListDocuments (FreeCAD 1.1.x, 26.x, main) makes a new string for each document's name and never releases
it, so every call leaks one string per open document. The add-on asks about 530 places (status polls, rollback bar,
drawing sheet, sketch status), several times a second; in a long session it adds up to some 170 kB a work cycle.

install() puts a stand-in in its place. It keeps the open documents from a document observer (created -> added,
deleted -> checked with getDocument, which does not leak, on the next call) and hands back a new dict in FreeCAD's
order (by name): the same documents a call would have returned. listDocuments(True) (dependency order) and any call once
FreeCAD is quitting go to FreeCAD's own function. Once a minute the list is checked against FreeCAD's own (one call,
CHECKS/MISMATCH count it) and taken from it if they differ.
Switch: Preferences/Mod/FreeWorks ListDocumentsCache (default on; read at start)."""
import time

import FreeCAD as App

_orig = None
_docs = {}                  # name -> document (handed back sorted by name: FreeCAD's DocMap is a std::map)
_gone = set()               # names deleted but maybe still in FreeCAD's map (signalDeleteDocument comes first)
_last = [0.0]
CHECK_EVERY = 60.0
STATS = {"calls": 0, "checks": 0, "mismatch": 0}


class _Observer:
    def slotCreatedDocument(self, doc):
        try:
            _docs[doc.Name] = doc
            _gone.discard(doc.Name)
        except Exception:
            _last[0] = 0.0

    def slotDeletedDocument(self, doc):
        try:
            _gone.add(doc.Name)
        except Exception:
            _last[0] = 0.0


_observer = _Observer()


def _quitting():
    import sys
    td = sys.modules.get(__package__ + ".teardown")
    try:
        return td is not None and td.closing()
    except Exception:
        return False


def _resync(first=False):
    real = _orig()
    if not first:                       # r3 (lead N1): install's own first sync compares against an empty cache
        STATS["checks"] += 1
        if sorted(real) != sorted(_docs) or any(real[k] is not _docs.get(k) for k in real):
            STATS["mismatch"] += 1
    _docs.clear()
    _docs.update(real)
    _gone.intersection_update(real)     # one that is closing just now is still in FreeCAD's list: looked at again next time
    _last[0] = time.monotonic()
    return real


def list_documents(*args, **kwargs):
    if args or kwargs or _quitting():
        return _orig(*args, **kwargs)
    STATS["calls"] += 1
    if time.monotonic() - _last[0] > CHECK_EVERY:
        return dict(_resync())
    for name in list(_gone):
        try:
            App.getDocument(name)
        except Exception:
            _docs.pop(name, None)
            _gone.discard(name)
    return {k: _docs[k] for k in sorted(_docs)}


def install():
    global _orig
    if _orig is not None:
        return False
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ListDocumentsCache", True):
            return False
    except Exception:
        pass
    try:
        App.addDocumentObserver(_observer)
    except Exception:
        return False
    _orig = App.listDocuments
    list_documents.__doc__ = _orig.__doc__
    _resync(first=True)
    App.listDocuments = list_documents
    return True
