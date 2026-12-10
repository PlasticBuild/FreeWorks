# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the spacing of one Linear Pattern
(FreeCAD PartDesign::LinearPattern). Off unless the preference NativePatternSpacingSave is set (post-0.5.0 trial).

native_pattern_spacing writes the file; this module decides when it may, and checks the written solid against the
solid FreeCAD rebuilt, so the saved part is the one on screen. The import makes each SOLIDWORKS Linear Pattern a
LinearPattern with its SOLIDWORKS name as Label, Length = spacing x (instances - 1) and Occurrences = instances. The
spacing is read in either of FreeCAD's modes (Extent: Length / (Occurrences - 1); Spacing: Offset). The edit is
recognised as: exactly one such pattern now has another spacing than its stored one, every changed fingerprint row is
that pattern's, and its instance count is unchanged. Anything else that changed the shape fails the shape check."""
import os

from . import native_pattern_spacing as patterns
from .native_pad_stretch_save import changed_rows, features_mm, publish, source_bytes
from .native_round_edit_save import _failed


class NotThisEdit(patterns.Refused):
    """The change is something other than one Linear Pattern's spacing."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(
            "NativePatternSpacingSave", False)
    except Exception:
        return False


def _number(value):
    return float(getattr(value, "Value", value))


def spacing_of(obj):
    """The spacing of a LinearPattern in metres, in either mode."""
    count = int(getattr(obj, "Occurrences", 1))
    if str(getattr(obj, "Mode", "Extent")) == "Spacing":
        return _number(getattr(obj, "Offset")) / 1000.
    return _number(getattr(obj, "Length")) / 1000. / max(count - 1, 1)


def pattern_edit(body, data):
    """(LinearPattern object, SOLIDWORKS name, new spacing in metres)."""
    from . import save_guard
    from .native_history_levels import _tree
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    changed = changed_rows(stored, save_guard.fingerprint(body), body.Group)
    if changed is None:
        raise NotThisEdit("Features were added or deleted")
    found = [o for o in body.Group if getattr(o, "TypeId", "") == "PartDesign::LinearPattern"]
    if not found:
        raise NotThisEdit("The part has no Linear Pattern")
    rows = {f.get("name"): f for f in (_tree(data) or {}).get("features", [])}
    edits = []
    for obj in found:
        label = str(getattr(obj, "Label", ""))
        row = rows.get(label)
        if not patterns.FEATURE.match(label) or row is None or row.get("D1Spacing") is None:
            continue
        now = spacing_of(obj)
        if abs(now - row["D1Spacing"] / 1000.) > 1e-9:
            edits.append((obj, label, now, row))
    if len(edits) != 1:
        raise NotThisEdit("No single Linear Pattern's spacing changed")
    obj, label, now, row = edits[0]
    if any(not a.startswith(obj.Name + "/") for a, _ in changed):
        raise NotThisEdit("Features other than %s changed" % label)
    if int(getattr(obj, "Occurrences", 0)) != row.get("D1TotalInstances"):
        raise NotThisEdit("%s's number of instances changed" % label)
    if int(getattr(obj, "Occurrences2", 1) or 1) != 1:
        raise NotThisEdit("%s has a second direction" % label)
    if _failed(obj):
        raise patterns.Refused("FreeCAD could not rebuild %s at the new spacing" % label)
    return obj, label, now


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises patterns.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The Linear Pattern spacing writer is off (preference NativePatternSpacingSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    obj, name, new = pattern_edit(body, data)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise patterns.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        found.extend(explain(shape, *features_mm(solid)))
        return not found
    try:
        result, details = patterns.rewrite(data, name, new, accept=accept)
    except patterns.Refused as exc:
        if found:
            raise patterns.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
