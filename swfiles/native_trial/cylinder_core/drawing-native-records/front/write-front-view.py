"""Generate an A4 landscape SOLIDWORKS drawing with one linked Front view."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from struct import pack
from xml.etree.ElementTree import Element, SubElement, tostring


HERE = Path(__file__).resolve().parent
SPEC = run_path(str(HERE / "front-field-spec.py"))
RECORDS = run_path(str(HERE / "front-fields.py"))["RECORDS"]
PLACEMENT = run_path(str(HERE / "front-placement.py"))
EMPTY = run_path(str(HERE.parent / "empty/build-empty-drawing.py"))
EMIT, WIDE = EMPTY["EMIT"], EMPTY["WIDE"]
DEFINITION, DISPLAY, VERTICES, PROPERTIES, HEADER, KEYWORDS = (
    SPEC[name] for name in ("DEFINITION", "DISPLAY", "VERTICES", "PROPERTIES", "HEADER", "KEYWORDS")
)


def identity(drawing, model, *, author="FWAuth", sheet="FreeWorks-A4", view="Drawing View1",
             model_source=None, render_texture=SPEC["STOCK_TEXTURE"], reference_directory=None):
    drawing = drawing.resolve()
    model = model.resolve()
    if drawing.suffix.casefold() != ".slddrw" or model.suffix.casefold() != ".sldprt":
        raise ValueError("Expected a .SLDDRW drawing and a linked .SLDPRT part")
    if drawing.parent != model.parent:
        raise ValueError("Place the linked part next to the drawing")
    if not model.is_file():
        raise FileNotFoundError(model)
    if not (drawing.stem and model.stem and author and sheet and view):
        raise ValueError("Drawing, model, author, sheet and view names need a value")
    if reference_directory is not None:
        published = reference_directory.resolve()
        drawing = published / drawing.name
        model = published / model.name
    source = model_source.resolve() if model_source is not None else model
    if source.name.casefold() != model.name.casefold():
        raise ValueError("The model reference paths must share the part filename")

    alias = model.stem + "-1"
    return {
        "author": author,
        "sheet": sheet,
        "view": view,
        "model_path": str(model),
        "model_title": model.stem,
        "drawing_path": str(drawing),
        "drawing_title": drawing.stem,
        "note_name": "FreeWorks-Note",
        "note": SPEC["NOTE"],
        "model_alias": alias,
        "model_source": str(source),
        "model_monitor": model.stem + "$$0",
        "model_lower": model.stem.lower(),
        "sheet_active": sheet + "-Active",
        "bucket_title": alias + "@" + view,
        "render_texture": render_texture,
    }


def replace_strings(data, slots, values):
    result = bytearray(data)
    for offset, name, width in reversed(slots):
        end = offset + 4 + 2 * width
        result[offset:end] = WIDE(values[name])
    return bytes(result)


def typed_records(values, *, cache=True, xy_mm=(160.5, 105.5)):
    if values["note"] != SPEC["NOTE"]:
        raise ValueError("This measured recipe requires its original note text and glyph boxes")
    streams = {}
    for name, (size, fields) in RECORDS.items():
        if name == VERTICES and not cache:
            continue
        slots = SPEC["TEXT"][name]
        fixed_values = {field: " " * width for _, field, width in slots}
        fixed = EMIT(size, fields, strings=fixed_values)
        if name in (DEFINITION, DISPLAY):
            section = "DEFINITION" if name == DEFINITION else "DISPLAY"
            fixed = PLACEMENT["translate"](
                fixed, xy_mm, PLACEMENT[section + "_X"], PLACEMENT[section + "_Y"]
            )
        streams[name] = replace_strings(fixed, slots, values)
        if name == DEFINITION:
            start, end = SPEC["HEADER_START"], SPEC["HEADER_END"]
            header_slots = tuple(
                (offset - start, key, width) for offset, key, width in slots if start <= offset < end
            )
            streams[HEADER] = replace_strings(
                SPEC["header_from_fixed_definition"](fixed), header_slots, values
            )
    return streams


def keywords(values):
    root = Element("Keywords", id="1792477989", Name=values["drawing_title"])
    features = (
        (-1, "eDrawings Markups", "Folder "),
        (1, "Annotations", "Annotations"),
        (10, "Detail Folder2", "Detail Folder"),
        (12, "Plane2", "Plane"),
        (14, "Plane3", "Plane"),
        (2, "Design Binder", "Design Binder"),
        (3, "Comments", "Comments"),
        (5, "Plane1", "Plane"),
        (7, "Detail Folder1", "Detail Folder"),
        (8, "Markups", "Markups"),
    )
    for number, label, kind in features:
        SubElement(root, "Feature", id=str(number), Name=label, Type=kind)
    SubElement(root, "Note").text = values["note"]
    model_title = values["model_title"]
    reference_type = model_title + "-"
    SubElement(root, "Reference", id="-1", Name="", Description=model_title, Type=reference_type)
    SubElement(root, "Reference", id="9", Name=values["model_alias"], Type=reference_type)
    sheet = SubElement(root, "Sheet", id="4", Name=values["sheet"], Type="Sheet")
    SubElement(sheet, "CustomPropertyView", id="", Name="")
    SubElement(sheet, "PaperSize", id="", Description="6").text = "A4"
    SubElement(sheet, "ScaleDenominator", id="").text = "1.000000"
    SubElement(sheet, "ScaleNumerator", id="").text = "2.000000"
    SubElement(sheet, "TemplateName", id="")
    view_attributes = {"id": "0", "Name": values["view"], "Description": "Default"}
    SubElement(sheet, "View", view_attributes).text = model_title + ".sldprt"
    SubElement(sheet, "id", id="").text = "4"
    for number, label in ((13, "Sketch2"), (15, "Sketch3"), (6, "Sketch1")):
        SubElement(root, "Sketch", id=str(number), Name=label, Type="Sketch")
    SubElement(root, "View", view_attributes).text = model_title + ".sldprt"
    return bytes((0x86,)) + tostring(root, encoding="utf-8", xml_declaration=True) + b"\r\n"


def make_streams(values, *, cache=True, xy_mm=(160.5, 105.5)):
    streams = EMPTY["make_streams"]()
    streams.update(typed_records(values, cache=cache, xy_mm=xy_mm))
    streams.update({
        KEYWORDS: keywords(values),
        "DWG/DWG_HEADER": pack("<HH", 0, 2),
        "SheetPreviews/SheetNames": pack("<H", 1) + WIDE(values["sheet"]) + bytes(4),
        "ThirdPtyStore/VisualStates_DisplayPane": pack("<II", 17000, 0),
        "_DL_VERSION_17000/DLUpdateStamp": pack("<IH", 103, 0),
    })
    return streams


def write(output, model, *, author="FWAuth", sheet="FreeWorks-A4", view="Drawing View1",
          model_source=None, render_texture=SPEC["STOCK_TEXTURE"], cache=True, xy_mm=(160.5, 105.5),
          reference_directory=None):
    values = identity(output, model, author=author, sheet=sheet, view=view,
                      model_source=model_source, render_texture=render_texture,
                      reference_directory=reference_directory)
    streams = make_streams(values, cache=cache, xy_mm=xy_mm)
    payload = EMPTY["NATIVE"]["build"](streams)
    parsed = EMPTY["ARCHIVE"]["parse_archive"](payload)
    if {name: item.expanded for name, item in parsed.streams.items()} != streams:
        raise ValueError("Generated drawing failed expanded-stream readback")
    with output.open("xb") as file:
        file.write(payload)
    print(f"{sha256(payload).hexdigest()}  {output.name}   {len(streams)} streams and {len(payload)} bytes")
    return output


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--author", default="FWAuth")
    parser.add_argument("--sheet", default="FreeWorks-A4")
    parser.add_argument("--view", default="Drawing View1")
    parser.add_argument("--model-source", type=Path)
    parser.add_argument("--render-texture", default=SPEC["STOCK_TEXTURE"])
    parser.add_argument("--xy-mm", nargs=2, type=float, default=(160.5, 105.5),
                        metavar=("X", "Y"))
    parser.add_argument("--no-cache", dest="cache", action="store_false",
                        help="Omit the optional vertex-cache experiment")
    write(**vars(parser.parse_args()))
