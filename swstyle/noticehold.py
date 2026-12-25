# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeCAD's red notice for an edge or face that is found again a moment later.

Cut a chamfered edge in two, or cancel a change: FreeCAD rebuilds with the old edge name, the chamfer fails, and a red
"Chamfer1: Invalid edge link: ..." stands over the model for five seconds. The add-on finds the edge again right after
that rebuild (persistrefs, rebuildretry), so the part is good while the notice is still there. SolidWorks shows nothing.

FreeCAD draws its notices in one small window. When that window comes up, or gets another text, each line about a lost
edge, face or vertex is held against the part:
- the feature is good again, or it stands under the rollback bar (it is rebuilt when the bar moves down, and FreeCAD
  reports it then): the line is left out;
- a sketch or plane is attached to a face that FreeCAD had not made yet ("AttachEngine3D: subshape not found ..."): the
  line is left out when what stands on that face is good;
- the rebuild is not finished yet: the line waits, and comes back as soon as the feature is still failed at the end;
- anything else stays as it is: every other message, a lost edge of a feature that is failed, and FreeWorks' own warning
  about a pick that is still lost (a mate or a decal never counts as failed: nothing else would tell the user).
The Report view keeps all of FreeCAD's lines. Switch Mod/FreeWorks HoldRebuildNotices (default on)."""
import html
import re
import time

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore

_FW_SEEN = set()
_FW_PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks"
SWITCH = "HoldRebuildNotices"
LABEL = "Gui::NotificationLabel"
WORDS = ("Invalid edge link", "Invalid face link", "Invalid vertex link", "Invalid shape name", "Invalid element",
         "subshape not found", "Base feature's TopoShape is invalid")
_ROW = re.compile(r"<tr>.*?</tr>", re.S)
_CELL = re.compile(r"<td[^>]*>(.*?)</td>", re.S)
_OWN = re.compile(r"FreeCAD: (.+) (\S+) lost its reference .*Select the reference again\.$", re.S)       # lostrefs
_ATTACH = re.compile(r"AttachEngine3D: subshape not found ([^\s.]+)\.")      # names the support, not what stands on it
_TIMES = re.compile(r"\s*\(\d+ [^()]*\)$")          # FreeCAD's " (2 times)", in any language
TEXT = (QtCore.QEvent.Resize, QtCore.QEvent.Move, QtCore.QEvent.UpdateRequest)      # what comes before a new text is drawn
_changing = [False]
_waiting = []       # messages held back until their rebuild is finished
STEP_MS = 60
MOST_STEPS = 50     # a line waits no longer than this while nothing is rebuilt: a mark that is never taken away must not hide it
_steps = {}         # waiting message -> [times it was looked at, names of the documents it can be about]
_overdue = {}       # messages that waited that long -> until when they are shown without waiting again
_timer = [None]


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(_FW_PARAMS).GetBool(SWITCH, True)
    except Exception:
        return True


def _plain(cell):
    return html.unescape(re.sub(r"<[^>]*>", "", re.sub(r"<br\s*/?>", "\n", cell))).strip()


def _standing_on(name):
    """What is attached to the object name; when that one is gone, whatever attached feature is failed."""
    out = []
    for doc in App.listDocuments().values():
        support = doc.getObject(name)
        for o in doc.Objects:
            if not hasattr(o, "AttachmentSupport"):
                continue
            if "Invalid" in o.State if support is None else any(s[0] is support for s in o.AttachmentSupport or ()):
                out.append(o)
    return out


def _named(message):
    """The features a message can be about: "Chamfer1: Invalid edge link: ..." starts with their label or name. Two open
    parts can both have a Chamfer1."""
    at = _ATTACH.search(message)
    if at is not None:
        return _standing_on(at.group(1))
    own = _OWN.match(message)
    if own is not None:
        message = own.group(1) + ": "
    out = []
    for doc in App.listDocuments().values():
        for o in doc.Objects:
            if message.startswith(o.Label + ": ") or message.startswith(o.Name + ": "):
                out.append(o)
    return out


def _unfinished(doc):
    """A rebuild of doc is running, or the picks are still to be looked at after it."""
    from . import persistrefs, rebuildretry
    return bool(doc.Recomputing or doc.Transacting or doc.Name in rebuildretry._busy or
                any(doc.Name in getattr(persistrefs, names, ()) for names in ("_queued", "_steps", "_busy")))


def _rolled_back(obj):
    from . import freezebar, rollbackhold
    body = freezebar.body_of(obj)
    return body is not None and any(o.Name == obj.Name for o in rollbackhold.below_bar(body))


def _still_lost(obj, prop):
    """FreeWorks' own warning named this pick: it is still not there, or obj never counts as failed (a mate, a decal)."""
    if not obj.isDerivedFrom("Part::Feature"):
        return True
    value = getattr(obj, prop, None)
    for link in value if isinstance(value, list) else [value]:
        if not isinstance(link, tuple) or len(link) != 2 or link[0] is None:
            continue
        for sub in [link[1]] if isinstance(link[1], str) else link[1]:
            try:
                if sub and (sub.startswith("?") or link[0].getSubObject(sub) is None):
                    return True
            except Exception:
                return True         # FreeCAD: no such element
    return False


