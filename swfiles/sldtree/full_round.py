# SPDX-License-Identifier: LGPL-2.1-or-later
"""The faces of a Full Round Fillet: a Fillet that has no size.

Its record holds one reference for each picked face, in the layout of open_faces.py: a face of one side, one of the other
side and the center face.  In front of them stands the name of the round it makes, and that is the name of the fillet
followed by the name of the face it replaces: the center.
"""
from __future__ import annotations

import struct

from .end_face import _name, _name_at, names_like
from .open_faces import _FACE, _made_by
from .operations import _owner_intervals, _shared_sketch_owners
from .selections import _MARKER


def _chain(payload: bytes, at: int, prefix: bytes) -> tuple | None:
    """((feature, stamp) of each hop, name of the face) for the name that starts here."""
    chain = _name_at(payload, at, prefix)
    return (tuple((hop["source"], hop["identity"]) for hop in chain[:-1]), _name(chain[-1])) if chain else None


def _replaced(payload: bytes, start: int, end: int, prefix: bytes, fillet: int) -> tuple | None:
    """The face whose name stands behind the fillet's own name."""
    own = prefix + struct.pack("<I", fillet)
    at = payload.find(own, start, end)
    while at >= 0:
        found = _chain(payload, at + len(own) + 4, prefix)
        if found is not None:
            return found
        at = payload.find(own, at + 1, end)
    return None


def annotate_full_rounds(tree: dict, payload: bytes, names: list, scalars: list) -> None:
    """Give a Fillet "full_round": {"center": face, "sides": [face, face]} when all three read through and each was made by
    an extrusion. A face is {"feature": the extrusion, "segments", "name", "names": see open_faces.py, "hops": the names of
    the features it was copied by since then, a Shell for an inner wall}."""
    items = {item["name"]: item for item in tree["features"]}
    rounds = {name: item for name, item in items.items()
              if item.get("kind") == "fillet" and not item.get("radius") and not item.get("dimensions")}
    if not rounds or not payload:
        return
    objects = {name.object_id: name.value for name in names if name.object_id is not None}
    owners = _shared_sketch_owners(payload, _owner_intervals(payload, names, {s.name_offset for s in scalars}))
    for owner, end in owners:
        fillet = rounds.pop(owner.value, None)
        if fillet is None:
            continue
        markers, at = [], payload.find(_MARKER, owner.offset, end)
        while at >= 0:
            if payload[at - 8:at - 4] == _FACE:
                markers.append(at)
            at = payload.find(_MARKER, at + 1, end)
        if len(markers) != 3:
            continue
        prefix = payload[markers[0] + 22:markers[0] + 26]
        picked = [_chain(payload, marker + 18, prefix) for marker in markers]
        center = _replaced(payload, owner.offset, markers[0], prefix, owner.object_id)
        if None in picked or picked.count(center) != 1:
            continue
        faces = []
        for hops, name in picked:
            made_by = _made_by(items, items.get(objects.get(name[0])), name)
            if made_by is None or any(objects.get(hop[0]) not in items for hop in hops):
                break
            faces.append({**made_by, "name": name, "names": names_like(payload, prefix, name),
                          "hops": [objects[hop[0]] for hop in hops]})
        else:
            middle = picked.index(center)
            fillet["full_round"] = {"center": faces[middle], "sides": faces[:middle] + faces[middle + 1:]}
