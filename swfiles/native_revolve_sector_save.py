# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDPRT, without SOLIDWORKS, of an imported part whose only change is the angle of a full-turn Revolve.

native_revolve_sector writes the file; this module decides when it may, and checks the partial turn against the
solid FreeCAD rebuilt from the edited tree, so the saved part is the one on screen."""
import os
from math import radians

from . import native_revolve_sector as sector
from .native_pad_stretch_save import _rows, _values, publish, source_bytes

class NotThisEdit(sector.Refused):
    """The change is something other than a full-turn Revolve's angle."""


def revolve_edit(body):
    """(Revolution, new angle in degrees) when one Revolution's Angle, from 360, is the only change since opening."""
    from . import save_guard
    stored = getattr(body, "FwSourceTree", "")
    if not stored:
        raise NotThisEdit("The part was opened before FreeCAD kept its feature tree fingerprint")
    turns = [o for o in body.Group if getattr(o, "TypeId", "") == "PartDesign::Revolution"]
    if len(turns) != 1:
        raise NotThisEdit("The part has no single Revolve")
    turn = turns[0]
    before, after = _rows(stored), _rows(save_guard.fingerprint(body))
    if len(before) != len(after):
        raise NotThisEdit("Features were added or deleted")
    changed = [(a, b) for a, b in zip(before, after) if a != b]
    if len(changed) != 1:
        raise NotThisEdit("%d features changed" % len(changed))
    (old_row, new_row), = changed
    old_head, old_values = _values(old_row)
    new_head, new_values = _values(new_row)
    if old_head != new_head or not new_head.startswith("%s/PartDesign::Revolution/" % turn.Name):
        raise NotThisEdit("The change is not in the Revolve")
    differ = [(a, b) for a, b in zip(old_values, new_values) if a != b]
    if len(old_values) != len(new_values) or len(differ) != 1 or not differ[0][1].startswith("Angle="):
        raise NotThisEdit("The Revolve changed more than its angle")
    try:
        was = float(differ[0][0].partition("=")[2])
    except ValueError:
        raise NotThisEdit("The Revolve angle is not a number")
    if abs(was - 360.) > 1e-9:
        raise NotThisEdit("The Revolve was not a full turn")
    if getattr(turn, "Midplane", False) or getattr(turn, "Type", "Angle") not in ("Angle", 0):
        raise sector.Refused("Only a one-direction Revolve by angle can be written")
    return turn, float(getattr(turn.Angle, "Value", turn.Angle))


def features_mm(built):
    """The partial turn's corners and circles (mm; circles with their unit normal) for native_shape_match."""
    graph = built.graph
    circles = [tuple(x * 1000. for x in graph.value(n, "centre")) + (graph.value(n, "radius") * 1000.,
                                                                       tuple(graph.value(n, "normal")))
               for n in graph.nodes.values() if n.kind == 31]
    return sector.vertices_mm(built), circles


def problems(shape, built):
    from .native_shape_match import explain
    return explain(shape, *features_mm(built))


def matches(shape, built):
    """True when FreeCAD's rebuilt solid agrees with the partial turn (see native_shape_match)."""
    return not problems(shape, built)


def save(doc, body, path):
    """Write the edited part next to its source's bytes. Raises sector.Refused with the technical reason."""
    source = getattr(body, "FwSourceFile", "")
    if not source or not os.path.isfile(source) or not source.lower().endswith(".sldprt"):
        raise NotThisEdit("The part was not opened from a SOLIDWORKS part file")
    turn, angle = revolve_edit(body)
    if not 1. <= angle <= 359.:
        raise sector.Refused("Choose an angle between 1 and 359 degrees")
    shape = body.Shape
    if shape.isNull() or len(shape.Solids) != 1:
        raise sector.Refused("FreeCAD's rebuilt Body is not one solid")
    data = source_bytes(body, source)
    hints = [[x / 1000. for x in v.Point] for v in shape.Vertexes]
    tried = []

    def accept(built):
        found = problems(shape, built)
        tried.append(found)
        return not found
    try:
        result, details = sector.rewrite(data, radians(angle), accept=accept, hints=hints)
    except sector.Refused as exc:
        if "No partial turn matches" not in str(exc):
            raise
        from .native_shape_match import summary
        raise sector.Refused(summary(str(exc), tried)) from None
    read_back(data, result, details["feature"], radians(angle))
    publish(result, path)
    return details


def read_back(source, written, name, angle):
    """Raise sector.Refused unless the tree reader reads the written part as the source with `name` turned through
    `angle` radians: the same notes and features, every other feature as it was."""
    from .native_history_levels import _tree
    old, new = _tree(source), _tree(written)
    if not old or not old.get("features"):      # unreadable stays unreadable: FreeCAD's shape check is all there is
        if new and new.get("features"):
            raise sector.Refused("The written history reads differently from the part as opened")
        return
    if not new or (new.get("errors") or []) != (old.get("errors") or []):
        raise sector.Refused("The written history does not read back")
    a, b = old["features"], new["features"]
    if [f.get("name") for f in a] != [f.get("name") for f in b]:
        raise sector.Refused("The written history lists other features")
    for f, g in zip(a, b):
        if f.get("name") != name:
            if f != g:
                raise sector.Refused("%s changed in the written history" % f.get("name"))
            continue
        if g.get("angle") is None or abs(g["angle"] - angle) > 1e-9:
            raise sector.Refused("The written angle does not read back")
        rest = ("angle", "dimensions")
        if {k: v for k, v in f.items() if k not in rest} != {k: v for k, v in g.items() if k not in rest}:
            raise sector.Refused("%s changed in the written history" % name)
