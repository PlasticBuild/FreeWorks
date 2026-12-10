# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and rewrite native reference diameters in a single grid view."""

from dataclasses import dataclass, replace
from struct import pack, pack_into, unpack_from

from . import native_grid_drawing as drawing, native_grid_drawing_save as save
from . import native_patterned_drawing as patterned
from .native_archive_cache import omit_display
from .native_drawing_copy_refs import _write_wide
from .native_drawing_radius_records import diameter_annotation_slot
from .native_drawing_sheet_model_edit import _omit_previews
from .native_patterned_cut_radius_records import archive_codec
from .native_patterned_drawing_save import _pack_refs
from .native_patterned_drawing_view_marks import _replace
from .native_patterned_drawing import close_points, declaration, near, require, unique


@dataclass(frozen=True)
class DiameterRecord:
    data: patterned.PatternedDiameter
    label: int
    footer: int
    centers: tuple[int, ...]
    cell_slot: int | None


def matches(streams):
    return drawing.matches(streams) and bool(_ordinals(streams))


def _ordinals(streams):
    names = drawing.dimension_names(streams)
    ordinals = tuple(sorted(int(name[2:]) for name in names))
    if len(ordinals) > 1 and ordinals[0] > 0 and len(set(ordinals)) == len(ordinals) and set(names) == {
        f"RD{ordinal}".encode("ascii") for ordinal in ordinals
    }:
        return ordinals
    return ()


@dataclass(frozen=True)
class RimProducer:
    footer: int
    cell_slot: int | None
    cell: tuple[int, int]
    pattern_stamp: int | None
    cut_stamp: int
    cap_stamp: int


def _read_producer(definition, name_offset, name_size):
    suffix_shift = name_size - len(_write_wide("RD2"))
    selector, handle, ns1, ns2 = unpack_from("<IIQQ", definition, name_offset + 256 + suffix_shift)
    require(selector == 0x200 and handle > 0 and ns1 == ns2 == 0x54B249AD2594C37D,
            "A grid diameter has an unknown edge selector")
    at = name_offset + 282 + suffix_shift
    tag = declaration("moLPatternSurfIdRep_c")
    declares_pattern = definition.startswith(tag, at)
    alias, = unpack_from("<H", definition, at)
    if alias in (0x80AB, 0x80AC):
        # The original cut appears second and uses the first cut's class alias.
        cut_alias, cut_at, pattern_stamp = alias, at + 2, None
        footer, cell_slot, cell = cut_at + 2, None, (0, 0)
    else:
        require(declares_pattern or alias in (0x80A6, 0x80BF, 0x80C0),
                "A grid diameter does not select a measured grid rim")
        surface = at + (len(tag) if declares_pattern else 2)
        prefix, kind, subtype, pattern, pattern_stamp, cut_alias = unpack_from("<3H2IH", definition, surface)
        require((prefix, kind, subtype, pattern) == (0, 0x80A8, 0xAA, 47) and pattern_stamp > 0
                and cut_alias in (0x80A6, 0x80AB, 0x80AC),
                "A grid diameter lost its pattern")
        cut_at = surface + 16
        footer, cell_slot = cut_at + 10, cut_at + 26
        cell = unpack_from("<2I", definition, cell_slot)
        require(cell[0] < 6 and cell[1] < 5 and any(cell), "A diameter lost its grid cell")
    zero, cut_kind, cut_type, cut, cut_stamp, sense, entity, flags = unpack_from("<3H3IiI", definition, cut_at)
    require((zero, cut_kind, cut_type, cut, sense, entity, flags) == (0, 0x80A8, 0xAA, 40, 5, -1, 0)
            and cut_stamp > 0, "A grid diameter lost its cut")
    cap_at = footer + 24
    cap_alias, prefix, cap_kind, cap_type, cap, cap_stamp, side, reserved = unpack_from("<4H4I", definition, cap_at)
    require((prefix, cap_kind, cap_type, cap, side, reserved) == (0, 0x80A8, 0xAA, 33, 1, 0)
            and cap_alias in ((0x80AB, 0x80AC) if cut_alias == 0x80A6 else (cut_alias + 3,))
            and cap_stamp > 0 and definition[cap_at:cap_at + 24] * 3 == definition[cap_at:cap_at + 72],
            "A grid diameter lost its upper cap")
    return RimProducer(footer, cell_slot, cell, pattern_stamp, cut_stamp, cap_stamp)


def _read_secondary(streams, first, ordinal, name_offset, name_size, producer):
    definition = streams[patterned.DEFINITION]
    footer = producer.footer
    centers = (*(name_offset + offset for offset in (-110, -86, -62, -38)), footer + 292, footer + 340)
    xyz = unpack_from("<3d", definition, centers[0])
    require(near(xyz[2], 0.) and all(close_points(unpack_from("<3d", definition, pos), xyz) for pos in centers),
            "A grid diameter has conflicting native rim coordinates")
    diameter, = unpack_from("<d", definition, name_offset + 32 + name_size - len(_write_wide("RD2")))
    require(near(diameter, first.radius_m * 2) and all(
        near(unpack_from("<d", definition, footer + pos)[0], diameter) for pos in (276, 534)),
        "A grid diameter value does not match its projected rim")
    diameter_annotation_slot(streams[patterned.PMI], ordinal, diameter)
    label = name_offset - 355
    x, y, z = unpack_from("<3d", definition, label)
    require(0 < x < .297 and 0 < y < .210 and near(z, -first.projection_center_m[2] * first.view_scale),
            "A diameter label is outside its native Front view")
    elevation = drawing.rim_height(streams[patterned.VERTICES], xyz[:2], diameter / 2) if patterned.VERTICES in streams else None
    data = replace(first, label_xy_mm=(x * 1000, y * 1000), center_m=(*xyz[:2], elevation), radius_m=diameter / 2,
                   grid_cell=producer.cell, occurrence=producer.cell[0])
    return DiameterRecord(data, label, footer, centers, producer.cell_slot)


