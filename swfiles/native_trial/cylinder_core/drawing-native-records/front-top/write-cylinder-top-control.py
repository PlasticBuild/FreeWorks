"""Generate a measured and cross-checked Front/Top structural archive control."""

from argparse import ArgumentParser
from dataclasses import replace
from hashlib import sha256
from math import hypot
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from


HERE = Path(__file__).resolve().parent
FORMAT = run_path(str(HERE / "projection-binding.py"))
RIGHT_WRITER = run_path(str(HERE.parent / "front-right/write-front-right.py"))
BASIS, TOP, RIGHT = (FORMAT[name] for name in ("BASIS", "TOP", "RIGHT"))
FRONT_CENTER = (.1605, .1055)
STOCK_RIGHT = (.232, .1055)
RIGHT_NAME = "FreeWorks-Right"
TOP_NAME = "FreeWorks-Top01"
FRONT_HALF = .0242
PAD_HALF = .015
RADIUS = .020
MARGIN = .0042


def positions(data, offset, old, new):
    observed = unpack_from(f"<{len(old)}d", data, offset)
    if not all(FORMAT["near"](a, b) for a, b in zip(observed, old, strict=True)):
        raise ValueError(f"Unexpected projection values at {offset}: {observed}")
    pack_into(f"<{len(new)}d", data, offset, *new)


def bounds(center, half_x, half_y):
    x, y = center
    return x - half_x, y - half_y, x + half_x, y + half_y


def update_aggregate(definition, header, top_y):
    node = FORMAT["unique"](definition, b"moNodeName_c")
    old_front = bounds(FRONT_CENTER, FRONT_HALF, FRONT_HALF)
    old_right = bounds(STOCK_RIGHT, PAD_HALF + MARGIN, RADIUS + MARGIN)
    future_top = bounds((FRONT_CENTER[0], top_y), RADIUS + MARGIN, PAD_HALF + MARGIN)

    def aggregate(children):
        left = min(old_front[0], children[0])
        low = min(old_front[1], children[1])
        right = max(old_front[2], children[2])
        high = max(old_front[3], children[3])
        return ((left + right) / 2, (low + high) / 2, right, high, left, low,
                hypot(right - left, high - low) / 2)

    now, target = aggregate(old_right), aggregate(future_top)
    for rel, previous, new in zip((-174, -166, -150, -142, -126, -118, -102), now, target, strict=True):
        positions(definition, node + rel, (previous,), (new,))
        positions(header, node + rel - 53, (previous,), (new,))


def top_streams(streams, front, top_y):
    definition = bytearray(streams["Contents/Definition"])
    display = bytearray(streams["Contents/DisplayLists"])
    header = bytearray(streams["Header2"])
    views = (front, TOP_NAME)
    old, = FORMAT["read"](definition, views).values()
    picture = FORMAT["view_display"](display, old)
    begin = old.label_at - 27
    if old.mode != RIGHT or begin + 3665 != old.transform_at or begin + 4606 != old.bounds_at:
        raise ValueError("Expected the measured cylinder's Right record organization")
    center = (FRONT_CENTER[0], top_y)
    new_bounds = bounds(center, RADIUS, PAD_HALF)
    new_outline = bounds(center, RADIUS + MARGIN, PAD_HALF + MARGIN)
    local = (0, PAD_HALF, 0)
    if not (.025 < center[1] <= .210 - PAD_HALF - MARGIN):
        raise ValueError("Top control must fit within the 210 mm height of the A4 sheet")
    if top_y <= FRONT_CENTER[1]:
        raise ValueError("Place the Top control above its Front parent")
    update_aggregate(definition, header, top_y)

    for relative in (1454, 4046):
        positions(definition, begin + relative, STOCK_RIGHT, center)
    inverse = lambda xy: tuple(-value / 2 for value in xy)
    for relative in (1503, 2231):
        positions(definition, begin + relative, inverse(STOCK_RIGHT), inverse(center))
    for relative in (2644, 3410, 3771, 3877):
        mach = (PAD_HALF / 2, 0, 0) if relative < 3665 else (0, 0, 0)
        top_shift = (0, mach[0], 0)
        positions(definition, begin + relative, (*BASIS[RIGHT], *mach, 1),
                  (*BASIS[TOP], *top_shift, 1))
    positions(definition, begin + 3982, picture.outline, new_outline)
    positions(definition, begin + 4014, old.bounds, new_bounds)
    transform = replace(old.transform, basis=BASIS[TOP], origin=(center[0], center[1] + PAD_HALF, 0))
    new = replace(old, transform=transform, bounds=new_bounds, mode=TOP)
    new.write(definition)

    display_at = picture.center_at
    for repeated in (0, 384):
        positions(display, display_at + repeated, STOCK_RIGHT, center)
    positions(display, display_at + 37, picture.outline, new_outline)
    positions(display, display_at + 69, old.bounds, new_bounds)
    replace(picture.transform, basis=BASIS[TOP], origin=local).write(display, picture.axes_at)

    verification, = FORMAT["read"](definition, views).values()
    assert verification == new
    FORMAT["view_display"](display, verification)
    streams.update({"Contents/Definition": bytes(definition),
                    "Contents/DisplayLists": bytes(display), "Header2": bytes(header)})
    del streams["Contents/VBLists"]
    return verification


def write(output, model, top_y_mm, *, sheet="FreeWorks-A4", front="Drawing View1", reference_directory=None):
    codec = RIGHT_WRITER
    variables = codec["identity"](output, model, sheet=sheet, view=front, reference_directory=reference_directory)
    variables["right"] = TOP_NAME
    variables["right_bucket"] = variables["right_alias"] + "@" + TOP_NAME
    streams = codec["make_streams"](variables)
    result = top_streams(streams, front, top_y_mm / 1000)
    archive = codec["FRONT"]["EMPTY"]["NATIVE"]["build"](streams)
    restored = codec["FRONT"]["EMPTY"]["ARCHIVE"]["parse_archive"](archive)
    assert {name: entry.expanded for name, entry in restored.streams.items()} == streams
    with output.open("xb") as file:
        file.write(archive)
    print(f"{sha256(archive).hexdigest()}  {output.name}, {len(streams)} streams")
    print(f"Top control center {result.center}, bounds {result.bounds}, original parent {result.parent}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("model", type=Path)
    parser.add_argument("--top-y-mm", type=float, default=171.25)
    write(**vars(parser.parse_args()))
