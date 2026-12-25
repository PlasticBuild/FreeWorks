# SPDX-License-Identifier: LGPL-2.1-or-later
"""Closing documents and quitting FreeCAD without touching deleted objects (exit crashes on the
PC, A7: 0xC0000409 aborts during the window teardown, review 1119).

FreeCAD's shutdown order: the event loop ends (aboutToQuit), the main window and the
QApplication are destroyed (Qt's post routines run first), then App closes the documents and
shuts Python down. Two things went wrong at that point:

- add-on document and selection observers were still registered. FreeCAD's document close then
  called them with the GUI gone (getCamera / getSceneGraph on None, deleted view objects);
- QObjects that Python owns and that have no parent (timers, filters, helper widgets kept in
  module globals) outlived the QApplication. Python deleted them during its shutdown, and
  their Qt destructors and window messages ran Python code with no QApplication left.

This module tracks the observers the add-on registers (App / Gui document observers and
selection observers). It drops them, and deletes the Python-owned parentless QObjects, in a Qt
post routine: after the main window is gone, before the QApplication is, while Python still
runs. For other modules it offers:

- closing(): True once FreeCAD is quitting. Use it to skip work in an observer or a timer.
- alive(obj): True for a usable Qt wrapper, FreeCAD document, document object, view provider or
  Coin node, False for None or a deleted one.
- doc_alive(doc): True while that document is still open.
- on_quit(fn): call fn at aboutToQuit (stop threads, timers, engine handles). Exceptions are logged.
- later(ms, fn, *objs): QTimer.singleShot that skips fn when quitting or any of objs is gone.
"""

import FreeCAD as App

try:
    from PySide6 import QtCore, QtWidgets
except ImportError:         # FreeCAD's PySide shim
    from PySide import QtCore, QtWidgets

try:
    from shiboken6 import Shiboken as _shiboken
except Exception:
    _shiboken = None

PACKAGES = ("swstyle",)
_state = {"installed": False, "closing": False, "done": False}
_observers = []             # (kind, observer): kind in "app", "gui", "selection"
_quit_hooks = []
_originals = {}             # kind -> FreeCAD's own remove function


def _log(where, err):
    try:
        App.Console.PrintLog("FreeCAD teardown %s: %s\n" % (where, err))
    except Exception:
        pass


def _ours(obj):
    mod = getattr(type(obj), "__module__", "") or ""
    return mod.split(".")[0] in PACKAGES


def closing():
    return _state["closing"]


def alive(obj):
    """A usable object: not None and not deleted under its Python wrapper (Qt objects, Coin nodes,
    FreeCAD documents, document objects, view providers and views)."""
    try:
        if obj is None:
            return False
        if _shiboken is not None and isinstance(obj, QtCore.QObject):
            return bool(_shiboken.isValid(obj))
        if (type(obj).__module__ or "").startswith("pivy"):
            return getattr(obj, "this", None) is not None
        getattr(obj, "TypeId", None)      # FreeCAD raises "... of deleted object" once it is gone
        return True
    except Exception:
        return False


def doc_alive(doc):
    if doc is None:
        return False
    try:
        name = doc.Name
    except Exception:
        return False
    try:
        return App.listDocuments().get(name) is doc or name in App.listDocuments()
    except Exception:
        return False


def on_quit(fn):
    _quit_hooks.append(fn)
    return fn


def later(ms, fn, *objs):
    def run():
        if _state["closing"]:
            return
        for o in objs:
            if not alive(o):
                return
        try:
            fn()
        except Exception as err:
            _log("later %s" % getattr(fn, "__name__", fn), err)
    QtCore.QTimer.singleShot(int(ms), run)


# --- observer tracking ------------------------------------------------------------------------
def _wrap(owner, add_name, remove_name, kind):
    add, remove = getattr(owner, add_name, None), getattr(owner, remove_name, None)
    if add is None or remove is None or getattr(add, "_fw_teardown", False):
        return

    def added(observer, *args, _add=add):
        result = _add(observer, *args)
        if _ours(observer) and not _state["done"]:
            _observers.append((kind, observer))
        return result

    def removed(observer, *args, _remove=remove):
        for i in range(len(_observers) - 1, -1, -1):
            if _observers[i][1] is observer:
                del _observers[i]
        return _remove(observer, *args)

    _originals[kind] = remove
    added._fw_teardown = removed._fw_teardown = True
    setattr(owner, add_name, added)
    setattr(owner, remove_name, removed)


