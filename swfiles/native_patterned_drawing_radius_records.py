# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resize the native diameter and the retained Front bore records together."""

from pathlib import PureWindowsPath
from math import hypot
from struct import pack, unpack_from

from . import native_patterned_drawing as drawing
from .native_drawing_copy_refs import _wide
from .native_drawing_radius_records import formatted_diameter, replace_label, set_field, set_fields


def _projected_rims(definition, data, start, stop, *, circle_alias=None):
    """Locate the bore circles in the measured Definition view record."""
    if circle_alias is None:
        circle_alias = {0: 0x80D5, -1: 0x80DC}.get(data.occurrence, 0x80D8)
    aliases = (pack("<H", circle_alias), pack("<H", circle_alias + 1))
    matches = []
    for position in range(start, stop - 51):
        if definition[position:position + 2] not in aliases:
            continue
        owner, x, y, height, radius, begin, end, flags, sentinel = unpack_from("<H4d4I", definition, position + 2)
        if (owner > 0 and 0 < begin < end <= 16 and end == begin + 1 and sentinel == 0xffffffff
                and abs(x) < .08 and flags < 0x10000
                and drawing.close_points((y, height, radius), (data.center_m[1], data.center_m[2] / 2, data.radius_m))):
            matches.append((position + 28, x))
    drawing.require(3 <= len(matches) <= 5 and len({x for _, x in matches}) == len(matches)
                    and sum(drawing.near(x, data.center_m[0]) for _, x in matches) == 1,
                    "The Front record does not identify the retained patterned bore")
    return {x: position for position, x in matches}


def _hole_diameters(definition, leaf, hole):
    name = "suObArray"
    parent = max(position for position, record in drawing.read_classes(definition) if record == name and position < hole)
    start = parent + len(drawing.declaration(name))
    owner, end = _wide(definition, start + 6)
    drawing.require(definition[start:start + 6] == b"\x00\x00\x01\x00\x00\x00" and end + 8 == hole
                    and owner == PureWindowsPath(leaf).stem + "$$0", "Unexpected drawing hole array owner")
    count, = unpack_from("<I", definition, end)
    drawing.require(3 <= count <= 5, "Unexpected drawing hole array count")
    width = 292 + end - (start + 6)
    positions = tuple(hole + 180 + width * index for index in range(count))
    drawing.require(all(definition[at - 8:at] == pack("<2I", 3, 0) and
                        definition[at + 8:at + 14] == b"\x00\x00\x01\x00\x00\x00" for at in positions),
                    "Unexpected linked hole diameter record")
    return positions


def _bore_mark_frames(definition, plane, occurrence):
    mark = drawing.unique(definition, drawing.declaration("moDisplayCmarkNode_c"))
    if occurrence == -1:
        # The declaration belongs to RD1. The late projected mirror uses an
        # alias in the same width frame, including the preceding 27-byte cap.
        mirror = plane - 1469
        drawing.require(unpack_from("<H", definition, mirror + 27)[0] in (0x80AB, 0x80AC),
                        "The projected mirror has an unexpected class reference")
        connector_shift = 27
    else:
        mirror = drawing.unique(definition, drawing.declaration("moMirPatternSurfIdRep_c"))
        connector_shift = 0
    # When RD1 owns the seed or mirror, the pattern class is first declared
    # here. Its 27-byte declaration takes the place of a two-byte alias.
    class_width_change = 25 if occurrence <= 0 else 0
    return mark, class_width_change, mirror, connector_shift


