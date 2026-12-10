# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the native rectangle, datum, target face and settings of an analytical Wrap."""

from math import isclose
from struct import unpack_from


SELECTION = bytes.fromhex("7dc39425ad49b2547dc39425ad49b254")
LAYOUTS = {11000: (147, 986), 17000: (151, 1154)}
MODELS = {"Emboss": 0, "Deboss": 1}
INVERSE_AXES = (0., 0., 1., 0., 1., 0., -1., 0., 0.)


def annotate(tree, raw, history, names, arrays, version):
    wraps = [item for item in tree["features"] if item.get("kind") == "wrap"]
    if len(wraps) != 1 or version not in LAYOUTS or history is None:
        return
    timeline = tree["features"]
    wrap, = wraps
    if len(timeline) != 8 or timeline[-1] != wrap:
        return
    stock, plane, sketch = timeline[-4:-1]
    if ([item["type"] for item in (stock, plane, sketch)] != ["Extrusion", "RefPlane", "ProfileFeature"]
            or any(item.get("suppressed") for item in timeline)):
        return
    ids = {item["name"]: item["source_id"] for item in raw if item["source_id"] is not None}
    records = [[record for record in names if record.value == item["name"] and record.object_id == ids.get(item["name"])]
               for item in (stock, plane, sketch, wrap)]
    if any(len(group) != 1 or group[0].object_id is None for group in records):
        return
    solid, tool, profile, owner = (group[0] for group in records)
    if (not solid.offset < tool.offset < profile.offset < owner.offset
            or history[owner.offset - 10:owner.offset] != b"moEmboss_c"):
        return

    frame_offset, driver_offset = LAYOUTS[version]
    transform = owner.offset - frame_offset
    if (transform < profile.offset + 15 or unpack_from("<I", history, transform - 15)[0] != tool.object_id
            or history[transform - 7:transform] != bytes(6) + b"\x01"):
        return
    frame = unpack_from("<13d", history, transform)
    radius = -frame[11]
    if frame[:9] != INVERSE_AXES or frame[9:11] != (0., 0.) or frame[12] != 1. or not radius > 0:
        return
    dimensions = plane["dimensions"]
    if (len(dimensions) != 1 or dimensions[0]["name"] != "D1@" + tool.value
            or not isclose(dimensions[0].get("system_value", 0), radius, rel_tol=0, abs_tol=1e-12)):
        return
    saved = [row for row in arrays if row.owner_offset == profile.offset]
    if len(saved) != 1 or len(saved[0].segments) != 4 or any(
            item["kind"] != "line" or item["construction"] for item in saved[0].segments):
        return

    lane = history[owner.offset:]
    if len(lane) <= driver_offset + 8 or lane[404:410] not in (b"\x0d\x01\x01\0\0\0", b"\x12\x01\x01\0\0\0"):
        return
    depth, mode, pull = unpack_from("<dII", lane, 410)
    if (mode not in MODELS.values() or pull != 0 or not 0 < depth < radius
            or not isclose(unpack_from("<d", lane, driver_offset)[0], depth, rel_tol=0, abs_tol=1e-14)):
        return
    face = lane.find(b"moCompFace_c", driver_offset)
    marker = lane.find(SELECTION, face + 12) if face >= 0 else -1
    if marker < 0 or marker - face > 180 or unpack_from("<I", lane, marker + 26)[0] != solid.object_id:
        return

    rotation = [frame[column * 3 + row] for row in range(3) for column in range(3)]
    placement = {"rotation": rotation, "origin": [radius * 1000, 0., 0.], "scale": 1.}
    plane.update(rotation=rotation, origin=placement["origin"], native_wrap_offset=radius * 1000)
    sketch.update(parents=[tool.value], sketch={
        "to_model": placement, "native_wrap_support": tool.value, "segments": saved[0].segments,
        "points": saved[0].points, "relations": saved[0].relations, "dimensions": [],
    })
    wrap.update(kind="Wrap", parents=[profile.value, tool.value, solid.value],
                profile=profile.value, wrap_type=next(key for key, value in MODELS.items() if value == mode),
                thickness=depth * 1000, reverse=False, native_wrap_cylinder=radius * 1000)
    tree["errors"] = [error for error in tree["errors"] if error !=
                      {"where": profile.value, "error": "sketch support plane is unresolved"}]
    tree["native_cylindrical_wrap"] = True
