# SPDX-License-Identifier: LGPL-2.1-or-later
"""The one place that listens to changes of view properties (FreeCAD's slotChangedObject of a Gui document observer).

FreeCAD tells such a listener about every change, also while the view of a new object is still being built. It hands
the view's Python side over with it, makes that side the first time it is asked for, and keeps it. Made while the view
is being built, it is the plain one of the base class: an assembly then had no isInEditMode, EnableMovement or
getDragger until the file was closed. FreeCAD's own joint and Insert commands stayed grey, a right click wrote an
error, and our Explode page had no handle to drag. One listener anywhere is enough for that.

So the listener is taken off when FreeCAD says that an object was added to the file, which it does before it builds the
view, and put back when the view is there. Never write slotChangedObject in a Gui observer; use

    from . import viewwatch
    viewwatch.listen(changed)          # changed(view_provider, name of the property)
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

_calls = []
_s = {"app": None, "gui": None, "changes": None, "on": False, "busy": 0, "back": False}


class _Changes:
    def slotChangedObject(self, vp, prop):
        _s["busy"] += 1
        try:
            for call in tuple(_calls):
                try:
                    call(vp, prop)
                except Exception as _fw_err:
                    _fw_log("viewwatch.py:%s" % getattr(call, "__module__", ""), _fw_err)
        finally:
            _s["busy"] -= 1


class _Added:
    """The file has a new object; its view is built right after this."""
    def slotCreatedObject(self, obj):
        # inside a call of the listener itself it stays: FreeCAD is still working with it
        if _s["on"] and not _s["busy"]:
            _off()
            if not _s["back"]:
                # an object without a view is never reported as built
                _s["back"] = True
                from PySide import QtCore
                QtCore.QTimer.singleShot(0, _on_again)


class _Built:
    def slotCreatedObject(self, vp):
        _on()


def _on():
    if _calls and not _s["on"]:
        import FreeCADGui as Gui
        Gui.addDocumentObserver(_s["changes"])
        _s["on"] = True


def _off():
    if _s["on"]:
        import FreeCADGui as Gui
        _s["on"] = False
        Gui.removeDocumentObserver(_s["changes"])


def _on_again():
    _s["back"] = False
    try:
        _on()
    except Exception as _fw_err:
        _fw_log("viewwatch.py:on", _fw_err)


def listen(call):
    """call(view_provider, property name) after every change of a view property, from now on."""
    if call in _calls:
        return
    _calls.append(call)
    if _s["app"] is None:
        import FreeCADGui as Gui
        _s["app"], _s["gui"], _s["changes"] = _Added(), _Built(), _Changes()
        App.addDocumentObserver(_s["app"])
        Gui.addDocumentObserver(_s["gui"])
    _on()


def unlisten(call):
    if call in _calls:
        _calls.remove(call)
        if not _calls:
            _off()
