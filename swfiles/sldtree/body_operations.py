# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bounded native terminal body operations for measured part history."""

from math import isfinite
from struct import unpack_from

from .archive import read_classes


IDENTITY = (1., 0., 0., 0., 1., 0., 0., 0., 1.)


def _translation(payload, at):
    if len(payload) < at + 531 or payload[at + 26:at + 40] != bytes(14):
        return None
    count, object_class, owner_class, selection_kind = unpack_from("<HHHI",payload,at+40)
    if count != 1 or not (object_class & owner_class & 0x8000) or selection_kind != 2:
        return None
    first, repeated = unpack_from("<II",payload,at+53)
    count, primary, previous, sentinel, output_primary, output_copy = unpack_from("<IIIiII",payload,at+299)
    if count != 2 or first == 0 or primary != first or repeated != first or not previous or sentinel != -1:
        return None

    matrix = at+323
    identity = unpack_from("<9d",payload,matrix)
    present, x,y,z, scale = unpack_from("<Q4d",payload,matrix+72)
    xyz = (x,y,z)
    if identity != IDENTITY or present != 1 or scale != 1. or not all(map(isfinite,xyz)):
        return None
    if payload[matrix+112:matrix+172] != bytes(60) or unpack_from("<3d",payload,matrix+172) != xyz:
        return None
    copies, clone = unpack_from("<II",payload,matrix+196)
    if clone not in (0,1) or copies != clone or payload[matrix+204:matrix+208] != bytes(4):
        return None
    if clone:
        if output_primary != primary or not output_copy or output_copy in (primary,previous):
            return None
    elif (output_primary,output_copy) != (0,0):
        return None
    return {"translation_mm":tuple(value*1000. for value in xyz), "copy":bool(clone),
            "native_body_ids":(primary,previous)}


def _upstream_owner(tree, raw, terminal_id):
    features = [feature for feature in tree["features"] if feature.get("kind") != "plane"]
    if not features or features[0]["type"] != "ProfileFeature" or features[-1].get("kind") != "extrude":
        return None
    labels = [feature["name"] for feature in features]
    upstream = sorted((entry["source_id"],entry["name"]) for entry in raw
                      if entry["name"] in labels and isinstance(entry["source_id"],int))
    if [name for _ident,name in upstream] != labels:
        return None
    first = upstream[0][0]
    observed = {(entry["source_id"],entry["name"]) for entry in raw
                if first <= (entry["source_id"] or 0) < terminal_id}
    return labels[-1] if observed == set(upstream) else None


def annotate_body_mirror(tree,raw,history,names,version):
    from .body_mirror import LABELS, decode

    if version!=17000 or history is None:
        return
    operations = [item for item in raw if item["kind"].casefold()=="mirror"]
    if len(operations)!=1:
        return
    existing = operations[0]
    identifier = existing["source_id"]
    if identifier is None or existing["suppressed"] or any((item["source_id"] or 0)>identifier for item in raw):
        return
    layout = decode(history,names)
    if layout is None or layout.feature_name!=existing["name"]:
        return
    filtered = [item for item in tree["features"] if item["name"]!=layout.feature_name]
    previous = _upstream_owner({"features":filtered},raw,identifier)
    plane = [item for item in filtered if item.get("kind")=="plane" and item["name"]==LABELS[layout.axis]]
    if previous is None or len(plane)!=1:
        return
    tree["features"] = filtered + [{"name":layout.feature_name,"type":"MirrorSolid","kind":"body_mirror",
                                   "suppressed":False,"parents":[previous,plane[0]["name"]],"dimensions":[],
                                   "mirror_axis":layout.axis,"native_seed_id":layout.body_id,"copy":True}]


