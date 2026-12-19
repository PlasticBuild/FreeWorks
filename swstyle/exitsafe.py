# SPDX-License-Identifier: LGPL-2.1-or-later
"""forcedexit-1218: no crash when the process is ended without a normal quit (os._exit, ExitProcess, exit()).

What crashed (Windows 0xC0000409, Linux SIGSEGV with a libc exit()): ending the process with QApplication alive runs
shiboken's static BindingManager destructor, which destroys every Python wrapper still in its map, in map order.
PySide keeps two kinds of C++-owned results alive on the widget that returned them, as a "reference" of that widget:
  - QObject.metaObject()  (typesystem: reference-count action="set", key "metaObject()const0")
  - QWidget.style()       (glue qwidget-style: keepReference "__style__", because FreeCAD's QApplication is not Python's)
When the map reaches such a result first, shiboken frees its pointer array; when it later invalidates the widget (as a
child of a parent it is destroying, e.g. the main window after findChildren), it walks the widget's references, reaches
the freed result again and reads a null pointer (BindingManager::releaseWrapper). Stock FreeCAD's Python hardly calls
either, so it exits; FreeWorks calls metaObject() (~110 places) and style() (~65 places) a lot.

The fix: after those two calls, drop the widget's reference to the result (Shiboken::Object::keepReference(widget,
key, None), the call PySide itself uses to drop a reference). The caller still gets the same object; nothing else held
by the reference: a QMetaObject is never owned by its wrapper, and a C++-owned style lives in C++. A style made or
owned by Python (setStyle(PythonStyle()), setStyle(QStyleFactory.create(...))) keeps its reference, because there
the reference is what keeps it alive.

Second leak, same crash (r2): swmenus frees parked menus with shiboken6.delete(), which leaves the freed menu's wrapper in
its holder's child list; detach() takes it out first (swmenus calls it). Without it every forced exit later than ~11 s
after start crashed.

Third path (r3, Windows only, PC case B: 0xC0000409 after ~65 s idle): when PySide makes a wrapper for a QObject that
C++ made, it stores a hidden dynamic property "_PySideInvalidatePtr" on it whose cleanup calls into shiboken when the
object is deleted. Any Python application-wide event filter (FreeWorks has them; stock FreeCAD has none) makes such a
wrapper for every object it sees an event for, including Qt's own process-lifetime objects: the pixmap cache
(QPMCache, a cleanup timer every 30 s), the animation timer, the main thread object. Those are deleted only when Qt's
DLLs unload at process end; on Windows shiboken has unloaded before them, so the cleanup reads a dead map and aborts.
pin_statics: when the property appears on one of those objects (the DynamicPropertyChange event PySide's own setProperty
sends), its value is replaced by a plain 0 a moment later, while Python is alive. PySide then never adds the cleanup
again for that object (it only adds it when the property is missing), and those objects are never deleted before the
process ends, so no wrapper is left pointing at a deleted object. r4: objects that got the cleanup before the handler was
registered (the main thread, at start-up) are pinned once at registration. Windows only: there shiboken unloads
before Qt; on Linux/macOS exit() deletes Qt's statics first, PySide's cleanup is safe, and pinning the main thread
made exit() crash (its live wrapper then outlived the object). Switch: Mod/FreeWorks ForcedExitStatics (default on);
ForcedExitStaticsAnyOS=true runs it on any OS (checks only).

Safety: the library call is found by its exported name (GCC/Clang and MSVC names) in the shiboken6 library this process
has already loaded (Linux /proc/self/maps, Windows loaded-module list + GetModuleHandleW, macOS RTLD_NOLOAD); a second
copy is never loaded. A one-time self-test (at the first
call once FreeCAD's QApplication exists) checks that the drop really removes the reference and leaves both objects
usable; if it fails, the two methods are put back as PySide made them. Calls from
any thread but the main one go to PySide unchanged. Switch: Mod/FreeWorks ForcedExitSafe (default on; read once at
start-up)."""
import ctypes
import gc
import glob
import os
import sys
import threading

