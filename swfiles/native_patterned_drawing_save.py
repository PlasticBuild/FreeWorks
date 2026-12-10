# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the measured patterned diameter drawing and its editable linked part."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from xml.sax.saxutils import escape, unescape

from . import native_patterned_drawing as drawing
from .native_archive_cache import omit_display
from .native_drawing_copy_refs import _path, _write_wide
from .native_drawing_sheet_model_edit import _omit_previews
from .native_patterned_cut_radius_records import archive_codec


PROPS = "docProps/ISolidWorksInformation.xml"
HEADER = "Header2"


def _pack_refs(streams, definition, data, *, read_attachment=drawing.edge_attachment):
    """Turn only the typed model owner slots into an adjacent leaf."""
    leaf = _write_wide(data.model_leaf)
    replacements = {}
    for name, payload, base, alias in ((HEADER, streams[HEADER], 0, b"\x2c\x80"),
                                        (drawing.DEFINITION, definition, 53, b"\x2e\x80")):
        _owner, start, end = drawing.external_model_slot(payload, base, alias)
        if name == drawing.DEFINITION:
            owner = read_attachment(payload, data.model_leaf).owner
            if owner:
                payload = payload[:owner[1]] + leaf + payload[owner[2]:]
        replacements[name] = payload[:start] + leaf + payload[end:]

    props = streams[PROPS]
    begin = b"<vt:lpstr>1:@@Default@0@"
    after = f"@{escape(data.view)}@{escape(data.sheet)}</vt:lpstr>".encode("utf-8")
    start = drawing.unique(props, begin) + len(begin)
    stop = props.index(after, start)
    model = _path(unescape(props[start:stop].decode("utf-8")), ".sldprt", permit_leaf=True)
    drawing.require(model.name.casefold() == data.model_leaf.casefold(), "The drawing's indexed model disagrees")
    replacements[PROPS] = props[:start] + escape(data.model_leaf).encode("utf-8") + props[stop:]
    return replacements


def rewrite(payload, position_mm, radius_m=None, *, view_xy_mm=None, view_scale=None):
    from .native_patterned_drawing_label_records import move

    codec = archive_codec()
    parse = codec["parse_archive"]
    archive = parse(payload)
    streams = {name: entry.expanded for name, entry in archive.streams.items()}
    data = drawing.read(streams)
    radius_m = data.radius_m if radius_m is None or drawing.near(radius_m, data.radius_m) else radius_m
    if view_xy_mm is None or drawing.close_points(view_xy_mm, data.view_xy_mm, 1e-7):
        view_xy_mm = data.view_xy_mm
    view_scale = data.view_scale if view_scale is None else view_scale
    drawing._check_view_scale(view_scale)
    placement_changed = (view_xy_mm, view_scale) != (data.view_xy_mm, data.view_scale)
    definition = move(streams[drawing.DEFINITION], data, position_mm, radius_m,
                      view_xy_mm=view_xy_mm if placement_changed else None,
                      view_scale=view_scale if placement_changed else None)
    updates = {}
    if radius_m != data.radius_m:
        from .native_drawing_radius_records import edit_pmi
        from .native_patterned_drawing_radius_records import resize

        definition = resize(definition, data, radius_m)
        updates[drawing.PMI] = edit_pmi(streams[drawing.PMI], data.radius_m, radius_m)
    if placement_changed:
        from .native_patterned_drawing_view_records import move as move_view

        streams[HEADER], definition = move_view(streams[HEADER], definition, replace(data, radius_m=radius_m),
                                                view_xy_mm, view_scale=view_scale)
    updates.update(_pack_refs(streams, definition, data))
    written = codec["rewrite_archive"](archive, updates, relocate=True)
    rebuilt = parse(omit_display(codec, parse(_omit_previews(parse(written), parse))))
    checked = {name: entry.expanded for name, entry in rebuilt.streams.items()}
    readback = drawing.read(checked)
    drawing.require(drawing.close_points(readback.label_xy_mm, position_mm, 1e-8)
                    and drawing.near(readback.radius_m, radius_m)
                    and drawing.close_points(readback.view_xy_mm, view_xy_mm, 1e-8)
                    and readback.view_scale == view_scale
                    and replace(readback, label_xy_mm=data.label_xy_mm, radius_m=data.radius_m,
                                view_xy_mm=data.view_xy_mm, view_scale=data.view_scale) == data,
                    "The saved drawing changed its native dimension or model attachment")
    return rebuilt.data


def _part_layout(payload):
    from .native_patterned_cut_center_records import inspect_center
    from .native_patterned_cut_count_records import inspect_count
    from .native_patterned_cut_fillet_records import inspect_fillet
    from .native_patterned_cut_layout import Layout
    from .native_patterned_cut_pitch_records import inspect_pitch
    from .native_patterned_cut_radius_records import inspect

    _, streams = drawing.read_streams(payload)
    center = inspect_center(streams)
    pitch = inspect_pitch(streams, center.x_m)
    fillet = inspect_fillet(streams)
    layout = Layout(fillet.outer_m, fillet.depth_m, center.x_m, center.y_m, pitch.value_m, fillet.value_m)
    count = inspect_count(streams).count
    return layout, inspect(streams, layout, instances=count).value_m