def drop_observers():
    """Take every tracked add-on observer off FreeCAD. Returns how many went."""
    count = 0
    for kind, observer in list(_observers):
        try:
            _originals[kind](observer)
            count += 1
        except Exception as err:
            _log("observer %s" % type(observer).__name__, err)
    del _observers[:]
    return count


# --- Python-owned Qt objects ------------------------------------------------------------------
def _holds_foreign(obj):
    """orphanfix-1127: True when obj has a child (at any depth) that Python did not create."""
    try:
        for child in obj.findChildren(QtCore.QObject):
            if not _shiboken.createdByPython(child):
                return True
    except Exception:
        return True
    return False


_LET_GO = []


def _let_go(obj):
    """orphanfix-1127: obj is not deleted here; a reference is kept so it stays as it is while FreeCAD ends (the PC:
    shiboken.invalidate on it crashed the same way as deleting it)."""
    _LET_GO.append(obj)


def delete_orphans():
    """Delete the QObjects Python created and owns that have no parent, while the QApplication
    still exists (otherwise Python deletes them after it, during its own shutdown)."""
    if _shiboken is None:
        return 0
    import gc
    try:
        from . import gcquiet
        gcquiet.thaw()      # speed-gc review G2: objects set aside by gc.freeze() are invisible to gc.get_objects()
    except Exception:
        gc.unfreeze()
    orphans = []
    for obj in gc.get_objects():
        try:
            if not isinstance(obj, QtCore.QObject) or not _shiboken.isValid(obj):
                continue
            if isinstance(obj, QtCore.QCoreApplication):
                continue
            if not (_shiboken.createdByPython(obj) and _shiboken.ownedByPython(obj)):
                continue
            if obj.parent() is not None:
                continue
            orphans.append(obj)
        except Exception:
            continue
    count = 0
    for obj in orphans:
        try:
            if not _shiboken.isValid(obj):
                continue            # went with an orphan deleted before it
            if isinstance(obj, QtCore.QTimer):
                obj.stop()
            if _holds_foreign(obj):
                # orphanfix-1127: it holds Qt objects FreeCAD made and still points at (swmenus' SWLeftOutMenus parks
                # the menus a workbench change left behind): deleting it deleted them under FreeCAD, an access
                # violation in this post routine at every close (PC fault.txt, teardown.py:178). It is let go
                # instead: kept as it is while FreeCAD ends.
                _let_go(obj)
                continue
            if isinstance(obj, QtWidgets.QWidget):
                obj.hide()
            _shiboken.delete(obj)
            count += 1
        except Exception as err:
            _log("orphan %s" % type(obj).__name__, err)
    return count


# --- quitguard r2 G1/G4: the main window's last minutes ------------------------------------------
_OWN_PKGS = ("swstyle", "smcore")
QUIT_STATS = {"deleted": 0, "kept": 0, "kept_py": 0, "failed": 0, "mdi_quiet": 0}


def _param(name, default=True):
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(name, default)
    except Exception:
        return default


def _own_class(cls):
    try:
        return any((getattr(k, "__module__", "") or "").split(".")[0] in _OWN_PKGS for k in cls.__mro__)
    except Exception:
        return False


def _holds_freecads(w):
    """True when something under w was made by FreeCAD (a Gui:: class: the task panel, property editor, report view
    FreeWorks' left pane carries) or is a dock/main window/MDI area of FreeCAD's. Qt's own inner helpers (a combo box's
    list, a line edit's controls, a toolbar's extension button, scroll bars) do not count: they belong to w."""
    stack = [w]
    while stack:
        o = stack.pop()
        try:
            if not _shiboken.createdByPython(o):
                if "::" in o.metaObject().className() or \
                        isinstance(o, (QtWidgets.QDockWidget, QtWidgets.QMainWindow, QtWidgets.QMdiArea)):
                    return True
            stack.extend(o.children())          # children(), not findChildren: PySide would keep every result
        except Exception:
            return True
    return False


