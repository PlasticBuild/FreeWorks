"""Read the observed stock A4 sheet formats and move their static title-block labels."""

from argparse import ArgumentParser
from dataclasses import asdict, dataclass
from functools import cache
import json
from math import dist, hypot, isclose, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree import ElementTree as ET


ARCHIVE_MODULE = Path(__file__).resolve().parents[1] / "native_trial" / "standalone-feature-writer.py"
DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"
BORDER = b"moEditBorderFeature_c"
LAYOUTS = {"_DL_VERSION_8222/DLUpdateStamp": (3200, 0),
           "_DL_VERSION_17000/DLUpdateStamp": (3400, 4)}
STATIC_LABELS = (
    "DRAWN", "CHK'D", "APPV'D", "MFG", "Q.A", "FINISH:", "NAME", "SIGNATURE",
    "DATE", "MATERIAL:", "DO NOT SCALE DRAWING", "REVISION", "TITLE:", "DWG NO.",
)


@dataclass(frozen=True)
class Label:
    text: str
    x_mm: float
    y_mm: float
    font: str
    height_mm: float
    advance_mm: float


@dataclass(frozen=True)
class SheetFormat:
    name: str
    width_mm: float
    height_mm: float
    labels: tuple[Label, ...]


@dataclass(frozen=True)
class PlacementFields:
    anchor: int
    origin: tuple[float, float, float]
    vector: int
    baseline: int
    baseline_drop: float


@cache
def archive_api():
    return run_path(str(ARCHIVE_MODULE))


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wide(text):
    return b"\xff\xfe\xff" + bytes((len(text),)) + text.encode("utf-16-le")


def close(left, right):
    return isclose(left, right, rel_tol=0, abs_tol=2e-10)


def records(data, token, count):
    require(data.count(token) == count, f"Expected {count} instances of {token!r}")
    offset = 0
    for _ in range(count):
        offset = data.index(token, offset)
        yield offset
        offset += len(token)


def read_label(text, definition, display, width, height, note_start, border, glyph_prefix_extra):
    marker = wide(text)
    first, second = (offset + 4 for offset in records(definition, marker, 2))
    displayed, = (offset + 4 for offset in records(display, marker, 1))
    require(note_start < first < second < border, f"Unexpected note sector for {text}")
    encoded_size = len(marker) - 4
    anchor = first + encoded_size
    x, y, z = unpack_from("<3d", definition, anchor)
    origin = unpack_from("<3d", definition, first - 123)
    duplicate_origin = unpack_from("<3d", definition, first - 99)
    vector = second - 46
    dx, dy, dz, length = unpack_from("<4d", definition, vector)
    require(z == dz == 0 and origin == duplicate_origin and close(hypot(dx, dy, dz), 1)
            and length > 0 and dist((x, y, z), (origin[0] + dx * length,
                                                  origin[1] + dy * length, origin[2])) < 2e-10,
            f"Unexpected attachment coordinates for {text}")
    baseline = displayed - 44
    display_x, display_y, display_z = unpack_from("<3d", display, baseline)
    require(display_x == x and display_z == 0 and close(y - display_y, .0025),
            f"Display baseline disagrees with the editable note {text}")

    glyph_start = first + 418 + encoded_size + glyph_prefix_extra
    font = "Century Gothic"
    glyphs = tuple(unpack_from("<H", definition, glyph_start + index * 40)[0] for index in range(len(text)))
    font_size = unpack_from("<f", definition, glyph_start + 12)[0]
    advances = unpack_from(f"<{len(text)}f", display, displayed + encoded_size + 6)
    first_advance = unpack_from("<f", definition, glyph_start + 34)[0]
    other_advances = tuple(unpack_from("<f", definition, glyph_start + index * 40 + 16)[0]
                           for index in range(len(text) - 1))
    require(definition[anchor + 30:glyph_start].startswith(wide(font))
            and glyphs == tuple(map(ord, text)) and close(font_size, .0025)
            and advances == (first_advance, *other_advances)
            and all(0 < advance <= font_size for advance in advances),
            f"Unexpected positioned glyphs for {text}")
    total_width = sum(advances)
    require(0 <= x <= width - total_width and 0 <= display_y <= y <= height,
            f"Note {text} extends outside the sheet")
    return (Label(text, x * 1000, y * 1000, font, font_size * 1000, total_width * 1000),
            PlacementFields(anchor, origin, vector, baseline, y - display_y))


