"""Expose the editable fields of measured SOLIDWORKS table templates."""

from hashlib import sha256
from pathlib import Path

from . import bom_author, bom_headings, general_author, general_author_document, general_cell, revision_author, revision_headings
from .table_records import inspect_layout, require, write_table_template


GENERAL_CELLS = (
    (general_cell.POSITION, "GeneralCellText", "Editable text for row 2, column 4. Enter four to eight uppercase letters."),
    (general_cell.DATE_POSITION, "GeneralDateCellText", "Editable text for row 1, column 6. Enter three to eight uppercase letters."),
    (general_cell.NOTE_POSITION, "GeneralNoteCellText", "Editable text for row 1, column 3. Enter exactly 27 characters."),
    (general_cell.NAME_POSITION, "GeneralNameCellText", "Formatted text for row 1, column 5. Enter two to eight uppercase letters."),
)
REVISION_AUTHOR = "FreeWorksRevisionTableAuthor"
BOM_AUTHOR = "FreeWorksBomTableAuthor"


def new_revision():
    return _new_template("SolidWorksRevisionTable", "Revision Table Template", "Revision table template",
                         REVISION_AUTHOR, revision_author, revision_author.DEFAULT_HEADINGS)


def new_bom():
    bindings, labels = zip(*bom_author.BINDINGS, strict=True)
    return _new_template("SolidWorksBomTable", "Bill of Materials Table Template", "Bill of Materials table template",
                         BOM_AUTHOR, bom_author, labels, bindings)


def _new_template(name, title, label, author_flag, author, labels, bindings=None):
    import FreeCAD as App

    doc = App.newDocument(name)
    try:
        doc.Label = title
        doc.Meta = {**doc.Meta, author_flag: "True"}
        item = doc.addObject("App::FeaturePython", "SolidWorksTable")
        item.Label = label
        item.addProperty("App::PropertyStringList", "ColumnHeadings", "Table Template",
                         "Displayed headings in left-to-right order")
        item.ColumnHeadings = list(author.DEFAULT_HEADINGS)
        item.addProperty("App::PropertyFloatList", "ColumnWidths", "Table Template",
                         "Column widths in millimetres, from left to right")
        item.ColumnWidths = list(author.DEFAULT_WIDTHS_MM)
        item.addProperty("App::PropertyStringList", "ColumnLabels", "Table Template",
                         "Fixed SOLIDWORKS column labels or expressions")
        item.ColumnLabels = list(labels)
        item.setEditorMode("ColumnLabels", 1)
        if bindings is not None:
            item.addProperty("App::PropertyIntegerList", "ColumnBindings", "Table Template",
                             "Fixed SOLIDWORKS column bindings")
            item.ColumnBindings = list(bindings)
            item.setEditorMode("ColumnBindings", 1)
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def _metadata(table):
    return (
        table.kind,
        table.rows,
        table.initial_row_height_mm,
        [column.label_or_expression for column in table.columns],
        [-1 if column.data_kind is None else column.data_kind for column in table.columns],
    )


