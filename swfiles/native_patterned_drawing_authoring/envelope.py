# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a portable A4 patterned drawing envelope around typed Definition bytes."""

from dataclasses import dataclass
from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from xml.sax.saxutils import escape


INDEX = "docProps/ISolidWorksInformation.xml"
BASIC = ("Contents/Definition", "Header2", "swXmlContents/KeyWords")
EVENT_IDS = (0, 1, 2, 3, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 15)


@dataclass(frozen=True)
class Book:
    drawing_leaf: str
    model_leaf: str
    sheet: str
    view: str
    sheet_scale: float = .5
    view_scale: float = 1.

    def validate(self):
        from ..native_patterned_drawing import view_scale_ratio

        for leaf, suffix in ((self.drawing_leaf, ".slddrw"), (self.model_leaf, ".sldprt")):
            path = PureWindowsPath(leaf)
            if (path.name != leaf or path.suffix.casefold() != suffix or not leaf.isprintable()
                    or any(char in leaf for char in '<>:"/\\|?*@') or len(leaf.encode("utf-16-le")) > 508
                    or path.is_reserved()):
                raise ValueError("Expected a safe adjacent native filename")
        if any(not label or not label.isprintable() or "@" in label or len(label.encode("utf-16-le")) > 508
               for label in (self.sheet, self.view)):
            raise ValueError("Expected an unambiguous native sheet and model-view name")
        if self.sheet_scale != .5:
            raise ValueError("Use a 1:2 A4 sheet with a custom Front scale")
        view_scale_ratio(self.view_scale)


def header_from_definition(definition, book):
    from .. import native_patterned_drawing as pattern
    from ..sldtree.archive import read_classes

    embedded_at = 53
    _owner, _path_start, path_end = pattern.external_model_slot(definition, embedded_at, b"\x2e\x80")
    pattern.require(_owner.parent.parts == () and _owner.name.casefold() == book.model_leaf.casefold(),
                    "Expected the generated Definition to name the adjacent model")
    declaration = pattern.declaration
    classes = {name: pos for pos, name in read_classes(definition)}
    aliases = []

    def record(at, value):
        pattern.require(unpack_from("<H", definition, at)[0] == value, "Unexpected embedded Header2 alias")
        aliases.append((at, value))

    author_array = b"su_CStringArray\x02\x00"
    author = pattern.unique(definition[:classes["suObList"]], author_array) + len(author_array)
    _, after_first = pattern._wide(definition, author)
    _, after_last = pattern._wide(definition, after_first)
    record(after_last, 0x8005)

    stamp = classes["moStamp_c"] + len(declaration("moStamp_c"))
    creation_id, = unpack_from("<I", definition, stamp + 6)
    created = stamp + 10
    for job in EVENT_IDS:
        event, end = pattern._wide(definition, created)
        pattern.require(event == "Created" and unpack_from("<I", definition, end)[0] == job,
                        "Unexpected patterned drawing journal object")
        title, title_end = pattern._wide(definition, end + 4)
        if job in (4, 11):
            pattern.require(title == (book.sheet if job == 4 else book.view),
                            "The generated sheet or view does not match its typed journal entry")
        if job != EVENT_IDS[-1]:
            record(title_end, 0x800a)
            record(title_end + 4, 0x800c)
            created = title_end + 16

    record(path_end, 0x802e)
    _, model_title_end = pattern._wide(definition, path_end + 2)
    other_owner = model_title_end + 61
    record(other_owner, 0x802c)
    record(other_owner + 2, 0x802e)
    drawing_path_at = other_owner + 4
    if definition.startswith(b"\xff\xfe\xff\0", drawing_path_at):
        drawing_path, drawing_path_end = "", drawing_path_at + 4
    else:
        drawing_path, drawing_path_end = pattern._wide(definition, drawing_path_at)
    record(drawing_path_end, 0x802e)
    drawing_title, drawing_title_end = pattern._wide(definition, drawing_path_end + 2)
    pattern.require(not drawing_path or PureWindowsPath(drawing_path).name.casefold() == book.drawing_leaf.casefold(),
                    "The generated Definition drawing owner differs from the output name")
    last = drawing_title_end + 99
    record(last, 0x8008)
    end = last + 176
    pattern.require(definition.startswith(b"\0" * 8 + declaration("moNodeName_c"), end),
                    "Unexpected embedded drawing-header boundary")
    logical_title, _ = pattern._wide(definition, end + 8 + len(declaration("moNodeName_c")))
    pattern.require(logical_title and drawing_title and creation_id, "Missing generated drawing identity")
    header = bytearray(definition[embedded_at:end])
    assert len(aliases) == 34
    for at, token in aliases:
        pack_into("<H", header, at - embedded_at, token - 2)
    return bytes(header), logical_title, creation_id


