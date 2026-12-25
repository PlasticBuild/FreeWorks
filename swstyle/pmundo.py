# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' undo inside a PropertyManager: Ctrl+Z while a page is open takes back the last pick
or the last value typed on the page (not a document step, which SolidWorks blocks while a page is
open); Ctrl+Y (or Ctrl+Shift+Z) puts it back. The Fillet / FilletXpert and Draft / DraftXpert pages
show SolidWorks' Undo and Redo buttons in the header; every page answers the keys.

The Undo and Redo buttons, their drop-down lists and the Edit menu do the same while a page is open
(take, below): a document step under an open page changed the part and left the page with its old
values, and Cancel then no longer put the part back.

The pages of the sketch tools that show their work in the sketch (Offset, the patterns, Move ...) do the same for
the values typed on them: a document step took the preview away under the page, and OK then made nothing.

The stack is per open page: value changes are seen through the page's fields (spin boxes, text,
lists, check boxes), picks through the selection, and it empties when the page closes.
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

import sys

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

Qt = QtCore.Qt
DONE = "swundo"
BUTTON_TITLES = ("Fillet", "FilletXpert", "Draft", "DraftXpert")

_undo, _redo = [], []
_busy = [False]
_watchers = {}


def clear():
    if _sketch_page() is not None:
        return          # no feature page is open, but a sketch tool's: the steps are its own
    del _undo[:]
    del _redo[:]
    _watchers.clear()
    _refresh()


def depth():
    return len(_undo), len(_redo)


def can_undo():
    return bool(_undo)


def can_redo():
    return bool(_redo)


# --------------------------------------------------------------------------- values
def _alive(w):
    try:
        w.objectName()
        return True
    except RuntimeError as _fw_err:
        _fw_log("pmundo.py:61", _fw_err)
        return False


def _get(w):
    if isinstance(w, QtWidgets.QAbstractSpinBox):
        if w.property("rawValue") is not None:
            return w.property("rawValue")
        if isinstance(w, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)):
            return w.value()        # a plain field: its text "10.00mm" set back is not read again
        return w.text()
    if isinstance(w, QtWidgets.QLineEdit):
        return w.text()
    if isinstance(w, QtWidgets.QComboBox):
        return w.currentIndex()
    if isinstance(w, QtWidgets.QAbstractButton):
        return w.isChecked()
    return None


def _set(w, value):
    _busy[0] = True
    try:
        if isinstance(w, QtWidgets.QAbstractSpinBox):
            if w.property("rawValue") is not None:
                w.setProperty("rawValue", value)
            elif isinstance(w, (QtWidgets.QDoubleSpinBox, QtWidgets.QSpinBox)) and isinstance(value, (int, float)):
                w.setValue(value)
            else:
                w.lineEdit().setText(str(value))
            try:
                w.editingFinished.emit()
            except Exception as _fw_err:
                _fw_log("pmundo.py:92", _fw_err)
        elif isinstance(w, QtWidgets.QLineEdit):
            w.setText(value)
            w.editingFinished.emit()
        elif isinstance(w, QtWidgets.QComboBox):
            w.setCurrentIndex(value)
        elif isinstance(w, QtWidgets.QAbstractButton):
            w.setChecked(value)
    finally:
        _busy[0] = False


class _Watch(QtCore.QObject):
    """One field: remembers its value and records a change as an undo step."""

    def __init__(self, w):
        super().__init__(w)
        self.w = w
        self.last = _get(w)
        if isinstance(w, QtWidgets.QAbstractSpinBox) or isinstance(w, QtWidgets.QLineEdit):
            w.editingFinished.connect(self.changed)
            if isinstance(w, QtWidgets.QAbstractSpinBox):
                w.installEventFilter(self)       # the arrows and the wheel change it without editingFinished
        elif isinstance(w, QtWidgets.QComboBox):
            w.currentIndexChanged.connect(self.changed)
        elif isinstance(w, QtWidgets.QAbstractButton):
            w.toggled.connect(self.changed)

    def eventFilter(self, watched, event):
        if isinstance(event, QtCore.QEvent):
            if event.type() in (QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.Wheel):
                QtCore.QTimer.singleShot(0, self.changed)
            elif event.type() == QtCore.QEvent.FocusIn and _alive(self.w):
                self.last = _get(self.w)     # a drag or a click in the view may have set it since
        return False

    def changed(self, *args):
        if _busy[0] or not _alive(self.w):
            return
        if isinstance(self.w, (QtWidgets.QComboBox, QtWidgets.QAbstractButton)) and \
                not (self.w.hasFocus() or self.w.underMouse()):
            self.last = _get(self.w)     # the page set it itself: not a step of the user's
            return
        now = _get(self.w)
        if now == self.last:
            return
        _undo.append(("value", self.w, self.last, now))
        del _redo[:]
        self.last = now
        _refresh()


