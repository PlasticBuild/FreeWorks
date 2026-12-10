# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the terminal 2024 feature mirror of a two-sided rectangular Pocket."""
from struct import unpack_from

from .named_rectangles import annotate as annotate_rectangles


_FEATURES = ["ProfileFeature", "Extrusion", "ProfileFeature", "Cut", "MirrorPattern"]


def selections(record):
    """Return the native seed, support stock, plane and geometry-only flag."""
    if (len(record) != 1209 or record[215:219] != bytes.fromhex("75 81 2b 80")
            or record[526:534] != bytes.fromhex("85 81 00 00 0a 81 0d 01")
            or record[906:910] != bytes.fromhex("be 80 2b 80")
            or record[989:993] != bytes.fromhex("68 42 00 00")
            or record[672:688] != bytes.fromhex("54 80 01 00 73 01 54 80 00 00 01 00 00 00 00 00")
            or record[688] not in (1, 2)):
        return None
    def owner(at):
        return unpack_from("<I", record, at)[0]
    seed, stock, plane = owner(534), owner(588), owner(993)
    if (not seed or not stock or len({seed, stock, plane}) != 3
            or any(owner(i) != seed for i in (370, 398))
            or any(owner(i) != stock for i in (350, 426, 446, 470, 490, 514))
            or any(owner(i) != plane for i in (219, 576, 910))
            or plane != 2 or unpack_from("<6d", record, 1099) != (0., 0., 0., 0., 0., 1.)):
        return None
    return seed, stock, plane, record[688] == 2


def annotate(tree, history, names, scalars, partition):
    features = [f for f in tree["features"] if f.get("kind") != "plane"]
    if [f["type"] for f in features] != _FEATURES:
        return
    stock_sketch, pad, cut_sketch, cut, mirror = features
    owners = [n for n in names if n.value == mirror["name"] and n.object_id is not None
              and history[max(0, n.offset - 17):n.offset] == b"moMirrorPattern_c"]
    if len(owners) != 1 or not (pad.get("both_directions") and cut.get("both_directions")):
        return
    row = owners[0]
    start = row.offset + 6 + len(row.value.encode("utf-16-le"))
    selected = selections(history[start:])
    if selected is None:
        return
    seed_id, stock_id, plane_id, geometry_only = selected
    owner_names = {n.object_id: n.value for n in names if n.object_id in selected[:3]}
    plane = owner_names.get(plane_id)
    if (owner_names.get(seed_id) != cut["name"] or owner_names.get(stock_id) != pad["name"]
            or not any(f.get("kind") == "plane" and f["name"] == plane for f in tree["features"])
            or mirror.get("parents") != [cut["name"], pad["name"]]
            or stock_sketch.get("parents") != [plane] or cut_sketch.get("parents") != [plane]):
        return
    annotate_rectangles({"features": features[:-1]}, history, names, scalars, partition, class_shift=4)
    if any(s.get("sketch", {}).get("rectangle_anchor", {}).get("kind") != "origin"
           for s in (stock_sketch, cut_sketch)):
        return
    for sketch in (stock_sketch, cut_sketch):
        sketch["sketch"]["native_plane_support"] = plane
    mirror.update(kind="native_corner_pocket_mirror", parents=[cut["name"], plane],
                  source_id=row.object_id, geometry_pattern=geometry_only)
    mirror.pop("seed_candidates", None)

