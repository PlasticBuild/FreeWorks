# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reframe the original bearing's three rollback marks around a new finite sector."""
from collections import Counter
from struct import pack

from .native_body_position import codecs, require
from .native_corner_pocket_journal import Journal
from .native_cylinder_2022_parasolid import split_partition
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_OLD = "SCH_3000310_30000_13006"
_NEW = "SCH_3501256_35102_13006"
# Native full-turn saves: highest/current IDs, attribute definitions surviving
# before the feature, first two mark keys, and original created-node count.
_FULL = {
    (_OLD, 4, 4): (9, (20, 126), 227),
    (_NEW, 5, 4): (14, (1, 4), 258),
    (_NEW, 14, 14): (15, (1, 4), 261),
}
_MATERIAL = {12, 13, 14, 15, 16, 17, 18, 19, 29, 30, 31, 50, 51}
_FULL_TOPOLOGY = {12:1, 13:2, 14:12, 15:24, 16:12, 17:24, 19:2, 31:12, 50:6, 51:6}
_SECTOR_TOPOLOGY = {12:1, 13:2, 14:14, 15:14, 16:36, 17:72, 18:24, 19:2,
                    29:24, 30:24, 31:12, 50:8, 51:6}


def _ptr(index):
    require(0 <= index < 32767, "The bearing delta contains an extended node index")
    return pack(">H", index + 1)


def _mark_pointers(mark, shift):
    return b"".join(_ptr(idx + shift if idx else 0)
                    for idx in (mark.index, mark.previous, mark.following, 0, 0))


class _BearingJournal(Journal):
    def __init__(self, raw, graph):
        self.mark_starts = {}
        self.map_spans = []
        super().__init__(raw, graph.schema_name, graph, expected_marks=3)

    def valid_highest(self, highest, mark):
        world = self.primary.nodes.get(1)
        require(world is not None and world.kind == 101, "Missing bearing partition world")
        self.highest = highest
        return (highest == self.primary.value(world, "highest_id") and
                mark.identifier == self.primary.value(world, "current_id") and
                (highest == mark.identifier or
                 (self.primary.schema_name, highest, mark.identifier) == (_NEW, 5, 4)))

    def mark(self):
        start = self.reader.p
        result = super().mark()
        require(self.reader.p == start + 31 and self.reader.b[start:start+10] == _mark_pointers(result, 0),
                "Unqualified bearing mark descriptors")
        self.mark_starts[result.index] = start
        return result

    def index_map(self):
        start = self.reader.p
        removed = super().index_map()
        end = self.reader.p - 6
        require(self.reader.b[start:end] == _map_bytes(removed), "Unqualified bearing rollback map")
        self.map_spans.append((start, end))
        return removed


def _map_bytes(removed):
    return b"".join(_ptr(idx) + pack(">H", kind) for idx, kind in removed.items())


def _graph(raw):
    graph = codecs()[1]["decode"](xt, raw)
    require(graph.schema_name in (_OLD, _NEW) and graph.encode(xt) == raw,
            "Unrecognized bearing partition encoding")
    return graph


def _ordered(journal):
    current = journal.marks[journal.current]
    middle = journal.marks[current.previous]
    return current, middle, journal.marks[middle.previous]


def _prior_states(journal):
    states = list(journal.replay())
    marks = _ordered(journal)
    require(len(states) == 3 and journal.map_ends == [1, 1] and
            [m.index for m in marks] == list(range(journal.current,journal.current+3)) and
            (marks[1].identifier, marks[2].identifier, marks[2].key) == (2, 1, 0) and
            all(m.counts == (0,0,0) for m in marks[1:]) and marks[0].counts[1:] == (0,0),
            "Unexpected bearing rollback lineage")
    world = journal.primary.nodes[1]
    for i, mark in enumerate(marks):
        diff = journal.changes[mark.index]
        require(not diff.restored and (i == 0 or not diff.removed) and
                set(diff.older) == ({1} if i < 2 else set()), "Unexpected material in a bearing rollback mark")
        if i == 2:
            break
        image = diff.older[1]
        require(image.type == 101, "The bearing pre-feature image lost its world")
        fields = journal.primary.schemas[world.kind].fields
        for (name, fmt, count, transmitted), (encoded_name, encoded) in zip(
                fields, journal.image_bytes[image], strict=True):
            require(name == encoded_name and count == 1 and transmitted,
                    "Unknown bearing pre-feature field")
            if fmt == "p":
                require(encoded == _ptr(0) + b"\1", "Unresolved reference in old bearing world")
            else:
                require(image[name] == int(i == 0 and name == "alive"), "Nonempty pre-feature world state")
        require(set(n.type for n in states[i+1].values()) == {79,80,101},
                "A body or foreign record predates the bearing Revolution")
    return states


def _values(state):
    return {i:(node.type,node.f) for i,node in state.items()}


def _topology(graph):
    return Counter(node.kind for node in graph.nodes.values() if node.kind in _MATERIAL)


