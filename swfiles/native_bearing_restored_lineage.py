# SPDX-License-Identifier: LGPL-2.1-or-later
"""Join the original 608 bearing’s restored wall selections to their native graphical owners."""
from dataclasses import dataclass
from hashlib import sha256
from math import hypot, isclose
from struct import pack, unpack_from

from .native_bearing_full_selection import _PRIOR, _source_rows
from .native_full_revolve_history import BOX, CHOOSER, AXIS
from .native_partial_revolve_parameters import require
from .sldtree.archive import read_classes


@dataclass(frozen=True)
class RestoredWalls:
    mark: int
    selectors: tuple
    source_sha256: bytes


_RESTORED_LAYOUT = "c27f92ffb320a43d6907f9058e52d3a05bb6f76f75ae8ad3d53b1516fa33e9fa"


def _graphic_owner(display, handle, row, face, segment):
    caption = f"moFromSktEntSurfIdRep_c,75,{segment}, \n"
    record = (pack("<5I",handle,75,0,face,0) + b"\xff\xfe\xff" +
              bytes((len(caption),)) + caption.encode("utf-16le"))
    require(handle > 0 and display.count(record) == 1, "Restored bearing wall lost its graphical owner")
    at = display.index(record)
    # The graphical use immediately preceding this representative carries a
    # second copy of the selector, a row ordinal, and a shared graphics revision.
    use = at-392
    require(use >= 10 and display[at-10:at] == pack("<IIH",1,0xffffffff,0)
            and display.count(pack("<I",handle)) == 2 and unpack_from("<I",display,use)[0] == handle,
            "Unresolved native bearing wall selector")
    index, active, revision = unpack_from("<2IH",display,use-10)
    require((index,active) == (row,1) and revision > 0, "Unexpected native bearing graphical use")
    return revision


def restored_walls(history, display, angle_owner, *, partition=None):
    """Corroborate the restored chooser with both graphical or native physical wall owners."""
    declarations = read_classes(history)
    turns = [i for i,k in declarations if k == "moRevolution_c"]
    require(len(turns) == 1, "A restored bearing must have one Revolution")
    slots = [(i,k) for i,k in declarations if turns[0] < i < angle_owner.end_spec and k in (CHOOSER,BOX,AXIS)]
    require([k for _,k in slots] == [CHOOSER,BOX,AXIS], "Missing native bearing selection ancestry")
    chooser, begin, end = (i for i,_ in slots)
    box = history[begin:end]
    known = sha256(box).hexdigest() in _PRIOR
    selectors = tuple(unpack_from("<I",history,chooser+offset)[0] for offset in (63,214))
    if known and (len(box) != 937 or selectors == (6672,6681)):
        return None
    require(len(box) == 937 and begin-chooser == 324 and (display is not None or partition is not None),
            "Unknown native full bearing or missing graphic evidence")
    mark, = unpack_from("<I",box,850)
    kind, cx, cy, cz, span = unpack_from("<I4d",box,778)
    require(kind == 1 and cx == 0 and 0 <= cy <= .0055+1e-15 and -.0055 <= cz <= 0
            and (cz == 0 or abs(cy-.0055) <= 1e-15)
            and isclose(span,2*hypot(.0035,.011-cy,.011+cz),abs_tol=2e-14,rel_tol=0)
            and 14 <= mark < (1 << 31)-3 and (mark-14)%3 == 0,
            "Unrecognized earlier bearing dimensions or model edit generation")
    layout = bytearray(box)
    layout[782:814] = bytes(32)
    layout[850:854] = bytes(4)
    require(sha256(layout).hexdigest() == _RESTORED_LAYOUT, "Unrecognized retained bearing wall selection")
    if display is not None:
        revisions = [_graphic_owner(display,handle,row,face,segment)
                     for row,(handle,face,segment) in enumerate(zip(selectors,(88,93),(1,8),strict=True))]
        require(revisions[0] == revisions[1] and selectors[0] != selectors[1],
                "The restored wall selectors have conflicting native owners")
    else:
        from .native_bearing_complete_turn import owned_full_selectors
        require(selectors==owned_full_selectors(partition),"The retained wall handles disagree with the model")
    result = RestoredWalls(mark,selectors,sha256(history[chooser:end]).digest())
    _source_rows(history[chooser:begin],17000,restored=result)
    return result
