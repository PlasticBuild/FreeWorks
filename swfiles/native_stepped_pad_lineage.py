# SPDX-License-Identifier: LGPL-2.1-or-later
"""Qualify revisions of the trimmed two-Pad graph while retaining the exact source for writing."""
from hashlib import sha256
from math import nextafter
from struct import pack, unpack_from

from .native_body_position import require
from .native_obround_pattern_revision import _face_fields
from .sw2fc import xt


def signature(graph, journal, delta):
    """Fingerprint the size-neutral graph relative to its own body, face and mark revisions."""
    active, stock, empty, origin = list(journal.replay())
    require(not _face_fields(empty) and not _face_fields(origin), "Unexpected attributes before the first stepped Pad")
    marks = []
    idx = journal.current
    while idx:
        mark = journal.marks[idx]
        marks.append(mark)
        idx = mark.previous
    current = marks[0].identifier
    require(current >= 10 and [m.identifier for m in marks] == [current, current-3, 4, 1],
            "Unrecognized stepped Pad rollback sequence")
    buf = bytearray(delta)
    require(unpack_from(">I", buf, journal.highest_offset)[0] == current,
            "The active body and its rollback belong to different generations")
    buf[journal.highest_offset:journal.highest_offset+4] = pack(">I", 20)
    for mark, value in zip(marks[:2], (20,17), strict=True):
        pos = journal.identifier_offsets[mark.index]
        require(unpack_from(">I", buf, pos)[0] == mark.identifier, "Incorrect native rollback identifier")
        buf[pos:pos+4] = pack(">I", value)
    container, = (node for node in graph.nodes.values() if node.kind == 101)
    for field in ("current_id", "highest_id"):
        require(graph.value(container, field) == current, "A saved stepped Pad has another body generation")
        graph.set_value(container, field, 20)
    axes = {}
    for cylinder in (node for node in graph.nodes.values() if node.kind == 51):
        vector = graph.value(cylinder, "axis")
        require(vector[:2] == [0.,0.] and vector[2] in (-1., nextafter(-1., 0.)),
                "A stepped cylinder has an unrecognized axis")
        axes[graph.value(cylinder,"node_id")] = pack(">3d",*vector)
        graph.set_value(cylinder, "axis", [*vector[:2], -1.])
    active_trims = sum(n.type == 133 for n in active.values())
    require(set(axes) == {28,83} and (active_trims, len(journal.cylinder_axes)) in ((0,0), (4,1)),
            "Unrecognized stepped cylinder lineage")
    for cylinder, pos in journal.cylinder_axes.items():
        require(cylinder["node_id"] == 28 and delta[pos:pos+24] == axes[28],
                "The original lower cylinder axis changed across rollback")
        buf[pos+16:pos+24] = pack(">d",-1.)

    current_fields, stock_fields = _face_fields(active), _face_fields(stock)
    body, = stock_fields[0, "BODY_MATCH"]["values"]
    stamp, = current_fields[0, "ENT_TIME_STAMP_2001"]["values"]
    sequence, zero = current_fields[1, "FACE_ID_2001"]["values"]
    initial_word, = stock_fields[1, "SWEntUnchanged"]["values"]
    require(0 <= body < 65536 and zero == 0 and stamp >= current, "Unwitnessed stepped Pad revision")
    times = {}
    for face in (16,1):
        timestamp = current_fields[face, "DOWNSTREAM_FACE_ID"]["values"]
        require(len(timestamp) == 6 and timestamp[2] > 0, "Invalid native face time")
        times[tuple(timestamp)] = len(times)
    require(len(times) == 2 and
            list(times) == sorted(times, key=lambda t: (t[2], t[1] & 0xffffffff)),
            "The original lower and upper Pad times are not ordered")
    replacements = {}
    for stage, fields in enumerate((current_fields, stock_fields)):
        for (_, name), row in fields.items():
            values = row["values"]
            if name == "BODY_MATCH":
                require(values == [body], "Conflicting native body counters")
                normalized = [0]
            elif name == "ENT_TIME_STAMP_2001":
                require(len(values) == 1, "Invalid stepped body time")
                normalized = [values[0]-stamp]
            elif name == "FACE_ID_2001":
                normalized = [values[0]-sequence, *values[1:]]
            elif name == "SWEntUnchanged":
                word, = values
                high = ((word >> 16) - body) & 0xffff
                low = (word - initial_word) & 0xffff
                normalized = [(high << 16 | low) - ((high >> 15) << 32)]
            else:
                require(name == "DOWNSTREAM_FACE_ID" and len(values) == 6 and values[0] == 0 and
                        values[3:] == [0,0,0] and tuple(values) in times, "Invalid native face timestamp ownership")
                normalized = [0,times[tuple(values)],0,0,0,0]
            if not stage:
                graph.set_value(graph.nodes[row.index], "values", normalized)
            if row in journal.integer_arrays:
                at = journal.integer_arrays[row]
                fmt = f">{len(values)}i"
                require(unpack_from(fmt, delta, at) == tuple(values) and
                        replacements.setdefault(at, tuple(normalized)) == tuple(normalized),
                        "Conflicting native rollback attribute")
                buf[at:at+4*len(values)] = pack(fmt, *normalized)
    return sha256(graph.encode(xt)+buf).hexdigest()
