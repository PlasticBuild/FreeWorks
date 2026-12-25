# SPDX-License-Identifier: LGPL-2.1-or-later
"""The second and later Mirrors of a part.

Only the first feature of a class names its class in the file, and the feature tree calls every kind of Mirror "Mirror".
So a later Mirror had no known kind and was left out.  Where the file names one Mirror class only, all of them are of it.
"""
from __future__ import annotations

from .archive import read_classes
from .operations import _mirror_plane_frame, _mirror_plane_parent, _owner_intervals

_KINDS = {"moMirrorPattern_c": "MirrorPattern", "moMirrorSolid_c": "MirrorSolid"}


def add_later_mirrors(payload: bytes, names: list, raw: list[dict], operations: dict, scalars: list) -> None:
    """Gives the operations of those Mirrors their "native_type" and their plane, as the first one has."""
    declared = [(at, name) for at, name in read_classes(payload) if name in _KINDS]
    if len(declared) != 1:
        return
    (first, class_name), = declared
    mirrors = {(row["source_id"], row["name"]) for row in raw if row.get("kind") == "Mirror"}
    for name, end in _owner_intervals(payload, names, {scalar.name_offset for scalar in scalars}):
        if (name.object_id, name.value) not in mirrors or name.offset < first:
            continue
        operation = operations.setdefault(name.offset, {})
        if "native_type" in operation:
            continue
        operation["native_type"] = _KINDS[class_name]
        plane = _mirror_plane_parent(payload, name.offset, end, names)
        frame = None if plane is not None else _mirror_plane_frame(payload, name.offset, end)
        if plane is not None:
            operation["plane_parent"] = plane
        elif frame is not None:
            operation["mirror_plane"] = frame
