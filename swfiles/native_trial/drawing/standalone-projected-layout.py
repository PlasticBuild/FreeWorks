"""Read and move the observed aligned Front and Right native drawing views."""

from argparse import ArgumentParser
from dataclasses import dataclass
from math import hypot, isclose
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack_into, unpack_from
import sys
from xml.etree.ElementTree import fromstring


HERE = Path(__file__).resolve().parent
ARCHIVE_MODULE = HERE.parent / "standalone-feature-writer.py"
DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"
FRONT = "*Front".encode("utf-16-le")
RIGHT = b"moUnfoldedView"
NODE = b"moNodeName_c"
PAGE = (.297, .210)
FRONT_MARGIN = .0242
RIGHT_X_MARGIN = .0192
RECTANGLE_HALF_WIDTH = .015
RECTANGLE_HALF_HEIGHT = .020


@dataclass(frozen=True)
class ProjectedLayout:
    sheet: str
    front_label: str
    right_label: str
    model: str
    note: str
    front_x: float
    right_x: float
    y: float
    front_marker: int
    right_label_offset: int


def require(condition, message):
    if not condition:
        raise ValueError(message)


def near(left, right):
    return isclose(left, right, rel_tol=0, abs_tol=1e-12)


def unique(data, marker):
    require(data.count(marker) == 1, f"Expected one native marker {marker!r}")
    return data.index(marker)


def check_doubles(data, offset, expected):
    actual = unpack_from(f"<{len(expected)}d", data, offset)
    require(all(near(value, target) for value, target in zip(actual, expected, strict=True)),
            f"Unexpected native values {actual!r} at offset {offset}, expected {expected!r}")


def read_layout(definition, metadata):
    keywords = fromstring(metadata[unique(metadata, b"<?xml "):])
    sheet, = keywords.findall("Sheet")
    require(sheet.findtext("PaperSize") == "A4"
            and sheet.findtext("ScaleNumerator") == "2.000000"
            and sheet.findtext("ScaleDenominator") == "1.000000",
            "Expected the 2:1 A4 drawing")
    views = {view.attrib["Name"]: view for view in sheet.findall("View")}
    require(len(views) == 2 and len(sheet.findall("View")) == 2,
            "Expected two views on the sheet")
    model_names = {PureWindowsPath(view.text.strip()).name.casefold() for view in views.values()}
    require(len(model_names) == 1 and all(view.attrib.get("Description") == "Default" for view in views.values()),
            "Views must share the same Default model configuration")
    note, = keywords.findall("Note")
    require(bool(note.text), "Expected one existing sheet note")
    front_at = unique(definition, FRONT)
    right_class = unique(definition, RIGHT)
    child_label_at = right_class + 22
    require(definition[child_label_at - 4:child_label_at - 1] == b"\xff\xfe\xff",
            "Could not locate the projected view label")
    length = definition[child_label_at - 1]
    child_label = definition[child_label_at:child_label_at + 2 * length].decode("utf-16-le")
    require(child_label in views and length == 15, "Expected the tested projected-view label layout")
    front_label, = views.keys() - {child_label}
    check_doubles(definition, child_label_at + 4830, (PAGE[1], PAGE[0]))
    front_x, y = unpack_from("<2d", definition, front_at - 757)
    right_x, right_y = unpack_from("<2d", definition, child_label_at + 1423)
    require(near(y, right_y), "Projected view is not aligned with the base view")
    check_doubles(definition, front_at - 592, (front_x, y))
    check_doubles(definition, child_label_at + 4015, (right_x, y))
    check_doubles(definition, child_label_at + 3634,
                  (0, 0, 1, 0, 1, 0, -1, 0, 0, right_x + RECTANGLE_HALF_WIDTH, y, 0, 2))
    model = PureWindowsPath(views[front_label].text.strip()).name
    return ProjectedLayout(sheet.attrib["Name"], front_label, child_label, model, note.text,
                           front_x, right_x, y, front_at, child_label_at)


def update(data, base, current, target, positions):
    for offsets, multiplier, local in positions:
        for relative in offsets:
            offset = base + relative
            check_doubles(data, offset, (multiplier * current + local,))
            pack_into("<d", data, offset, multiplier * target + local)


def display_shift(layout):
    sheet_units = len(layout.sheet.encode("utf-16-le")) // 2
    return 6 * (len(layout.note) - 12) + 2 * (sheet_units - 15)


def move_right(definition, display, layout, target):
    old = layout.right_x
    front = layout.front_x
    node = unique(definition, NODE)
    fixed_min = front - FRONT_MARGIN
    extents = lambda x: hypot(x + RIGHT_X_MARGIN - fixed_min, 2 * FRONT_MARGIN) / 2
    check_doubles(definition, node - 102, (extents(old),))
    pack_into("<d", definition, node - 102, extents(target))
    update(definition, node, old, target, (
        ((-174,), .5, (fixed_min + RIGHT_X_MARGIN) / 2), ((-150,), 1, RIGHT_X_MARGIN),
    ))
    update(definition, layout.right_label_offset, old, target, (
        ((1423, 4015), 1, 0), ((1472, 2200), -.5, 0),
        ((3706, 3999, 4591), 1, RECTANGLE_HALF_WIDTH),
        ((3951,), 1, -RIGHT_X_MARGIN), ((3967,), 1, RIGHT_X_MARGIN),
        ((3983, 4575), 1, -RECTANGLE_HALF_WIDTH),
    ))
    shift = display_shift(layout)
    update(display, shift, old, target, (
        ((5273, 5657), 1, 0), ((5310,), 1, -RIGHT_X_MARGIN),
        ((5326,), 1, RIGHT_X_MARGIN), ((5342,), 1, -RECTANGLE_HALF_WIDTH),
        ((5358,), 1, RECTANGLE_HALF_WIDTH),
    ))


