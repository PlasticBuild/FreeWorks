# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the measured native Detail edits and its unchanged linked model."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from runpy import run_path

from . import native_detail_child_x, native_detail_crop, native_detail_label, native_detail_scale, native_drawing
from . import native_drawing_detail as detail
from .native_drawing_section import matching, near, require
from .native_front_top_drawing import check_center_mark
from .sldtree.container import read_streams


def _changes(doc, data, model, cylinder_dimensions, same_solid):
    body, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
    page, = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    front, child, note = (doc.getObject(name) for name in ("FrontView", "DetailView", "Note"))
    require(front is not None and child is not None and note is not None and
            front.TypeId == "TechDraw::DrawViewPart" and child.TypeId == "TechDraw::DrawViewDetail" and
            note.TypeId == "TechDraw::DrawViewAnnotation" and set(page.Views) == {front, child, note},
            "Keep the original Front, Detail, and sheet note")
    require(page.Label == data.sheet and near(page.Scale, data.front_scale) and
            front.Label == data.parent and list(front.Source) == [body] and
            matching((front.X.Value, front.Y.Value), data.front_xy) and
            matching(front.Direction, (0, 0, 1)) and matching(front.XDirection, (1, 0, 0)) and
            near(front.Scale, data.front_scale) and near(front.Rotation.Value, 0), "The parent Front view changed")
    symbol = child.Reference
    scale = child.Scale
    require(child.ScaleType == "Custom" and scale in (3, 4), "Choose one of the measured Detail scales 3:1 or 4:1")
    label = f"Detail View {symbol} ({scale:g} : 1)"
    require(symbol in ("A", "B") and child.Label in (data.label, label, f"Detail {symbol}"),
            "Choose one of the measured Detail letters A or B")
    require(child.BaseView == front and list(child.Source) == [body] and
            matching(child.AnchorPoint, data.anchor) and
            matching(child.Direction, front.Direction) and matching(child.XDirection, front.XDirection) and
            near(child.Y.Value, data.xy[1]) and near(child.Rotation.Value, 0),
            "Keep the original Detail parent, crop circle, and vertical position")
    crop = next((radius for radius in (15, 16) if near(child.Radius * data.front_scale, radius)), None)
    require(crop is not None, "Choose one of the measured Detail crop radii, 15 or 16 mm on the sheet")
    require(note.Text == [data.note] and matching((note.X.Value, note.Y.Value), data.note_xy), "The drawing note changed")
    require(matching(cylinder_dimensions(body), (data.radius, data.depth)) and same_solid(body, model),
            "The adjacent native cylinder changed")
    check_center_mark(front, data.radius)
    return child.X.Value, symbol, label, scale, crop


def write(doc, staged, published, cylinder_dimensions, same_solid):
    source = Path(doc.Meta["FreeWorksSource"])
    require(source.resolve() != published.resolve(), "Use Save As in a separate native drawing file")
    payload = source.read_bytes()
    require(sha256(payload).hexdigest() == doc.Meta.get(detail.SOURCE_SHA),
            "The source Detail drawing changed after Open")
    original = native_drawing._read_drawing_streams(read_streams(payload)[1]).detail
    require(original is not None, "Expected the original native Detail drawing")
    model = native_drawing._model_path(source, original.model)
    model_bytes = model.read_bytes()
    require(sha256(model_bytes).hexdigest() == doc.Meta.get(detail.MODEL_SHA),
            "The source Detail drawing's linked model changed after Open")
    x_mm, symbol, label, scale, crop = _changes(doc, original, model, cylinder_dimensions, same_solid)
    codec = run_path(str(Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"))
    crop_changed = not near(crop, original.front_scale*original.crop_radius)
    expected_xy = (x_mm, original.xy[1])
    encoded = payload
    if crop_changed:
        require(scale == original.scale == 4 and symbol == original.symbol == "A" and near(x_mm, original.xy[0]),
                "Apply the measured crop radius edit to the 4:1 Detail A at its original placement")
        if crop == 16:
            from . import native_detail_reverse_crop

            require(sha256(model_bytes).hexdigest() == native_detail_reverse_crop.MODEL_SHA256,
                    "The reverse crop requires the measured linked native cylinder")
            encoded = native_detail_reverse_crop.rewrite(payload, crop, codec=codec)
            expected_xy = tuple(value * 1000 for value in native_detail_crop.STOCK_CENTER)
        else:
            encoded = native_detail_crop.rewrite(payload, crop, codec=codec)
            expected_xy = tuple(value * 1000 for value in native_detail_crop.DETAIL_CENTER)
    if scale == 4 and original.scale == 3:
        encoded = native_detail_scale.rewrite(encoded, scale, codec=codec)
    if not near(x_mm, original.xy[0]):
        encoded = native_detail_child_x.rewrite(encoded, x_mm, codec=codec)
    if symbol != original.symbol:
        encoded = native_detail_label.rewrite(encoded, symbol, codec=codec)
    if scale == 3 and original.scale == 4:
        encoded = native_detail_scale.rewrite(encoded, scale, codec=codec)
    after = native_drawing._read_drawing_streams(read_streams(encoded)[1]).detail
    require(after is not None and (after.symbol, after.label, after.scale) == (symbol, label, scale) and
            matching(after.xy, expected_xy) and near(after.crop_radius*after.front_scale, crop) and
            replace(after, xy=original.xy, crop_radius=original.crop_radius, scale=original.scale,
                    symbol=original.symbol, label=original.label) == original,
            "The written Detail changed unrelated drawing fields")
    require(payload == source.read_bytes() and model_bytes == model.read_bytes(),
            "The native drawing or linked cylinder changed while saving")
    staged.write_bytes(encoded)
    staged.with_name(model.name).write_bytes(model_bytes)
