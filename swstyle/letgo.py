# SPDX-License-Identifier: LGPL-2.1-or-later
"""letgo-1218: let go of a findChildren() result list that was only read.

PySide makes the object a search starts from the shiboken parent of every result; for objects FreeCAD made in C++
that link is the result wrapper's only owner, so each search leaves a wrapper behind for every object it found, and
they turn into dead wrappers when FreeCAD deletes the objects (1.1.4 soak: ~26 a cycle). A global fix (every search)
made memory grow faster: code elsewhere hooks a widget again when it sees a new wrapper (speed-053/findsafe/). So
only call sites whose results are read and dropped call this, after their loop: for each result FreeCAD made, with no
Python attributes and no weak references, the parent link is dropped (shiboken removeParent, looked up by deadwraps in
the library already loaded). A result still held elsewhere stays alive as before.
Switch: Mod/FreeWorks SearchLetGo (default on, live). Off = PySide's own behaviour.
"""
import gc
import threading
import weakref

STATS = {"calls": 0, "let_go": 0}
_main = threading.main_thread()
_fn = [None, False]


def _on():
    try:
        import FreeCAD
        return FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("SearchLetGo", True)
    except Exception:
        return False


def _remove_parent():
    if not _fn[1]:
        _fn[1] = True
        try:
            from . import deadwraps
            _fn[0] = deadwraps._resolve()
        except Exception:
            _fn[0] = None
    return _fn[0]


def let_go(found):
    """found: the list findChildren() returned, no longer needed by the caller."""
    if not found or threading.current_thread() is not _main or not _on():
        return
    fn = _remove_parent()
    if fn is None:
        return
    try:
        import shiboken6 as sb
    except ImportError:
        return
    by_python, owned, valid, weak_count = sb.createdByPython, sb.ownedByPython, sb.isValid, weakref.getweakrefcount
    base, referents = sb.Object, gc.get_referents
    n = 0
    for obj in found:
        try:
            # r2: never one Python owns (a C++ object reparented to None from Python): if its wrapper then went, it
            # would delete the object
            if not valid(obj) or by_python(obj) or owned(obj) or getattr(obj, "__dict__", None) or weak_count(obj):
                continue
            # r2: never a wrapper that is itself a parent of other wrappers (an earlier search started from it):
            # when it goes, shiboken invalidates those children although their objects still live (26.3 quit runs:
            # "Internal C++ object (QTreeWidget) already deleted" on the tree the rollback bar holds, then a crash)
            if any(isinstance(r, base) for r in referents(obj)):
                continue
            fn(id(obj), False, False)
            n += 1
        except Exception:
            continue
    STATS["calls"] += 1
    STATS["let_go"] += n
