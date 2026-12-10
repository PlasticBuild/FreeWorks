# SPDX-License-Identifier: LGPL-2.1-or-later
"""Taking a node out of a Coin group a little later, after the action going through that group has finished.

Coin cannot have a child taken out of a group while an action is going through it: SoChildList::traverse
fixes its last index before the loop, so a removal mid-loop leaves a slot past the shortened list, which a
release build fills with NULL and then traverses (a segfault in SoAction::traverse). A pointer move or a
click runs FreeCAD's selection and preselection observers inside the view's event traversal of the scene
root, so an overlay taken off the root from such an observer crashed FreeCAD (GitHub issue #17, hover).
detach_later() keeps the parent and the node alive and removes the node on the next event-loop turn."""

_PENDING = []


def _fw_log(site, err):
    try:
        __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def _remove(parent, node):
    try:
        if parent.findChild(node) >= 0:
            parent.removeChild(node)
    except Exception as _fw_err:
        _fw_log("scenedetach.py:remove", _fw_err)


def flush():
    """Takes out every node waiting (also called by checks that need the scene settled at once)."""
    items = list(_PENDING)
    del _PENDING[:]
    for parent, node in items:
        _remove(parent, node)


def detach_later(parent, node):
    """parent.removeChild(node) once the current Coin traversal is over: safe from any observer or callback."""
    if parent is None or node is None:
        return
    try:
        from PySide import QtCore
        if QtCore.QCoreApplication.instance() is None:
            raise RuntimeError("no event loop")
    except Exception:
        _remove(parent, node)             # no event loop (FreeCADCmd): nothing is traversing
        return
    _PENDING.append((parent, node))
    if len(_PENDING) == 1:
        QtCore.QTimer.singleShot(0, flush)


def pending():
    return len(_PENDING)
