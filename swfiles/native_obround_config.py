# SPDX-License-Identifier: LGPL-2.1-or-later
"""Keep the two SOLIDWORKS 2024 obround configuration sections framed on Save As."""
from struct import pack, unpack_from

from .native_body_position import require
from .native_corner_mirror_labels import _string
from .sldtree.archive import read_classes


_SECOND_PROLOGUE = bytes.fromhex("0000000000006500000001000000")


def _layout(data):
    classes = read_classes(data)
    names = [pos for pos, kind in classes if kind == "moNodeName_c"]
    atoms = [pos for pos, kind in classes if kind == "moAtom_c"]
    require(classes[:2] == [(0, "moPart_c"), (26, "moNodeName_c")] and
            names == [26] and len(atoms) == 1, "Unrecognized obround configuration owners")
    title_start = names[0] + 6 + len("moNodeName_c")
    title, title_end = _string(data, title_start)
    boundary = atoms[0] - len(_SECOND_PROLOGUE) - 4
    require(title and title_end <= boundary and data[boundary+4:atoms[0]] == _SECOND_PROLOGUE and
            unpack_from("<I", data, boundary)[0] == len(data)-boundary-4,
            "The second native obround configuration section is incomplete")
    return title, title_start, title_end, boundary


def reframe_title(original, renamed):
    """Return the original internal model name and the configuration with its new length.

    Early FreeWorks files kept the previous title's length. Recognize that case
    using the second section's independent typed boundary and byte count.
    """
    name, start, end, boundary = _layout(original)
    _, new_start, new_end, new_boundary = _layout(renamed)
    stored_boundary = 18 + unpack_from("<I", original, 14)[0]
    delta = stored_boundary - boundary
    prior_title_bytes = (end - start - 4) + delta
    require(delta % 2 == 0 and 2 <= prior_title_bytes <= 508 and
            start == new_start and original[:start] == renamed[:start] and original[end:] == renamed[new_end:],
            "The native configuration changed beyond its model title")
    return name, renamed[:14] + pack("<I", new_boundary-18) + renamed[18:]