def _check_authored_support(payload, layout, radius_m):
    from .native_patterned_cut_count_records import inspect_count
    from .native_patterned_cut_radius_geometry import geometry, reader, xt
    from .native_patterned_cut_radius_records import PARTITION, inspect_driver
    from .native_patterned_cut_radius_rollback import frames

    _, streams = drawing.read_streams(payload)
    count = inspect_count(streams).count
    stored, driving, _ = inspect_driver(streams, layout, instances=count)
    drawing.require(driving and drawing.near(stored, radius_m), "The linked Sketch2 radius changed after Open")
    active, = frames(streams[PARTITION], variable=True)
    geometry(reader()["decode"](xt, active[2]), radius_m, layout, count)


def write(doc, staged, published):
    import FreeCAD as App

    from .native_drawing import _model_path
    from .native_drawing_diameter import DIMENSION_FORMAT
    from .native_export import _author_combined_fillet, _combined_fillet_dimensions, _same_solid
    from .native_patterned_cut_count_records import inspect_count
    from .native_patterned_cut_layout import Layout
    from .native_patterned_cut_radius_author import authored_variant
    from .native_patterned_cut_radius_records import rewrite as write_part

    source = Path(doc.Meta["FreeWorksSource"]).resolve(strict=True)
    drawing.require(published.name.casefold() == source.name.casefold() and published.parent.resolve() != source.parent,
                    "Keep the original drawing name and save its bundle in a new folder")
    original = source.read_bytes()
    drawing.require(sha256(original).hexdigest() == doc.Meta.get(drawing.SOURCE_HASH),
                    "The native drawing changed after Open")
    _, streams = drawing.read_streams(original)
    data = drawing.read(streams)
    source_part = _model_path(source, data.model_leaf)
    original_part = source_part.read_bytes()
    drawing.require(sha256(original_part).hexdigest() == doc.Meta.get(drawing.MODEL_HASH)
                    and drawing.verify_sidecar(original_part, data) == int(doc.Meta[drawing.MARKER]),
                    "The drawing's linked part or selected bore changed after Open")

    page, = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    view, = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewPart"]
    dimension, = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewDimension"]
    body, = view.Source
    drawing.require(len(page.Views) == 2 and page.Label == data.sheet and view.Label == data.view
                    and drawing.near(page.Scale, data.sheet_scale)
                    and str(view.ScaleType) == "Custom" and view.Direction == App.Vector(0, 0, 1)
                    and view.XDirection == App.Vector(1, 0, 0) and not view.ExpressionEngine,
                    "Keep the original A4 sheet and Front orientation with a custom scale")
    occurrences = int(body.Tip.Base[0].BaseFeature.Occurrences)
    outer, depth, x, y, radius_mm, pitch, fillet = _combined_fillet_dimensions(
        body, driving_cut=True, instances=occurrences)
    linked_authoring = authored_variant(original_part) == "linked"
    support = (outer, depth, x, y, pitch, fillet)
    if linked_authoring:
        native_layout = Layout(*(value / 1000 for value in support))
        radius = data.radius_m
        _check_authored_support(original_part, native_layout, radius)
    else:
        native_layout, radius = _part_layout(original_part)
        expected = (native_layout.outer, native_layout.depth, native_layout.x, native_layout.y,
                    native_layout.pitch, native_layout.fillet)
        drawing.require(drawing.close_points(support, tuple(value * 1000 for value in expected), 1e-7),
                        "Keep the companion boss, cut position, pitch and fillet dimensions")
    radius_m = radius if drawing.near(radius_mm / 1000, radius) else radius_mm / 1000
    view_xy_mm = (view.X.Value, view.Y.Value)
    target_data = replace(data, radius_m=radius_m, view_xy_mm=view_xy_mm, view_scale=view.Scale)
    edge = drawing.projected_bore(view, target_data)
    drawing.require(dimension.Type == "Diameter" and str(dimension.MeasureType) == "Projected"
                    and dimension.References2D == [(view, (f"Edge{edge}",))] and not dimension.References3D
                    and dimension.FormatSpec == DIMENSION_FORMAT and not dimension.Arbitrary
                    and not dimension.ArbitraryTolerances and not dimension.TheoreticalExact
                    and not dimension.Inverted and not dimension.AngleOverride and not dimension.ExpressionEngine
                    and not dimension.OverTolerance.Value and not dimension.UnderTolerance.Value,
                    "Keep the original reference diameter attached to the intended bore")
    position = (view.X.Value + dimension.X.Value, view.Y.Value + dimension.Y.Value)
    saved = rewrite(original, position, radius_m, view_xy_mm=view_xy_mm, view_scale=view.Scale)
    target_part = staged.with_name(data.model_leaf)
    placement_changed = view.Scale != data.view_scale or not drawing.close_points(view_xy_mm, data.view_xy_mm, 1e-7)
    keep_part = (placement_changed and radius_m == radius
                 and inspect_count(drawing.read_streams(original_part)[1]).count == occurrences)
    if keep_part:
        part_snapshot = original_part
        target_part.write_bytes(part_snapshot)
    elif linked_authoring:
        _author_combined_fillet(body, target_part, reference_ready=True)
        part_snapshot = target_part.read_bytes()
    else:
        part_snapshot = write_part(original_part, radius_m * 1000, native_layout, instances=occurrences)
        target_part.write_bytes(part_snapshot)
    drawing.require(drawing.verify_sidecar(part_snapshot, target_data) == int(doc.Meta[drawing.MARKER]),
                    "The saved linked part did not preserve ownership of the selected bore")
    drawing.require(_same_solid(body, target_part), "The saved part does not match its editable tree")
    drawing.require(source.read_bytes() == original and source_part.read_bytes() == original_part,
                    "The native drawing or linked part changed during Save As")
    staged.write_bytes(saved)
