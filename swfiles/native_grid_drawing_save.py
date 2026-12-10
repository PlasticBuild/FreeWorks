# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save a grid-linked Front diameter and an edited standalone part."""

from dataclasses import replace
from hashlib import sha256
from math import hypot, isfinite
from pathlib import Path
from struct import pack_into, unpack_from

from . import native_grid_drawing as drawing, native_patterned_drawing as patterned
from .native_archive_cache import omit_display
from .native_drawing_sheet_model_edit import _omit_previews
from .native_linear_grid_save import HISTORY, read_drivers, write_member
from .native_patterned_cut_radius_records import archive_codec
from .native_patterned_drawing_authoring.patterned_projection_plane import COMMON_SUFFIX_SIZE
from .native_patterned_drawing_save import _pack_refs
from .native_patterned_drawing_view_marks import _replace
from .native_patterned_drawing_view_records import _move_summary


def leader(point, data):
    dx, dy = ((paper - origin / 1000) / data.view_scale - model + offset
              for paper, origin, model, offset in zip(
                  point, data.view_xy_mm, data.center_m[:2], data.projection_center_m[:2], strict=True))
    distance = hypot(dx, dy)
    patterned.require(distance > data.radius_m and all(map(isfinite, point))
                      and 0. < point[0] < .297 and 0. < point[1] < .210,
                      "Place the diameter label outside the measured rim and within the sheet")
    return dx / distance, dy / distance, 0., distance / data.radius_m, distance - data.radius_m


def model_attachment(definition, model_leaf):
    return drawing.attachment(definition, model_leaf)[0]


