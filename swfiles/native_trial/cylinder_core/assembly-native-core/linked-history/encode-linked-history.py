"""Serialize the resolved feature tree of the measured two-component angle assembly."""

from argparse import ArgumentParser
from dataclasses import dataclass
from math import cos, nextafter, radians, sin
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from


HERE = Path(__file__).resolve().parent
EMPTY = run_path(str(HERE.parent / "resolved-history/encode-history.py"))
DECL, WIDE, le = EMPTY["DECL"], EMPTY["WIDE"], EMPTY["le"]
CLASS_BIAS = 15
MAP_INDEX = 106
LINKED_FOLDER_TIME = (0x01dd7f1f, 0xe77e92e9)
LINKED_SELECTION_TIME = (0x01dd7f1f, 0xe77eba1f)
LINKED_NOTES_TIME = (0x01dd7f1f, 0xe77e6be2)
R_FIXED = .010
R_MOVING = .012
MOVING_DEPTH = .015
MOVING_Z = .025


@dataclass(frozen=True)
class DisplayBounds:
    half_x: float
    half_y: float
    half_z: float
    center_y: float
    center_z: float


def view_bounds(angle):
    if not 30 <= angle <= 45:
        raise ValueError("The measured linked assembly uses a 30 to 45 degree Front Plane angle")
    c, s = cos(radians(angle)), sin(radians(angle))
    radial_y = R_MOVING * c
    y_min = -radial_y - MOVING_DEPTH * s
    y_max = max(R_FIXED, radial_y)
    z_max = (MOVING_DEPTH * c + R_MOVING * s) + MOVING_Z
    y_span = y_max - y_min
    cy = (y_min + y_max) / 2
    if angle == 30:
        # At the measured 30° save, both Y limits come from the moving
        # cylinder. The native center rounds one ULP toward zero.
        cy = nextafter(-MOVING_DEPTH * s / 2, 0)
    return DisplayBounds(
        R_MOVING * 1.1,
        y_span / 2 + y_span * .05,
        z_max / 2 + z_max * .05,
        cy,
        z_max / 2,
    )


def replace_once(data, old, new):
    if data.count(old) != 1:
        raise ValueError("Unexpected feature record layout")
    return data.replace(old, new)


def named_links(data, names):
    for name in names:
        data = replace_once(data, le("H", 0x8004) + WIDE(name), le("H", 0x8006) + WIDE(name))
    return data


def named_plane(name, object_id):
    encoded = EMPTY["named"](name, object_id, geometric=True)
    return named_links(encoded, (name,))


def replace_timestamp(data, old, new):
    return replace_once(data, le("2I", *old), le("2I", *new))


def linked_folders():
    options = EMPTY["Defaults"](map_index=MAP_INDEX)
    base = EMPTY["folders"](options)
    template_time = EMPTY["ASSEMBLY_FOLDER_TIME"]
    selection = EMPTY["folder"]("moSelectionSetFolder_c", "Selection Sets", 23, template_time)
    base = replace_once(base, selection, replace_timestamp(selection, template_time, LINKED_SELECTION_TIME))
    current = le("2I", *template_time)
    if base.count(current) != 4:
        raise ValueError("Unexpected linked folder timestamp roster")
    base = base.replace(current, le("2I", *LINKED_FOLDER_TIME))
    shared = EMPTY["annotations"](0)
    annotations = EMPTY["annotations"](CLASS_BIAS)
    note_time = le("2I", 31293207, 1956469043)
    if annotations.count(note_time) != 2:
        raise ValueError("Expected the two linked annotations")
    annotations = annotations.replace(note_time, le("2I", *LINKED_NOTES_TIME))
    annotations = annotations[:-2] + le("H", 58 + CLASS_BIAS)
    base = replace_once(base, shared, annotations)
    return named_links(base, (
        "Comments", "Favorites", "History", "Selection Sets", "Sensors", "Live Section Planes",
        "Design Binder", "Annotations", "Notes", "Notes1___EndTag___", "Markups", "Equations",
    ))


def linked_planes(bounds):
    x, y, z = bounds.half_x, bounds.half_y, bounds.half_z
    cy, cz = bounds.center_y, bounds.center_z
    records = (
        ("Front Plane", 3, (0, 0, 1), None, (-x, cy + y, 0), (x, y), (0, cy, 0),
         EMPTY["ASSEMBLY_DATUM_TIME"]),
        ("Top Plane", 4, (0, 1, 0), (1, 0, 0, 0, 0, 1, 0, -1, 0), (-x, 0, cz - z),
         (x, z), (0, 0, cz), EMPTY["ASSEMBLY_DATUM_TIME"]),
        ("Right Plane", 5, (1, 0, 0), (-0.0, 0, 1, -0.0, 1, 0, -1, 0, 0), (0, cy + y, cz + z),
         (z, y), (0, cy, cz), EMPTY["ASSEMBLY_ORIGIN_TIME"]),
    )
    out = bytearray()
    for name, number, normal, pose, corner, (width, height), center, when in records:
        first = name == "Front Plane"
        tag = DECL("moRefPlane_c") if first else le("H", 0x807e + CLASS_BIAS)
        datum = DECL("moDefaultRefPlnData_c") if first else le("H", 0x8081 + CLASS_BIAS)
        rotation = le("B", 0) if pose is None else le("B9d", 1, *pose)
        out.extend(tag + named_plane(name, number) + EMPTY["feature"](101, *when))
        out.extend(le("34xI16xI54x3dI10x", 1, 1, *corner, 5))
        out.extend(datum + le("6d", 0, 0, 0, *normal) + rotation)
        out.extend(le("4dB4d6x2iB3dI12x", 0, 0, 0, 1, 0,
                      width, -width, height, -height, -4, -4, 0, *center, 1))
    return bytes(out)


def linked_origin():
    data = bytearray(named_links(EMPTY["origin"](), ("Origin",)))
    # The fixed Origin point carries two aliases to its array class and
    # one alias to the Front Plane component handle.
    for offset, marker in ((508, 0x8046), (682, 0x8046), (769, 0x802b)):
        if unpack_from("<H", data, offset)[0] != marker:
            raise ValueError("Unexpected Origin lookup alias")
        pack_into("<H", data, offset, marker + CLASS_BIAS)
    return bytes(data)


def linked_mate_group():
    data = bytearray(named_links(EMPTY["mate_group"](), ("Mates",)))
    if data[103] != 0:
        raise ValueError("Unexpected MateGroup flag field")
    data[103] = 0x40
    return bytes(data)


def encode_linked(angle_degrees=30):
    """Generate the resolved-feature stream without opening a native file."""
    return linked_folders() + linked_planes(view_bounds(angle_degrees)) + linked_origin() + linked_mate_group()


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("witness", type=Path)
    parser.add_argument("--angle", type=float, default=30)
    args = parser.parse_args()
    archive = run_path(str(HERE.parent.parent / "standalone-feature-writer.py"))["read_archive"]
    expected = archive(args.witness).streams[EMPTY["RESOLVED"]].expanded
    actual = encode_linked(args.angle)
    if expected != actual:
        changes = [(index, old, new) for index, (old, new) in enumerate(zip(expected, actual)) if old != new]
        raise ValueError(f"Wrong resolved features, lengths {len(expected)}/{len(actual)}. Differences {changes[:40]}")
    print(f"Exact generated {len(actual)}-byte linked assembly history at {args.angle:g}°")
