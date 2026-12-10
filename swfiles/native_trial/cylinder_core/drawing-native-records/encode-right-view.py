"""Generate the measured 4,721-byte native drawing Right-view object."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into


HERE = Path(__file__).resolve().parent
FIELD_LAYOUT = run_path(str(HERE / "right-view-fields.py"))["RIGHT_FIELDS"]
RIGHT_VIEW_SIZE = 4721
RIGHT_START = 16519
RIGHT_END = RIGHT_START + RIGHT_VIEW_SIZE

DEFAULT_POSITIONS = {
    "right_x": .232, "shared_y": .1055,
    "inverse_x": -.116, "inverse_y": -.05275, "model_transform_x": .247,
    "outline_left": .2127999999999999, "outline_low": .0813,
    "outline_right": .25120000000000003, "outline_high": .1297,
    "model_left": .21699999999999992, "model_low": .08549999999999999,
    "model_right": .24700000000000005, "model_high": .1255,
}


def archive_string(value):
    encoded = value.encode("utf-16-le")
    length = len(encoded) // 2
    if length >= 255:
        raise ValueError("The measured archive uses short Unicode names")
    return pack("<4B", 0xff, 0xfe, 0xff, length) + encoded


def declaration(name):
    ascii_name = name.encode("ascii")
    return pack("<3H", 0xffff, 1, len(ascii_name)) + ascii_name


def emit_fields(size, fields, strings=None, positions=None):
    record = bytearray(size)
    for offset, kind, value in fields:
        if kind == "position":
            pack_into("<d", record, offset, positions[value])
        elif kind == "declaration":
            data = declaration(value)
            record[offset:offset + len(data)] = data
        elif kind in ("text", "text_parameter"):
            data = archive_string(strings[value] if kind == "text_parameter" else value)
            record[offset:offset + len(data)] = data
        elif kind == "unset":
            record[offset:offset + value] = bytes([255]) * value
        else:
            pack_into("<" + kind, record, offset, value)
    return bytes(record)


def generated_right_view(model_title="FreeWorks-Drawing-Cylinder-R10", view_name="FreeWorks-Right",
                         configuration="Default", *, right_x=.232, shared_y=.1055):
    """Build the child without opening a CAD drawing or copied child payload."""
    strings = {
        "model_alias": model_title + "-2",
        "view_name": view_name,
        "configuration": configuration,
        "display_state": f"<{configuration}>_Display State 1",
    }
    widths = {"model_alias": 32, "view_name": 15, "configuration": 7, "display_state": 25}
    if any(len(strings[key].encode("utf-16-le")) != width * 2 for key, width in widths.items()):
        raise ValueError("Name width must match the measured native object layout")
    dx = right_x - DEFAULT_POSITIONS["right_x"]
    dy = shared_y - DEFAULT_POSITIONS["shared_y"]
    positions = {"right_x": right_x, "shared_y": shared_y,
                 "inverse_x": -right_x / 2, "inverse_y": -shared_y / 2}
    for key in ("model_transform_x", "outline_left", "outline_right", "model_left", "model_right"):
        positions[key] = DEFAULT_POSITIONS[key] + dx
    for key in ("outline_low", "outline_high", "model_low", "model_high"):
        positions[key] = DEFAULT_POSITIONS[key] + dy
    return emit_fields(RIGHT_VIEW_SIZE, FIELD_LAYOUT, strings, positions)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("witness", type=Path)
    args = parser.parse_args()
    read = run_path(str(HERE.parent / "standalone-feature-writer.py"))["read_archive"]
    native = read(args.witness).streams["Contents/Definition"].expanded[RIGHT_START:RIGHT_END]
    generated = generated_right_view()
    if native != generated:
        raise ValueError("Generated Right-view fields differ from the native witness")
    print(f"Exact {len(generated)}-byte Right-view record, SHA-256 {sha256(generated).hexdigest()}")
