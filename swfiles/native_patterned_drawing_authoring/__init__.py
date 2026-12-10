# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a native A4 Front drawing and its editable patterned part."""

from dataclasses import replace
from pathlib import Path, PureWindowsPath
from struct import unpack_from

from .. import native_front_drawing, native_patterned_drawing as drawing
from ..native_drawing_radius_records import formatted_diameter
from ..native_patterned_cut_attribution import _face_roles
from ..native_patterned_cut_count_records import inspect_count
from ..native_patterned_cut_layout import Layout
from ..native_patterned_cut_owner import MANAGER, _owner
from ..native_patterned_cut_radius_geometry import linked, reader, xt
from ..native_patterned_cut_radius_records import HEADER, PARTITION, inspect_driver
from ..sw2fc import partition

from .assembly import DefinitionSegments, DrawingParameters, assemble, assemble_definition
from .emit_definition_managers import ManagerLayout, StyleLayout, emit_definition_managers, emit_definition_style_tail
from .emit_definition_prefix import DrawingIdentity, emit_definition_prefix
from .envelope import Book, build_patterned_envelope
from .patterned_center_mark import emit_center_mark
from .patterned_model_edge_roster import EdgeClassLayout, ProducerEpochs, emit_model_edge_roster, emit_two_view_edge_roster
from .patterned_projection_plane import PlaneLayout, emit_projection_prefix, emit_projection_suffix, require_a4_position
from .patterned_projection_records import extrema, extremum_point, hole_array, reference_model
from .patterned_rd1_records import dimension_records


VIEW_XY = (140., 102.)
# Allocations for an inline model owner in a fresh single-view drawing.
COMPONENT_OWNERS = {
    2: (2409, (1379, 1795948659, 373, 59), 64),
    3: (2418, (373, 1795956320, 133, 63), 63),
    4: (2377, (373, 1795956325, 133, 67), 64),
}


def _view_parts(doc):
    pages = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    if len(pages) != 1 or len(pages[0].Views) not in (2, 3):
        return None
    page = pages[0]
    dimensions = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewDimension"]
    if len(dimensions) != 1:
        return None
    dimension = dimensions[0]
    groups = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawProjGroup"]
    group = None
    top = None
    if groups:
        if len(groups) != 1 or len(page.Views) != 2:
            return None
        group = groups[0]
        view = group.Anchor
        if len(group.Views) != 2 or view not in group.Views or str(view.Type) != "Front":
            return None
        top, = [child for child in group.Views if child != view]
        if str(top.Type) != "Top":
            return None
        source = group.Source
    else:
        views = [obj for obj in page.Views if obj.TypeId == "TechDraw::DrawViewPart"]
        if len(views) != len(page.Views) - 1:
            return None
        view = views[0]
        if len(views) == 2:
            reference_views = [view for view, _ in dimension.References2D if view in views]
            if len(reference_views) != 1:
                return None
            view = reference_views[0]
            top, = [candidate for candidate in views if candidate != view]
            if top.Source != view.Source:
                return None
        source = view.Source
    if len(source) != 1:
        return None
    body = source[0]
    if (body.TypeId != "PartDesign::Body" or body.Tip is None or body.Tip.TypeId != "PartDesign::Fillet"
            or not body.Tip.Base[0] or body.Tip.Base[0].TypeId != "PartDesign::Mirrored"
            or dimension.Type != "Diameter"):
        return None
    return page, view, dimension, body, top, group


def matches_authoring(doc):
    return not doc.Meta.get("FreeWorksSourceKind") and _view_parts(doc) is not None