def judge(message):
    """"keep", "drop" or "wait" for one message of FreeCAD's notice window."""
    own = _OWN.match(message)
    if own is None and not any(w in message for w in WORDS):
        return "keep"
    objs = _named(message)
    if not objs:
        return "keep" if _ATTACH.search(message) is None else "drop"
    wait = False
    pick = own.group(2) if own is not None else "AttachmentSupport" if _ATTACH.search(message) else None
    for o in objs:
        if ("Invalid" in o.State or pick is not None and _still_lost(o, pick)) and not _rolled_back(o):
            if not _unfinished(o.Document):
                return "keep"
            wait = True
    return "wait" if wait else "drop"


def _look(label):
    """Takes the lines out of the window that say nothing true any more. True: no line is left."""
    text = label.text()
    left, taken = 0, []
    for row in _ROW.findall(text):
        cells = [_plain(c) for c in _CELL.findall(row)]
        if len(cells) < 2:
            continue                # the head
        message = _TIMES.sub("", cells[-1])
        if cells[-2]:
            message = "%s: %s" % (cells[-2], message)       # the feature stands in the column of its own
        verdict = judge(message)
        if verdict == "keep" or verdict == "wait" and time.monotonic() < _overdue.get(message, 0):
            left += 1
            continue
        taken.append(row)
        if verdict == "wait" and message not in _waiting:
            _waiting.append(message)
            _steps[message] = [0, [o.Document.Name for o in _named(message)]]
    if not taken:
        return False
    if _waiting:
        _later()
    if left:
        for row in taken:
            text = text.replace(row, "", 1)
        _changing[0] = True
        try:
            label.setText(text)
            label.resize(label.sizeHint())
        finally:
            _changing[0] = False
    return not left


def _later():
    t = _timer[0]
    if t is None:
        t = _timer[0] = QtCore.QTimer(Gui.getMainWindow())
        t.setSingleShot(True)
        t.timeout.connect(_finished)
    if not t.isActive():
        t.start(STEP_MS)


def _finished():
    """The rebuild is over: what is still failed is reported now."""
    for message in list(_waiting):
        try:
            verdict = judge(message)
            times, names = _steps[message]
            docs = [App.listDocuments()[n] for n in names if n in App.listDocuments()]
            if not docs:
                verdict = "drop"        # its part is closed
            elif verdict == "wait" and not any(d.Recomputing for d in docs):
                _steps[message][0] += 1
                if times >= MOST_STEPS:
                    verdict = "keep"
                    _overdue[message] = time.monotonic() + 10
        except Exception as _fw_err:
            _fw_log("noticehold.py:finished", _fw_err)
            verdict = "keep"
        if verdict == "wait":
            continue
        _waiting.remove(message)
        _steps.pop(message, None)
        if verdict == "keep":
            _report(message)
    if _waiting:
        _later()


def _report(message):
    """Once more to the notice window only: the Report view, the status bar and the log file had it already."""
    names = [n for n in App.Console.GetObservers() if n != "NotificationAreaObserver" and App.Console.GetStatus(n, "Err")]
    for n in names:
        App.Console.SetStatus(n, "Err", False)
    try:
        App.Console.PrintError(message + "\n")
    finally:
        for n in names:
            App.Console.SetStatus(n, "Err", True)


def _hide(label):
    """Out of sight only. FreeCAD keeps a pointer to its last window and deletes that one itself when it makes the next:
    a window deleted here made FreeCAD stand still at its next message."""
    from .safeguards import valid
    if valid(label):
        label.hide()


class _Watch(QtCore.QObject):
    """The window stays up while more messages come: FreeCAD then only changes its text."""

    def eventFilter(self, obj, event):
        if event.type() in TEXT and obj.isVisible() and not _changing[0]:
            try:
                if _look(obj):
                    QtCore.QTimer.singleShot(0, lambda: _hide(obj))
            except Exception as _fw_err:
                _fw_log("noticehold.py:text", _fw_err)
        return False


_watch = [None]


def _on_show(obj, _event):
    try:
        if not obj.isWidgetType() or not obj.isWindow() or obj.metaObject().className() != LABEL or not enabled():
            return False
        if _look(obj):
            # this event comes before the window is on the screen: it never gets there
            obj.setAttribute(QtCore.Qt.WA_DontShowOnScreen, True)
            QtCore.QTimer.singleShot(0, lambda: _hide(obj))
            return False
        if _watch[0] is None:
            _watch[0] = _Watch(Gui.getMainWindow())
        obj.installEventFilter(_watch[0])
    except Exception as _fw_err:
        _fw_log("noticehold.py:show", _fw_err)
    return False


def start():
    from . import events
    events.register("noticehold", (QtCore.QEvent.Show,), _on_show)
