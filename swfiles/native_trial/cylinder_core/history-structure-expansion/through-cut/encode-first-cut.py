"""Generate the sketch and feature records of the measured single through-all cut."""

from argparse import ArgumentParser
from dataclasses import replace
from math import cos, isclose, radians, sin, sqrt
from pathlib import Path
from runpy import run_path
from struct import pack_into, unpack_from


HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
RF = run_path(str(HERE.parent / "resolved" / "encode-resolved.py"))
DRILLED = run_path(str(WORK / "generate-parasolid-13006-drilled-cylinder.py"))
DELETION = run_path(str(WORK / "cadmpeg-native-probe" / "envelope-stream-controls.py"))
P = RF["PREVIOUS"]
API, DECL, WIDE, le = RF["API"], RF["DECL"], RF["WIDE"], RF["le"]
RESOLVED, PARTITION = RF["RESOLVED"], RF["PARTITION"]
SKETCH = replace(RF["STABLE_SKETCH"], revision=168, cached_value=0.0, filetime_high=0x01dd7f07,
                 filetime_low=0x6b2bcf7c)
CUT = replace(RF["STABLE_BOSS"], revision=169, filetime_high=0x01dd7f07, filetime_low=0x6b2c3378)


def sketch_header(sketch_stamp):
    return (le("H", 0x80bc) + RF["named_feature"]("Sketch2", 33) + RF["feature_block"](sketch_stamp)
            + bytes(10) + le("HI3HI", 0x80b3, 2, 0, 0, 0, 2))


def circle_records(center_x, center_y, radius):
    direction = radians(17)
    center = P["point_record"](kind=0, locus=(5, 1), point=(center_x, center_y), role=0, uses=1,
                              handles=le("3H", 0, 0, 1), next_array=0, next_id=1)
    rim = P["point_record"](kind=0, locus=(5, 1), point=(center_x + radius * cos(direction),
                            center_y + radius * sin(direction)), role=2, uses=2,
                            handles=le("H", 0x80c0) + P["handle"]() + bytes(4), next_array=0, next_id=0)
    curve_header = le("HIHIHH", 0, 1, 0, 1, 1, 0)
    arc = P["record_head"](0, (5, 1), 1) + le("HHIdiH4iHII", 1, 1, 1, -1.0, 1, 0, -2, -2, -2, -2, 0, 0, 0)
    return center + rim + curve_header + arc


def sketch_settings():
    body = bytearray(223)
    pack_into("<2H", body, 46, 0x8053, 0)
    pack_into("<2H4I", body, 62, 1, 1, 2, 3, 1, 2)
    pack_into("<10I", body, 82, *([1] * 10))
    pack_into("<I", body, 126, 1)
    body[138:142] = WIDE("")
    pack_into("<HfiiI", body, 142, 0xffff, -1.0, -1, 1, 0xffffffff)
    pack_into("<2I", body, 184, 4, 1)
    pack_into("<HB", body, 220, 0x8053, 1)
    return bytes(body)


def sketch_region():
    region = le("5H", 0x80d0, 0x8053, 1, 0x80c0, 0) + le("ii", -1, 0)
    chain = (le("2I2HIHI6i", 1, 1, 0x80d4, 1, 1, 1, 0, 6, -1, 0, 0, 5, 5)
             + WIDE("") + le("Hi", 0, -1) + bytes(20))
    profile = le("IBIHII2H", 3, 1, 0, 0, 0, 100000, 0, 0)
    return b"\0" + region + bytes(30) + chain + profile


def plane(reference_id):
    default = bytearray(RF["front_plane"](RF["Binding"]("", "", plane_reference_id=reference_id)))
    pack_into("<I", default, 151, 11)
    return le("H", 0x80b9) + default


def cut_head(cut_stamp):
    name = le("H", 0x8004) + WIDE("Cut-Extrude1") + le("IHBBII", 0, 0x1ca, 2, 0x40, 40, 0) + WIDE("")
    feature = RF["feature_block"](cut_stamp, inputs=(0x0106,))
    # One existing body atom, one output atom, then the cut's result body and its selection.
    bodies = bytes(6) + le("4HI3H4IH", 1, 0, 1, 58, 1, 1, 59, 0, 1, 102, 3, 1, 1)
    return DECL("moICE_c") + name + feature + bodies


