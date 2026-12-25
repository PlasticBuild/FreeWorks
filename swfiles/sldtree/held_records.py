# SPDX-License-Identifier: LGPL-2.1-or-later
"""Features whose records stand in the configuration's own stream.

SOLIDWORKS keeps the records of the features in Contents/Config-N-ResolvedFeatures.  Files that come from much older
versions can have some of the first features in Contents/Config-N instead, in the same form (base plate: two extrusions, their
sketches and four fillets; base_plunger, long bolt_plunger, short bolt_plunger).  They were missing without a word.

Both streams are one archive, written the configuration's first: the objects are numbered through. The numbers that
stand in front of a record in the second one tell where in the tree the features of the first belong (tree_places)."""
from __future__ import annotations

import re
from dataclasses import replace

from . import legacy_markers as lists
from .archive import read_names
from .model import NameRecord
from .normalize import _kind
from .tree_places import header, places_before

__all__ = ["with_held_records"]


def _resumes(payload: bytes, names: list[NameRecord]) -> tuple[int, int, int] | None:
    """(start of what is inside, where the sketch goes on, end of the sketch and its feature) of the first sketch that is
    interrupted.

    An object is written in full where it is mentioned first. A converted edge in a sketch can be that place for the
    feature it was taken from, with that feature's sketch and all it names in turn (base plate: an edge of Sketch2 holds the
    first extrusion and two fillets), and the sketch goes on behind it. Its curves carry running numbers, lines and arcs
    each their own: the next one has the number after the edge's, and all its point references are in the list."""
    offsets = sorted({name.offset for name in names})
    found = lists._record_lists(payload)
    heads = lists._record_heads(payload)
    taken = set()
    for item in found:
        cut = lists._trim_to_owner(item, names, offsets)
        taken.update(item.points + (cut[0] if cut else item).curves)
    parts = sorted(name.offset for name in names if name.object_id is not None)
    for item in found:
        index = heads.index(item.curves[-1]) + 1
        edge = None
        while index < len(heads) and lists._external_record(payload, heads[index]):
            edge, index = heads[index], index + 1
        inside = next((offset for offset in parts if edge is not None and offset > edge), None)
        if inside is None or index >= len(heads) or heads[index] < inside:
            continue
        roster = [lists._point_coordinates(payload, offset) for offset in item.points]
        goes_on = next((offset for offset in heads[index:]
                        if offset not in taken and lists._curve_fields(payload, offset) is not None), None)
        if goes_on is None:
            continue
        segment, _ = lists._emit_curve(payload, goes_on, roster)
        number = lists._u32(payload, goes_on - 4)
        if segment is None or number != lists._u32(payload, edge - 4) + 1 and not (segment["kind"] == "arc" and number == 1):
            continue
        behind = next((offset for offset in parts if offset > goes_on), None)
        return (header(payload, inside), goes_on - 8, header(payload, behind) if behind is not None else len(payload))
    return None


def _in_one_piece(payload: bytes) -> tuple[bytes, list[NameRecord]]:
    """The records with every interrupted sketch in one piece: what was inside it comes behind it. All readers take what
    stands between a feature's name and the next one as that feature's."""
    names = read_names(payload)
    for _ in range(16):
        found = _resumes(payload, names)
        if found is None:
            break
        inside, goes_on, end = found
        payload = payload[:inside] + payload[goes_on:end] + payload[inside:goes_on] + payload[end:]
        names = read_names(payload)
    return payload, names


def with_held_records(streams: dict[str, bytes], resolved: tuple[str, bytes],
                      raw: list[dict]) -> tuple[tuple[str, bytes], list[NameRecord]]:
    """(resolved, []), resolved = (stream, records). When the configuration's stream has features of the tree (raw) that
    the records do not have, it is put behind the records, and the names of both come with it."""
    name, payload = resolved
    config = re.fullmatch(r"(Contents/Config-\d+)-ResolvedFeatures", name.replace("\\", "/"))
    held = streams.get(config.group(1), b"") if config else b""
    if not held:
        return resolved, []
    names = read_names(payload)
    # lights, mate references and folders always stand in the configuration's stream: only what builds the part counts
    wanted = {(item.get("name"), item.get("source_id")) for item in raw
              if item.get("source_id") is not None and _kind(item, {}) is not None}
    missing = wanted - {(record.value, record.object_id) for record in names}
    more = read_names(held) if missing else []
    parts = [(record.value, record.object_id) for record in more if (record.value, record.object_id) in missing]
    if not parts:
        return resolved, []
    places = dict(zip(parts, places_before(payload, names, len(parts))))
    held, more = _in_one_piece(held)
    # what stands before the first feature there belongs to none: it would count as part of the last one before it
    first = min(record.offset for record in more if record.object_id is not None)
    behind = [replace(record, offset=record.offset + len(payload), listed=places.get((record.value, record.object_id)), held=True)
              for record in more if record.offset >= first]
    return (name, payload + held), names + behind