def move_aligned_y(definition, display, layout, target):
    old = layout.y
    owner_path = unique(definition, b"moFR_c") + 10
    require(definition[owner_path:owner_path + 3] == b"\xff\xfe\xff",
            "Unable to locate the center-mark source owner")
    owner_width_delta = 2 * (definition[owner_path + 3] - 107)
    update(definition, unique(definition, NODE), old, target, (
        ((-166,), 1, 0), ((-142,), 1, FRONT_MARGIN), ((-118,), 1, -FRONT_MARGIN),
    ))
    update(definition, layout.front_marker, old, target, (
        ((-5651 - owner_width_delta, -4549, -4517), 1, -.01395401660933323),
        ((-3568, -749, -584), 1, 0), ((-3519, -2791), -.5, 0),
        ((-648,), 1, -FRONT_MARGIN), ((-632,), 1, FRONT_MARGIN),
        ((-616, -66), 1, -RECTANGLE_HALF_HEIGHT), ((-600, -50), 1, RECTANGLE_HALF_HEIGHT),
    ))
    update(definition, layout.right_label_offset, old, target, (
        ((1431, 3714, 4023), 1, 0), ((1480, 2208), -.5, 0),
        ((3959,), 1, -FRONT_MARGIN), ((3975,), 1, FRONT_MARGIN),
        ((3991, 4583), 1, -RECTANGLE_HALF_HEIGHT), ((4007, 4599), 1, RECTANGLE_HALF_HEIGHT),
    ))
    shift = display_shift(layout)
    update(display, shift, old, target, (
        ((4055, 4112, 4136, 4169, 4226, 4250, 4382, 4406, 4496, 4520, 4580, 4964, 5281, 5665), 1, 0),
        ((4079,), 1, .005), ((4193,), 1, -.005),
        ((4325,), 1, .010), ((4349,), 1, .025),
        ((4439,), 1, -.010), ((4463,), 1, -.025),
        ((4617, 5318), 1, -FRONT_MARGIN), ((4633, 5334), 1, FRONT_MARGIN),
        ((4649, 5350), 1, -RECTANGLE_HALF_HEIGHT), ((4665, 5366), 1, RECTANGLE_HALF_HEIGHT),
    ))


def write_layout(source, target, child_x_mm, aligned_y_mm):
    api = run_path(str(ARCHIVE_MODULE))
    original = api["read_archive"](source)
    layout = read_layout(original.streams[DEFINITION].expanded, original.streams[KEYWORDS].expanded)
    definition = bytearray(original.streams[DEFINITION].expanded)
    display = bytearray(original.streams[DISPLAY].expanded)
    require(len(display) == 5809 + display_shift(layout), "Unexpected projected display size")
    child_x = layout.right_x if child_x_mm is None else child_x_mm / 1000
    y = layout.y if aligned_y_mm is None else aligned_y_mm / 1000
    require(layout.front_x < child_x <= PAGE[0] - RIGHT_X_MARGIN and .025 <= y <= PAGE[1] - .025,
            "Move the aligned views within the measured A4 sheet")
    if not near(child_x, layout.right_x):
        move_right(definition, display, layout, child_x)
    if not near(y, layout.y):
        move_aligned_y(definition, display, layout, y)
    replacements = {DEFINITION: bytes(definition), DISPLAY: bytes(display)}
    try:
        result = api["rewrite_archive"](original, replacements)
    except api["ArchiveError"] as error:
        if "will not fit" not in str(error):
            raise
        result = api["rewrite_archive"](original, replacements, relocate=True)
    verified = api["parse_archive"](result)
    restored = read_layout(verified.streams[DEFINITION].expanded, verified.streams[KEYWORDS].expanded)
    require(near(restored.right_x, child_x) and near(restored.y, y), "Projected layout readback failed")
    require(all(stream.expanded == replacements.get(name, original.streams[name].expanded)
                for name, stream in verified.streams.items()), "Unexpected stream changes")
    with target.open("xb") as output:
        output.write(result)
    return restored


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    parser.add_argument("--right-x", type=float)
    parser.add_argument("--aligned-y", type=float)
    args = parser.parse_args()
    guard = HERE / "standalone-note.py"
    if not guard.is_file():
        guard = ARCHIVE_MODULE.parent / "drawing-oracle/standalone-note.py"
    sys.addaudithook(run_path(str(guard))["reject_external_access"])
    print(write_layout(args.source, args.target, args.right_x, args.aligned_y))