def cut_support(outer_radius, depth, face_ids):
    def producer(object_id, timestamp):
        return le("2H2I", 0x80e1, 0x00e4, object_id, timestamp)

    def face(hops, *, selector=0x300, record_id=0):
        signature = RF["FACE_NAMESPACE"]
        start = le("H5I2QH", 0x80dd, 1, 0, 5, selector, record_id, signature, signature, 0)
        return start + hops + bytes(8) + le("3I", RF["VERSION"], 0, 0)

    boss = producer(32, 1795849771)
    wall = le("2H", 0x80e8, 0) + boss + le("I", 1)
    cap = le("2H", 0x80df, 0) + boss
    caps = cap + le("2IH", 1, 0, 0) + cap + le("2IH", 0, 0, 0)
    wall_of_cut = (DECL("moFromSktEnt3IntSurfIdRep_c") + le("H", 0) + producer(40, 1795849772)
                   + le("IiI", 1, -1, 0))

    context = (le("3H", 0x802b, 2, 0) + bytes(3) + le("2I", 101, 101) + bytes(28)
               + bytes([255]) * 16 + bytes(20) + le("I", RF["VERSION"]))
    body = DECL("moCompSolidBody_c") + context + face(wall + caps, selector=0)
    transitions = le("3I8xI4H", 1, 101, 32, 1, 1, 1, 0x80db, 2)
    new_faces = (face(wall_of_cut + caps, record_id=face_ids[0])
                 + face(wall + caps, record_id=face_ids[1]) + le("H", 0))

    half_depth = depth / 2
    diagonal = 2 * sqrt(2 * outer_radius * outer_radius + half_depth * half_depth)
    box = le("I4d2I", 1, 0.0, 0.0, half_depth, diagonal, 0, 0) + bytes(6)
    first_box = le("2H", 1, 0x80f0) + box + le("HHIHI4H", 275, 1, 1, 275, 1, 1, 1, 0x80db, 2)
    box_faces = face(le("5H", 0x122, 0x124, 0, 0x126, 0)) + face(le("5H", 0x129, 0x12b, 0, 0x12d, 0))
    second_box = le("3H", 0, 1, 0x80f0) + box + le("2H3I", 275, 0, 0, 0, 1)
    return body + transitions + new_faces + first_box + box_faces + second_box


def cut_end(mark_revision):
    mark = le("HI", 0x8067, mark_revision) + bytes(62)
    # End type 1 is through all. The direction flag at body +10 reverses the subtractive extrusion.
    extent = le("2HIIIHIIH", 0x80f7, 0, 1, 0, 1, 0, 1, 0, 0)
    options = le("4H", 0, 1, 0x100, 0) + bytes(56) + le("I", 1) + bytes(8)
    start = le("H6I", 0x8104, 0, 0, 0, 0x42e4bb9e, 0x005fea90, 0x2799ee40)
    return mark + extent + options + start + le("4I", 0, 0, 1, 0)


def encode(center_x, center_y, radius, *, sketch_stamp=SKETCH, cut_stamp=CUT, mark_revision=22,
           face_ids=(0x70d, 0x665), outer_radius=0.024000000000000004, depth=0.016, plane_reference_id=104):
    """Generate supported feature ranges from metre dimensions and typed identity values."""
    sketch = (sketch_header(sketch_stamp) + circle_records(center_x, center_y, radius)
              + sketch_settings() + sketch_region() + plane(plane_reference_id))
    return {
        "cut sketch with Front Plane and contour": (11181, 12334, sketch),
        "through-all cut operation and body parents": (12334, 12568, cut_head(cut_stamp)),
        "cut body selection and producer identity hops": (12568, 13433, cut_support(outer_radius, depth, face_ids)),
        "cut selection mark and directed through-all extent": (13433, 13647, cut_end(mark_revision)),
    }


def check_reference(history, parts):
    for name, (start, end, generated) in parts.items():
        native = history[start:end]
        if name.startswith("cut sketch"):
            rim = 11584 - start
            if not all(isclose(x, y, rel_tol=1e-13, abs_tol=1e-15)
                       for x, y in zip(unpack_from("<2d", native, rim), unpack_from("<2d", generated, rim))):
                raise ValueError("Unexpected stock circular rim position")
            native = native[:rim] + generated[rim:rim + 16] + native[rim + 16:]
        RF["qualify"](native, {name: (0, end - start, generated)})


def build_control(source, output, schema, radius_mm):
    history = bytearray(source.streams[RESOLVED].expanded)
    if len(history) != 13647 or history[:6] != le("IH", 110, 21):
        raise ValueError("Expected the observed version-17000 through-all cut history")
    check_reference(history, encode(.005, 0.0, .004))
    replacement = encode(.005, 0.0, radius_mm / 1000)
    for start, end, record in replacement.values():
        history[start:end] = record
    xt = DRILLED["GRAPH"]["load_xt"](schema)
    hole = DRILLED["Hole"](5.0, 0.0, radius_mm)
    _, raw = DRILLED["generate_partition"](xt, 24.0, 16.0, (hole,))
    carrier = API["parse_archive"](DRILLED["CYLINDER"]["geometry_carrier"](raw))
    names = source.streams.keys()
    compact = API["parse_archive"](bytes(DELETION["build_control"](source, names)))
    DELETION["verify_control"](source, compact, names)
    compact = API["parse_archive"](compact.data[:compact.footer + 22])
    P["save_control"](API, compact, output, {RESOLVED: bytes(history), PARTITION: carrier.streams[PARTITION].expanded})
    print(f"{sum(len(buf) for _, _, buf in replacement.values())} generated through-cut history bytes")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("witness", type=Path)
    parser.add_argument("schema", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--radius-mm", type=float, default=4.35)
    args = parser.parse_args()
    build_control(API["read_archive"](args.witness), args.output, args.schema, args.radius_mm)


if __name__ == "__main__":
    main()
