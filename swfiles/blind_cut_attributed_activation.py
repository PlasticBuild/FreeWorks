# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore a dense one- or two-circle blind cut using only its suppressed source."""

from dataclasses import replace
from struct import unpack_from

from . import native_cylinder_2024_records as cylinder
from . import native_double_bore_records as cut
from .blind_cut_active_body_producer import bind_active_body_producer
from .blind_cut_native_activation import rewrite_edited_suppressed_part
from .blind_cut_stock_rollback import parse_and_verify_stock_rollback
from .native_body_position import HISTORY, PARTITION, codecs, near, require
from .native_circular_cut_add import _append_face_identity
from .native_linear_grid_attribution import face_identity
from .native_patterned_cut_radius_rollback import frame, frames
from .native_patterned_cut_topology import append_bores, cap_faces
from .sldtree.archive import read_classes, read_names
from .sldtree.operations import _name_trailer
from .sw2fc import xt


def _cut_stamp(history, model):
    entries = [row for row in read_names(history) if row.object_id == model.cut_id and row.value == model.labels[-1]]
    require(len(entries) == 1, "Expected a single native Cut name record")
    offset = _name_trailer(history, entries[0])
    require(type(offset) is int and 0 <= offset <= len(history) - 716, "Unknown cut identity record")
    raw = history[offset:]
    classes = dict(read_classes(raw))
    for start, end, name in ((495, 531, "moEndFace3IntSurfIdRep_c"), (551, 590, "moFromSktEnt3IntSurfIdRep_c")):
        text = name.encode("ascii")
        anchor = b"\xff\xff\x01\x00" + bytes([len(text), 0]) + text + bytes.fromhex("0000df80e200")
        require(classes.get(start) == name and raw[start:end] == anchor, "Unknown cut surface identity framing")
    producers = {unpack_from("<II", raw, at) for at in (531, 590, 680, 708)}
    require(len(producers) == 1, "Inconsistent cut surface identity")
    owner, stamp = producers.pop()
    require(owner == model.cut_id and 0 < stamp < 2**31, "Invalid cut producer or timestamp")
    return stamp


def activate_unchanged_cut(archive, model):
    require(model.suppressed is True and model.blind_depth is not None and len(model.bores) in (1, 2)
            and model.driver_count == len(model.bores)
            and tuple((b.name, b.segment) for b in model.bores) ==
                tuple((f"D{i+1}", i) for i in range(len(model.bores))),
            "Reactivation requires the measured dense circular blind cut")
    raw_frames = frames(archive.streams[PARTITION].expanded, variable=True)
    require(len(raw_frames) == 2, "Expected stock primary and stock rollback frames")
    main, journal = (row[2] for row in raw_frames)
    graph_api = codecs()[1]
    graph = graph_api["decode"](xt, main)
    roles = graph_api["cylinder_roles"](graph)
    require(near(roles.radius, model.stock.radius) and near(roles.depth, model.stock.depth),
            "Stock partition dimensions disagree with the editable features")
    parse_and_verify_stock_rollback(journal)
    cylinder._validate_rollback(journal, graph, roles)
    stamp = _cut_stamp(archive.streams[HISTORY].expanded, model)
    low, high = cap_faces(graph, model.stock.depth)
    face_ids = [graph.value(roles.wall, "owner").target, low.identity.target, high.identity.target]
    attrs = [face_identity(graph, face) for face in face_ids]
    require(all(a is not None for a in attrs) and len(set(attrs)) == 3, "Expected distinct stock face identities")
    definitions = {graph.value(graph.nodes[a], "definition").target for a in attrs}
    require(len(definitions) == 1, "Stock face identity definitions disagree")
    definition, = definitions
    cut._validate_geometry(tuple(b.center for b in model.bores), tuple(b.radius for b in model.bores),
                           model.stock.radius, model.stock.depth, cut_depth=model.blind_depth.value)
    for bore in model.bores:
        append_bores(graph, [bore.center], model.stock.depth, bore.radius, blind_depth=model.blind_depth.value)
    groups, _, floors = cut._ring_nodes(graph_api, graph, replace(model, suppressed=False))
    bindings = sorted(zip(model.bores, groups[1:], floors, strict=True), key=lambda row: row[0].point)
    require(len({b.point for b, _, _ in bindings}) == len(bindings), "Ambiguous sketch point order")
    for index, (_, walls, floor) in enumerate(bindings):
        wall = walls[0]
        require(all(face_identity(graph, graph.value(surface, "owner").target) is None for surface in (wall, floor)),
                "A newly constructed cut face already has a producer")
        contour = index + 1
        _append_face_identity(graph, ([83, model.cut_id, stamp, 0, contour, -1, 0], definition), wall, contour)
        _append_face_identity(graph, ([81, model.cut_id, stamp, 0, 1, index, 0], definition),
                              floor, contour, floor_selector=index)
    active_main = bind_active_body_producer(graph.encode(xt), model)
    return rewrite_edited_suppressed_part(archive, model,
                                          candidate_active_partition=frame(active_main) + frame(journal))

