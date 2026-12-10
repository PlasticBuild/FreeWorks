# SPDX-License-Identifier: LGPL-2.1-or-later
"""Move or reproject typed center-mark picks for a patterned Front view."""

from math import atan2, hypot, isfinite, pi, tau
from struct import pack_into, unpack_from

from . import native_patterned_drawing as drawing
from .native_patterned_drawing_authoring.patterned_center_mark import project_pick, view_pick_ray
from .native_patterned_drawing_radius_records import _bore_mark_frames


def _replace(record, offset, original, updated):
    format_string = f"<{len(original)}d"
    drawing.require(drawing.close_points(unpack_from(format_string, record, offset), original),
                    f"The Front placement operand at {offset} disagrees with its original view")
    pack_into(format_string, record, offset, *updated)



def _mark_pick(view_xy, scale, center, radius):
    direction, angles = view_pick_ray(view_xy, scale, center)
    return tuple(value + radius * ray for value, ray in zip(center, direction, strict=True)), angles


def _cross(left, right):
    return left[0] * right[1] - left[1] * right[0]


def _source_pick_scale(definition, view_xy, current_scale, bore_groups):
    frames = [(center, radius, unpack_from("<2d", definition, slots[0]))
              for center, radius, _, slots, _, _ in bore_groups]
    if all(drawing.close_points(pick, _mark_pick(view_xy, current_scale, center, radius)[0])
           for center, radius, pick in frames):
        return current_scale

    # A native scale change can reproject the paper points while retaining the model picks.
    # The retained radial vector is parallel to view_xy - (1 - prior_scale) * center.
    candidates = []
    for center, _, pick in frames:
        radial = (pick[0] - center[0], pick[1] - center[1])
        candidates.append((_cross(radial, center), _cross(radial, view_xy)))
    det, origin_det = max(candidates, key=lambda term: abs(term[0]))
    drawing.require(isfinite(det) and abs(det) > 2e-13, "The retained center-mark frame is indeterminate")
    retained_scale = 1. - origin_det / det
    drawing.require(isfinite(retained_scale) and retained_scale > 0., "The retained center-mark frame has invalid scale")
    return retained_scale


def _mark_groups(definition, data, plane, outer, *, verify_depth):
    parametric, fillet, attach = (drawing.unique(definition, drawing.declaration(name)) for name in
                                  ("moParametricPoint_c", "moFilletSurfIdRep_c", "moAttachPointData_c"))
    mark, class_shift, mirror, connector_shift = _bore_mark_frames(definition, plane, data.occurrence)
    first_center = unpack_from("<2d", definition, mark + class_shift + 939)
    mirrored_center = unpack_from("<2d", definition, mirror + 398)
    drawing.require(first_center[0] > 0 > mirrored_center[0]
                    and all(drawing.near(point[1], data.center_m[1]) for point in (first_center, mirrored_center)),
                    "The Front placement has unmeasured center-mark ownership")

    half_height = data.center_m[2] / 2
    seam_z, = unpack_from("<d", definition, fillet + 362)
    groups = (
        ((0., 0.), outer, seam_z, (parametric + 25, fillet + 370, attach + 49),
         (parametric + 49, fillet + 463, attach + 25), (parametric + 128, attach + 75)),
        (first_center, data.radius_m, half_height, (mark + 322, mark + class_shift + 987, mark + class_shift + 1136),
         (mark + 346, mark + class_shift + 1080, mark + class_shift + 1112),
         (mark + 425, mark + class_shift + 1162)),
        (mirrored_center, data.radius_m, half_height, (mirror - 278 + connector_shift, mirror + 446, mirror + 595),
         (mirror - 254 + connector_shift, mirror + 539, mirror + 571),
         (mirror - 175 + connector_shift, mirror + 621)),
    )
    if verify_depth:
        drawing.require(drawing.near(unpack_from("<d", definition, mark + 44)[0], seam_z)
                        and all(drawing.near(unpack_from("<d", definition, at)[0], half_height)
                                for at in (mark + class_shift + 979, mirror + 438)),
                        "The center-mark pick depths disagree with their model owners")
    return groups, half_height

