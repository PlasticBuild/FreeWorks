"""Re-emit the qualified native first-boss sketch at new driving dimensions."""

from argparse import ArgumentParser
from dataclasses import dataclass
from math import cos, hypot, isclose, isfinite, radians, sin
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
TUTORIAL = HERE.parent
LEGACY = run_path(str(TUTORIAL / "four-loop-analysis/encode-constrained-sketch.py"))
CODEC = LEGACY["CODEC"]
PROFILE = LEGACY["PROFILE_START"]
CHAINS, CHAINS_END = LEGACY["CHAINS_START"], LEGACY["CHAINS_END"]
BOSS = 20998

HALF_SPAN = (6286, 7222, 7546, 9340, 14815, 14839, 17778, 17802, 19270, 19318, 19342)
NEG_HALF_SPAN = (6118, 7045, 7384, 13302, 13326, 13350, 13374, 14767, 14791, 19246)
HALF_WIDTH = (7053, 7230, 13310, 13334)
NEG_HALF_WIDTH = (7392, 7554, 13358, 13382)
SPAN = (11009, 14985, 15009, 19464)
WIDTH = (10868, 13520, 13544)
OFFSET = (11178, 17996, 18020, 19961)
ANGLE = (11380, 19488)
ARM_COS = (17916, 19913)
ARM_SIN = (17722, 17924, 19921)
BORE_CENTER = (
    (1, 1, 7850, 7858),
    (1, -1, 8154, 8162),
    (-1, 1, 8448, 8456),
    (-1, -1, 8742, 8750),
    *((1, 1, at, at + 8) for at in (16261, 16309, 17826, 17850, 19294)),
)
BORE_RIM = (
    (1, 1, 8002, 8010),
    (1, -1, 8296, 8304),
    (-1, 1, 8590, 8598),
    (-1, -1, 8884, 8892),
)
# Roundoff on exact sketch-plane coordinates and fixed dimension text frame.
SOLVER_RESIDUALS = (6126, 6294, 9348, 14775, 14799, 14823, 14847, 14905,
                    17786, 17810, 19190, 19198, 19222, 19254, 19278, 19326, 19350, 19945, 19953)


@dataclass(frozen=True)
class Drives:
    span: float = 100
    radius: float = 38
    bore: float = 10
    offset: float = 25
    angle: float = 55
    depth: float = 15


def _outer(dimensions):
    return dimensions.span, dimensions.radius, dimensions.offset, dimensions.angle, dimensions.depth


def _seam(dimensions):
    relocated = (dimensions.span, dimensions.offset, dimensions.angle) != (100, 25, 55)
    return radians(17) if relocated or dimensions.bore == 9 else 0


def _measure(dimensions):
    span, width, radius, offset, depth = (value / 1000 for value in
                                            (dimensions.span, 2*dimensions.radius, dimensions.bore,
                                             dimensions.offset, dimensions.depth))
    angle = radians(dimensions.angle)
    if not all(isfinite(value) and value > 0 for value in (span, width, radius, offset, angle, depth)):
        raise ValueError("The constrained slot requires finite positive dimensions")
    if angle >= radians(90) or offset+radius >= width/2 or offset*sin(angle) <= radius:
        raise ValueError("Require an acute placement arm and four disjoint bores strictly inside the capsule")
    return span, width, radius, offset, angle, depth


def bore_anchor(dimensions):
    """Return the representative upper-right bore rim point in model metres."""
    span, _width, radius, offset, angle, _depth = _measure(dimensions)
    x = span/2 + offset*cos(angle)
    y = offset*sin(angle)
    seam = _seam(dimensions)
    return x+radius*cos(seam), y+radius*sin(seam)


def numeric_fields(dimensions):
    """Map native sketch, solver and display fields from the six live dimensions."""
    span, width, radius, offset, angle, depth = _measure(dimensions)
    cosine, sine = cos(angle), sin(angle)
    x, y = span/2 + offset*cosine, offset*sine
    seam = _seam(dimensions)
    dx, dy = radius*cos(seam), radius*sin(seam)
    fields = {}
    for offsets, value in (
            (HALF_SPAN, span/2), (NEG_HALF_SPAN, -span/2),
            (HALF_WIDTH, width/2), (NEG_HALF_WIDTH, -width/2),
            (SPAN, span), (WIDTH, width), (OFFSET, offset), (ANGLE, angle),
            (ARM_COS, cosine), (ARM_SIN, sine), ((17730,), -cosine),
            ((10692, 16245, 16503), radius), ((16479,), hypot(x, y)),
            ((19937,), -span), ((5940,), depth if dimensions.span != 100 else 0)):
        fields.update(dict.fromkeys(offsets, value))
    for sign_x, sign_y, pos_x, pos_y in BORE_CENTER:
        fields[pos_x], fields[pos_y] = sign_x*x, sign_y*y
    for sign_x, sign_y, pos_x, pos_y in BORE_RIM:
        fields[pos_x], fields[pos_y] = sign_x*x+dx, sign_y*y+dy
    return fields


