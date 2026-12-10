"""Serialize the native assembly environment, cameras and manager records."""

from pathlib import Path
from runpy import run_path
from uuid import UUID


HERE = Path(__file__).resolve().parent
PART = run_path(str(HERE.parent / "history-structure-expansion/config-tail/encode-tail.py"))
DECL, WIDE, le = PART["DECL"], PART["WIDE"], PART["le"]
named, feature_block = PART["named"], PART["feature_block"]
NEAR_ZERO = -3.5527136788005e-15
CAMERAS = (
    ("*Normal To", None),
    ("*Front", None),
    ("*Back", (-1, 0, 6.982962677686267e-15, -0.0, 1, 0, -6.982962677686267e-15, -0.0, -1)),
    ("*Left", (NEAR_ZERO, -0.0, -1, 0, 1, -0.0, 1, 0, NEAR_ZERO)),
    ("*Right", (NEAR_ZERO, 0, 1, 0, 1, 0, -1, 0, NEAR_ZERO)),
    ("*Top", (1, -0.0, 0, 0, NEAR_ZERO, 1, -0.0, -1, NEAR_ZERO)),
    ("*Bottom", (1, 0, 0, 0, NEAR_ZERO, -1, 0, 1, NEAR_ZERO)),
    ("*Isometric", (0.7071067811865464, -0.4082040559113551, 0.5773815451999837,
                    2.7755575615628914e-17, 0.8165408118857499, 0.5772877120855426,
                    -0.7071067811865488, -0.4082040559113538, 0.5773815451999819)),
    ("*Trimetric", (0.8844181216774213, -0.24036589468392133, 0.400036026779314,
                    1.3877787807814457e-17, 0.8571673007021341, 0.5150380749100181,
                    -0.4666953889300622, -0.4555090068042732, 0.7580942940502868)),
    ("*Dimetric", (0.9354143467241411, -0.11785113014268137, 0.33333333326677816,
                   6.938893903907228e-18, 0.942809041610104, 0.33333333325402237,
                   -0.35355339051216605, -0.31180478216719176, 0.8819171037433291)),
)


def lights(template):
    stamp_high, stamp_low = 0x01dd605c, 0xdc5568d1
    head = DECL("moEnvFolder_c") + named("Lights and Cameras", 7) + le("IHH", 0, 0, 4)
    repeated = le("H", 0x803f)
    catalogue = (
        (DECL("moAmbientLight_c"), "Ambient", 12, (0.3, 0.0, 0.0), None),
        (DECL("moDirectionLight_c"), "Directional1", 13, (0.1, 0.3, 0.3), (7.1, 7.1, 0.0)),
        (repeated, "Directional2", 14, (0.0, 0.1, 0.3), (-3.4, 6.1, -7.1)),
        (repeated, "Directional3", 15, (0.0, 0.2, 0.3), (-9.2, 3.4, -1.8)),
    )
    entries = bytearray()
    for tag, label, object_id, colour, direction in catalogue:
        entries.extend(tag + named(label, object_id, geometric=True) + feature_block(101, stamp_high, stamp_low))
        entries.extend(le("3d5I", *colour, 0xffffff, 0, 1, 0, 1))
        entries.extend(WIDE("Ambient-1" if direction is None else "Directional-1"))
        entries.extend(le("3IdIdI", 0, 0, 0, 1.0, 1, 16.0, 0))
        if direction is not None:
            entries.extend(le("3d8x", *direction))
    end = feature_block(101, stamp_high, stamp_low, created=not template, suffix=1, inline=True)
    return head + entries + end + bytes(6)


def cameras():
    items = bytearray(DECL("suObList") + le("H", 0))
    for index, (label, matrix) in enumerate(CAMERAS):
        tag = DECL("moView_c") if index == 0 else le("H", 0x8048)
        items.extend(tag + PART["view"](label, matrix, index, 1.0) + le("H", 0))
    return items + le("B6I", 0, 50, 108, 0, 10, 0, 0)


def managers(template, datum):
    block_name = named(None, 0xffffffff)
    block_name = block_name[:2] + le("I", int(not template)) + block_name[6:]
    stamp = (0, 0) if template else (0x01dd7f25, 0xaeeeb02d)
    sketch = DECL("moSketchBlockMgr_c") + block_name + feature_block(101, *stamp)[:-4]
    identity = UUID("414e64bd-507b-4d39-a036-bcf015c45943").bytes_le
    sketch += identity + le("III3H", 0, 84, 0, 0, 0x8046, int(datum))
    if datum:
        matrix = (1, 0, 0, 0, 0, 1, -0.0, -1, -0.0)
        sketch += DECL("moAnnotationView_c") + PART["annotation"]("*Top", matrix, 200, 1.0)
    notes = le("2I60x2HI", 200 if datum else 199, 199, 0x8046, 0, 0) + WIDE("") * 2 + bytes(30)
    explode = DECL("moExplViewManager_c") + named(None, 1) + feature_block(101, 0x01dd7f17, 0x749d5933)
    explode += le("8xQH", 0xffffffffffffffff, 0)
    timings = DECL("moAssemblyTimings_c") + le("16xI12xI", 1, 0xffffffff)
    return sketch + notes + explode + timings


def encode(*, template=False, datum=False):
    return bytes(lights(template) + cameras() + managers(template, datum))
