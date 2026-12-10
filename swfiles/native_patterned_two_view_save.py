# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save independent Front and Top placements and their shared patterned bore."""

from dataclasses import replace
from fractions import Fraction
from hashlib import sha256
from math import hypot, isclose, isfinite
from pathlib import Path
from struct import pack, pack_into
from xml.sax.saxutils import escape, unescape

from . import native_patterned_drawing as drawing
from . import native_patterned_two_view_drawing as two_view
from .native_archive_cache import omit_display
from .native_drawing_copy_refs import _path, _write_wide
from .native_drawing_sheet_model_edit import CACHES, _omit_previews
from .native_patterned_cut_radius_records import archive_codec
from .native_patterned_drawing_view_records import _move_summary, _replace


HEADER = "Header2"
DISPLAY = "Contents/DisplayLists"
PROPS = "docProps/ISolidWorksInformation.xml"
MARGIN = .0042
FRONT_CIRCLE_ALIAS = 0x80E5


def _live_view_scale(scale, previous=None):
    """Preserve the source scale or resolve short ratios across FreeCAD's platform rounding."""
    drawing._check_view_scale(scale)
    if previous is not None and isclose(scale, previous, rel_tol=1e-15):
        return previous
    ratio = float(Fraction(scale).limit_denominator(100))
    return ratio if isclose(scale, ratio, rel_tol=1e-15) else scale


def _outline(xy, half_width, half_height):
    x, y = xy
    return x - half_width, y - half_height, x + half_width, y + half_height


def _summary(front, top, front_half, top_width, top_height, *, aligned=False):
    left, low, right, high = _outline(front, front_half, front_half)
    tleft, tlow, tright, thigh = _outline(top, top_width, top_height)
    left, low, right, high = min(left, tleft), min(low, tlow), max(right, tright), max(high, thigh)
    if aligned:
        # Native projection groups bound the combined rectangle as one object.
        half_width, half_height = (right - left) / 2, (high - low) / 2
        return (left + half_width, low + half_height, 0., right, high, 0., left, low, 0.,
                hypot(half_width, half_height))
    front_radius = hypot(front_half, front_half)
    top_radius = hypot(top_width, top_height)
    delta = top[0] - front[0], top[1] - front[1]
    distance = hypot(*delta)
    if front_radius >= distance + top_radius:
        center, radius = front, front_radius
    elif top_radius >= distance + front_radius:
        center, radius = top, top_radius
    else:
        # Merge the two padded view circles. Rectangle bounds are their separate union.
        radius = (distance + front_radius + top_radius) / 2
        fraction = (radius - front_radius) / distance
        center = front[0] + delta[0] * fraction, front[1] + delta[1] * fraction
    return (*center, 0., right, high, 0., left, low, 0., radius)


def _move_view_summary(streams, data, front_xy_mm, front_scale, top_xy_mm, top_scale, *, aligned=False):
    front, top = data.front, data.top
    old_front = tuple(value / 1000 for value in front.view_xy_mm)
    new_front = tuple(value / 1000 for value in front_xy_mm)
    old_top = tuple(value / 1000 for value in top.xy_mm)
    new_top = tuple(value / 1000 for value in top_xy_mm)
    width, height = top.size_mm
    before = _summary(old_front, old_top, width * front.view_scale / 2000 + MARGIN,
                      width * top.scale / 2000 + MARGIN, height * top.scale / 2000 + MARGIN, aligned=aligned)
    after = _summary(new_front, new_top, width * front_scale / 2000 + MARGIN,
                     width * top_scale / 2000 + MARGIN, height * top_scale / 2000 + MARGIN, aligned=aligned)
    header, definition = (bytearray(streams[name]) for name in (HEADER, drawing.DEFINITION))
    _move_summary(header, False, front.model_leaf, before, after, aliases=two_view.OWNER_ALIASES)
    _move_summary(definition, True, front.model_leaf, before, after, aliases=two_view.OWNER_ALIASES)
    return {HEADER: bytes(header), drawing.DEFINITION: bytes(definition)}


