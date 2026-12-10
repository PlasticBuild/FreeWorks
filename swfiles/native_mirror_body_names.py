# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rename implicit bodies in the measured native 2024 Pad/Pocket/Mirror lineage."""
from struct import pack, unpack

from .native_body_position import codecs, require
from .native_corner_mirror_depth import _face_paths
from .native_corner_pocket_journal import Journal, _NEW
from .native_corner_replay_input import _keys, _name
from .native_cylinder_2022_parasolid import split_partition
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_WORD_SCHEMA = (("values", "w", "*", True),)
_DEFINITION = "SWIMPLICITBODYNAME_ID_U"
_STOCK = {(40, 34), (74, 34)}
_POCKET = _STOCK | {(81, 44), (83, 44)}
_MIRROR = _POCKET | {(59, 45)}


def _words(name):
    require(isinstance(name, str) and name and name.strip() == name and name.isprintable(),
            "Invalid native body name")
    raw = name.encode("utf-16-be")
    require(len(raw) <= 1024, "Native body name exceeds 512 UTF-16 units")
    return raw


def set_active_name(graph, index, *, expected, name):
    """Update one already owner-qualified primary type-98 node, including its native word count."""
    node = graph.nodes.get(index)
    require(node is not None and node.kind == 98 and graph.schemas[98].fields == _WORD_SCHEMA,
            "Unsupported active body-name field")
    current = graph.value(node, "values")
    old = _words(expected)
    require(node.length == len(current) and pack(f">{node.length}h", *current) == old,
            "Active body name differs from its expected source")
    encoded = _words(name)
    node.length = len(encoded) // 2
    graph.set_value(node, "values", list(unpack(f">{node.length}h", encoded)))


