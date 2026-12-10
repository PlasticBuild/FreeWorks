# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the measured single-sheet native drawing into editable TechDraw objects."""

from dataclasses import dataclass
from hashlib import sha256
import math
from pathlib import Path, PureWindowsPath
from runpy import run_path
import struct

from .sldtree.container import read_streams
from .sldtree.keywords import _parse_xml
from . import native_detail_set, native_drawing_copy_refs, native_drawing_detail, native_drawing_section


@dataclass(frozen=True)
class Drawing:
    sheet: str
    view: str
    view_xy_mm: tuple[float, float]
    view_scale: float
    model_leaf: str
    note: str
    note_xy_mm: tuple[float, float]
    right_view: str | None = None
    right_x_mm: float | None = None
    top_view: str | None = None
    top_y_mm: float | None = None
    diameter_xy_mm: tuple[float, float] | None = None
    top_depth_mm: float | None = None
    top_radius_mm: float | None = None
    front_center_mark: bool = False
    model_reference: native_drawing_copy_refs.DrawingReference | None = None
    section: native_drawing_section.Section | None = None
    detail: native_drawing_detail.Detail | None = None
    details: tuple[native_drawing_detail.Detail, ...] = ()


def _unique(data, marker):
    if data.count(marker) != 1:
        raise ValueError(f"Expected one occurrence of {marker!r}")
    return data.index(marker)


def _xy(data, offset):
    values = struct.unpack_from("<2d", data, offset)
    if not all(math.isfinite(value) and 0 <= value <= 1 for value in values):
        raise ValueError("Native drawing location is outside the supported sheets")
    return tuple(value * 1000 for value in values)


def read_drawing(path):
    _, streams = read_streams(Path(path).read_bytes())
    return _read_drawing_streams(streams)