def _move_top(streams, top, xy_mm, new_scale, *, projected=False):
    old = tuple(value / 1000 for value in top.xy_mm)
    new = tuple(value / 1000 for value in xy_mm)
    half_width, half_height = (value * top.scale / 2000 for value in top.size_mm)
    new_width, new_height = (value * new_scale / 2000 for value in top.size_mm)
    actual_old, actual_new = _outline(old, half_width, half_height), _outline(new, new_width, new_height)
    padded_old = _outline(old, half_width + MARGIN, half_height + MARGIN)
    padded_new = _outline(new, new_width + MARGIN, new_height + MARGIN)
    left, low, right, high = padded_new
    drawing.require(all(map(isfinite, new)) and 0 < left < right < .297 and 0 < low < high < .210,
                    "The Top outline must fit on landscape A4")
    definition = bytearray(streams[drawing.DEFINITION])
    fields = top.records
    for at in (fields.primary_xy, fields.secondary_xy, fields.sketch_xy):
        _replace(definition, at, old, new)
    for at in fields.inverse_xy:
        _replace(definition, at, tuple(-value / top.scale for value in old),
                 tuple(-value / new_scale for value in new))
    _replace(definition, fields.paper_matrix + 72, (old[0], old[1] + half_height), (new[0], new[1] + new_height))
    _replace(definition, fields.paper_bounds - 32, padded_old, padded_new)
    late_bounds = fields.late_bounds if projected else fields.paper_bounds + 550
    for at in (fields.paper_bounds, late_bounds):
        _replace(definition, at, actual_old, actual_new)

    rescale = new_scale != top.scale
    if rescale:
        previous_zero = 0. if top.scale == 1. else -0.
        new_zero = 0. if new_scale == 1. else -0.
        _replace(definition, fields.primary_xy + 16, (previous_zero,), (new_zero,))
        for at in fields.inverse_xy:
            _replace(definition, at + 16, (-previous_zero, 1. / top.scale), (-new_zero, 1. / new_scale))
        pack_into("<2d", definition, fields.ratio, *drawing.view_scale_ratio(new_scale))
        for at in (fields.paper_matrix + 96, fields.sketch_xy + 24):
            _replace(definition, at, (top.scale,), (new_scale,))

    changes = {drawing.DEFINITION: bytes(definition)}
    if DISPLAY in streams and not projected:
        display = bytearray(streams[DISPLAY])
        cache, duplicate = fields.display_xy
        for at in (cache, duplicate):
            _replace(display, at, old, new)
        _replace(display, cache + 37, padded_old, padded_new)
        _replace(display, cache + 69, actual_old, actual_new)
        if rescale:
            _replace(display, cache - 10, (top.scale,), (new_scale,))
            _replace(display, duplicate + 16, (previous_zero, top.scale), (new_zero, new_scale))
        changes[DISPLAY] = bytes(display)
    return changes


def _portable_refs(streams, data):
    front = data.front
    leaf = _write_wide(front.model_leaf)
    definition = streams[drawing.DEFINITION]
    header = streams[HEADER]
    surface_alias, header_alias = two_view.OWNER_ALIASES
    _, hstart, hend = drawing.external_model_slot(header, 0, pack("<H", surface_alias))
    _, start, end = drawing.external_model_slot(definition, 53, pack("<H", header_alias))
    owner = drawing.edge_attachment(definition, front.model_leaf, owner_aliases=two_view.OWNER_ALIASES).owner
    if owner is not None:
        drawing.require(end < owner[1], "The copied bore overlaps the drawing model reference")
        definition = definition[:owner[1]] + leaf + definition[owner[2]:]
    definition = definition[:start] + leaf + definition[end:]
    changes = {HEADER: header[:hstart] + leaf + header[hend:], drawing.DEFINITION: definition}

    props = streams[PROPS]
    prefix = b"<vt:lpstr>2:@@"
    start = drawing.unique(props, prefix) + len(prefix)
    end = props.index(b"</vt:lpstr>", start)
    fields = unescape(props[start:end].decode("utf-8")).split("@")
    drawing.require(len(fields) == 10, "Expected the two native view index records")
    names = set()
    for at in (0, 5):
        config, index, path, name, sheet = fields[at:at + 5]
        model = _path(path, ".sldprt", permit_leaf=True)
        drawing.require((config, index, sheet) == ("Default", "0", front.sheet)
                        and model.name.casefold() == front.model_leaf.casefold(),
                        "The native view index has a different model or configuration")
        names.add(name)
        fields[at + 2] = front.model_leaf
    drawing.require(names == {front.view, data.top.name}, "Unexpected native view index names")
    changes[PROPS] = props[:start] + escape("@".join(fields)).encode("utf-8") + props[end:]

    vertices = streams.get(drawing.VERTICES)
    if vertices is not None:
        light = drawing.unique(vertices, drawing.declaration("moAmbientLight_c"))
        owner = light - 8
        matches = []
        for at in range(max(0, owner - 512), owner - 3):
            if vertices.startswith(b"\xff\xfe\xff", at) and at + 4 + 2 * vertices[at + 3] == owner:
                raw, _ = drawing._wide(vertices, at)
                model = _path(raw, ".sldprt", permit_leaf=True)
                if model.name.casefold() == front.model_leaf.casefold():
                    matches.append(at)
        drawing.require(len(matches) == 1, "The shared vertex cache has no unique linked model owner")
        changes[drawing.VERTICES] = vertices[:matches[0]] + leaf + vertices[owner:]
    return changes


