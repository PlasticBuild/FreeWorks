"""Generate a version-17000 drawing archive with an empty landscape A4 sheet."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import Element, SubElement, tostring


HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
FIELDS = run_path(str(HERE / "empty-drawing-fields.py"))
ENCODER = run_path(str(HERE.parent / "encode-right-view.py"))
NATIVE = run_path(str(WORK / "source-less-native-structure/native-container.py"))
ARCHIVE = run_path(str(WORK / "standalone-feature-writer.py"))
EMIT, WIDE, DECL = ENCODER["emit_fields"], ENCODER["archive_string"], ENCODER["declaration"]
DEFINITION = "Contents/Definition"
HISTORY = "_MO_VERSION_17000/History"
BIOGRAPHY = "_MO_VERSION_17000/Biography"
HEADER = "Header2"
PAPER_FLAG = 4999
PAPER_SIZE = PAPER_FLAG + 2
FORMAT_PATH = 5025
MODE_FLAG = 26748
MODE_TRAILER = bytes.fromhex("ffffffffffffffff3520010000")
B = (.2794, .43179999999999996)
A4 = (.210, .297)


def fields(stem, author, title, sheet):
    identities = {"author": author, "title": title, "sheet": sheet}
    for key, width in (("author", 6), ("title", 5), ("sheet", 6)):
        if len(identities[key].encode("utf-16-le")) != 2 * width:
            raise ValueError(f"{key} must use the measured {width} UTF-16 code units")
    return EMIT(FIELDS[f"{stem}_SIZE"], FIELDS[f"{stem}_FIELDS"], strings=identities)


def definition(author, title, sheet, *, template, a4):
    data = bytearray(fields("DEFINITION", author, title, sheet))
    assert data[MODE_FLAG] == 1 and data[MODE_FLAG + 16:MODE_FLAG + 29] == MODE_TRAILER
    assert data[PAPER_FLAG:PAPER_SIZE] == bytes((2, 13))
    assert unpack_from("<2d", data, PAPER_SIZE) == B
    data[MODE_FLAG] = int(template)
    if a4:
        data[PAPER_FLAG] = 6
        pack_into("<2d", data, PAPER_SIZE, *A4)
        stock_format = WIDE("*.drt")
        assert data[FORMAT_PATH:FORMAT_PATH + len(stock_format)] == stock_format
        data[FORMAT_PATH:FORMAT_PATH + len(stock_format)] = WIDE("")
    assert b"moDrSheet" in data and b"moAbsoluteRefPlnData_c" in data
    assert b"moAbsoluteView" not in data and b"moReferenceModel_c" not in data
    return bytes(data)


def history(template):
    opening = DECL("moVersionHistory_c") + pack("<I6xI", 1, 0x6ad70b26) + WIDE("") + pack("<I", 17000)
    date = 2024282 | (int(not template) << 24)
    return opening + DECL("moDateCodeHistory_c") + pack("<5I10x", 1, date, 0, 0xffffffff, 20)


def custom_properties():
    return (DECL("moCusPropMgr_c") + pack("<4I", 0xffffffff, 1, 1, 0)
            + DECL("moCusPropContainer_c") + DECL("moFilePropContainer_c") + bytes(12))


def keywords(title, sheet_name, a4):
    root = Element("Keywords", id="1792477989", Name=title)
    features = ((1, "Annotations", "Annotations"), (2, "Design Binder", "Design Binder"),
                (3, "Comments", "Comments"), (5, "Plane1", "Plane"), (7, "Detail Folder1", "Detail Folder"))
    for number, label, kind in features:
        SubElement(root, "Feature", id=str(number), Name=label, Type=kind)
    sheet = SubElement(root, "Sheet", id="4", Name=sheet_name, Type="Sheet")
    SubElement(sheet, "CustomPropertyView", id="", Name="").text = "Default"
    SubElement(sheet, "PaperSize", id="", Description="6" if a4 else "2").text = "A4" if a4 else "B"
    for key in ("ScaleDenominator", "ScaleNumerator"):
        SubElement(sheet, key, id="").text = "1.000000"
    SubElement(sheet, "TemplateName", id="").text = None if a4 else "*.drt"
    SubElement(sheet, "id", id="").text = "4"
    SubElement(root, "Sketch", id="6", Name="Sketch1", Type="Sketch")
    return bytes((0x86,)) + tostring(root, encoding="utf-8", xml_declaration=True) + b"\r\n"


def make_streams(author="FWAuth", title="Draw1", sheet="Sheet1", *, template=False, a4=True, extras=True):
    data = {
        DEFINITION: definition(author, title, sheet, template=template, a4=a4),
        LIBRARY: pack("<I", 4),
        HEADER: fields("HEADER", author, title, sheet),
        BIOGRAPHY: DECL("moBiography_c") + pack("<I", 0),
        HISTORY: history(template),
    }
    if extras:
        data.update({
            "Contents/CusProps": custom_properties(),
            "Contents/OleItems": bytes(4),
            "DWG/DWG_HEADER": bytes(4),
            "ModelStamps": pack("<3I", 0x6ad70b25, 103, 101),
            "OleItemInformation/OLE_Item_Data": bytes(4),
            "SheetPreviews/SheetNames": pack("<H", 1) + WIDE(sheet) + bytes(4),
            "SwDocContentMgr/SwDocContentMgrInfo": b"",
            "swXmlContents/CustomProperties": b"",
            "swXmlContents/KeyWords": keywords(title, sheet, a4),
        })
    return data


LIBRARY = "Contents/eModelLic"


def write(destination, variants):
    destination.mkdir()
    for title, arguments in variants:
        streams = make_streams(**arguments)
        payload = NATIVE["build"](streams)
        archive = ARCHIVE["parse_archive"](payload)
        assert {name: row.expanded for name, row in archive.streams.items()} == streams
        output = destination / title
        with output.open("xb") as file:
            file.write(payload)
        print(f"{sha256(payload).hexdigest()}  {output.name}   {len(streams)} streams and {len(payload)} bytes")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    write(args.output, (
        ("01-empty-b-drawing.SLDDRW", {"a4": False}),
        ("02-empty-a4-five-streams.SLDDRW", {"extras": False}),
        ("03-empty-a4-metadata.SLDDRW", {}),
        ("04-empty-a4-template.DRWDOT", {"template": True}),
    ))
