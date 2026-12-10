# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify native resaves of the measured obround without changing their persistent selections."""
from hashlib import sha256
from struct import pack, unpack_from

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_obround_pattern_owners import _OwnerJournal
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


# Independently reopened native first and second returns for both stock parts.
VERIFIED_RETURNS = {
    # Native sketch edit after rebuilding and rolling back the exported Pocket
    # pattern. SOLIDWORKS omitted its optional active finite-edge cache. Each
    # original face, edge and basis, and the complete rollback solid survived.
    ("16584bc343928381bfd56a6d042b113bf97b01448f5dcf96dd3cc15ac3b7d11f",
     "a1b15baad6e258ae5d577ac610a142c8208e964b5e8baf579555607c05b4c9d7"),
    ("fc37bb7070dbfae3ed0883fc5789ac679e4e0fa7674076e33655d550d210a6b2",
     "d481886b49e3a8abfd7dc846e4ffa1a2c72b09be21c5a9a1f3bfb84cd6e04b64"),
    ("64f2dafc54b25eec2e98ed8d312dd0c20d1efd2400ff97e4b9d74f7b65af5e7a",
     "a1b15baad6e258ae5d577ac610a142c8208e964b5e8baf579555607c05b4c9d7"),
    ("ca26e2bb5b05202f64cdce5eb64f95c22876ac71a1776dc199cdb4c0c80c3bd3",
     "207cd6d46a38dad19c0905cd99c243fe9040801d22b70543f04fc5f6a73a0e3f"),
    ("9ff35670a8d66b61bc169ff128d0588fc6a5610220e7bce7794f886cdd1fcdb0",
     "fdfc5af009c838bfb873f4d9e676a111ac9fbed465f6686c5d26090a539ddea3"),
    # A stock-sketch diameter edit reallocated the active trim and attribute IDs
    # and reversed the two automation-attribute definitions. All saved rollback
    # records and each original selectable face/edge survived on both parts.
    ("28f9d0e6d8cc77795828ad25ae11513fb60372c8e774c79f6f91f67ec15faec4",
     "e38b29831b19eca502f62adf88045c79eb6aa96ec032f830665fb4c115d7436f"),
    ("83668061bd0d651d963437d4f4642fa7492c2925ffa1ae154a1ff8da30662350",
     "ec33673056c0b731c895aba978a8bd1920e6bb4f2f85a00aacc66c60594d9b9d"),
    ("19bc7a5068992fcb81de70f4ae56de4e998365ee60e92593cf19cad99e87c09a",
     "e38b29831b19eca502f62adf88045c79eb6aa96ec032f830665fb4c115d7436f"),
    ("d4b8783d9acbb35886ae3857cc4c06705f2ea9a39e649521842c8cc94210dfd7",
     "ec33673056c0b731c895aba978a8bd1920e6bb4f2f85a00aacc66c60594d9b9d"),
    ("da07c0e545c823a43543829a9c3a72fd67cab2a58a0e0d6ba41243b6161f7743",
     "7cca14df49b5d4cb4ca3e860a440ecdc24568fd0c2096172f8cdb25f9da9569c"),
    ("f22d6fbc139fca62073bcb52b889cfea460bf83046a6235a294fb01aa698fc97",
     "925949858d05e45c508ef2091f7c4e68856f00d9e70bedb0e3cefca4d6f39e81"),
}


class _RevisionJournal(_OwnerJournal):
    def __init__(self, data, graph, count):
        self.identifiers = {}
        super().__init__(data, graph, count)

    def mark(self):
        if not self.identifiers:
            # The partition's highest ID precedes the first mark's type and pointer tag.
            self.highest_offset = self.reader.p - 7
        result = super().mark()
        self.identifiers[result.index] = self.reader.p - 4
        return result


def _face_fields(state):
    fields = {}
    for member in state.values():
        if member.type != 81:
            continue
        name = state[state[member["definition"]]["identifier"]]["string"]
        if name not in ("SWEntUnchanged", "DOWNSTREAM_FACE_ID", "FACE_ID_2001", "BODY_MATCH", "ENT_TIME_STAMP_2001"):
            continue
        face = state[member["owner"]]
        body_field = name in ("BODY_MATCH", "ENT_TIME_STAMP_2001")
        require(face.type == (12 if body_field else 14), "Unexpected owner of a native selection")
        slot = {"FACE_ID_2001": 3, "ENT_TIME_STAMP_2001": 1}.get(name, 0)
        row = state[member["fields"][slot]]
        owner = (0 if body_field else face["node_id"], name)
        require(row.type == 82 and owner not in fields, "Ambiguous native face revision")
        fields[owner] = row
    return fields