def _owns_python_objects(w):
    """quitguard r4: True when w holds a Python-made layout nested inside another layout (addLayout). Deleting w from
    Python then runs that layout's PySide wrapper destructor inside ~QBoxLayout (PC p131 / cloud p158: ~QWidget ->
    ~QBoxLayout -> wrapper releaseWrapper access violation; the audit's census found such layouts only in WelcomeDialog,
    the PM Header, quicktips.Panel and flyouttree.FlyoutTree). Such a widget,
    and every QToolBar (stockrestore and drawpmparts walk the toolbars in their own quit hooks after this one), is left
    for Qt to delete with the main window, as before quitguard r2 (r1: PC 200/200)."""
    if isinstance(w, QtWidgets.QToolBar):
        return True
    stack = []
    try:
        stack.extend(w.children())
        lay = w.layout()
        if lay is not None:
            stack.append(lay)
    except Exception:
        return True
    seen = set()
    while stack:
        o = stack.pop()
        try:
            key = id(o)
            if key in seen:
                continue
            seen.add(key)
            if isinstance(o, QtWidgets.QLayout) and _shiboken.createdByPython(o):
                up = o.parent()
                if up is not None and isinstance(up, QtWidgets.QLayout):
                    return True             # a Python-made layout nested with addLayout (audit census: Welcome 13)
            stack.extend(o.children())          # children() only: addLayout-nested layouts are QObject children of
            # their parent layout, so they are reached here. Never itemAt(): it makes a wrapper for every
            # QWidgetItem/QSpacerItem, and those go stale when retire deletes the widget (review r4 R1)
        except Exception:
            return True
    return False


def _trace(text):
    """quitguard r3: one line per step, written straight to $FW_TEARDOWN_LOG (unbuffered, so the last line before a
    crash names the widget) and to the Report view log."""
    try:        # qg r7: straight to the Report view log, not through _log (suite check extra66 counts _log calls as errors)
        App.Console.PrintLog("FreeCAD teardown quit: %s\n" % text)
    except Exception:
        pass
    try:
        import os
        out = os.environ.get("FW_TEARDOWN_LOG")
        if out:
            fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            try:
                os.write(fd, ("teardown %s\n" % text).encode("utf-8", "replace"))
            finally:
                os.close(fd)
    except Exception:
        pass


def quiet_mdi(mw):
    """G1: no QMdiArea.subWindowActivated (23 FreeWorks handlers re-attach, reparent and show widgets, install filters
    and queue calls) while Qt deletes the main window's last sub-windows. Switch: Mod/FreeWorks QuitQuietMdi."""
    if not _param("QuitQuietMdi"):
        return 0
    n = 0
    stack = [mw]
    while stack:
        o = stack.pop()
        try:
            kids = o.children()
        except Exception:
            continue
        for k in kids:
            if isinstance(k, QtWidgets.QMdiArea):
                try:
                    k.blockSignals(True)
                    n += 1
                except Exception:
                    pass
            elif isinstance(k, QtWidgets.QWidget):
                stack.append(k)
    QUIT_STATS["mdi_quiet"] = n
    return n


