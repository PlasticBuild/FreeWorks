"""Generate the drawing cylinder with its persistent SOLIDWORKS face and body IDs."""

from math import isclose, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack
from zlib import compress


HERE = Path(__file__).resolve().parent
WORK = HERE.parents[2]
CYLINDER = run_path(str(WORK / "generate-parasolid-13006-cylinder.py"))
GRAPH = CYLINDER["GRAPH"]
REFERENCE = GRAPH["Reference"]
FEATURE_ID = 33
FEATURE_STAMP = 0x6B0A8791
BODY_ATOM = 101
BODY_MATCH = 757


def schemas(xt):
    field = CYLINDER["field_descriptor"]
    legal_owners = b"legal_owners"
    owners_field = bytes([len(legal_owners)]) + legal_owners + pack(">HHB", 0, 17, 1) + b"l"
    descriptors = {
        70: (b"\x0bCI" + field("list_type", "u") + b"I" + field("notransmit", "l")
             + b"CCCDCCDI" + field("finger_index", "d") + b"I"
             + field("finger_block", 0x03F4) + b"CZ"),
        74: b"\x04CI" + field("index_map_offset", "d") + b"CCZ",
        80: b"\x07CCCCCDI" + owners_field + b"CZ",
    }
    result = {}
    for kind in (70, 74, 79, 80, 81, 82, 83, 98):
        descriptor = descriptors.get(kind, b"\xff")
        reader = xt._Reader(descriptor, True)
        fields = xt._read_schema(reader, kind, True)
        if reader.p != len(descriptor):
            raise ValueError(f"Invalid cylinder attribute schema {kind}")
        result[kind] = GRAPH["Schema"](tuple(fields), descriptor)
    return result


def attribute_nodes(xt):
    schema = schemas(xt)
    nodes = {}

    def emit(key, kind, *fields):
        def convert(cell, value):
            if cell != "p":
                return value
            return [REFERENCE(item) for item in value] if isinstance(value, list) else REFERENCE(value)

        specs = schema[kind].fields
        length = next((len(value) for (_, _, count, _), value in zip(specs, fields, strict=True)
                       if count == "*"), None)
        operands = [convert(cell, value) for (_, cell, _, _), value in zip(specs, fields, strict=True)]
        nodes[key] = GRAPH["Node"](kind, REFERENCE(key), length, operands)

    # The definition key and the separate string key are CArchive transmit graph
    # references. The names and all descriptors are emitted from fields.
    definitions = (
        (25, 27, "BODY_IN_LIGHTWEIGHT_PERM", 9000, (2,), [9, 1]),
        (26, 29, "SDL/TYSA_TRANSLUCENCY_2", 8041, (0, 1, 2), [2]),
        (28, 31, "SDL/TYSA_COLOUR_2", 8040, (0, 1, 2), [2]),
        (30, 33, "BODY_RECIPE_2001", 9000, (2,), [9, 1]),
        (32, 35, "BODY_MATCH", 9000, (2,), [1]),
        (34, 37, "SWEntUnchanged", 9000, (4, 6), [1]),
        (36, 39, "SWIMPLICITBODYNAME_ID_U", 9000, (2, 4, 5, 6, 9), [10, 10]),
        (38, 41, "LAST_BODY_MODIFYING_FEATURE_ID", 9000, (2,), [9, 1]),
        (40, 43, "ATOM_ID_2001", 9000, (2,), [9, 1]),
        (42, 45, "ENT_TIME_STAMP_2001", 9000, (2,), [9, 1]),
        (44, 47, "FACE_ID_2001", 9000, (4,), [9, 9, 1, 1]),
        (46, 48, "DOWNSTREAM_FACE_ID", 9000, (4,), [1, 1, 1]),
    )
    for index, (key, name_key, name, type_id, allowed, value_types) in enumerate(definitions):
        next_def = definitions[index + 1][0] if index + 1 < len(definitions) else 0
        # These dispatch flags are format constants for the measured definitions.
        actions = ([1] * 8 if key in {32, 34}
                   else [0, 0, 0, 0, 3, 6 if key == 44 else 5, 0, 0])
        emit(key, 80, next_def, name_key, type_id, actions, 0,
             [int(item in allowed) for item in range(16)], value_types)
        emit(name_key, 79, name)

    body, wall, top, bottom = (int(item) for item in
                               (CYLINDER["Role"].BODY, CYLINDER["Role"].WALL_FACE,
                                CYLINDER["Role"].TOP_FACE, CYLINDER["Role"].BOTTOM_FACE))
    # Each attribute instance links its owning topology, neighboring instances
    # on the owner, neighbors of the same kind, and its typed data arrays.
    attributes = (
        (49, 60, 25, body, 80, 0, 0, 0, [0, 88]),
        (51, 55, 34, bottom, 59, 0, 54, 0, [71]),
        (52, 53, 34, wall, 53, 0, 0, 54, [55]),
        (53, 42, 44, wall, 66, 52, 0, 56, [0, 0, 69, 70]),
        (54, 54, 34, top, 56, 0, 52, 51, [57]),
        (56, 44, 44, top, 58, 54, 53, 59, [0, 0, 60, 61]),
        (58, 43, 46, top, 0, 56, 66, 62, [67, 0, 0]),
        (59, 46, 44, bottom, 62, 51, 56, 0, [0, 0, 63, 64]),
        (62, 45, 46, bottom, 0, 59, 58, 0, [65, 0, 0]),
        (66, 41, 46, wall, 0, 53, 0, 58, [68, 0, 0]),
        (73, 47, 42, body, 0, 74, 0, 0, [0, 87]),
        (74, 50, 40, body, 73, 75, 0, 0, [0, 86]),
        (75, 51, 38, body, 74, 76, 0, 0, [0, 85]),
        (76, 52, 36, body, 75, 77, 0, 0, [84, 0]),
        (77, 56, 32, body, 76, 78, 0, 0, [83]),
        (78, 57, 30, body, 77, 79, 0, 0, [0, 0]),
        (79, 58, 28, body, 78, 80, 0, 0, [82]),
        (80, 59, 26, body, 79, 49, 0, 0, [81]),
    )
    for key, *fields in attributes:
        emit(key, 81, *fields)

    body_directory = [62, 59, 73, 74, 75, 76, 51, 77, 78, 79, 80, 49]
    capacity = 20
    emit(50, 70, 0, 4, 1, body, 0, 0, len(body_directory), capacity, 1, 72, 72)
    emit(72, 74, len(body_directory), 0, 0,
         body_directory + [0] * (capacity - len(body_directory)))

    downstream = [0, 80840597, 31293197, 0, 0, 0]
    integer_data = {
        55: [51708036], 57: [49741956], 71: [51445892],
        60: [40, FEATURE_ID, FEATURE_STAMP, 0, 1, 0], 61: [13, 0],
        63: [40, FEATURE_ID, FEATURE_STAMP, 0, 0, 0], 64: [14, 0],
        69: [74, FEATURE_ID, FEATURE_STAMP, 0, 1], 70: [15, 0],
        65: downstream, 67: downstream, 68: downstream,
        83: [BODY_MATCH], 85: [FEATURE_ID], 86: [BODY_ATOM], 87: [107], 88: [1],
    }
    for key, values in integer_data.items():
        emit(key, 82, values)
    emit(81, 83, [0.0])
    emit(82, 83, [202 / 255, 209 / 255, 238 / 255])
    emit(84, 98, [ord(character) for character in "Boss-Extrude1"])
    if set(nodes) != set(range(25, 89)):
        raise ValueError("Incomplete persistent cylinder attribute graph")
    return schema, dict(sorted(nodes.items()))


