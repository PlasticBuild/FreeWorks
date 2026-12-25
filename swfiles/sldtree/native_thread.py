# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Thread feature of a SOLIDWORKS file: a profile that runs along a helix.

Behind the record of a Thread stand its plane, its profile sketch and then its own numbers: the circular edge it begins on
and, for "Up To Selection", the one it ends on, each with centre, axis and radius, and the dimensions D1 to D9 (D2 the
distance from that edge to the start, D3 the one at the end, D4 length, D5 turns, D6 diameter, D7 pitch).
The profile sketch is drawn where the thread begins, so a Thread is a Sweep of that sketch along a helix (see native_helix);
the finished solid is compared with the stored one as always.
"""
from __future__ import annotations

import math
from struct import unpack_from

from .named_sketches import _closed
from .normalize import row_position

_EDGE = b"\xff" * 8 + b"\0" * 6         # then centre, axis and radius of a circle
_VALUE = b"\xff" * 4 + b"\0" * 4 + b"\xff\xfe\xff" + b"\0" * 3


def _circles(payload: bytes, start: int, end: int) -> list:
    """[(offset, centre, axis, radius)] of the circular edges named in this range, in mm."""
    out, at = [], payload.find(_EDGE, start, end)
    while at >= 0:
        if at + 78 <= end:
            row = unpack_from("<7d", payload, at + 14)
            if all(math.isfinite(v) and abs(v) < 100 for v in row) and abs(math.hypot(*row[3:6]) - 1) < 1e-9 and row[6] > 1e-6:
                out.append((at, [v * 1000 for v in row[:3]], list(row[3:6]), row[6] * 1000))
        at = payload.find(_EDGE, at + 1, end)
    return out


def _dimensions(payload: bytes, names: list, start: int, end: int) -> dict:
    """{"D1": value, ...}: the first number of each name in this range, in metres and radians."""
    out = {}
    for name in names:
        if start <= name.offset < end and name.value not in out:
            at = payload.find(_VALUE, name.offset, name.offset + 80)
            if at >= 0:
                out[name.value] = unpack_from("<d", payload, at + 14)[0]
    return out


def _along(a, b, axis) -> float:
    return sum((q - p) * n for p, q, n in zip(a, b, axis))


def _helix(circles: list, sizes: dict, begin: list):
    """The helix's row for the rebuild, or None. begin: where the plane of the profile lies."""
    pitch = sizes.get("D7", 0.0) * 1000
    if not circles or not 1e-3 < pitch < 1e3:
        return None
    _at, centre, axis, radius = circles[0]
    away, short, length = (sizes.get(d, 0.0) * 1000 for d in ("D2", "D3", "D4"))
    turns = sizes.get("D5", 0.0)
    row = {"pitch": pitch, "centre": centre, "axis": axis, "radius": radius}
    if abs(short) > 1e-6 or len(circles) > 2:
        return None
    before = _along(centre, begin, axis)
    if abs(abs(before) - abs(away)) > 1e-3:
        return None                     # the profile doesn't stand where the record says
    if away:
        row["along"] = -1 if before > 0 else 1      # it begins off the part and runs towards it
    if len(circles) > 1 and not length:
        last = circles[1][1]
        side = [q - p - n * _along(centre, last, axis) for p, q, n in zip(centre, last, axis)]
        run = _along(begin, last, axis)
        if math.hypot(*side) > 1e-3 or abs(run) < 1e-3:
            return None                 # it ends on an edge beside its own axis
        return dict(row, height=abs(run), along=1 if run > 0 else -1)
    if len(circles) == 1 and length > 0:
        # "Maintain thread length" says if the length counts from the edge or from the start: the solid decides
        return dict(row, height=length, **({"heights": [length, length + abs(away)]} if away else {}))
    if len(circles) == 1 and not length and turns > 1e-3:
        return dict(row, height=turns * pitch)
    return None


def annotate(tree: dict, payload: bytes, names: list, raw: list[dict]) -> None:
    """Puts the file's Threads into the tree, each as a sweep with a "sweep_helix"."""
    threads = [row for row in raw if row.get("kind") == "Thread" and row.get("source_id") is not None]
    if not threads:
        return
    items = {item["name"]: item for item in tree["features"]}
    owners = sorted((name for name in names if name.object_id is not None), key=lambda name: name.offset)
    at = {name.value: number for number, name in enumerate(owners)}
    for thread in threads:
        number = at.get(thread["name"])
        if number is None or thread["name"] in items:
            continue
        item = {"name": thread["name"], "suppressed": thread.get("suppressed", False), "parents": [], "dimensions": [],
                "type": "Sweep", "kind": "sweep", "thread": True}
        place = row_position(tree["features"], raw, names, thread)
        # its plane and its profile are stored right behind its name, and come before it in the tree
        behind = [items.get(name.value) or {} for name in owners[number + 1:number + 3]]
        plane, profile = behind if len(behind) == 2 else ({}, {})
        sketch = profile.get("sketch")
        if sketch and plane.get("kind") == "plane" and len(plane.get("rotation") or ()) == 9:
            place = max(place, 1 + tree["features"].index(profile))
            if not sketch.get("to_model"):
                sketch["to_model"] = {"rotation": list(plane["rotation"]), "origin": list(plane["origin"]), "scale": 1.0}
                sketch["native_plane_support"] = plane["name"]
                sketch.pop("face_plane_search", None)
                profile["parents"] = [plane["name"]]
                tree["errors"] = [row for row in tree.get("errors") or () if row.get("where") != profile["name"]
                                  or row.get("error") != "sketch support plane is unresolved"]
            start = owners[number + 2].offset
            end = owners[number + 3].offset if number + 3 < len(owners) else len(payload)
            circles = _circles(payload, start, end)
            if circles and _closed(sketch):
                helix = _helix(circles, _dimensions(payload, names, circles[-1][0], end), sketch["to_model"]["origin"])
                if helix:
                    item["sweep_helix"] = dict(helix, name=thread["name"], profile=profile["name"])
        tree["features"].insert(place, item)