class _NameJournal(Journal):
    """Capture only the typed size and word spans; native pointer encodings and flags stay intact."""

    def __init__(self, raw, graph, count, *, max_bytes=32768):
        self.spans = {}
        super().__init__(raw, _NEW, graph, expected_marks=count, max_bytes=max_bytes)

    def image(self):
        start = self.reader.p
        first_definition = 98 not in self.schemas
        node = super().image()
        if node.type == 98:
            require(self.schemas[98] == _WORD_SCHEMA, "Unknown rollback body-name definition")
            cursor = xt._Reader(self.reader.b, True)
            cursor.p = start + 2  # node type
            if first_definition:
                xt._read_schema(cursor, 98, True)
            size_at = cursor.p
            cursor.p += 4
            require(cursor.ptr() == node.index, "Changed rollback body-name owner")
            words_at = cursor.p
            raw = _words(_name(node))
            data = self.reader.b
            require(data[size_at:size_at + 4] == pack(">I", len(raw) // 2) and
                    data[words_at:self.reader.p] == raw, "Unrecognized rollback body-name fields")
            self.spans[node] = size_at, words_at, self.reader.p
        return node


def _attribute(state, keys, node, body):
    owners = [item for item in state.values() if item.type == 81 and item["node_id"] == 224]
    require(len(owners) == 1, "Missing or duplicate implicit body-name attribute")
    owner = owners[0]
    require(keys[node.index] == (98, 224, 0) and owner["fields"] == [node.index, 0] and
            owner["owner"] == body.index and owner["next_of_type"] == owner["previous_of_type"] == 0,
            "Unexpected implicit body-name owner or field")
    definition = state[owner["definition"]]
    require(keys[definition.index] == (80, _DEFINITION) and definition["type_id"] == 9000 and
            definition["actions"] == [0, 0, 0, 0, 3, 5, 0, 0] and definition["field_names"] == 0 and
            definition["legal_owners"] == [0, 0, 1, 0, 1, 1, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0] and
            definition["fields"] == [10, 10], "Unrecognized implicit body-name attribute definition")
    seen = set()
    previous = 0
    index = body["attributes_groups"]
    while index:
        member = state[index]
        require(index not in seen and member.type == 81 and member["owner"] == body.index and
                member["previous"] == previous, "Invalid body attribute chain")
        seen.add(index)
        previous, index = index, member["next"]
    require(owner.index in seen, "Detached implicit body-name owner")


def _decode(primary, raw, expected):
    graph = codecs()[1]["decode"](xt, primary)
    require(graph.schema_name == _NEW and graph.schemas[98].fields == _WORD_SCHEMA and graph.encode(xt) == primary,
            "Unsupported native Mirror name encoding")
    mirror = len(expected) == 3
    stages = ((10, _POCKET), (6, _STOCK), (0, set()), (0, set()))
    if mirror:
        stages = ((10, _MIRROR), *stages)
    journal = _NameJournal(raw, graph, len(stages))
    mark = journal.current
    selected = []
    generations = []
    for state, (face_count, sources) in zip(journal.replay(), stages, strict=True):
        generations.append(journal.marks[mark].key)
        mark = journal.marks[mark].previous
        keys = _keys(state)
        bodies = [n for n in state.values() if n.type == 12]
        names = [n for n in state.values() if n.type == 98]
        faces = {n.index for n in state.values() if n.type == 14}
        require(len(faces) == face_count and len(names) == len(bodies) == int(bool(faces)),
                "Unexpected body, name or face count in native Mirror lineage")
        if bodies:
            node = names[0]
            _attribute(state, keys, node, bodies[0])
            paths = _face_paths(state)
            require(paths.keys() == faces and {tuple(p[:2]) for group in paths.values() for p in group} == sources,
                    "Native body does not belong to the expected feature")
            for group in paths.values():
                for path in group:
                    if path[:2] == [59, 45]:
                        require(len(path) >= 9 and path[3] == 0 and tuple(path[4:6]) in {(81, 44), (83, 44)},
                                "Mirrored face does not refer to the seed Pocket")
                        path = path[4:]
                    require(len(path) >= 5 and path[3] == 0 and tuple(path[:2]) in _POCKET,
                            "Unrecognized source of a named body face")
            require(_name(node) == expected[len(selected)], "Implicit body name differs from its expected source")
            selected.append(node)
        else:
            require(not any(n.type == 81 and n["node_id"] == 224 for n in state.values()),
                    "Detached body attribute before the stock was created")
    allowed = {(1, 7, 5, 4, 0)} if mirror else {(3, 1, 2, 0), (1, 5, 4, 0)}
    require(tuple(generations) in allowed, "Unqualified implicit body-name history generations")
    require(not mark and len(selected) == len(expected) and len(journal.spans) == len(expected) - 1 and
            set(journal.spans) == set(selected[1:]), "Unexpected native Mirror body-name images")
    return graph, journal, selected


def rename_partition(partition, *, expected, names):
    """Change the Pocket and Pad body names, preceded by the active Mirror name if present."""
    return _rename_owned(partition, expected, names, _decode, (2, 3))


def _rename_owned(partition, expected, names, decode_lineage, counts):
    for values in (expected, names):
        require(isinstance(values, (tuple, list)) and len(values) in counts, "Unexpected number of ordered body names")
        for value in values:
            _words(value)
    require(len(expected) == len(names), "Native body-name source and destination counts differ")
    primary, tail = split_partition(partition)
    delta, remainder = split_partition(tail)
    try:
        graph, journal, nodes = decode_lineage(primary, delta, expected)
    except (IndexError, KeyError, TypeError) as error:
        raise ValueError("Incomplete native Mirror body-name ownership") from error
    if list(expected) == list(names):
        return partition

    primary_frame = partition[:len(partition) - len(tail)]
    if names[0] != expected[0]:
        set_active_name(graph, nodes[0].index, expected=expected[0], name=names[0])
        primary = graph.encode(xt)
        primary_frame = frame(primary)

    changes = []
    for node, old, new in zip(nodes[1:], expected[1:], names[1:], strict=True):
        if new != old:
            size_at, words_at, end = journal.spans[node]
            encoded = _words(new)
            changes.extend(((size_at, size_at + 4, pack(">I", len(encoded) // 2)),
                            (words_at, end, encoded)))
    for start, end, replacement in sorted(changes, reverse=True):
        delta = delta[:start] + replacement + delta[end:]
    decode_lineage(primary, delta, names)
    return primary_frame + (frame(delta) + remainder if changes else tail)
