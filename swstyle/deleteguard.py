"""crashclass-r1: helpers for widgets that Qt deletes itself (WA_DeleteOnClose, deleteLater).

The crash class (CRASHCLASS-DELETEONCLOSE.md): Qt deletes the C++ side while Python still holds the widget
(a module list, a global), still filters its child widgets' events, or still has a timer queued on it.
Teardown then runs Python code on, or releases wrappers of, a half-deleted widget.

- forget_on_destroy(widget, clear): clear() runs (on the next event-loop turn) when widget is destroyed;
  the callback holds the widget's id, never the widget.
- drop_filters(owner, *targets): owner stops filtering each target still alive (call it in closeEvent).
Plain functions; nothing is patched.
"""
from PySide import QtCore

try:
    import shiboken6 as _shiboken
except Exception:           # pragma: no cover
    _shiboken = None


def _fw_log(site, err):
    try:
        import FreeCAD as App
        App.Console.PrintLog("FreeWorks %s: %r\n" % (site, err))
    except Exception:
        pass


def valid(obj):
    """True while obj's C++ side exists (False for None)."""
    if obj is None:
        return False
    if _shiboken is None:
        try:
            obj.objectName()
            return True
        except (RuntimeError, AttributeError):
            return False
    try:
        return bool(_shiboken.isValid(obj))
    except Exception:
        return False


def forget_on_destroy(widget, clear):
    """clear(key) runs once widget is destroyed, on the next event-loop turn; key = id(widget) when it was
    registered, so clear() can check that the reference it drops is still this widget's."""
    key = id(widget)

    def gone(*_args):
        try:
            QtCore.QTimer.singleShot(0, lambda: _run(clear, key))
        except Exception as err:
            _run(clear, key)
            _fw_log("deleteguard.py:gone", err)

    try:
        widget.destroyed.connect(gone)
    except Exception as err:
        _fw_log("deleteguard.py:forget_on_destroy", err)
    return key


def _run(clear, key):
    try:
        clear(key)
    except Exception as err:
        _fw_log("deleteguard.py:clear", err)


def drop_filters(owner, *targets):
    """owner.removeEventFilter on each target that still exists (ends child-event filtering before the delete)."""
    for t in targets:
        try:
            if valid(t):
                t.removeEventFilter(owner)
        except Exception as err:
            _fw_log("deleteguard.py:drop_filters", err)