def _uniform_scale(payload, start, overrides, identifier):
    triplet = start+952
    if len(payload) < triplet+56 or len(overrides) != 124:
        return None
    factors = unpack_from("<3d",payload,triplet)
    factor = factors[0]
    if not isfinite(factor) or factor <= 0 or factors != (factor,)*3:
        return None
    if payload[triplet+24:triplet+32] != bytes.fromhex("01000000 00000100"):
        return None
    class_left,class_right,body_mode = unpack_from("<HHI",payload,triplet+32)
    first,second = unpack_from("<II",payload,triplet+43)
    if not (class_left & class_right & 0x8000) or body_mode != 2 or not first or first != second:
        return None
    if not overrides.startswith(b"\x01\x00\xff\xff\x01\x00\x14\x00moPartConfigObject_c"):
        return None
    if unpack_from("<IIIH",overrides,28) != (0,identifier,0,0) or unpack_from("<H",overrides,58) != (1,):
        return None
    if overrides[84:94] != bytes.fromhex("01000000 0100 ffffffff") or unpack_from("<3d",overrides,60) != factors:
        return None
    return {"uniform_factor":factor,"native_body_id":first}


def general_move(payload, at):
    """The transform of a Move/Copy data record of any selection size, or None.

    After the selection comes u32 count, the ids of the bodies in the part, three u32 words, the
    rotation (9 doubles, row-major), u64 0 for a placement solved from mates or 1 for typed values,
    the translation (3 doubles, metres) and the scale 1.0.
    """
    for head in range(at + 280, min(at + 360, len(payload) - 4)):
        count, = unpack_from("<I", payload, head)
        if not 1 <= count <= 64:
            continue
        matrix = head + 4 + 4 * count + 12
        if matrix + 112 > len(payload):
            continue
        bodies = unpack_from("<%dI" % count, payload, head + 4)
        if not all(100 < body < 0x10000 for body in bodies) or len(set(bodies)) != count:
            continue
        rotation = unpack_from("<9d", payload, matrix)
        present, x, y, z, scale = unpack_from("<Q4d", payload, matrix + 72)
        if present not in (0, 1) or scale != 1. or not all(map(isfinite, (*rotation, x, y, z))):
            continue
        rows = [rotation[0:3], rotation[3:6], rotation[6:9]]
        if any(abs(sum(a * b for a, b in zip(rows[i], rows[j])) - (i == j)) > 1e-9 for i in range(3) for j in range(3)):
            continue
        det = (rows[0][0] * (rows[1][1] * rows[2][2] - rows[1][2] * rows[2][1])
               - rows[0][1] * (rows[1][0] * rows[2][2] - rows[1][2] * rows[2][0])
               + rows[0][2] * (rows[1][0] * rows[2][1] - rows[1][1] * rows[2][0]))
        if abs(det - 1.) > 1e-9:
            continue
        clean = [0. if abs(value) < 1e-12 else value for value in rotation]
        return {"rotation": clean, "translation_mm": [x * 1000., y * 1000., z * 1000.],
                "placed_by": "values" if present else "mates", "part_bodies": list(bodies)}
    return None


def _mid_tree_move(tree, raw, payload, names, operation):
    """A Body-Move/Copy with features after it: a "move_bodies" row in its tree position."""
    if payload is None:
        return False
    matches = [record for record in names if record.object_id == operation["source_id"] and record.value == operation["name"]]
    if len(matches) != 1:
        return False
    name = matches[0]
    classes = read_classes(payload)
    if not any(cls == "moMoveCopyBody_c" and at + 6 + len(cls) == name.offset for at, cls in classes):
        return False
    data = [at for at, cls in classes if at > name.offset and cls == "moMoveCopyBodyData_c"]
    if not data:
        return False
    data = data[0]
    decoded = general_move(payload, data)
    if decoded is None:
        return False
    selected, repeated = unpack_from("<II", payload, data + 53)
    row = {"name": name.value, "type": "MoveCopyBody", "kind": "move_bodies", "suppressed": False,
           "copy": False, "placed_by": decoded["placed_by"],
           "transform": {"rotation": decoded["rotation"], "translation_mm": decoded["translation_mm"]},
           "dimensions": [], "native_part_body_ids": decoded["part_bodies"]}
    picked = [body for body in (repeated, selected) if body in decoded["part_bodies"]]
    if picked:
        row["native_body_ids"] = picked[:1]
    order = {entry["name"]: entry["source_id"] for entry in raw}
    features = tree["features"]
    position = len(features)
    for index, item in enumerate(features):
        if (order.get(item.get("name")) or -1) > operation["source_id"]:
            position = index
            break
    row["parents"] = [features[position - 1]["name"]] if position else []
    features.insert(position, row)
    return True