def records(streams):
    ordinals = _ordinals(streams)
    require(ordinals, "Expected an ordered set of owned grid reference diameters")
    definition = streams[patterned.DEFINITION]
    tokens = tuple(_write_wide(f"RD{ordinal}") for ordinal in ordinals[1:])
    locations = tuple((unique(definition, token), len(token)) for token in tokens)
    require(tuple(sorted(locations)) == locations, "The native diameter frames are out of order")
    producers = tuple(_read_producer(definition, offset, size) for offset, size in locations)
    stamp = next((item.pattern_stamp for item in producers if item.pattern_stamp is not None), None)
    first = drawing.read_primary(streams, seed_pattern_stamp=stamp, ordinal=ordinals[0])
    require(all(item.pattern_stamp in (None, first.pattern_stamp) and
                (item.cut_stamp, item.cap_stamp) == (first.cut_stamp, first.cap_stamp) for item in producers)
            and len({first.grid_cell, *(item.cell for item in producers)}) == len(ordinals),
            "The diameters must reference distinct rims on the same grid")
    primary_edge, _ = drawing.attachment(definition, first.model_leaf, seed_pattern_stamp=stamp)
    primary_dim = unique(definition, declaration("moRefDim1E_c"))
    primary_label = unique(definition, declaration("moDisplayRadialDim_c")) + 446
    first_record = DiameterRecord(
        first, primary_label, primary_edge.footer,
        (primary_dim - 100, primary_dim - 76, primary_dim - 52, primary_dim - 28,
         primary_edge.footer + 292, primary_edge.footer + 340),
        None if first.grid_cell == (0, 0) else drawing._cap_record(definition, primary_edge.footer) - 8)
    return (first_record, *(_read_secondary(streams, first, ordinal, offset, size, producer)
                            for ordinal, (offset, size), producer in zip(ordinals[1:], locations, producers, strict=True)))


def read(streams):
    return tuple(record.data for record in records(streams))


def rewrite(payload, positions, *, view_xy_mm, view_scale, centers, seed_row_x, stock_spans=None,
            projection_center=None, grid_cells=None):
    codec = archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: item.expanded for name, item in archive.streams.items()}
    dimensions = records(streams)
    first = dimensions[0]
    definition, header = (bytearray(streams[name]) for name in (patterned.DEFINITION, "Header2"))
    old_origin = first.data.projection_center_m
    origin = old_origin if projection_center is None else projection_center
    cells = tuple(record.data.grid_cell for record in dimensions) if grid_cells is None else grid_cells
    require(len(cells) == len(dimensions) and len(set(cells)) == len(cells), "Select distinct original cut or pattern rims")
    updated = []
    for record, position, center, cell in zip(dimensions, positions, centers, cells, strict=True):
        old = record.data
        new = replace(old, view_xy_mm=view_xy_mm, view_scale=view_scale, center_m=center, label_xy_mm=position,
                      projection_center_m=origin, grid_cell=cell, occurrence=cell[0])
        if cell != old.grid_cell:
            column, row = cell
            require(record.cell_slot is not None and 0 <= column < 6 and 0 <= row < 5 and (column or row),
                    "The selected rim does not belong to the authored pattern")
            pack_into("<2I", definition, record.cell_slot, column, row)
        prior = save.leader(unpack_from("<2d", definition, record.label), old)
        direction = unpack_from("<5d", definition, record.footer + 236)
        require(close_points((*direction[:3], direction[4]), (*prior[:3], prior[4]))
                and close_points(unpack_from("<3d", definition, record.footer + 430), prior[:3]),
                "A grid diameter leader disagrees with its rim")
        for at in record.centers:
            _replace(definition, at, old.center_m[:2], center[:2])
        target = tuple(value / 1000 for value in position)
        values = save.leader(target, new)
        pack_into("<3d", definition, record.label, *target, -new.projection_center_m[2] * view_scale)
        pack_into("<5d", definition, record.footer + 236, *values)
        pack_into("<3d", definition, record.footer + 430, *values[:3])
        updated.append(new)
    if stock_spans or (first.data.view_xy_mm, first.data.view_scale, old_origin) != (view_xy_mm, view_scale, origin):
        save.move_view(header, definition, first.data, updated[0], stock_spans=stock_spans)
    save.move_seed_row_point(definition, old_origin, *seed_row_x, origin, at=dimensions[-1].footer + 2305,
                            cap_height=centers[0][2] if projection_center is not None else None)
    streams["Header2"] = bytes(header)
    owners = _pack_refs(streams, bytes(definition), first.data, read_attachment=lambda data, leaf:
                        drawing.attachment(data, leaf, seed_pattern_stamp=first.data.pattern_stamp)[0])
    saved = parse(codec["rewrite_archive"](archive, owners, relocate=True))
    compact = parse(omit_display(codec, parse(_omit_previews(saved, parse))))
    recovered = read({name: item.expanded for name, item in compact.streams.items()})
    for actual, target in zip(recovered, updated, strict=True):
        require(actual.grid_cell == target.grid_cell and actual.view_scale == target.view_scale
                and close_points(actual.center_m[:2], target.center_m[:2])
                and close_points(actual.view_xy_mm, target.view_xy_mm, 1e-8)
                and close_points(actual.projection_center_m, origin)
                and close_points(actual.label_xy_mm, target.label_xy_mm, 1e-8),
                "The saved drawing changed a dimension or view")
    return compact.data