def geometry(xt, radius_mm, depth_mm):
    if not (isfinite(radius_mm) and radius_mm > 0 and 12 <= depth_mm <= 18):
        raise ValueError("The persistent drawing edge requires a positive radius and a 12–18 mm Pad")
    if isclose(radius_mm, 10.0, rel_tol=0, abs_tol=1e-10):
        radius_mm = 10.0
    return reference_geometry(xt, radius_mm, depth_mm)


def reference_geometry(xt, radius_mm, depth_mm):
    """Generate an attributed simple Pad from its model dimensions."""
    graph = GRAPH["decode"](xt, CYLINDER["generate"](xt, radius_mm, depth_mm))
    roles = CYLINDER["Role"]
    for owner, field, target in (
        (roles.WORLD, "attrib_def", 25),
        (roles.BODY, "attributes_groups", 49),
        (roles.BODY, "attribute_chains", 50),
        (roles.WALL_FACE, "attributes_groups", 52),
        (roles.TOP_FACE, "attributes_groups", 54),
        (roles.BOTTOM_FACE, "attributes_groups", 51),
    ):
        graph.set_value(graph.nodes[owner], field, REFERENCE(target))
    graph.set_value(graph.nodes[roles.BODY], "highest_node_id", 60)
    schema, nodes = attribute_nodes(xt)
    graph.schemas.update(schema)
    graph.nodes.update(nodes)
    payload = graph.encode(xt)
    rebuilt = GRAPH["decode"](xt, payload)
    radius, depth = GRAPH["cylinder_limits"](rebuilt)[:2]
    if (rebuilt.nodes != graph.nodes or not isclose(radius, radius_mm/1000, abs_tol=1e-14, rel_tol=0)
            or not isclose(depth, depth_mm/1000, abs_tol=1e-14, rel_tol=0)
            or list(xt.parse(payload, binary=True).nodes) != list(graph.nodes)):
        raise ValueError("The persistent cylinder attribute graph failed readback")
    return payload


def frame(radius_mm, depth_mm, schema):
    return _frame(geometry(GRAPH["load_xt"](schema), radius_mm, depth_mm))


def reference_frame(radius_mm, depth_mm, schema):
    return _frame(reference_geometry(GRAPH["load_xt"](schema), radius_mm, depth_mm))


def _frame(payload):
    packed = compress(payload)
    return (pack("<I", len(packed) + 32) + GRAPH["ZLB_GUID"]
            + pack("<II", len(payload), len(packed)) + packed + bytes(8))
