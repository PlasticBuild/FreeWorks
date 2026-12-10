# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the thickness of one Shell
(FreeCAD PartDesign::Thickness). Off unless the preference NativeShellSave is set (post-0.5.0 trial).

native_shell_edit writes the file; this module decides when it may, and checks the written solid against the solid
FreeCAD rebuilt, so the saved part is the one on screen. The feature tree fingerprint does not list a Thickness's
value, so the edit is recognised as: no fingerprinted value changed, and exactly one Thickness, opened with a
SOLIDWORKS Shell name, now differs from that Shell's stored thickness. Anything else that changed the shape fails the
shape check and is refused."""
import os

from . import native_shell_edit as shells
from .native_pad_stretch_save import changed_rows, features_mm, publish, source_bytes
from .native_round_edit_save import _failed


class NotThisEdit(shells.Refused):
    """The change is something other than one Shell's thickness."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeShellSave", False)
    except Exception:
        return False


def shell_edit(body, data):
    """(Thickness object, SOLIDWORKS Shell name, new thickness in metres)."""
    from . import save_guard
    from .part_save_version import format_from_streams
    from .native_body_position import codecs as load
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    changed = changed_rows(stored, save_guard.fingerprint(body), body.Group)
    if changed is None:
        raise NotThisEdit("Features were added or deleted")
    if changed:
        raise NotThisEdit("%d features changed" % len(changed))
    thick = [o for o in body.Group if getattr(o, "TypeId", "") == "PartDesign::Thickness"]
    if not thick:
        raise NotThisEdit("The part has no Shell")
    archive_codec, _ = load()
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    version = format_from_streams(streams)
    edits = []
    for obj in thick:
        label = str(getattr(obj, "Label", ""))
        if not shells.FEATURE.match(label):
            raise shells.Refused("%s was not opened with a SOLIDWORKS Shell name" % label)
        stored_value = shells.find_feature(streams[shells.rounds.HISTORY], version, label).value
        value = getattr(obj, "Value", None)
        now = float(getattr(value, "Value", value)) / 1000.
        if abs(now - stored_value) > 1e-9:
            edits.append((obj, label, now))
    if len(edits) != 1:
        raise NotThisEdit("No single Shell's thickness changed")
    obj, label, now = edits[0]
    if _failed(obj):
        raise shells.Refused("FreeCAD could not rebuild %s at the new thickness" % label)
    return obj, label, now


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises shells.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The Shell thickness writer is off (preference NativeShellSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    obj, name, new = shell_edit(body, data)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise shells.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        found.extend(explain(shape, *features_mm(solid)))
        return not found
    try:
        result, details = shells.rewrite(data, name, new, accept=accept)
    except shells.Refused as exc:
        if found:
            raise shells.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