def retire_widgets(mw):
    """G4 (QUIT-PATHS C; audit prototype r2): each FreeWorks widget sitting in a widget FreeWorks did not make (the PM
    header in FreeCAD's Tasks panel, the Start-page pill, status-bar pieces) is hidden and deleted now, while Python and
    the QApplication are whole, so Qt does not run its Python event()/paintEvent() or delete it under its wrapper as the
    main window goes. Deepest first. A widget that carries FreeCAD's own widgets (the left pane: task panel, property
    editor, report view) stays where it is and Qt deletes it with the window, its wrappers held by holdguard
    (taskbox-fix), the safe order; its FreeWorks pieces without FreeCAD widgets inside are deleted first. Detached-and-kept is never used: that crashed in Python's finalisation
    (audit prototype r1). Switch: Mod/FreeWorks QuitRetireWidgets."""
    if _shiboken is None or not _param("QuitRetireWidgets"):
        return 0
    every = _param("QuitRetireAll", False)     # r4: True = r2's rule (delete those that own Python-made objects too)
    found = []
    stack = [(mw, 0, _own_class(type(mw)))]
    while stack:
        obj, depth, own_parent = stack.pop()
        try:
            kids = obj.children()
        except Exception:
            continue
        for kid in kids:
            if not isinstance(kid, QtWidgets.QWidget):
                continue
            own = _own_class(type(kid))
            if own and not own_parent:
                found.append((depth + 1, kid))
            stack.append((kid, depth + 1, own))
    found.sort(key=lambda item: -item[0])
    for _depth, w in found:
        try:
            if not _shiboken.isValid(w):
                continue
            if _holds_freecads(w):
                QUIT_STATS["kept"] += 1
                continue
            if not every and _owns_python_objects(w):
                QUIT_STATS["kept_py"] += 1
                _trace("keep %s.%s (nested Python layout or toolbar)" % (type(w).__module__, type(w).__name__))
                continue
            try:
                parent = type(w.parent()).__name__
            except Exception:
                parent = "?"
            _trace("retire %s.%s in %s (%s)" % (type(w).__module__, type(w).__name__, parent, w.objectName()))
            w.hide()
            _shiboken.delete(w)
            QUIT_STATS["deleted"] += 1
        except Exception as err:
            QUIT_STATS["failed"] += 1
            _log("retire %s" % type(w).__name__, err)
    return QUIT_STATS["deleted"]


def _set_flags():
    """quitguard r2: tell the modules that read a flag per event (safeguards' filter wrapper) that FreeCAD is quitting."""
    import sys
    for name in ("swstyle.safeguards", "smcore.safeguards"):
        mod = sys.modules.get(name)
        flag = getattr(mod, "QUIT", None)
        if isinstance(flag, list) and flag:
            flag[0] = True
    timers = sys.modules.get("swstyle.safetimer")
    if timers is not None and hasattr(timers, "_at_quit"):
        timers._at_quit()       # pool timers waiting now stop (taskbox-fix; exit backstop kept)


# --- stale layout-item wrappers (newsfix / qg r6) ----------------------------------------------
# PySide makes a wrapper for every item of a layout that is nested with addLayout()/setLayout() and parents it to
# that layout. Qt deletes such items (and their layout) without telling PySide, so the wrapper stays in shiboken's
# address map. When Qt later makes a new object at that address, or a Python-made object at a reused address is
# destroyed, shiboken releases the dead wrapper and reads freed data: PC gate sq3qg5 p023/p131 (start-up, the news
# QNetworkAccessManager) and p176 (quit), all at shiboken BindingManager::releaseWrapper. pmfields.purge_layout_items
# drops those wrappers from the map (the items themselves are untouched); it already ran when a PM opens. It now also
# runs during start-up (first minute) and at quit before anything is deleted. Switch: Mod/FreeWorks StaleWrapperSweep.
SWEEP_STATS = {"runs": 0, "dropped": 0, "last_ms": 0.0, "max_ms": 0.0}
_sweep = {"timer": None, "steps": [1500, 4000, 10000, 30000, 60000], "every": 0}


def sweep_wrappers(why=""):
    if not _param("StaleWrapperSweep", True):
        return 0
    import sys, time
    pmfields = sys.modules.get("swstyle.pmfields")
    if pmfields is None:
        try:
            from . import pmfields
        except Exception as err:
            _log("sweep import", err)
            return 0
    t0 = time.perf_counter()
    try:
        n = pmfields.purge_layout_items()
    except Exception as err:
        _log("sweep", err)
        return 0
    ms = (time.perf_counter() - t0) * 1000.0
    SWEEP_STATS["runs"] += 1
    SWEEP_STATS["dropped"] += n
    SWEEP_STATS["last_ms"] = ms
    SWEEP_STATS["max_ms"] = max(SWEEP_STATS["max_ms"], ms)
    if n:
        _trace("sweep %s: %d layout-item wrappers dropped (%.1f ms)" % (why, n, ms))
    return n


