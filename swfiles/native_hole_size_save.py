# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the diameter and/or depth of one
Hole Wizard drilled hole (FreeCAD PartDesign::Hole opened with its SOLIDWORKS name). Off unless the preference
NativeHoleSave is set (post-0.5.0 trial).

native_hole_size writes the file; this module decides when it may, and checks the written solid against the solid
FreeCAD rebuilt, so the saved part is the one on screen. The fingerprint does not list a Hole's Diameter or Depth, so
the edit is recognised as: no fingerprinted value changed, and exactly one Hole, blind with an angled drill point,
now differs in Diameter or Depth from the hole the source's solid holds. Anything else that changed the shape fails
the shape check and is refused."""
import os
import re

from . import native_hole_size as holes
from .native_pad_stretch_save import changed_rows, features_mm, publish, source_bytes
from .native_round_edit_save import _failed


class NotThisEdit(holes.Refused):
    """The change is something other than one Hole's size."""


def enabled():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("NativeHoleSave", False)
    except Exception:
        return False


def _mm(value):
    return float(getattr(value, "Value", value)) / 1000.


def hole_edit(body, data):
    """(Hole object, SOLIDWORKS name, new diameter, new depth in metres)."""
    from . import save_guard
    from .sw2fc import xt
    from .native_body_position import codecs as load
    from . import native_pad_stretch as ps
    from . import native_round_edit as rounds
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    changed = changed_rows(stored, save_guard.fingerprint(body), body.Group)
    if changed is None:
        raise NotThisEdit("Features were added or deleted")
    if changed:
        raise NotThisEdit("%d features changed" % len(changed))
    found = [o for o in body.Group if getattr(o, "TypeId", "") == "PartDesign::Hole"]
    if not found:
        raise NotThisEdit("The part has no Hole")
    archive_codec, graph_codec = load()
    archive = archive_codec["parse_archive"](data)
    streams = {key: member.expanded for key, member in archive.streams.items()}
    keywords = streams.get(rounds.KEYWORDS, b"")
    active, _ = ps.split_partition(streams[rounds.PARTITION])
    solid = rounds.Local(graph_codec["decode"](xt, active))
    edits = []
    for obj in found:
        label = str(getattr(obj, "Label", ""))
        if not re.fullmatch(r"Hole\d+", label):
            continue
        oid = re.findall(rb'<HoleWizard id="(\d+)" Name="' + re.escape(label.encode()) + rb'"', keywords)
        if len(oid) != 1:
            continue
        try:
            hole = holes.find_hole(solid, int(oid[0]))
        except holes.Refused:
            continue
        if str(getattr(obj, "DepthType", "")) != "Dimension" or str(getattr(obj, "DrillPoint", "")) != "Angled":
            continue
        diameter, depth = _mm(obj.Diameter), _mm(obj.Depth)
        if abs(diameter - 2 * hole.radius) > 1e-9 or abs(depth - hole.depth) > 1e-9:
            edits.append((obj, label, diameter, depth))
    if len(edits) != 1:
        raise NotThisEdit("No single Hole Wizard hole changed size")
    obj, label, diameter, depth = edits[0]
    if _failed(obj):
        raise holes.Refused("FreeCAD could not rebuild %s at the new size" % label)
    return obj, label, diameter, depth


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises holes.Refused with the technical reason."""
    if not enabled():
        raise NotThisEdit("The Hole Wizard size writer is off (preference NativeHoleSave)")
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    data = source_bytes(body, source)
    obj, name, diameter, depth = hole_edit(body, data)
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise holes.Refused("FreeCAD's rebuilt Body is not one solid")
    found = []

    def accept(solid):
        from .native_shape_match import explain
        found.extend(explain(shape, *features_mm(solid)))
        return not found
    try:
        result, details = holes.rewrite(data, name, diameter, depth, accept=accept)
    except holes.Refused as exc:
        if found:
            raise holes.Refused("%s (%s)" % (exc, "; ".join(found))) from None
        raise
    publish(result, path)
    return details