def author_sheet_index(data):
    assert data.sheet_scale in (.5, 1.)
    denominator = int(1. / data.sheet_scale)
    section = "UserDefinedProperties"
    identity = "{D5CDD505-2E9C-101B-9397-08002B2CF9AE}"
    namespaces = "http://schemas.openxmlformats.org/officeDocument/2006/"
    index = f"1:@@Default@0@{data.model_leaf}@{data.view}@{data.sheet}"
    properties = (
        (1, "", "i2", "65001"),
        (18, "SW-Template Size", "lpstr", "A4"),
        (19, "SW-Sheet Scale", "lpstr", f"1:{denominator}"),
        (21, "SW-Current Sheet", "lpstr", "1"),
        (22, "SW-Total Sheets", "lpstr", "1"),
        (23, "SW-Sheet Name", "lpstr", data.sheet),
        (26, "Active sheet paper width", "r8", "0.297000"),
        (27, "Active sheet Height", "r8", "0.210000"),
        (28, "Active sheet paper size", "i4", "6"),
        (29, "SW-All Sheet Names", "lpstr", data.sheet + "@"),
        (30, "SW-Config-Model-View-Sheet-List", "lpstr", index),
        (31, "SW-All Sheet Format Data", "lpstr",
         data.sheet + f"@6.000000@0.297000@0.210000@1.000000@{denominator:.6f}@0.000000@@"),
    )
    fields = [f'<property name="{name}" pid="{pid}"><vt:{kind}>{escape(value)}</vt:{kind}></property>'
              for pid, name, kind, value in properties]
    names = [f'<propertyNameDictionaryElement name="{name}" pid="{pid}" />'
             for pid, name, _, _ in properties if name]
    result = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\r\n'
              f'<Properties xmlns="{namespaces}SolidworksInformation-properties" xmlns:vt="{namespaces}docPropsVTypes">'
              f'<propertySection xmlns="" name="{section}" fmtid="{identity}">'
              + ''.join(fields + names) + '</propertySection></Properties>\r\n').encode("utf-8")
    owner, = fromstring(result).findall('propertySection/property[@pid="30"]')
    assert owner[0].text == index
    return result


def _keywords(front, title, creation_id, book):
    from xml.etree.ElementTree import tostring

    stem = PureWindowsPath(book.model_leaf).stem
    values = {"drawing_title": title, "note": "", "model_title": stem,
              "model_alias": stem + "-1", "sheet": book.sheet, "view": book.view}
    root = fromstring(front["keywords"](values)[1:])
    root.set("id", str(creation_id))
    root.remove(root.find("Note"))
    sheet, = root.findall("Sheet")
    sheet.find("ScaleDenominator").text = "2.000000"
    sheet.find("ScaleNumerator").text = "1.000000"
    return b"\x86" + tostring(root, encoding="utf-8", xml_declaration=True) + b"\r\n"


def _standard_front(front, book):
    streams = {name: raw for name, raw in front["EMPTY"]["make_streams"]().items() if name not in BASIC}
    size, fields = front["RECORDS"]["Contents/CusProps"]
    streams.update({"Contents/CusProps": front["EMIT"](size, fields, strings={}),
                    "DWG/DWG_HEADER": pack("<HH", 0, 2),
                    "SheetPreviews/SheetNames": pack("<H", 1) + front["WIDE"](book.sheet) + bytes(4),
                    "ThirdPtyStore/VisualStates_DisplayPane": pack("<II", 17000, 0),
                    "_DL_VERSION_17000/DLUpdateStamp": pack("<IH", 103, 0)})
    assert len(streams) == 13
    return streams


def make_streams(definition, *, drawing_leaf, model_leaf, sheet, view, radius_m, identity=None):
    """Emit the measured generated envelope, supporting a prequalified typed Definition."""
    from .. import native_front_drawing, native_patterned_drawing, native_patterned_pmi

    book = Book(drawing_leaf, model_leaf, sheet, view)
    book.validate()
    header, title, stamp = header_from_definition(definition, book)
    front = native_front_drawing._writer()
    streams = _standard_front(front, book)
    streams.update({"Contents/Definition": definition, "Header2": header,
                    "swXmlContents/KeyWords": _keywords(front, title, stamp, book),
                    INDEX: author_sheet_index(book),
                    "Contents/PMISemanticDataDB": native_patterned_pmi.drawing_database(identity or drawing_leaf, radius_m)})
    data = native_patterned_drawing.read(streams)
    if (data.sheet, data.view, data.model_leaf) != (sheet, view, model_leaf):
        raise ValueError("Generated drawing view or model owner contradicts its typed Definition")
    return streams


def build_patterned_envelope(definition, **parameters):
    from .. import native_front_drawing

    front = native_front_drawing._writer()
    return front["EMPTY"]["NATIVE"]["build"](make_streams(definition, **parameters))
