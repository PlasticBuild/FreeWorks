# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the measured view's profile, center marks and analytic bore circles."""

from dataclasses import astuple
from math import atan2, hypot, isfinite, pi, tau
from struct import pack, pack_into, unpack_from


from .. import native_patterned_drawing as drawing
from ..native_patterned_cut_layout import Layout
from ..native_patterned_cut_radius_author import wide

from .patterned_center_mark_fields import RECORDS
from .patterned_projection_records import projected_circle


_VIEW_ORIGIN = (140., 102.)
_BORE_HEIGHT = .020149999999999998
_SELECTED = (.017775, -.00225)
_SEED = .005549999999999999
_MIRRORED = (-.00555, -.00225)
_MEASURED_RADIUS = .004320000000000001
_SEED_RADIUS = .00432
_SELECTED_POINT = (.014283418336293503, -.004793866640700445)
_MIRRORED_POINT = (-.009041581663706496, -.004793866640700448)
_MEASURED_MIRROR_TIP = -.00987
_MEASURED_LAYOUT = Layout(.0555, _BORE_HEIGHT, .00555, -.00225, .012225, .003235)
_MEASURED_FILLET_STAMP = 1795871794
_FILLET_PICK_DIRECTION = (-.8082364962283559, -.5888580186806586)


def _record(name, size, fields):
    result = bytearray(size)
    tag = drawing.declaration(name)
    result[:len(tag)] = tag
    for offset, fmt, value in fields:
        if fmt == "wide":
            token = wide(value)
            result[offset:offset + len(token)] = token
        else:
            pack_into("<" + fmt, result, offset, value)
    return result


def _selection(center, reference_center, reference_point, radius):
    return tuple(origin + (point - anchor) / _MEASURED_RADIUS * radius
                 for origin, anchor, point in zip(center, reference_center, reference_point, strict=True))


def _copies(payload, point, slots):
    for offset in slots:
        pack_into("<3d", payload, offset, *point)


def _circle(owner, center, radius, number, flags, copy):
    return projected_circle(class_alias=0x80d8, owner=owner, center=center, radius=radius,
                            first=number, flags=flags, pattern_copy=copy)


def _producer_stamps(records, data, fillet_stamp):
    node = records["moDisplayCmarkNode_c"]
    connector = records["moDisplayCmarkConnector_c"]
    mirror = records["moMirPatternSurfIdRep_c"]
    pack_into("<I", records["moFromSktEntSurfIdRep_c"], 39, data.cap_stamp)
    pack_into("<I", connector, 509, data.cap_stamp)
    for at in (640, 664, 688):
        pack_into("<I", node, at, data.cap_stamp)
    pack_into("<I", node, 588, data.pattern_stamp)
    pack_into("<I", node, 604, data.cut_stamp)
    for at in (39, 83, 127):
        pack_into("<I", mirror, at, data.pattern_stamp)
        pack_into("<I", mirror, at + 16, data.cut_stamp)
    for at in (35, 55, 75):
        pack_into("<I", records["moFilletSurfIdRep_c"], at, fillet_stamp)


def project_pick(view_xy_m, scale, centered_xyz_m):
    """Project a model-space point whose Z is relative to the view's center plane."""
    x, y, z = centered_xyz_m
    return (view_xy_m[0] + scale * x, view_xy_m[1] + scale * y, scale * z)


def _outer_seam(records, layout, view, scale, direction):
    """Project the angular pick where the outer wall meets the fillet."""
    sx, sy = (axis * layout.outer for axis in direction)
    model = (sx, sy, layout.depth - layout.fillet)
    centered_z = layout.depth / 2 - layout.fillet
    paper = project_pick(view, scale, (sx, sy, centered_z))
    for name, model_at, paper_at in (("moParametricPoint_c", 25, 49), ("moFilletSurfIdRep_c", 370, 463),
                                      ("moAttachPointData_c", 49, 25)):
        record = records[name]
        pack_into("<3d", record, model_at, *model)
        pack_into("<3d", record, paper_at, *paper)
    fillet = records["moFilletSurfIdRep_c"]
    for at in (274, 298):
        pack_into("<d", fillet, at, layout.outer)
    pack_into("<d", fillet, 362, centered_z)
    pack_into("<2d", records["moDisplayCmarkNode_c"], 44, centered_z, layout.outer)