def rewrite(payload, xy_mm, *, label_xy_mm=None, radius_m=None, top_scale=None,
            front_xy_mm=None, front_scale=None):
    from . import native_patterned_projected_drawing as projected_drawing
    from .native_drawing_radius_records import edit_pmi
    from .native_patterned_drawing_label_records import move as move_label
    from .native_patterned_drawing_radius_records import resize
    from .native_patterned_drawing_view_records import move_two_view_front

    codec = archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: entry.expanded for name, entry in archive.streams.items()}
    projected = projected_drawing.matches(streams)
    read = projected_drawing.read if projected else two_view.read
    original = read(streams)
    front, top = original.front, original.top
    if front_xy_mm is None or drawing.close_points(front_xy_mm, front.view_xy_mm, 1e-7):
        front_xy_mm = front.view_xy_mm
    front_scale = front.view_scale if front_scale is None else front_scale
    top_scale = top.scale if top_scale is None else top_scale
    drawing._check_view_scale(front_scale)
    drawing._check_view_scale(top_scale)
    if projected:
        drawing.require(drawing.near(xy_mm[0], front_xy_mm[0], 1e-7) and top_scale == front_scale
                        and xy_mm[1] > front_xy_mm[1],
                        "Keep the projected Top above and aligned to Front at the shared scale")
    move_front = (front_xy_mm, front_scale) != (front.view_xy_mm, front.view_scale)
    move_top = top_scale != top.scale or not drawing.close_points(xy_mm, top.xy_mm, 1e-7)
    if not move_top:
        xy_mm = top.xy_mm
    if label_xy_mm is None and move_front:
        label_xy_mm = tuple(new + (label - old) * front_scale / front.view_scale
                            for new, label, old in zip(front_xy_mm, front.label_xy_mm, front.view_xy_mm, strict=True))
    elif label_xy_mm is None or drawing.close_points(label_xy_mm, front.label_xy_mm, 1e-7):
        label_xy_mm = front.label_xy_mm
    if radius_m is None or drawing.near(radius_m, front.radius_m):
        radius_m = front.radius_m
    drawing.require(isfinite(radius_m) and radius_m > 0., "Expected a positive driving bore radius")
    resize_bore = radius_m != front.radius_m
    redraw_front = move_front or resize_bore or label_xy_mm != front.label_xy_mm
    changes = {}
    if move_front or move_top:
        changes.update(_move_view_summary(streams, original, front_xy_mm, front_scale, xy_mm, top_scale,
                                          aligned=projected))
    if move_top:
        changes.update(_move_top({**streams, **changes}, top, xy_mm, top_scale, projected=projected))
    if redraw_front:
        definition = changes.get(drawing.DEFINITION, streams[drawing.DEFINITION])
        definition = move_label(definition, front, label_xy_mm, radius_m,
                                view_xy_mm=front_xy_mm if move_front else None,
                                view_scale=front_scale if move_front else None, owner_aliases=two_view.OWNER_ALIASES)
        if resize_bore:
            attachment = drawing.edge_attachment(definition, front.model_leaf, owner_aliases=two_view.OWNER_ALIASES)
            # The measured inline projected owner leaves one fewer preceding archive allocation.
            circle_alias = FRONT_CIRCLE_ALIAS - (projected and attachment.owner is None)
            definition = resize(definition, front, radius_m, owner_aliases=two_view.OWNER_ALIASES,
                                circle_alias=circle_alias)
            changes[drawing.PMI] = edit_pmi(streams[drawing.PMI], front.radius_m, radius_m)
        if move_front:
            resized = replace(original, front=replace(front, radius_m=radius_m))
            definition = move_two_view_front(definition, resized, front_xy_mm, view_scale=front_scale,
                                             projected=projected)
        changes[drawing.DEFINITION] = definition
    portable = {**streams, **changes}
    if resize_bore:
        portable.pop(drawing.VERTICES, None)
    changes.update(_portable_refs(portable, original))
    data = codec["rewrite_archive"](archive, changes, relocate=True)
    caches = CACHES if resize_bore else CACHES - {drawing.VERTICES}
    result = parse(_omit_previews(parse(data), parse, names=caches))
    if redraw_front or projected and move_top:
        result = parse(omit_display(codec, result))
    checked = read({name: entry.expanded for name, entry in result.streams.items()})
    drawing.require(replace(checked.front, label_xy_mm=front.label_xy_mm, radius_m=front.radius_m,
                            view_xy_mm=front.view_xy_mm, view_scale=front.view_scale) == front
                    and drawing.close_points(checked.front.label_xy_mm, label_xy_mm, 1e-7)
                    and drawing.near(checked.front.radius_m, radius_m)
                    and drawing.close_points(checked.front.view_xy_mm, front_xy_mm, 1e-7)
                    and checked.front.view_scale == front_scale
                    and replace(checked.top, xy_mm=top.xy_mm, scale=top.scale, records=top.records) == top
                    and drawing.close_points(checked.top.xy_mm, xy_mm, 1e-7)
                    and checked.top.scale == top_scale,
                    "The saved view frames or their shared model and Front attachment disagree")
    return result.data


