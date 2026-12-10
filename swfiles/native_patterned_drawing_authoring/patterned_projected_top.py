# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compile an aligned Top from the freshly emitted patterned drawing records."""

from re import finditer
from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from

from .. import native_patterned_drawing as drawing
from .. import native_patterned_projected_drawing as projected
from ..native_patterned_two_view_drawing import _wide_token
from .two_view_front_records import _word


# SOLIDWORKS's projected orthogonal basis carries these near-zero cosines.
_TILT = -3.4914813388431334e-15
_BASIS = (1., 0., 0., 0., _TILT, 1., 0., -1., _TILT)


def _matrix(x, y, z, scale=1.):
    return pack("<13d", *_BASIS, x, y, z, scale)


def _projected_view(record, top, model_leaf, parent):
    """Convert the generated absolute Top object to its aligned declaration."""
    drawing.require(record.startswith(pack("<H", 0x8093)) and record.endswith(_wide_token("*Top")),
                    "Expected the generated independent Top record")
    component = PureWindowsPath(model_leaf).stem + "-2"
    name_growth = len(top.name.encode("utf-16-le")) - 26
    growth = name_growth + 2 * (len(component.encode("utf-16-le")) - 30)
    drawing.require(len(record) == 4553 + growth, "Unexpected counted Top owner widths")
    result = bytearray(record)

    scale = top.scale
    x, y = (coordinate / 1000 for coordinate in top.xy_mm)
    width, depth = (value / 2000 for value in top.size_mm)
    z = -_TILT * depth
    model = _matrix(0., depth, z)
    paper = _matrix(x, y + scale * depth, scale * z, scale)
    fixed = _matrix(0., 0., 0.)
    for at, matrix in ((2551, model), (3317, model), (3572, paper), (3678, fixed), (3784, fixed)):
        at += growth
        result[at:at + len(matrix)] = matrix

    # The tiny native tilt changes only the paper-space vertical envelope.
    width_on_paper, height_on_paper = width * scale, (depth + abs(_TILT) * width) * scale
    bounds = (x - width_on_paper, y - height_on_paper, x + width_on_paper, y + height_on_paper)
    padded = (bounds[0] - .0042, bounds[1] - .0042, bounds[2] + .0042, bounds[3] + .0042)
    pack_into("<2H", result, 281 + name_growth, 0x136, 0x134)
    fields = (
        (769, "H", 0x13D), (2131, "H", 0x141), (2470, "d", _TILT * .05),
        (2510, "d", 0.), (2542, "d", _TILT), (3310, "H", 0x14B),
        (3889, "4d", *padded), (3921, "4d", *bounds), (4055, "H", 0x144), (4059, "2H", 0x14E, 0x13F),
        (4069, "B", 1), (4085, "H", 0x136), (4125, "H", 0xD0), (4128, "B", 8),
        (4132, "B", 0x40), (4471, "4d", *bounds),
    )
    for at, form, *values in fields:
        pack_into("<" + form, result, at + growth, *values)

    config_end, binding = 4063 + growth, 4539 + growth
    drawing.require(unpack_from("<2I", result, binding - 8) == (7, 1),
                    "The independent Top lost its late binding frame")
    align = projected.ALIGNMENT + pack("<HH8xd5x", parent, 1, 1.)
    binding_tail = pack("<2H", parent, projected.TOP_MODE) + b"\xff\xfe\xff\0" + bytes(29)
    return bytes(projected.UNFOLDED + result[2:config_end] + align + result[config_end:binding] + binding_tail)


def _rebase_managers(definition, relations, model):
    records = bytearray(definition[relations:model])
    view = drawing.unique(records, drawing.declaration("moView_c"))
    unused = _wide_token("Unused")
    for at in range(view + 162, view + 1283, 140):
        drawing.require(records.startswith(unused, at + 2), "Expected a generated unused-view owner")
        _word(records, at, 0x8160, 0x8163)
    sketch = drawing.unique(records, drawing.declaration("moSketchBlockMgr_c"))
    _word(records, sketch + 189, 0x016C, 0x016F)
    return records


def _rebase_holes(definition, model, sketch, leaf):
    records = bytearray(definition[model:sketch])
    marker = drawing.declaration("moHoleWizardInfo_c")
    start = drawing.unique(records, marker)
    # Each generated item stores a fixed 286-byte body, counted owner,
    # object number, then the next item's reused class token.
    at = start + len(marker)
    for _ in range(3):
        owner, end = drawing._wide(records, at + 286)
        drawing.require(owner == PureWindowsPath(leaf).stem + "$$0", "The bore list has a different owner")
        _word(records, end + 4, 0x8179, 0x817C)
        at = end + 6
    return records


def _rebase_styles(definition, sketch):
    records = bytearray(definition[sketch:])
    line = drawing.unique(records, drawing.declaration("moLineStyle_c"))
    for delta in (68, 121, 210, 275, 344, 397):
        _word(records, line + delta, 0x81EC, 0x81EF)
    first = drawing.unique(records, drawing.declaration("uiLFConfig_c"))
    end = drawing.unique(records, drawing.declaration("uiUserModelEnv_c"))
    owner = pack("<H", 0x81F6)
    rows = []
    for marker in finditer(rb"\xff\xfe\xff", records[first:end]):
        at = first + marker.start()
        name_end = at + 4 + 2 * records[at + 3]
        if name_end < end and records[name_end:name_end + 2] == owner:
            rows.append(name_end)
    drawing.require(len(rows) == 39, "Unexpected generated line-use allocations")
    for at in rows:
        _word(records, at, 0x81F6, 0x81F9)
    return records


def compile_definition(definition, data):
    """Convert the just-authored two-view Definition to the aligned Top layout."""
    front, top = data.front, data.top
    drawing.require(front.view_scale == top.scale and drawing.near(front.view_xy_mm[0], top.xy_mm[0])
                    and top.xy_mm[1] > front.view_xy_mm[1],
                    "The aligned Top must share the Front's horizontal position and scale")
    front_axis = drawing.unique(definition, _wide_token("*Front")) + 4
    front_view = drawing.unique(definition, drawing.declaration("moAbsoluteView"))
    child = front_axis + 25
    orientation = _wide_token("*Top")
    end = drawing.unique(definition, orientation) + len(orientation)
    relations, model, sketch = (drawing.unique(definition, drawing.declaration(name)) for name in
                                ("moRelMgr_c", "moReferenceModel_c", "uoSketch"))
    drawing.require(front_view < front_axis < child < end < relations < model < sketch
                    and definition[end:end + 13] == bytes(9) + pack("<I", 1),
                    "Unexpected authored child and sheet boundaries")
    parent = projected._parent_token(definition, front_view, front_axis)
    aligned = _projected_view(definition[child:end], top, front.model_leaf, parent)
    trailer = pack("<d", 1.) + bytes(5) + definition[end + 13:relations]
    return bytes(definition[:child] + aligned + trailer
                 + _rebase_managers(definition, relations, model)
                 + _rebase_holes(definition, model, sketch, front.model_leaf)
                 + _rebase_styles(definition, sketch))
