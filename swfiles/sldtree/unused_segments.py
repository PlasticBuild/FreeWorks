"""Curves that a sketch in the file still holds although the sketch does not use them any more.

SOLIDWORKS keeps the full circle beside the arc that Trim made of it, or the line beside the one that replaced it. The
record of such a curve has no number (0) and its mark for the profile is 0 instead of 1. AX-149C Sketch3: its outline has
eight open ends with these curves, and closes without them."""
from __future__ import annotations

from struct import unpack_from

_NEG_ONE_F32 = b"\x00\x00\x80\xbf"


def mark_unused(segment: dict, payload: bytes, offset: int) -> None:
    """Give the segment read from the record at offset the key "unused" when the sketch does not use it."""
    if (offset >= 8 and payload[offset + 31:offset + 35] == _NEG_ONE_F32 and unpack_from("<I", payload, offset - 8)[0] == 0
            and unpack_from("<2H", payload, offset + 27) == (1, 0) and not segment.get("construction")):
        segment["unused"] = True


def as_construction(segments: list[dict]) -> None:
    """Make the unused ones construction geometry. Not earlier: one that lies exactly on a curve in use is merged with
    that one first."""
    for segment in segments:
        if segment.pop("unused", False):
            segment["construction"] = True
