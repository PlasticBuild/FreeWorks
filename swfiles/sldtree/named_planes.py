# SPDX-License-Identifier: LGPL-2.1-or-later
"""The plane that a Mirror names.

The feature tree of the file gives a Mirror only the features before it.  Its record also refers to the mirror plane, when
that is a plane of the tree and not a face: ten zeros, a class (or nothing), two zeros, the number and the time stamp of
the plane, two zeros, a number that is 3, 2 or 1 for the Front, Top and Right Plane and 0 for any other, 1, and zeros.
"""
from __future__ import annotations

from struct import unpack_from

_NORMALS = {1: (1.0, 0.0, 0.0), 2: (0.0, 1.0, 0.0), 3: (0.0, 0.0, 1.0)}


def _named(payload: bytes, start: int, end: int, planes: dict[int, str]) -> set[tuple[str, int]]:
    """(name, which) of every plane that the record in this range refers to in that way."""
    found = set()
    for at in range(start + 14, end - 24):
        if any(payload[at - 14:at - 4]) or payload[at - 2:at] != b"\0\0" or payload[at + 8:at + 10] != b"\0\0" \
                or any(payload[at + 18:at + 22]):
            continue
        number, stamp = unpack_from("<2I", payload, at)
        which, one = unpack_from("<2I", payload, at + 10)
        if number in planes and 0x30000000 < stamp < 0x80000000 and which < 4 and one == 1:
            found.add((planes[number], which))
    return found


def annotate_named_planes(tree: dict, payload: bytes, names: list) -> None:
    """Gives a Mirror its "named_plane" {"name", "normal"}, where the file names one plane; normal is None for a plane that
    isn't one of the three of the origin."""
    items = {item["name"]: item for item in tree["features"]}
    owners = sorted((name for name in names if name.object_id is not None), key=lambda name: name.offset)
    planes = {name.object_id: name.value for name in owners if (items.get(name.value) or {}).get("kind") == "plane"}
    for number, name in enumerate(owners):
        item = items.get(name.value) or {}
        if item.get("type") not in ("MirrorPattern", "MirrorSolid"):
            continue
        end = owners[number + 1].offset if number + 1 < len(owners) else len(payload)
        found = _named(payload, name.offset, end, planes)
        if len(found) == 1:
            (plane, which), = found
            item["named_plane"] = {"name": plane, "normal": _NORMALS.get(which)}
