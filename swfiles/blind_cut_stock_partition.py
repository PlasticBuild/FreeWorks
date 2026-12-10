"""Rebuild a suppressed circular cut's stock partition with a separate stock layout."""

from struct import iter_unpack, unpack_from

from .blind_cut_stock_rollback import BoundaryWireCoverage, parse_and_verify_stock_rollback, serialize_stock_rollback
from swfiles import native_body_position as native, native_cylinder_2024_records as cylinder
from swfiles.native_patterned_cut_radius_rollback import HEADER, frame, frames
from swfiles.sldtree.archive import read_classes
from swfiles.sw2fc import xt


def attribute_payloads(graph, owner):
    """Recover named typed attribute payloads owned by this one shape entity."""
    names = {}
    for node in graph.nodes.values():
        if node.kind != 81 or graph.value(node, "owner").target != owner:
            continue
        declaration = graph.nodes[graph.value(node, "definition").target]
        name = graph.value(graph.nodes[graph.value(declaration, "identifier").target], "string")
        if name in names:
            raise ValueError(f"Duplicate native attribute {name} on stock entity {owner}")
        names[name] = tuple(graph.nodes[field.target] for field in graph.value(node, "fields") if field.target)
    return names


def stock_faces(graph, pad_id):
    faces = {}
    for node in graph.nodes.values():
        if node.kind not in (50, 51):
            continue
        owner = graph.value(node, "owner").target
        attrs = attribute_payloads(graph, owner)
        if "FACE_ID_2001" not in attrs:
            continue
        path, revision = attrs["FACE_ID_2001"]
        operand = graph.value(path, "values")
        if len(operand) not in (5, 6) or operand[1] != pad_id:
            continue
        top = node.kind == 50 and operand[4] == 1
        role = "wall" if node.kind == 51 else ("upper cap" if top else "lower cap")
        required = [74, pad_id, operand[2], 0, 1] if node.kind == 51 else [40, pad_id, operand[2], 0, int(top), 0]
        if operand != required or role in faces or len(graph.value(revision, "values")) != 2:
            raise ValueError("Unmeasured stock face producer identity")
        faces[role] = attrs
    if faces.keys() != {"wall", "lower cap", "upper cap"}:
        raise ValueError("The source lost a stock face producer identity")
    return faces


def set_payload(graph, node, values):
    if node.length is not None:
        node.length = len(values)
    graph.set_value(node, "values", list(values))


def copy_payloads(target, target_attrs, source, source_attrs, name):
    for target_node, source_node in zip(target_attrs[name], source_attrs[name], strict=True):
        if target_node.kind != source_node.kind:
            raise ValueError(f"Inconsistent native payload type for {name}")
        set_payload(target, target_node, source.value(source_node, "values"))


def pad_rollback_key(journal, pad_name):
    if journal[:len(HEADER)] != HEADER or journal[144:147] != b"\x00\x62\xff":
        raise ValueError("Expected a native active rollback and its Pad name payload")
    first, second, sequence = unpack_from(">HHI", journal, 102)
    second_copy, third = unpack_from(">HH", journal, 113)
    sequence_copy, = unpack_from(">I", journal, 140)
    count, name_id = unpack_from(">IH", journal, 147)
    name_end = 153 + 2 * count
    if (not 0 < first < 65530 or second != first+1 or second_copy != second or third != second+1
            or not sequence or sequence != sequence_copy or name_id != third+1
            or not count or name_end+55 > len(journal)):
        raise ValueError("The rollback Pad name is outside its measured bounds")
    if journal[153:name_end].decode("utf-16-be") != pad_name:
        raise ValueError("The rollback Pad name does not identify the original feature")
    fields = journal[name_end:name_end+55]
    if (fields[:3] != b"\x00\x51\xff" or unpack_from(">IHI", fields, 3) != (1, third+2, 56)
            or fields[13:19] not in (bytes.fromhex("001a01000301"), bytes.fromhex("000401000301"))
            or unpack_from(">H", fields, 31)[0] != third+3 or fields[33:37] != b"\0\0\x52\xff"
            or unpack_from(">IH", fields, 37) != (1, third+3)
            or fields[47:49] != b"\0\x51" or unpack_from(">IH", fields, 49) != (1, third+4)):
        raise ValueError("The rollback Pad body identity is outside its measured layout")
    return unpack_from(">I", fields, 43)[0]


