"""Represent a native surface-finish favorite as a real TechDraw symbol and editable value."""

from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import FreeCAD as App
import TechDraw  # registers the TechDraw document object types

from . import sldsffvt


SOURCE = "NativeSurfaceFavorite"
DIGEST = "NativeSurfaceFavoriteSHA256"
SYMBOL_DIGEST = "NativeFinishSymbolSHA256"
AUTHORED = "NativeSurfaceFavoriteAuthored"


def open_favorite(path):
    source = Path(path).resolve()
    data = sldsffvt.load(source)
    favorite, _ = sldsffvt.inspect(data)
    return _make_document(favorite.name, favorite.style, favorite.maximum_roughness,
                          {SOURCE: str(source), DIGEST: sha256(data).hexdigest()})


def new_document():
    return _make_document("Surface Finish Favorite", "Machining Required", "1.6", {AUTHORED: "True"})


def _make_document(label, style, roughness, metadata):
    from swstyle import drawannot, optionspages

    doc = App.newDocument("SurfaceFinishFavorite")
    doc.Label = label
    try:
        legacy_display = optionspages.DOC_META + optionspages._store_key("Surface Finishes", "Display symbols per 2002")
        doc.Meta = {**doc.Meta, legacy_display: "0"}
        page = doc.addObject("TechDraw::DrawPage", "Sheet")
        paper = doc.addObject("TechDraw::DrawSVGTemplate", "Paper")
        with TemporaryDirectory() as directory:
            template = Path(directory) / "A4.svg"
            template.write_text(
                '<svg xmlns="http://www.w3.org/2000/svg" width="297mm" height="210mm" '
                'viewBox="0 0 297 210"></svg>', encoding="utf-8")
            paper.Template = str(template)
            page.Template = paper
        anchor = (145, 100)
        body, reach = drawannot.finish_svg(style, "", anchor)
        symbol = drawannot.svg_symbol(page, "SurfaceFinish", body, reach, anchor, style, "SurfaceFinish")
        value = doc.addObject("TechDraw::DrawViewAnnotation", "MaximumRoughness")
        value.Label = "Minimum roughness"
        value.Text = [roughness]
        value.Font = "osifont"
        value.TextSize = 2.8
        page.addView(value)
        value.X, value.Y = (144.85, 104.5)
        doc.Meta = {**doc.Meta, **metadata, SYMBOL_DIGEST: sha256(symbol.Symbol.encode("utf-8")).hexdigest()}
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def export_favorite(doc, target):
    metadata = doc.Meta
    page = doc.getObject("Sheet")
    symbol = doc.getObject("SurfaceFinish")
    value = doc.getObject("MaximumRoughness")
    sldsffvt.require(page and symbol and value and set(page.Views) == {symbol, value}
                     and symbol.TypeId == "TechDraw::DrawViewSymbol"
                     and value.TypeId == "TechDraw::DrawViewAnnotation" and len(value.Text) == 1,
                     "Expected the original surface symbol and its editable roughness")
    sldsffvt.require(symbol.SWAnnotation == "SurfaceFinish"
                     and sha256(symbol.Symbol.encode("utf-8")).hexdigest() == metadata.get(SYMBOL_DIGEST),
                     "The displayed machining-required symbol was changed")
    if metadata.get(AUTHORED) == "True" and SOURCE not in metadata:
        return sldsffvt.author_roughness(target, value.Text[0])
    source = Path(metadata[SOURCE])
    data = sldsffvt.load(source)
    sldsffvt.require(sha256(data).hexdigest() == metadata.get(DIGEST),
                     "The source surface-finish favorite changed on disk")
    return sldsffvt.write_roughness(source, target, value.Text[0])