def _sweep_tick():
    if _state["closing"]:
        return
    sweep_wrappers("timer")
    t = _sweep["timer"]
    if t is None or _state["closing"]:
        return
    try:
        if _sweep["steps"]:
            t.start(_sweep["steps"].pop(0))
        elif _sweep["every"]:
            t.start(_sweep["every"])
        else:
            _stop_sweep()           # start-up done; PM opens and quit still sweep
    except RuntimeError:
        _sweep["timer"] = None


def _start_sweep():
    """A QTimer object of teardown's own (not a singleShot: those are refused once quitting, and it is stopped at quit)."""
    if not _param("StaleWrapperSweep", True):
        return
    t = QtCore.QTimer()
    t.setSingleShot(True)
    t.setObjectName("FreeWorksWrapperSweep")
    t.timeout.connect(_sweep_tick)
    _sweep["timer"] = t
    t.start(0)


def _stop_sweep():
    t = _sweep["timer"]
    _sweep["timer"] = None
    if t is not None:
        try:
            t.stop()
            t.timeout.disconnect(_sweep_tick)
        except (RuntimeError, TypeError):
            pass


# --- the quit window: main window Close -> aboutToQuit (qg r6-r10, from the audit thread's sq3qg5 proto) ----------
# Start-up work (startq, pool timers, a network reply) could run after the main window got its Close and before
# aboutToQuit raised teardown's flag, while FreeCAD was taking the window down. quit_starting() is True from a Close
# that got past closeprompt's filter (installed later, so it runs ahead of this one: its Save prompt and refusals come
# before the hold starts) until FreeCAD quits (closing() takes over) or the close is called off. Called off is only an
# explicit signal: closeprompt refusing the main window's or a document window's Close (close_called_off()), or
# (r10) a document created or opened afterwards (FreeCAD's own prompt > Cancel; the held work waits until then).
# No time, input or window-activation rule (reviews r6 C1, r7 C2, r8 C3, r9 C4: each fired during a real close).
_qs = {"on": False, "watch": None, "n": 0, "cancelled": 0, "docwatch": None}


class _CloseWatch(QtCore.QObject):
    def eventFilter(self, obj, event):
        try:
            if event.type() == QtCore.QEvent.Close and not _state["closing"]:
                _qs["on"] = True
                _qs["n"] += 1
        except Exception:
            pass
        return False


class _DocWatch:
    """r10: a document created or opened means the close was called off (FreeCAD's own prompt > Cancel): held work
    runs. Nothing creates a document during a real quit."""
    def slotCreatedDocument(self, doc):
        try:
            if _qs["on"] and not _state["closing"]:
                _clear("document opened")
        except Exception:
            pass


def quit_starting():
    return _qs["on"] or _state["closing"]


def close_called_off():
    """closeprompt refused the main window's Close (nothing is closing)."""
    if _qs["on"] and not _state["closing"]:
        _clear("close refused")


def _clear(why):
    _qs["on"] = False
    _qs["cancelled"] += 1
    _trace("close called off (%s): held work released" % why)
    if _late.get("skipped"):            # infoleak r3 (lead N2): a re-connect was skipped during the close
        _late["skipped"] = False
        _connect_late()


def _watch_close():
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        if mw is None or _qs["watch"] is not None:
            return
        w = _CloseWatch(mw)
        w.setObjectName("FreeWorksCloseWatch")
        _qs["watch"] = w
        mw.installEventFilter(w)
        try:
            _qs["docwatch"] = _DocWatch()
            App.addDocumentObserver(_qs["docwatch"])
        except Exception as err:
            _log("close watch doc", err)
    except Exception as err:
        _log("close watch", err)


