"""Generate an experimental native slotted-boss control from typed records.

The output is a new Front Plane slot with a positive blind boss. Its archive
and feature-local records can be checked independently. Archive-global sketch
object aliases still require qualification in native SOLIDWORKS.
"""

from argparse import ArgumentParser
from dataclasses import replace
from math import hypot, isfinite, sqrt
from pathlib import Path
from runpy import run_path
from struct import pack_into
import sys
from zlib import compress


HERE = Path(__file__).resolve().parent
TUTORIAL = HERE.parent
WORK = TUTORIAL.parent
STRUCTURE = WORK / "history-structure-expansion"
RELEASE = TUTORIAL / "native-extended-release"
SCHEMA = RELEASE / "entry-fw" / "swfiles" / "sw2fc" / "xt.py"
RECTANGLE = run_path(str(STRUCTURE / "rectangle" / "write-modern-rectangle.py"))
SLOT_SOLID = run_path(str(TUTORIAL / "generate-slot-prism.py"))
PROBE, BOSS, DISPLAY, ARCHIVE = (RECTANGLE[name] for name in ("PROBE", "BOSS", "DISPLAY", "MODERN"))
RF, BASE = PROBE["RF"], PROBE["RF"]["PREVIOUS"]
LEGACY, DECL, WIDE, le = PROBE["LEGACY"], PROBE["DECL"], PROBE["WIDE"], PROBE["le"]
BODY = run_path(str(STRUCTURE / "config" / "part-records.py"))
DETAIL = run_path(str(STRUCTURE / "config" / "detailing-records.py"))
VIEWS = run_path(str(STRUCTURE / "config-tail" / "encode-tail.py"))
POINT, LINE, ARC = 0x80ad, 0x80c2, 0x80c6
CHOOSE_CAP_WALLS = ((3, 1, 4, 2), (3, 2, 4, 1))
CONTOUR_SEQUENCE = (1, 4, 2, 3)


def _handle(alias, index):
    return le("H", alias) + BASE["handle"](index)


def _record_head(kind, locus, state, flags=4):
    head = BASE["record_head"](kind, locus, state)
    return head[:37] + le("H", flags) + head[39:]


def point_records(span, radius):
    """Serialize seven live roster entries after the projected origin point."""
    line_declaration = DECL("sgLineHandle") + BASE["handle"](0)
    arc_declaration = DECL("sgArcHandle") + BASE["handle"](0)
    half = span / 2
    rows = (
        (0, -half, 0, 0, 2, line_declaration + le("2H", 0, 1), 7 << 16, 0, 3),
        (1, half, 0, 0, 2, _handle(LINE, 0) + le("2H", 0, 1), 0, 0, 5),
        (1, 0, 0, 1, 0, bytes(6), 0, 0, 6),
        (1, -half, radius, 0, 2, _handle(LINE, 1) + arc_declaration + bytes(2), 11 << 16, 0, 7),
        (1, half, radius, 0, 2, _handle(LINE, 1) + _handle(ARC, 1) + bytes(2), 9 << 16, 0, 8),
        (0, -half, -radius, 0, 2, _handle(LINE, 2) + _handle(ARC, 0) + bytes(2), 8 << 16, 0, 9),
        (1, half, -radius, 0, 2, _handle(LINE, 2) + _handle(ARC, 1) + bytes(2), 3, 2, 5),
    )
    records = bytearray()
    for kind, x, y, role, uses, handles, next_array, state, next_id in rows:
        records.extend(_record_head(kind, (4, 2), 0))
        records.extend(le("H2d2H", 0x1e, x, y, role, uses) + handles + le("i36xIHI", -2, next_array, state, next_id))
    # First construction line identifier. The preceding row's last words open
    # the three-line table, just as in the measured native sketch.
    return bytes(records) + le("I", 1)


def curve_records(dimension_count=2):
    """Serialize the construction centerline, two rails and two outward caps."""
    centerline = _record_head(1, (4, 2), 0, 12)
    centerline = centerline[:27] + le("H", 2) + centerline[29:]
    centerline += le("2HId2H2I", 1, 2, 0, -1.0, 0, 0, 1, 2)

    boundary = _record_head(0, (4, 2), 1)
    rails = boundary + le("2HId2H2I", 4, 5, 1, -1.0, 0, 0, 2, 3)
    rails += boundary + le("2HId2HI2xIH2I", 6, 7, 1, -1.0, 0, 0, 0, 2, 0, 3, 1)
    caps = bytearray()
    for start, end, center, next_array, next_id in ((4, 6, 1, 4, 2), (7, 5, 2, 0, 0)):
        caps += boundary + le("2HIdiH4iHII", start, end, 1, -1.0, 1, center, *([-2] * 4), 0, next_array, next_id)
    return centerline + rails + caps + bytes(24) + le("H", dimension_count)