def install(view):
    """Watch the page's fields (called from the PropertyManager dressing loop)."""
    for w in view.findChildren(QtWidgets.QWidget):
        try:
            if w.property(DONE) or not w.isVisible():
                continue
            if not isinstance(w, (QtWidgets.QAbstractSpinBox, QtWidgets.QLineEdit, QtWidgets.QComboBox,
                                  QtWidgets.QCheckBox, QtWidgets.QRadioButton)):
                continue
            if isinstance(w, QtWidgets.QLineEdit) and isinstance(w.parentWidget(), (QtWidgets.QAbstractSpinBox, QtWidgets.QComboBox)):
                continue
            if w.objectName() in ("SWStyle_PMTitle",) or w.objectName().startswith("SWHelp"):
                continue
            w.setProperty(DONE, True)
            _watchers[id(w)] = _Watch(w)
        except RuntimeError:
            continue


# --------------------------------------------------------------------------- picks
class _Picks:
    def addSelection(self, doc, name, sub, pnt):
        if _busy[0] or not _page_open():        # a sketch tool's page does not take a pick out when it is picked again
            return
        _undo.append(("pick", doc, name, sub))
        del _redo[:]
        _refresh()

    def removeSelection(self, doc, name, sub):
        pass

    def clearSelection(self, doc):
        pass


def _page_open():
    try:
        from . import pmconfirm
        return pmconfirm.open()
    except Exception as _fw_err:
        _fw_log("pmundo.py:183", _fw_err)
        return False


def _sketch_page():
    """The open page of a sketch tool that shows its work in the sketch, else None. With the pages of the drawing
    tools (Line, Circle ...) and of a dimension, Undo stays the sketch's own: it takes back the last curve."""
    try:
        module = sys.modules.get(__package__ + ".sketchtoolpm")
        page = module.current() if module is not None else None
        return page if page is not None and module.shows_work(page) and not module.elsewhere(page) else None
    except Exception as _fw_err:
        _fw_log("pmundo.py:sketch page", _fw_err)
        return None


def _open():
    return _page_open() or _sketch_page() is not None


def page_open():
    """A PropertyManager page is open: Undo and Redo are its own."""
    return _open()


def _pick(entry, add):
    _, doc, name, sub = entry
    _busy[0] = True
    try:
        if add:
            Gui.Selection.addSelection(doc, name, sub)
        elif Gui.Selection.isSelected(App.getDocument(doc).getObject(name), sub):
            Gui.Selection.removeSelection(doc, name, sub)     # FreeCAD's pages read the selection
        else:
            # the page took the pick into its own list and cleared the selection (Fillet, Delete
            # Face...): picked again, it takes the item out
            Gui.Selection.addSelection(doc, name, sub)
    except Exception as _fw_err:
        _fw_log("pmundo.py:197", _fw_err)
    finally:
        _busy[0] = False


def undo():
    if not _undo:
        return False
    entry = _undo.pop()
    if entry[0] == "value":
        _, w, old, new = entry
        if _alive(w):
            _set(w, old)
            watch = _watchers.get(id(w))
            if watch is not None:
                watch.last = old
    else:
        _pick(entry, False)
    _redo.append(entry)
    _refresh()
    return True


def redo():
    if not _redo:
        return False
    entry = _redo.pop()
    if entry[0] == "value":
        _, w, old, new = entry
        if _alive(w):
            _set(w, new)
            watch = _watchers.get(id(w))
            if watch is not None:
                watch.last = new
    else:
        _pick(entry, True)
    _undo.append(entry)
    _refresh()
    return True


# --------------------------------------------------------------------------- the Undo and Redo commands
COMMANDS = {"Std_Undo": (undo, "undo"), "Std_Redo": (redo, "redo")}