def open_table(path):
    import FreeCAD as App

    source = Path(path).resolve(strict=True)
    raw = source.read_bytes()
    extension = source.suffix.casefold()
    try:
        table, _ = inspect_layout(raw, extension, include_cells=True)
    except ValueError:
        table, _ = inspect_layout(raw, extension)
    if extension == general_author.EXTENSION and general_author.recognize(raw, table) is not None:
        return general_author_document.open_document(source, raw, table)
    _, _, _, labels, bindings = _metadata(table)
    headings = ()
    editable_cells = []
    if extension == revision_headings.EXTENSION:
        try:
            headings = tuple(heading.text for heading in revision_headings.inspect_headings(raw))
        except ValueError:
            # The width reader also accepts templates with other heading grids.
            pass
    elif extension == bom_headings.EXTENSION and table.cells:
        try:
            headings = bom_headings.inspect_headings(raw)
        except ValueError:
            pass
    elif extension == general_cell.EXTENSION and table.cells:
        for position, name, description in GENERAL_CELLS:
            try:
                cell = general_cell.inspect_cell(raw, position)
            except ValueError:
                continue
            editable_cells.append((name, description, cell.text))
    doc = App.newDocument("SolidWorksTableTemplate")
    try:
        doc.Label = source.stem
        item = doc.addObject("App::FeaturePython", "SolidWorksTable")
        item.Label = f"{table.kind} table template"
        properties = (
            ("String", "TableKind", "Native table type", table.kind),
            ("Integer", "TemplateRows", "Rows declared by the template", table.rows),
            ("Length", "InitialRowHeight", "Height of the initial template row", table.initial_row_height_mm),
            ("StringList", "ColumnLabels", "Original column labels or expressions", labels),
            ("IntegerList", "ColumnBindings", "Original column bindings", bindings),
            ("FloatList", "ColumnWidths", "Editable widths in millimetres, ordered left to right",
             [column.width_mm for column in table.columns]),
            ("String", "SourcePath", "Original native template", str(source)),
            ("String", "SourceChecksum", "Original template SHA-256", sha256(raw).hexdigest()),
        )
        for kind, name, explanation, value in properties:
            item.addProperty(f"App::Property{kind}", name, "Table Template", explanation)
            setattr(item, name, value)
            if name != "ColumnWidths":
                item.setEditorMode(name, 1)
        if table.cells:
            item.addProperty("App::PropertyStringList", "SourceCellTexts", "Table Template",
                             "Original cell text in row order, including empty cells")
            item.SourceCellTexts = [cell.text for cell in table.cells]
            item.setEditorMode("SourceCellTexts", 1)
        if headings:
            item.addProperty("App::PropertyStringList", "ColumnHeadings", "Table Template",
                             "Displayed column headings in left-to-right order")
            item.ColumnHeadings = list(headings)
        for name, description, value in editable_cells:
            item.addProperty("App::PropertyString", name, "Table Template", description)
            setattr(item, name, value)
        doc.recompute()
        return doc
    except Exception:
        App.closeDocument(doc.Name)
        raise


def export_table(doc, target):
    if doc.Meta.get(general_author_document.METADATA) == "True":
        return general_author_document.export_document(doc, target)
    item = doc.getObject("SolidWorksTable")
    if item is None or len(doc.Objects) != 1:
        raise ValueError("Expected one editable SOLIDWORKS table template")
    if doc.Meta.get(REVISION_AUTHOR) == "True":
        require(target.suffix.casefold() == revision_author.EXTENSION,
                "Save the table as an .SLDREVTBT file")
        require(tuple(item.ColumnLabels) == revision_author.DEFAULT_HEADINGS,
                "A new Revision table requires its original column bindings")
        _write_new_template(revision_author, item, target)
        return
    if doc.Meta.get(BOM_AUTHOR) == "True":
        require(target.suffix.casefold() == bom_author.EXTENSION,
                "Save the table as an .SLDBOMTBT file")
        require(tuple(zip(item.ColumnBindings, item.ColumnLabels, strict=True)) == bom_author.BINDINGS,
                "A new BOM table requires its original column bindings")
        _write_new_template(bom_author, item, target)
        return
    source = Path(item.SourcePath)
    raw = source.read_bytes()
    if sha256(raw).hexdigest() != item.SourceChecksum:
        raise ValueError("The original table template changed since opening")
    if target.resolve() == source.resolve():
        raise ValueError("Choose a different destination for the native table template")
    extension = source.suffix.casefold()
    table, _ = inspect_layout(raw, extension)
    actual = (item.TableKind, item.TemplateRows, item.InitialRowHeight.Value, item.ColumnLabels, item.ColumnBindings)
    if actual != _metadata(table) or len(item.ColumnWidths) != len(table.columns):
        raise ValueError("Native table export requires the original column declarations and bindings")
    widths = {index: width for index, (width, column) in enumerate(zip(item.ColumnWidths, table.columns, strict=True), 1)
              if width != column.width_mm}
    edits = {position: getattr(item, name) for position, name, _ in GENERAL_CELLS if hasattr(item, name)}
    write_table_template(raw, extension, target, widths, getattr(item, "ColumnHeadings", None), general_cells=edits)


def _write_new_template(author, item, target):
    result = author.serialize(item.ColumnWidths, item.ColumnHeadings)
    with target.open("xb") as stream:
        stream.write(result)