def dimensions(span, radius):
    roles = (("D1", span, 27, 4, 5), ("D2", radius, 28, 2, 7))
    data = bytearray()
    for index, (label, amount, identity, first, last) in enumerate(roles):
        constraint = DECL("sgPntPntDist") if index == 0 else le("H", 0x80ce)
        numeric = DECL("moLengthParameter_c") if index == 0 else le("H", 0x80d0)
        data += constraint + bytes(4) + numeric + LEGACY["parameter"](label, amount, identity)
        data += le("IHIH", 1, 2, 0, 0) + _handle(POINT, first) + _handle(POINT, last)
        data += le("3H", 1, 1, 1) + bytes(28)
    return bytes(data)


def relations():
    horizontal = (bytes(8) + le("i16xIIHI", -1, 4, 2, 0, 0xfffe) + _handle(LINE, 0) + le("I", 2))
    origin = (le("8xi16xIIHI", -1, 9, 2, 0, 0xfffe) + _handle(POINT, 0) + _handle(POINT, 3)
              + bytes(8) + le("2i", -1, -1) + bytes(24))
    return le("3H", 0, 0, 1) + horizontal + le("H", 1) + origin + bytes(12) + le("2H", 0x8057, 2)


def region():
    output = DECL("moSketchRegion_c") + le("2H", 0x8057, 4)
    output += b"".join(_handle(alias, slot) for alias, slot in ((LINE, 2), (ARC, 0), (ARC, 1), (LINE, 1)))
    output += le("18xII4x", 1, 1)
    shape = DECL("sgSlot_c") + le("2I", 6, 1) + _record_head(0, (5, 1), 0) + bytes(8)
    shape += b"".join(_handle(alias, slot) for alias, slot in ((LINE, 0), (POINT, 3), (LINE, 1), (LINE, 2), (ARC, 0), (ARC, 1)))
    chain = (DECL("moSketchChain_c") + le("H4IHI6i", 4, *CONTOUR_SEQUENCE, 1, 0, 6, -1, 0, 0, 5, 5)
             + WIDE("") + le("Hi", 0, -1) + bytes(20))
    tail = le("IBIHIIH", 3, 1, 0, 0, 0, 100000, 0) + _handle(LINE, 0) + le("H", 0x80b1)
    return output + shape + le("3I", 0, 1, 1) + chain + tail


def _display_cache(span, radius):
    """Adapt the v17000 distance displays to positions on the slot contour."""
    span_style = DISPLAY["style"](span, horizontal=True)
    name = "moDisplayDistanceDim_c"
    span_style = DECL(name) + span_style[2:]
    radius_style = DISPLAY["style"](radius, horizontal=False)
    radius_style = le("H", 0x80e1) + radius_style[len(DECL(name)):]
    result = bytearray()
    for roles in ((span_style, span, True), (radius_style, radius, False)):
        style, length, horizontal = roles
        handle = bytearray(DISPLAY["handle"](length, horizontal=horizontal))
        name = "moSkDimHandleValG2_c"
        if horizontal:
            handle = bytearray(DECL(name) + handle[2:])
        else:
            handle = bytearray(le("H", 0x80e3) + handle[len(DECL(name)):])
        u, r = span / 2, radius
        geometry = ((-u, r, 0, -u, r, 0, u, r, 0, u, r, 0) if horizontal
                    else (u, 0, 0, u, 0, 0, u, -r, 0, u, -r, 0))
        layout = len(handle) - 338
        pack_into("<12d", handle, layout + 84, *geometry)
        favorite = DISPLAY["favorite"](horizontal=False if horizontal else True)
        result += style + handle + favorite
    return bytes(result) + DISPLAY["sketch_settings"]()[:-4] + le("2H", 0x8057, 1)


def _modeled_defaults(span, radius, depth):
    total, width = span + 2 * radius, 2 * radius
    result = bytearray(RECTANGLE["modeled_defaults"](total, width, depth))
    x, y, z = total * .55, width * .55, depth * .55
    for offset, values in (
            (3533, (-x, y, 0)), (3680, (x, -x, y, -y)), (3727, (0, 0, 0)),
            (4052, (-x, 0, depth / 2 - z)), (4246, (x, -x, z, -z)), (4293, (0, 0, depth / 2)),
            (4622, (0, y, depth / 2 + z)), (4816, (z, -z, y, -y)), (4863, (0, 0, depth / 2))):
        pack_into(f"<{len(values)}d", result, offset, *values)
    return bytes(result)


def _boss_chooser(binding):
    first_cap = (DECL("moFaceRef_c") + BOSS["topology_header"]() + DECL("moEndFaceSurfIdRep_c") + le("H", 0)
                 + BOSS["producer"](binding, first=True) + le("2I", 0, 0))
    second_cap = (le("H", 0x80fb) + BOSS["topology_header"]() + le("2H", 0x80fd, 0)
                  + BOSS["producer"](binding) + le("2I", 1, 0))
    first, second = CHOOSE_CAP_WALLS
    first_walls = BOSS["wall"](binding, first[0], first=True) + b"".join(BOSS["wall"](binding, slot) for slot in first[1:])
    second_walls = b"".join(BOSS["wall"](binding, slot) for slot in second)
    tail = le("H", 0) + BOSS["face_tail"]()
    return DECL("moPerBodyChooserData_c") + le("H", 2) + first_cap + first_walls + tail + second_cap + second_walls + tail + le("2H", 0, 1)


def _boss(binding, span, radius, depth):
    width, height = span + 2 * radius, 2 * radius
    boxes = BOSS["chooser_boxes"](width, height, depth)
    old = le("4d", width / 2, height / 2, depth / 2, sqrt(width**2 + height**2 + depth**2))
    new = le("4d", 0, 0, depth / 2, sqrt(width**2 + height**2 + depth**2))
    if boxes.count(old) != 2:
        raise ValueError("Unexpected position for the two generated boss boxes")
    return (RF["boss_head"](binding, BOSS["BODY_STAMP"]) + _boss_chooser(binding) + boxes.replace(old, new)
            + BOSS["END"] + BOSS["boss_dimension"](span / 2, radius, depth) + RF["from_sketch_plane"]())


def feature_history(binding, span, radius, depth):
    profile_head = bytearray(PROBE["profile_head"]())
    pack_into("<H", profile_head, len(profile_head) - 14, 8)
    projection = PROBE["projection"](RECTANGLE["ORIGIN_PROJECTION_ID"])
    projection = projection[:-4] + le("I", 4)
    return (_modeled_defaults(span, radius, depth) + profile_head + projection + point_records(span, radius)
            + curve_records() + dimensions(span, radius) + relations() + _display_cache(span, radius) + region()
            + RF["front_plane"](binding) + _boss(binding, span, radius, depth))


def _config(title, binding):
    recipe = STRUCTURE / "config" / "default-drafting-records.json"
    ending = DETAIL["encode_defaults"](recipe) + VIEWS["encode"]()
    identity = BODY["PartIdentity"](title, body_id=binding.body_id, producer_id=binding.boss_id)
    return BODY["prefix"](identity, len(ending)) + ending


def _header(title, span, radius, depth, binding):
    md = ARCHIVE["MODEL_HEADER"]
    model = md["cylinder_header"](title, "FreeWorks", radius, depth)
    logs = tuple(replace(item, object_id=binding.boss_id) if item.name == "Boss-Extrude1" else item for item in model.log)
    data = bytearray(md["encode"](replace(model, log=logs, next_object_id=binding.boss_id + 1)))
    x, y, z = (span / 2 + radius) / 1000, radius / 1000, depth / 1000
    pack_into("<10d", data, len(data) - 160, 0, 0, z / 2, x, y, z, -x, -y, 0, hypot(x, y, z / 2))
    return bytes(data)


def assemble(title, span, radius, depth, schema):
    if not all(isfinite(amount) and amount > 1e-5 for amount in (span, radius, depth)):
        raise ValueError("Expected finite positive slot dimensions above model resolution")
    model = f"{title}.SLDPRT"
    xt = SLOT_SOLID["GRAPH"]["load_xt"](schema)
    _graph, shape = SLOT_SOLID["generate"](xt, span, radius * 2, depth)
    payload = compress(shape, 9)
    partition = (le("I", len(payload) + 32) + SLOT_SOLID["GRAPH"]["ZLB_GUID"]
                 + le("II", len(shape), len(payload)) + payload + bytes(8))
    binding = replace(PROBE["BINDING"], owner_path=model, owner_title=title, sketch_object=183)
    mm = tuple(amount / 1000 for amount in (span, radius, depth))
    manager, xml, definition = (ARCHIVE[key] for key in ("MANAGER", "XML_CARRIER", "DEFINITION"))
    config = manager["Configuration"](title, body_id=binding.body_id, producer_id=binding.boss_id)
    return {
        "Contents/CMgr": manager["encode"](config),
        "Contents/CnfgObjs": le("I", 0) + WIDE("") * 2,
        "Contents/Config-0": _config(title, binding),
        "Contents/Config-0-ModelHeader": _header(model, span, radius, depth, binding),
        "Contents/Config-0-Partition": partition,
        "Contents/Config-0-ResolvedFeatures": feature_history(binding, *mm),
        "Contents/Definition": definition["encode"](template=False, minimal_styles=True),
        "Contents/eModelLic": le("I", 4),
        "_MO_VERSION_17000/Biography": ARCHIVE["BIOGRAPHY"]["encode"](record=False),
        "_MO_VERSION_17000/History": ARCHIVE["VERSION_HISTORY"]["encode"](),
        xml["MODEL_STREAM"]: xml["generate_index"](model),
        xml["KEYWORDS_STREAM"]: ARCHIVE["keywords"](model, radius, span, depth, binding.sketch_id, binding.boss_id),
    }


def write(output, schema, span, radius, depth):
    output = Path(output)
    records = assemble(output.stem, span, radius, depth, schema)
    ARCHIVE["emit"](output, records)


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--schema", type=Path, default=SCHEMA)
    parser.add_argument("--span-mm", type=float, default=24)
    parser.add_argument("--radius-mm", type=float, default=5)
    parser.add_argument("--depth-mm", type=float, default=12)
    args = parser.parse_args()
    args.output = args.output.resolve()
    sys.addaudithook(SLOT_SOLID["CYLINDER"]["block_cad_sources"])
    write(args.output, args.schema, args.span_mm, args.radius_mm, args.depth_mm)


if __name__ == "__main__":
    main()
