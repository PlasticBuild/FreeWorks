# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author an independent Top view with the measured N3 Front/Top allocation."""

from dataclasses import dataclass
from math import isfinite, sqrt
from pathlib import PureWindowsPath
from struct import pack, pack_into

from .. import native_patterned_drawing as drawing
from ..native_patterned_two_view_drawing import TOP_BASIS, _wide_token
from .emit_definition_prefix import _typed_front
from .patterned_projection_plane import _neutral_plane


VIEW_CLASSES = (
    ("moAbsoluteView", 0x8093), ("moDisplayProfileFeature_c", 0x80C6),
    ("moCompProfile_c", 0x80C8), ("moChainComponent_c", 0x809C),
    ("moReferenceChain_c", 0x809E), ("moExtFeatureList_c", 0x80A0),
    ("moExtFeature_c", 0x80A2), ("moReferenceInternal_c", 0x80A5),
)


@dataclass(frozen=True)
class TopViewParameters:
    model_leaf: str
    name: str
    origin_m: tuple[float, float]
    outer_m: float
    depth_m: float
    scale: float = 1.
    view_id: int = 19
    detail_folder_id: int = 18
    created: int = 1795962354
    view_clock: tuple[int, int] = (0x01DD800D, 0x8AE0EB01)
    component_clock: tuple[int, int] = (0x01DD800D, 0x8AE0C3EF)
    second_plane_clock: tuple[int, int] = (0x01DD800D, 0x8AEFA560)

    def bounds(self):
        x, y = self.origin_m
        drawing.view_scale_ratio(self.scale)
        drawing.require(all(map(isfinite, (x, y, self.outer_m, self.depth_m)))
                        and 0. < self.outer_m and 0. < self.depth_m, "Invalid independent Top geometry")
        width, height = self.outer_m * self.scale, self.depth_m * self.scale / 2
        left, low, right, high = actual = (x - width, y - height, x + width, y + height)
        padded = (left - .0042, low - .0042, right + .0042, high + .0042)
        drawing.require(0. < padded[0] < padded[2] < .297 and 0. < padded[1] < padded[3] < .210,
                        "Independent Top outline exceeds landscape A4")
        return actual, padded

    def validate(self):
        model = drawing._path(self.model_leaf, ".sldprt", permit_leaf=True)
        drawing.require(not model.parent.parts and self.name.isprintable() and "@" not in self.name
                        and 2 < self.view_id < 251 and 0 < self.detail_folder_id < self.view_id,
                        "Expected a separate named Top view and an adjacent part leaf")
        self.bounds()


def _assign(data, origin, fields):
    for offset, format_string, *values in fields:
        pack_into("<" + format_string, data, offset - origin, *values)


def _matrix(origin, scale=1., *, basis=TOP_BASIS):
    return pack("<13d", *basis, *origin, scale)


def _model_bounds(parameters):
    radius, depth = parameters.outer_m, parameters.depth_m
    half_depth = depth / 2
    fit = sqrt(2 * radius * radius + half_depth * half_depth)
    return (half_depth, radius, radius, depth, -radius, -radius, 0., fit)


def _view_owner(fixed, parameters):
    head = drawing.unique(fixed, drawing.declaration("moAbsoluteView"))
    stop = drawing.unique(fixed, drawing.declaration("moDisplayCenterMarkSym_c"))
    edits = []
    for name, alias in VIEW_CLASSES:
        marker = drawing.declaration(name)
        at = head + drawing.unique(fixed[head:stop], marker)
        edits.append((at, at + len(marker), pack("<H", alias)))
    # Establish the common record offsets first, then write the actual
    # variable-width view and component names after assigning their owners.
    for offset, units in ((24, 13), (492, 15), (589, 15)):
        name, end = drawing._wide(fixed, head + offset)
        drawing.require(name.isspace(), "Unexpected neutral absolute view name")
        edits.append((head + offset, end, _wide_token(" " * units)))
    result = bytearray()
    cursor = head
    for start, end, value in sorted(edits):
        result += fixed[cursor:start] + value
        cursor = end
    result += fixed[cursor:stop]
    drawing.require(len(result) == 1030, "Unexpected neutral absolute view frame")
    result[1028:] = bytes(32)

    component_id = parameters.view_id - 2
    _assign(result, 0, (
        (4, "H", 0x8041), (44, "I", parameters.view_id),
        (64, "2H", 0x8090, 0x8041), (98, "B", ord("3")), (108, "I", parameters.detail_folder_id),
        (225, "2I", *parameters.view_clock), (281, "2H", 0x135, 0x133),
        (303, "2H", 0x3E, 0x3F), (335, "BI", 8, component_id), (340, "H", 0x803A),
        (378, "H", 0x8041), (422, "I", component_id), (539, "2I", *parameters.component_clock),
        (609, "8d", *_model_bounds(parameters)), (673, "B", 0x39), (679, "H", 0x19B),
        (761, "I", parameters.created), (769, "H", 0x13C), (799, "B", 0x87),
        (827, "H", 0x67), (960, "B", 0x0F),
    ))
    return result