def _model_identity(part_bytes, book, layout, radius, center, instances, occurrence):
    kind, streams = drawing.read_streams(part_bytes)
    drawing.require(kind == "modern" and inspect_count(streams).count == instances,
                    "The authored part's stored instance count disagrees with the drawing")
    measured, driving, _ = inspect_driver(streams, layout, instances=instances)
    drawing.require(driving and drawing.near(measured, radius), "The linked Sketch2 radius disagrees")
    times = []
    for key, alias in ((HEADER, 0x8052), (MANAGER, 0x8010)):
        record = _owner(streams[key], alias)
        drawing.require(record is not None and record[0] == PureWindowsPath(book.model_leaf),
                        "The authored part's self-reference disagrees with the linked filename")
        times.append(unpack_from("<I", streams[key], record[2])[0])
    drawing.require(times[0] > 0 and times[0] == times[1], "The authored part's native owner times disagree")

    candidate, = partition.candidates({PARTITION: streams[PARTITION]})
    graph = reader()["decode"](xt, candidate[3])
    faces = _face_roles(graph, layout, radius, instances)
    producers = []
    for role, prefix in (("top", [40, 32]), ("seed", [83, 40]), (f"copy{max(1, occurrence)}", [57, 47]),
                         ("mirror", [59, 48]), ("fillet", [72, 50])):
        recipe = drawing.face_recipe(graph, faces[role])
        drawing.require(recipe is not None and len(recipe) >= 3 and recipe[:2] == prefix and recipe[2] > 0,
                        f"The authored part lost its {role} face identity")
        producers.append(recipe[2])
    rim, = (node for node in graph.nodes.values() if node.kind == 31
            and drawing.close_points(graph.value(node, "centre"), center)
            and drawing.near(graph.value(node, "radius"), radius))
    edge_id = graph.value(linked(graph, rim, "owner", 16), "node_id")
    drawing.require(type(edge_id) is int and edge_id > 0, "The selected circular rim has no native edge ID")
    return ProducerEpochs(times[0], *producers), edge_id


def _projected_extrema(data, layout, instances):
    mirror, seed, first_copy, *added_copies = layout.bore_centers(instances)
    centers = (first_copy, seed, *added_copies, mirror)
    with_successor = (1, 1, 2, 2)
    last_copy = (1, 1, 2, 1)
    copy_directions = (with_successor,) * (len(added_copies) - 1) + (last_copy,) if added_copies else ()
    directions = (with_successor if added_copies else last_copy, (1, 1, 1, 2), *copy_directions, (1, 1, 1, 1))
    point_ids = (12, 10, 9, 15)
    records = []
    for row, (center, codes) in enumerate(zip(centers, directions, strict=True)):
        geometry = extrema(center, data.radius_m)
        for index, (point, direction, identity) in enumerate(zip(geometry, codes, point_ids, strict=True)):
            terminal = row == instances and index == 3
            records.append(extremum_point(point, direction, 0 if terminal else identity + 4 * row,
                                          terminal_count=instances + 1 if terminal else 0))
    return b"".join(records)