def _rewrite_bore_links(changed, data, backup, plane, rims, radius_m, occurrence):
    mark, class_width_change, mirror, connector_shift = _bore_mark_frames(changed, plane, occurrence)
    old = data.radius_m
    selected_x, y = data.center_m[:2]
    mark_tail = mark + class_width_change
    marked_x, marked_y, marked_z = unpack_from("<3d", changed, mark_tail + 939)
    center_mark_rim = mark_tail + 1533
    rim_x, = unpack_from("<d", changed, center_mark_rim + 4)
    marked_occurrence, = unpack_from("<I", changed, center_mark_rim + 52)
    half_height = data.center_m[2] / 2
    drawing.require(marked_occurrence == 1 and rims.get(rim_x) == center_mark_rim + 28
                    and drawing.close_points((marked_x, marked_y, marked_z), (rim_x, y, 0.))
                    and drawing.close_points(unpack_from("<3d", changed, mark_tail + 963), (rim_x, y, half_height))
                    and unpack_from("<2I", changed, mark_tail + 584) == (47, data.pattern_stamp)
                    and unpack_from("<2I", changed, mark_tail + 600) == (40, data.cut_stamp),
                    "The center mark does not identify the first patterned bore")
    # The center mark owns copy 1 even when RD1 selects a later patterned copy.
    if drawing.near(marked_x, selected_x):
        marked_x = selected_x
    mirror_x = unpack_from("<d", changed, mirror + 350)[0] + old
    drawing.require(mirror_x < 0 and sum(drawing.near(x, mirror_x) for x in rims) == 1,
                    "The center mark's mirror reference does not identify a projected bore")
    radial_sign = -1 if occurrence == -1 else 1
    set_fields(changed, (backup + 284, backup + 308), selected_x + radial_sign * old,
               selected_x + radial_sign * radius_m)
    set_fields(changed, (mark_tail + 891, mark_tail + 915), marked_x + old, marked_x + radius_m)
    set_fields(changed, (mirror + 350, mirror + 374), mirror_x - old, mirror_x - radius_m)

    view_x, view_y = (value / 1000 for value in data.view_xy_mm)
    for x, anchor, offsets in (
        (marked_x, mark, (322, 346, *(at + class_width_change for at in (987, 1080, 1112, 1136)))),
        (mirror_x, mirror, (-278 + connector_shift, -254 + connector_shift, 446, 539, 571, 595)),
    ):
        px, py = unpack_from("<2d", changed, anchor + offsets[0])
        direction_x, direction_y = (px - x) / old, (py - y) / old
        drawing.require(drawing.near(hypot(direction_x, direction_y), 1.),
                        "The drawing rim selection does not meet the linked bore")
        for offset, paper_space in zip(offsets, (False, True, False, True, True, False), strict=True):
            dx, dy = (view_x, view_y) if paper_space else (0., 0.)
            scale = data.view_scale if paper_space else 1.
            at = anchor + offset
            set_field(changed, at, scale * px + dx, scale * (x + direction_x * radius_m) + dx)
            set_field(changed, at + 8, scale * py + dy, scale * (y + direction_y * radius_m) + dy)


def _rewrite_bore_extrema(changed, data, plane, rims, radius_m):
    old_span, span = data.radius_m + .0025, radius_m + .0025
    y = data.center_m[1]
    seen = set()
    for index in range(len(rims)):
        start = plane + 2150 + 568 * index
        positions = tuple(start + offset for offset in (0, 142, 276, 418))
        lower, upper = (unpack_from("<d", changed, at)[0] for at in positions[2:])
        matching = [rim_x for rim_x in rims if drawing.near(rim_x, (lower + upper) / 2)]
        drawing.require(len(matching) == 1 and matching[0] not in seen,
                        "Projected bore extrema disagree with the drawing's circle records")
        x = matching[0]
        seen.add(x)
        before = (y + old_span, y - old_span, x - old_span, x + old_span)
        after = (y + span, y - span, x - span, x + span)
        for at, previous, updated in zip(positions, before, after, strict=True):
            set_field(changed, at, previous, updated)


def resize(definition, data, radius_m, *, owner_aliases=(0x802C, 0x802E), circle_alias=None):
    """Update typed radius and diameter copies without changing the edge selector."""
    names = ("moRefDim1E_c", "moDimBackupDef_c", "moDrawingRefPlnData_c", "moRelMgr_c", "moHoleWizardInfo_c")
    dim, backup, plane, relations, hole = (
        drawing.unique(definition, drawing.declaration(name)) for name in names)
    attachment = drawing.edge_attachment(definition, data.model_leaf, owner_aliases=owner_aliases)
    diameters = (dim + 81, attachment.footer + 276, attachment.footer + 534, backup + 26)
    rims = _projected_rims(definition, data, backup, plane, circle_alias=circle_alias)
    holes = _hole_diameters(definition, data.model_leaf, hole)
    drawing.require(len(rims) == len(holes), "The stored Front bore and hole counts disagree")
    # The cached count can differ from the live companion count after a prior
    # Save As. SOLIDWORKS regenerates the projection from the companion part.
    old = data.radius_m
    changed = bytearray(definition)
    set_fields(changed, (*diameters, *holes), 2 * old, 2 * radius_m)
    set_fields(changed, rims.values(), old, radius_m)
    _rewrite_bore_links(changed, data, backup, plane, rims, radius_m, attachment.occurrence)
    _rewrite_bore_extrema(changed, data, plane, rims, radius_m)
    previous, updated = map(formatted_diameter, (old, radius_m))
    replace_label(changed, backup + 76, f" <MOD-DIAM>{previous} ", f" <MOD-DIAM>{updated} ")
    inches = relations + 4721
    drawing.require(definition[inches - 8:inches] == pack("<2I", 1, 1), "Unexpected drawing diameter display record")
    set_field(changed, inches, float(previous), float(updated))
    return bytes(changed)
