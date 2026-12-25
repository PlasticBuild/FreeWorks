# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' status-bar hint: pointing at a CommandManager button, a menu entry or a right-click entry
writes the command's description at the bottom left of the window, as its tooltip gives it.

FreeWorks' own buttons and menu entries carry a tooltip ("<b>Title</b><br>description") but no status tip,
so the status bar stayed empty (FreeCAD's own commands have status tips and keep them). One application
event filter fills it in: a button the pointer enters, the menu entry under the pointer (Qt sends an
empty status tip for it). A right-click entry with no tooltip of its own takes its catalog command's
tip (menu entries are named SWToolMenu_<catalog key>). The text is the tooltip's description in our
own words; SolidWorks' help texts are not copied.
"""

_FW_SEEN = set()


def _startq():
    """startq-1217: the add-on's one queue for delayed calls (one timer, not one per call)."""
    from . import startq
    return startq


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import re

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

_STATE = {}
_TAG = re.compile(r"<[^>]+>")


def description(tip, title=""):
    """The description part of a tooltip: the lines after the bold title, as plain text."""
    if not tip:
        return ""
    text = tip.replace("<br/>", "\n").replace("<br>", "\n").replace("<BR>", "\n")
    lines = [_TAG.sub("", ln).replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">").strip()
             for ln in text.split("\n")]
    lines = [ln for ln in lines if ln]
    if not lines:
        return ""
    plain_title = (title or "").replace("&", "").strip()
    if len(lines) > 1 and ("<b>" in tip or lines[0].replace("&", "") == plain_title):
        lines = lines[1:]
    out = " ".join(lines)
    return "" if out.replace("&", "") == plain_title else out


def _catalog_tip(name):
    if not name.startswith("SWToolMenu_"):
        return ""
    try:
        from . import catalog
        c = catalog.BY_KEY.get(name[len("SWToolMenu_"):])
        return (c.tip or "") if c is not None else ""
    except Exception:
        return ""


def action_hint(action):
    if action is None or action.isSeparator() or action.statusTip():
        return ""
    text = action.text().split("\t")[0]
    tip = action.toolTip()
    hint = description(tip, text) if tip and tip.replace("&", "") != text.replace("&", "") else ""
    return hint or description(_catalog_tip(action.objectName()), text)


def widget_hint(widget):
    """A CommandManager button (widgets.CommandButton: its catalog command's tip, whatever the tooltip size
    option says), a FreeCAD action shown as a button (ribbon.NativeActionButton) or any Qt button."""
    b = getattr(widget, "binding", None)
    cmd = getattr(b, "cmd", None)
    if cmd is not None:
        return description(getattr(cmd, "tip", "") or "", getattr(cmd, "label", ""))
    act = getattr(widget, "action", None)
    if isinstance(act, QtGui.QAction):
        return act.statusTip() or action_hint(act)
    if isinstance(widget, QtWidgets.QAbstractButton):
        return button_hint(widget)
    return ""


def button_hint(button):
    if button.statusTip():
        return ""
    title = button.text() if hasattr(button, "text") else ""
    hint = description(button.toolTip(), title)
    if not hint:
        act = button.defaultAction() if isinstance(button, QtWidgets.QToolButton) else None
        hint = action_hint(act) if act is not None else ""
    return hint


def _bar():
    mw = Gui.getMainWindow()
    return mw.statusBar() if mw is not None else None


def show(text):
    bar = _bar()
    if bar is not None and text:
        bar.showMessage(text)
        _STATE["shown"] = text


def clear():
    bar = _bar()
    if bar is not None and _STATE.get("shown") and bar.currentMessage() == _STATE["shown"]:
        bar.clearMessage()
    _STATE["shown"] = ""


class Filter(QtCore.QObject):
    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False     # PySide can hand a filter a stale wrapper instead of the event
        try:
            t = event.type()
            if t == QtCore.QEvent.Enter and isinstance(obj, QtWidgets.QWidget):
                hint = widget_hint(obj)
                if hint:
                    QtCore.QTimer.singleShot(0, lambda h=hint: show(h))
            elif t == QtCore.QEvent.Leave and isinstance(obj, QtWidgets.QWidget):
                if _STATE.get("shown"):
                    clear()
            elif t == QtCore.QEvent.StatusTip and not event.tip():
                menu = QtWidgets.QApplication.activePopupWidget()
                if not isinstance(menu, QtWidgets.QMenu):
                    return False
                hint = action_hint(menu.activeAction())
                if hint:
                    QtCore.QTimer.singleShot(0, lambda h=hint: show(h))
        except Exception as _fw_err:
            _fw_log("statustips.py:137", _fw_err)
        return False


READOUT_WIDTH = 380       # px for FreeCAD's own line (Preselected ...) once it sits on the right


_PRESEL = re.compile(r"^\s*Preselected:\s.*\(([^()]*)\)\s*$", re.S)
_NUM_UNIT = re.compile(r"(-?[0-9][0-9.,eE+-]*)\s+([^\s,;()]+)")


