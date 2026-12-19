# SPDX-License-Identifier: LGPL-2.1-or-later
# deadwraps (post-release, 12-18): let go of the Python wrappers of Qt objects that Qt already deleted.
#
# PySide's QObject.findChildren()/findChild() tie every object they return to the object searched ("parent" link
# in shiboken, typesystem <parent index="this" action="add"/>). Our PM code searches the Tasks view and its panels
# many times per PM (about 30 call sites in 15 modules). When FreeCAD later deletes the page, shiboken marks those
# wrappers dead (isValid False) but the live Tasks view wrapper still holds them: ~780 dead Python objects per PM
# open/close, and the same again for every closed document (FreeCAD 26.3 keeps its panel), for the whole session.
# Stock FreeCAD has no such wrappers (NOTE-DEADPANELS follow-up, speed-053/pmpanels/).
#
# This module only drops that link for wrappers that are ALREADY DEAD: shiboken's own removeParent(child, False,
# False), the call a Python setParent(None) makes, through ctypes. No Qt object is deleted or reparented and no live
# wrapper is touched. It runs ~2 s after a PM page is styled and after a document closes, never while FreeCAD
# quits. Switch: Mod/FreeWorks DeadWrapperRelease (default on). If the shiboken library or the function is not
# found (other PySide builds, macOS), nothing runs.
# r2 (review of the forced-exit owner): the call goes through ctypes.PyDLL (keeps the GIL: shiboken changes Python
# reference counts), and only a shiboken library this process already loaded is used (Linux RTLD_NOLOAD, Windows
# K32EnumProcessModules + the module's own handle): no shiboken*.dll is ever opened from a folder.
import gc
import os
import sys

import FreeCAD as App
from PySide import QtCore, QtWidgets

STATS = {"runs": 0, "freed": 0, "holders": 0, "last_ms": 0.0, "max_ms": 0.0, "ready": None, "why": ""}
_state = {"timer": None, "fn": None, "obs": None, "installed": False, "views": [], "full": False}
_DELAY_MS = 2000
_NAMES = (
    "_ZN8Shiboken6Object12removeParentEP9SbkObjectbb",           # Linux / gcc, clang
    "?removeParent@Object@Shiboken@@YAXPEAUSbkObject@@_N1@Z",      # Windows / MSVC x64
)


def _log(where, err):
    try:
        App.Console.PrintLog("FreeCAD: deadwraps %s: %r\n" % (where, err))
    except Exception:
        pass


def _on():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DeadWrapperRelease", True)
    except Exception:
        return False


def _pref_bool(name, default):
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(name, default)
    except Exception:
        return default


def _closing():
    td = sys.modules.get("swstyle.teardown")
    try:
        return bool(td is not None and td.closing())
    except Exception:
        return True


def _shiboken():
    try:
        import shiboken6 as sb
    except ImportError:
        import shiboken2 as sb
    return sb


def _win_modules():
    """(path, handle) of every shiboken*.dll this process has ALREADY loaded (never loads one)."""
    import ctypes
    from ctypes import wintypes
    found = []
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        proc = k32.GetCurrentProcess
        proc.restype = wintypes.HANDLE
        enum = k32.K32EnumProcessModules
        enum.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.HMODULE), wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
        enum.restype = wintypes.BOOL
        name = k32.GetModuleFileNameW
        name.argtypes = [wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD]
        name.restype = wintypes.DWORD
        size = 1024
        while True:
            mods = (wintypes.HMODULE * size)()
            need = wintypes.DWORD(0)
            if not enum(proc(), mods, ctypes.sizeof(mods), ctypes.byref(need)):
                return found
            if need.value <= ctypes.sizeof(mods):
                break
            size = need.value // ctypes.sizeof(wintypes.HMODULE) + 16
        buf = ctypes.create_unicode_buffer(1024)
        for i in range(need.value // ctypes.sizeof(wintypes.HMODULE)):
            h = mods[i]
            if not h or not name(h, buf, 1024):
                continue
            base = os.path.basename(buf.value).lower()
            if base.startswith("shiboken") and base.endswith(".dll"):
                found.append((buf.value, h))
    except Exception as err:
        _log("modules", err)
    return found


def _loaded_libraries():
    """ctypes.PyDLL handles on the shiboken C++ library this process already loaded (not the Python module
    Shiboken.*). PyDLL keeps the GIL during the call: removeParent changes Python reference counts (r2 review)."""
    import ctypes
    libs = []
    if sys.platform.startswith("linux"):
        paths = []
        try:
            with open("/proc/self/maps") as maps:
                for line in maps:
                    path = line.rsplit(None, 1)[-1]
                    if "libshiboken" in os.path.basename(path) and path not in paths:
                        paths.append(path)
        except OSError as err:
            _log("maps", err)
        mode = getattr(os, "RTLD_NOW", 2) | getattr(os, "RTLD_NOLOAD", 4)     # NOLOAD: only if already loaded
        for path in paths:
            try:
                libs.append(ctypes.PyDLL(path, mode=mode))
            except OSError as err:
                _log("load", err)
    elif sys.platform == "win32":
        for path, handle in _win_modules():
            try:
                libs.append(ctypes.PyDLL(path, handle=handle))     # the loaded module, by its handle
            except OSError as err:
                _log("load", err)
    return libs


def _resolve():
    """shiboken's removeParent(SbkObject*, bool giveOwnershipBack, bool keepReference), or None."""
    if STATS["ready"] is not None:
        return _state["fn"]
    STATS["ready"] = False
    try:
        import ctypes
        for lib in _loaded_libraries():
            for name in _NAMES:
                fn = getattr(lib, name, None)
                if fn is not None:
                    fn.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_bool]
                    fn.restype = None
                    _state["fn"] = fn
                    STATS["ready"] = True
                    return fn
        _log("resolve", "removeParent not found")
    except Exception as err:
        _log("resolve", err)
    return None


