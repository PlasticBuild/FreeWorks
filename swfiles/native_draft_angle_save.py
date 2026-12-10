# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the angle of one Draft (FreeCAD
PartDesign::Draft opened with its SOLIDWORKS name). Off unless the preference NativeDraftSave is set (post-0.5.0
trial).

native_draft_angle writes the file; this module decides when it may, and checks the written solid against the solid
FreeCAD rebuilt, so the saved part is the one on screen. The fingerprint lists a Draft's Angle, so the edit is
recognised as exactly one changed row: a Draft whose Angle, and nothing else, changed. The shape check also chooses
the Draft's neutral plane among the ones the solid allows."""
import os

from . import native_draft_angle as drafts
from .native_pad_stretch_save import _values, changed_rows, features_mm, publish, source_bytes
from .native_round_edit_save import _failed


class NotThisEdit(drafts.Refused):
    """The change is something other than one Draft's angle."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeDraftSave", False)
    except Exception:
        return False


def draft_edit(body):
    """(Draft object, SOLIDWORKS Draft name, new angle in radians)."""
    from math import pi
    from . import save_guard
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    changed = changed_rows(stored, save_guard.fingerprint(body), body.Group)
    if changed is None:
        raise NotThisEdit("Features were added or deleted")
    if len(changed) != 1:
        raise NotThisEdit("%d features changed" % len(changed))
    (old_row, new_row), = changed
    old_head, old_values = _values(old_row)
    new_head, new_values = _values(new_row)
    if old_head != new_head or "/PartDesign::Draft/" not in old_head or len(old_values) != len(new_values):
        raise NotThisEdit("The change is not in a Draft")
    differ = [(a, b) for a, b in zip(old_values, new_values) if a != b]
    if len(differ) != 1 or not differ[0][1].startswith("Angle="):
        raise NotThisEdit("The Draft changed more than its angle")
    name = old_head.split("/")[0]
    obj = next((o for o in body.Group if getattr(o, "Name", None) == name), None)
    label = str(getattr(obj, "Label", ""))
    if obj is None or not drafts.FEATURE.match(label):
        raise drafts.Refused("%s was not opened with a SOLIDWORKS Draft name" % label)
    if _failed(obj):
        raise drafts.Refused("FreeCAD could not rebuild %s at the new angle" % label)
    value = getattr(obj, "Angle")
    # degrees to radians as SOLIDWORKS converts them (math.radians can differ by one ulp)
    return obj, label, float(getattr(value, "Value", value)) * pi / 180.


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises drafts.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The Draft angle writer is off (preference NativeDraftSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    obj, name, new = draft_edit(body)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise drafts.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        why = explain(shape, *features_mm(solid))
        found.extend(why)
        return not why
    try:
        result, details = drafts.rewrite(data, name, new, accept=accept)
    except drafts.Refused as exc:
        if found:
            raise drafts.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