def readout_text(text):
    """SolidWorks shows only the pointer's coordinates there ("19.97mm -8.00mm 0mm") and never names the
    item under it: FreeCAD's "Preselected: Doc.Object.Edge1 (19.97 mm, -8.00 mm, 0.00 mm)" keeps the
    coordinates only (its document and object names are not the tree's labels). Other text is kept."""
    m = _PRESEL.match(text or "")
    if m is None:
        return text
    parts = [p.strip() for p in m.group(1).split(",") if p.strip()] if ";" not in m.group(1) else []
    if len(parts) != 3:                  # a decimal comma: the three values are split by "; " or spaces
        parts = ["%s %s" % pair for pair in _NUM_UNIT.findall(m.group(1))] or m.group(1).split()
    return " ".join(_NUM_UNIT.sub(r"\1\2", p) for p in parts)


def _fix_readout(label):
    try:
        text = label.text()
        if text.lstrip().startswith("Preselected:"):
            new = readout_text(text)
            if new != text:
                label.setText(new)
        _tidy_bar(label)
    except Exception as _fw_err:
        _fw_log("statustips.py:_fix_readout", _fw_err)


def _tidy_bar(label):
    """sbgaps-1127 (owner: "the buttons down there seem very spread apart"): FreeCAD's readout kept 120 px when it
    had nothing to show, and FreeCAD 1.1's empty input-hint label 20 px more, so a wide blank sat between the tag
    button and Donate | Feedback. Both take no room while empty; the readout stays just left of "Editing ..."
    (where SolidWorks writes its coordinates and the sketch state)."""
    bar = label.parentWidget()
    if bar is None:
        return
    empty = not label.text().strip()
    want = 0 if empty else 120
    if label.minimumWidth() != want:
        label.setMinimumWidth(want)
    if label.isVisible() == empty:
        label.setVisible(not empty)
    hint = bar.findChild(QtWidgets.QLabel, "hintLabel", QtCore.Qt.FindDirectChildrenOnly)
    if hint is not None:
        has = bool(hint.text().strip())
        if hint.isVisible() != has:
            hint.setVisible(has)
    info = bar.findChild(QtWidgets.QWidget, "SWStatusInfo", QtCore.Qt.FindDirectChildrenOnly)
    if info is not None and not empty and label.x() > info.x():
        _place_before(bar, label, info)


def _layout_safe():
    """itemat-safe r1 switch: Mod/FreeWorks LayoutItemSafe (default on). Off = the old itemAt walk."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("LayoutItemSafe", True)
    except Exception:
        return True


def _bar_order(bar):
    """The status bar's widgets in its own order (the index insertPermanentWidget counts in).
    itemat-safe r1: QStatusBar rebuilds its inner layouts on every add/remove, and every itemAt() leaves a
    QLayoutItem wrapper behind (PySide keeps it with the layout) that later aliases another Qt object (the
    statusslots crash on 26.3). No item is asked for: each of the bar's widgets is placed by QLayout.indexOf()
    in the layout that holds it (layouts are QObjects, so their wrappers die with them), the nested layouts by
    their own indexOf() in their parent layout. Layout order, as Qt draws it."""
    lay = bar.layout()
    if not _layout_safe():
        order = []
        stack = [lay] if lay is not None else []
        while stack:
            sub = stack.pop(0)
            for i in range(sub.count()):
                item = sub.itemAt(i)
                if item.widget() is not None:
                    order.append(item.widget())
                elif item.layout() is not None:
                    stack.insert(0, item.layout())
        return order
    if not isinstance(lay, QtWidgets.QLayout) or not _valid(lay):
        return _bar_order_by_x(bar)
    try:
        layouts = [lay] + [x for x in lay.findChildren(QtWidgets.QLayout) if _valid(x)]

        def place(w):
            for sub in layouts:
                i = sub.indexOf(w)
                if i >= 0:
                    path = [i]
                    cur = sub
                    while cur is not lay:
                        up = cur.parent()
                        if not isinstance(up, QtWidgets.QLayout):
                            return None
                        path.insert(0, up.indexOf(cur))
                        cur = up
                    return path
            return None
        placed = []
        for w in bar.findChildren(QtWidgets.QWidget):       # not only direct children: FreeCAD 26.3 nests them
            key = place(w)
            if key is not None:
                placed.append((key, w))
        placed.sort(key=lambda kw: kw[0])
        return [w for _key, w in placed]
    except RuntimeError:
        return _bar_order_by_x(bar)


def _valid(obj):
    try:
        import shiboken6
        return shiboken6.isValid(obj)
    except Exception:
        return True


def _bar_order_by_x(bar):
    """Fallback order: the bar's own widgets left to right (shown first, hidden ones after, as they lie)."""
    ws = [w for w in bar.findChildren(QtWidgets.QWidget, "", QtCore.Qt.FindDirectChildrenOnly) if w.isWindow() is False]
    return sorted(ws, key=lambda w: (w.isHidden(), w.x()))


