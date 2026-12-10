"""Add a Right view to the measured A4 drawing using generated native fields."""

from argparse import ArgumentParser
from hashlib import sha256
from math import hypot
from pathlib import Path
from runpy import run_path
from shutil import copy2
from struct import pack_into, unpack_from
from tempfile import TemporaryDirectory
from xml.etree.ElementTree import Element, fromstring, tostring


HERE = Path(__file__).resolve().parent
WORK = HERE.parent
PROJECTION = WORK / "drawing-multiple-view"
ARCHIVE = run_path(str(HERE.parent / "standalone-feature-writer.py"))
RIGHT = run_path(str(HERE / "encode-right-view.py"))
BINDINGS = run_path(str(HERE / "drawing-binding-fields.py"))
PLACEMENT_PATH = HERE / "standalone-projected-layout.py"
if not PLACEMENT_PATH.is_file():
    PLACEMENT_PATH = PROJECTION / "projected_layout.py"
PLACEMENT = run_path(str(PLACEMENT_PATH))
DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"
STOCK_RIGHT_X = .232
MODEL = "FreeWorks-Drawing-Cylinder-R10.SLDPRT"


def add_index_view(raw):
    start = raw.index(b"<?xml ")
    index = fromstring(raw[start:])
    sheet, = index.findall("Sheet")
    front, = sheet.findall("View")
    front_root, = index.findall("View")
    if (front.attrib, front.text) != (front_root.attrib, front_root.text):
        raise ValueError("Expected one consistent Front view entry")
    for owner in (sheet, index):
        child = Element("View", {**front.attrib, "Name": "FreeWorks-Right"})
        child.text = front.text
        owner.insert(list(owner).index(owner.find("View")) + 1, child)
    return raw[:start] + tostring(index, encoding="utf-8", xml_declaration=True) + b"\r\n"


def adjust_aggregate(data):
    front_x, max_x, previous = [
        unpack_from("<d", data, offset)[0] for offset, _ in BINDINGS["DEFINITION_AGGREGATE_FIELDS"]
    ]
    assert (front_x, max_x, previous) == tuple(initial for _, initial in
                                               BINDINGS["DEFINITION_AGGREGATE_FIELDS"])
    left_edge = 2 * front_x - max_x
    right_edge = STOCK_RIGHT_X + PLACEMENT["RIGHT_X_MARGIN"]
    diagonal = hypot(right_edge - left_edge, 2 * PLACEMENT["FRONT_MARGIN"])
    for (offset, _), new in zip(
            BINDINGS["DEFINITION_AGGREGATE_FIELDS"],
            ((left_edge + right_edge) / 2, right_edge, diagonal / 2), strict=True):
        pack_into("<d", data, offset, new)


def generate_stream(source, stem):
    if sha256(source).hexdigest() != BINDINGS[f"{stem}_SOURCE"]:
        raise ValueError(f"Unsupported {stem.lower()} layout")
    data = bytearray(source)
    for shift, offsets in BINDINGS[f"{stem}_ALIASES"]:
        for offset in offsets:
            data[offset] += shift
    rows = [(begin, end, RIGHT["emit_fields"](size, BINDINGS[name]))
            for begin, end, size, name in BINDINGS[f"{stem}_NEW_RECORDS"]]
    if stem == "DEFINITION":
        adjust_aggregate(data)
        rows.append((16157, 16157, RIGHT["generated_right_view"]()))
    for begin, end, value in sorted(rows, reverse=True):
        data[begin:end] = value
    assert sha256(data).hexdigest() == BINDINGS[f"{stem}_RESULT"], f"Generated {stem.lower()} differs"
    return bytes(data)


def write(source, target, right_x, aligned_y, *, copy_model=True):
    model = source.with_name(MODEL)
    adjacent = target.with_name(model.name)
    copy_model = copy_model and model.resolve() != adjacent.resolve()
    if copy_model and adjacent.exists() and adjacent.read_bytes() != model.read_bytes():
        raise ValueError(f"A different linked part already exists at {adjacent}")
    archive = ARCHIVE["read_archive"](source)
    streams = archive.streams
    replacements = {
        DEFINITION: generate_stream(streams[DEFINITION].expanded, "DEFINITION"),
        DISPLAY: generate_stream(streams[DISPLAY].expanded, "DISPLAY"),
        KEYWORDS: add_index_view(streams[KEYWORDS].expanded),
    }
    authored = ARCHIVE["rewrite_archive"](archive, replacements, relocate=True)
    checked = ARCHIVE["parse_archive"](authored).streams
    assert all(checked[name].expanded == replacements.get(name, item.expanded)
               for name, item in streams.items())
    target.parent.mkdir(exist_ok=True)
    with TemporaryDirectory(prefix="freeworks-typed-projection-", dir=target.parent) as stage:
        scaffold = Path(stage) / "projection.SLDDRW"
        scaffold.write_bytes(authored)
        result = PLACEMENT["write_layout"](scaffold, target, right_x, aligned_y)
    if copy_model and not adjacent.exists():
        copy2(model, adjacent)
    print(result, sha256(target.read_bytes()).hexdigest())


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--right-x", type=float, default=241)
    parser.add_argument("--aligned-y", type=float, default=116.75)
    write(**vars(parser.parse_args()))
