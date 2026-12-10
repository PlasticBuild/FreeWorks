# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the 15000 cylinder ResolvedFeatures stream without native CAD inputs."""

from dataclasses import dataclass
from pathlib import PureWindowsPath
from struct import pack


ZERO_NAME = b"\xff\xfe\xff\x00"


@dataclass(frozen=True)
class Omission:
    role: str
    offset: int
    field: bytes


def _declare(name):
    encoded = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(encoded)) + encoded


def _wide(value):
    encoded = value.encode("utf-16-le")
    return b"\xff\xfe\xff" + bytes((len(encoded) // 2,)) + encoded


def _unique(payload, marker, role):
    if payload.count(marker) != 1:
        raise ValueError(f"Expected one qualified cylinder {role}")
    return payload.index(marker)


def layout_omissions(payload):
    """Locate the three measured fields inside their declared 16000 owners."""
    projected = _declare("moCompSketchEntHandle_c")
    backup = _declare("moPointBackedUpData_c")
    favorite = _declare("moFavoriteHandle_c")
    region = _declare("moSketchRegion_c")
    end_declaration = _declare("moFromEndSpec_c")
    projected_at = _unique(payload, projected, "projected sketch handle")
    backup_at = _unique(payload, backup, "backed-up projected point")
    favorite_at = _unique(payload, favorite, "radius favorite settings")
    region_at = _unique(payload, region, "sketch region")
    end_at = _unique(payload, end_declaration, "Pad start specification")
    if not projected_at < backup_at < favorite_at < region_at < end_at:
        raise ValueError("The cylinder history owners are out of order")

    # The origin handle's fallback follows its three reserved coordinate integers and
    # the 17000 provenance word. The declaration immediately after it remains intact.
    fallback = pack("<3iII12xiH", -12345, -12345, -12345, 0, 17000, -1, 0)
    projected_end = payload[projected_at:backup_at]
    if projected_end.count(fallback) != 1 or not projected_end.endswith(fallback):
        raise ValueError("Unexpected projected Origin fallback record")
    first = backup_at - 6

    # This counted empty string owns a 30-byte zero run before the radial setting
    # integers. The exact position inside the uniform run is indistinguishable.
    flags = pack("<2H4I", 2, 1, 2, 4, 1, 2)
    radial_settings = ZERO_NAME + bytes(30) + flags
    radius_at = _unique(payload[favorite_at:region_at], radial_settings, "radial favorite padding") + favorite_at
    second = radius_at + len(ZERO_NAME) + 26

    # A generated 16000 one-way Pad starts on its sketch plane. The first six
    # scalars after the tail declaration precede the exact 12-byte zero group.
    start_after = (end_declaration + pack("<5I", 0, 0xb660cff2, 0, 0x42f4d989, 0x060a9ee0)
                   + bytes(12) + pack("<i2H", -1, 0, 0))
    if payload[end_at:] != start_after:
        raise ValueError("Unexpected Pad start specification tail")
    third = len(payload) - 12
    return (
        Omission("projected Origin dimension fallback", first, pack("<i", -1)),
        Omission("radial Favorite setting padding", second, bytes(4)),
        Omission("Pad start specification padding", third, bytes(4)),
    )


def retarget_resolved_features(payload, leaf):
    """Reframe the exact generated 16000 cylinder history to the measured 15000 widths."""
    part = PureWindowsPath(leaf)
    title = part.stem
    width = len(title.encode("utf-16-le")) // 2
    if leaf != part.name or part.suffix.casefold() != ".sldprt" or not 0 < width < 248:
        raise ValueError("Expected the generated relative cylinder filename")
    owner = (_declare("moExtObject_c") + _declare("moCStringHandle_c") + _wide(title + ".SLDPRT")
             + pack("<H", 0x80ed) + _wide(title))
    if (payload[:6] != pack("<IH", 110, 19) or len(payload) != 12492 + 4 * (width - 7)
            or payload.count(owner) != 1):
        raise ValueError("Expected a generated compact 16000 Sketch and Pad history")
    edits = layout_omissions(payload)
    output = bytearray(payload)
    for edit in reversed(edits):
        start, end = edit.offset, edit.offset + len(edit.field)
        if output[start:end] != edit.field:
            raise ValueError(f"Unexpected field value for {edit.role}")
        del output[start:end]
    return bytes(output)