def _place_before(bar, label, info):
    order = _bar_order(bar)
    order = [w for w in order if not isinstance(w, QtWidgets.QSizeGrip) and w is not label]
    if info not in order:
        return
    bar.removeWidget(label)
    bar.insertPermanentWidget(order.index(info), label, 0)
    label.show()


class _Readout(QtCore.QObject):
    """Rewrites FreeCAD's preselection line before it is drawn (a QLabel has no text-changed signal)."""

    def eventFilter(self, label, event):
        try:
            if event.type() == QtCore.QEvent.Paint:
                text = label.text()
                new = readout_text(text)
                if new != text:
                    label.setText(new)
        except Exception as _fw_err:
            _fw_log("statustips.py:readout_text", _fw_err)
        return False


def _move_readout(bar):
    """One message per place, as SolidWorks: FreeCAD 1.1 writes its own line (Preselected: ... and its
    coordinates) in a permanent label stretched over the bottom left, so a showMessage() text (the
    PropertyManager prompts, the Selection Filter...) was drawn over it, both unreadable. The label
    moves to the right-hand group, before Editing Part, where SolidWorks shows its coordinates; the
    left keeps the prompts. Nothing of FreeCAD's is lost."""
    labels = [w for w in bar.findChildren(QtWidgets.QLabel, "", QtCore.Qt.FindDirectChildrenOnly)
              if not w.objectName()]      # FreeCAD's own line is the one label it leaves unnamed
    for label in labels[:1]:
        bar.removeWidget(label)
        label.setObjectName("SWFreeCADReadout")
        label.setMinimumWidth(120)
        label.setMaximumWidth(READOUT_WIDTH)
        label.setSizePolicy(QtWidgets.QSizePolicy.Preferred, label.sizePolicy().verticalPolicy())
        label.setAlignment(QtCore.Qt.AlignRight | QtCore.Qt.AlignVCenter)
        _STATE["readout"] = _Readout(label)
        label.installEventFilter(_STATE["readout"])
        timer = QtCore.QTimer(label)        # FreeCAD writes the line on every pointer move, painted or not
        timer.setInterval(100)
        timer.timeout.connect(lambda lab=label: _fix_readout(lab))
        timer.start()
        _STATE["readout_timer"] = timer
        # the status bar's widgets in its own order (the index insertPermanentWidget counts in)
        order = [w for w in _bar_order(bar) if not isinstance(w, QtWidgets.QSizeGrip)]
        info = bar.findChild(QtWidgets.QWidget, "SWStatusInfo")
        index = order.index(info) if info in order else -1
        bar.insertPermanentWidget(index, label, 0)
        label.show()
        return True
    return False


class _OneText(QtCore.QObject):
    """Keeps FreeCAD 26.3's own line (its label has a name there: actionLabel) from being drawn over a message.
    Qt hides the label while a message is up, but the sketcher's mouse hints show it again, with its old text.
    "Preselected: Part1.Body.Sketch001..." is never drawn: its coordinates already stand at the right."""

    def eventFilter(self, label, event):
        try:
            if event.type() == QtCore.QEvent.Paint:
                bar = label.parentWidget()
                return (label.text().lstrip().startswith("Preselected:")
                        or isinstance(bar, QtWidgets.QStatusBar) and bool(bar.currentMessage()))
        except Exception as _fw_err:
            _fw_log("statustips.py:one_text", _fw_err)
        return False


def _one_text(bar):
    label = bar.findChild(QtWidgets.QLabel, "actionLabel", QtCore.Qt.FindDirectChildrenOnly)
    if label is None:
        return False
    _STATE["one_text"] = _OneText(label)
    label.installEventFilter(_STATE["one_text"])
    return True


def _hook_bar():
    try:
        bar = _bar()
        if bar is not None and _STATE.get("hooked") is not bar and (_move_readout(bar) or _one_text(bar)):
            _STATE["hooked"] = bar
    except Exception as _fw_err:
        _fw_log("statustips.py:readout", _fw_err)


def install():
    if "filter" in _STATE:
        return
    for ms in (0, 3000, 15000):         # FreeCAD may set up its status bar after the add-on starts
        _startq().later(ms, _hook_bar)
    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    _STATE["filter"] = Filter()
    try:
        # extapps/72: through the add-on's one dispatcher, for the three event types it reads (an application
        # filter of its own was called for every event Qt sends: ~10,000 when a sketch is closed)
        from . import events
        events.register("statustips", (QtCore.QEvent.Enter, QtCore.QEvent.Leave, QtCore.QEvent.StatusTip),
                        _STATE["filter"].eventFilter)
        return
    except Exception as _fw_err:
        _fw_log("statustips.py:events", _fw_err)
    app.installEventFilter(_STATE["filter"])
