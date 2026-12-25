# SPDX-License-Identifier: LGPL-2.1-or-later
"""How many bodies a cut leaves, and which bosses start a body of their own, as the file has it.

SOLIDWORKS asks which bodies to keep when a cut takes a part into pieces, and the ones that are not kept leave no
feature in the tree.  The record of a cut lists the bodies it makes, a little behind its name: their number, one u32
for each, and a 3.  In 169 parts 616 of 702 features have it, never twice, 157 to 177 bytes behind the name.

In front of that a boss lists the bodies it joins: a 1, their number as u16, their numbers; or only a 0 for the first
boss, for one with Merge result off and for one that touches nothing.  In front of that stands the same kind of list
with what it made itself, so the 0 is not taken for something else."""
from __future__ import annotations

from struct import unpack_from

_FROM, _TO = 150, 190           # bytes behind the name
_MOST = 64                      # bodies


def _bodies(payload: bytes, start: int) -> tuple[int, tuple[int, ...]]:
    """(where, the numbers of the bodies) for the record whose name ends at start; (0, ()) when they are not there
    exactly once."""
    found = []
    for at in range(start + _FROM, min(start + _TO, len(payload) - 12 - 4 * _MOST)):
        count = unpack_from("<I", payload, at)[0]
        if 1 <= count <= _MOST:
            ids = unpack_from(f"<{count}I", payload, at + 4)
            if all(0 < number < 100000 for number in ids) and len(set(ids)) == count \
                    and unpack_from("<I", payload, at + 4 + 4 * count)[0] == 3:
                found.append((at, ids))
    return found[0] if len(found) == 1 else (0, ())


def _joins_nothing(payload: bytes, at: int) -> bool:
    """True when the list of bodies at this place belongs to a boss that joins no other body."""
    if unpack_from("<I", payload, at - 4)[0]:
        return False
    for count in range(1, _MOST + 1):
        one, number = unpack_from("<IH", payload, at - 10 - 4 * count)
        if one == 1 and number == count:
            return all(0 < made < 100000 for made in unpack_from(f"<{count}I", payload, at - 4 - 4 * count))
    return False


def _records(tree: dict, payload: bytes, names: list):
    """(feature, where its list of bodies is, their numbers) for the bosses and cuts, in their order in the file."""
    items = {item["name"]: item for item in tree["features"]}
    for name in sorted((name for name in names if name.object_id is not None), key=lambda name: name.offset):
        item = items.get(name.value) or {}
        if item.get("operation") in ("cut", "join"):
            yield (item, *_bodies(payload, name.offset + 6 + len(name.value.encode("utf-16-le"))))


def annotate_bodies_made(tree: dict, payload: bytes, names: list) -> None:
    """Gives each cut "bodies_made", the number of bodies it leaves of those it cuts."""
    for item, _at, bodies in _records(tree, payload, names):
        if item["operation"] == "cut" and bodies:
            item["bodies_made"] = len(bodies)


def annotate_own_bodies(tree: dict, payload: bytes, names: list) -> None:
    """In a tree with a Combine, gives a boss that starts a body of its own "merge" False: without a second body there
    would be nothing to combine (AX-122A)."""
    if any(item.get("kind") == "combine_bodies" for item in tree["features"]):
        for number, (item, at, bodies) in enumerate(_records(tree, payload, names)):
            if number and item["operation"] == "join" and item.get("merge") is None and bodies \
                    and _joins_nothing(payload, at):
                item["merge"] = False