from PySide import QtCore, QtWidgets

try:
    import shiboken6 as _shiboken
except ImportError:          # PySide2 builds: not covered (FreeCAD 1.1.4 / 26.3 ship PySide6)
    _shiboken = None

_MO_KEY = b"metaObject()const0"
_STYLE_KEY = b"__style__"
_NAMES = (
    "_ZN8Shiboken6Object13keepReferenceEP9SbkObjectPKcP7_objectb",            # GCC / Clang (Linux, macOS)
    "?keepReference@Object@Shiboken@@YAXPEAUSbkObject@@PEBDPEAU_object@@_N@Z",  # MSVC x64 (Windows)
)

_keep = None                 # ctypes function, or None
_orig_mo = None
_orig_style = None
_main = None
STATE_HOOKS = {"exit_wrapped": False, "prepared": None, "terminate": None}
STATE = {"switch": True, "installed": False, "tested": False, "reason": "", "lib": "", "dropped": 0, "pinned": [], "statics": "", "exit": STATE_HOOKS}
_INVALIDATE = b"_PySideInvalidatePtr"
# Qt objects that live until Qt's libraries unload (never deleted while FreeCAD runs). Plain class names as Qt reports them.
_STATIC_CLASSES = frozenset(("QPMCache", "QAnimationTimer", "QUnifiedTimer", "QDefaultAnimationDriver"))
_PIN_PENDING = []
_STATIC_TYPES = tuple(t for t in (QtCore.QObject, QtCore.QThread, getattr(QtCore, "QAnimationDriver", None),
                                   getattr(QtCore, "QAbstractEventDispatcher", None)) if t is not None)


def _lib_files():
    """shiboken6 library files already loaded in this process (never a second copy, review N1)."""
    seen = []
    if sys.platform.startswith("linux"):
        try:
            with open("/proc/self/maps") as maps:
                for line in maps:
                    path = line.rstrip("\n").split(" ")[-1]
                    if "shiboken6" in os.path.basename(path) and ".so" in path and path not in seen:
                        seen.append(path)
        except OSError:
            pass
    elif sys.platform == "win32":
        try:
            seen += [p for p in _win_modules() if os.path.basename(p).lower().startswith("shiboken6")
                     and p.lower().endswith(".dll")]
        except Exception:
            pass
    else:   # macOS: candidates near the module, opened below with RTLD_NOLOAD (only if already loaded)
        if _shiboken is not None:
            base = os.path.dirname(os.path.abspath(_shiboken.__file__))
            for root in (base, os.path.join(base, "..", "..", ".."), os.path.join(base, "..", "..", "..", "lib")):
                for path in sorted(glob.glob(os.path.join(root, "libshiboken6*.dylib"))):
                    path = os.path.normpath(path)
                    if path not in seen:
                        seen.append(path)
    return seen


