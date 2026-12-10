"""Verify a bounded favorite edit through real FreeCAD TechDraw annotations."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import FreeCAD as App
import TechDraw  # registers the TechDraw document object types

from . import sldgtolfvt


def frame_text(frame):
    values = ["⌖", frame.tolerance + " Ⓜ"]
    values.extend(datum.text + (" Ⓜ" if datum.material_condition else "")
                  for datum in frame.datums if datum.text)
    return " | ".join(values)


def open_favorite(path):
    path = Path(path).resolve()
    data = sldgtolfvt.load(path)
    favorite, _ = sldgtolfvt.inspect(data)
    doc = App.newDocument("CompositeFavorite")
    doc.Label = "Composite positional tolerance"
    try:
        page = doc.addObject("TechDraw::DrawPage", "Sheet")
        paper = doc.addObject("TechDraw::DrawSVGTemplate", "Paper")
        with TemporaryDirectory() as directory:
            template = Path(directory) / "A4.svg"
            template.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="297mm" height="210mm" '
                'viewBox="0 0 297 210"></svg>', encoding="utf-8")
            paper.Template = str(template)
            page.Template = paper
        for index, frame in enumerate(favorite.frames, 1):
            view = doc.addObject("TechDraw::DrawViewAnnotation", f"Frame{index}")
            view.Label = "Upper position row" if index == 1 else "Lower position row"
            view.Text = [frame_text(frame)]
            view.Font = "Segoe UI Symbol"
            view.TextSize = 4
            page.addView(view)
            view.X, view.Y = 120, 110 - 7 * index
        doc.Meta = {**doc.Meta, "NativeFavorite": str(path), "NativeFavoriteSHA256": sha256(data).hexdigest()}
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def export_favorite(doc, target):
    source = Path(doc.Meta["NativeFavorite"])
    data = sldgtolfvt.load(source)
    sldgtolfvt.require(sha256(data).hexdigest() == doc.Meta.get("NativeFavoriteSHA256"),
                       "The original favorite changed on disk")
    favorite, _ = sldgtolfvt.inspect(data)
    rows = [doc.getObject("Frame1"), doc.getObject("Frame2")]
    sldgtolfvt.require(all(row is not None and row.TypeId == "TechDraw::DrawViewAnnotation"
                          and len(row.Text) == 1 for row in rows)
                       and set(doc.Sheet.Views) == set(rows), "Expected two editable favorite rows")
    edits = []
    for index, (row, frame) in enumerate(zip(rows, favorite.frames, strict=True), 1):
        prefix, tail = frame_text(frame).split(frame.tolerance, 1)
        text = row.Text[0]
        sldgtolfvt.require(text.startswith(prefix) and text.endswith(tail), "The symbol or datum text changed")
        value = text[len(prefix):-len(tail)]
        sldgtolfvt.require(sldgtolfvt.positive_tolerance(value), "Use a positive tolerance like .018")
        if value != frame.tolerance:
            edits.append((index, value))
    sldgtolfvt.require(len(edits) == 1, "Change one frame tolerance for this export")
    return sldgtolfvt.set_tolerance(source, target, *edits[0])
