# SPDX-License-Identifier: LGPL-2.1-or-later
"""Draft while extruding, read from the feature's own angle dimensions (2025 files).

A drafted Boss-Extrude or Cut-Extrude lists its draft as an angle dimension after the depths (older files
too: weldarm Extrude5 D3 = 11 deg, base plate Cut-Extrude4 D3 = 30 deg; FW_DRAFT_ANY_VERSION=0 keeps 2025+ only):
D3 for the first direction and D4 for the second. A feature without draft lists neither. The
inward or outward sense is not decoded, so the rebuilder tries both and keeps the one that
matches the stored solid.
"""

from __future__ import annotations

import math
import os
import re

FIRST_2025 = 18000
_DEGREES = re.compile(r"^\s*(-?\d+(?:\.\d+)?)\s*°\s*$")


def _angle(item: dict, name: str) -> float | None:
    """The dimension's angle in degrees, when it is an angle dimension with a usable value."""
    rows = [d for d in item.get("dimensions", ()) if d.get("name") == f"{name}@{item['name']}"]
    if len(rows) != 1:
        return None
    row = rows[0]
    match = _DEGREES.match(str(row.get("text", "")))
    if match is None:
        return None
    degrees = float(match.group(1))
    system = row.get("system_value")
    if system is not None and abs(math.degrees(system) - degrees) > 1e-6 * max(1.0, abs(degrees)):
        return None             # the stored value and the shown text disagree: not trusted
    return degrees if 0.0 < degrees < 90.0 else None


def annotate(tree: dict, version: int | None) -> None:
    """Sets item["draft"] (and "draft2" for a second direction) in degrees on 2025+ extrusions."""
    if (version is None or version < FIRST_2025) and os.environ.get("FW_DRAFT_ANY_VERSION", "1") == "0":
        return
    for item in tree.get("features", ()):
        if item.get("kind") != "extrude" or item.get("type") not in ("Extrusion", "Cut") or item.get("thin"):
            continue
        first = _angle(item, "D3")
        if first is None:
            continue
        item["draft"] = first
        if item.get("both_directions"):
            second = _angle(item, "D4")
            if second is not None:
                item["draft2"] = second


__all__ = ["annotate"]