def inspect_streams(streams):
    definition, display, keywords = (streams[key].expanded for key in (DEFINITION, DISPLAY, KEYWORDS))
    root = ET.fromstring(keywords.removeprefix(b"\x86"))
    require(root.tag == "Keywords", "Expected the native sheet-format keyword index")
    sheet, = (node for node in root.findall("./Sheet") if node.get("Type") == "Sheet")
    name = sheet.get("Name")
    require(sheet.findtext("PaperSize") == "USER_SIZE" and name
            and sum(item.get("Type") == "Sheet Format" for item in root.findall("./Sheet")) == 2,
            "Expected a single sheet with two sheet-format records")
    preview_names = streams["SheetPreviews/SheetNames"].expanded
    require(preview_names == b"\x01\x00" + wide(name) + bytes(4), "Unexpected sheet preview roster")
    template, = records(definition, b"moDrTemplate", 1)
    border, = records(definition, BORDER, 1)
    note_start, = records(definition, b"moDisplayNote_c", 1)
    require(template < note_start < border and definition[border + len(BORDER) + 2:].startswith(wide("Border1")),
            "Expected an automatic Border1 sheet format")
    layouts = [layout for stamp, layout in LAYOUTS.items() if stamp in streams]
    require(len(layouts) == 1, "Expected a measured sheet-format display version")
    border_extent, glyph_prefix_extra = layouts[0]
    height, width = unpack_from("<2d", display, len(display) - 110)
    require((width, height) in {(.297, .210), (.210, .297)}
            and unpack_from("<d", definition, border - 30)[0] == height
            and definition[border:border + border_extent].count(pack("<3d", width, height, 0)) == 1,
            "Expected matching landscape or portrait A4 dimensions")
    indexed_text = [node.text for node in root.findall("./Note")]
    labels = {}
    fields = {}
    for text in STATIC_LABELS:
        require(indexed_text.count(text) == 1, f"No unique indexed label {text}")
        labels[text], fields[text] = read_label(text, definition, display, width, height, note_start, border,
                                                glyph_prefix_extra)
    return SheetFormat(name, width * 1000, height * 1000, tuple(labels.values())), fields


def read(path):
    path = Path(path)
    require(path.suffix.casefold() == ".slddrt", "Expected a native .SLDDRT file")
    return inspect_streams(archive_api()["read_archive"](path).streams)[0]


def move_labels(source, target, moves):
    """Publish a new file with moved static labels, in page millimetres."""
    source, target = Path(source), Path(target)
    require(source.suffix.casefold() == target.suffix.casefold() == ".slddrt", "Expected .SLDDRT paths")
    require(source.resolve() != target.resolve(), "The edited format needs a new filename")
    require(moves and set(moves) <= set(STATIC_LABELS), "Supply one or more supported static labels")
    api = archive_api()
    original = api["read_archive"](source)
    layout, fields = inspect_streams(original.streams)
    definition, display = (bytearray(original.streams[key].expanded) for key in (DEFINITION, DISPLAY))
    for label in layout.labels:
        if label.text not in moves:
            continue
        x_mm, y_mm = moves[label.text]
        current = fields[label.text]
        require(isfinite(x_mm) and isfinite(y_mm) and 0 <= x_mm <= layout.width_mm - label.advance_mm
                and current.baseline_drop * 1000 <= y_mm <= layout.height_mm,
                f"New anchor for {label.text} must leave the complete label on the page")
        x, y = x_mm / 1000, y_mm / 1000
        dx, dy = x - current.origin[0], y - current.origin[1]
        length = hypot(dx, dy)
        require(length > 1e-10, f"New anchor for {label.text} coincides with its reference origin")
        pack_into("<2d", definition, current.anchor, x, y)
        pack_into("<4d", definition, current.vector, dx / length, dy / length, 0, length)
        pack_into("<2d", display, current.baseline, x, y - current.baseline_drop)

    replacements = {DEFINITION: bytes(definition), DISPLAY: bytes(display)}
    output = api["rewrite_archive"](original, replacements, relocate=True)
    saved = api["parse_archive"](output)
    expected = {key: replacements.get(key, stream.expanded) for key, stream in original.streams.items()}
    require({key: stream.expanded for key, stream in saved.streams.items()} == expected,
            "The archive rewrite changed an unrelated stream")
    edited, _ = inspect_streams(saved.streams)
    for before, after in zip(layout.labels, edited.labels, strict=True):
        expected = moves.get(before.text, (before.x_mm, before.y_mm))
        require(before.text == after.text and close(after.x_mm, expected[0]) and close(after.y_mm, expected[1]),
                f"The rewritten anchor of {before.text} did not reopen at {expected}")
    with target.open("xb") as destination:
        destination.write(output)
    return edited


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--move", nargs=3, action="append", metavar=("LABEL", "X_MM", "Y_MM"))
    args = parser.parse_args()
    if args.output is None and args.move is None:
        layout = read(args.source)
    elif args.output is not None and args.move:
        moves = {name: (float(x), float(y)) for name, x, y in args.move}
        if len(moves) != len(args.move):
            parser.error("each label can be moved once")
        layout = move_labels(args.source, args.output, moves)
    else:
        parser.error("--output and --move must be used together")
    print(json.dumps(asdict(layout), indent=2))


if __name__ == "__main__":
    main()
