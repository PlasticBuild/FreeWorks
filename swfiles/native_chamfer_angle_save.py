# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the Angle of one Distance-Angle
Chamfer (FreeCAD PartDesign::Chamfer opened with its SOLIDWORKS name). Off unless the preference
NativeChamferAngleSave is set (post-0.5.0 trial).

native_chamfer_angle writes the file; this module decides when it may, and checks the written solid against the solid
FreeCAD rebuilt, so the saved part is the one on screen. That check also tells which face carries the chamfer's
distance (a 45-degree original does not say). The fingerprint lists a Chamfer's Angle, so the edit is recognised as
exactly one changed row: a Chamfer whose Angle, and nothing else, changed."""
import os

from . import native_chamfer_angle as chamfers
from .native_pad_stretch_save import _values, changed_rows, features_mm, publish, source_bytes
from .native_round_edit_save import _failed


class NotThisEdit(chamfers.Refused):
    """The change is something other than one Chamfer's angle."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeChamferAngleSave", False)
    except Exception:
        return False


def chamfer_edit(body):
    """(Chamfer object, SOLIDWORKS name, new angle in radians)."""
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
    if old_head != new_head or "/PartDesign::Chamfer/" not in old_head or len(old_values) != len(new_values):
        raise NotThisEdit("The change is not in a Chamfer")
    differ = [(a, b) for a, b in zip(old_values, new_values) if a != b]
    if len(differ) != 1 or not differ[0][1].startswith("Angle="):
        raise NotThisEdit("The Chamfer changed more than its angle")
    name = old_head.split("/")[0]
    obj = next((o for o in body.Group if getattr(o, "Name", None) == name), None)
    label = str(getattr(obj, "Label", ""))
    if obj is None or not chamfers.FEATURE.match(label):
        raise chamfers.Refused("%s was not opened with a SOLIDWORKS Chamfer name" % label)
    if str(getattr(obj, "ChamferType", "")) not in ("Distance and Angle", "2"):
        raise chamfers.Refused("%s is not a Distance-Angle chamfer" % label)
    if _failed(obj):
        raise chamfers.Refused("FreeCAD could not rebuild %s at the new angle" % label)
    value = getattr(obj, "Angle")
    # degrees to radians as SOLIDWORKS converts them (math.radians can differ by one bit)
    return obj, label, float(getattr(value, "Value", value)) * pi / 180.


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises chamfers.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The Chamfer angle writer is off (preference NativeChamferAngleSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    obj, name, new = chamfer_edit(body)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise chamfers.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        why = explain(shape, *features_mm(solid))
        found.extend(why)
        return not why
    try:
        result, details = chamfers.rewrite(data, name, new, accept=accept)
    except chamfers.Refused as exc:
        if found:
            raise chamfers.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
