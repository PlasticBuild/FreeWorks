# SPDX-License-Identifier: LGPL-2.1-or-later
"""extapps/64: FreeCADGui.getMainWindow() without its connection leak.

In FreeCAD 1.1.4 every call of FreeCADGui.getMainWindow() connects one more handler to the main window's destroyed
signal, and nothing ever removes it (10,000 calls -> 10,000 connections; the same Python object comes back each time).
The add-on asks for the main window from its timers and event handlers, about 80 times a second while FreeCAD is in use,
so the main window gathered hundreds of thousands of connections over a working day (memory that grows with time, and a
long pause when FreeCAD closes and they are all called).

install() puts a stand-in in its place: it hands back the object FreeCAD handed back the first time, while that window
still exists, and asks FreeCAD again otherwise (before the window is there, after it is gone). It is the same object a
call would have returned, so nothing that uses it can tell the difference. It is also faster (0.2 us instead of 4.4 us).
Switch: Preferences/Mod/FreeWorks MainWindowCacheOff = True (read at start)."""
import FreeCADGui as Gui

try:
    from shiboken6 import isValid as _is_valid
except ImportError:                     # pragma: no cover
    try:
        from shiboken2 import isValid as _is_valid
    except ImportError:
        _is_valid = None

_orig = None
_cached = [None]


def get_main_window():
    w = _cached[0]
    if w is not None:
        try:
            if _is_valid(w):
                return w
        except Exception:
            pass
        _cached[0] = None
    w = _orig()
    if w is not None and _is_valid is not None:
        _cached[0] = w
    return w


def install():
    global _orig
    if _orig is not None or _is_valid is None:
        return False
    try:
        import FreeCAD as App
        if App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("MainWindowCacheOff", False):
            return False
    except Exception:
        pass
    _orig = Gui.getMainWindow
    get_main_window.__doc__ = _orig.__doc__
    Gui.getMainWindow = get_main_window
    return True
