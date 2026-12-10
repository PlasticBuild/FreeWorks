# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retarget only the measured, generated Sketch/Pad/Sketch/through-all history."""

from pathlib import PureWindowsPath
from struct import pack


_CURRENT = pack("<I", 17000)
_DOCUMENT_TIME = 1795849768
_BOSS_TIME = 1795849771
_CUT_TIME = 1795849772
_TEMPLATE_TIME = 1792477983


def _decl(name):
    encoded = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(encoded)) + encoded


def _wide(name):
    encoded = name.encode("utf-16le")
    return b"\xff\xfe\xff" + bytes((len(encoded) // 2,)) + encoded


def _component(word):
    return (pack("<3H", 0x802b, 2, 0) + bytes(11) + pack("<I", word) + bytes(24)
            + b"\xff" * 16 + bytes(20) + _CURRENT)


def _front_reference(reference, flag):
    return (_component(0) + pack("<II3HB4d", 2, _TEMPLATE_TIME, 0, 3, 0, 0, 0., 0., 0., 1.)
            + bytes(3) + pack("<IiIIIHHI", 4, -1, 0, reference, flag, 0, 0, 0))


def omission_plan(payload, leaf, *, release):
    """Return the ordered generated-stream coordinates for each measured omission."""
    part = PureWindowsPath(leaf)
    width = len(part.stem.encode("utf-16le")) // 2
    if (release not in (15000, 16000) or part.name != leaf or part.suffix.upper() != ".SLDPRT"
            or not 0 < width < 248 or payload[:6] != pack("<IH", 110, 21)
            or len(payload) != 13455 + 4 * width):
        raise ValueError("Expected the generated four-feature history and an earlier release")

    entries = []

    def locate(role, anchor, relative, operand=_CURRENT):
        if payload.count(anchor) != 1 or anchor[relative:relative + 4] != operand:
            raise ValueError(f"Unqualified generated through-cut record for {role}")
        entries.append((payload.index(anchor) + relative, operand, role))

    def component_wrapper(role, marker, identity, stamp, word=0):
        component = _component(word)
        locator = marker + component + pack("<2I", identity, stamp)
        locate(role, locator, len(marker) + len(component) - 4)

    for identity, stamp in ((26, _BOSS_TIME), (32, _BOSS_TIME), (33, _CUT_TIME), (40, _CUT_TIME)):
        marker = _decl("moCompFeature_c") if identity == 26 else pack("<H", 0x8079)
        component_wrapper(f"history component {identity}", marker, identity, stamp)

    component_wrapper("default Front Plane", _decl("moCompRefPlane_c"), 2, _TEMPLATE_TIME)
    component_wrapper("projected Origin", _decl("moCompSketchEntHandle_c"), 5, _TEMPLATE_TIME, 10001)
    reference_version = 2 + len(_component(0)) - 4
    front_alias = pack("<H", 0x80b9)
    locate("Sketch1 Front Plane support", front_alias + _front_reference(106, 1), reference_version)

    default_owner = (_decl("moExtObject_c") + _decl("moCStringHandle_c") + _wide(leaf) + pack("<H", 0x80e5)
                     + _wide(part.stem) + pack("<HBI", 2, 0, _DOCUMENT_TIME)
                     + _wide("") * 3 + bytes(18) + _wide("Default") + bytes(16))
    locate("Pad chooser Default owner", default_owner + pack("<2I", 32, _BOSS_TIME),
           len(default_owner) - 16, bytes(4))

    dimension = _decl("moFeatureDimHandle_c") + bytes(42) + b"\xff" * 16 + bytes(20)
    locate("Pad distance component", dimension + _CURRENT + bytes(15) + pack("<i", -1), len(dimension))
    locate("Sketch2 Front Plane support", front_alias + _front_reference(104, 11), reference_version)

    solid = (_decl("moCompSolidBody_c") + pack("<3H", 0x802b, 2, 0) + bytes(3)
             + pack("<2I", 101, 101) + bytes(28) + b"\xff" * 16 + bytes(20))
    locate("Pocket upstream solid body", solid + _CURRENT + pack("<H2I", 0x80dd, 1, 0), len(solid))

    if release == 15000:
        origin_end = pack("<3iII", -12345, -12345, -12345, 0, 17000) + bytes(12)
        locate("projected Origin terminal sentinel", origin_end + pack("<iH", -1, 0) + _decl("moPointBackedUpData_c"),
               len(origin_end), b"\xff" * 4)

        pad_start = _decl("moFromEndSpec_c") + pack("<5I", 0, 0xb660cff2, 0, 0x42f4d989, 0x05a33420)
        locate("Pad start-spec reserved word", pad_start + bytes(12) + pack("<iH", -1, 0x80bc) + pack("<H", 0x8004)
               + _wide("Sketch2"), len(pad_start) + 8, bytes(4))

        cut_start = pack("<H6I", 0x8104, 0, 0, 0, 0x42e4bb9e, 0x005fea90, 0x2799ee40)
        cut_end = cut_start + pack("<4I", 0, 0, 1, 0)
        if not payload.endswith(cut_end):
            raise ValueError("Unqualified generated through-cut Pocket start/extent tail")
        locate("Pocket start-spec trailing word", cut_end, len(cut_start) - 4, pack("<I", 0x2799ee40))

    entries.sort()
    if any(left[0] + 4 > right[0] for left, right in zip(entries, entries[1:])):
        raise ValueError("Overlapping generated through-cut omissions")
    return tuple(entries)


def retarget(payload: bytes, leaf: str, *, release: int) -> bytes:
    """Emit an earlier RF stream from one qualified generated 17000 history.

    This operates on newly generated history and the serializer's relative model
    leaf. Version-native archives, persistence IDs, and other streams are outside
    this function's contract.
    """
    entries = omission_plan(payload, leaf, release=release)
    result = bytearray(payload)
    for offset, field, _ in reversed(entries):
        assert result[offset:offset + len(field)] == field
        del result[offset:offset + len(field)]
    return bytes(result)
