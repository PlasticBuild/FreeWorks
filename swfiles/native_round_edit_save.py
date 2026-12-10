# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the radius of one Fillet or the
size of one Chamfer.

native_round_edit writes the file; this module decides when it may, and checks the edited solid against the solid
FreeCAD rebuilt from the edited tree, so the saved part is the one on screen. The Fillet or Chamfer is matched to the
SOLIDWORKS feature by the label it was opened with (the reader names features as SOLIDWORKS does)."""
import os

from . import native_round_edit as rounds
from .native_pad_stretch_save import _values, changed_rows, features_mm, publish, source_bytes

KINDS = {"PartDesign::Fillet": "Radius=", "PartDesign::Chamfer": "Size="}


class NotThisEdit(rounds.Refused):
    """The change is something other than one Fillet's radius or one Chamfer's size."""


def _label(head):
    """name/type/label of a fingerprint row head; the label may itself hold '/'."""
    return head.split("/", 2)[2] if head.count("/") >= 2 else ""


def _failed(feature):
    """True when FreeCAD's last recompute of the feature failed (its shape is then the old one)."""
    try:
        if not feature.isValid():
            return True
    except Exception:
        pass
    state = getattr(feature, "State", None) or []
    return any(str(x) in ("Invalid", "Error") for x in state)


def round_edit(body):
    """(feature object, SOLIDWORKS feature name, new size in metres) when one Fillet's Radius or one Chamfer's Size
    is the only change since the part was opened."""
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
    kind = old_head.split("/")[1] if old_head.count("/") >= 2 else ""
    if old_head != new_head or kind not in KINDS:
        raise NotThisEdit("The change is not in a Fillet or Chamfer")
    differ = [(a, b) for a, b in zip(old_values, new_values) if a != b]
    if len(old_values) != len(new_values) or len(differ) != 1 or not differ[0][1].startswith(KINDS[kind]):
        raise NotThisEdit("The Fillet or Chamfer changed more than its size")
    name = old_head.split("/")[0]
    feature = next((o for o in body.Group if getattr(o, "Name", None) == name), None)
    if feature is None:
        raise NotThisEdit("The changed feature is not in the Body")
    if _failed(feature):
        raise rounds.Refused("FreeCAD could not rebuild %s at the new size (it may not fit the part)" % _label(old_head))
    label = _label(old_head)
    if not rounds.FEATURE.match(label):
        raise rounds.Refused("%s was not opened with a SOLIDWORKS Fillet or Chamfer name" % label)
    if kind == "PartDesign::Chamfer":
        # SOLIDWORKS chamfers open as "Distance and Angle": with the angle kept, changing the distance scales both
        # legs alike, as for an equal-distance chamfer. Two distances would need both changed together.
        if str(getattr(feature, "ChamferType", "Equal distance")) not in ("Equal distance", "Distance and Angle", "0", "2"):
            raise rounds.Refused("A chamfer with two distances cannot be written yet")
        value = feature.Size
    else:
        value = feature.Radius
    return feature, label, float(getattr(value, "Value", value)) / 1000.


def problems(shape, solid):
    from .native_shape_match import explain
    return explain(shape, *features_mm(solid))


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises rounds.Refused with the technical reason."""
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    feature, name, new = round_edit(body)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise rounds.Refused("FreeCAD's rebuilt Body is not one solid")
    data = source_bytes(body, source)
    found = []

    def accept(solid):
        found.extend(problems(shape, solid))
        return not found
    try:
        result, details = rounds.rewrite(data, name, new, accept=accept)
    except rounds.Refused as exc:
        if found:
            raise rounds.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
