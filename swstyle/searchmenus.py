# SPDX-License-Identifier: LGPL-2.1-or-later
"""Search Commands also finds what only the menu bar has.

SolidWorks' Search Commands lists menu commands as well as toolbar ones. FreeWorks' index (shell.CommandSearch) is built from the
CommandManager catalog and FreeCAD's registered commands, so a menu entry the assembly, motion, costing or SpeedPak modules add
straight to the menu bar (Mirror Components, Exploded View, New Motion Study, Costing, Smart Fasteners, Dissolve Assembly...) was never
found. This adds every leaf action of the menu bar that is not already in the index as "menu:<path>": found by its text, greyed when
disabled, run on Enter by triggering its action, its place shown as "Insert > Mirror Components...". The index is built again
when the menu bar changes (another document type, another menu set).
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

import FreeCAD as App

try:
    import FreeCADGui as Gui
    from PySide import QtCore
except ImportError:
    Gui = None


def _text(action):
    return action.text().split("\t")[0].replace("&", "").strip()      # not the key shown after a tab


def _fill_ours(menu):
    """The SolidWorks menus make their items as they open: made now so they can be searched."""
    if menu is not None and menu.objectName().startswith("SWMenu_"):
        try:
            menu.aboutToShow.emit()
        except Exception as _fw_err:
            _fw_log("searchmenus.py:fill", _fw_err)


def _find(menu, path):
    for act in menu.actions():
        if act.isSeparator() or _text(act) != path[0]:
            continue
        if len(path) == 1:
            return act if act.menu() is None else None
        if act.menu() is not None:
            found = _find(act.menu(), path[1:])
            if found is not None:
                return found
    return None


def _leaves(menu, path, out, depth=0):
    if depth > 6:
        return
    for act in menu.actions():
        if act.isSeparator():
            continue
        text = _text(act)
        sub = act.menu()
        if sub is not None:
            _leaves(sub, path + [text], out, depth + 1)
        elif text:
            out.append((text, path + [text], act))


def _signature(bar):
    sig = []
    for top in bar.actions():
        menu = top.menu()
        sig.append((_text(top), len(menu.actions()) if menu is not None else 0))
    return tuple(sig)


def _norm(text):
    return text.lower().rstrip(".… ")


def install():
    try:
        from . import shell as S
    except ImportError:
        return
    cls = getattr(S, "CommandSearch", None)
    if cls is None or getattr(cls, "_fw_menus", False):
        return
    # Both the title field and the S palette dispatch by name. The popup
    # and its list items can already be gone when the command runs.
    build, runnable, execute, where, typed, locate = (cls._build_index, cls._runnable, cls._execute, cls._where,
                                                      cls.typed, cls._locate_name)

    def _bar(self):
        try:
            return self.shell.native_menubar()
        except Exception:
            return None

    def _build_index(self, populate=True):
        build(self)
        self._menu_actions = {}
        self._menu_paths = {}
        bar = _bar(self)
        if bar is None:
            return
        if populate:
            for top in bar.actions():
                _fill_ours(top.menu())
        self._menu_sig = _signature(bar)
        have = {_norm(e[0]) for e in self._index}
        found = []
        for top in bar.actions():
            menu = top.menu()
            if menu is not None:
                start = len(found)
                _leaves(menu, [_text(top)], found)
                found[start:] = [(t, p, a, menu.objectName()) for t, p, a in found[start:]]
        added = 0
        for text, path, act, top_name in found:
            if _norm(text) in have:
                continue
            have.add(_norm(text))
            name = "menu:" + " > ".join(path)
            self._menu_actions[name] = act
            self._menu_paths[name] = (top_name, path)
            self._index.append((text, name, act.toolTip() or act.statusTip() or "", "", False, ""))
            added += 1
        self._index.sort(key=lambda x: x[0].lower())
        App.Console.PrintLog("FreeCAD: Search Commands also lists %d menu commands\n" % added)

    def _live(self, name):
        """Resolve the current path, even if a detached action is still alive."""
        top_name, path = getattr(self, "_menu_paths", {}).get(name, (None, None))
        bar = _bar(self)
        if not path or bar is None:
            return None
        for top in bar.actions():
            menu = top.menu()
            if menu is not None and menu.objectName() == top_name and _text(top) == path[0]:
                # Reopening a dynamic menu already replaced all its actions.
                # Emitting aboutToShow again for every result would invalidate
                # the other matches and could recreate a removed command.
                if not menu.actions():
                    _fill_ours(menu)
                act = _find(menu, path[1:])
                self._menu_actions[name] = act
                return act
        return None

    def _runnable(self, name):
        if isinstance(name, str) and name.startswith("menu:"):
            act = _live(self, name)
            try:
                return bool(act is not None and act.isEnabled())
            except RuntimeError:
                return False
        return runnable(self, name)

    def _execute(self, name):
        if isinstance(name, str) and name.startswith("menu:"):
            act = _live(self, name)
            try:
                if act is not None and act.isEnabled():
                    self.runs += 1
                    self.last_run = name
                    act.trigger()
            except Exception as error:
                App.Console.PrintError("%s: %s\n" % (name, error))
            return
        execute(self, name)

    def _where(self, name, locations=None):
        if isinstance(name, str) and name.startswith("menu:"):
            return name[5:].rsplit(" > ", 1)[0] if " > " in name else ""
        return where(self, name, locations)

    def _locate_name(self, name):
        if isinstance(name, str) and name.startswith("menu:"):
            try:
                self.shell.window.statusBar().showMessage("In the menu: " + name[5:], 8000)
            except Exception as _fw_err:
                _fw_log("searchmenus.py:150", _fw_err)
            return
        locate(self, name)

    def _typed(self, text, box):
        bar = _bar(self)
        if self._index is not None and bar is not None and getattr(self, "_menu_sig", None) != _signature(bar):
            self._index = None          # another menu set: the index is made again
        elif self._index is not None and text and getattr(self, "_search_names", None) is not None:
            # Resolving a result can register a command group after the
            # original snapshot. Re-index the existing menus on the next
            # query, without reopening or replacing their actions.
            if self._search_names != frozenset(Gui.listCommands()):
                _build_index(self, populate=False)
        return typed(self, text, box)

    cls._build_index, cls._runnable, cls._execute, cls._where, cls._locate_name, cls.typed = (
        _build_index, _runnable, _execute, _where, _locate_name, _typed)
    cls._fw_menus = True
