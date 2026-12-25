# SPDX-License-Identifier: LGPL-2.1-or-later
"""Which face of which feature a name means, for the faces that are gone from the stored body.

The number in a name is that of the face within the extrusion or revolve that made it (open_faces.py): 1 for the end of
Direction 1 and 0 for the other end, or the number of the sketch segment that a side stands on.  An end and a side can
have the same number, and only the class of the name tells them apart.  Names are found in the whole file, so a class
gives itself away: the ends have nothing but 0 and 1, the sides count from 1.
"""
from __future__ import annotations

from .end_face import _name_at, all_names
from .open_faces import sketch_of
from .selections import _MARKER


def _classes(names: set[tuple]) -> dict[int, str]:
    """{class: "end" or "side"} for the classes that tell; names: those of extrusions and revolves only."""
    numbers: dict[int, set[int]] = {}
    faces: dict[tuple, set[int]] = {}
    for name in names:
        numbers.setdefault(name[3], set()).add(name[2])
        faces.setdefault(name[:3], set()).add(name[3])
    kinds = {}
    for kind, seen in numbers.items():
        if 0 in seen and max(seen) < 2:
            kinds[kind] = "end"
        elif 0 not in seen and max(seen) > 1:
            kinds[kind] = "side"
    for classes in faces.values():      # one face has one name: beside a side with this number it is the end, and so on
        unknown = [kind for kind in classes if kind not in kinds]
        if len(classes) == 2 and len(unknown) == 1 and numbers[unknown[0]] == {1}:
            other = next(kind for kind in classes if kind != unknown[0])
            kinds[unknown[0]] = "end" if kinds[other] == "side" else "side"
    return kinds


def annotate_named_faces(tree: dict, payload: bytes, names: list) -> None:
    """tree["named_faces"] = {"makers": {feature: {"feature": its name, "segments": {number: index in its sketch}}},
    "classes": {class: "end" or "side"}, "mirrors": {feature: the name of the Mirror}, "lofts": {feature: the name of the
    Loft}}, when a Fillet or Chamfer names its edges."""
    if not any(item.get("edge_paths") for item in tree["features"]):
        return
    marker = payload.find(_MARKER)
    while marker >= 0 and _name_at(payload, marker + 18, payload[marker + 22:marker + 26]) is None:
        marker = payload.find(_MARKER, marker + 1)      # a reference to something else than a face or an edge
    if marker < 0:
        return
    items = {item["name"]: item for item in tree["features"]}
    makers = {}
    for name in names:
        item = items.get(name.value) if name.object_id is not None else None
        if item is None or item.get("kind") not in ("extrude", "revolve"):
            continue
        sketch = sketch_of(items, item)
        numbers: dict[int, list[int]] = {}
        for segment in sketch.get("segments", ()):
            for number in {segment.get("native_id"), *segment.get("native_twins", ())} - {None}:
                numbers.setdefault(number, []).append(segment["index"])
        makers[name.object_id] = {"feature": item["name"],
                                  "segments": {number: found[0] for number, found in numbers.items() if len(found) == 1}}
    named = {name for name in all_names(payload, payload[marker + 22:marker + 26]) if name[0] in makers}
    tree["named_faces"] = {"makers": makers, "classes": _classes(named),
                           "mirrors": {name.object_id: name.value for name in names if name.object_id is not None
                                       and (items.get(name.value) or {}).get("type") == "MirrorPattern"},
                           "lofts": {name.object_id: name.value for name in names if name.object_id is not None
                                     and (items.get(name.value) or {}).get("kind") == "loft"}}
