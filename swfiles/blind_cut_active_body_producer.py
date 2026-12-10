# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reassign the sole stock body's producer for a measured final circular blind cut."""

from dataclasses import replace

from . import native_double_bore_records as cut
from .native_body_position import codecs, require
from .native_full_revolve_topology import reference, value, walk
from .sw2fc import xt


BODY_FIELDS = {
    "LAST_BODY_MODIFYING_FEATURE_ID": (1, 82),
    "SWIMPLICITBODYNAME_ID_U": (0, 98),
    "ATOM_ID_2001": (1, 82),
}


def _body_payloads(graph):
    body, = (index for index, node in graph.nodes.items() if node.kind == 12)
    payloads = {}
    previous = 0
    for attr in walk(graph, reference(graph, body, "attributes_groups"), "next"):
        require(graph.nodes[attr].kind == 81 and reference(graph, attr, "owner") == body
                and reference(graph, attr, "previous") == previous, "Broken native body attribute chain.")
        previous = attr
        definition = reference(graph, attr, "definition")
        name = value(graph, reference(graph, definition, "identifier"), "string")
        if name not in BODY_FIELDS:
            continue
        slot, kind = BODY_FIELDS[name]
        pointers = value(graph, attr, "fields")
        require(name not in payloads and len(pointers) == 2 and not pointers[1 - slot].target,
                "Unexpected or duplicate body producer attribute.")
        payload = graph.nodes.get(pointers[slot].target)
        require(payload is not None and payload.kind == kind, "Wrong native body attribute payload.")
        payloads[name] = payload
    require(payloads.keys() == BODY_FIELDS.keys(), "Incomplete native body attribution.")
    # A shared array would change another attribute as well.
    targets = {p.identity.target for p in payloads.values()}
    refs = [r.target for n in graph.nodes.values() if n.kind == 81 for r in graph.value(n, "fields")
            if r.target in targets]
    require(len(targets) == len(BODY_FIELDS) == len(refs), "Shared native body attribute payload.")
    return payloads


def bind_active_body_producer(main, source):
    """Accept an already-drilled main frame whose body still has its stock attribution."""
    require(source.suppressed is True and source.blind_depth and len(source.bores) in (1, 2),
            "Expected the measured suppressed final blind cut.")
    pad_owner = source.stock_owners[1]
    pad_name, cut_name = source.labels[1], source.labels[3]
    require(pad_owner.value == pad_name and type(pad_owner.object_id) is int
            and 0 < pad_owner.object_id < 2**31 and type(source.cut_id) is int
            and 0 < source.cut_id < 2**31 and source.cut_id != pad_owner.object_id,
            "The part history does not identify distinct stock and cut producers.")
    require(all(s and s.isascii() and s.isprintable() for s in (pad_name, cut_name)),
            "Body producer name is outside the measured printable ASCII layout.")
    ps = codecs()[1]
    graph = ps["decode"](xt, main)
    cut._ring_nodes(ps, graph, replace(source, suppressed=False))
    fields = _body_payloads(graph)
    source_values = {
        "LAST_BODY_MODIFYING_FEATURE_ID": [pad_owner.object_id],
        "SWIMPLICITBODYNAME_ID_U": list(map(ord, pad_name)),
        "ATOM_ID_2001": [101],
    }
    target_values = {
        "LAST_BODY_MODIFYING_FEATURE_ID": [source.cut_id],
        "SWIMPLICITBODYNAME_ID_U": list(map(ord, cut_name)),
        "ATOM_ID_2001": [102],
    }
    for name, expected in source_values.items():
        node = fields[name]
        require(node.length == len(expected) and graph.value(node, "values") == expected,
                "Native body attribution disagrees with the saved stock producer.")
    for name, expected in target_values.items():
        node = fields[name]
        node.length = len(expected)
        graph.set_value(node, "values", expected)
    return graph.encode(xt)

