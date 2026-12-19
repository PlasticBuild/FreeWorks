# SPDX-License-Identifier: LGPL-2.1-or-later
"""taskbox-fix-1217: keep a Python reference to every Python-made object inside a FreeCAD page until Qt has deleted it.

The crash class (startpage-fix-1217, shibfix-1217): FreeCAD deletes one of its pages in C++ (the Start page, a task
panel box on every PropertyManager close), and a PySide wrapper of one of our objects inside it is released while Qt
tears the page down (Shiboken releaseWrapper SEGV). A wrapper that Python still holds cannot be freed in the middle of
that teardown: Qt deletes the C++ side, shiboken marks the wrapper invalid, and Python drops it later, here, once
shiboken.isValid() says it is gone. That is the safe order.

hold_under(root): every object under root that Python created is held. Held objects whose C++ side is gone are
dropped on each call (and by prune()). Switch: Mod/FreeWorks HoldPageObjects (default on, read once)."""
from PySide import QtCore

try:
    import shiboken6 as _shiboken
except ImportError:         # pragma: no cover
    try:
        import shiboken2 as _shiboken
    except ImportError:
        _shiboken = None

_HELD = {}          # id(obj) -> obj
_on = []


def enabled():
    if not _on:
        try:
            import FreeCAD
            _on.append(FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("HoldPageObjects", True))
        except Exception:
            _on.append(True)
    return _on[0] and _shiboken is not None


def prune():
    """Drop the objects Qt has deleted (their wrappers are invalid: releasing them now is safe) and those taken out of
    every parent (T3)."""
    dead = [k for k, o in _HELD.items() if not _valid(o) or _parentless(o)]
    for k in dead:
        _HELD.pop(k, None)
    return len(dead)


def _parentless(o):
    """quitguard r2 (review REVIEW-TASKBOX T3): the add-on retires widgets with hide(); setParent(None) and lets
    Python delete them when the last reference goes. Held, they would live for ever: let go, Python owns them again."""
    try:
        return o.parent() is None
    except Exception:
        return True


def _valid(o):
    try:
        return bool(_shiboken.isValid(o))
    except Exception:
        return False


def hold_under(root):
    """Hold every Python-made QObject under root (root itself too, if Python made it). Returns how many are held."""
    if not enabled() or root is None:
        return 0
    prune()
    try:
        found = root.findChildren(QtCore.QObject)
    except RuntimeError:
        return len(_HELD)
    for o in found:
        try:
            if _shiboken.createdByPython(o):
                k = id(o)
                if _HELD.get(k) is not o:
                    _HELD[k] = o
        except Exception:
            continue
    return len(_HELD)


def stats():
    return {"held": len(_HELD), "on": bool(_on and _on[0])}


def install():
    """holdguard-quit r1: no quit hold. Since quitguard r2 it was never connected (install() ran before the
    QApplication existed) and every quit gate passed without it; holding all of the main window at quit would make a
    wrapper for every object under it (findChildren) right before Qt deletes them, the dead-wrapper crash family.
    Kept as a no-op for callers. hold_under()/prune() (task panel pages, post routine) are unchanged."""
    return


_installed = []