def _win_modules():
    """Paths of the DLLs loaded in this process (Windows)."""
    from ctypes import wintypes
    psapi = ctypes.WinDLL("psapi"); k32 = ctypes.WinDLL("kernel32")
    k32.GetCurrentProcess.restype = wintypes.HANDLE
    proc = k32.GetCurrentProcess()
    mods = (wintypes.HMODULE * 2048)(); need = wintypes.DWORD()
    psapi.EnumProcessModules.argtypes = (wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    if not psapi.EnumProcessModules(proc, mods, ctypes.sizeof(mods), ctypes.byref(need)):
        return []
    k32.GetModuleFileNameW.argtypes = (wintypes.HMODULE, wintypes.LPWSTR, wintypes.DWORD)
    out = []
    for i in range(min(need.value // ctypes.sizeof(wintypes.HMODULE), len(mods))):
        buf = ctypes.create_unicode_buffer(1024)
        if mods[i] and k32.GetModuleFileNameW(mods[i], buf, 1024):
            out.append(buf.value)
    return out


def _find_keep():
    for path in _lib_files():
        try:
            if sys.platform == "win32":
                gmh = ctypes.WinDLL("kernel32").GetModuleHandleW
                gmh.argtypes = (ctypes.c_wchar_p,); gmh.restype = ctypes.c_void_p
                if not gmh(path):
                    continue                  # not loaded: never load a second copy
                lib = ctypes.PyDLL(path)      # PyDLL: the GIL stays held (keepReference changes reference counts)
            else:
                lib = ctypes.PyDLL(path, mode=getattr(os, "RTLD_NOLOAD", 0) | getattr(os, "RTLD_LOCAL", 0))
        except OSError:
            continue
        for name in _NAMES:
            try:
                fn = getattr(lib, name)
            except AttributeError:
                continue
            fn.argtypes = (ctypes.c_void_p, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_bool)
            fn.restype = None
            STATE["lib"] = path
            return fn
    return None


def _drop(owner, key):
    """Remove owner's PySide reference under key (owner must be a live wrapper)."""
    _keep(ctypes.c_void_p(id(owner)), key, ctypes.c_void_p(id(None)), False)
    STATE["dropped"] += 1


def _holds(owner, obj):
    # esfast r1: the owner's own traverse (what gc.get_referrers walks for every object in the process: ~200,000 at
    # start-up, ~75-115 ms for the self-test) gives the same answer in microseconds
    return any(r is obj for r in gc.get_referents(owner))


def _ready():
    """True when drops may run: main thread, and the one-time self-test passed (run at the first call made while a
    QApplication exists; FreeWorks is imported before FreeCAD makes it)."""
    if _keep is None or threading.current_thread() is not _main:
        return False
    if STATE["tested"]:
        return True
    if not isinstance(QtCore.QCoreApplication.instance(), QtWidgets.QApplication):
        return False
    STATE["tested"] = True
    try:
        err = _self_test()
    except Exception as e:
        err = repr(e)
    if err:
        _disable("self-test: " + err)
        return False
    _statics_on()
    return True


def _is_static(obj):
    """A Qt object that is only deleted when Qt's libraries unload: one of _STATIC_CLASSES, or the main thread object."""
    try:
        if _orig_mo(obj).className() in _STATIC_CLASSES:
            return True
        if isinstance(obj, QtCore.QThread):
            app = QtCore.QCoreApplication.instance()
            return app is not None and _shiboken.getCppPointer(obj)[0] == _shiboken.getCppPointer(app.thread())[0]
        if isinstance(obj, QtCore.QAbstractEventDispatcher):
            # r7 (PC r6 dump): the main thread's event dispatcher is deleted with the thread's data when Qt6Core
            # unloads (~QEventDispatcherWin32 -> ~QObjectPrivate -> PySide's cleanup -> dead shiboken map)
            disp = _main_dispatcher()
            return disp is not None and _shiboken.getCppPointer(obj)[0] == _shiboken.getCppPointer(disp)[0]
    except Exception:
        pass
    return False


def _main_dispatcher():
    try:
        app = QtCore.QCoreApplication.instance()
        if app is None:
            return None
        return QtCore.QAbstractEventDispatcher.instance(app.thread())
    except Exception:
        return None


def _static_candidates():
    """Objects that live until Qt unloads and that Python may have wrapped: main thread, its event dispatcher, and
    QApplication's children of the static classes."""
    app = QtCore.QCoreApplication.instance()
    if app is None:
        return []
    out = [app.thread()]
    disp = _main_dispatcher()
    if disp is not None:
        out.append(disp)
    if sys.platform != "win32":
        # r8: off Windows, never walk QApplication's children. Wrapping them here (start-up and exit scans) left
        # wrappers that ~BindingManager released at libc exit() after a long idle (any-OS pinning: 11/24 rc139 at
        # 65 s). The main thread and its dispatcher are enough there; Windows keeps the full scan (cause 3/5).
        return out
    return out + [c for c in app.children() if _is_static(c)]


def _pin_now(objs):
    """Pin at once (r7: also from prepare_forced_exit, the last moment Python is sure to run)."""
    n = 0
    for obj in objs:
        try:
            if _shiboken.isValid(obj) and _is_static(obj) and _has_pyside_cleanup(obj):
                name = _orig_mo(obj).className()
                obj.setProperty(_INVALIDATE.decode(), 0)
                n += 1
                if len(STATE["pinned"]) < 20:
                    STATE["pinned"].append(name)
        except Exception as err:
            STATE["statics"] = "pin error %r" % (err,)
    return n


def _has_pyside_cleanup(obj):
    """True while obj's _PySideInvalidatePtr is PySide's own value (a shared pointer Python cannot read), not our 0."""
    try:
        if _INVALIDATE not in [bytes(n) for n in obj.dynamicPropertyNames()]:
            return False
        obj.property(_INVALIDATE.decode())
        return False                  # readable: already a plain value
    except RuntimeError:
        return True                   # "Can't find converter for std::shared_ptr<...>": PySide's cleanup
    except Exception:
        return False


def _on_property(obj, event):
    """events handler for DynamicPropertyChange: PySide just put its cleanup on obj."""
    try:
        if bytes(event.propertyName()) != _INVALIDATE or threading.current_thread() is not _main:
            return False
        if type(obj) not in _STATIC_TYPES or not _is_static(obj):
            return False
        _PIN_PENDING.append(obj)      # keeps this wrapper (and so the object's entry) until the pin below
        if len(_PIN_PENDING) == 1:
            QtCore.QTimer.singleShot(0, _pin_pending)
    except Exception:
        pass
    return False


def _pin_pending():
    """Outside the event delivery: put a plain 0 in place of PySide's cleanup (its cleanup runs now, safely, and lets go
    of the wrapper; later wrappers of the object come without one)."""
    todo = list(_PIN_PENDING)
    del _PIN_PENDING[:]
    for obj in todo:
        try:
            if _shiboken.isValid(obj) and _has_pyside_cleanup(obj):
                name = _orig_mo(obj).className()
                obj.setProperty(_INVALIDATE.decode(), 0)
                if len(STATE["pinned"]) < 20:
                    STATE["pinned"].append(name)
        except Exception as err:
            STATE["statics"] = "pin error %r" % (err,)


def _statics_on():
    try:
        import FreeCAD
        grp = FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks")
        if not grp.GetBool("ForcedExitStatics", True):
            STATE["statics"] = "switch off"
            return
        if sys.platform != "win32" and not grp.GetBool("ForcedExitStaticsAnyOS", False):
            # Linux/macOS exit() deletes Qt's statics while shiboken still runs, so PySide's cleanup is safe there; a pin
            # would instead leave a live wrapper (the main thread's) pointing at a deleted object (r4 check: crash).
            STATE["statics"] = "not needed on " + sys.platform
            return
        from . import events
        events.register("exitsafe-statics", (QtCore.QEvent.DynamicPropertyChange,), _on_property, pre=True)
        STATE["statics"] = "on"
        # r4 (review F1): objects that got PySide's cleanup before this handler existed (the main thread, at start-up)
        for obj in _static_candidates():
            if _is_static(obj) and _has_pyside_cleanup(obj):
                _PIN_PENDING.append(obj)
        if _PIN_PENDING:
            QtCore.QTimer.singleShot(0, _pin_pending)
    except Exception as err:
        STATE["statics"] = "not registered: %r" % (err,)


def _disable(reason):
    global _keep
    _keep = None
    STATE["reason"] = reason
    STATE["installed"] = False
    if QtCore.QObject.metaObject is meta_object:
        QtCore.QObject.metaObject = _orig_mo
    if QtWidgets.QWidget.style is style:
        QtWidgets.QWidget.style = _orig_style


def meta_object(self):
    mo = _orig_mo(self)
    if mo is not None and _ready():
        try:
            _drop(self, _MO_KEY)
        except Exception:
            pass
    return mo


def style(self):
    st = _orig_style(self)
    if st is not None and _ready():
        try:
            if not _shiboken.createdByPython(st) and not _shiboken.ownedByPython(st):     # E1: keep a style Python owns
                _drop(self, _STYLE_KEY)
        except Exception:
            pass
    return st


def _self_test():
    """The drop must remove exactly the reference it names and leave both objects usable."""
    holder = QtWidgets.QWidget()
    try:
        mo = _orig_mo(holder)
        if not _holds(holder, mo):
            return "metaObject() kept no reference (PySide changed?)"
        _drop(holder, _MO_KEY)
        if _holds(holder, mo):
            return "metaObject reference not dropped"
        if mo.className() != "QWidget" or not _shiboken.isValid(holder):
            return "objects not usable after the drop"
        st = _orig_style(holder)
        if st is not None and not _shiboken.createdByPython(st) and not _shiboken.ownedByPython(st):
            if not _holds(holder, st):
                return "style() kept no reference (PySide changed?)"
            _drop(holder, _STYLE_KEY)
            if _holds(holder, st):
                return "style reference not dropped"
            st.pixelMetric(QtWidgets.QStyle.PM_SmallIconSize)
        return ""
    finally:
        holder.deleteLater()


def detach(obj):
    """Before shiboken6.delete(obj) on a QObject that Python code re-parented (setParent from Python): take it out of
    its parent's wrapper first. shiboken's delete frees the object's pointers but leaves the wrapper in the parent
    wrapper's child list; at a forced exit the parent's invalidate reaches it and reads the freed pointer (the swmenus
    parked menus, freed 11 s after a workbench change, crashed every forced exit after that). Switch: same as the rest
    (ForcedExitSafe)."""
    if not STATE["switch"]:
        return
    try:
        if _shiboken is not None and _shiboken.isValid(obj):
            obj.setParent(None)
    except Exception:
        pass


def install():
    global _keep, _orig_mo, _orig_style, _main
    if STATE["installed"]:
        return STATE
    try:
        import FreeCAD
        if not FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ForcedExitSafe", True):
            STATE["reason"] = "switch off"
            STATE["switch"] = False
            return STATE
    except Exception:
        pass
    if _shiboken is None:
        STATE["reason"] = "no shiboken6"
        return STATE
    _keep = _find_keep()
    if _keep is None:
        STATE["reason"] = "shiboken keepReference not found"
        return STATE
    _main = threading.current_thread()
    _orig_mo = QtCore.QObject.metaObject
    _orig_style = QtWidgets.QWidget.style
    QtCore.QObject.metaObject = meta_object
    QtWidgets.QWidget.style = style
    STATE["installed"] = True
    _wrap_exit()
    return STATE


# r5 (PC case B on r4, dumps 05/06): with Qt's statics pinned, the next failure is Qt6Core's own unload. Windows
# ExitProcess unloads shiboken/PySide before Qt6Core; Qt6Core then delivers the main thread's pending posted events
# (a FreeWorks timer's DeferredDelete) and a ChildRemoved on the QApplication (its event dispatcher going) through
# the application's event filters. FreeWorks' filters are Python: the call lands in the unloaded shiboken, FreeCAD's
# notify() catches it ("Unhandled unknown exception"), its message handler re-enters FreeCAD's own std::mutex while
# reporting the next Qt warning (std::system_error, resource deadlock) and the process aborts (0xC0000409).
# A forced exit made from Python (os._exit) therefore first takes every FreeWorks filter off the application and
# stops its timers (widgets.release_python_hooks, as the normal quit does), then drops the pending
# posted events while Python and shiboken still run. Switch: Mod/FreeWorks ForcedExitHooks (default on).
# Not covered: an exit that does not go through os._exit (ExitProcess from C, a kill).

def prepare_forced_exit():
    """Leave nothing for Qt's unload to hand to Python. Safe to call more than once; only on the main thread."""
    if STATE_HOOKS["prepared"] is not None:
        return STATE_HOOKS["prepared"]
    if _main is not None and threading.current_thread() is not _main:
        return None
    done = {"hooks": None, "posted": False, "busy": True}
    STATE_HOOKS["prepared"] = done      # r6 N1: marked first, so an exit from inside this call does not re-enter
    try:
        app = QtCore.QCoreApplication.instance()
        if app is None:
            return None
        try:
            from . import widgets
            done["hooks"] = widgets.release_python_hooks()
        except Exception as error:
            done["hooks"] = "error %r" % (error,)
        # r7: pin what still carries PySide's cleanup (the event dispatcher can get it late, and a pin queued by the
        # handler may never run before the exit)
        if STATE.get("statics") == "on":
            done["pinned_at_exit"] = _pin_now(list(_PIN_PENDING) + _static_candidates())
            del _PIN_PENDING[:]
        # r6 (review F1): queued work is dropped, never delivered; delivering it after the release could run
        # FreeWorks Python that re-arms a timer or filter, or opens a dialog. A dropped DeferredDelete costs nothing.
        QtCore.QCoreApplication.removePostedEvents(None)
        done["posted"] = "dropped"
    except Exception as error:
        done["error"] = repr(error)
    done.pop("busy", None)
    return done


# r9 (PC case B on r8, dumps 21:17-21:22, 5/5): Windows os._exit is the CRT _exit, which still runs ExitProcess and
# so every DLL's unload. shiboken's unload (~BindingManager) then walks every wrapper left in the process; one whose
# parent/child list is stale makes releaseWrapper fail, and FreeCAD's error path starts a timer with Qt half gone and
# aborts (0xC0000409). POSIX _exit runs no unload code at all, which is why Linux os._exit never crashed. On Windows a
# forced exit made through os._exit now ends the same way: C stdio is flushed, then TerminateProcess(self, code), which
# keeps the exit code and skips the DLL unload. Switch: Mod/FreeWorks ForcedExitTerminate (default on; off = r8).

def _terminate_self(code):
    try:
        import FreeCAD
        if not FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ForcedExitTerminate", True):
            STATE_HOOKS["terminate"] = "switch off"
            return
    except Exception:
        pass
    try:
        for stream in (sys.stdout, sys.stderr):
            try:
                stream.flush()
            except Exception:
                pass
        try:
            ctypes.CDLL("ucrtbase").fflush(None)
        except Exception:
            pass
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetCurrentProcess.restype = ctypes.c_void_p
        k32.TerminateProcess.argtypes = (ctypes.c_void_p, ctypes.c_uint)
        k32.TerminateProcess.restype = ctypes.c_int
        try:
            value = int(code) & 0xFFFFFFFF
        except Exception:
            value = 1
        STATE_HOOKS["terminate"] = "calling"
        k32.TerminateProcess(k32.GetCurrentProcess(), value)
        STATE_HOOKS["terminate"] = "failed %d" % ctypes.get_last_error()
    except Exception as error:
        STATE_HOOKS["terminate"] = "error %r" % (error,)


def _wrap_exit():
    import os
    try:
        import FreeCAD
        if not FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ForcedExitHooks", True):
            STATE_HOOKS["exit_wrapped"] = "switch off"
            return
    except Exception:
        pass
    if getattr(os._exit, "_fw_forced_exit", False):
        return
    real = os._exit

    def _exit(code=0, _real=real):
        try:
            prepare_forced_exit()
        except BaseException:
            pass
        if sys.platform == "win32":
            _terminate_self(code)       # r9: returns only if the switch is off or the call failed
        _real(code)
    _exit._fw_forced_exit = True
    _exit._fw_real = real
    os._exit = _exit
    STATE_HOOKS["exit_wrapped"] = True
