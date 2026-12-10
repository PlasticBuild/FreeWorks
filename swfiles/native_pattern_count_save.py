# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the number of instances of one
Linear Pattern (FreeCAD PartDesign::LinearPattern). Off unless the preference NativePatternCountSave is set (post-0.5.0
trial).

native_pattern_count writes the file; this module decides when it may, and checks the written solid against the
solid FreeCAD rebuilt, so the saved part is the one on screen. The import makes each SOLIDWORKS Linear Pattern a
LinearPattern with its SOLIDWORKS name as Label and Occurrences = instances. The edit is recognised as: exactly one
such pattern now has another Occurrences than its stored instance count, at the same spacing (in FreeCAD's Spacing
mode, or in Extent mode with Length moved to keep the spacing), every changed fingerprint row is that pattern's.
Anything else that changed the shape fails the shape check."""
import os

from . import native_pattern_count as counts
from .native_pad_stretch_save import changed_rows, features_mm, publish, source_bytes
from .native_pattern_spacing_save import spacing_of
from .native_round_edit_save import _failed


class NotThisEdit(counts.Refused):
    """The change is something other than one Linear Pattern's instance count."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(
            "NativePatternCountSave", False)
    except Exception:
        return False


def count_edit(body, data):
    """(LinearPattern object, SOLIDWORKS name, new instance count)."""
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
        if getattr(obj, "TypeId", "") != "PartDesign::LinearPattern":
            continue
        label = str(getattr(obj, "Label", ""))
        row = rows.get(label)
        if not counts.FEATURE.match(label) or row is None or row.get("D1TotalInstances") is None:
            continue
        if int(getattr(obj, "Occurrences", 0)) != row["D1TotalInstances"]:
            edits.append((obj, label, row))
    if len(edits) != 1:
        raise NotThisEdit("No single Linear Pattern's number of instances changed")
    obj, label, row = edits[0]
    if any(not a.startswith(obj.Name + "/") for a, _ in changed):
        raise NotThisEdit("Features other than %s changed" % label)
    if row.get("D1Spacing") is None or abs(spacing_of(obj) - row["D1Spacing"] / 1000.) > 1e-9:
        raise NotThisEdit("%s's spacing changed with its number of instances" % label)
    if int(getattr(obj, "Occurrences2", 1) or 1) != 1:
        raise NotThisEdit("%s has a second direction" % label)
    if _failed(obj):
        raise counts.Refused("FreeCAD could not rebuild %s at the new count" % label)
    return obj, label, int(obj.Occurrences)


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises counts.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The Linear Pattern count writer is off (preference NativePatternCountSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    obj, name, new = count_edit(body, data)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise counts.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        found.extend(explain(shape, *features_mm(solid)))
        return not found
    try:
        result, details = counts.rewrite(data, name, new, accept=accept)
    except counts.Refused as exc:
        if found:
            raise counts.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