def _roots(full):
    """(deep, shallow). After a PM: the task views are walked through (the dead PM wrappers sit under them and their
    pages) and the top-level widgets only one level (their own findChildren() results): ~4 ms. After a document
    closed (full): everything under the top-level widgets, also the closed views in the MDI area: up to ~55 ms on
    FreeCAD 1.1.4 (17k wrappers), once per closed document."""
    app = QtWidgets.QApplication.instance()
    if app is None:
        return [], []
    if full:
        return list(app.topLevelWidgets()), []
    views = [v for v in _state.get("views", []) if _valid(v)]
    if not views:
        views = [w for w in app.allWidgets() if w.inherits("Gui::TaskView::TaskView")]
        _state["views"] = views
    return list(views), list(app.topLevelWidgets())


def _valid(obj):
    try:
        return _shiboken().isValid(obj)
    except Exception:
        return False


def release(why="", full=True):
    """Drop the parent link of every dead wrapper still held by a live wrapper reachable from the top-level
    widgets. Returns how many links were dropped."""
    if not _on() or _closing():
        return 0
    fn = _resolve()
    if fn is None:
        return 0
    import time
    t0 = time.perf_counter()
    sb = _shiboken()
    base = sb.Object
    is_valid = sb.isValid
    todo, shallow = _roots(full)
    seen = set()
    dead = []
    try:
        for holder in shallow:
            seen.add(id(holder))
            for child in gc.get_referents(holder):
                if isinstance(child, base) and id(child) not in seen and not is_valid(child):
                    seen.add(id(child))
                    dead.append(child)
        seen.difference_update(id(v) for v in todo)
        while todo:
            holder = todo.pop()
            if id(holder) in seen:
                continue
            seen.add(id(holder))
            for child in gc.get_referents(holder):
                if not isinstance(child, base) or id(child) in seen:
                    continue
                if is_valid(child):
                    todo.append(child)
                else:
                    seen.add(id(child))
                    dead.append(child)
        n = len(dead)
        for i in range(n):
            fn(id(dead[i]), False, False)   # no-op when the wrapper has no parent link
    except Exception as err:
        _log("release", err)
        n = 0
    finally:
        del dead[:]
        del todo[:]
        del shallow[:]
    ms = (time.perf_counter() - t0) * 1000.0
    STATS["runs"] += 1
    STATS["freed"] += n
    STATS["holders"] = len(seen)
    STATS["last_ms"] = ms
    STATS["max_ms"] = max(STATS["max_ms"], ms)
    STATS["why"] = why
    if n:
        try:
            App.Console.PrintLog("FreeCAD: deadwraps %s: %d dead wrappers let go (%.1f ms)\n" % (why, n, ms))
        except Exception:
            pass
    return n


def _tick():
    full = _state["full"]
    _state["full"] = False
    release("document closed" if full else "PM", full)


def soon(ms=_DELAY_MS, full=False):
    """Run release() once, ms after the first call since the last run (a QTimer object of our own, stopped at quit)."""
    if not _on() or _closing():
        return
    if full:
        _state["full"] = True
    t = _state["timer"]
    try:
        if t is None:
            t = QtCore.QTimer()
            t.setSingleShot(True)
            t.setObjectName("FreeWorksDeadWrappers")
            t.timeout.connect(_tick)
            _state["timer"] = t
            app = QtCore.QCoreApplication.instance()
            if app is not None:
                app.aboutToQuit.connect(_stop)
        if not t.isActive():        # first call wins: a page restyled every second must not push it back forever
            t.start(ms)
    except RuntimeError:
        _state["timer"] = None


def _stop():
    _state["views"] = []            # hold no wrapper into the quit
    if _state.get("wbmw"):
        _state["wbmw"] = False
        try:
            import FreeCADGui as Gui
            Gui.getMainWindow().workbenchActivated.disconnect(_on_workbench)
        except (RuntimeError, TypeError, AttributeError):
            pass
    t = _state["timer"]
    _state["timer"] = None
    if t is not None:
        try:
            t.stop()
            t.timeout.disconnect(_tick)
        except (RuntimeError, TypeError):
            pass


class _DocWatch(object):
    def slotDeletedDocument(self, doc):
        soon(full=True)


class _EditWatch(object):
    """r3: a sketch (or any) edit leaves its task page wrappers behind the same way a PM does; a full walk once,
    2 s after the edit ends."""
    def slotResetEdit(self, vp):
        soon(full=True)


def _on_workbench(name=""):
    # r3: every workbench switch rebuilds menus and toolbars; FreeWorks' searches of them leave dead wrappers
    soon(full=True)


def install():
    if _state["installed"] or not _on():
        return
    _state["installed"] = True
    try:
        _state["obs"] = _DocWatch()
        App.addDocumentObserver(_state["obs"])     # teardown removes it at quit
    except Exception as err:
        _log("observer", err)
    if not _pref_bool("DeadWrapperEditSwitch", True):
        return
    try:
        import FreeCADGui as Gui
        _state["gobs"] = _EditWatch()
        Gui.addDocumentObserver(_state["gobs"])
    except Exception as err:
        _log("edit observer", err)
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        if mw is not None:
            mw.workbenchActivated.connect(_on_workbench)
            _state["wbmw"] = True
    except Exception as err:
        _log("workbench signal", err)
