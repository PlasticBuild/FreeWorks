# SPDX-License-Identifier: LGPL-2.1-or-later
"""The FeatureManager place of features whose record is not stored where they stand in the tree.

The ResolvedFeatures stream writes the features in tree order, but every object only once, in full, where it is
mentioned first. Later mentions are two bytes: the number the object got when it was written. A feature that an
earlier sketch, note or cosmetic thread refers to therefore stands inside that record, and the list holds only its
number, in front of the record of the feature that follows it (clamp Body-Move/Copy1: stored in the first hole's
sketch, listed in front of Combine1).

Objects are numbered in the order they are written, so the numbers in ascending order belong to the inner records in
stream order."""

from __future__ import annotations

import re
import struct
from dataclasses import replace

from .model import NameRecord

_DECLARED = re.compile(rb"\xff\xff[\x00-\xff]{2}([\x01-\x7f])\x00([A-Za-z_][A-Za-z0-9_]*)$")
_CHILDREN = b"\xff\xfe\xff\x00\x00\x00\x00\x00\x00\x00"     # an empty string, then the number of rows inside
_MOST = 64


def _word(payload: bytes, at: int) -> int:
    return struct.unpack_from("<H", payload, at)[0] if at >= 0 else 0


def _header(payload: bytes, end: int) -> tuple[int, str | None] | None:
    """(start, declared class or None) of the class mark that ends at ``end``; None when there is none."""
    window = payload[max(0, end - 80):end]
    found = _DECLARED.search(window)
    if found and found.group(1)[0] == len(found.group(2)):
        return end - len(found.group(0)), found.group(2).decode()
    mark = _word(payload, end - 2)
    if 0x8000 < mark < 0xFFFF and payload[end - 8:end] != struct.pack("<d", -1.0):
        return end - 2, None
    return None


def header(payload: bytes, name: int) -> int:
    """Where the object starts whose name record is at ``name``: at its class mark, when it has one."""
    found = _header(payload, name)
    return found[0] if found else name


def _lists(payload: bytes, names: list[NameRecord]) -> tuple[list[int], list[tuple[int, list[int]]], list]:
    """(the inner records, the numbers listed in front of a record, the class mark of each record); records as positions
    in names."""
    inner: list[int] = []           # positions in names, in stream order
    runs: list[tuple[int, list[int]]] = []
    heads = [_header(payload, name.offset) for name in names]
    for index, (name, head) in enumerate(zip(names, heads)):
        if head is None:
            continue
        start, declared = head
        if _header(payload, start) is not None:
            inner.append(index)
            continue
        if payload[start - 12:start - 2] == _CHILDREN:
            if index and index - 1 in inner and _word(payload, start - 2) == 1:
                inner.append(index)
            continue
        run, at = [], start - 2
        while at >= 0 and 0 < _word(payload, at) < 0x8000 and len(run) < _MOST:
            run.insert(0, _word(payload, at))
            at -= 2
        if payload[at + 2 - 10:at + 2] == _CHILDREN or (run == [0x3FF0] and not any(payload[at - 4:at + 2])):
            continue                # the rows inside another feature; the end of a stored 1.0
        if run and not (declared and "Folder" in declared):
            runs.append((index, run))
    return inner, runs, heads


def places_before(payload: bytes, names: list[NameRecord], count: int) -> list[tuple[int, int]]:
    """The ``listed`` places of the count features that an earlier stream holds, in that stream's order; none when the
    numbers in this one do not fit them."""
    inner, runs, _ = _lists(payload, names)
    numbers = sorted({number for _, run in runs for number in run})
    if len(numbers) != count + len(inner):
        return []
    where = {number: (names[index].offset, position - len(run)) for index, run in runs for position, number in enumerate(run)}
    return [where[number] for number in numbers[:count]]


def with_tree_places(payload: bytes, names: list[NameRecord]) -> list[NameRecord]:
    """The name records, each inner one with its ``listed`` place. The same list when the stream has none, or when
    its numbers do not fit the inner records."""
    inner, runs, heads = _lists(payload, names)
    if not inner:
        return names
    # every class mark seen before an inner record was given out before that record's number
    floor, marks = {}, 0
    for index, head in enumerate(heads):
        if head is not None and head[1] is None:
            marks = max(marks, _word(payload, head[0]) & 0x7FFF)
        floor[index] = marks
    numbers = sorted({number for _, run in runs for number in run if number > floor[inner[0]] or len(inner) > 1})
    if len(numbers) < len(inner):
        return names
    numbers = numbers[-len(inner):]     # the lower ones belong to records of an earlier stream
    if any(number <= floor[index] for number, index in zip(numbers, inner)):
        return names
    owner = dict(zip(numbers, inner))
    places = {}
    for index, run in runs:
        for position, number in enumerate(run):
            if number in owner:
                places[owner[number]] = (names[index].offset, position - len(run))
    return [replace(name, listed=places[index]) if index in places else name for index, name in enumerate(names)]
