# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep the native Sketcher property editor on the qualified D-profile branch."""
from contextlib import contextmanager
from math import isfinite

import FreeCAD as App


_MARKER = "FreeWorksNativeDProfile"
_observer = None


class _DimensionObserver:
    def __init__(self):
        self.before = {}
        self.busy = set()

    def _eligible(self, sketch, prop):
        return (prop == "Constraints" and getattr(sketch, _MARKER, False)
                and sketch not in self.busy and not sketch.Document.Restoring
                and not sketch.Document.Recomputing and not sketch.Document.Transacting)

    def slotBeforeChangeObject(self, sketch, prop):
        if not self._eligible(sketch, prop):
            return
        from .native_d_profile_constraints import _slots

        try:
            _, _, radial, length, _, _ = _slots(sketch)
            self.before[sketch] = (radial, length, sketch.getDatum(radial).Value,
                                   sketch.getDatum(length).Value)
        except (IndexError, ValueError, RuntimeError):
            self.before.pop(sketch, None)

    def slotChangedObject(self, sketch, prop):
        if prop != "Constraints":
            return
        previous = self.before.pop(sketch, None)
        if previous is None or not self._eligible(sketch, prop):
            return
        from .native_d_profile_constraints import _slots, set_dimensions

        radial, length, old_r, old_c = previous
        try:
            _, _, r, c, _, _ = _slots(sketch)
            if (r, c) != (radial, length):
                return
            radius, chord = sketch.getDatum(r).Value, sketch.getDatum(c).Value
        except (IndexError, ValueError, RuntimeError):
            return
        if (radius, chord) == (old_r, old_c):
            return
        try:
            if not all(isfinite(v) and v > 0 for v in (radius, chord)) or chord > 2 * radius:
                raise ValueError("The chord must be positive and fit inside the driving circle")
            set_dimensions(sketch, radius, chord)
        except (ValueError, RuntimeError) as error:
            set_dimensions(sketch, old_r, old_c)
            App.Console.PrintWarning(f"FreeCAD restored the previous D-profile dimensions. {error}\n")

    def slotDeletedObject(self, obj):
        self.before.pop(obj, None)

    def slotDeletedDocument(self, doc):
        for obj in tuple(self.before):
            if obj.Document == doc:
                del self.before[obj]


def install():
    global _observer
    if _observer is None:
        observer = _DimensionObserver()
        App.addDocumentObserver(observer)
        _observer = observer


def mark(sketch):
    """Called only after source-backed geometry and both native datums were verified."""
    install()
    if _MARKER not in sketch.PropertiesList:
        sketch.addProperty("App::PropertyBool", _MARKER, "Source file", "Native D-profile dimension binding")
        setattr(sketch, _MARKER, True)
        sketch.setEditorMode(_MARKER, 2)


@contextmanager
def editing(sketch):
    """The adapter updates several native rows. Suppress only its own callbacks."""
    observer = _observer
    if observer is None or sketch in observer.busy:
        yield
        return
    observer.busy.add(sketch)
    try:
        yield
    finally:
        observer.busy.discard(sketch)