def move_view(header, definition, old, new, *, stock_spans=None):
    """Move the centered drawing frame and its repeated rectangular bounds."""
    plane, relations, sketch = (patterned.unique(definition, patterned.declaration(name)) for name in
                               ("moDrawingRefPlnData_c", "moRelMgr_c", "uoSketch"))
    terminal = relations - COMMON_SUFFIX_SIZE
    orientation = patterned.unique(definition, "*Front".encode("utf-16-le"))
    patterned.require(terminal == orientation - 1365, "The native Front view lost its terminal frame")
    old_xy, new_xy = (tuple(value / 1000 for value in data.view_xy_mm) for data in (old, new))
    old_scale, new_scale = old.view_scale, new.view_scale
    patterned._check_view_scale(new_scale)
    patterned.require(0. < new_xy[0] < .297 and 0. < new_xy[1] < .210, "Keep the Front view origin on its A4 sheet")
    patterned.read_view_scale_ratio(definition, terminal + 797, old_scale)
    for offset in (plane + 27, terminal + 773):
        _replace(definition, offset, old_xy, new_xy)
    for offset in (plane + 76, plane + 804):
        _replace(definition, offset, (*(-value / old_scale for value in old_xy), 0., 1. / old_scale),
                 (*(-value / new_scale for value in new_xy), 0., 1. / new_scale))
    _replace(definition, terminal + 608,
             (*(p - c * old_scale for p, c in zip((*old_xy, 0.), old.projection_center_m, strict=True)), old_scale),
             (*(p - c * new_scale for p, c in zip((*new_xy, 0.), new.projection_center_m, strict=True)), new_scale))
    if old_scale != new_scale:
        pack_into("<d", definition, plane + 43, 0. if new_scale == 1. else -0.)
        pack_into("<2d", definition, terminal + 797, new_scale, 1.)
    sketch_owner, = unpack_from("<I", definition, sketch + 14)
    if sketch_owner == 13:
        _replace(definition, sketch + 19, (*old_xy, 0., old_scale), (*new_xy, 0., new_scale))
    else:
        patterned.require(sketch_owner == 6 and unpack_from("<4d", definition, sketch + 19) == (0., 0., 0., old.sheet_scale),
                          "The final sketch does not belong to the Front view or sheet")

    original = unpack_from("<4d", definition, terminal + 741)
    local = tuple((coordinate - old_xy[i % 2]) / old_scale for i, coordinate in enumerate(original))
    patterned.require(all(map(isfinite, local)) and local[0] < local[2] and local[1] < local[3],
                      "The grid view has invalid rectangular bounds")
    resized = local
    if stock_spans:
        previous, chosen = stock_spans
        cx, cy, _ = old.projection_center_m
        patterned.require(patterned.close_points(local, (-cx, -cy, previous[0] - cx, previous[1] - cy)),
                          "The drawing outline no longer matches the original stock")
        resized = (*local[:2], local[2] + chosen[0] - previous[0], local[3] + chosen[1] - previous[1])
    if new.projection_center_m != old.projection_center_m:
        _replace(definition, plane + 1144, (old.projection_center_m[2],), (new.projection_center_m[2],))
        for offset in (plane + 1168, terminal + 1064):
            _replace(definition, offset, old.projection_center_m, new.projection_center_m)
        # The native rebuild uses an independent inverse transform for its saved point pair.
        for offset in (plane + 1217, terminal + 425):
            _replace(definition, offset, tuple(-value for value in old.projection_center_m),
                     tuple(-value for value in new.projection_center_m))
        resized = tuple(value + old.projection_center_m[i % 2] - new.projection_center_m[i % 2]
                        for i, value in enumerate(resized))

    def bounds(xy, scale, outline, margin=0.):
        x, y = xy
        return (x + outline[0] * scale - margin, y + outline[1] * scale - margin,
                x + outline[2] * scale + margin, y + outline[3] * scale + margin)

    padded = .0042
    for offset, margin in ((terminal + 709, padded), (terminal + 741, 0.), (terminal + 1291, 0.)):
        _replace(definition, offset, bounds(old_xy, old_scale, local, margin),
                 bounds(new_xy, new_scale, resized, margin))

    def summary(xy, scale, outline):
        left, bottom, right, top = bounds(xy, scale, outline, padded)
        return ((left + right) / 2, (bottom + top) / 2, 0., right, top, 0., left, bottom, 0.,
                hypot(right - left, top - bottom) / 2)

    expected, updated = summary(old_xy, old_scale, local), summary(new_xy, new_scale, resized)
    _move_summary(header, False, old.model_leaf, expected, updated)
    _move_summary(definition, True, old.model_leaf, expected, updated)


def move_rim(definition, edge, old, new):
    """Update the six copies of the dimensioned pattern rim."""
    dim = patterned.unique(definition, patterned.declaration("moRefDim1E_c"))
    for at in (dim - 100, dim - 76, dim - 52, dim - 28, edge.footer + 292, edge.footer + 340):
        _replace(definition, at, old.center_m[:2], new.center_m[:2])


def move_seed_row_point(definition, previous_origin, old_x, new_x, new_origin, *, seed=False, cap_height=None, at=None):
    if patterned.near(old_x, new_x) and previous_origin == new_origin:
        return
    if at is None:
        backup = patterned.unique(definition, patterned.declaration("moDimBackupDef_c"))
        # This independent point pair belongs to column 1 of the seed row.
        at = backup + (1542 if seed else 1517)
    raw, local = (unpack_from("<3d", definition, at + delta) for delta in (0, 24))
    patterned.require(patterned.close_points(raw, (old_x, .015, 0.))
                      and patterned.close_points(local[:2], (old_x - previous_origin[0], .015 - previous_origin[1])),
                      "The drawing lost its stored point on the seed row")
    pack_into("<d", definition, at, new_x)
    pack_into("<d", definition, at + 24, new_x - new_origin[0])
    if new_origin[1] != previous_origin[1]:
        pack_into("<d", definition, at + 32, .015 - new_origin[1])
    if cap_height is not None:
        pack_into("<d", definition, at + 40, cap_height - new_origin[2])