def view_pick_ray(view_xy_m, scale=1., center=(0., 0.)):
    """Return the native pick ray and alternate angular frames for one circle."""
    x, y = view_xy_m
    cx, cy = center
    drawing.require(all(isfinite(value) and value > 0 for value in (x, y, scale))
                    and all(isfinite(value) for value in (cx, cy)),
                    "Expected a positive finite Front view origin, scale and finite circle center")
    x -= (1. - scale) * cx
    y -= (1. - scale) * cy
    distance = hypot(x, y)
    drawing.require(isfinite(distance) and distance > 0, "Expected a finite nonzero center-mark pick ray")
    direction = (-x / distance, -y / distance)
    angle = atan2(y, x)
    return direction, (pi - angle, pi + angle, tau - angle)


def _store_pick_angles(records, angles, connector_growth):
    fillet, first, mirror = angles
    for name, offsets, value in (
        ("moParametricPoint_c", (128,), fillet),
        ("moAttachPointData_c", (75,), fillet),
        ("moDisplayCmarkNode_c", (425, 1162), first),
        ("moDisplayCmarkConnector_c", (346 + connector_growth,), mirror),
        ("moMirPatternSurfIdRep_c", (621,), mirror),
    ):
        for at in offsets:
            pack_into("<d", records[name], at, value)


def _shift_words(record, positions, shift):
    for at in positions:
        value, = unpack_from("<H", record, at)
        pack_into("<H", record, at, value + shift)


def _alternate_bore_classes(records, instances, occurrence):
    """Apply the measured aliases when RD1 first declares a different producer."""
    seed = occurrence == 0
    shift = -3 if seed else 4
    connector_shift = -2 if seed else 5
    cut_alias, cap_alias = (0x80a6, 0x80ab) if seed else (0x80ae, 0x80a6)
    node = records["moDisplayCmarkNode_c"]
    connector = records["moDisplayCmarkConnector_c"]
    fillet = records["moFilletSurfIdRep_c"]
    mirror = records["moMirPatternSurfIdRep_c"]

    _shift_words(node, (26, 130, 172, 180, 264, 320, 441, 1110), shift)
    for at in range(1533, 1533 + 100 * instances, 100):
        _shift_words(node, (at, at + 2), shift)
    for at in (628, 652, 676):
        pack_into("<H", node, at, cap_alias)
    pack_into("<H", node, 592, cut_alias)
    node[576:578] = drawing.declaration("moLPatternSurfIdRep_c")

    connector_rows = 18 * (instances - 2)
    _shift_words(connector, range(47, 47 + connector_rows, 18), connector_shift)
    _shift_words(connector, (at + connector_rows for at in (51, 93, 101, 185, 241, 362)), shift)
    pack_into("<H", connector, 497 + connector_rows, cap_alias)
    _shift_words(fillet, (43, 63), shift)

    _shift_words(mirror, (569, 992, 1098), shift)
    _shift_words(mirror, (994,), connector_shift)
    for at in (43, 87, 131):
        pack_into("<H", mirror, at, cut_alias)
    if seed:
        _shift_words(mirror, (71, 115), -2)
    else:
        for at in (71, 115):
            pack_into("<H", mirror, at, 0x80ab)
        mirror[:29] = pack("<H", 0x80ab)