def _drawing_bytes(part_bytes, book, layout, radius, position, instances, occurrence, view_xy_mm=VIEW_XY, *, top=None):
    drawing.require(top is None or instances == 3 and occurrence in (1, 2),
                    "Select a copied bore on the measured three-instance Front and Top drawing")
    centers = layout.bore_centers(instances)
    first_center = (*centers[2], layout.depth)
    center = (*centers[occurrence + 1], layout.depth)
    epochs, rim_edge_id = _model_identity(part_bytes, book, layout, radius, center, instances, occurrence)
    data = drawing.PatternedDiameter(book.sheet, book.view, book.model_leaf, book.sheet_scale, book.view_scale,
                                     view_xy_mm, position, center, radius, epochs.pattern, epochs.cut, epochs.cap,
                                     occurrence=occurrence, mirror_stamp=epochs.mirror if occurrence == -1 else None)
    front = native_front_drawing._writer()
    component_index, component_fields, hole_owner = (
        (2304, (411, 1795962356, 135, 159), 63) if top is not None else COMPONENT_OWNERS[instances])
    identity = DrawingIdentity(PureWindowsPath(book.drawing_leaf).stem, model_created=epochs.document,
                               model_saved=component_fields[1])
    # When RD1 selects the seed or mirror, the pattern class is first declared
    # in the center-mark record. Later class references follow that order.
    role_shift = {0: -2, -1: 4}.get(occurrence, 0)
    class_shift = 2 * (instances - 2) + role_shift
    relation = float(formatted_diameter(radius))
    managers = ManagerLayout.fresh(instances, relation)
    style = StyleLayout.fresh(instances)
    managers = replace(managers, unused_view_alias=managers.unused_view_alias + role_shift,
                       sketch_manager_slot=managers.sketch_manager_slot + role_shift)
    view_xy_m = tuple(value / 1000 for value in view_xy_mm)
    style = replace(style, line_alias=style.line_alias + role_shift, view_xy_m=view_xy_m,
                    view_scale=book.view_scale)
    plane = replace(PlaneLayout.fresh(instances), outer_m=layout.outer, depth_m=layout.depth, view_xy_m=view_xy_m,
                    role_class_shift=role_shift, view_scale=book.view_scale)
    # The fixed first-copy center mark already owns handle 319. A different
    # native rim needs a separate selector within the same reference namespace.
    selector = {0: 301, -1: 327}.get(occurrence, 319 + 16 * (occurrence - 1))
    rd1 = dimension_records(data, outer_radius_m=layout.outer, component_index=component_index,
                            component_fields=component_fields, selector_handle=selector,
                            selector_namespace=0x54b249ad2594c37d, projected_edge_id=rim_edge_id,
                            owner=book.model_leaf if top is not None else None,
                            occurrence=occurrence, document_stamp=epochs.document)
    marks = emit_center_mark(replace(data, center_m=first_center), instances=instances, layout=layout,
                             fillet_stamp=epochs.fillet, occurrence=occurrence)
    if top is not None:
        from .patterned_independent_top import TopViewParameters, emit_top_view
        from .two_view_envelope import emit_two_view_prefix
        from .two_view_front_records import allocate_center_marks, allocate_diameter, append_top_to_plane

        prefix = emit_two_view_prefix(front, book, top=top, outer_m=layout.outer, depth_m=layout.depth,
                                      view_xy_m=view_xy_m, identity=identity)
        rd1, marks = allocate_diameter(rd1), allocate_center_marks(marks)
        plane = replace(plane, native_resave_flags=True, terminal_projection_flag=1)
        top_record = emit_top_view(front, TopViewParameters(book.model_leaf, top.name, top.xy_m, layout.outer,
                                                           layout.depth, top.scale))
        managers = replace(managers, two_views=True)
        style = replace(style, two_views=True, line_alias=0x81EC, view_xy_m=top.xy_m, view_scale=top.scale)
        edges = emit_two_view_edge_roster(book.model_leaf, epochs)
    else:
        prefix = emit_definition_prefix(front, book, identity=identity, outer_m=layout.outer * book.view_scale,
                                        view_xy_m=view_xy_m)
        edges = emit_model_edge_roster(book.model_leaf, instances=instances, epochs=epochs,
                                       layout=EdgeClassLayout.fresh(instances, min(1, occurrence)))
    projection = (emit_projection_prefix(front, plane) + _projected_extrema(data, layout, instances)
                  + emit_projection_suffix(front, plane))
    if top is not None:
        projection = append_top_to_plane(projection, top_record)
    sections = DefinitionSegments(
        prefix=prefix, rd1=rd1, center_mark=marks, projection_plane=projection,
        managers=emit_definition_managers(front, layout=managers),
        model_owner_and_holes=(reference_model(book.model_leaf, component_fields[:3], two_views=top is not None)
                               + hole_array(book.model_leaf, radius, instances, object_index=component_fields[2],
                                            array_owner_index=hole_owner,
                                            hole_class_alias=0x8179 if top is not None else 0x8149 + class_shift)),
        end_model_edges=edges, style_tail=emit_definition_style_tail(front, layout=style),
    )
    parameters = DrawingParameters(drawing_leaf=book.drawing_leaf, model_leaf=book.model_leaf, sheet=book.sheet,
                                   view=book.view, radius_m=radius, label_xy_mm=position, view_xy_mm=view_xy_mm,
                                   model_center_m=center, pattern_instances=instances, view_scale=book.view_scale)
    if top is None:
        result = assemble(sections, parameters, emit_envelope=build_patterned_envelope)
        _, streams = drawing.read_streams(result)
        encoded = drawing.read(streams)
    else:
        from .. import native_patterned_projected_drawing, native_patterned_two_view_drawing
        from .two_view_envelope import build_two_view_envelope

        definition = assemble_definition(sections, parameters, two_views=True)
        result = build_two_view_envelope(definition, drawing_leaf=book.drawing_leaf, model_leaf=book.model_leaf,
                                         sheet=book.sheet, view=book.view, radius_m=radius, top=top)
        _, streams = drawing.read_streams(result)
        reader = native_patterned_projected_drawing if top.projected else native_patterned_two_view_drawing
        checked = reader.read(streams)
        drawing.require(checked.top.name == top.name and checked.top.scale == top.scale
                        and drawing.close_points(checked.top.xy_mm, tuple(value * 1000 for value in top.xy_m), 1e-7),
                        "The authored drawing lost its Top placement")
        encoded = checked.front
    drawing.require(encoded.occurrence == occurrence == drawing.verify_sidecar(part_bytes, encoded),
                    "The authored drawing lost the selected patterned bore attachment")
    return result