def write(doc, staged, published):
    import FreeCAD as App

    from . import native_patterned_projected_drawing as projected_drawing
    from .native_drawing import _model_path
    from .native_drawing_diameter import DIMENSION_FORMAT
    from .native_export import _author_combined_fillet, _combined_fillet_dimensions, _same_solid
    from .native_patterned_cut_count_records import inspect_count
    from .native_patterned_cut_layout import Layout
    from .native_patterned_cut_radius_author import authored_variant
    from .native_patterned_cut_radius_records import rewrite as write_part
    from .native_patterned_drawing_save import _check_authored_support, _part_layout

    source = Path(doc.Meta["FreeWorksSource"]).resolve(strict=True)
    drawing.require(published.name.casefold() == source.name.casefold() and published.parent.resolve() != source.parent,
                    "Keep the original drawing name and save its bundle in a new folder")
    original = source.read_bytes()
    drawing.require(sha256(original).hexdigest() == doc.Meta.get(drawing.SOURCE_HASH),
                    "The native drawing changed after Open")
    _, streams = drawing.read_streams(original)
    projected = projected_drawing.matches(streams)
    data = projected_drawing.read(streams) if projected else two_view.read(streams)
    page, = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    dimension, = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewDimension"]
    marker = drawing.PROJECTED_TOP_MARKER if projected else drawing.TOP_MARKER
    drawing.require(page.Label == data.front.sheet and page.Scale == data.front.sheet_scale
                    and doc.Meta.get(marker) == data.top.name,
                    "Keep the original sheet and Front and Top views")
    if projected:
        group = doc.getObject("ProjectionGroup")
        drawing.require(len(page.Views) == 2 and group in page.Views and group.TypeId == "TechDraw::DrawProjGroup"
                        and str(group.ProjectionType) == str(page.ProjectionType) == "Third angle"
                        and str(group.ScaleType) == "Custom" and not group.AutoDistribute and not group.ExpressionEngine
                        and drawing.near(group.Rotation, 0.) and len(group.Views) == 2,
                        "Keep the original aligned third-angle projection group")
        front = group.Anchor
        top, = [item for item in group.Views if item != front]
        body, = group.Source
        drawing.require(drawing.close_points((front.X.Value, front.Y.Value, top.X.Value),
                        (0., 0., 0.), 1e-7) and top.Y.Value > 0., "Keep Top aligned above its Front parent")
        front_xy = group.X.Value, group.Y.Value
        top_xy = front_xy[0], front_xy[1] + top.Y.Value
        front_scale = top_scale = _live_view_scale(group.Scale, data.front.view_scale)
        view_type = "TechDraw::DrawProjGroupItem"
    else:
        front, top = doc.getObject("FrontView"), doc.getObject("TopView")
        drawing.require(len(page.Views) == 3 and front in page.Views and top in page.Views,
                        "Keep the original two independent drawing views")
        body, = front.Source
        front_xy = front.X.Value, front.Y.Value
        top_xy = top.X.Value, top.Y.Value
        front_scale = _live_view_scale(front.Scale, data.front.view_scale)
        top_scale = _live_view_scale(top.Scale, data.top.scale)
        view_type = "TechDraw::DrawViewPart"
    for view, label, direction in ((front, data.front.view, App.Vector(0, 0, 1)),
                                   (top, data.top.name, App.Vector(0, 1, 0))):
        drawing.require(view.TypeId == view_type and view.Label == label
                        and (view.Source in ([], [body]) if projected else view.Source == [body])
                        and (view.Direction - direction).Length < 1e-8
                        and (view.XDirection - App.Vector(1, 0, 0)).Length < 1e-8
                        and (projected or str(view.ScaleType) == "Custom") and not view.ExpressionEngine,
                        "Keep the original Top and Front model and orientation")
    model = _model_path(source, data.front.model_leaf)
    part = model.read_bytes()
    occurrence = int(doc.Meta[drawing.MARKER])
    drawing.require(sha256(part).hexdigest() == doc.Meta.get(drawing.MODEL_HASH)
                    and drawing.verify_sidecar(part, data.front) == occurrence,
                    "The drawing's linked part or selected bore changed after Open")
    count = inspect_count(drawing.read_streams(part)[1]).count
    outer, depth, x, y, radius_mm, pitch, fillet = _combined_fillet_dimensions(body, driving_cut=True,
                                                                            instances=count)
    radius_m = data.front.radius_m if drawing.near(radius_mm / 1000, data.front.radius_m) else radius_mm / 1000
    target_front = replace(data.front, radius_m=radius_m)
    edge = drawing.projected_bore(front, target_front)
    label_xy = front_xy[0] + dimension.X.Value, front_xy[1] + dimension.Y.Value
    drawing.require(dimension.Type == "Diameter" and str(dimension.MeasureType) == "Projected"
                    and dimension.References2D == [(front, (f"Edge{edge}",))] and not dimension.References3D
                    and dimension.FormatSpec == DIMENSION_FORMAT and not dimension.Arbitrary
                    and not dimension.ArbitraryTolerances and not dimension.TheoreticalExact
                    and not dimension.Inverted and not dimension.AngleOverride and not dimension.ExpressionEngine
                    and not dimension.OverTolerance.Value and not dimension.UnderTolerance.Value,
                    "Keep the original diameter attached to the Front bore")
    saved = rewrite(original, top_xy, label_xy_mm=label_xy, radius_m=radius_m,
                    top_scale=top_scale, front_xy_mm=front_xy, front_scale=front_scale)
    output_part = staged.with_name(data.front.model_leaf)
    support = tuple(value / 1000 for value in (outer, depth, x, y, pitch, fillet))
    if radius_m == data.front.radius_m:
        output_part.write_bytes(part)
    elif authored_variant(part) == "linked":
        _check_authored_support(part, Layout(*support), data.front.radius_m)
        _author_combined_fillet(body, output_part, reference_ready=True)
    else:
        layout, source_radius = _part_layout(part)
        measured = (layout.outer, layout.depth, layout.x, layout.y, layout.pitch, layout.fillet)
        drawing.require(drawing.close_points(support, measured, 1e-10)
                        and drawing.near(source_radius, data.front.radius_m),
                        "Keep the companion boss, cut position, pitch and fillet dimensions")
        output_part.write_bytes(write_part(part, radius_m * 1000, layout, instances=count))
    drawing.require(drawing.verify_sidecar(output_part.read_bytes(), target_front) == occurrence
                    and _same_solid(body, output_part),
                    "The saved companion does not match its editable tree or bore attachment")
    drawing.require(source.read_bytes() == original and model.read_bytes() == part,
                    "The native drawing or linked part changed during Save As")
    staged.write_bytes(saved)
