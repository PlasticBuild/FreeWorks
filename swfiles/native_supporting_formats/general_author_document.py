"""FreeCAD document model for creating and editing default-style General tables."""

from hashlib import sha256
from pathlib import Path

from . import general_author
from .table_records import inspect_layout, require


METADATA = "FreeWorksGeneralTableAuthor"


def new_document():
    return _make_document("General Table Template",
                          [general_author.DEFAULT_WIDTH_MM] * 3,
                          [general_author.DEFAULT_HEIGHT_MM] * 2, [""] * 6)


def open_document(path, content, table):
    return _make_document(path.stem, [column.width_mm for column in table.columns], table.row_heights_mm,
                          [cell.text for cell in table.cells], path, sha256(content).hexdigest())


def _make_document(label, widths, heights, cells, source=None, digest=""):
    import FreeCAD as App

    doc = App.newDocument("SolidWorksGeneralTable")
    try:
        doc.Label = label
        doc.Meta = {**doc.Meta, METADATA: "True"}
        item = doc.addObject("App::FeaturePython", "SolidWorksTable")
        item.Label = "General table template"
        for kind, name, description, value in (
            ("FloatList", "ColumnWidths", "Column widths in millimetres, from left to right", list(widths)),
            ("FloatList", "RowHeights", "Row heights in millimetres, from top to bottom", list(heights)),
            ("StringList", "CellTexts", "Cell text in row order. Include one entry for each empty cell.", list(cells)),
            ("String", "SourcePath", "Original native template, if any", str(source) if source else ""),
            ("String", "SourceChecksum", "Original template SHA-256", digest),
        ):
            item.addProperty("App::Property" + kind, name, "Table Template", description)
            setattr(item, name, value)
        for name in ("SourcePath", "SourceChecksum"):
            item.setEditorMode(name, 1)
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def export_document(doc, target):
    item = doc.getObject("SolidWorksTable")
    require(item is not None and len(doc.Objects) == 1, "Expected one editable General table")
    require(target.suffix.casefold() == general_author.EXTENSION, "Save the table as an .SLDTBT file")
    widths, heights, cells = item.ColumnWidths, item.RowHeights, item.CellTexts
    require(widths and len(cells) == len(widths) * len(heights), "Supply one text entry for every General cell")
    matrix = [cells[start:start + len(widths)] for start in range(0, len(cells), len(widths))]
    settings = {}
    if item.SourcePath:
        source = Path(item.SourcePath)
        original = source.read_bytes()
        require(sha256(original).hexdigest() == item.SourceChecksum and target.resolve() != source.resolve(),
                "Use the original unchanged native table and choose a different filename")
        table, _ = inspect_layout(original, general_author.EXTENSION, include_cells=True)
        layout = general_author.recognize(original, table)
        require(layout is not None, "The table uses an unsupported native style")
        settings = {"format_empty": layout.format_empty, "scratch_flag": layout.scratch_flag}
        if widths == [col.width_mm for col in table.columns] and tuple(heights) == table.row_heights_mm:
            settings["anchors"] = layout.anchors
    result = general_author.serialize(widths, heights, matrix, **settings)
    with target.open("xb") as stream:
        stream.write(result)
