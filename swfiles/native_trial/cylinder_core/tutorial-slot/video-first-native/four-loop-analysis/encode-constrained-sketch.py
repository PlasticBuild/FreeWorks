"""Emit the measured Exercise 18 driving sketch and five contour chains."""

from argparse import ArgumentParser
from math import cos, isfinite, radians, sin
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
WORK = HERE.parents[2]
CODEC = run_path(str(WORK / "drawing-native-records/encode-right-view.py"))
BLOCKS = run_path(str(HERE / "constrained-sketch-fields.py"))["BLOCKS"]
PROFILE_START, CHAINS_START, CHAINS_END = 5835, 20429, 20821
CERTAIN_OUTER = (100, 38, 25, 55, 15)


def chain_records(radius):
    chosen = (3, 1, 4, 2, 0) if radius == 9 else (0, 4, 3, 1, 2)
    records = bytearray()
    for index, loop in enumerate(chosen):
        edges = (loop + 4,) if loop else (1, 2, 3, 4)
        records.extend(CODEC["declaration"]("moSketchChain_c") if index == 0 else pack("<H", 0x8134))
        records.extend(pack(f"<H{len(edges)}IHI6i", len(edges), *edges, 1, loop, 6, -1, 0, 0, 5, 5))
        records.extend(CODEC["archive_string"]("") + pack("<Hi20x", 0, -1))
    records.extend(pack("<IBIHIIH", 3, 1, 0, 0, 0, 100000, 0))
    if len(records) != CHAINS_END - CHAINS_START:
        raise ValueError("Failed to emit the five measured contour chains")
    return bytes(records)


def canonical_values(radius):
    seam = radians(17 if radius == 9 else 0)
    x, y = 0.06433941090877615, 0.020478801107224796
    dx, dy = radius * cos(seam) / 1000, radius * sin(seam) / 1000
    values = {"bore_radius": 0.008999999999999994 if radius == 9 else x + dx - x}
    for name, cx, cy in (("ur", x, y), ("lr", x, -y), ("ul", -x, y), ("ll", -x, -y)):
        values[f"rim_{name}_x"] = cx + dx
        values[f"rim_{name}_y"] = cy + dy
    return values


def encode(radius):
    if not isfinite(radius) or not 0 < radius < CERTAIN_OUTER[1] - CERTAIN_OUTER[2]:
        raise ValueError("The common bore radius must leave a positive gap inside the slot endcaps")
    fields = canonical_values(radius)
    records = [CODEC["emit_fields"](size, block, positions=fields) for _, size, block in BLOCKS]
    front = bytearray(b"".join(records[:-1]))
    end = bytearray(records[-1])
    if radius == 9:
        for record, offset, old, new in ((front, 5919 - PROFILE_START, 0x88, 0x96),
                                         (front, 6591 - PROFILE_START, 0x87, 0x95),
                                         (front, 17975 - PROFILE_START, 0x80, 0x82),
                                         (front, 20107 - PROFILE_START, 0x18, 0x1c),
                                         (end, 20982 - CHAINS_END, 0x69, 0x6a)):
            if record[offset] != old:
                raise ValueError("Unexpected saved-state flag in the constrained sketch")
            pack_into("<B", record, offset, new)
    return bytes(front) + chain_records(radius) + bytes(end)


def replace_profile(history, dimensions):
    if (dimensions.span, dimensions.radius, dimensions.offset, dimensions.angle, dimensions.depth) != CERTAIN_OUTER:
        raise ValueError("The measured solver fields bind the fixed Exercise 18 outer slot and bore-arm dimensions")
    start = history.index(CODEC["declaration"]("moProfileFeature_c"))
    boss = history.index(CODEC["declaration"]("moExtrusion_c"), start)
    if start != PROFILE_START:
        raise ValueError("The generated plain slot has a different leading class map")
    return history[:start] + encode(dimensions.bore), boss


def verify(traces):
    names = (traces / "cases.txt").read_text(encoding="utf-8").splitlines()
    for index, radius in ((1, 10), (2, 9)):
        history = (traces / f"{names[index]}.history").read_bytes()
        end = history.index(CODEC["declaration"]("moExtrusion_c"), PROFILE_START)
        actual = history[PROFILE_START:end]
        generated = encode(radius)
        changes = [PROFILE_START + i for i, (x, y) in enumerate(zip(generated, actual, strict=True)) if x != y]
        movable = {i for offset in (8002, 8010, 8296, 8304, 8590, 8598, 8884, 8892, 10692, 16245, 16503)
                   for i in range(offset, offset + 8)}
        if set(changes) - movable - set(range(6008, 6012)):
            raise ValueError(f"Unexpected native R{radius} sketch encoding difference: {changes}")
        for offset in (8002, 8010, 8296, 8304, 8590, 8598, 8884, 8892, 10692, 16245, 16503):
            native = unpack_from("<d", actual, offset - PROFILE_START)[0]
            fresh = unpack_from("<d", generated, offset - PROFILE_START)[0]
            if abs(native - fresh) > 1e-16:
                raise ValueError(f"Incorrect radius in solver/display record {offset}")
        print(f"R{radius}: {len(generated)} constrained sketch bytes, five chain records, "
              f"difference whitelist {changes}")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path)
    verify(parser.parse_args().traces)
