# SPDX-License-Identifier: LGPL-2.1-or-later
"""An extrusion whose guessed profile sketch is open takes the one closed sketch left unused.

robotlink1 (SOLIDWORKS 2024 sample): ResolvedFeatures gives Extrude1 no profile reference, so its
profile is guessed as the last sketch before it (Sketch5, one open layout line on Top Plane). The
stored solid is Sketch2's closed outline on Front Plane, 20 mm mid-plane. A solid (not thin)
Extrusion or Cut whose first parent sketch has solid curves that close no loop takes, instead, the
one earlier sketch that is closed and that no feature uses; with none or more than one, nothing
changes.
"""

from __future__ import annotations

from collections import Counter

_KINDS = ("Extrusion", "Cut")


def _closed(segments) -> bool:
    solid = [segment for segment in segments or () if not segment.get("construction")]
    if not solid:
        return False
    if any(segment.get("full_circle") for segment in solid):
        return True
    ends = Counter()
    for segment in solid:
        for key in ("start", "end"):
            point = segment.get(key)
            if not point:
                return False
            ends[(round(point[0], 3), round(point[1], 3))] += 1
    return all(count % 2 == 0 for count in ends.values())


def annotate(tree: dict) -> list[str]:
    features = tree.get("features") or []
    by_name = {feature.get("name"): feature for feature in features}
    used = Counter(parent for feature in features for parent in feature.get("parents") or ())
    changed = []
    for index, feature in enumerate(features):
        if feature.get("type") not in _KINDS or not feature.get("parents"):
            continue
        first = feature["parents"][0]
        sketch = by_name.get(first)
        if not sketch or sketch.get("type") != "ProfileFeature":
            continue
        segments = (sketch.get("sketch") or {}).get("segments")
        if not segments or _closed(segments):
            continue
        spare = [candidate for candidate in features[:index]
                 if candidate.get("type") == "ProfileFeature" and not used[candidate.get("name")]
                 and _closed((candidate.get("sketch") or {}).get("segments"))]
        if len(spare) != 1:
            continue
        name = spare[0]["name"]
        feature["parents"][0] = name
        used[first] -= 1
        used[name] += 1
        feature["open_profile_replaced"] = first
        changed.append(feature["name"])
    return changed


__all__ = ["annotate"]
