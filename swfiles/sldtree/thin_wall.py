# SPDX-License-Identifier: LGPL-2.1-or-later
"""The wall of a thin extrusion or cut (moBossThin_c, moCutThin_c, moExtruThin_c).

D5 is the thickness. Behind its value the record keeps the two model points it is drawn between: from the profile to the
other side of the wall, or from one side to the other when the profile runs along the middle (thin_revolve.py has the
same for a revolve). D6 is the second thickness and has points only when the wall is a two-direction one.
A plain extrusion has no D5, so a later thin feature of a part, whose record does not name its class, is known by it."""
from __future__ import annotations

from math import dist, isclose, isfinite
from struct import unpack_from

OWNERS = {"moBossThin_c": False, "moCutThin_c": True, "moExtruThin_c": False}      # class: whether it is a cut


def _points(payload: bytes, at: int, end: int) -> tuple | None:
    if at + 72 > end:
        return None
    values = [value * 1000.0 for value in unpack_from("<6d", payload, at)]
    return (tuple(values[:3]), tuple(values[3:])) if all(isfinite(value) for value in values) else None


def read_wall(payload: bytes, owner, end: int, names: list, scalars: list) -> dict:
    """{"thickness": mm, "points": (from, to)}; the points only for a wall that they fit, empty without a thickness."""
    labels = {name.offset: name.value for name in names}
    rows: dict[str, list] = {}
    for row in scalars:
        if owner.offset < row.name_offset < end and not row.retired:
            rows.setdefault(labels.get(row.name_offset), []).append(row)
    if len(rows.get("D5", ())) != 1 or rows["D5"][0].value <= 0.0:
        return {}
    found = {"thickness": rows["D5"][0].value * 1000.0}
    first = _points(payload, rows["D5"][0].offset + 31, end)
    second = [_points(payload, row.offset + 31, end) for row in rows.get("D6", ())]
    if (first is not None and isclose(dist(*first), found["thickness"], rel_tol=0.0, abs_tol=1e-6)
            and all(points is not None and dist(*points) == 0.0 for points in second)):
        found["points"] = first
    return found
