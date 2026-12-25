# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketches that were placed on the wrong side of their plane.

The record of a sketch keeps how the model lies in the sketch: nine numbers (the sketch's x, y and normal, column by
column), the model's origin in it in metres, and the scale 1.0. In 172 parts it is the place that was found by other ways
519 times. Three sketches of ValveTransparentPart2 were turned over, so a boss on one of them ran out of the part instead
of into it. The place in the file is taken when it is the only one in the record and lies in the same plane, facing the
other way, away from the origin: there it can't be anything else that happens to look like it.
"""
from __future__ import annotations

from struct import pack, unpack_from

_ONE = pack("<d", 1.0)


def _places(payload: bytes, start: int, end: int) -> list:
    """[(rotation, origin in mm)] as a sketch's to_model has them, of every place kept in this range."""
    found = []
    at = payload.find(_ONE, start + 96, end)
    while at >= 0:
        m = unpack_from("<12d", payload, at - 96)
        if all(abs(v) <= 1.0000001 for v in m[:9]) and all(abs(v) < 50 for v in m[9:]) and all(
                abs(sum(m[3 * a + c] * m[3 * b + c] for c in range(3)) - (a == b)) < 1e-9 for a in range(3) for b in range(a, 3)):
            turn = [m[k] for k in (0, 3, 6, 1, 4, 7, 2, 5, 8)]
            found.append((turn, [-1000 * sum(turn[3 * k + i] * m[9 + k] for k in range(3)) for i in range(3)]))
        at = payload.find(_ONE, at + 1, end)
    return found


def annotate(tree: dict, payload: bytes, names: list) -> None:
    items = {item["name"]: item for item in tree["features"]}
    owners = sorted((name for name in names if name.object_id is not None), key=lambda name: name.offset)
    for number, name in enumerate(owners):
        place = ((items.get(name.value) or {}).get("sketch") or {}).get("to_model") or {}
        if len(place.get("rotation") or ()) != 9:
            continue
        found = _places(payload, name.offset, owners[number + 1].offset if number + 1 < len(owners) else len(payload))
        if len(found) != 1:
            continue
        turn, origin = found[0]
        here, there = place["rotation"][6:], turn[6:]
        height = sum(a * b for a, b in zip(origin, there))
        if (sum(a * b for a, b in zip(here, there)) < -1 + 1e-6 and abs(height) > 0.01
                and abs(sum(a * b for a, b in zip(place["origin"], there)) - height) < 1e-3):
            place["rotation"], place["origin"] = turn, origin