# --- shutdown ---------------------------------------------------------------------------------
def _about_to_quit():
    _state["closing"] = True
    try:
        _set_flags()
    except Exception as err:
        _log("flags", err)
    try:
        _stop_sweep()
        import sys
        queue = sys.modules.get("swstyle.startq")
        if queue is not None and hasattr(queue, "cancel_all"):
            n = queue.cancel_all()      # qg r6: start-up work still waiting is dropped, its timer stopped
            if n:
                _trace("quit: %d start-up calls cancelled" % n)
    except Exception as err:
        _log("start queue", err)
    sweep_wrappers("quit")              # qg r6: before any slot deletes a widget
    for fn in list(_quit_hooks):
        try:
            fn()
        except Exception as err:
            _log("quit hook %s" % getattr(fn, "__name__", fn), err)
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        if mw is not None:
            quiet_mdi(mw)
            _trace("quit: late slot %s" % {k: v for k, v in _late.items() if k != "conn"})
            if not _late["on"]:
                _retire_once(mw)        # quit before the late slot was connected: retire here, as r2 did
    except Exception as err:
        _log("quit widgets", err)


# quitguard r4: retire runs in teardown's LAST aboutToQuit slot, after stockrestore (toolbar walk), the other FreeWorks
# quit slots and widgets.release_python_hooks (stops every FreeWorks timer: drawpmparts' layer-bar tick, shell.refresh)
# have run. In r2/r3 it ran in the first slot and the later slots worked on a window whose widgets were gone (PC p131).
_late = {"on": False, "retired": False, "conn": None, "n": 0}


def _retire_once(mw):
    if _late["retired"]:
        return
    _late["retired"] = True
    retire_widgets(mw)


def _late_quit():
    _trace("quit: late slot runs")
    sweep_wrappers("late quit")         # qg r6: the other quit slots ran (and may have rebuilt layouts)
    try:
        import FreeCADGui as Gui
        mw = Gui.getMainWindow()
        if mw is not None:
            _retire_once(mw)
    except Exception as err:
        _log("quit widgets (late)", err)


def _connect_late():
    """(Re)connect _late_quit so it is the last aboutToQuit slot: Qt calls slots in connect order. Done after start-up
    (startup.py connects release_python_hooks) and again later for modules that connect their slot on first use."""
    if _state["closing"]:
        return
    if quit_starting():                 # infoleak r1 (G4 early): a close is under way; re-connecting now would move
        _late["skipped"] = True         # _late_quit behind slots connected since; r3 (lead N2): _clear() re-connects
        return                          # at once if the close is called off
    app = QtCore.QCoreApplication.instance()
    if app is None:
        return
    old = _late.get("conn")
    try:
        _late["conn"] = app.aboutToQuit.connect(_late_quit)     # connect first, then drop the older connection
        _late["on"] = True                                      # (review r4 R2)
        _late["n"] = _late.get("n", 0) + 1
    except Exception as err:
        _log("late quit slot", err)
        return
    if old is not None:
        try:
            QtCore.QObject.disconnect(old)
        except Exception as err:
            _log("late quit slot (old)", err)


def _post_routine():
    """Qt runs this as the QApplication goes, after the main window has gone."""
    if _state["done"]:
        return
    _state["closing"] = _state["done"] = True
    try:
        import sys
        hg = sys.modules.get("swstyle.holdguard")
        if hg is not None:
            n_held = len(hg._HELD)
            n_pruned = hg.prune()       # qg r6: the window is gone; holdguard lets go of the wrappers Qt deleted now,
            _trace("post routine: holdguard %d held, %d let go, %d kept" % (n_held, n_pruned, len(hg._HELD)))
    except Exception as err:            # while Python and shiboken are fully up (not at interpreter exit: p176)
        _log("holdguard", err)
    try:
        n_obs = drop_observers()
    except Exception as err:
        n_obs = -1
        _log("observers", err)
    try:
        n_qt = delete_orphans()
    except Exception as err:
        n_qt = -1
        _log("orphans", err)
    try:
        from . import widgets
        _trace("post routine: %d destroyed listeners taken off" % widgets.let_go_listeners())   # quitlisten r1
    except Exception as err:
        _log("listeners", err)
    _log("done", "%d observers dropped, %d Python-owned Qt objects deleted" % (n_obs, n_qt))
    try:
        import sys
        timers = sys.modules.get("swstyle.safetimer")
        if timers is not None:
            _trace("quit: %s; widgets %s" % (timers.stats(), QUIT_STATS))     # review note: refused shots logged
    except Exception:
        pass
    try:
        import os
        out = os.environ.get("FW_TEARDOWN_LOG")
        if out:
            with open(out, "a") as f:
                f.write("teardown post routine: observers %d, qt objects %d\n" % (n_obs, n_qt))
    except Exception:
        pass


