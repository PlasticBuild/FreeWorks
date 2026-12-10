# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the depth of one blind Pad or
Pocket (an Extruded Boss or Cut in SOLIDWORKS).

native_extrude_depth writes the file; this module decides when it may, and checks the edited solid against the
solid FreeCAD rebuilt from the edited tree, so the saved part is the one on screen. The Pad or Pocket is matched to
the SOLIDWORKS feature by the label it was opened with (the reader names features as SOLIDWORKS does)."""
import os

from . import native_extrude_depth as depth
from .native_pad_stretch_save import _values, changed_rows, features_mm, publish, refusal, source_bytes, source_solid

KINDS = ("PartDesign::Pad", "PartDesign::Pocket")


class NotThisEdit(depth.Refused):
    """The change is something other than one Pad's or Pocket's depth."""


def _label(head):
    """name/type/label of a fingerprint row head; the label may itself hold '/'."""
    return head.split("/", 2)[2] if head.count("/") >= 2 else ""


def extrude_edit(body):
    """(feature object, SOLIDWORKS feature name, new depth in metres) when one Pad's or Pocket's Length is the only
    change since the part was opened."""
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
        raise NotThisEdit("The change is not in a Pad or Pocket")
    differ = [(a, b) for a, b in zip(old_values, new_values) if a != b]
    if len(old_values) != len(new_values) or len(differ) != 1 or not differ[0][1].startswith("Length="):
        raise NotThisEdit("The Pad or Pocket changed more than its depth")
    name = old_head.split("/")[0]
    feature = next((o for o in body.Group if getattr(o, "Name", None) == name), None)
    if feature is None:
        raise NotThisEdit("The changed feature is not in the Body")
    if getattr(feature, "Type", "Length") not in ("Length", "Dimension", 0) or getattr(feature, "Midplane", False):
        raise depth.Refused("Only a one-direction blind depth can be written")
    label = _label(old_head)
    if not depth.FEATURE.match(label):
        raise depth.Refused("%s was not opened with a SOLIDWORKS Extrude name" % label)
    return feature, label, float(getattr(feature.Length, "Value", feature.Length)) / 1000.


def problems(shape, solid):
    from .native_shape_match import explain
    return explain(shape, *features_mm(solid))


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises depth.Refused with the technical reason."""
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    feature, name, new = extrude_edit(body)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise depth.Refused("FreeCAD's rebuilt Body is not one solid")
    data = source_bytes(body, source)
    tried, solids = [], []

    def accept(solid):
        found = problems(shape, solid)
        tried.append(found)
        solids.append(solid)
        return not found
    try:
        result, details = depth.rewrite(data, name, new, accept=accept)
    except depth.Refused as exc:
        if "No stretch matches" not in str(exc):
            raise
        raise depth.Refused(refusal(str(exc), shape, tried, solids, lambda: source_solid(data))) from None
    publish(result, path)
    return details
