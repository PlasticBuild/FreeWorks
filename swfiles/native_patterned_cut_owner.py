# SPDX-License-Identifier: LGPL-2.1-or-later
"""Repair the known self-reference timestamp of earlier authored patterned parts."""

from struct import pack, unpack_from

from .native_nested_copy_refs import _path, _wide


MANAGER = "Contents/CMgr"
_CYLINDER_TIME = 1795852175
_PATTERNED_TIME = 1795849768
_OWNER = pack("<3H", 0xffff, 1, 13) + b"moExtObject_c" + pack("<3H", 0xffff, 1, 17) + b"moCStringHandle_c"


def _owner(payload, alias):
    if payload.count(_OWNER) != 1:
        return None
    start = payload.index(_OWNER) + len(_OWNER)
    try:
        text, end = _wide(payload, start)
        title, stop = _wide(payload, end + 2)
        path = _path(text, allow_relative_leaf=True)
    except ValueError:
        return None
    if (payload[end:end + 2] != pack("<H", alias) or payload[stop:stop + 3] != b"\x02\x00\x00"
            or stop + 7 > len(payload) or title != path.stem or path.suffix.casefold() != ".sldprt"):
        return None
    return path, payload[start:end], stop + 3


def legacy_owner_replacement(manager, header):
    """Require the agreeing header and stock-added secondary owner before editing."""
    primary = _owner(manager, 0x8010)
    if primary is None or unpack_from("<I", manager, primary[2])[0] != _CYLINDER_TIME:
        return None
    canonical = _owner(header, 0x8053)
    if canonical is None or not canonical[0].is_absolute() or unpack_from("<I", header, canonical[2])[0] != _PATTERNED_TIME:
        return None
    model, _, offset = primary
    path, path_token, _ = canonical
    if model.name.casefold() != path.name.casefold() or (model.is_absolute() and model != path):
        return None
    secondary = pack("<2H", 0x800e, 0x8010) + path_token + pack("<HHBI", 0x12, 2, 0, _PATTERNED_TIME)
    if manager.count(secondary, offset + 4) != 1:
        return None
    return manager[:offset] + pack("<I", _PATTERNED_TIME) + manager[offset + 4:]