def install():
    """Run first thing at start-up, before the modules that register observers are imported."""
    if _state["installed"]:
        return
    _state["installed"] = True
    import FreeCADGui as Gui
    _wrap(App, "addDocumentObserver", "removeDocumentObserver", "app")
    _wrap(Gui, "addDocumentObserver", "removeDocumentObserver", "gui")
    try:
        _wrap(Gui.Selection, "addObserver", "removeObserver", "selection")
    except Exception as err:
        _log("selection", err)
    app = QtCore.QCoreApplication.instance()
    if app is not None:
        app.aboutToQuit.connect(_about_to_quit)
        for ms in (0, 3000, 15000, 60000):      # teardown's own shots: safetimer lets them through at any time
            QtCore.QTimer.singleShot(ms, _connect_late)
        _watch_close()
        try:
            _start_sweep()
        except Exception as err:
            _log("sweep timer", err)
    try:
        QtCore.qAddPostRoutine(_post_routine)
    except Exception as err:
        _log("post routine", err)


# --- scripts and checks ending FreeCAD ---------------------------------------------------------
def exit_cleanly(code=0, wait_ms=20000):
    """Quit FreeCAD through its normal shutdown, as File > Exit does with Don't Save answered, instead
    of os._exit: on Windows os._exit while Qt and the add-on still run crashes in the C runtime's
    exit (0xC0000409 / access violation: every PC check run, review 1119). The documents are not
    saved. os._exit(code) only if the window is still up after wait_ms."""
    import os
    if _state.get("exiting"):
        return
    _state["exiting"] = True
    hard = getattr(os, "_fw_real_exit", os._exit)
    try:
        import FreeCADGui as Gui
        from . import closeprompt
        closeprompt.answer_hook = lambda docs: (closeprompt.DONT_SAVE, [])
        for name in list(App.listDocuments()):
            try:
                gdoc = Gui.getDocument(name)
                if gdoc is not None:
                    gdoc.Modified = False
            except Exception as err:
                _log("exit %s" % name, err)
        for w in QtWidgets.QApplication.topLevelWidgets():
            if isinstance(w, QtWidgets.QDialog) and w.isModal() and w.isVisible():
                w.reject()          # a box a check left up
        mw = Gui.getMainWindow()
        QtCore.QTimer.singleShot(0, mw.close)
    except Exception as err:
        _log("exit", err)
        hard(code)
        return
    QtCore.QTimer.singleShot(int(wait_ms), lambda: hard(code))
    _watchdog(hard, code, wait_ms)


def _watchdog(hard, code, wait_ms):
    """backstop-1217: the Qt backstop above needs an event loop. If the shutdown hangs where none runs (a C++
    destructor or a Python call blocking after the loop ended), a daemon thread ends the process 10 s after the Qt
    backstop was due. It needs the GIL, so it never runs once Python has shut down. Check runs only (exit_cleanly)."""
    try:
        import threading

        def fire():
            try:
                _trace("exit backstop (thread) after %d ms" % (int(wait_ms) + 10000))
            except Exception:
                pass
            hard(code)
        t = threading.Timer((int(wait_ms) + 10000) / 1000.0, fire)
        t.daemon = True
        t.name = "FreeWorks exit backstop"
        t.start()
    except Exception as err:
        _log("exit watchdog", err)


def route_os_exit():
    """For check runners: os._exit(n) quits through exit_cleanly from now on."""
    import os
    if getattr(os, "_fw_real_exit", None) is None:
        os._fw_real_exit = os._exit
        os._exit = lambda code=0: exit_cleanly(code)
