"""Open a supported native sheet format as positioned TechDraw annotations."""

from hashlib import file_digest
from math import isclose
from pathlib import Path
from tempfile import TemporaryDirectory

import FreeCAD as App
import TechDraw  # registers the document object types

from . import slddrt


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def open_sheet_format(path):
    source = Path(path).resolve()
    layout = slddrt.read(source)
    doc = App.newDocument("NativeSheetFormat")
    doc.Label = source.stem
    try:
        page = doc.addObject("TechDraw::DrawPage", "Sheet")
        page.Label = layout.name
        template = doc.addObject("TechDraw::DrawSVGTemplate", "Paper")
        with TemporaryDirectory() as folder:
            path = Path(folder) / "Paper.svg"
            width, height = layout.width_mm, layout.height_mm
            path.write_text(
                f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}mm" height="{height}mm" '
                f'viewBox="0 0 {width} {height}"></svg>', encoding="utf-8")
            template.Template = str(path)
            page.Template = template
        for label in layout.labels:
            annotation = doc.addObject("TechDraw::DrawViewAnnotation", "Label")
            annotation.Label = label.text
            annotation.Text = [label.text]
            annotation.Font = label.font
            annotation.TextSize = label.height_mm
            page.addView(annotation)
            annotation.X, annotation.Y = label.x_mm, label.y_mm
        doc.recompute()
        doc.Meta = {**doc.Meta, "NativeSheetFormat": str(source), "NativeSheetFormatSHA256": digest(source)}
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def annotations(doc):
    page = doc.getObject("Sheet")
    if page is None or page.TypeId != "TechDraw::DrawPage":
        raise ValueError("Expected the imported TechDraw sheet")
    if any(obj.TypeId != "TechDraw::DrawViewAnnotation" for obj in page.Views):
        raise ValueError("The page contains an unsupported TechDraw object")
    objects = {obj.Label: obj for obj in page.Views}
    if len(objects) != len(page.Views) or objects.keys() != set(slddrt.STATIC_LABELS):
        raise ValueError("The imported title-block annotation roster changed")
    return page, objects


def save_sheet_format(doc, target):
    source = Path(doc.Meta["NativeSheetFormat"])
    if digest(source) != doc.Meta.get("NativeSheetFormatSHA256"):
        raise ValueError("The original sheet format changed on disk")
    layout = slddrt.read(source)
    page, notes = annotations(doc)
    if (page.Template.Width.Value, page.Template.Height.Value) != (layout.width_mm, layout.height_mm):
        raise ValueError("The paper dimensions changed")
    moves = {}
    for label in layout.labels:
        note = notes[label.text]
        if (note.Text != [label.text] or note.Font != label.font or note.Rotation.Value != 0
                or not isclose(note.TextSize.Value, label.height_mm, rel_tol=0, abs_tol=1e-7)):
            raise ValueError(f"Only the X/Y position of {label.text} can be written to this format")
        new = (note.X.Value, note.Y.Value)
        if new != (label.x_mm, label.y_mm):
            moves[label.text] = new
    return slddrt.move_labels(source, target, moves)
