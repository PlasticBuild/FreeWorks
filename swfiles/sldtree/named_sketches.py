# SPDX-License-Identifier: LGPL-2.1-or-later
"""The sketches that a Loft or a Sweep names.

The feature tree of older files gives only one of them as the parent, and a Loft or Sweep then had no second profile or
no path.  The record of the feature refers to each: twelve zeros, a class (or nothing), the number and the time stamp of
the sketch, 0 or 1, and zeros.  A Loft names its profiles in their order and the guide curves behind them, a Sweep first the
profile and then the path.  It refers to the sketch of its guide curves once for each curve.  A sketch that an earlier
feature used too stands under another name there, "Sketch1<3>".
"""
from __future__ import annotations

import re
from struct import unpack_from

_ENDS = 1e-3        # mm


def _named(payload: bytes, start: int, end: int, sketches: dict[int, str]) -> list[str]:
    """The names of the sketches that the record in this range refers to, as often as it does, in the order of the file."""
    found: dict[str, int] = {}
    used = []
    for at in range(start + 16, end - 16):
        if any(payload[at - 16:at - 4]) or payload[at - 2:at] != b"\0\0" or any(payload[at + 9:at + 16]):
            continue
        number, stamp, flag = unpack_from("<3I", payload, at)
        if number in sketches and 0x30000000 < stamp < 0x80000000 and flag < 2:
            if found.setdefault(sketches[number], stamp) != stamp:
                return []           # not the same thing each time: this isn't what it looks like
            used.append(sketches[number])
    return used


def _again(name: str) -> str:
    """The sketch that a name like "Sketch1<3>" stands for."""
    return re.sub(r"<\d+>$", "", name)


def _loft_sketches(items: dict, owners: list, number: int, payload: bytes, known: dict[int, str]) -> list[str]:
    """The sketches that the record of this Loft refers to. The other names of a sketch stand within the record."""
    after = [name.offset for name in owners[number + 1:] if _again(name.value) == name.value]
    known = dict(known)
    for name in owners:
        if _again(name.value) != name.value and (items.get(_again(name.value)) or {}).get("sketch"):
            known[name.object_id] = name.value
    return _named(payload, owners[number].offset, after[0] if after else len(payload), known)


def _loft(item: dict, items: dict, used: list[str]) -> bool:
    """Gives a Loft its "loft_profiles" and, along guide curves, "loft_guides", [[sketch, how many of its curves], ...]."""
    order = list(dict.fromkeys(used))
    closed = [_closed(items[_again(name)]["sketch"]) for name in order]
    count = closed.index(False) if False in closed else len(closed)
    if item.get("native_loft_profiles") or any(closed[count:]):
        return False
    if len(order) == count == 1 and any(_again(name) != name for name in item.get("loft_profiles") or ()):
        # it was taken for a loft from a sketch used again, but names only one sketch: the other end is a face of the body
        item["loft_profiles"], item["loft_face_profile"] = order, True
        item.pop("loft_profile_candidates", None)
        return False
    if count < 2 or len(order) > count and count != 2:
        return False
    item["loft_profiles"] = order[:count]
    if len(order) > count:
        item["loft_guides"] = [[_again(name), used.count(name)] for name in order[count:]]
    return True


def _closed(sketch: dict) -> bool:
    """True when every end of the sketch's lines and arcs meets just one other."""
    ends = []
    for segment in sketch.get("segments") or ():
        if segment.get("construction"):
            continue
        start, end = segment.get("start"), segment.get("end")
        if start is None or end is None:
            if segment.get("kind") in ("circle", "ellipse"):
                continue
            return False
        if segment.get("kind") != "line" and max(abs(a - b) for a, b in zip(start, end)) < _ENDS:
            continue                # a full circle
        ends += [start, end]
    return all(sum(max(abs(a - b) for a, b in zip(one, other)) < _ENDS for other in ends) == 2 for one in ends)


def annotate_named_sketches(tree: dict, payload: bytes, names: list, raw: list[dict]) -> None:
    """Gives a Loft its "loft_profiles" and a Sweep its "sweep_sketches" [profile, path], where the file names them."""
    items = {item["name"]: item for item in tree["features"]}
    cuts = {row.get("name") for row in raw if str(row.get("kind") or "").lower().startswith("cut")}
    owners = sorted((name for name in names if name.object_id is not None), key=lambda name: name.offset)
    sketches = {name.object_id: name.value for name in owners
                if (items.get(name.value) or {}).get("sketch") and name.object_id > 5}
    for number, name in enumerate(owners):
        item = items.get(name.value) or {}
        if item.get("kind") not in ("loft", "sweep"):
            continue
        if item["kind"] == "sweep":
            end = owners[number + 1].offset if number + 1 < len(owners) else len(payload)
            used = list(dict.fromkeys(_named(payload, name.offset, end, sketches)))
            if len(used) == 2 and _closed(items[used[0]]["sketch"]):
                item["sweep_sketches"] = used
                if item.get("type") not in ("Sweep", "SweepCut"):
                    item["type"] = "SweepCut" if item["name"] in cuts else "Sweep"
            continue
        if not _loft(item, items, _loft_sketches(items, owners, number, payload, sketches)):
            continue
        if item.get("type") not in ("Blend", "BlendCut"):
            item["type"] = "BlendCut" if item["name"] in cuts else "Blend"
        item.pop("loft_profile_candidates", None)
        item.pop("loft_face_profile", None)
