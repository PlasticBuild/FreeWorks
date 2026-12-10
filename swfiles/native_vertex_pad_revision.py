# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate the active graph and five-mark history of the measured native 2024 vertex Pad resaves."""
from hashlib import sha256
from math import nextafter
from struct import pack

from .native_body_position import require
from .native_corner_pocket_journal import Journal
from .sw2fc import xt


_VERIFIED = {
    True: ("644a53dc21b8afe3906d0e58357e15715499c11a090938a143055854ed9eb60d",
           "fdd49f242efb55310d6830a8993e0d4922cfabfeaa58048c5fe35cfb9c03e407"),
    False: ("0af2749f19690a061962994c6b96e856d8b28aff018054bc41396b3e54f3a389",
            "72fb144a048d46bd782c694cd2c3c0454285726f0bba8da161983eeeabe6a5cb"),
}


def verify(graph, delta, low):
    try:
        require(signature(graph, delta) == _VERIFIED[low], "Unrecognized 2024 vertex Pad history")
    except (KeyError, IndexError, TypeError) as error:
        raise ValueError("Missing 2024 vertex Pad record") from error


def relative_fields(states):
    """Express transient IDs relative to their owning body's generation in this file."""
    active = states[0]

    def values(index):
        require(active[index].type == 82, "Unexpected source attribute node")
        return active[index]["values"]

    # Field nodes in the measured schema. The verified producer graph binds these
    # anchors to the stepped body, its first face and the three successive Pads.
    body, = values(392)
    first_sequence, zero = values(325)
    first_word, = values(320)
    first_timestamp, = values(389)
    stamps = [values(i) for i in (328, 337, 156)]
    require(zero == 0 and len(set(map(tuple, stamps))) == 3, "Ambiguous upstream face timestamps")
    for stamp in stamps:
        require(len(stamp) == 6 and stamp[0] == 0 and stamp[3:] == [0, 0, 0], "Invalid source face timestamp")
    normalized = {}
    for state in states:
        for attr in state.values():
            if attr.type != 81:
                continue
            name = state[state[attr["definition"]]["identifier"]]["string"]
            for slot, index in enumerate(attr["fields"]):
                if not index or state[index].type != 82:
                    continue
                original = state[index]["values"]
                if (name, slot) == ("BODY_MATCH", 0):
                    datum, = original
                    row = [datum - body]
                elif (name, slot) == ("SWEntUnchanged", 0):
                    word, = original
                    hi = ((word >> 16) - body) & 65535
                    lo = (word - first_word) & 65535
                    row = [(hi << 16) | lo]
                elif (name, slot) == ("FACE_ID_2001", 3):
                    sequence, flag = original
                    row = [sequence - first_sequence, flag]
                elif (name, slot) == ("ENT_TIME_STAMP_2001", 1):
                    datum, = original
                    row = [datum - first_timestamp]
                elif (name, slot) == ("DOWNSTREAM_FACE_ID", 0):
                    row = [0, stamps.index(original), 0, 0, 0, 0]
                else:
                    continue
                key = (index, tuple(original))
                require(key not in normalized or normalized[key] == row, "Contradictory vertex attribute ownership")
                normalized[key] = row
    return normalized


def signature(graph, delta):
    """Fingerprint all coordinates, topology, pointer flags and constant fields after source binding."""
    journal = Journal(delta, graph.schema_name, graph, expected_marks=5)
    states = list(journal.replay())
    fields = relative_fields(states)
    current = journal.marks[journal.current].identifier
    # Each native rebuild advances these three marks together. They are also recorded on the active body list.
    chain = []
    index = journal.current
    while index:
        mark = journal.marks[index]
        chain.append(mark)
        index = mark.previous
    require([m.identifier for m in chain] == [current, current - 2, current - 5, 3, 1]
            and current > 8 and [m.key for m in chain[:3]] == [1, 7, 5]
            and chain[3].key in (4, 6) and chain[4].key == 0, "Unexpected up-to-vertex mark history")
    container, = [node for node in graph.nodes.values() if node.kind == 101]
    for name in ("highest_id", "current_id"):
        require(graph.value(container, name) == current, "Assembly and rollback generations disagree")
        graph.set_value(container, name, 0)
    # The native rebuild can round an axial unit vector one ULP toward zero.
    axial = {nextafter(1., 0.): 1., nextafter(-1., 0.): -1.}

    def direction(components):
        return [axial.get(value, value) for value in components]

    for idx, node in graph.nodes.items():
        if node.kind == 82:
            row = fields.get((idx, tuple(graph.value(node, "values"))))
            if row is not None:
                graph.set_value(node, "values", row)
        elif node.kind in (30, 50):
            name = "direction" if node.kind == 30 else "normal"
            graph.set_value(node, name, direction(graph.value(node, name)))
    primary = sha256(graph.encode(xt)).hexdigest()
    digest = sha256()

    def item(data):
        digest.update(pack(">I", len(data)))
        digest.update(data)

    for mark in chain:
        item(pack(">6I", mark.index, mark.previous, mark.following, *mark.counts))
        change = journal.changes[mark.index]
        for idx, kind in sorted(change.removed.items()):
            item(pack(">II", idx, kind))
        for group in (change.restored, change.older):
            item(pack(">I", len(group)))
            for idx, node in sorted(group.items()):
                item(pack(">II", idx, node.type))
                for name, raw in journal.image_bytes[node]:
                    if node.type == 82 and name == "values":
                        row = fields.get((idx, tuple(node[name])))
                        if row is not None:
                            raw = b"".join(pack(">I", v & 0xffffffff) for v in row)
                    elif (node.type, name) in ((30, "direction"), (50, "normal")):
                        raw = pack(">3d", *direction(node[name]))
                    item(raw)
    item(pack(">4I", *journal.map_ends))
    return primary, digest.hexdigest()