def rewrite(payload, data, position_mm, *, view_xy_mm, view_scale, center_m, seed_row_x, stock_spans=None,
            projection_center=None, grid_cell=None):
    codec = archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: entry.expanded for name, entry in archive.streams.items()}
    definition = bytearray(streams[patterned.DEFINITION])
    header = bytearray(streams["Header2"])
    edge = model_attachment(definition, data.model_leaf)
    radial = patterned.unique(definition, patterned.declaration("moDisplayRadialDim_c"))
    label_at = radial + 446
    original = unpack_from("<2d", definition, label_at)
    expected = leader(original, data)
    actual = unpack_from("<5d", definition, edge.footer + 236)
    patterned.require(patterned.close_points((*actual[:3], actual[4]), (*expected[:3], expected[4]))
                      and isfinite(actual[3]) and actual[3] > 1
                      and patterned.close_points(unpack_from("<3d", definition, edge.footer + 430), expected[:3]),
                      "The native diameter arrow does not match the original pattern rim")
    target = tuple(value / 1000 for value in position_mm)
    origin = data.projection_center_m if projection_center is None else projection_center
    edited = replace(data, view_xy_mm=view_xy_mm, view_scale=view_scale, center_m=center_m, projection_center_m=origin)
    if grid_cell is not None and grid_cell != data.grid_cell:
        column, row = grid_cell
        patterned.require(data.grid_cell != (0, 0) and 0 <= column < 6 and 0 <= row < 5 and (column or row),
                          "Select an existing cut created by the pattern")
        cut = drawing._cap_record(definition, edge.footer) - 67
        pack_into("<2I", definition, cut + 59, column, row)
        edited = replace(edited, occurrence=column, grid_cell=grid_cell)
    moved = (edited.view_xy_mm, edited.view_scale, origin) != (data.view_xy_mm, data.view_scale, data.projection_center_m)
    rim_moved = not patterned.close_points(center_m[:2], data.center_m[:2])
    if moved or stock_spans:
        move_view(header, definition, data, edited, stock_spans=stock_spans)
    if rim_moved:
        move_rim(definition, edge, data, edited)
    move_seed_row_point(definition, data.projection_center_m, *seed_row_x, origin,
                        seed=data.grid_cell == (0, 0),
                        cap_height=center_m[2] if projection_center is not None else None)
    if moved or rim_moved or not patterned.close_points(original, target):
        values = leader(target, edited)
        pack_into("<3d", definition, label_at, *target, -origin[2] * view_scale)
        pack_into("<5d", definition, edge.footer + 236, *values)
        pack_into("<3d", definition, edge.footer + 430, *values[:3])
    streams["Header2"] = bytes(header)
    updates = _pack_refs(streams, bytes(definition), data, read_attachment=model_attachment)
    written = parse(codec["rewrite_archive"](archive, updates, relocate=True))
    rebuilt = parse(omit_display(codec, parse(_omit_previews(written, parse))))
    checked = {name: entry.expanded for name, entry in rebuilt.streams.items()}
    readback = drawing.read(checked)
    patterned.require(patterned.close_points(readback.label_xy_mm, position_mm, 1e-8)
                      and patterned.close_points(readback.center_m[:2], edited.center_m[:2])
                      and patterned.close_points(readback.view_xy_mm, view_xy_mm, 1e-8)
                      and patterned.close_points(readback.projection_center_m, origin)
                      and replace(readback, center_m=edited.center_m, label_xy_mm=data.label_xy_mm,
                                  view_xy_mm=view_xy_mm, projection_center_m=origin) == edited,
                      "The saved drawing changed its selected pattern cell or view")
    return rebuilt.data