def annotate_terminal_body_operation(tree, raw, payload, names, scalars, version, overrides=b""):
    operations = [feature for feature in raw if feature["kind"].casefold() in ("body-move/copy","scale","deleteface")]
    if not operations:
        return True
    if len(operations) != 1 or payload is None or version != 17000:
        return False
    operation = operations[0]
    identifier = operation["source_id"]
    if (not operation["suppressed"] and identifier is not None and operation["kind"].casefold() == "body-move/copy"
            and any((feature.get("source_id") or 0) > identifier for feature in raw)):
        return _mid_tree_move(tree, raw, payload, names, operation)
    if operation["suppressed"] or identifier is None or any(
            (feature.get("source_id") or 0) > identifier for feature in raw):
        return False
    matches = [record for record in names if record.object_id == identifier and record.value == operation["name"]]
    if len(matches) != 1:
        return False
    name = matches[0]
    classes = read_classes(payload)
    if operation["kind"].casefold() == "deleteface":
        from .delete_patch_history import describe

        seed = _upstream_owner(tree,raw,identifier)
        if seed is None or not any(cls=="moDelFace_c" and at+6+len(cls)==name.offset for at,cls in classes):
            return False
        decoded = describe(tree,payload,seed)
        if decoded is None:
            return False
        tree["features"].append({"name":name.value,"type":"DelFace","kind":"delete_patch",
                                 "suppressed":False,"parents":[seed],"dimensions":[],**decoded})
        return True
    if operation["kind"].casefold() == "scale":
        starts = [at for at,cls in classes if cls == "moScale_c" and at+6+len(cls) == name.offset]
        seed = _upstream_owner(tree,raw,identifier)
        if len(starts) != 1 or seed is None:
            return False
        decoded = _uniform_scale(payload,starts[0],overrides,identifier)
        if decoded is None:
            return False
        tree["features"].append({"name":name.value,"type":"Scale","kind":"uniform_scale",
                                 "suppressed":False,"parents":[seed],"dimensions":[],**decoded})
        return True
    if not any(cls == "moMoveCopyBody_c" and at+6+len(cls) == name.offset for at,cls in classes):
        return False
    data = [at for at,cls in classes if at > name.offset and cls == "moMoveCopyBodyData_c"]
    if len(data) != 1:
        return False
    decoded = _translation(payload,data[0])
    if decoded is None:
        from .body_rotation import decode_rotation

        decoded = decode_rotation(payload, data[0])
        if decoded is None:
            from .vertex_rotation import decode_vertex_rotation

            vertex = decode_vertex_rotation(payload)
            if vertex is None:
                return False
            decoded = vertex.normalized()
    else:
        labels = {record.offset:record.value for record in names}
        for index,value in enumerate(decoded["translation_mm"],1):
            candidates = [scalar for scalar in scalars if scalar.name_offset > data[0]+531
                          and labels.get(scalar.name_offset) == f"D{index}"]
            if len(candidates) != 1 or candidates[0].value*1000. != value:
                return False
    seed = _upstream_owner(tree,raw,identifier)
    if seed is None:
        return False
    tree["features"].append({"name":name.value,"type":"MoveCopyBody","kind":"move_copy_body",
                             "suppressed":False,"parents":[seed],"dimensions":[],**decoded})
    return True
