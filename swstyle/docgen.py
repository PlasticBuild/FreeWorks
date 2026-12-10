# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change count of the open documents, and whether the pointer is busy in a view: for the pollers.

Several timers (rollback bar, origin planes, selection through transparency, drawing sheets) used to
walk every object of every open document on each pass. On a 10 000-object assembly a pass took
20-120 ms, several times a second, and the 3D view stuttered whenever one ran.

generation() rises on every document-level change: objects created, deleted or changed, a rebuild,
undo or redo, documents opened, closed or activated. An answer that depends only on the documents
can be kept for one generation with cached(key, compute).
View-only properties (Transparency, Display Mode) do not count: a GUI observer with slotChangedObject
would see them, but such an observer breaks FEM's mesh view providers (see silhouette.py). Pollers of
view-only state keep looking themselves, a slice of objects per pass (slice_of).

interacting() is True while a mouse button is held and for a moment after a wheel turn: a poller
skips its pass then and catches up on the next one, so a drag or a zoom is not interrupted.
"""

import time

import FreeCAD as App

_GEN = [0]
_CACHE = {}
_LAST_WHEEL = [0.0]
_SLICES = {}
WHEEL_QUIET = 0.4       # s after the last wheel step that still counts as zooming
_installed = []


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


_SHAPE_GEN = [0]
_SHAPE_PROPS = ("Shape", "Placement", "Visibility", "LinkedObject", "LinkPlacement", "Group")


def bump(*_args):
    _GEN[0] += 1
    _SHAPE_GEN[0] += 1


def shape_generation():
    """As generation(), but a changed property counts only when it changes what the view draws or where
    (shape, placement, visibility, link target, group): for answers about the drawn geometry."""
    if not _installed:
        generation()
    return _SHAPE_GEN[0]


class _Observer:
    """Document-level only: safe with every workbench's view providers."""

    def changed(self, *_args):
        if _installed and self is _installed[0]:
            bump()

    slotCreatedObject = slotRecomputedDocument = slotUndoDocument = slotRedoDocument = changed
    slotCreatedDocument = slotActivateDocument = slotRelabelDocument = slotFinishRestoreDocument = changed

    def deleted(self, *_args):
        if _installed and self is _installed[0]:
            bump()
            _CACHE.clear()
            _SLICES.clear()

    slotDeletedObject = slotDeletedDocument = deleted

    def slotChangedObject(self, obj, prop):
        if not _installed or self is not _installed[0]:
            return
        _GEN[0] += 1
        if prop in _SHAPE_PROPS:
            _SHAPE_GEN[0] += 1


def install():
    if _installed:
        return
    observer = _Observer()
    App.addDocumentObserver(observer)
    _installed.append(observer)
    try:
        from PySide import QtCore
        from . import events
        events.register("docgen-wheel", (QtCore.QEvent.Wheel,), _on_wheel)
    except Exception as error:
        _fw_log("docgen.py:wheel", error)


def remove():
    if _installed:
        observer = _installed.pop()
        App.removeDocumentObserver(observer)
    bump()
    _CACHE.clear()
    _SLICES.clear()
    _LAST_WHEEL[0] = 0.0
    from . import events
    events.unregister("docgen-wheel")


def _on_wheel(obj, event):
    _LAST_WHEEL[0] = time.monotonic()
    return False


def generation():
    if not _installed:
        install()
        _GEN[0] += 1        # nothing was watched before: no answer from then counts
    return _GEN[0]


def cached(key, compute):
    """compute() once per generation for key (kept answers are dropped when the generation moves on)."""
    gen = generation()
    hit = _CACHE.get(key)
    if hit is not None and hit[0] == gen:
        return hit[1]
    value = compute()
    if len(_CACHE) > 512:
        _CACHE.clear()
    _CACHE[key] = (gen, value)
    return value


def objects_of_type(doc, *type_ids):
    """doc's objects of these TypeIds, in document order (kept for the generation)."""
    return cached(("of_type", doc.Name, type_ids), lambda: [o for o in doc.Objects if o.TypeId in type_ids])


def interacting():
    """A mouse button held (a drag in the view, a slider, a box selection) or the wheel just turned."""
    try:
        from PySide import QtCore, QtWidgets
        if QtWidgets.QApplication.mouseButtons() != QtCore.Qt.NoButton:
            return True
    except Exception as _fw_err:
        _fw_log("docgen.py:buttons", _fw_err)
    return time.monotonic() - _LAST_WHEEL[0] < WHEEL_QUIET


def slice_of(name, objects, size):
    """The next size objects of a list walked a slice per pass, from where the last pass stopped."""
    n = len(objects)
    if n <= size:
        _SLICES[name] = 0
        return objects
    start = _SLICES.get(name, 0) % n
    _SLICES[name] = start + size
    part = objects[start:start + size]
    if len(part) < size:
        part = part + objects[:size - len(part)]
    return part
