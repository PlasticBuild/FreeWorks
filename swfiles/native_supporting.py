"""Route the editable native block, sheet format and favorite layouts."""

from pathlib import Path

from .native_supporting_formats.table_records import KINDS as TABLE_KINDS


TABLE_FORMATS = {extension[1:]: f"SOLIDWORKS {role} Table Template"
                 for extension, (role, _) in TABLE_KINDS.items()}
FORMATS = {
    "sldblk": "SOLIDWORKS Block",
    "slddrt": "SOLIDWORKS Sheet Format",
    "sldgtolfvt": "SOLIDWORKS Geometric Tolerance Favorite",
    "sldsffvt": "SOLIDWORKS Surface Finish Favorite",
    "sldweldfvt": "SOLIDWORKS Weld Favorite",
    "sldlfp": "SOLIDWORKS Library Profile",
    "sldmat": "SOLIDWORKS Material Database",
    "sldclr": "SOLIDWORKS Color Swatch",
    "sldstd": "SOLIDWORKS Drafting Standard",
    "sldftp": "SOLIDWORKS Forming Tool",
    "sldmtnfvt": "SOLIDWORKS Motion Favorite",
    **TABLE_FORMATS,
}
KIND = "FreeWorksSupportingFormat"
WRITABLE = "FreeWorksSupportingWritable"


def new_library(extension, entries=None):
    if extension == "sldstd" and entries is None:
        from .native_supporting_formats import drafting_document

        doc = drafting_document.new_document()
    elif extension == "sldmtnfvt" and entries is None:
        from .native_supporting_formats import motion_document

        doc = motion_document.new_document()
    elif extension == "sldsffvt" and entries is None:
        from .native_supporting_formats import techdraw_finish

        doc = techdraw_finish.new_document()
    elif extension == "sldtbt" and entries is None:
        from .native_supporting_formats import general_author_document

        doc = general_author_document.new_document()
    elif extension == "sldrevtbt" and entries is None:
        from .native_supporting_formats import techdraw_table

        doc = techdraw_table.new_revision()
    elif extension == "sldbomtbt" and entries is None:
        from .native_supporting_formats import techdraw_table

        doc = techdraw_table.new_bom()
    else:
        from .native_supporting_formats import property_libraries

        doc = property_libraries.new_document(extension, entries)
    doc.Meta = {**doc.Meta, KIND: extension, WRITABLE: "True"}
    return doc


def open_document(path):
    extension = Path(path).suffix.casefold()[1:]
    if extension == "sldblk":
        from .native_supporting_formats import sketch_block
        doc = sketch_block.open_sketch(path)
        geometry = tuple(item.TypeId for item in doc.BlockSketch.Geometry)
        writable = geometry == ("Part::GeomLineSegment",) * 3 + ("Part::GeomCircle",)
    elif extension == "slddrt":
        from .native_supporting_formats import techdraw_sheet
        doc = techdraw_sheet.open_sheet_format(path)
        writable = True
    elif extension == "sldgtolfvt":
        from .native_supporting_formats import techdraw_favorite
        doc = techdraw_favorite.open_favorite(path)
        writable = True
    elif extension == "sldsffvt":
        from .native_supporting_formats import techdraw_finish
        doc = techdraw_finish.open_favorite(path)
        writable = True
    elif extension == "sldweldfvt":
        from .native_supporting_formats import techdraw_weld
        doc = techdraw_weld.open_favorite(path)
        writable = True
    elif extension == "sldlfp":
        from .native_supporting_formats import weldment_profile
        doc = weldment_profile.open_document(path)
        writable = True
    elif extension in ("sldmat","sldclr"):
        from .native_supporting_formats import property_libraries
        doc = property_libraries.open_document(path,extension)
        writable = True
    elif extension == "sldstd":
        from .native_supporting_formats import drafting_document
        doc = drafting_document.open_document(path)
        writable = True
    elif extension == "sldftp":
        from .native_supporting_formats import emboss_document
        doc, writable = emboss_document.open_document(path)
    elif extension == "sldmtnfvt":
        from .native_supporting_formats import motion_document
        doc = motion_document.open_document(path)
        writable = True
    elif extension in TABLE_FORMATS:
        from .native_supporting_formats import techdraw_table
        doc = techdraw_table.open_table(path)
        writable = True
    else:
        raise ValueError(f"No supporting-format reader for .{extension}")
    doc.Meta = {**doc.Meta, KIND: extension, WRITABLE: str(writable)}
    return doc


def save_type(doc):
    extension = doc.Meta.get(KIND) if doc is not None else None
    if extension in FORMATS and doc.Meta.get(WRITABLE) == "True":
        return extension
    return None


def export_document(doc, path):
    target = Path(path)
    extension = target.suffix.casefold()[1:]
    if extension != save_type(doc):
        raise ValueError(f"The document cannot be exported as .{extension}")
    doc.recompute()
    if extension == "sldblk":
        from .native_supporting_formats import sketch_block
        return sketch_block.export_marker(doc, target)
    if extension == "slddrt":
        from .native_supporting_formats import techdraw_sheet
        return techdraw_sheet.save_sheet_format(doc, target)
    if extension == "sldsffvt":
        from .native_supporting_formats import techdraw_finish
        return techdraw_finish.export_favorite(doc, target)
    if extension == "sldweldfvt":
        from .native_supporting_formats import techdraw_weld
        return techdraw_weld.export_favorite(doc, target)
    if extension == "sldlfp":
        from .native_supporting_formats import weldment_profile
        return weldment_profile.export_profile(doc, target)
    if extension in ("sldmat","sldclr"):
        from .native_supporting_formats import property_libraries
        return property_libraries.export_document(doc,target,extension)
    if extension == "sldstd":
        from .native_supporting_formats import drafting_document
        return drafting_document.export_document(doc,target)
    if extension == "sldftp":
        from .native_supporting_formats import emboss_document
        return emboss_document.export_document(doc, target)
    if extension == "sldmtnfvt":
        from .native_supporting_formats import motion_document
        return motion_document.export_document(doc, target)
    if extension in TABLE_FORMATS:
        from .native_supporting_formats import techdraw_table
        return techdraw_table.export_table(doc, target)
    from .native_supporting_formats import techdraw_favorite
    return techdraw_favorite.export_favorite(doc, target)
