# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recover the measured terminal blind cut's single-configuration state."""

from .configuration_objects import part_configuration_objects
from .operations import _name_trailer


def annotate(tree, raw, streams, resolved, names, version):
    if (version != 17000 or resolved is None or resolved[0] != "Contents/Config-0-ResolvedFeatures"
            or len(streams.get("Contents/CnfgObjs", b"")) != 90
            or sum(name.endswith("-ResolvedFeatures") for name in streams) != 1):
        return
    timeline = [row for row in tree["features"] if row.get("kind") != "plane"]
    if tuple(row["type"] for row in timeline) != ("ProfileFeature", "Extrusion", "ProfileFeature", "Cut"):
        return
    _, pad, sketch, cut = timeline
    if (cut.get("end") != "blind" or cut.get("parents") or cut.get("both_directions")
            or cut.get("operation") != "cut" or any(row["suppressed"] for row in timeline)
            or sketch.get("parents") != ["Front Plane"] or pad.get("end") != "blind"):
        return
    roster = {row["name"]: row for row in raw}
    raw_cut, raw_sketch = roster.get(cut["name"], {}), roster.get(sketch["name"], {})
    segments = sketch.get("sketch", {}).get("segments", ())
    if (raw_cut.get("kind") != "Cut-Extrude" or raw_cut.get("properties") != {}
            or raw_sketch.get("properties") != {"Dissectable": "true"}
            or set(raw_cut.get("parameters", ())) != {"D1"}
            or not segments or any(not seg.get("full_circle") or seg.get("construction") for seg in segments)):
        return
    try:
        (scope,) = part_configuration_objects(streams).values()
        ((cut_id, override),) = scope.features.items()
        roster_ids = [roster[row["name"]]["source_id"] for row in timeline]
        matching = [owner for owner in names if owner.object_id in roster_ids]
        if (scope.name != "Default" or not scope.active or not override.suppressed or override.parameters
                or cut_id != roster_ids[-1]
                or [(owner.object_id, owner.value) for owner in matching]
                != [(ident, row["name"]) for ident, row in zip(roster_ids, timeline, strict=True)]):
            return
    except (KeyError, ValueError):
        return
    history = resolved[1]
    boundary = _name_trailer(history, matching[-1])
    # The terminal Cut header retains its inactive mode even without an XML profile link.
    if boundary is None or history[boundary + 24:boundary + 42] != bytes.fromhex(
            "000001000201000000000100000000000000"):
        return
    cut.update(suppressed=True, parents=[sketch["name"]], saved_configuration_suppression=True)