def sequence_key(active_archive, active_graph, journal, pad_name):
    config = active_archive.streams[native.CONFIG].expanded
    at, = [offset for offset, name in read_classes(config) if name == "moAtom_c"]
    match = unpack_from("<I", config, at+84)[0]
    pad_match = unpack_from("<I", config, at+172)[0]
    body, = (node for node in active_graph.nodes.values() if node.kind == 12)
    body_match = attribute_payloads(active_graph, body.identity.target).get("BODY_MATCH")
    if (not (match == pad_match == pad_rollback_key(journal, pad_name) > 0)
            or body_match and [active_graph.value(node, "values") for node in body_match] != [[match]]):
        raise ValueError("Saved Pad and Cut match keys disagree with native body provenance")
    return match


def stock_partition_from_frames(active, original, size, seed_pad, seed_main, seed_rollback):
    """Generate stock from a checked cylinder layout without opening another part."""
    if original.suppressed:
        raise ValueError("Expected an active cut")
    _, ps = native.codecs()
    active_data = frames(active.streams[native.PARTITION].expanded, variable=True)
    active_graph = ps["decode"](xt, active_data[0][2])
    seed_roles = ps["cylinder_roles"](ps["decode"](xt, seed_main))
    resized = ps["resize_cylinder"](xt, seed_main, *size, expected_before=(seed_roles.radius, seed_roles.depth))
    graph = ps["decode"](xt, resized)
    stored = parse_and_verify_stock_rollback(seed_rollback)
    pad_id = original.stock_owners[1].object_id
    old_attrs = stock_faces(active_graph, pad_id)
    new_attrs = stock_faces(graph, seed_pad)
    for role, attributes in new_attrs.items():
        for field in ("FACE_ID_2001", "SWEntUnchanged", "DOWNSTREAM_FACE_ID"):
            copy_payloads(graph, attributes, active_graph, old_attrs[role], field)
    source_body, = (item for item in active_graph.nodes.values() if item.kind == 12)
    target_body, = (item for item in graph.nodes.values() if item.kind == 12)
    source_attrs = attribute_payloads(active_graph, source_body.identity.target)
    target_attrs = attribute_payloads(graph, target_body.identity.target)
    for field in ("SDL/TYSA_DENSITY", "SDL/TYSA_COLOUR_2", "SDL/TYSA_TRANSLUCENCY_2"):
        copy_payloads(graph, target_attrs, active_graph, source_attrs, field)
    values = {
        "LAST_BODY_MODIFYING_FEATURE_ID": (pad_id,),
        "SWIMPLICITBODYNAME_ID_U": tuple(word for word, in iter_unpack(">H", original.labels[1].encode("utf-16-be"))),
        "BODY_MATCH": (sequence_key(active, active_graph, active_data[1][2], original.labels[1]),),
    }
    for name, payload in values.items():
        (attribute,) = target_attrs[name]
        set_payload(graph, attribute, payload)

    roles = ps["cylinder_roles"](graph)
    coverage = BoundaryWireCoverage(*(frozenset({item.identity.target+1}) for item in
                                      (roles.wall, roles.lower_circle, roles.upper_circle, roles.upper_plane)))
    sequence, = unpack_from(">I", active_data[1][2], len(HEADER)+13)
    journal = serialize_stock_rollback(node_roster={node.identity.target: node.kind for node in graph.nodes.values()},
                                       ordered_rows=stored.rows, boundary_coverage=coverage,
                                       sequence=sequence, node_budget=stored.node_budget,
                                       phase=stored.phase, trailer_seed=seed_rollback[-372:])
    cylinder._validate_rollback(journal, graph, roles)
    assert (roles.radius, roles.depth) == size
    return frame(graph.encode(xt)) + frame(journal)