def _restored_definitions(state):
    # The restored native part keeps precisely these attribute definitions
    # (type 80) and a dedicated name string (type 79) for every definition.
    catalog = {
        "BODY_IN_LIGHTWEIGHT_PERM":9000, "SDL/TYSA_TRANSLUCENCY_2":8041,
        "SDL/TYSA_COLOUR_2":8040, "EDGE_AUTOMATION_2_2001":9000,
        "SDL/TYSA_DENSITY":8004, "BODY_AUTOMATION_2_2001":9000,
        "BODY_RECIPE_2001":9000, "BODY_MATCH":9000, "SWEntUnchanged":9000,
        "SWIMPLICITBODYNAME_ID_U":9000, "LAST_BODY_MODIFYING_FEATURE_ID":9000,
        "ATOM_ID_2001":9000, "ENT_TIME_STAMP_2001":9000, "FACE_ID_2001":9000,
        "DOWNSTREAM_FACE_ID":9000,
    }
    definitions = [n for n in state.values() if n.type == 80]
    names = {i:n["string"] for i,n in state.items() if n.type == 79}
    require(len(state) == 31 and len(definitions) == len(names) == len(catalog)
            and set(names) == {n["identifier"] for n in definitions}
            and {names[n["identifier"]]:n["type_id"] for n in definitions} == catalog,
            "Unexpected restored bearing rollback definitions")


def _full_source(old_payload, *, expected_current=None):
    old_primary, framed_delta = split_partition(old_payload)
    raw, extra = split_partition(framed_delta)
    require(not extra, "Unexpected third partition frame")
    old = _graph(old_primary)
    require(_topology(old) == _FULL_TOPOLOGY, "Expected twelve full bearing walls and circular rims")
    journal = _BearingJournal(raw, old)
    before = _prior_states(journal)
    current, middle, _ = _ordered(journal)
    expected = _FULL.get((old.schema_name, journal.highest, current.identifier))
    if expected_current is not None:
        # The caller obtains this value independently from the feature history
        # and its two selected graphics, before examining the physical model.
        require(type(expected_current) is int and 14 <= expected_current < (1 << 31)-3
                and (expected_current-14) % 3 == 0 and old.schema_name == _NEW
                and current.identifier == journal.highest == expected_current,
                "The restored bearing selection and physical history disagree")
        for state in before[1:]:
            _restored_definitions(state)
        require(len(old.nodes) == 250 and current.index == 252,
                "Unexpected allocation in the restored full bearing")
        expected = _FULL[(_NEW,14,14)]
    definitions = sum(node.type == 80 for node in before[1].values())
    require(expected == (definitions, (current.key,middle.key), current.counts[0]) and
            current.index == max(old.nodes) + 2, "Unmeasured full-bearing rollback mark")
    return raw, old, journal, before


def verify_full_rollback(payload, *, expected_current=None):
    _full_source(payload, expected_current=expected_current)


def rewrite_rollback(old_payload, new_primary, *, expected_current=None):
    """Return both framed streams; new_primary is the expanded, source-indexed sector."""
    raw, old, journal, before = _full_source(old_payload, expected_current=expected_current)
    current = journal.marks[journal.current]
    new = _graph(new_primary)
    require(old.schema_name == new.schema_name and old.max_types == new.max_types and
            _topology(new) == _SECTOR_TOPOLOGY, "Expected the source-derived finite bearing sector")
    require(new.nodes[1] == old.nodes[1] and
            all(new.nodes.get(i) == old.nodes[i] for i in before[1]) and
            all(i in before[1] for i,n in new.nodes.items() if n.kind in (79,80,101)),
            "The new sector changed a pre-feature definition or the model's mark IDs")
    # All of the original walls and circular rims survive the trim with their
    # original document-local node IDs. Only ten redundant closed loops go away.
    lost = set(old.nodes) - set(new.nodes)
    require(len(lost) == 10 and all(old.nodes[i].kind == 15 for i in lost),
            "The sector lost original bearing topology")
    for i, n in old.nodes.items():
        if n.kind in (14,16):
            survivor = new.nodes[i]
            require(survivor.kind == n.kind and new.value(survivor,"node_id") == old.value(n,"node_id"),
                    "The sector reassigned an original bearing face or rim")

    removed = journal.changes[current.index].removed
    require(set(removed) == set(old.nodes) - set(before[1]), "The source removal set contains other history")
    desired = {i:kind for i,kind in removed.items() if i not in lost}
    require(all(new.nodes[i].kind == kind for i,kind in desired.items()), "A surviving node changed class")
    desired.update((i,n.kind) for i,n in new.nodes.items() if i not in old.nodes)
    require(len(desired) + len(before[1]) == len(new.nodes), "Incomplete new bearing ownership map")
    # The native creation tally includes nodes allocated while modelling that
    # were never transmitted. Retain that source contribution, then account for
    # the precise net allocation of transmitted records made by this writer.
    tally = current.counts[0] + len(desired) - len(removed)
    shift = max(new.nodes) + 2 - current.index
    start = journal.mark_starts[current.index]
    partition_links = start-11
    require(raw[partition_links:partition_links+4] == _ptr(current.index-1) + _ptr(current.index),
            "Unexpected bearing partition descriptor")
    changes = [(partition_links, partition_links+4, _ptr(current.index-1+shift)+_ptr(current.index+shift)),
               (start+10, start+14, pack(">I", tally)), (*journal.map_spans[0], _map_bytes(desired))]
    for mark in _ordered(journal):
        pos = journal.mark_starts[mark.index]
        changes.append((pos,pos+10,_mark_pointers(mark, shift)))
    output = bytearray(raw)
    for start,end,replacement in sorted(changes, reverse=True):
        output[start:end] = replacement
    check = _BearingJournal(bytes(output), new)
    after = _prior_states(check)
    require(all(_values(before[i]) == _values(after[i]) for i in (1,2)) and
            _ordered(check)[0].counts == (tally,0,0), "Rewritten bearing rollback changed a previous state")
    return frame(new_primary) + frame(bytes(output))