def _planes(fixed, neutral, parameters):
    # Plane4 and Sketch4 use the previously defined Plane2 and Sketch2
    # types. The declaration of their local drawing plane is now an alias.
    plane2 = drawing.unique(fixed, drawing.declaration("moDrawingRefPlnData_c"))
    plane4 = bytearray(fixed[plane2 - 299:plane2])
    sketch4 = bytearray(neutral[27:867])
    x, y = parameters.origin_m
    scale = parameters.scale
    z = 0. if scale == 1. else -0.
    inverse = (-x / scale, -y / scale, -z, 1. / scale)
    _assign(plane4, 1060, (
        (1060, "2H", 0x8081, 0x8041), (1078, "B", ord("4")),
        (1087, "BI", 0x40, parameters.view_id + 1), (1205, "2I", *parameters.view_clock),
    ))
    _assign(sketch4, 1361, (
        (1361, "6d", x, y, z, 0., 0., 1.), (1410, "4d", *inverse),
        (1540, "2H", 0x8086, 0x8041), (1560, "B", ord("4")),
        (1569, "BI", 0x40, parameters.view_id + 2), (1687, "2I", *parameters.view_clock),
        (1719, "H", 0x8089), (2036, "2H", 0x808D, 0x8068),
        (2131, "H", 0x140), (2138, "4d", *inverse),
    ))

    # In both of the alternate-plane records the Front stores an implicit
    # identity basis. Top emits the equivalent explicit orthogonal basis.
    half_depth = parameters.depth_m / 2
    model = b"\x01" + _matrix((0., half_depth, 0.))
    plane5 = bytearray(neutral[867:1216] + model + neutral[1249:1313])
    _assign(plane5, 2201, (
        (2201, "2H", 0x8081, 0x8041), (2219, "B", ord("5")),
        (2228, "BI", 0x40, parameters.view_id + 3),
        (2346, "2I", *parameters.second_plane_clock), (2470, "2d", 0., half_depth - .05),
        (2500, "H", 0x8084), (2518, "4d", half_depth, 0., 1., 0.),
    ))
    # The side projection has no Front bore support list in Sketch5.
    sketch5 = bytearray(neutral[1313:1500] + neutral[2252:2662] + model + neutral[2695:2845])
    _assign(sketch5, 2719, (
        (2719, "2H", 0x8086, 0x8041), (2739, "B", ord("5")),
        (2748, "BI", 0x40, parameters.view_id + 4),
        (2866, "2I", *parameters.second_plane_clock), (2898, "H", 0x8089), (2900, "I", 0),
        (3000, "I", 1), (3004, "I", 1), (3114, "I", 1),
        (3215, "2H", 0x808D, 0x8068), (3310, "H", 0x14A),
        (3549, "2I", *parameters.view_clock),
    ))
    return plane4 + pack("<H", 0x8120) + sketch4 + plane5 + sketch5


def _paper_terminal(neutral, parameters):
    actual, padded = parameters.bounds()
    x, y = parameters.origin_m
    scale, half_depth = parameters.scale, parameters.depth_m / 2
    zero_origin = _matrix((0., 0., 0.), basis=(*TOP_BASIS[:6], -0., -1., -0.))
    matrices = (b"\x01" + _matrix((x, y + scale * half_depth, 0.), scale)
                + b"\x00\x01" + zero_origin + b"\x00\x01" + zero_origin + b"\x00")
    front_axis = drawing.unique(neutral, _wide_token("*Front")) + 4
    bounds = bytearray(neutral[front_axis - 656:front_axis - 4])
    _assign(bounds, -656, (
        (-656, "4d", *padded), (-624, "4d", *actual), (-592, "3d", x, y, 0.),
        (-568, "2d", *drawing.view_scale_ratio(scale)), (-490, "H", 0x143),
        (-486, "2H", 0x14D, 0x13E), (-460, "H", 0x135), (-420, "B", 0x98), (-417, "B", 0),
        (-394, "8d", *_model_bounds(parameters)), (-285, "d", half_depth),
        (-241, "I", 0xC9), (-218, "B", int(scale != 1.)), (-74, "4d", *actual),
    ))
    result = matrices + bounds + _wide_token("*Top")
    drawing.require(len(result) == 982, "Unexpected independent Top paper frame")
    return result


def emit_top_view(front, parameters):
    """Return the reused absolute-view alias through the counted Top orientation."""
    parameters.validate()
    fixed, neutral = _typed_front(front), _neutral_plane(front)
    owner = _view_owner(fixed, parameters)
    planes = _planes(fixed, neutral, parameters)
    drawing.require(len(owner) + len(planes) == 3571, "Unexpected independent Top owner frame")

    component = _wide_token(PureWindowsPath(parameters.model_leaf).stem + "-2")
    name = _wide_token(parameters.name)
    owner = owner[:6] + name + owner[36:342] + component + owner[376:380] + component + owner[414:]
    return bytes(owner + planes + _paper_terminal(neutral, parameters))