def write(doc, target):
    import FreeCAD as App

    from ..native_drawing_diameter import DIMENSION_FORMAT
    from ..native_export import _author_combined_fillet, _combined_fillet_dimensions, _model_operations

    page, view, dimension, body, top_view, group = _view_parts(doc)
    blank = Path(App.getResourceDir()) / "Mod/TechDraw/Templates/ISO/A4_Landscape_blank.svg"
    drawing.require(page.Template is not None and Path(page.Template.Template).resolve() == blank.resolve()
                    and drawing.near(page.Scale, .5)
                    and (group is not None or str(view.ScaleType) == "Custom") and view.Direction == App.Vector(0, 0, 1)
                    and view.XDirection == App.Vector(1, 0, 0) and not view.ExpressionEngine,
                    "Use a blank A4 Front view with a custom scale")
    features = _model_operations(body)
    drawing.require(len(features) == 7 and features[4].TypeId == "PartDesign::LinearPattern",
                    "Use the seven-feature patterned body for fresh native drawing Save As")
    instances = int(features[4].Occurrences)
    drawing.require(instances in COMPONENT_OWNERS, "Use two to four linear pattern instances")
    outer, height, x, y, radius_mm, pitch, fillet = _combined_fillet_dimensions(body, driving_cut=True,
                                                                            instances=instances)
    layout = Layout(*(value / 1000 for value in (outer, height, x, y, pitch, fillet)))
    radius = radius_mm / 1000
    drawing.require(formatted_diameter(radius) in ("0.34", "0.35"),
                    "The measured drawing layout requires an imperial display diameter of 0.34 or 0.35 inches")
    layout.check_radius(radius, instances=instances)
    placement = group if group is not None else view
    view_xy_mm = (placement.X.Value, placement.Y.Value)
    scale = placement.Scale
    if group is not None:
        from ..native_patterned_two_view_save import _live_view_scale

        drawing.require(str(group.ProjectionType) == "Third angle"
                        and str(group.ScaleType) == "Custom" and not group.AutoDistribute and not group.ExpressionEngine
                        and drawing.near(group.Rotation, 0.) and top_view.Y.Value > 0.
                        and drawing.close_points((view.X.Value, view.Y.Value, top_view.X.Value), (0., 0., 0.), 1e-7),
                        "Use an aligned Top above the Front anchor in a third-angle projection group")
        scale = _live_view_scale(scale)
    book = Book(target.name, f"{body.Label}.SLDPRT", page.Label, view.Label, view_scale=scale)
    book.validate()
    top = None
    if top_view is not None:
        from .two_view_envelope import TopView

        drawing.require((group is not None or str(top_view.ScaleType) == "Custom")
                        and (top_view.Direction - App.Vector(0, 1, 0)).Length < 1e-8
                        and (top_view.XDirection - App.Vector(1, 0, 0)).Length < 1e-8 and not top_view.ExpressionEngine,
                        "Use an orthogonal Top view with a custom or inherited scale")
        if group is not None:
            top = TopView(top_view.Label, (view_xy_mm[0] / 1000, (view_xy_mm[1] + top_view.Y.Value) / 1000),
                          scale, projected=True)
        else:
            top = TopView(top_view.Label, (top_view.X.Value / 1000, top_view.Y.Value / 1000), top_view.Scale)
    require_a4_position(tuple(value / 1000 for value in view_xy_mm), layout.outer * book.view_scale)
    position = (view_xy_mm[0] + dimension.X.Value, view_xy_mm[1] + dimension.Y.Value)
    drawing.require(str(dimension.MeasureType) == "Projected" and dimension.FormatSpec == DIMENSION_FORMAT
                    and not dimension.References3D
                    and not dimension.Arbitrary and not dimension.ArbitraryTolerances and not dimension.TheoreticalExact
                    and not dimension.Inverted and not dimension.AngleOverride and not dimension.ExpressionEngine
                    and not dimension.OverTolerance.Value and not dimension.UnderTolerance.Value,
                    "Create a projected reference diameter on a supported bore")
    occurrences = (*range(1, instances), 0, -1)
    centers = layout.bore_centers(instances)
    for occurrence in occurrences:
        center = (*centers[occurrence + 1], layout.depth)
        data = drawing.PatternedDiameter(book.sheet, book.view, book.model_leaf, book.sheet_scale, book.view_scale,
                                         view_xy_mm, position, center, radius, 0, 0, 0)
        if dimension.References2D == [(view, (f"Edge{drawing.projected_bore(view, data)}",))]:
            break
    else:
        raise ValueError("Select a projected upper rim of a supported bore")
    part = target.with_name(book.model_leaf)
    _author_combined_fillet(body, part, reference_ready=True)
    target.write_bytes(_drawing_bytes(part.read_bytes(), book, layout, radius, position, instances, occurrence,
                                      view_xy_mm, top=top))
