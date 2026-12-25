"""The full names of the faces beside a picked edge.

A reference to an edge holds a number of names: the two faces beside the edge, then the faces at its ends.  A name is a
chain of hops, each

    u16 class | 00 00 | 4 bytes that are the same in the whole file | u32 feature | u32 stamp

from the feature that copied the face last (Shell, pattern) to the one that made it, and then u32 numbers: those of the
face within its maker, then those of each copy.  The faces of the stored Parasolid body carry the same numbers as their
attribute FACE_ID_2001, so a name fits exactly the faces it means: see canonical."""
from __future__ import annotations

import struct

_MOST_HOPS = 8
_MOST_NUMBERS = 12
# types of a stored id that ends in the id of the face it was made from: how many numbers of its own stand before that
_COPIES = {52: 1, 53: 1, 55: 0, 56: 0, 57: 2, 59: 0, 65: 0, 95: 2, 124: 2}


def read_names(payload: bytes, marker: int, count: int) -> list[dict] | None:
    """[{"hops": ((feature, stamp), ...), "numbers": (...), "classes": (...), "open": bool}, ...] of the reference whose
    16 byte marker starts at marker, or None.  open: the last name, whose numbers run on into what stands behind it."""
    prefix = payload[marker + 22:marker + 26]

    def hop(at):
        if at + 16 > len(payload) or payload[at + 4:at + 8] != prefix or payload[at + 2:at + 4] != b"\0\0":
            return None
        kind, _zero, _prefix, feature, stamp = struct.unpack_from("<HHIII", payload, at)
        return (kind, feature, stamp) if kind & 0x8000 and kind != 0xFFFF and feature and stamp else None

    names, at = [], marker + 18
    for index in range(count):
        hops, numbers, last = [], [], index + 1 == count
        while len(hops) <= _MOST_HOPS and hop(at):
            hops.append(hop(at))
            at += 16
        if not 1 <= len(hops) <= _MOST_HOPS:
            return None
        while len(numbers) < _MOST_NUMBERS and at + 4 <= len(payload):
            numbers.append(struct.unpack_from("<I", payload, at)[0])
            at += 4
            if not last and hop(at):
                break
        else:
            if not last:
                return None
        names.append({"hops": tuple(h[1:] for h in hops), "numbers": tuple(numbers), "classes": tuple(h[0] for h in hops),
                      "open": last})
    return names


def close_names(references: list[list[dict]]) -> None:
    """Cut the numbers of the open names to the length that the same classes have everywhere else."""
    lengths: dict[tuple, set[int]] = {}
    for names in references:
        for name in names:
            if not name["open"]:
                lengths.setdefault(name["classes"], set()).add(len(name["numbers"]))
    for names in references:
        for name in names:
            known = lengths.get(name["classes"], ())
            if name["open"] and len(known) == 1:
                name["numbers"], name["open"] = name["numbers"][:next(iter(known))], False


def maker_type(values: tuple) -> int | None:
    """The type that the feature which made the face gave it: that of the innermost id of a stored FACE_ID_2001."""
    while len(values) > 4 and values[0] in _COPIES:
        values = values[4 + _COPIES[values[0]]:]
    return values[0] if values else None


def canonical(values: tuple) -> tuple | None:
    """(hops, numbers) of a stored FACE_ID_2001, in the order a reference has them; None when it can't be read."""
    if len(values) < 5 or values[3] != 0:
        return None
    kind, own = values[0], tuple(values[1:3])
    if kind in _COPIES:
        at = 4 + _COPIES[kind]
        inner = canonical(tuple(values[at:]))
        return None if inner is None else ((own, *inner[0]), (*inner[1], *(v & 0xFFFFFFFF for v in values[4:at])))
    return (own,), tuple(v & 0xFFFFFFFF for v in values[4:])
