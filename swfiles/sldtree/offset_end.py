"""Extrusion end "Offset From Surface" (end condition 5): the evaluated end kept after the face reference.

Behind the picked face SOLIDWORKS writes, for one direction,

    ffffffff | -1.0 | 1.0 | 1.0 | -1.0 | u32 0 | u32 id | u32 id | 01 00 00 | length | 13 u32 flags

``length`` (m) is the shortest distance from the profile to the end face. Flag 4 is Translate surface (the only
flag that differs between two SOLIDWORKS saves of one part with just that box changed). Flag 7 is Reverse
offset: with it set the length is the distance to the face plus the offset, without it minus the offset.

The reference before it is a holder object, a component object and what was picked. A picked face, edge or vertex
keeps the pair 1e100, 1e100 at a fixed place behind the component; a reference plane has no such pair (all
moCompRefPlane_c records of 240 saved parts, against all moCompFace_c records). Only then is the end on a face.
"""
from __future__ import annotations

import math
import struct

_LEAD = b"\xff" * 4 + struct.pack("<4d", -1.0, 1.0, 1.0, -1.0) + b"\0" * 4
_IDS = 8
_FLAGS = 13
_TRANSLATE, _REVERSE = 4, 7
_MAX_LENGTH_M = 1000.0
_PICKED = struct.pack("<2d", 1e100, 1e100)
_DECLARED = b"\xff\xff\x01\x00"
_FACE = _DECLARED + b"\x0c\x00moCompFace_c"
_FACE_REF = _DECLARED + b"\x0b\x00moFaceRef_c"
_TO_PICKED = 108                # from the component's class number to the pair, when moFaceRef_c is a number too


def _class_number(payload: bytes, at: int) -> bool:
    return 0x8000 < struct.unpack_from("<H", payload, at)[0] < 0xFFFF


def _on_face(payload: bytes, anchor: int, stop: int) -> bool:
    """True when the one reference in payload[anchor:stop] is a picked face, not a reference plane."""
    pair = payload.find(_PICKED, anchor, stop)
    if pair < 0 or payload.find(_PICKED, pair + 1, stop) >= 0:
        return False
    named = payload.rfind(_FACE_REF, anchor, pair)
    component = pair - _TO_PICKED - (len(_FACE_REF) - 2 if named >= 0 else 0)
    if component - 4 < anchor or not _class_number(payload, component) or payload[component + 2:component + 4] != b"\2\0":
        return False
    # what was picked is declared by name the first time, a class number after that (an end has no edge or vertex)
    return payload.startswith(_FACE, component - len(_FACE)) or _class_number(payload, component - 2)


def read_offset_end(payload: bytes, anchor: int, owner_end: int) -> dict[str, object] | None:
    """The evaluated length, the two check boxes and whether a face was picked, or None unless exactly one whole record is there."""
    found = []
    at = payload.find(_LEAD, anchor, owner_end)
    while at >= 0:
        body = at + len(_LEAD) + _IDS
        stop = body + 3 + 8 + 4 * _FLAGS
        if stop <= owner_end and payload[body:body + 3] == b"\x01\x00\x00":
            length = struct.unpack_from("<d", payload, body + 3)[0]
            flags = struct.unpack_from("<%dI" % _FLAGS, payload, body + 11)
            if math.isfinite(length) and 0.0 < length < _MAX_LENGTH_M and all(flag in (0, 1) for flag in flags):
                found.append((length, flags, _on_face(payload, anchor, at)))
        at = payload.find(_LEAD, at + 1, owner_end)
    if len(found) != 1:
        return None
    length, flags, on_face = found[0]
    return {
        "end_on_face": on_face,
        "end_length": length * 1000.0,
        "translate_surface": flags[_TRANSLATE] == 1,
        "reverse_offset": flags[_REVERSE] == 1,
    }
