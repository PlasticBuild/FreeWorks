# SPDX-License-Identifier: LGPL-2.1-or-later
"""The sketch tools' application-wide event handlers (fix65), in one application filter
instead of a QApplication filter each.

    appevents.listen(owner, (QEvent.MouseMove, ...))     # owner.eventFilter(obj, event) -> bool
    appevents.stop(owner)

They share one application filter of our own (fix71b), which lets every other event type go at
once; inside it the newest handler runs first, as Qt runs the newest application filter first (a
running tool ahead of the drag watcher that was there before it)."""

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
from PySide import QtCore, QtWidgets

from . import leftbehind

NAME = "fwsketch"
_stack = []          # [(key, types, handler)], oldest first
_failed = set()
_own = [None]        # the fallback application filter (made once, kept: 053j r2)
_own_on = [False]    # it is in Qt's list now


def _key(owner):
    return "%s.%x" % (type(owner).__name__, id(owner))


def dispatch(obj, event):
    if not isinstance(event, QtCore.QEvent):
        return False
    t = event.type()
    if t in leftbehind.MOUSE:
        leftbehind.note(event)
    for key, types, handler in reversed(list(_stack)):
        if t not in types:
            continue
        try:
            if handler(obj, event):
                return True
        except Exception as error:
            if key not in _failed:
                _failed.add(key)
                App.Console.PrintWarning("FreeCAD sketch event handler %s: %s\n" % (key, error))
    return False


_types = [frozenset()]  # every type some handler wants: other events leave at once


class _LiveTypes:
    """`t in _LiveTypes()` is `t in _types[0]` as it is now (_sync replaces the set)."""
    __slots__ = ()

    def __contains__(self, t):
        return t in _types[0]


class _Own(QtCore.QObject):
    FW_EVENT_TYPES = _LiveTypes()   # extapps/63: the guard (safeguards.py) answers False for the other types

    def eventFilter(self, obj, event):
        try:
            if event.type() not in _types[0]:
                return False
        except Exception:
            return False
        depth = _shared_depth()
        if depth is None:
            return dispatch(obj, event)
        depth[0] += 1               # a tool that stops in here must not change Qt's filter list (053j r2: J1)
        try:
            return dispatch(obj, event)
        finally:
            depth[0] -= 1
            if not depth[0]:
                _done()


def _done():
    try:
        from .. import events as shared
        if shared._LATER:
            shared.delivery_done()
    except Exception as _fw_err:
        _fw_log("fwsketch/appevents.py:done", _fw_err)


def _shared_depth():
    try:
        from .. import events as shared
        return shared._DEPTH
    except Exception:
        return None


def _delivering():
    try:
        from .. import events as shared
        return shared.delivering()
    except Exception:
        return False


def _sync():
    """One application filter of our own, moved to the front whenever a handler starts.

    fix71b (2026-11-05): through the add-on's shared filter (events.py) the sketch tools ran
    behind every application filter installed after it, and on the PC some of those took the
    keys and drags first: typed-value boxes, drags and Smart Dimension went dead. Qt runs the
    newest application filter first, so (re)installing ours when a tool starts puts the running
    tool ahead of them again, as before fix65."""
    types = set()
    for _k, ts, _h in _stack:
        types.update(ts)
    _types[0] = frozenset(types)
    try:
        from .. import events as shared
        shared.unregister(NAME)        # an older copy of us may have registered there
    except Exception as _fw_err:
        _fw_log("fwsketch/appevents.py:83", _fw_err)
    app = QtWidgets.QApplication.instance()
    if app is None:
        return
    if types and _shared_ok():
        # speed 053j: no filter of our own. The add-on's shared filter goes to the front instead and runs these
        # handlers first, so they still run ahead of every other filter, as fix71b wants. Only while no other Python
        # application filter sits behind it, where this filter would have run ahead of it (else: our own filter).
        from .. import events as shared
        if _own_on[0]:
            if _delivering():
                # 053j r2 (J1): taking ours out and moving the shared one in while Qt walks the list skips the shared
                # filter for this event (the one that ends a tool). Ours keeps running the handlers (with the types
                # above) until the event loop is back.
                shared.after_delivery(_sync)
                return
            app.removeEventFilter(_own[0])
            _own_on[0] = False
        shared.set_front(dispatch, types)
        shared.to_front()
        return
    if types and not _own_on[0] and _switch_on() and _delivering():
        # 053j r2 (J2): a filter newly put in front while Qt walks the list makes Qt call the running filter (the
        # shared one) again with the same event. Until the event loop is back the shared filter runs the handlers
        # (from its next event on), then ours goes in.
        try:
            from .. import events as shared
            shared.set_front(dispatch, types)
            shared.after_delivery(_sync)
            return
        except Exception as _fw_err:
            _fw_log("fwsketch/appevents.py:later", _fw_err)
    _drop_front()
    if types:
        if _own[0] is None:
            _own[0] = _Own(app)
        app.installEventFilter(_own[0])  # again: Qt moves an installed filter to the front
        _own_on[0] = True
    elif _own_on[0]:
        app.removeEventFilter(_own[0])
        _own_on[0] = False


SHARED = "SketchFilterShared"


def _switch_on():
    """The switch is on and the shared way can work here (every Python install/remove on the application is seen)."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(SHARED, True):
            return False
        from .. import safeguards
        return safeguards.tracking()
    except Exception:
        return False


def _shared_ok():
    """Mod/FreeWorks SketchFilterShared (default on), and no other Python application filter installed after the shared
    one (ours, while it is installed, does not count: it goes)."""
    try:
        if not _switch_on():
            return False
        from .. import events as shared
        shared.install()
        newer = shared.newer_filters()
        return newer is not None and all(f is _own[0] for f in newer)
    except Exception as _fw_err:
        _fw_log("fwsketch/appevents.py:shared", _fw_err)
        return False


def _drop_front():
    try:
        from .. import events as shared
        if shared.front() is dispatch:
            shared.set_front(None)
    except Exception as _fw_err:
        _fw_log("fwsketch/appevents.py:front", _fw_err)


def in_shared():
    """True while the handlers run inside the add-on's shared filter (no filter of our own)."""
    try:
        from .. import events as s
        return s.front() is dispatch and not _own_on[0]
    except Exception:
        return False


def listen(owner, types, handler=None):
    """owner's handler (its eventFilter) sees the application's events of these types."""
    key = _key(owner)
    _stack[:] = [e for e in _stack if e[0] != key]
    _stack.append((key, frozenset(types), handler or owner.eventFilter))
    _failed.discard(key)
    _sync()


def stop(owner):
    key = _key(owner)
    before = len(_stack)
    _stack[:] = [e for e in _stack if e[0] != key]
    if len(_stack) != before:
        _sync()


def listening(owner):
    return any(e[0] == _key(owner) for e in _stack)