def emit_center_mark(data, *, instances=2, layout=None, fillet_stamp=None, occurrence=1):
    """Emit the initial projection with the live seed, copies and mirrored bore."""
    layout = _MEASURED_LAYOUT if layout is None else layout
    fillet_stamp = _MEASURED_FILLET_STAMP if fillet_stamp is None else fillet_stamp
    stamps = (data.cap_stamp, data.cut_stamp, data.pattern_stamp, fillet_stamp)
    view = tuple(value / 1000 for value in data.view_xy_mm)
    scale = data.view_scale
    drawing.require(type(instances) is int and instances in (2, 3, 4)
                    and type(occurrence) is int
                    and -1 <= occurrence < instances
                    and all(type(stamp) is int and 0 < stamp < 0xffffffff for stamp in stamps)
                    and len(view) == 2 and all(isfinite(value) and value > 0 for value in view)
                    and isfinite(scale) and scale > 0
                    and drawing.close_points(data.center_m, (layout.x + layout.pitch, layout.y, layout.depth))
                    and .0038 <= data.radius_m <= .0049,
                    "The center-mark author is qualified for the measured Front view and bore layout")
    layout.check_radius(data.radius_m, instances=instances)
    # Equivalent unit conversions of the measured layout must emit the same wire values.
    measured = drawing.close_points(astuple(layout), astuple(_MEASURED_LAYOUT), tol=1e-15)
    seed = (_SEED, _SELECTED[1]) if measured else (layout.x, layout.y)
    selected_center = _SELECTED if measured else (layout.x + layout.pitch, layout.y)
    mirror_center = _MIRRORED if measured else (-layout.x, layout.y)
    depth = _BORE_HEIGHT if measured else layout.depth
    half_depth = depth / 2
    transformed = scale != 1. or not drawing.close_points(data.view_xy_mm, _VIEW_ORIGIN)
    direction = _FILLET_PICK_DIRECTION
    if transformed:
        direction, (fillet_angle, _, _) = view_pick_ray(view, scale)

    records = {name: _record(name, size, fields) for name, size, fields in RECORDS}
    _producer_stamps(records, data, fillet_stamp)
    if not measured or transformed:
        _outer_seam(records, layout, view, scale, direction)
    node = records["moDisplayCmarkNode_c"]
    connector = records["moDisplayCmarkConnector_c"]
    mirror = records["moMirPatternSurfIdRep_c"]
    nominal = measured and drawing.near(data.radius_m, _MEASURED_RADIUS)
    radius = _MEASURED_RADIUS if nominal else data.radius_m
    if transformed:
        selected_ray, (_, first_angle, _) = view_pick_ray(view, scale, selected_center)
        mirror_ray, (_, _, mirror_angle) = view_pick_ray(view, scale, mirror_center)
        selected = tuple(center + axis * radius for center, axis in zip(selected_center, selected_ray, strict=True))
        reflected = tuple(center + axis * radius for center, axis in zip(mirror_center, mirror_ray, strict=True))
    else:
        selected = _SELECTED_POINT if nominal else _selection(selected_center, _SELECTED, _SELECTED_POINT, radius)
        reflected = _MIRRORED_POINT if nominal else _selection(mirror_center, _MIRRORED, _MIRRORED_POINT, radius)
    selected_paper = project_pick(view, scale, (*selected, half_depth))
    reflected_paper = project_pick(view, scale, (*reflected, half_depth))

    _copies(node, (*selected, depth), (322, 987, 1136))
    _copies(node, selected_paper, (346, 1080, 1112))
    _copies(mirror, (*reflected, depth), (446, 595))
    _copies(mirror, reflected_paper, (539, 571))
    _copies(connector, (*reflected, depth), (243,))
    _copies(connector, reflected_paper, (267,))
    mirror_tip = _MEASURED_MIRROR_TIP + _MEASURED_RADIUS - radius if measured else mirror_center[0] - radius
    _copies(node, (selected_center[0] + radius, selected_center[1], 0.), (891, 915))
    _copies(mirror, (mirror_tip, mirror_center[1], 0.), (350, 374))
    for record, center, at in ((node, selected_center, 939), (mirror, mirror_center, 398)):
        pack_into("<6d", record, at, *center, 0., *center, half_depth)

    pitch = _SELECTED[0] - _SEED if measured else layout.pitch
    circles = [_circle(223, (*selected_center, half_depth), radius, 2, 8232 if instances == 2 else 41000, 1),
               _circle(223, (*seed, half_depth), radius, 4, 32832, 0)]
    for copy in range(2, instances):
        center = (seed[0] + copy * pitch, seed[1], half_depth)
        circles.append(_circle(223, center, radius, 2 * copy + 2, 8256 if copy == instances - 1 else 41024, copy))
    node[1531:] = pack("<H", instances) + b"".join(circles) + pack("<H", instances - 1)
    new_bores = instances - 2
    mirror[992:1092] = _circle(248 + 2 * new_bores, (*mirror_center, half_depth), _SEED_RADIUS if nominal else radius,
                               3 * instances + 1, 0, 0)
    if new_bores:
        # Each additional inline curve contributes a connector to the measured owner list.
        links = ((3, 9, 2 * instances + 3, 1), (11, 13, 12, 1))
        connector_alias = 0x80F2 + instances - 3
        pack_into("<I", connector, 39, 2 * instances + 2)
        connector[47:47] = b"".join(pack("<H4I", connector_alias, *link) for link in links[:new_bores])
        mirror_alias = 0x80FB + 2 * instances
        for at in (71, 115):
            pack_into("<H", mirror, at, mirror_alias)
        pack_into("<I", mirror, 249, (218, 259)[new_bores - 1])
        pack_into("<I", records["moFilletSurfIdRep_c"], 173, (257, 298)[new_bores - 1])
        pack_into("<I", node, 790, (144, 156)[new_bores - 1])
        for at in (425, 1162):
            pack_into("<d", node, at, 3.771237836235949)
    if transformed:
        _store_pick_angles(records, (fillet_angle, first_angle, mirror_angle), 18 * new_bores)
    if occurrence <= 0:
        _alternate_bore_classes(records, instances, occurrence)
    return b"".join(records.values())
