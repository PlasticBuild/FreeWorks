# SPDX-License-Identifier: LGPL-2.1-or-later
"""Collect measured horizontal edits or the B crop radius edit."""

from dataclasses import replace
from hashlib import sha256
from math import isfinite
from pathlib import Path

from . import native_detail_set as detail
from . import native_detail_dual_crop_b, native_detail_dual_crop_edit, native_detail_set_x, native_drawing
from .native_drawing_section import matching, near, require
from .native_front_top_drawing import check_center_mark
from .sldtree.container import read_streams


def _changes(doc, data, model, cylinder_dimensions, same_solid, *, crop_layout):
    body, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
    page, = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    front, note = (doc.getObject(name) for name in ("FrontView", "Note"))
    children = tuple(doc.getObject(f"DetailView{item.symbol}") for item in data.children)
    require(len(children) == 2 and front is not None and note is not None and
            front.TypeId == "TechDraw::DrawViewPart" and note.TypeId == "TechDraw::DrawViewAnnotation" and
            all(child is not None and child.TypeId == "TechDraw::DrawViewDetail" for child in children) and
            set(page.Views) == {front, note, *children}, "Keep both original Detail views, Front view, and sheet note")
    require(page.Label == data.sheet and near(page.Scale, data.front_scale) and
            front.Label == data.parent and list(front.Source) == [body] and front.ScaleType == "Custom" and
            matching((front.X.Value, front.Y.Value), data.front_xy_mm) and
            matching(front.Direction, (0, 0, 1)) and matching(front.XDirection, (1, 0, 0)) and
            near(front.Scale, data.front_scale) and near(front.Rotation.Value, 0), "The parent Front view changed")
    require(note.Text == [data.note] and matching((note.X.Value, note.Y.Value), data.note_xy_mm),
            "The drawing note changed")
    require(matching(cylinder_dimensions(body), (data.model_radius_mm, data.model_pad_mm)) and same_solid(body, model),
            "The adjacent native cylinder changed")
    check_center_mark(front, data.model_radius_mm)

    positions = []
    b_radius = None
    for child, item in zip(children, data.children, strict=True):
        if crop_layout and item.symbol == "B":
            b_radius = child.Radius
        else:
            require(near(child.Radius, item.crop_radius_mm), f"Keep the original Detail {item.symbol} crop")
        require(child.Reference == item.symbol and child.Label == item.name and child.BaseView == front and
                list(child.Source) == [body] and child.ScaleType == "Custom" and near(child.Scale, item.scale) and
                matching(child.AnchorPoint, item.crop_local_xyz_mm) and
                matching(child.Direction, front.Direction) and matching(child.XDirection, front.XDirection) and
                near(child.Y.Value, item.child_xy_mm[1]) and near(child.Rotation.Value, 0) and isfinite(child.X.Value),
                f"Keep the original Detail {item.symbol} crop, scale, label and vertical position")
        positions.append(child.X.Value)
    return tuple(positions), b_radius


def _crop_output(doc, payload, original, positions, radius):
    original_radius = original.children[1].crop_radius_mm
    require(near(radius, original_radius) or near(original_radius, 6) and near(radius, 5.5),
            "The measured Detail B crop Save As supports a local radius change from 6 mm to 5.5 mm")
    require(doc.Meta.get(native_detail_dual_crop_edit.LOCK) == native_detail_dual_crop_edit.design_signature(doc),
            "The two-Detail crop Save As supports the B radius only. Other drawing or model changes were found")
    require(matching(positions, tuple(child.child_xy_mm[0] for child in original.children)),
            "Keep the original Detail X positions during the B crop radius edit")
    paper_radius = round(radius * original.front_scale)
    output = native_detail_dual_crop_b.rewrite(payload, paper_radius)
    actual = detail.inspect(read_streams(output)[1])
    b = actual.children[1]
    prior = original.children[1]
    require(near(b.crop_radius_mm, radius) and near(b.crop_sheet_radius_mm, paper_radius) and
            matching(b.crop_local_xyz_mm, prior.crop_local_xyz_mm) and matching(b.crop_sheet_xy_mm, prior.crop_sheet_xy_mm) and
            replace(actual, children=(actual.children[0], replace(
                b, crop_radius_mm=original_radius, crop_sheet_radius_mm=prior.crop_sheet_radius_mm,
                child_xy_mm=prior.child_xy_mm, outline_mm=prior.outline_mm, crop_local_xyz_mm=prior.crop_local_xyz_mm,
                crop_sheet_xy_mm=prior.crop_sheet_xy_mm,
            ))) == original, "The written B crop changed unrelated drawing objects")
    return output


def write(doc, staged, published, cylinder_dimensions, same_solid):
    source = Path(doc.Meta["FreeWorksSource"])
    require(source.resolve() != published.resolve(), "Use Save As in a separate native drawing file")
    payload = source.read_bytes()
    require(sha256(payload).hexdigest() == doc.Meta.get(detail.SOURCE_SHA),
            "The source Detail drawing changed after Open")
    streams = read_streams(payload)[1]
    original = detail.inspect(streams)
    model = native_drawing._model_path(source, original.model)
    model_bytes = model.read_bytes()
    require(sha256(model_bytes).hexdigest() == detail.MODEL_SHA,
            "The Detail drawing's linked model changed after Open")
    crop_layout = native_detail_dual_crop_b.matches_layout(streams)
    positions, radius = _changes(doc, original, model, cylinder_dimensions, same_solid, crop_layout=crop_layout)
    output = (_crop_output(doc, payload, original, positions, radius) if crop_layout
              else _placement_output(payload, original, positions))
    require(payload == source.read_bytes() and model_bytes == model.read_bytes(),
            "The native drawing or linked cylinder changed while saving")
    staged.write_bytes(output)
    staged.with_name(model.name).write_bytes(model_bytes)


def _placement_output(payload, original, positions):
    output = native_detail_set_x.rewrite(payload, positions)
    actual = detail.inspect(read_streams(output)[1])
    require(matching(tuple(child.child_xy_mm[0] for child in actual.children), positions),
            "The written Detail X positions do not match the drawing")
    restored = []
    for before, after in zip(original.children, actual.children, strict=True):
        require(near(before.child_xy_mm[1], after.child_xy_mm[1]), "The written Detail moved vertically")
        dx = after.child_xy_mm[0] - before.child_xy_mm[0]
        left, bottom, right, top = before.outline_mm
        require(matching(after.outline_mm, (left + dx, bottom, right + dx, top)), "The written view outline changed")
        restored.append(replace(after, child_xy_mm=before.child_xy_mm, outline_mm=before.outline_mm))
    require(replace(actual, children=tuple(restored)) == original, "The written drawing changed unrelated objects")
    return output
