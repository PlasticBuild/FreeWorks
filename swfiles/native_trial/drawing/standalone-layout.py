"""Move the front view and sheet note in the measured native A4 drawing."""

from argparse import ArgumentParser
from dataclasses import dataclass
import math
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from
import sys


HERE = Path(__file__).resolve().parent
ARCHIVE_MODULE = HERE.parent / "standalone-feature-writer.py"
NOTE_MODULE = HERE / "standalone-note-length.py"
DEFINITION = "Contents/Definition"
DISPLAY = "Contents/DisplayLists"
KEYWORDS = "swXmlContents/KeyWords"
FRONT = "*Front".encode("utf-16-le")
NOTE_CACHE = 3519
MARGIN = .0242

# Definition positions relative to the *Front CString and local offsets from the
# current view center. A native position-only save established the field roster.
DEFINITION_POINTS = (
    ((-3576, -757, -592), (0, 0)),
    ((-656,), (-MARGIN, -MARGIN)), ((-640,), (MARGIN, MARGIN)),
    ((-624, -74), (-.02, -.02)), ((-608, -58), (.02, .02)),
    ((-5659, -4557, -4525), (-.01432778491136896, -.01395401660933323)),
)
TRANSFORM_POINTS = (-3527, -2799)
DISPLAY_POINTS = (
    ((4029, 4086, 4143, 4200, 4554, 4938), (0, 0)),
    ((4053,), (0, .005)), ((4110,), (-.005, 0)),
    ((4167,), (0, -.005)), ((4224,), (.005, 0)),
    ((4299,), (0, .01)), ((4323,), (0, .025)),
    ((4356,), (-.01, 0)), ((4380,), (-.025, 0)),
    ((4413,), (0, -.01)), ((4437,), (0, -.025)),
    ((4470,), (.01, 0)), ((4494,), (.025, 0)),
    ((4591,), (-MARGIN, -MARGIN)), ((4607,), (MARGIN, MARGIN)),
    ((4623,), (-.02, -.02)), ((4639,), (.02, .02)),
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def near(a, b):
    return math.isclose(a, b, rel_tol=0, abs_tol=1e-12)


def equal_points(a, b):
    return all(near(x, y) for x, y in zip(a, b, strict=True))


def add(a, b):
    return tuple(x + y for x, y in zip(a, b, strict=True))


def check_point(data, offset, expected):
    require(0 <= offset <= len(data) - 16, f"Point extends beyond its stream at {offset}")
    actual = unpack_from("<2d", data, offset)
    require(equal_points(actual, expected), f"Unexpected point at {offset}: {actual!r}")


def move_points(data, base, point_groups, old, new):
    for positions, local in point_groups:
        for relative in positions:
            at = base + relative
            check_point(data, at, add(old, local))
            pack_into("<2d", data, at, *add(new, local))


def unique(data, marker):
    require(data.count(marker) == 1, f"Expected one {marker!r} marker")
    return data.index(marker)


def early_outline(data, old):
    """Locate the ordered 3D center, upper-right and lower-left outline cache."""
    upper = add(old, (MARGIN, MARGIN))
    lower = add(old, (-MARGIN, -MARGIN))
    expected = (*old, 0, *upper, 0, *lower, 0)
    stop = unique(data, b"moNodeName_c")
    matches = [offset for offset in range(0, stop - 71)
               if equal_points(unpack_from("<9d", data, offset), expected)]
    require(len(matches) == 1, "Expected one early center/outline record")
    return matches[0]


@dataclass(frozen=True)
class Layout:
    view: tuple[float, float]
    note: tuple[float, float]
    front: int
    note_anchor: int
    note_vector: int
    text: str


def inspect_layout(streams, note_codec):
    definition = streams[DEFINITION].expanded
    display = streams[DISPLAY].expanded
    text = note_codec["find_note"](streams[KEYWORDS].expanded)
    first, second = note_codec["find_strings"](definition, text)
    front = unique(definition, FRONT)
    require(unpack_from("<2d", definition, front + 162) == (.210, .297), "Expected landscape A4")
    require(all(unpack_from("<d", definition, front - delta)[0] == 2 for delta in (733, 568)),
            "Expected the verified 2:1 front-view scale")
    view = unpack_from("<2d", definition, front - 757)
    check_point(definition, front - 592, view)
    require(len(display) == 5090 + 6 * (len(text) - 9), "Unrecognized center-mark and view display records")
    note_anchor = first + len(text.encode("utf-16-le"))
    x, y, z = unpack_from("<3d", definition, note_anchor)
    require(z == 0, "Expected the note to lie on the sheet")
    return Layout(view, (x, y), front, note_anchor, second - 46, text)


def move_note(definition, display, layout, target):
    old = layout.note
    require(0 <= target[0] <= .297 and 0 <= target[1] <= .210, "Note anchor must be on A4")
    direction_x, direction_y, direction_z, length = unpack_from("<4d", definition, layout.note_vector)
    require(length > 0 and near(direction_x ** 2 + direction_y ** 2 + direction_z ** 2, 1)
            and abs(direction_z) < 1e-12, "Unrecognized note location vector")
    vector = (direction_x * length + target[0] - old[0],
              direction_y * length + target[1] - old[1], direction_z * length)
    new_length = math.hypot(*vector)
    require(new_length > 1e-10, "The note anchor coincides with the vector origin")
    pack_into("<4d", definition, layout.note_vector, *(value / new_length for value in vector), new_length)
    pack_into("<2d", definition, layout.note_anchor, *target)
    baseline_delta = .00452569453045725
    check_point(display, NOTE_CACHE, (old[0], old[1] - baseline_delta))
    pack_into("<2d", display, NOTE_CACHE, target[0], target[1] - baseline_delta)


def move_view(definition, display, layout, target):
    old = layout.view
    edge = .025
    require(edge <= target[0] <= .297 - edge and edge <= target[1] <= .210 - edge,
            "The complete circle and center mark must fit on the A4 sheet")
    early = early_outline(definition, old)
    move_points(definition, early, (((0,), (0, 0)), ((24,), (MARGIN, MARGIN)),
                                    ((48,), (-MARGIN, -MARGIN))), old, target)
    move_points(definition, layout.front, DEFINITION_POINTS, old, target)
    for relative in TRANSFORM_POINTS:
        at = layout.front + relative
        check_point(definition, at, tuple(-value / 2 for value in old))
        pack_into("<2d", definition, at, *(value / -2 for value in target))
    move_points(display, 6 * (len(layout.text) - 9), DISPLAY_POINTS, old, target)


def write_layout(source, output, view=None, note=None, *, note_text=None):
    require(source.suffix.lower() == output.suffix.lower() == ".slddrw", "Expected native .SLDDRW paths")
    require(view is not None or note is not None, "Supply the new view center or note anchor")
    api = run_path(str(ARCHIVE_MODULE))
    note_codec = run_path(str(NOTE_MODULE))
    archive = api["read_archive"](source)
    layout = inspect_layout(archive.streams, note_codec)
    definition = bytearray(archive.streams[DEFINITION].expanded)
    display = bytearray(archive.streams[DISPLAY].expanded)
    if view is not None:
        move_view(definition, display, layout, tuple(value / 1000 for value in view))
    if note is not None:
        move_note(definition, display, layout, tuple(value / 1000 for value in note))
    replacements = {DEFINITION: bytes(definition), DISPLAY: bytes(display)}
    if note_text is not None and note_text != layout.text:
        replacements = note_codec["replacement_streams"](
            definition, display, archive.streams[KEYWORDS].expanded, layout.text, note_text)
    try:
        result = api["rewrite_archive"](archive, replacements)
    except api["ArchiveError"] as error:
        if "will not fit" not in str(error):
            raise
        result = api["rewrite_archive"](archive, replacements, relocate=True)
    checked = api["parse_archive"](result)
    require(list(checked.streams) == list(archive.streams), "The archive stream roster changed")
    require(all(entry.expanded == replacements.get(name, archive.streams[name].expanded)
                for name, entry in checked.streams.items()), "Archive readback disagrees with the requested edit")
    restored = inspect_layout(checked.streams, note_codec)
    require(equal_points(restored.view, layout.view if view is None else tuple(value / 1000 for value in view))
            and equal_points(restored.note, layout.note if note is None else tuple(value / 1000 for value in note)),
            "Drawing placement readback disagrees")
    with output.open("xb") as destination:
        destination.write(result)
    return restored


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--view", type=float, nargs=2, metavar=("X_MM", "Y_MM"))
    parser.add_argument("--note", type=float, nargs=2, metavar=("X_MM", "Y_MM"))
    args = parser.parse_args()
    note_codec = run_path(str(HERE / "standalone-note.py"))
    sys.addaudithook(note_codec["reject_external_access"])
    result = write_layout(args.source, args.output, args.view, args.note)
    print(f"{args.output.name}: view={tuple(v * 1000 for v in result.view)} mm, "
          f"note={tuple(v * 1000 for v in result.note)} mm")


if __name__ == "__main__":
    main()
