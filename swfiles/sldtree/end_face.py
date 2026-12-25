"""The face an extrusion ends at (Up To Surface, Offset From Surface), by the name the file gives it.

A picked face is stored as a list of names behind a 16-byte marker: first the face itself, then the faces beside it.
A name is a chain of components, each

    u16 class of the name | 00 00 | 4 bytes that are the same in the whole file | u32 feature | u32 stamp

and the last one ends in a u32 number of the face within that feature.  The faces of the stored Parasolid body carry
the same (feature, stamp, number) as their attribute FACE_ID_2001.  An end face and a side of one extrusion can share
all three; only the class of the name tells them apart, so more names of the classes in question are returned too.
"""
from __future__ import annotations

import struct

from .selections import _MARKER, _component

_LONGEST_CHAIN = 8


def _name_at(payload: bytes, at: int, prefix: bytes) -> list[dict] | None:
    chain = []
    while len(chain) < _LONGEST_CHAIN:
        component = _component(payload, at, 16)
        if component is None or not component["signature"].startswith(prefix.hex()) \
                or not component["source"] or not component["identity"]:
            break
        chain.append(component)
        at += 16
    if not chain or at + 4 > len(payload):
        return None
    chain[-1]["local_id"] = struct.unpack_from("<I", payload, at)[0]
    return chain


def _name(component: dict) -> tuple[int, int, int, int]:
    return component["source"], component["identity"], component["local_id"], component["instance"]


def read_end_face(payload: bytes, anchor: int, owner_end: int) -> dict[str, object] | None:
    """{"name", "holders", "names"} of the one face named in payload[anchor:owner_end], or None.

    name: (feature, stamp, number, class); holders: the features of the components before the last one; names: every
    name in the file whose class goes with this feature, stamp and number."""
    marker = payload.find(_MARKER, anchor, owner_end)
    if marker < 0 or payload.find(_MARKER, marker + 1, owner_end) >= 0:
        return None
    prefix = payload[marker + 22:marker + 26]
    chain = _name_at(payload, marker + 18, prefix)
    if chain is None or marker + 18 + 16 * len(chain) + 4 > owner_end:
        return None
    name = _name(chain[-1])
    return {"name": name, "holders": [component["source"] for component in chain[:-1]],
            "names": names_like(payload, prefix, name)}


def all_names(payload: bytes, prefix: bytes) -> set[tuple]:
    """Every name of one component in the file."""
    names, at = set(), payload.find(prefix, 4)
    while at >= 0:
        chain = _name_at(payload, at - 4, prefix)
        if chain is not None and len(chain) == 1:
            names.add(_name(chain[0]))
        at = payload.find(prefix, at + 1)
    return names


def of_class(names: set[tuple], name: tuple) -> list[tuple]:
    """Those of names whose class goes with the feature, stamp and number of name, and name itself."""
    names = names | {name}
    classes = {other[3] for other in names if other[:3] == name[:3]}
    return sorted(other for other in names if other[3] in classes)


def names_like(payload: bytes, prefix: bytes, name: tuple) -> list[tuple]:
    """Every name in the file whose class goes with the feature, stamp and number of name."""
    return of_class(all_names(payload, prefix), name)
