# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the measured single-plane Split with two retained bodies and a chamfer."""

from math import isclose, pi
from struct import unpack_from


TRIM = b"\xff\xff\x01\x00\x18\x00moEndFace3IntSurfIdRep_c"
BODY = b"\xff\xff\x01\x00\x11\x00moCompSolidBody_c"
EDGE = b"\xff\xff\x01\x00\x0b\x00moEdgeRef_c"
PLANE_AXES = (0., 0., 1., 0., -1., 0., 1., 0., 0.)


def annotate(tree, raw, version, history, names, frames):
    """Restore the Split timeline entry from its named owner and tool references."""
    split_rows = [item for item in raw if item["kind"].casefold() == "split"]
    if not split_rows:
        return True
    if len(split_rows) != 1 or version not in (11000, 17000) or history is None:
        return False
    split, = split_rows
    planes = [item for item in tree["features"] if item.get("kind") == "plane"]
    features = [item for item in tree["features"] if item.get("kind") != "plane"]
    if (split["suppressed"] or tuple(item["type"] for item in features) !=
            ("ProfileFeature", "Extrusion", "Chamfer") or len(planes) != 4
            or any(item.get("suppressed") for item in tree["features"])):
        return False
    _, pad, chamfer = features
    plane = planes[-1]
    labels = (pad["name"], plane["name"], split["name"], chamfer["name"])
    records = [[name for name in names if name.object_id is not None and name.value == label]
               for label in labels]
    if any(len(matches) != 1 for matches in records):
        return False
    stock, tool, operation, bevel = (matches[0] for matches in records)
    if (operation.object_id != split["source_id"] or not stock.offset < tool.offset < operation.offset < bevel.offset
            or history[operation.offset - 9:operation.offset] != b"moSplit_c"):
        return False
    payload = history[operation.offset:bevel.offset]
    if payload.count(TRIM) != 1 or payload.count(BODY) != 1 or payload.index(TRIM) >= payload.index(BODY):
        return False
    start = payload.index(TRIM) + len(TRIM)
    spec = payload[start:start + 64]
    if len(spec) != 64 or spec[6:18] != spec[34:46] or spec[10:14] == bytes(4):
        return False
    if (unpack_from("<I", spec, 6)[0], unpack_from("<I", spec, 14)[0]) != (operation.object_id, tool.object_id):
        return False
    if spec[58:64] != b"\x01\x00\x00\x00\x02\x00" or EDGE not in history[bevel.offset:bevel.offset + 800]:
        return False
    frame = frames.get(tool.offset, {}).get("to_model", {})
    origin = frame.get("origin", ())
    dimensions = plane["dimensions"]
    if (len(dimensions) != 1 or dimensions[0]["name"] != "D1@" + tool.value
            or len(origin) != 3 or tuple(frame.get("rotation", ())) != PLANE_AXES
            or origin[1:] != [0., 0.] or origin[0] <= 0
            or not isclose(dimensions[0].get("system_value", 0) * 1000, origin[0], abs_tol=1e-9)
            or chamfer.get("distance", 0) <= 0 or not isclose(chamfer.get("angle", 0), pi / 4, abs_tol=1e-10)):
        return False
    timeline = tree["features"]
    position = timeline.index(chamfer)
    if timeline[position - 1] != plane or timeline[position - 2] != pad:
        return False
    plane.update(origin=list(origin), rotation=list(PLANE_AXES), native_split_offset=origin[0])
    timeline.insert(position, {"name": operation.value, "type": "Split", "kind": "planar_split",
                               "parents": [stock.value, tool.value], "dimensions": [], "suppressed": False})
    chamfer.update(parents=[operation.value], native_split_chamfer=True)
    tree["native_planar_split"] = True
    return True
