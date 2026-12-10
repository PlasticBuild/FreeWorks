"""Author the measured child-view placement block using the Front definition."""

from math import isfinite
from struct import pack, pack_into

from .detail_history import FRONT_AGGREGATE, require, wide


LENGTH = 478
STATE = wide("<Default>_Display State 1")


def author_child_transform(front, *, xy, outline, model_outline, references):
    """Carry over the compatible Front view fields and write the child state."""
    x, y = xy
    require(len(outline) == len(model_outline) == 4 and all(isfinite(v) for v in (*xy, *outline, *model_outline)),
            "Invalid Detail placement or outline")
    require(0 < outline[0] < model_outline[0] < model_outline[2] < outline[2] < .297
            and 0 < outline[1] < model_outline[1] < model_outline[3] < outline[3] < .210,
            "The Detail outlines do not lie inside the sheet")
    require(len(references) == 5 and all(0 < value < 0x8000 for value in references),
            "Invalid native Detail view references")

    front_x, front_y = FRONT_AGGREGATE[:2]
    transform = pack("<4d", front_x, front_y, -.015, 2.)
    require(front.count(transform) == 1, "Expected a single Front transform")
    origin = front.index(transform)
    template = front[origin:origin + 480]
    require(len(template) == 480 and template.startswith(STATE, 207)
            and template[165:197] == pack("<4d", front_x, front_y, 0., 2.)
            and template[427:431] == pack("<I", 1), "Unexpected native Front state layout")

    before_state = bytearray(template[:297])
    pack_into("<4d", before_state, 0, x, y, -.03, 4.)
    pack_into("<8d", before_state, 101, *outline, *model_outline)
    pack_into("<4d", before_state, 165, x, y, 0., 4.)
    for offset, value in zip((267, 271, 273), references[:3], strict=True):
        pack_into("<H", before_state, offset, value)
    pack_into("<I", before_state, 281, 1)
    folder, label = references[3:]
    child_state = pack("<5H4dIB", folder, 0, 1, label, 0, .0015, .0015, .0015, .0015, 2216, 20)
    result = bytes(before_state) + child_state + template[342:427] + template[431:]
    require(len(result) == LENGTH, "Unexpected Detail transform length")
    return result
