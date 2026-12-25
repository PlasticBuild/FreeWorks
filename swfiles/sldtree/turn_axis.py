# SPDX-License-Identifier: LGPL-2.1-or-later
"""The line a Revolve or Cut-Revolve turns around, as the file stores it.

The record of the selected line names the sketch and the line, and ends with the line itself in model coordinates:
its length, its start and its direction (7 doubles, metres), right before the end spec of the feature. The end spec
starts with four numbers; the last one is how Direction 1 ends, 0 for Blind and 6 for Mid Plane."""
import math
import re
import struct

__all__ = ["read_turn_axis"]

_LINE = re.compile(
    rb"(?P<sketch>.{4})(?P<stamp>.{4}).[\x80-\xbf](?P<line>..)\xff{4}\x00{4}.{4}\x01\x00{7}.{4}\x00{4}.{4}\x00{4}"
    rb"(?:\xc7\xcf\xff\xff){2,3}\x00{4}.{4}\x00{12}(?:\xff{4})?(?:\x00{4}){1,2}(?P<axis>.{56})\x00"
    rb"(?:\xff\xff\x01\x00\x0e\x00moRevEndSpec_c|.[\x80-\xbf]).{12}(?P<end>.{4}).{12}" + re.escape(struct.pack("<2d", 0.01, 0.01)), re.DOTALL)


def read_turn_axis(payload, start, end):
    """{"sketch_id", "origin", "direction", "length_mm", "mid_plane"} of the feature stored in payload[start:end]; None
    unless exactly one such record is there."""
    found = [hit for hit in _LINE.finditer(payload, start, end) if struct.unpack("<I", hit["stamp"])[0]]
    if len(found) != 1:
        return None
    length, *numbers = struct.unpack("<7d", found[0]["axis"])
    origin, direction = numbers[:3], numbers[3:]
    if (not all(map(math.isfinite, (length, *numbers))) or length <= 0
            or not math.isclose(math.hypot(*direction), 1.0, rel_tol=0, abs_tol=1e-9)):
        return None
    return {"sketch_id": struct.unpack("<I", found[0]["sketch"])[0], "origin": [1000.0 * v for v in origin],
            "direction": direction, "length_mm": 1000.0 * length, "mid_plane": struct.unpack("<I", found[0]["end"])[0] == 6}
