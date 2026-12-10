"""Create a TechDraw view of the measured double-sided native fillet favorite."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import FreeCAD as App
import TechDraw  # registers native document object types

from . import sldweldfvt


def open_favorite(path):
    from swstyle import drawannot

    source = Path(path).resolve()
    data = sldweldfvt.load(source)
    favorite, _ = sldweldfvt.inspect(data)
    doc = App.newDocument("WeldFavorite")
    doc.Label = favorite.name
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
        glyphs = "".join(drawannot._weld_glyph("Fillet", below=side) for side in (False, True))
        reference = '<line x1="-9" y1="0" x2="9" y2="0" stroke="#000" stroke-width="0.25"/>'
        leader = drawannot.symbol_leader(-15, 6, -9, 0)
        symbol = drawannot.svg_symbol(page, "FilletWeld", glyphs + reference + leader, 18, (145, 100),
                                      favorite.style, "WeldSymbol")
        for leaf, label, y in (("OtherSideSize", "Other-side weld size", 102),
                               ("ArrowSideSize", "Arrow-side weld size", 98)):
            value = doc.addObject("TechDraw::DrawViewAnnotation", leaf)
            value.Label = label
            value.Text = [favorite.size_text]
            value.TextSize = 2.8
            page.addView(value)
            value.X, value.Y = 142, y
        doc.Meta = {**doc.Meta, "NativeWeldFavorite": str(source),
                    "NativeWeldFavoriteSHA256": sha256(data).hexdigest(),
                    "NativeWeldSymbolSHA256": sha256(symbol.Symbol.encode("utf-8")).hexdigest()}
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def export_favorite(doc, target):
    source = Path(doc.Meta["NativeWeldFavorite"])
    payload = sldweldfvt.load(source)
    sldweldfvt.need(sha256(payload).hexdigest() == doc.Meta.get("NativeWeldFavoriteSHA256"),
                    "The source weld favorite changed")
    page, symbol = doc.Sheet, doc.FilletWeld
    annotations = (doc.OtherSideSize, doc.ArrowSideSize)
    sldweldfvt.need(symbol.TypeId == "TechDraw::DrawViewSymbol" and symbol.SWAnnotation == "WeldSymbol"
                    and set(page.Views) == {symbol, *annotations}
                    and sha256(symbol.Symbol.encode("utf-8")).hexdigest() == doc.Meta["NativeWeldSymbolSHA256"],
                    "Expected the original double-sided fillet preview")
    sldweldfvt.need(all(note.TypeId == "TechDraw::DrawViewAnnotation" and len(note.Text) == 1
                        for note in annotations) and annotations[0].Text == annotations[1].Text,
                    "Use the same weld size on both sides of this favorite")
    return sldweldfvt.write_size(source, target, annotations[0].Text[0])
