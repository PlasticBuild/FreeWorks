# SPDX-License-Identifier: LGPL-2.1-or-later
"""The PropertyManager's application-wide event hooks go through the add-on's one dispatcher
(events.py, Interface) when it is there: hook(name, types, handler) registers handler(obj, event)
-> bool for those event types; unhook(name) takes it out. Without events.py (an older tree) the
same handler sits in a filter of its own on the QApplication, as before."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

from PySide import QtCore, QtWidgets

from . import safeguards, teardown

_own = {}       # name -> filter object, when the dispatcher is not there


class _Own(QtCore.QObject):
    def __init__(self, app, name, types, handler):
        super().__init__(app)
        self.name = name
        self.types = set(types)
        self.handler = handler

    def eventFilter(self, obj, event):
        if (not isinstance(event, QtCore.QEvent) or event.type() not in self.types
                or _own.get(self.name) is not self or not safeguards.valid(obj)):
            return False
        try:
            if _stopping() or not _usable(self.handler):
                return False
            consumed = bool(self.handler(obj, event))
        except Exception:
            consumed = False
        return consumed or not safeguards.valid(obj)


def _stopping():
    return teardown.closing() or QtCore.QCoreApplication.closingDown()


def _usable(handler):
    owner = getattr(handler, "__self__", None)
    return not isinstance(owner, QtCore.QObject) or safeguards.valid(owner)


_live = [None]      # None: not probed yet; True: the dispatcher delivers; False: deaf, own filters


def _dispatcher():
    try:
        from . import events
    except Exception:
        return None
    if _live[0] is None:
        if _held() or _probing:
            # extapps/72: start-up holds the add-on's application filters (extapps/64), the dispatcher's too, so a
            # probe now is never answered and every hook got a filter of its own for good (two more filters that
            # Qt calls for every event). The dispatcher is released with the others; asked again once it is.
            return events       # the first successful hook schedules the probe
        _live[0] = _probe(events)
    return events if _live[0] else None


def _held():
    try:
        from . import safeguards
        return safeguards.HOLD is not None
    except Exception:
        return False


_VIA = {}       # name -> exact registration tuple from events.registered()
_later = None


class _Check(QtCore.QTimer):
    def expired(self):
        if _later is not self:
            return
        _cancel_check()
        if _VIA and not _stopping():
            _recheck()


def _cancel_check():
    global _later
    timer, _later = _later, None
    if safeguards.valid(timer):
        timer.stop()
        timer.deleteLater()


def _recheck_later():
    global _later
    if not _VIA or _stopping():
        return
    if safeguards.valid(_later) and _later.isActive():
        return
    _cancel_check()
    app = QtWidgets.QApplication.instance()
    if not safeguards.valid(app):
        return
    timer = None
    try:
        timer = _Check(app)
        timer.setObjectName("FWPMDispatcherCheck")
        timer.setSingleShot(True)
        timer.timeout.connect(timer.expired)
        if not _VIA or _stopping() or safeguards.valid(_later):
            timer.deleteLater()
            return
        _later = timer
        timer.start(20000)
        if not timer.isActive():
            raise RuntimeError("PropertyManager dispatcher timer did not start")
    except Exception as error:
        if timer is _later:
            _cancel_check()
        elif safeguards.valid(timer):
            timer.deleteLater()
        _fw_log("pmevents.py:recheck", error)


def _recheck():
    """Move only still-owned hooks when the startup hold ends without delivery."""
    if not _VIA or _stopping():
        return
    from . import events
    for name, entry in tuple(_VIA.items()):
        if events.registered().get(name) is not entry or not _usable(entry[1]):
            unhook(name)
    if not _VIA:
        return
    if _held() or _probing:
        _recheck_later()
        return
    if _live[0] is None:
        _live[0] = _probe(events)
    if _live[0] or _stopping():
        return
    for name, entry in tuple(_VIA.items()):
        if _VIA.get(name) is not entry:
            continue
        if events.registered().get(name) is not entry:
            _VIA.pop(name, None)
            continue
        types, handler = entry
        if not _usable(handler):
            unhook(name)
            continue
        try:
            _install_own(name, types, handler, entry)
        except Exception as error:
            _fw_log("pmevents.py:recheck-install", error)
    if _VIA and not _stopping():
        _recheck_later()


_probing = False


def _probe(events):
    global _probing
    _probing = True
    try:
        return _probe_once(events)
    finally:
        _probing = False


def _probe_once(events):
    """Once: an event of our own sent through the application must reach a handler registered
    with the dispatcher (the coordinator's ask, 09:47Z: on the PC events.py can be there but deaf)."""
    seen = []
    key = "pm.probe.%x" % id(seen)
    registration = None
    kind = QtCore.QEvent.Type(QtCore.QEvent.registerEventType())
    try:
        registration = events._register(key, (kind,), lambda obj, event: seen.append(1) or False)
        target = QtCore.QObject()
        QtWidgets.QApplication.sendEvent(target, QtCore.QEvent(kind))
    except Exception:
        seen = []
    finally:
        try:
            if registration is not None and events.registered().get(key) is registration:
                events.unregister(key)
        except Exception as _fw_err:
            _fw_log("pmevents.py:66", _fw_err)
    if not seen:
        try:
            import FreeCAD as App
            App.Console.PrintLog("FreeCAD: the event dispatcher did not deliver a probe; the PropertyManager keeps its own filters\n")
        except Exception as _fw_err:
            _fw_log("pmevents.py:72", _fw_err)
    return bool(seen)


def _install_own(name, types, handler, entry=None):
    app = QtWidgets.QApplication.instance()
    if not safeguards.valid(app) or _stopping() or not _usable(handler):
        return None
    f = _Own(app, name, types, handler)
    try:
        app.installEventFilter(f)
        # Construction can send ChildAdded and installation can re-enter.
        if (name in _own or _VIA.get(name) is not entry or _stopping()
                or not safeguards.valid(f) or not _usable(handler)):
            return None
        if entry is not None:
            from . import events
            if events.registered().get(name) is not entry:
                _VIA.pop(name, None)
                return None
            events.unregister(name)
            _VIA.pop(name, None)
        _own[name] = f
        return "own"
    finally:
        if _own.get(name) is not f:
            _retire(f)


def _retire(f):
    if safeguards.valid(f):
        app = QtWidgets.QApplication.instance()
        try:
            if safeguards.valid(app):
                app.removeEventFilter(f)
        finally:
            if safeguards.valid(f):
                f.deleteLater()


def hook(name, types, handler):
    """handler(obj, event) -> True to stop the event. A name hooks once (a later hook replaces)."""
    types = tuple(types)
    unhook(name)
    if _stopping() or not _usable(handler):
        return None
    events = _dispatcher()
    if _stopping() or name in _VIA or name in _own:
        return None
    if events is not None:
        try:
            entry = events._register(name, types, handler)
            if events.registered().get(name) is not entry:
                return None
            _VIA[name] = entry
            if _live[0] is None:
                _recheck_later()
            return "events"
        except Exception as error:
            _fw_log("pmevents.py:register", error)
    return _install_own(name, types, handler)


def unhook(name):
    entry = _VIA.pop(name, None)
    if not _VIA:
        _cancel_check()
    if entry is not None:
        from . import events
        if events.registered().get(name) is entry:
            events.unregister(name)
    _retire(_own.pop(name, None))


def hooked(name):
    entry = _VIA.get(name)
    if entry is not None:
        from . import events
        return events.registered().get(name) is entry and _usable(entry[1])
    f = _own.get(name)
    return safeguards.valid(f) and _usable(f.handler)
