# SPDX-License-Identifier: LGPL-2.1-or-later
"""The helix that a Sweep follows.

The record of the Sweep refers to its profile sketch and to the Helix/Spiral, in the way named_sketches reads. The record
of the Helix/Spiral keeps, in metres and radians: its start angle, two numbers, its height, its pitch, its turns and its
taper, and further on the point where it begins and the one where it ends. Its circle is the sketch right in front of it.
A helix is only given when that circle, the start angle and the height lead to these two points; a spiral, a taper and a
pitch that changes are left alone.
"""
from __future__ import annotations

import math
from struct import unpack_from

from .named_sketches import _closed, _named

_NEAR = 1e-3        # mm


def _numbers(payload: bytes, start: int, end: int):
    """(start angle, height, pitch, turns) of the record in this range, or None."""
    found = set()
    for at in range(start, end - 48):
        if payload[at + 8:at + 12] != b"\0\0\0\0" or payload[at + 13:at + 16] != b"\0\0\0":
            continue
        angle, height, pitch, turns, taper = unpack_from("<d8x4d", payload, at)
        if 1e-6 < pitch < 10 and 1e-3 < turns < 1e4 and abs(height - pitch * turns) < 1e-9 and taper == 0 and abs(angle) < 7:
            found.add((angle, height, pitch, turns))
    return found.pop() if len(found) == 1 else None


def _ends(payload: bytes, start: int, end: int, first, axis, height):
    """1 when the helix runs along axis from first, -1 when it runs against it, None when the record says neither.
    Also the point where it ends."""
    for at in range(start, end - 48):
        begin = unpack_from("<3d", payload, at)
        if all(abs(a * 1000 - b) < _NEAR for a, b in zip(begin, first)):
            last = [a * 1000 for a in unpack_from("<3d", payload, at + 24)]
            run = sum((a - b) * c for a, b, c in zip(last, first, axis))
            if abs(abs(run) - height) < _NEAR:
                return (1 if run > 0 else -1), last
    return None, None


def _circle(sketch: dict):
    """(centre, radius) of the only curve of a sketch, when that is a circle."""
    drawn = [row for row in sketch.get("segments") or () if not row.get("construction")]
    if len(drawn) == 1 and drawn[0].get("full_circle"):
        return drawn[0]["center"], drawn[0]["radius"]
    return None, None


def _helix(payload: bytes, start: int, end: int, sketch: dict):
    numbers = _numbers(payload, start, end)
    centre, radius = _circle(sketch)
    place = sketch.get("to_model") or {}
    if numbers is None or centre is None or len(place.get("rotation") or ()) != 9:
        return None
    angle, height, pitch, turns = numbers
    turn, origin = place["rotation"], place["origin"]

    def model(at, moved=True):
        return [sum(turn[3 * k + i] * at[k] for k in range(3)) + (origin[i] if moved else 0.0) for i in range(3)]

    axis = model((0.0, 0.0, 1.0), False)
    for way in (1, -1):             # the start angle counts either way round
        first = model((centre[0] + radius * math.cos(angle), centre[1] + way * radius * math.sin(angle), centre[2]))
        along, last = _ends(payload, start, end, first, axis, height * 1000)
        if along:
            row = {"pitch": pitch * 1000, "height": height * 1000, "turns": turns, "start_angle": math.degrees(angle),
                   "along": along}
            round_ = 2 * math.pi * (turns % 1.0)
            if min(round_, 2 * math.pi - round_) > 1e-3 and abs(round_ - math.pi) > 1e-3:
                middle = model(centre)
                a, b = ([p - q for p, q in zip(point, middle)] for point in (first, last))
                cross = [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]
                left = (sum(p * q for p, q in zip(cross, axis)) > 0) == (round_ < math.pi)      # counterclockwise about the axis
                row["left_handed"] = left != (along > 0)
            return row
    return None


def annotate(tree: dict, payload: bytes, names: list, raw: list[dict]) -> None:
    """Gives a Sweep along a helix its "sweep_helix"."""
    items = {item["name"]: item for item in tree["features"]}
    helixes = {row.get("name") for row in raw if row.get("kind") == "Helix/Spiral" and not row.get("suppressed")}
    if not helixes:
        return
    cuts = {row.get("name") for row in raw if str(row.get("kind") or "").lower().startswith("cut")}
    owners = sorted((name for name in names if name.object_id is not None), key=lambda name: name.offset)
    known = {name.object_id: name.value for name in owners if name.object_id > 5
             and (name.value in helixes or (items.get(name.value) or {}).get("sketch"))}
    at = {name.value: number for number, name in enumerate(owners)}

    def reach(number):
        return owners[number].offset, owners[number + 1].offset if number + 1 < len(owners) else len(payload)

    for number, name in enumerate(owners):
        item = items.get(name.value) or {}
        if item.get("kind") != "sweep" or item.get("sweep_sketches"):
            continue
        used = list(dict.fromkeys(_named(payload, *reach(number), known)))
        if len(used) != 2 or used[1] not in helixes or used[0] in helixes or not _closed(items[used[0]]["sketch"]):
            continue
        before = at[used[1]] - 1
        circle = owners[before].value if before >= 0 else None
        sketch = (items.get(circle) or {}).get("sketch")
        helix = _helix(payload, *reach(before + 1), sketch) if sketch else None
        if helix:
            item["sweep_helix"] = dict(helix, name=used[1], profile=used[0], circle=circle)
            if item.get("type") not in ("Sweep", "SweepCut"):
                item["type"] = "SweepCut" if item["name"] in cuts else "Sweep"
