# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the number of instances or the
angle of one Circular Pattern (FreeCAD PartDesign::PolarPattern). Off unless the preference NativeCirPatternSave is
set (post-0.5.0 trial).

native_cpattern writes the file; this module decides when it may, and checks the written solid against the solid
FreeCAD rebuilt, so the saved part is the one on screen. The import makes each SOLIDWORKS Circular Pattern a
PolarPattern with its SOLIDWORKS name as Label, Occurrences = instances and Angle = the angle they span (360 for a
full ring). FreeCAD's step between instances is Angle / Occurrences for a full ring, Angle / (Occurrences - 1)
otherwise, or the Offset in Spacing mode. The edit is recognised as: exactly one such pattern now has another count
or step than its stored ones, and every changed fingerprint row is that pattern's. Anything else that changed the
shape fails the shape check."""
import os
from math import pi

from . import native_cpattern as patterns
from .native_pad_stretch_save import changed_rows, features_mm, publish, source_bytes
from .native_round_edit_save import _failed


class NotThisEdit(patterns.Refused):
    """The change is something other than one Circular Pattern's count or angle."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeCirPatternSave", False)
    except Exception:
        return False


def _number(value):
    return float(getattr(value, "Value", value))


def step_of(obj):
    """The angle between instances of a PolarPattern in radians, in either mode (degrees as SOLIDWORKS converts)."""
    count = int(getattr(obj, "Occurrences", 1))
    if str(getattr(obj, "Mode", "Extent")) == "Spacing":
        return _number(getattr(obj, "Offset")) * pi / 180.
    total = _number(getattr(obj, "Angle"))
    if abs(total - 360.) < 1e-9:
        return 360. / max(count, 1) * pi / 180.
    return total / max(count - 1, 1) * pi / 180.


def pattern_edit(body, data):
    """(PolarPattern object, SOLIDWORKS name, new count, new step in radians)."""
    from . import save_guard
    from .native_history_levels import _tree
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    changed = changed_rows(stored, save_guard.fingerprint(body), body.Group)
    if changed is None:
        raise NotThisEdit("Features were added or deleted")
    rows = {f.get("name"): f for f in (_tree(data) or {}).get("features", [])}
    edits = []
    for obj in body.Group:
        if getattr(obj, "TypeId", "") != "PartDesign::PolarPattern":
            continue
        label = str(getattr(obj, "Label", ""))
        row = rows.get(label)
        if not patterns.FEATURE.match(label) or row is None:
            continue
        angle = patterns._dimension(row, "D2")
        count, step = int(getattr(obj, "Occurrences", 0)), step_of(obj)
        if angle is None or row.get("TotalInstances") is None:
            continue
        if count != row["TotalInstances"] or abs(step - angle) > 1e-9:
            edits.append((obj, label, count, step, angle))
    if len(edits) != 1:
        raise NotThisEdit("No single Circular Pattern's count or angle changed")
    obj, label, count, step, angle = edits[0]
    if any(not a.startswith(obj.Name + "/") for a, _ in changed):
        raise NotThisEdit("Features other than %s changed" % label)
    if _failed(obj):
        raise patterns.Refused("FreeCAD could not rebuild %s" % label)
    return obj, label, count, (angle if abs(step - angle) <= 1e-9 else step)


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises patterns.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The Circular Pattern writer is off (preference NativeCirPatternSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    obj, name, count, step = pattern_edit(body, data)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise patterns.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        found.extend(explain(shape, *features_mm(solid)))
        return not found
    try:
        result, details = patterns.rewrite(data, name, count=count, angle=step, accept=accept)
    except patterns.Refused as exc:
        if found:
            raise patterns.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
