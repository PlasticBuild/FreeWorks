# SPDX-License-Identifier: LGPL-2.1-or-later
"""Publish a supported Section drawing move alongside its unchanged native part."""

from dataclasses import replace
from hashlib import sha256
from pathlib import Path

from . import native_drawing, native_drawing_section as section, native_section_label, native_section_move
from .native_front_top_drawing import check_center_mark
from .sldtree.container import read_streams


def _check_scene(doc, record, cylinder_dimensions, same_solid, model):
    body, = [obj for obj in doc.Objects if obj.TypeId == "PartDesign::Body"]
    page, = [obj for obj in doc.Objects if obj.TypeId == "TechDraw::DrawPage"]
    front = doc.getObject("FrontView")
    child = doc.getObject("SectionView")
    note = doc.getObject("Note")
    section.require(front is not None and child is not None and note is not None and
                    front.TypeId == "TechDraw::DrawViewPart" and child.TypeId == "TechDraw::DrawViewSection" and
                    note.TypeId == "TechDraw::DrawViewAnnotation" and set(page.Views) == {front, child, note},
                    "Keep the original Front, Section, and sheet note")
    section.require(page.Label == record.sheet and section.near(page.Scale, record.scale) and
                    front.Label == record.parent and list(front.Source) == [body] and
                    section.matching((front.X.Value, front.Y.Value), record.front_xy) and
                    section.matching(front.Direction, (0, 0, 1)) and
                    section.matching(front.XDirection, (1, 0, 0)) and section.near(front.Scale, record.scale),
                    "The parent Front view changed")
    symbol = child.SectionSymbol
    label = f"Section View {symbol}-{symbol}"
    section.require(symbol in ("A", "B") and child.Label in (record.label, label),
                    "Choose one of the measured Section symbols A or B")
    section.require(child.BaseView == front and list(child.Source) == [body] and child.SectionDirection == "Aligned" and
                    section.matching(child.SectionNormal, (1, 0, 0)) and section.matching(child.Direction, (1, 0, 0)) and
                    section.matching(child.XDirection, (0, 0, 1)) and child.SectionOrigin.Length < 1e-10 and
                    section.near(child.SectionLineStretch, (record.cut[1]-record.cut[0])/(2*record.radius)) and
                    section.near(child.Scale, record.scale) and section.near(child.Y.Value, record.xy[1]),
                    "This native layout supports Section position and symbol edits")
    section.require(note.Text == [record.note] and section.matching((note.X.Value, note.Y.Value), record.note_xy),
                    "The drawing note changed")
    section.require(section.matching(cylinder_dimensions(body), (record.radius, record.depth)) and same_solid(body, model),
                    "The adjacent native cylinder changed")
    check_center_mark(front, record.radius)
    section.check_cut_outline(child, record)
    return child.X.Value, symbol, label


def write(doc, staged, published, cylinder_dimensions, same_solid):
    source = Path(doc.Meta["FreeWorksSource"])
    section.require(source.resolve() != published.resolve(), "Use Save As in a separate native drawing file")
    payload = source.read_bytes()
    section.require(sha256(payload).hexdigest() == doc.Meta.get(section.SOURCE_SHA),
                    "The source Section drawing changed after Open")
    original = native_drawing._read_drawing_streams(read_streams(payload)[1]).section
    section.require(original is not None, "Expected the original native Section drawing")
    model = native_drawing._model_path(source, original.model)
    model_bytes = model.read_bytes()
    section.require(sha256(model_bytes).hexdigest() == doc.Meta.get(section.MODEL_SHA),
                    "The source Section drawing's linked model changed after Open")
    x_mm, symbol, label = _check_scene(doc, original, cylinder_dimensions, same_solid, model)
    encoded = native_section_label.rewrite(payload, symbol) if original.symbol != symbol else payload
    encoded = native_section_move.rewrite(encoded, x_mm)
    after = native_drawing._read_drawing_streams(read_streams(encoded)[1]).section
    section.require(after is not None and (after.symbol, after.label) == (symbol, label) and
                    section.matching(after.xy, (x_mm, original.xy[1])) and
                    section.matching((after.radius, after.depth), (original.radius, original.depth)) and
                    replace(after, xy=original.xy, symbol=original.symbol, label=original.label,
                            radius=original.radius, depth=original.depth) == original,
                    "The written Section changed unrelated drawing fields")
    section.require(payload == source.read_bytes() and model_bytes == model.read_bytes(),
                    "The native drawing or linked cylinder changed while saving")
    staged.write_bytes(encoded)
    staged.with_name(model.name).write_bytes(model_bytes)