def _retained_picks(definition, groups):
    picks = []
    directions = []
    for center, radius, _, slots, _, _ in groups:
        point = unpack_from("<2d", definition, slots[0])
        radial = point[0] - center[0], point[1] - center[1]
        length = hypot(*radial)
        drawing.require(length > 0. and drawing.near(length, radius),
                        "A retained Front model pick is outside its owning circle")
        picks.append(point)
        directions.append(tuple(value / length for value in radial))

    # The outer circle is centered at the model origin. Its ray therefore
    # recovers the direction of the previous view origin. The two bore rays
    # can then be checked in one historical frame without guessing its origin
    # or scale separately. The common factor is (1 - prior_scale) / origin_length.
    origin_direction = tuple(-value for value in directions[0])
    determinants = [(_cross(unit, group[0]), _cross(unit, origin_direction))
                    for group, unit in zip(groups[1:], directions[1:], strict=True)]
    determinant, numerator = max(determinants, key=lambda pair: abs(pair[0]))
    drawing.require(all(value > 0. for value in origin_direction) and abs(determinant) > 2e-13,
                    "The retained Front model pick frame is indeterminate")
    factor = numerator / determinant
    for (center, *_), unit in zip(groups, directions, strict=True):
        ray = tuple(value * factor - axis for value, axis in zip(center, origin_direction, strict=True))
        distance = hypot(*ray)
        drawing.require(isfinite(distance) and distance > 0.
                        and drawing.close_points(unit, tuple(value / distance for value in ray)),
                        "The retained Front model picks do not share a view frame")
    return tuple(picks), tuple(atan2(-y, -x) for x, y in directions)


def _reproject_retained_marks(definition, groups, half_height, old_xy, new_xy, old_scale, new_scale):
    picks, angles = _retained_picks(definition, groups)
    angle_copies = pi - angles[0], pi + angles[1], tau - angles[2]
    keep_paper_depth = old_scale == new_scale
    for group, point, angle in zip(groups, picks, angle_copies, strict=True):
        _, _, z, model_slots, paper_slots, angle_slots = group
        drawing.require(all(drawing.close_points(unpack_from("<3d", definition, at), (*point, z + half_height))
                            for at in model_slots)
                        and all(drawing.near(unpack_from("<d", definition, at)[0], angle) for at in angle_slots),
                        "The retained Front model pick copies disagree")
        old_paper = project_pick(old_xy, old_scale, (*point, z))
        new_paper = project_pick(new_xy, new_scale, (*point, z))
        for at in paper_slots:
            if keep_paper_depth:
                drawing.require(drawing.near(unpack_from("<d", definition, at + 16)[0], old_paper[2]),
                                "The Front paper pick has an unexpected depth")
                _replace(definition, at, old_paper[:2], new_paper[:2])
            else:
                _replace(definition, at, old_paper, new_paper)


def move_center_marks(definition, data, plane, outer, old_xy, new_xy, old_scale, new_scale, *, retain_model=False):
    scale_changed = old_scale != new_scale
    groups, half_height = _mark_groups(definition, data, plane, outer, verify_depth=scale_changed or retain_model)
    if retain_model:
        _reproject_retained_marks(definition, groups, half_height, old_xy, new_xy, old_scale, new_scale)
        return
    old_pick_scale = _source_pick_scale(definition, old_xy, old_scale, groups[1:])
    for index, (center, radius, z, model_slots, paper_slots, angle_slots) in enumerate(groups):
        before, old_angles = _mark_pick(old_xy, old_pick_scale, center, radius)
        after, new_angles = _mark_pick(new_xy, new_scale, center, radius)
        for at in model_slots:
            if scale_changed:
                drawing.require(drawing.near(unpack_from("<d", definition, at + 16)[0], z + half_height),
                                "The center-mark model pick has an unexpected depth")
            _replace(definition, at, before, after)
        width = 3 if scale_changed else 2
        old_paper = project_pick(old_xy, old_scale, (*before, z))[:width]
        new_paper = project_pick(new_xy, new_scale, (*after, z))[:width]
        for at in paper_slots:
            _replace(definition, at, old_paper, new_paper)
        for at in angle_slots:
            _replace(definition, at, (old_angles[index],), (new_angles[index],))

