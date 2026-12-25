# SPDX-License-Identifier: LGPL-2.1-or-later
"""infoleak r1: FreeCAD's Command.getInfo() leaks the seven strings it puts in its dict on every call (CommandPy::getInfo
never releases them after PyDict_SetItemString: FreeCAD 1.1.x and 26.x). FreeWorks reads it thousands of times a work
cycle (icon refresh, ribbon buttons), about 2 MB a cycle in a long session. info(name) keeps one copy per command,
renewed after MAX_AGE seconds, so a command's own text changes still show. Switch: CommandInfoCache (on)."""
import time

MAX_AGE = 120.0
_cache = {}
_on = [None]
CALLS = {"hit": 0, "miss": 0}


def enabled():
    if _on[0] is None:
        try:
            import FreeCAD
            _on[0] = FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("CommandInfoCache", True)
        except Exception:
            _on[0] = True
    return _on[0]


def info(command, name=None):
    """command.getInfo() (a new dict the caller may change), read once per MAX_AGE per command name."""
    if command is None:
        return {}
    if not enabled():
        return command.getInfo() or {}
    now = time.monotonic()
    hit = _cache.get(name) if name else None
    if hit is not None and now - hit[0] < MAX_AGE:
        CALLS["hit"] += 1
        return dict(hit[1])
    CALLS["miss"] += 1
    d = command.getInfo() or {}
    if name:
        _cache[name] = (now, dict(d))
    return d


def clear():
    _cache.clear()


# ---- iconleak r1: Command.getAction() and Gui.getIcon() -------------------------------------------------------------
# FreeCAD 1.1.4's CommandPy::getAction leaks ~144 bytes a call (none on 26.3); FreeWorks made ~33,000 calls a work
# cycle (viewkeys' Repeat Last Command hook over every command at each workbench change, icon passes, buttons).
# Gui.getIcon leaks ~200 bytes a call on 26.3, and for a name FreeCAD can't find it draws and keeps a 47 kB
# placeholder every time. Switch: IconActionCache (default on, read at start).
_acache = {}
NEG_AGE = 1.0
ASTATS = {"hit": 0, "miss": 0, "icon_hit": 0, "icon_miss": 0, "icon_unknown": 0}
_aon = [None]

try:
    from shiboken6 import isValid as _is_valid
except ImportError:                     # pragma: no cover
    try:
        from shiboken2 import isValid as _is_valid
    except ImportError:
        _is_valid = None


def _a_enabled():
    if _aon[0] is None:
        try:
            import FreeCAD
            _aon[0] = FreeCAD.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("IconActionCache", True)
        except Exception:
            _aon[0] = True
        if _is_valid is None:
            _aon[0] = False
    return _aon[0]


def actions(command, name):
    """command.getAction() as a new list. A list of live actions is kept while every action in it is alive; an empty
    answer is kept NEG_AGE seconds (FreeCAD makes a command's action when it first goes on a toolbar or menu)."""
    if command is None:
        return []
    if not _a_enabled() or not name:
        return list(command.getAction() or ())
    now = time.monotonic()
    hit = _acache.get(name)
    if hit is not None:
        t, acts = hit
        if acts:
            try:
                if all(_is_valid(a) for a in acts):
                    ASTATS["hit"] += 1
                    return list(acts)
            except Exception:
                pass
        elif now - t < NEG_AGE:
            ASTATS["hit"] += 1
            return []
    ASTATS["miss"] += 1
    acts = list(command.getAction() or ())
    _acache[name] = (now, tuple(acts))
    return list(acts)


def action_names():
    """objectName of every QAction under the main window: FreeCAD names a command's action (and a group's entries'
    parent) after the command, so a name not in this set has no action yet and getAction() need not be asked."""
    import FreeCADGui as Gui
    from PySide import QtGui, QtWidgets
    action_type = getattr(QtGui, "QAction", None) or QtWidgets.QAction
    mw = Gui.getMainWindow()
    if mw is None:
        return None
    found = mw.findChildren(action_type)
    names = set()
    for a in found:
        try:
            names.add(a.objectName())
        except Exception:
            pass
    try:
        from . import letgo
        letgo.let_go(found)
    except Exception:
        pass
    return names


