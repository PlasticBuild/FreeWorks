# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep typed body names and circular Pattern/Mirror face generations consistent through rollback."""
from struct import pack

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_corner_replay_input import _name
from .native_mirror_body_names import _words, set_active_name
from .native_obround_pocket_geometry import _CurvedPocketJournal
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


GENERATIONS = {"A": (1796289530, 1796289532), "B": (1796289543, 1796289546)}
PREFIX_NAMES = {35: "ObroundHolePad", 44: "BlindPocket"}


def _body_words(mark, faces):
    """Locate the one implicit body-name attribute on the actual solid at this mark."""
    bodies = [n for n in mark.values() if n.type == 12]
    words = [n for n in mark.values() if n.type == 98]
    require(sum(n.type == 14 for n in mark.values()) == faces
            and len(bodies) == len(words) == int(bool(faces)), "Unexpected obround solid or name count")
    if not bodies:
        return None
    owners = [n for n in mark.values() if n.type == 81 and words[0].index in n["fields"]]
    require(len(owners) == 1 and owners[0]["owner"] == bodies[0].index
            and owners[0]["fields"] == [words[0].index, 0], "Unrecognized obround body-name owner")
    definition = mark[owners[0]["definition"]]
    require(definition.type == 80 and definition["type_id"] == 9000
            and mark[definition["identifier"]]["string"] == "SWIMPLICITBODYNAME_ID_U",
            "Unexpected attribute on the original obround solid")
    return words[0]


def _solid_name_fields(partition, count):
    require(count in (5, 6), "Expected an obround Pocket pattern and optional Mirror")
    owners = (52, 51, 44, 35, 0, 0)[6-count:]
    faces = {52: 15, 51: 11, 44: 9, 35: 7, 0: 0}
    graph, _, raw = _decoded(partition)
    journal = _CurvedPocketJournal(raw, graph, count)
    fields = {}
    for i, (owner, state) in enumerate(zip(owners, journal.replay(), strict=True)):
        words = _body_words(state, faces[owner])
        if words is not None:
            require(i == 0 or words in journal.spans, "Missing explicit historical obround body name")
            fields[owner] = (_name(words), words.index, None if i == 0 else journal.spans[words])
    return graph, raw, fields


def solid_feature_names(partition, *, count):
    _, _, fields = _solid_name_fields(partition, count)
    return {owner: field[0] for owner, field in fields.items()}


def relabel_solid_features(partition, *, count, before, after):
    """Retitle specified implicit solid owners, preserving every face identifier and generation."""
    graph, raw, fields = _solid_name_fields(partition, count)
    require(set(before) == set(after) and set(before) <= fields.keys()
            and all(fields[owner][0] == name for owner, name in before.items()),
            "The requested solid names disagree with the native feature states")
    changes = []
    for owner, label in after.items():
        original, index, span = fields[owner]
        if label == original:
            continue
        if span is None:
            set_active_name(graph, index, expected=original, name=label)
        else:
            size, start, end = span
            words = _words(label)
            changes.extend(((size, size+4, pack(">I", len(words)//2)), (start, end, words)))
    if before == after:
        return partition
    for start, end, data in sorted(changes, reverse=True):
        raw = raw[:start] + data + raw[end:]
    return frame(graph.encode(xt)) + frame(raw)


def canonical_owners(line, count):
    pattern, mirror = GENERATIONS[line]
    owners = {51: ("Cooling pattern", pattern)}
    if count == 6:
        owners[52] = ("Cooling mirror", mirror)
    return owners


class _OwnerJournal(_CurvedPocketJournal):
    def __init__(self, raw, graph, count):
        self.integer_arrays = {}
        super().__init__(raw, graph, count)

    def image(self):
        node = super().image()
        if node.type == 82:
            encoded = self.image_bytes[node]
            require(len(encoded) == 1 and encoded[0][0] == "values", "Unknown historical face identifier format")
            self.integer_arrays[node] = self.reader.p - len(encoded[0][1])
        return node


def _stamp_fields(path):
    if path[:2] == [57, 51] and len(path) == 13 and path[3:6] == [0, 1, 0] and path[7] == 44:
        return {51: 2}
    if path[:2] == [59, 52] and path[3] == 0:
        if path[4:6] == [57, 51] and len(path) == 17 and path[7:10] == [0, 1, 0] and path[11] == 44:
            return {52: 2, 51: 6}
        if len(path) == 11 and path[4] in (81, 83) and path[5] == 44:
            return {52: 2}
    return {}


def reframe(partition, count, replacements=None):
    """Return new bytes and observed (name, creation time) pairs for the actual operations."""
    replacements = replacements or {}
    graph, _, raw = _decoded(partition)
    journal = _OwnerJournal(raw, graph, count)
    sequence = (52, 51, 44, 35, 0, 0) if count == 6 else (51, 44, 35, 0, 0)
    require(set(replacements) <= {i for i in sequence if i in (51, 52)}, "Wrong feature ownership request")
    names = {}
    times = {}
    changes = {}
    for i, (feature, state) in enumerate(zip(sequence, journal.replay(), strict=True)):
        if feature in (51, 52):
            nodes = [n for n in state.values() if n.type == 98]
            require(len(nodes) == 1, "Expected one native implicit body name")
            node = nodes[0]
            names[feature] = _name(node)
            if feature in replacements:
                wanted = replacements[feature][0]
                if i == 0:
                    set_active_name(graph, node.index, expected=names[feature], name=wanted)
                else:
                    size, start, end = journal.spans[node]
                    encoded = _words(wanted)
                    changes[size, size + 4] = pack(">I", len(encoded) // 2)
                    changes[start, end] = encoded
        for member in (n for n in state.values() if n.type == 81):
            definition = state[member["definition"]]
            if state[definition["identifier"]]["string"] != "FACE_ID_2001":
                continue
            require(state[member["owner"]].type == 14, "Native face identity has a different owner")
            cells = [state[p] for p in member["fields"] if p]
            require(len(cells) == 2 and all(node.type == 82 for node in cells), "Unknown native face identity array")
            row = cells[0]
            path = list(row["values"])
            updated = path.copy()
            for owner, at in _stamp_fields(path).items():
                require(times.setdefault(owner, path[at]) == path[at], "Inconsistent feature creation times")
                if owner in replacements:
                    stamp = replacements[owner][1]
                    require(isinstance(stamp, int) and 0 < stamp < 2**31, "Invalid native feature generation")
                    updated[at] = stamp
            if updated == path:
                continue
            if i == 0:
                graph.set_value(graph.nodes[row.index], "values", updated)
            elif row in journal.integer_arrays:
                start = journal.integer_arrays[row]
                old = pack(">" + str(len(path)) + "i", *path)
                require(raw[start:start + len(old)] == old, "Unexpected historical face identifier encoding")
                changes[start, start + len(old)] = pack(">" + str(len(updated)) + "i", *updated)
    require(set(names) == set(times), "Missing Pattern or Mirror face identifier")
    observed = {owner: (label, times[owner]) for owner, label in names.items()}
    if all(observed[owner] == requested for owner, requested in replacements.items()):
        return partition, observed
    for (start, end), new in sorted(changes.items(), reverse=True):
        raw = raw[:start] + new + raw[end:]
    return frame(graph.encode(xt)) + frame(raw), observed