def _read_drawing_streams(streams):
    definition = streams["Contents/Definition"]
    keywords = _parse_xml(streams["swXmlContents/KeyWords"])
    sheet, = keywords.findall("Sheet")
    if native_drawing_section.SECTION_LINE in definition:
        section = native_drawing_section.read(streams, keywords, sheet)
        return Drawing(section.sheet, section.parent, section.front_xy, section.scale,
                       section.model, section.note, section.note_xy, section=section)
    if native_drawing_detail.DETAIL_CIRCLE in definition:
        if len(sheet.findall("View")) > 2:
            layout = native_detail_set.inspect(streams)
            details = tuple(native_drawing_detail.Detail(
                layout.sheet, layout.parent, child.name, child.symbol, layout.model,
                layout.front_xy_mm, layout.front_scale, child.child_xy_mm, child.scale,
                child.crop_local_xyz_mm, child.crop_radius_mm, layout.model_radius_mm,
                layout.model_pad_mm, layout.note, layout.note_xy_mm,
            ) for child in layout.children)
            return Drawing(layout.sheet, layout.parent, layout.front_xy_mm, layout.front_scale,
                           layout.model, layout.note, layout.note_xy_mm, details=details)
        detail = native_drawing_detail.read(streams, keywords, sheet)
        return Drawing(detail.sheet, detail.parent, detail.front_xy, detail.front_scale,
                       detail.model, detail.note, detail.note_xy, detail=detail)
    views = sheet.findall("View")
    note, = keywords.findall("Note")
    if sheet.findtext("PaperSize") != "A4" or not note.text:
        raise ValueError("The trial supports a single A4 drawing with one editable note")
    if definition.count(b"moDisplayNote_c") != 1 or definition.count(b"moAbsoluteView") != 1:
        raise ValueError("Unexpected native drawing organization")

    orientation = _unique(definition, "*Front".encode("utf-16-le"))
    xy = _xy(definition, orientation - 757)
    xy_copy = _xy(definition, orientation - 592)
    scales = tuple(struct.unpack_from("<d", definition, orientation - delta)[0] for delta in (733, 568))
    scale = float(sheet.findtext("ScaleNumerator")) / float(sheet.findtext("ScaleDenominator"))
    if xy_copy != xy or scales != (scale, scale) or not 0 < scale < 100:
        raise ValueError("Native view location, scale or paper fields disagree")
    from . import native_front_top_drawing

    top_view = top_y = top_depth = top_radius = None
    center_mark = False
    right_view = right_x = None
    reference = native_drawing_copy_refs.discover_reference(streams, views, keywords)
    if len(views) == 1:
        view, = views
        if struct.unpack_from("<2d", definition, orientation + 162) != (.210, .297):
            raise ValueError("Unexpected native paper dimensions")
    else:
        if reference is None:
            top = native_front_top_drawing.read_layout(streams, views, xy, scale)
        else:
            top = native_front_top_drawing.read_layout(streams, views, xy, scale,
                                                       model_leaf=reference.logical_model.name, native_copy=True)
        if top is not None:
            view, top_y, top_depth, top_radius, center_mark = top
            top_view = native_front_top_drawing.TOP_LABEL
        else:
            helper = Path(__file__).with_name("native_trial") / "drawing/standalone-projected-layout.py"
            projected = run_path(str(helper))["read_layout"](definition, streams["swXmlContents/KeyWords"])
            view, = [entry for entry in views if entry.attrib["Name"] == projected.front_label]
            right_view, right_x = projected.right_label, projected.right_x * 1000

    encoded = note.text.encode("utf-16-le")
    length = len(encoded) // 2
    if not 1 <= length < 255:
        raise ValueError("Unexpected native note text size")
    record = b"\xff\xfe\xff" + bytes((length,)) + encoded
    if definition.count(record) != 2:
        raise ValueError("Unexpected native note text carrier")
    first = definition.index(record) + 4
    glyph_start = first + 402 + len(encoded)
    glyphs = b"".join(definition[offset:offset + 2]
                      for offset in range(glyph_start, glyph_start + 40 * length, 40))
    if glyphs != encoded:
        raise ValueError("Native note glyphs and searchable note disagree")
    note_xy = _xy(definition, first + len(encoded))
    diameter = None
    if top_view:
        from . import native_drawing_diameter
        diameter = native_drawing_diameter.read_position(streams, top_radius)
    model_leaf = reference.model.name if reference else PureWindowsPath(view.text.strip()).name
    return Drawing(sheet.attrib["Name"], view.attrib["Name"], xy, scale, model_leaf, note.text, note_xy,
                   right_view, right_x, top_view, top_y, diameter, top_depth, top_radius, center_mark, reference)


def _model_path(path, leaf):
    matches = [item for item in path.parent.iterdir()
               if item.is_file() and item.name.casefold() == leaf.casefold()]
    if len(matches) != 1 or matches[0].suffix.lower() != ".sldprt":
        raise ValueError(f"Drawing needs one adjacent native model named {leaf}")
    return matches[0]


def _projection_group(doc, page, body, data, *, aligned_top=None):
    import FreeCAD as App

    top_name = aligned_top.name if aligned_top is not None else data.top_view
    group = doc.addObject("TechDraw::DrawProjGroup", "ProjectionGroup")
    page.addView(group)
    group.Source = [body]
    group.ProjectionType = "Third angle"
    group.ScaleType = "Custom"
    group.AutoDistribute = False
    front = group.addProjection("Front")
    front.Label = data.view
    front.Direction = App.Vector(0, 0, 1)
    front.XDirection = App.Vector(1, 0, 0)
    child = group.addProjection("Top" if top_name else "Right")
    child.Label = top_name or data.right_view
    group.Scale = data.view_scale
    doc.recompute()
    group.X, group.Y = data.view_xy_mm
    if top_name:
        child.X = 0
        child_y = aligned_top.xy_mm[1] if aligned_top is not None else data.top_y_mm
        child.Y = child_y - group.Y.Value
    else:
        child.X = data.right_x_mm - group.X.Value
        child.Y = 0
    return group


