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
_filter = None


class _Dispatcher(QtCore.QObject):
    FW_EVENT_TYPES = _BY_TYPE   # extapps/63: the guard (safeguards.py) answers False for types nothing is registered for

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        kind = event.type()
        handlers = _BY_TYPE.get(kind)
        if not handlers or not valid(obj):
            return False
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


def register(name, types, handler, *, first=False):
    """Registers handler(obj, event) -> bool for the event types; a name registers once (the
    later registration replaces the earlier one)."""
    _register(name, types, handler, first=first)


def _register(name, types, handler, *, first=False):
    """Return the identity of this registration, including across nested delivery."""
    types = tuple(types)
    unregister(name)
    registration = (types, handler)
    _NAMES[name] = registration
    for t in types:
        handlers = _BY_TYPE.setdefault(t, [])
        if first:
            handlers.insert(0, (name, handler))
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
    entry = _NAMES.pop(name, None)
    if entry is None:
        return False
    for t in entry[0]:
        _BY_TYPE[t] = [item for item in _BY_TYPE.get(t, ()) if item[0] != name]
        if not _BY_TYPE[t]:
            del _BY_TYPE[t]
    return True


def registered():
    return dict(_NAMES)


def installed():
    return valid(_filter)