def write(doc, staged, published):
    from . import native_grid_pair_drawing as paired_drawing
    from .native_drawing import _model_path

    source = Path(doc.Meta["FreeWorksSource"]).resolve(strict=True)
    patterned.require(published.name.casefold() == source.name.casefold() and published.parent.resolve() != source.parent,
                      "Save the grid drawing under its original name in a new directory")
    original = source.read_bytes()
    patterned.require(sha256(original).hexdigest() == doc.Meta.get(patterned.SOURCE_HASH),
                      "The native drawing changed after Open")
    _, streams = patterned.read_streams(original)
    paired = paired_drawing.matches(streams)
    records = paired_drawing.read(streams) if paired else (drawing.read(streams),)
    source_part = _model_path(source, records[0].model_leaf)
    original_part = source_part.read_bytes()
    patterned.require(sha256(original_part).hexdigest() == doc.Meta.get(patterned.MODEL_HASH),
                      "The drawing member changed after Open")
    records = tuple(drawing.verify_sidecar(original_part, data) for data in records)
    _, native = patterned.read_streams(original_part)
    _, previous = read_drivers(native[HISTORY])

    page, = (obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage")
    view, = (obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewPart")
    dimensions = tuple(obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewDimension")
    patterned.require(len(dimensions) == len(records), "Keep the original drawing diameters")
    body, = view.Source
    associative = doc.Meta.get(drawing.ASSOCIATIVE_REFERENCE) == "1"
    tracked = associative and bool(doc.Meta.get(drawing.RIM_CELL) or doc.Meta.get(drawing.RIM_BINDINGS))
    version = doc.Meta.get(drawing.MODEL_STATE_VERSION)
    editable_stock = tracked and version == "3"
    model, active = drawing.model_state(doc, view, dimensions, associative=associative, tracked=tracked,
                                        restored=version in ("2", "3"), editable_stock=editable_stock)
    supported = replace(active, datum=previous.datum, pitches=previous.pitches,
                        forward=previous.forward if associative else active.forward,
                        counts=previous.counts if tracked else active.counts)
    if editable_stock:
        supported = replace(supported, width=previous.width, height=previous.height, depth=previous.depth)
    patterned.require(model == doc.Meta.get(drawing.MODEL_STATE) and supported.matches(previous),
                      "Native Save As supports the original Front view, diameter label, pattern settings and mirror offset")
    centers, positions = [], []
    for data, dimension in zip(records, dimensions, strict=True):
        xy = active.centers().get(data.grid_cell)
        patterned.require(xy is not None, "Keep the dimensioned pattern cells on the plate")
        center = (*xy, active.depth)
        current = replace(data, center_m=center)
        if associative:
            drawing.check_reference(view, dimension, current)
        else:
            # Drawings opened by the prior development build used a projected index.
            edge = patterned.projected_bore(view, current)
            rim_moved = not patterned.close_points(center[:2], data.center_m[:2])
            patterned.require(rim_moved or dimension.References2D == [(view, (f"Edge{edge}",))],
                              "The drawing diameter no longer references the selected notch")
        positions.append((view.X.Value + dimension.X.Value, view.Y.Value + dimension.Y.Value))
        centers.append(center)
    seed_row_x = tuple(grid.centers()[(1, 0)][0] for grid in (previous, active))
    old_spans, new_spans = (grid.plate_size[:2] for grid in (previous, active))
    stock_spans = None if patterned.close_points(old_spans, new_spans) else (old_spans, new_spans)
    opts = dict(view_xy_mm=(view.X.Value, view.Y.Value), view_scale=view.Scale,
                seed_row_x=seed_row_x, stock_spans=stock_spans)
    if paired:
        saved = paired_drawing.rewrite(original, positions, centers=centers, **opts)
    else:
        saved = rewrite(original, records[0], positions[0], center_m=centers[0], **opts)
    target_part = staged.with_name(records[0].model_leaf)
    write_member(body, original_part, target_part, active)
    staged_part = target_part.read_bytes()
    for data, center in zip(records, centers, strict=True):
        drawing.verify_sidecar(staged_part, replace(data, center_m=center))
    patterned.require(source.read_bytes() == original and source_part.read_bytes() == original_part,
                      "The original drawing or member changed during Save As")
    staged.write_bytes(saved)
