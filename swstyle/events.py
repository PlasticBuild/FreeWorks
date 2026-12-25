# SPDX-License-Identifier: LGPL-2.1-or-later
"""One application-wide Qt event filter for the whole add-on.

Every module that needs to see application events registers a handler for the event types it
cares about; Qt calls one filter, and only the handlers for that type run. Before this, each
module installed its own QApplication filter (15 of them), and every one of them was called for
every event in FreeCAD.

    events.register("facehover", (QEvent.MouseMove, QEvent.Leave), handler)   # handler(obj, event) -> bool
    events.unregister("facehover")

A handler that returns True stops the event, as an eventFilter does. A handler that raises is
reported once in the Report view and keeps running. Passive window watchers run first, then ordinary handlers in registration order.
Modules that still install their own filter keep working; they move over one at a time."""
import FreeCAD as App
from PySide import QtCore, QtWidgets

from .safeguards import valid

_BY_TYPE = {}           # QEvent.Type -> [(name, handler)]
_NAMES = {}             # name -> (types, handler)
_FAILED = set()
_CONSUMED = set()       # (name, QEvent.Type) logged once when a handler eats an event
_PRE = set()            # names that run ahead of every other handler (a guard that was its own, newer filter)
_filter = None
_FRONT = [None, frozenset()]    # (handler, its types): the sketch tools' handlers, run ahead of everything here (053j)
_FRONT_FAILED = [False]
_LAST = [None, frozenset()]     # (handler, its types): runs when nobody else wanted the event (fwsketch/tallpick.py)
_PASSING = [0]          # that handler is handing the event on itself: it has been through all of ours already
_DEPTH = [0]            # application-filter deliveries of ours running now (053j r2: J1/J2)
_LATER = []             # work that changes Qt's application filter list, run once no delivery of ours is running
_LATER_SET = [False]


class _LiveTypes:
    """The types the filter acts on now: a registered handler's, or the front handler's."""
    __slots__ = ()

    def __contains__(self, t):
        return t in _BY_TYPE or t in _FRONT[1] or t in _LAST[1]


class _Dispatcher(QtCore.QObject):
    FW_EVENT_TYPES = _LiveTypes()   # extapps/63: the guard (safeguards.py) answers False for the other types

    def eventFilter(self, obj, event):
        _DEPTH[0] += 1
        try:
            return self._deliver(obj, event)
        finally:
            _DEPTH[0] -= 1
            if not _DEPTH[0] and _LATER:
                delivery_done()

    def _deliver(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        kind = event.type()
        if _PASSING[0] and kind in _LAST[1]:
            return False
        front = _FRONT[0]
        if front is not None and kind in _FRONT[1]:
            # what the sketch tools' own filter did when it ran right ahead of this one
            if not valid(obj):
                return False
            try:
                if front(obj, event):
                    return True
            except Exception as error:
                if not _FRONT_FAILED[0]:
                    _FRONT_FAILED[0] = True
                    App.Console.PrintWarning("FreeCAD sketch event handlers: %s\n" % error)
            if not valid(obj):
                return True
        handlers = _BY_TYPE.get(kind)
        if not handlers or not valid(obj):
            return self._last(obj, event, kind)
        for entry in tuple(handlers):
            if _filter is not self or not valid(self):
                break
            # A nested event can remove and re-register the same name and
            # callable. Only the original tuple belongs to this delivery.
            current = _BY_TYPE.get(kind)
            if current is not handlers and not any(item is entry for item in current or ()):
                continue
            name, handler = entry
            try:
                owner = getattr(handler, "__self__", None)
                if isinstance(owner, QtCore.QObject) and not valid(owner):
                    continue
                consumed = bool(handler(obj, event))
            except Exception as error:
                consumed = False
                if name not in _FAILED:
                    _FAILED.add(name)
                    App.Console.PrintWarning("FreeCAD event handler %s: %s\n" % (name, error))
            # Qt must not deliver the event to a receiver destroyed in a hook.
            if not valid(obj):
                return True
            if consumed:
                key = (name, kind)
                if key not in _CONSUMED:
                    _CONSUMED.add(key)
                    App.Console.PrintLog("FreeCAD events: %s consumed %s\n" % key)
                return True
        return self._last(obj, event, kind)

    @staticmethod
    def _last(obj, event, kind):
        last = _LAST[0]
        if last is None or kind not in _LAST[1] or not valid(obj):
            return False
        try:
            return bool(last(obj, event))
        except Exception as error:
            if "last" not in _FAILED:
                _FAILED.add("last")
                App.Console.PrintWarning("FreeCAD event handler (last): %s\n" % error)
            return False


def install():
    global _filter
    app = QtWidgets.QApplication.instance()
    if not valid(_filter) and valid(app) and not QtCore.QCoreApplication.closingDown():
        candidate = _Dispatcher(app)
        _filter = candidate
        try:
            app.installEventFilter(candidate)
        except Exception:
            if _filter is candidate:
                _filter = None
            if valid(candidate):
                candidate.deleteLater()
            raise
    return _filter


def remove():
    global _filter
    app = QtWidgets.QApplication.instance()
    old, _filter = _filter, None
    if valid(old) and valid(app):
        try:
            app.removeEventFilter(old)
        finally:
            if valid(old):
                old.deleteLater()


def watch(name, types, observer):
    """Share the application filter for passive observers. Keep Qt's newest-first
    order ahead of ordinary handlers. Keyboard and tool filters stay independent."""
    from . import safeguards
    if safeguards._orig_install is not None:
        safeguards._guard(type(observer))
    register(name, types, observer.eventFilter, first=True)


def register(name, types, handler, *, first=False, pre=False):
    """Registers handler(obj, event) -> bool for the event types; a name registers once (the
    later registration replaces the earlier one). pre=True: it runs ahead of every other handler,
    watchers included (a guard that drops an event before anything else sees it)."""
    _register(name, types, handler, first=first, pre=pre)


def _register(name, types, handler, *, first=False, pre=False):
    """Return the identity of this registration, including across nested delivery."""
    types = tuple(types)
    unregister(name)
    registration = (types, handler)
    _NAMES[name] = registration
    if pre:
        _PRE.add(name)
    for t in types:
        handlers = _BY_TYPE.setdefault(t, [])
        lead = 0
        while lead < len(handlers) and handlers[lead][0] in _PRE and handlers[lead][0] != name:
            lead += 1
        if pre:
            handlers.insert(0, (name, handler))
        elif first:
            handlers.insert(lead, (name, handler))
        else:
            handlers.append((name, handler))
    _FAILED.discard(name)
    try:
        install()
    except Exception:
        if _NAMES.get(name) is registration:
            unregister(name)
        raise
    return registration


def unregister(name):
    _PRE.discard(name)
    entry = _NAMES.pop(name, None)
    if entry is None:
        return False
    for t in entry[0]:
        _BY_TYPE[t] = [item for item in _BY_TYPE.get(t, ()) if item[0] != name]
        if not _BY_TYPE[t]:
            del _BY_TYPE[t]
    return True


def set_front(handler, types=()):
    """handler(obj, event) -> bool runs first for these types, ahead of every registered handler (None: none)."""
    _FRONT[1] = frozenset(types) if handler is not None else frozenset()
    _FRONT[0] = handler


def front():
    return _FRONT[0]


def set_last(handler, types=()):
    """handler(obj, event) -> bool runs for these types once no other handler wanted the event (None: none). It may hand
    the event on itself with pass_on() and return True."""
    _LAST[1] = frozenset(types) if handler is not None else frozenset()
    _LAST[0] = handler
    if handler is not None:
        install()


def pass_on(obj, event):
    """Delivers the event to obj now, past the handlers here, which have all had it."""
    _PASSING[0] += 1
    try:
        return QtCore.QCoreApplication.sendEvent(obj, event)
    finally:
        _PASSING[0] -= 1


def to_front():
    """Puts the shared filter at the front of Qt's application filters (Qt runs the newest first)."""
    f = install()
    app = QtWidgets.QApplication.instance()
    if valid(f) and valid(app):
        app.installEventFilter(f)       # again: Qt moves an installed filter to the front
    return f


def newer_filters():
    """The Python application filters installed after the shared one (None: not known)."""
    from . import safeguards
    if not safeguards.tracking() or not valid(_filter):
        return None
    return safeguards.newer_than(_filter)


def delivering():
    """True while one of our application filters is running for an event (Qt is walking its filter list)."""
    return _DEPTH[0] > 0


def after_delivery(fn):
    """Runs fn() now, or, while one of our application filters is running, once the event loop is back.

    053j r2 (review J1/J2): Qt walks its application filters by index. A filter removed and another one installed
    while that walk runs makes the walk skip the next filter (the shared one, at the event that ends a tool), and a
    filter newly installed in front makes it call the running filter again with the same event. Changes like
    that wait for this.
    053j r3 (review K1): no timer while waiting. The outermost delivery of ours arms one 0 ms timer when it ends
    (delivery_done). A menu or dialog that runs its own event loop inside one of our filters (a right-click that ends
    a tool, then a context menu) therefore keeps every tool start or stop in that loop waiting until it closes."""
    if not delivering():
        fn()
        return False
    if not any(f is fn for f in _LATER):
        _LATER.append(fn)
    return True


def delivery_done():
    """Called when the outermost delivery of ours ends: one 0 ms timer for the waiting work."""
    if _LATER and not _LATER_SET[0]:
        _LATER_SET[0] = True
        QtCore.QTimer.singleShot(0, _run_later)


def _run_later():
    _LATER_SET[0] = False
    if delivering():
        return          # a nested event loop ran the timer inside a delivery: the outermost one arms it again when it ends
    todo, _LATER[:] = list(_LATER), []
    for fn in todo:
        try:
            fn()
        except Exception as error:
            App.Console.PrintLog("FreeCAD events (later): %s\n" % error)


def registered():
    return dict(_NAMES)


def installed():
    return valid(_filter)