def open_drawing(path):
    import FreeCAD as App
    import TechDraw
    from . import doc_name, native_drawing_diameter, native_drawing_sheets, native_empty_drawing, native_patterned_drawing
    from . import native_front_drawing, native_front_top_drawing, native_patterned_projected_drawing
    from . import native_bore_drawing, native_grid_drawing, native_grid_pair_drawing, native_patterned_two_view_drawing, part

    path = Path(path)
    payload = path.read_bytes()
    kind, streams = read_streams(payload)
    if native_empty_drawing.matches(payload, kind, streams):
        return native_empty_drawing.open_known_blank(path)
    if native_drawing_sheets.has_multiple_sheets(streams):
        return native_drawing_sheets.open_sheets(path, payload, streams)
    if native_patterned_projected_drawing.matches(streams):
        patterned = native_patterned_projected_drawing.read(streams)
        return native_patterned_drawing.open_drawing(
            path, _model_path(path, patterned.front.model_leaf), patterned.front, payload,
            top=patterned.top, projected=True)
    if native_patterned_two_view_drawing.matches(streams):
        patterned = native_patterned_two_view_drawing.read(streams)
        return native_patterned_drawing.open_drawing(
            path, _model_path(path, patterned.front.model_leaf), patterned.front, payload, top=patterned.top)
    if native_patterned_drawing.matches(streams):
        if native_grid_pair_drawing.matches(streams):
            first, *peers = native_grid_pair_drawing.read(streams)
            return native_patterned_drawing.open_drawing(
                path, _model_path(path, first.model_leaf), first, payload, grid_peers=peers)
        reader = native_grid_drawing if native_grid_drawing.matches(streams) else native_patterned_drawing
        patterned = reader.read(streams)
        return native_patterned_drawing.open_drawing(path, _model_path(path, patterned.model_leaf), patterned, payload)
    if native_bore_drawing.matches(streams):
        try:
            bore = native_bore_drawing.read(streams)
        except (KeyError, ValueError, struct.error):
            pass
        else:
            return native_bore_drawing.open_drawing(path, _model_path(path, bore.model_leaf), bore)
    data = _read_drawing_streams(streams)
    model = _model_path(path, data.model_leaf)
    model_snapshot = (native_drawing_copy_refs.verify_sidecar(data.model_reference, model)
                      if data.model_reference else None)
    if data.section or data.detail or data.details:
        model_snapshot = model.read_bytes()
    if data.details and sha256(model_snapshot).hexdigest() != native_detail_set.MODEL_SHA:
        raise ValueError("The native Detail set needs the measured shared cylinder")
    doc = App.newDocument(doc_name(path.stem))
    try:
        _, how = part.open_part(str(model), doc, read_tree=True)
        body, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
        if how != "tree":
            raise ValueError("The drawing's referenced feature tree cannot be reconstructed")
        if data.top_depth_mm is not None:
            from .native_export import _cylinder_dimensions
            radius, depth = _cylinder_dimensions(body)
            if not native_front_top_drawing.values_match((radius, depth), (data.top_radius_mm, data.top_depth_mm)):
                raise ValueError("The projected drawing dimensions disagree with its linked native cylinder")
        cut_view = data.section or data.detail or next(iter(data.details), None)
        if cut_view:
            from .native_export import _cylinder_dimensions

            radius, depth = _cylinder_dimensions(body)
            native_drawing_section.require(native_drawing_section.matching(
                (radius, depth), (cut_view.radius, cut_view.depth),
            ), "The native drawing dimensions disagree with the adjacent editable cylinder")
        page = doc.addObject("TechDraw::DrawPage", "Sheet")
        page.Label = data.sheet
        template = doc.addObject("TechDraw::DrawSVGTemplate", "DrawingTemplate")
        template.Template = str(Path(App.getResourceDir()) / "Mod" / "TechDraw" / "Templates" /
                                "ISO" / "A4_Landscape_blank.svg")
        page.Template = template
        page.Scale = data.view_scale

        if data.top_view:
            page.ProjectionType = "Third angle"
        if data.right_view or data.top_view:
            group = _projection_group(doc, page, body, data)
        else:
            view = doc.addObject("TechDraw::DrawViewPart", "FrontView")
            view.Label = data.view
            view.Source = [body]
            view.Direction = App.Vector(0, 0, 1)
            view.XDirection = App.Vector(1, 0, 0)
            view.ScaleType = "Custom"
            view.Scale = data.view_scale
            page.addView(view)
            view.X, view.Y = data.view_xy_mm
            if data.section:
                native_drawing_section.attach(doc, page, view, body, data.section)
            elif data.detail:
                native_drawing_detail.attach(doc, page, view, body, data.detail)
            elif data.details:
                for child in data.details:
                    native_drawing_detail.attach(doc, page, view, body, child, name=f"DetailView{child.symbol}",
                                                 attach_mark=False)

        note = doc.addObject("TechDraw::DrawViewAnnotation", "Note")
        note.Label = "Drawing Note"
        note.Text = [data.note]
        page.addView(note)
        note.X, note.Y = data.note_xy_mm
        body.Visibility = False
        doc.recompute()
        if data.details:
            native_front_top_drawing.attach_center_mark(view, data.details[0].radius)
            if model.read_bytes() != model_snapshot:
                raise ValueError("The Detail set's linked cylinder changed during Open")
        attributes = {**doc.Meta, "FreeWorksSource": str(path.resolve()), "FreeWorksSourceKind": "slddrw"}
        if data.section:
            native_drawing_section.require(model.read_bytes() == model_snapshot,
                                           "The native section's linked model changed during Open")
            attributes.update({native_drawing_section.MARKER: "1",
                               native_drawing_section.SOURCE_SHA: sha256(payload).hexdigest(),
                               native_drawing_section.MODEL_SHA: sha256(model_snapshot).hexdigest()})
        elif data.detail:
            if model.read_bytes() != model_snapshot:
                raise ValueError("The native Detail's linked model changed during Open")
            attributes.update({native_drawing_detail.MARKER: "1",
                               native_drawing_detail.SOURCE_SHA: sha256(payload).hexdigest(),
                               native_drawing_detail.MODEL_SHA: sha256(model_snapshot).hexdigest()})
        elif data.details:
            attributes.update({native_detail_set.MARKER: "1",
                               native_detail_set.SOURCE_SHA: sha256(payload).hexdigest()})
            from . import native_detail_dual_crop_b, native_detail_dual_crop_edit

            if native_detail_dual_crop_b.matches_layout(streams):
                attributes[native_detail_dual_crop_edit.LOCK] = native_detail_dual_crop_edit.design_signature(doc)
        elif data.model_reference:
            if model.read_bytes() != model_snapshot:
                raise ValueError("The renamed drawing's adjacent part changed during Open")
            attributes[native_drawing_copy_refs.MARKER] = data.model_leaf
            attributes[native_drawing_copy_refs.SOURCE_DIGEST] = sha256(payload).hexdigest()
            attributes[native_drawing_copy_refs.MODEL_DIGEST] = sha256(model_snapshot).hexdigest()
        elif data.top_view:
            attributes[native_front_top_drawing.MARKER] = "1"
        if data.diameter_xy_mm is not None:
            native_drawing_diameter.attach(page, group, data.diameter_xy_mm, data.top_radius_mm)
            attributes[native_drawing_diameter.MARKER] = "1"
            attributes[native_drawing_diameter.SOURCE_DIGEST] = sha256(payload).hexdigest()
            attributes[native_drawing_diameter.MODEL_DIGEST] = sha256(model.read_bytes()).hexdigest()
        elif data.front_center_mark:
            native_front_top_drawing.attach_center_mark(group.Anchor, data.top_radius_mm)
        elif not any((data.right_view, data.top_view, data.section, data.detail, data.details)):
            if native_front_drawing.has_bound_center_mark(streams["Contents/Definition"], data, model):
                native_front_top_drawing.attach_center_mark(view, 10)
        doc.Meta = attributes
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise
