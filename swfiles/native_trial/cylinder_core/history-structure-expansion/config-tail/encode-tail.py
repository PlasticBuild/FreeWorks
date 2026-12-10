"""Generate the environment, views and managers at the end of native Config-0."""

from argparse import ArgumentParser
from dataclasses import dataclass, replace
from math import isclose
from pathlib import Path
from runpy import run_path
from struct import calcsize, unpack_from
from uuid import UUID


HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
RESOLVED = run_path(str(HERE.parent / "resolved" / "encode-resolved.py"))
API = RESOLVED["API"]
DECL, WIDE, le = RESOLVED["DECL"], RESOLVED["WIDE"], RESOLVED["le"]
CONFIG = "Contents/Config-0"
VIEWS = (
    ("*Normal To", None), ("*Front", None),
    ("*Back", (-1, 0, 0, 0, 1, 0, 0, 0, -1)),
    ("*Left", (0, 0, -1, 0, 1, 0, 1, 0, 0)),
    ("*Right", (0, 0, 1, 0, 1, 0, -1, 0, 0)),
    ("*Top", (1, 0, 0, 0, 0, 1, 0, -1, 0)),
    ("*Bottom", (1, 0, 0, 0, 0, -1, 0, 1, 0)),
    ("*Isometric", (0.7071067811865476, -0.4082482904638631, 0.5773502691896258, 0, 0.8164965809277261,
                    0.5773502691896258, -0.7071067811865476, -0.4082482904638631, 0.5773502691896258)),
    ("*Trimetric", (0.8844180598548819, -0.24036598549495122, 0.4000361088946441, 0, 0.8571672614722033,
                    0.5150381401995813, -0.4666955060877774, -0.45550903270658033, 0.7580942063623682)),
    ("*Dimetric", (0.9354143466934853, -0.1178511301977579, 0.3333333333333333, 0, 0.9428090415820634,
                   0.3333333333333333, -0.35355339059327373, -0.31180478223116176, 0.8819171036881969)),
)


@dataclass(frozen=True)
class Settings:
    ambient: float = 0.3
    front_view_scale: float = 1.0
    front_annotation_scale: float = 1.0
    env_revision: int = 129
    env_time_low: int = 80820577
    sketch_block_guid: UUID = UUID("9f0252a8-b6f3-489c-ae7e-99d232be98ee")
    next_body_id: int = 101
    prior_atom_count: int = 0
    has_front_annotation: bool = True


def named(name, object_id, *, geometric=False):
    pointer = le("H", 0) if name is None else le("H", 0x8004) + WIDE(name)
    return pointer + le("IHBBII", 0, 0, 0, 0xc0 if geometric else 0x40, object_id, 0) + WIDE("")


def feature_block(revision, time_high, time_low, *, created=False, suffix=0, n_inputs=0, inline=False):
    date = 2024282
    prefix = b"" if inline else le("IHH", 0, 0, n_inputs)
    fields = le("IIBIIIdIH", revision, 0, 0, 17000 if created else 0, date if created else 0,
                17000, 0.0, date, 0)
    tail = (le("6B", 0, 255, 255, 0, 0, 3) + bytes([255]) * 8
            + le("f6II2IH3I", -1.0, 0, 0, 0, 327680, 0, 0, 0xffffffff,
                 time_high, time_low, 2, 350108, 1, suffix))
    return prefix + bytes(12) + fields + WIDE("") + tail


def lights(options):
    env = DECL("moEnvFolder_c") + named("Lights and Cameras", 6) + le("IHH", 0, 0, 4)
    directional = le("H", 0x804b + options.prior_atom_count)
    catalogue = (
        (DECL("moAmbientLight_c"), "Ambient", 12, (options.ambient, 0.0, 0.0), None),
        (DECL("moDirectionLight_c"), "Directional1", 13, (0.1, 0.3, 0.3), (7.1, 7.1, 0.0)),
        (directional, "Directional2", 14, (0.0, 0.1, 0.3), (-3.4, 6.1, -7.1)),
        (directional, "Directional3", 15, (0.0, 0.2, 0.3), (-9.2, 3.4, -1.8)),
    )
    entries = bytearray()
    for tag, name, object_id, colour, direction in catalogue:
        entries.extend(tag + named(name, object_id, geometric=True) + feature_block(101, 31285340, 3692802390))
        entries.extend(le("3d5I", *colour, 0xffffff, 0, 1, 0, 1))
        entries.extend(WIDE("Ambient-1" if direction is None else "Directional-1"))
        entries.extend(le("3IdIdI", 0, 0, 0, 1.0, 1, 16.0, 0))
        if direction is not None:
            entries.extend(le("3d", *direction) + bytes(8))
    close = feature_block(options.env_revision, 31293197, options.env_time_low, created=True, suffix=1, inline=True)
    return env + entries + close + bytes(6)


def view(name, rotation, index, scale):
    transform = le("B", 0) if rotation is None else le("B9d", 1, *rotation)
    display = (bytes(24) + le("d", 1.0) + bytes(26) + le("d", scale) + bytes(3)
               + le("idII", -1, -1.0, 0, index) + bytes(30))
    return WIDE(name) + transform + display


def cameras(options):
    views = bytearray(DECL("suObList") + le("H", 0))
    for index, (name, rotation) in enumerate(VIEWS):
        token = DECL("moView_c") if index == 0 else le("H", 0x8054 + options.prior_atom_count)
        scale = options.front_view_scale if index == 1 else 1.0
        views.extend(token + view(name, rotation, index, scale) + le("H", 0))
    colours = le("BII", 0, 50, 108) + le("3H", 0xffff, 0, len("moFeatColorTab_c")) + b"moFeatColorTab_c"
    return views + colours + le("H4I", 0, 0, 11, 0, 0)


def annotation(name, rotation, index, scale):
    return view(name, rotation, index, scale) + bytes(28) + le("IHiIii", 1, 0, -1, 0, -1, -1)


def managers(options):
    block_head = DECL("moSketchBlockMgr_c") + named(None, 0xffffffff) + feature_block(101, 31293197, 48352702)[:-4]
    list_class = 0x8052 + options.prior_atom_count
    annotation_count = 2 if options.has_front_annotation else 1
    identity = options.sketch_block_guid.bytes_le + le("III3H", 0, 98 + options.prior_atom_count, 0, 0, list_class, annotation_count)
    annotation_top = (1, 0, 0, 0, 0, 1, -0.0, -1, -0.0)
    annotations = DECL("moAnnotationView_c")
    if options.has_front_annotation:
        annotations += annotation("*Front", None, 200, options.front_annotation_scale)
        annotations += le("H", 0x8064 + options.prior_atom_count)
    annotations += annotation("*Top", annotation_top, 199 + annotation_count, 1.0)
    notes = le("4I", 199 + annotation_count, 199, 1, 199) + bytes(30)
    mark = DECL("moPMarkRecord_c") + le("12I", 3, 1, 0, 0, 0, 20, 0, 20, 0, 0, 0, 0)
    mark += le("2HI", list_class, 0, 0) + WIDE("") * 2
    thread = DECL("moCThreadRefMgr_c") + bytes(23) + le("3I", 1, 0, 0)
    explode = DECL("moPrtExplViewManager_c") + named(None, 19) + feature_block(101, 0, 0)
    tail = bytes(8) + bytes([255]) * 8 + le("HII", 0, 20, 1) + bytes(16) + le("3I", options.next_body_id, 0, 0)
    return block_head + identity + annotations + notes + mark + thread + explode + tail


def encode(options=Settings()):
    """Generate all 4,656 bytes in the native class order without reading a part."""
    return bytes(lights(options) + cameras(options) + managers(options))


def alternate_matches(reference):
    built = encode(Settings(env_revision=171, env_time_low=0x0516f3d7))
    # Alternate saved far-view matrices include small rotations as well as signed zero.
    spans = []
    for index, (name, rows) in enumerate(VIEWS):
        if rows is None:
            continue
        names = (WIDE(name),) if index != 5 else (WIDE(name), WIDE(name))
        cursor = 1490
        for item in names:
            start = built.index(item, cursor) + len(item) + calcsize("<B")
            spans.append((start, start + calcsize("<9d")))
            cursor = start
    adjusted = bytearray(reference)
    for start, end in spans:
        values = unpack_from("<9d", reference, start)
        expected = unpack_from("<9d", built, start)
        if not all(isclose(got, want, abs_tol=1e-4) for got, want in zip(values, expected, strict=True)):
            raise ValueError(f"Unexpected alternate view transform at relative {start}")
        adjusted[start:end] = built[start:end]
    return adjusted == built


def history_tail(source):
    contents = source.streams[CONFIG].expanded
    marker = DECL("moEnvFolder_c")
    if contents.count(marker) != 1:
        raise ValueError("Ambiguous environment folder declaration")
    start = contents.index(marker)
    return contents[:start], contents[start:]


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("native_resave", type=Path)
    parser.add_argument("output", nargs="?", default=HERE, type=Path)
    args = parser.parse_args()
    source = API["read_archive"](args.source)
    prefix, witness = history_tail(source)
    prototype = encode()
    if witness != prototype:
        mismatch = [(i, want, got) for i, (want, got) in enumerate(zip(witness, prototype)) if want != got]
        raise ValueError(f"Config tail differs at {mismatch[:15]!r}; lengths {len(witness)} / {len(prototype)}")
    _, alternate = history_tail(API["read_archive"](args.native_resave))
    if not alternate_matches(alternate):
        raise ValueError("Alternate native resave did not match the generated tail")
    variants = (
        ("01-generated-tail-view-scale", replace(Settings(), front_view_scale=1.125)),
        ("02-generated-tail-ambient-light", replace(Settings(), ambient=0.35)),
        ("03-generated-tail-annotation-scale", replace(Settings(), front_annotation_scale=0.9)),
    )
    for name, settings in variants:
        generated = encode(settings)
        if len(generated) != len(witness):
            raise ValueError("Config section length drifted")
        RESOLVED["PREVIOUS"]["save_control"](API, source, args.output / (name + ".SLDPRT"),
                                            {CONFIG: prefix + generated})
    print(f"Generated {len(prototype)} exact expanded tail bytes and qualified an alternate native save")


if __name__ == "__main__":
    main()