def _leave_picked(command):
    """A pick on a drawing opened the page, not a command: as in SolidWorks, Undo takes back the last step of the drawing
    (the drag or the paste of that item) once nothing typed on the page is left to take back. The page closes first."""
    drawings = sys.modules.get(__package__ + ".drawings")
    if drawings is None or any(entry[0] == "value" for entry in (_undo if command == "Std_Undo" else _redo)):
        return False
    if drawings.picked_pm() is not None:
        return drawings.end_picked()
    if not drawings.VIEW_PM or not drawings.VIEW_PM[0].form.property("swKeepKeys"):
        return False                            # no page of a picked view or dimension
    from . import drawselect
    drawselect.close_open()
    return True


def take(command):
    """Std_Undo / Std_Redo while a page is open: the page's own step. False: no page, FreeCAD's command runs."""
    if command not in COMMANDS or not _open() or _leave_picked(command):
        return False
    step, word = COMMANDS[command]
    if not step():
        say = "Nothing to %s on this page. OK or Cancel closes it." % word
        try:
            Gui.getMainWindow().statusBar().showMessage(say, 5000)
        except Exception as _fw_err:
            _fw_log("pmundo.py:take", _fw_err)
    return True


def names(which):
    """What the Undo / Redo drop-down lists while a page is open, the newest first; None: no page is open."""
    if not _open():
        return None
    rows = []
    for entry in reversed(_undo if which == "Undo" else _redo):
        if entry[0] == "value":
            rows.append("Change on this page")
        else:
            rows.append("Pick %s" % (entry[3] or entry[2]))
    return rows


def _hook_command():
    """Every way that runs the commands by name (touch bar, gestures, drop-down, search)."""
    original = Gui.runCommand
    if getattr(original, "swstyle_undo", False):
        return

    def run_command(name, *args, **kw):
        if name in COMMANDS and take(name):
            return None
        return original(name, *args, **kw)
    run_command.swstyle_undo = True
    Gui.runCommand = run_command


# --------------------------------------------------------------------------- keys and buttons
_buttons = []


def _refresh():
    for undo_b, redo_b in list(_buttons):
        try:
            # shown on the pages that have them (the header's fw_shows) once there is a step to take back or
            # forward: never a greyed button (no dead controls)
            shows = bool(undo_b.property("fw_shows"))
            undo_b.setEnabled(True)
            redo_b.setEnabled(True)
            undo_b.setVisible(shows and bool(_undo))
            redo_b.setVisible(shows and bool(_redo))
        except RuntimeError:
            _buttons.remove((undo_b, redo_b))


def register_buttons(undo_b, redo_b):
    _buttons.append((undo_b, redo_b))
    undo_b.clicked.connect(undo)
    redo_b.clicked.connect(redo)
    _refresh()


def shows_buttons(title):
    return any(title == t or title.startswith(t) for t in BUTTON_TITLES)


def _in_text(key):
    """The keyboard is in a page's text box, which takes back its own typing."""
    w = QtWidgets.QApplication.focusWidget()
    if not isinstance(w, (QtWidgets.QPlainTextEdit, QtWidgets.QTextEdit)) or w.isReadOnly():
        return False
    return w.document().isUndoAvailable() if key == Qt.Key_Z else w.document().isRedoAvailable()


class Keys(QtCore.QObject):
    """Ctrl+Z / Ctrl+Y / Ctrl+Shift+Z while a page is open: the page's own undo, not the document's."""

    def eventFilter(self, watched, event):
        if not isinstance(event, QtCore.QEvent) or event.type() not in (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride):
            return False
        key, mods = event.key(), event.modifiers()
        if not (mods & Qt.ControlModifier) or key not in (Qt.Key_Z, Qt.Key_Y):
            return False
        if mods & Qt.AltModifier or not _open() or _in_text(key):
            return False
        if event.type() == QtCore.QEvent.ShortcutOverride:
            event.accept()          # keeps Std_Undo's shortcut off; the KeyPress follows
            return True
        command = "Std_Redo" if key == Qt.Key_Y or (mods & Qt.ShiftModifier) else "Std_Undo"
        if _leave_picked(command):
            Gui.runCommand(command, 0)
        else:
            COMMANDS[command][0]()
        return True


_keys = None
_picks = None


def start():
    global _keys, _picks
    if _keys is None:
        _keys = Keys()
        from . import pmevents
        pmevents.hook("pm.undo", (QtCore.QEvent.KeyPress, QtCore.QEvent.ShortcutOverride), _keys.eventFilter)      # pkg98
    if _picks is None:
        _picks = _Picks()
        Gui.Selection.addObserver(_picks)
        _hook_command()