def _configuration_sequence(config, count):
    """Resolve the absolute body allocator word from every owned configuration atom."""
    from .blind_cut_configuration_atoms import _CUT_BINDER, _RELATIONS, _STOCK_BINDER, _record
    from .native_obround_pocket_records import _config

    solids = count - 2
    _, _, boundary = _config(config, solids)
    start = boundary + 18 + 48  # Length/prologue, then the declared moAtom_c prefix.
    require(start + 88 * (solids-1) + 64 + len(_RELATIONS) <= len(config),
            "Truncated obround configuration body roster")
    sequence, = unpack_from("<I",config,start+36)
    require(0 < sequence < 1 << 17, "Unmeasured native obround body counter range")
    atom_ids = {35:101,44:102,51:103,52:104}
    order = []
    for i in range(solids):
        pos = start + i*88
        atom, historical, feature = unpack_from("<3I",config,pos)
        require(atom == atom_ids.get(feature) and historical == int(feature != (51 if count==5 else 52)),
                "A configuration atom belongs to a different obround feature")
        binder = _CUT_BINDER if i+1 < solids else _STOCK_BINDER + _RELATIONS
        expected = pack("<II",atom,historical) + _record(feature,sequence) + binder
        require(config.startswith(expected,pos), "The owned configuration body sequences disagree")
        order.append(feature)
    allowed = ((35,44,51),(51,44,35)) if count==5 else ((51,44,35,52),(52,35,44,51))
    require(tuple(order) in allowed, "Unmeasured obround configuration body order")
    return sequence


def signature(primary, history, count, *, config=None):
    """Hash the entire partition relative to the first stock face in this native save.

    Only the comparison copy is normalized. The caller writes the original face
    sequences and downstream references, including each historical record, verbatim.
    """
    g, _, raw = _decoded(frame(primary) + frame(history))
    journal = _RevisionJournal(raw, g, count)
    changes = {}
    current = journal.marks[journal.current].identifier
    require(current >= 10 and unpack_from(">I", raw, journal.highest_offset)[0] == current,
            "The native body and rollback generations disagree")
    changes[journal.highest_offset] = pack(">I", 10)
    container, = [n for n in g.nodes.values() if n.kind == 101]
    for field in ("current_id", "highest_id"):
        require(g.value(container, field) == current, "The saved material has another generation")
        g.set_value(container, field, 10)
    gaps = (0, 2, 5) if count == 5 else (0, 2, 4, 7)
    index = journal.current
    for gap in gaps:
        mark = journal.marks[index]
        require(mark.identifier == current-gap, "The pattern has an unfamiliar rollback sequence")
        changes[journal.identifiers[index]] = pack(">I", 10-gap)
        index = mark.previous
    first_word = first_seq = first_time = None
    config_sequence = _configuration_sequence(config,count) if config is not None else None
    generations = {}
    for stage, state in enumerate(journal.replay()):
        fields = _face_fields(state)
        if stage == 0:
            require((84, "SWEntUnchanged") in fields and (84, "FACE_ID_2001") in fields,
                    "Cannot locate the original stock face revision")
            first_word, = fields[84, "SWEntUnchanged"]["values"]
            first_seq = fields[84, "FACE_ID_2001"]["values"][0]
            first_time, = fields[0, "ENT_TIME_STAMP_2001"]["values"]
            require(first_time >= current, "The saved body timestamp precedes its last material change")
            downstream = {}
            for (face, name), row in fields.items():
                if name == "DOWNSTREAM_FACE_ID":
                    value = row["values"]
                    require(len(value) == 6, "Unexpected downstream face timestamp width")
                    stamp = (value[2] << 32) | (value[1] & 0xffffffff)
                    downstream.setdefault(stamp, []).append(face)
            # A native save allocates groups for stock, cut, pattern, then Mirror.
            # The last generation includes the original top face (physical ID 122).
            expected = [84, 204, 122] if count == 5 else [84, 204, 248, 122]
            require([min(downstream[t]) for t in sorted(downstream)] == expected,
                    "The downstream face groups no longer belong to their original features")
        for (face, name), row in sorted(fields.items()):
            values = row["values"]
            if name == "SWEntUnchanged":
                word, = values
                high = ((word >> 16) - (first_word >> 16)) & 65535
                low = (word - first_word) & 65535
                relative = [(high << 16 | low) - ((high >> 15) << 32)]
            elif name == "BODY_MATCH":
                sequence, = values
                if config_sequence is not None:
                    require(sequence == config_sequence, "The native configuration and historical body revisions differ")
                else:
                    require(0 <= sequence <= 65535, "Unwitnessed native body revision")
                relative = [(sequence - ((first_word >> 16) & 65535)) & 65535]
            elif name == "ENT_TIME_STAMP_2001":
                stamp, = values
                require(0 <= first_time-stamp <= 10, "Unexpected native body history timestamp")
                relative = [stamp-first_time]
            elif name == "FACE_ID_2001":
                require(2 <= len(values) <= 4, "Unexpected native face revision sequence")
                relative = [values[0] - first_seq, *values[1:]]
            else:
                require(len(values) == 6 and values[0] == 0 and values[3:] == [0, 0, 0]
                        and values[2] > 0, "Unexpected native downstream face identifier")
                key = tuple(values[1:3])
                relative = [0, generations.setdefault(key, len(generations)), 0, 0, 0, 0]
            if stage == 0:
                g.set_value(g.nodes[row.index], "values", relative)
            if row in journal.integer_arrays:
                start = journal.integer_arrays[row]
                data = pack(">" + "i" * len(values), *values)
                changed = pack(">" + "i" * len(values), *relative)
                require(raw[start:start+len(data)] == data and changes.setdefault(start, changed) == changed,
                        "Conflicting historical revision field")
    data = bytearray(raw)
    for start, replacement in changes.items():
        data[start:start + len(replacement)] = replacement
    return sha256(g.encode(xt)).hexdigest(), sha256(data).hexdigest()