_icons = {}
_icon_orig = [None]
_gen = {"paths": None, "wb": 0}
_unknown = [None]


def _paths_key():
    try:
        from PySide import QtCore
        return tuple(QtCore.QDir.searchPaths("icons"))
    except Exception:
        return None


def _no_such_icon():
    """FreeCAD's picture for an unknown name, without its "Cannot find icon" warning: that one popped up over the view."""
    import FreeCAD as App
    console, off = App.Console, []
    try:
        for name in console.GetObservers():
            if console.GetStatus(name, "Wrn"):
                console.SetStatus(name, "Wrn", False)
                off.append(name)
        return _icon_orig[0]("FreeWorks_NoSuchIcon_iconleak")
    finally:
        for name in off:
            console.SetStatus(name, "Wrn", True)


def _placeholder_image():
    """What FreeCAD hands back for a name it can't find (drawn once: one 47 kB placeholder on 26.3)."""
    if _unknown[0] is None:
        try:
            ic = _no_such_icon()
            sizes = ic.availableSizes() if ic is not None else []
            _unknown[0] = (tuple((s.width(), s.height()) for s in sizes),
                           ic.pixmap(16, 16).toImage() if ic is not None and not ic.isNull() else None)
        except Exception:
            _unknown[0] = ((), None)
    return _unknown[0]


def _is_placeholder(ic):
    sizes, img = _placeholder_image()
    try:
        if ic is None or img is None or ic.isNull():
            return False
        if tuple((s.width(), s.height()) for s in ic.availableSizes()) != sizes:
            return False
        return ic.pixmap(16, 16).toImage() == img
    except Exception:
        return False


def get_icon(name, *args, **kwargs):
    if args or kwargs or not isinstance(name, str) or not name:
        return _icon_orig[0](name, *args, **kwargs)
    from PySide import QtGui
    pk = _paths_key()
    if pk != _gen["paths"]:
        _gen["paths"] = pk
        _icons.clear()
    hit = _icons.get(name)
    if hit is not None:
        ic, wb = hit
        if ic is not None or wb == _gen["wb"]:
            ASTATS["icon_hit"] += 1
            return QtGui.QIcon(ic) if ic is not None else _placeholder_copy()
    ASTATS["icon_miss"] += 1
    ic = _icon_orig[0](name)
    if ic is None:
        return ic
    if _is_placeholder(ic):
        ASTATS["icon_unknown"] += 1
        _icons[name] = (None, _gen["wb"])          # asked again after the next workbench change (new resources)
        return ic
    _icons[name] = (QtGui.QIcon(ic), None)
    return ic


def _placeholder_copy():
    ASTATS["icon_unknown"] += 1
    try:
        return _ph_icon()
    except Exception:
        return None


_ph = [None]


def _ph_icon():
    from PySide import QtGui
    if _ph[0] is None:
        _ph[0] = QtGui.QIcon(_no_such_icon())
    return QtGui.QIcon(_ph[0])


def _wb_changed(*args):
    _gen["wb"] += 1


def install_icons():
    """Put get_icon in Gui.getIcon's place (like mainwin.py for getMainWindow). Same icon a call would return; an
    unknown name gets the same placeholder picture, drawn once."""
    if _icon_orig[0] is not None or not _a_enabled():
        return False
    import FreeCADGui as Gui
    if not hasattr(Gui, "getIcon"):
        return False
    _icon_orig[0] = Gui.getIcon
    get_icon.__doc__ = _icon_orig[0].__doc__
    Gui.getIcon = get_icon
    try:
        mw = Gui.getMainWindow()
        if mw is not None and hasattr(mw, "workbenchActivated"):
            mw.workbenchActivated.connect(_wb_changed)
    except Exception:
        pass
    return True
