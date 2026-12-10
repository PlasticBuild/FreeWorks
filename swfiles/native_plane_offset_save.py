# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the offset of one reference plane
(FreeCAD PartDesign::Plane). Off unless the preference NativePlaneOffsetSave is set (post-0.5.0 trial).

native_plane_offset writes the file; this module decides when it may, and checks the written solid against the solid
FreeCAD rebuilt, so the saved part is the one on screen. The import makes each SOLIDWORKS plane a PartDesign::Plane
with its SOLIDWORKS name as Label, placed where the feature tree puts it. The edit is recognised as: exactly one such
plane of a SOLIDWORKS offset plane (one D1 dimension) now sits elsewhere along its own normal, turned the same way,
and no fingerprint row changed except sketches that moved with what they are attached to. The new offset is the
plane's distance from the model origin along its normal (the writer only takes planes offset from a plane through the
origin, where that distance is the offset)."""
import os

from . import native_plane_offset as planes
from .native_pad_stretch_save import changed_rows, features_mm, publish, source_bytes


class NotThisEdit(planes.Refused):
    """The change is something other than one reference plane's offset."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativePlaneOffsetSave", False)
    except Exception:
        return False


def _xyz(v):
    return [float(getattr(v, a)) for a in ("x", "y", "z")]


def plane_edit(body, data):
    """(Plane object, SOLIDWORKS name, new offset in metres)."""
    from . import save_guard
    from .native_history_levels import _tree
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    changed = changed_rows(stored, save_guard.fingerprint(body), body.Group)
    if changed is None:
        raise NotThisEdit("Features were added or deleted")
    if changed:
        raise NotThisEdit("%d features changed" % len(changed))
    rows = {f.get("name"): f for f in (_tree(data) or {}).get("features", [])}
    edits = []
    for obj in body.Group:
        if getattr(obj, "TypeId", "") != "PartDesign::Plane":
            continue
        label = str(getattr(obj, "Label", ""))
        row = rows.get(label)
        if not planes.FEATURE.match(label) or row is None or row.get("type") != "RefPlane":
            continue
        dims = row.get("dimensions") or []
        origin, r = row.get("origin"), row.get("rotation")
        if len(dims) != 1 or not origin or not r or len(r) != 9:
            continue
        placement = obj.Placement
        now = _xyz(placement.Base)
        if max(abs(a - b) for a, b in zip(now, origin)) <= 1e-9:
            continue
        rot = placement.Rotation
        axes = [_xyz(rot.multVec(type(placement.Base)(*e))) for e in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
        stored_axes = [r[0:3], r[3:6], r[6:9]]
        if any(max(abs(a - b) for a, b in zip(u, w)) > 1e-9 for u, w in zip(axes, stored_axes)):
            raise NotThisEdit("%s turned" % label)
        n = r[6:9]
        move = [a - b for a, b in zip(now, origin)]
        along = sum(a * b for a, b in zip(move, n))
        if max(abs(m - along * c) for m, c in zip(move, n)) > 1e-9:
            raise NotThisEdit("%s moved across its own plane" % label)
        level = sum(a * b for a, b in zip(origin, n))
        offset = dims[0].get("system_value")
        if offset is None or abs(abs(level) / 1000. - offset) > 1e-9:
            raise planes.Refused("%s is not offset from a plane through the model origin" % label)
        edits.append((obj, label, abs(level + along) / 1000.))
    if len(edits) != 1:
        raise NotThisEdit("No single reference plane moved")
    return edits[0]


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises planes.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The plane offset writer is off (preference NativePlaneOffsetSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    obj, name, new = plane_edit(body, data)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise planes.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        found[:] = explain(shape, *features_mm(solid))
        return not found
    try:
        result, details = planes.rewrite(data, name, new, accept=accept)
    except planes.Refused as exc:
        if found:
            raise planes.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