def encode(dimensions):
    """Emit the entire constrained sketch without opening a native CAD document."""
    if _outer(dimensions) == LEGACY["CERTAIN_OUTER"]:
        return LEGACY["encode"](dimensions.bore)
    result = bytearray(LEGACY["encode"](10))
    for at, value in numeric_fields(dimensions).items():
        pack_into("<d", result, at-PROFILE, value)
    # Native edits may update chain presentation order and save revision.
    # Fresh files retain the already qualified R10 order and state.
    return bytes(result)


def replace_profile(history, dimensions):
    start = history.index(CODEC["declaration"]("moProfileFeature_c"))
    boss = history.index(CODEC["declaration"]("moExtrusion_c"), start)
    if start != PROFILE:
        raise ValueError("The generated plain slot has a different leading class map")
    return history[:start] + encode(dimensions), boss


def _validated_chains(raw):
    """Verify a native control contains exactly the expected contour IDs and edges."""
    cursor = CHAINS + len(CODEC["declaration"]("moSketchChain_c"))
    records = {}
    for index in range(5):
        if index:
            if raw[cursor:cursor+2] != pack("<H", 0x8134):
                raise ValueError("Unexpected repeated sketch chain class token")
            cursor += 2
        count, = unpack_from("<H", raw, cursor)
        if count not in (1, 4):
            raise ValueError("Unexpected edge count in sketch chain")
        edges = unpack_from(f"<{count}I", raw, cursor+2)
        loop, = unpack_from("<I", raw, cursor+4+4*count)
        expected = (1, 2, 3, 4) if loop == 0 else (loop+4,)
        if edges != expected:
            raise ValueError("Unexpected sketch chain edges")
        end = cursor+62+4*count
        if loop in records:
            raise ValueError("Duplicate sketch contour")
        records[loop] = raw[cursor:end]
        cursor = end
    if sorted(records) != list(range(5)) or cursor != CHAINS_END-21:
        raise ValueError("Missing or duplicate sketch contour")
    return records, raw[cursor:CHAINS_END]


def verify(traces):
    from dataclasses import replace
    names = (traces / "cases.txt").read_text(encoding="utf-8").splitlines()
    baseline = Drives()
    cases = (baseline, replace(baseline, radius=39.5), replace(baseline, span=104),
             replace(baseline, offset=26), replace(baseline, angle=51), replace(baseline, depth=16.5))
    metadata = set(range(6004,6012)) | {5919, 6591, 17975, 20107, 20982}
    for name, dimensions in zip(names, cases, strict=True):
        data = (traces / f"{name}.history").read_bytes()
        expected = encode(dimensions)
        if len(expected) != BOSS-PROFILE or data.index(CODEC["declaration"]("moExtrusion_c"),PROFILE) != BOSS:
            raise ValueError(f"{name}: unexpected solver archive size")
        numeric = dict(numeric_fields(dimensions))
        # Independently verify that differing fixed-axis residuals are near zero or unchanged text-frame coefficients.
        numeric.update({at: unpack_from("<d",expected,at-PROFILE)[0] for at in SOLVER_RESIDUALS})
        for at, value in numeric.items():
            observed, = unpack_from("<d",data,at)
            generated, = unpack_from("<d",expected,at-PROFILE)
            if not (isclose(observed,value,rel_tol=0,abs_tol=1e-15) and
                    isclose(generated,value,rel_tol=0,abs_tol=1e-15)):
                raise ValueError(f"{name}: f64 field {at} mismatch {observed!r}, {generated!r}, expected {value!r}")
        ignored = metadata | {index for at in numeric for index in range(at,at+8)}
        ignored.update(range(CHAINS,CHAINS_END))
        diff = {at for at, (observed, generated) in enumerate(zip(data[PROFILE:BOSS],expected,strict=True),PROFILE)
                if observed != generated}
        unknown = diff-ignored
        if unknown:
            raise ValueError(f"{name}: unclassified changed bytes {sorted(unknown)}")
        records = _validated_chains(data)
        if records != _validated_chains(bytes(PROFILE)+expected):
            raise ValueError(f"{name}: a contour link or its record changed beyond ordering")
        print(f"{name}: {len(numeric)} f64 fields within 1e-15 SI; "
              f"all five contour records verified in native order {list(records[0])}; "
              f"{len(diff-metadata-set(range(CHAINS,CHAINS_END)))} numeric rounding bytes")
    for radius in (9, 10, 8.75, 9.25):
        if encode(Drives(bore=radius)) != LEGACY["encode"](radius):
            raise ValueError(f"Narrow R{radius} sketch bytes changed")
    print("PASS unchanged narrow R9/R10 and tested arbitrary radius outputs")


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("traces", type=Path)
    verify(parser.parse_args().traces)
