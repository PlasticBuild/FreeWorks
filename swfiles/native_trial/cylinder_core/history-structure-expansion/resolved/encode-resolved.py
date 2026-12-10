"""Serialize native sketch support, feature heads and boss references for a centered cylinder."""

from argparse import ArgumentParser
from dataclasses import dataclass, replace
from math import hypot, isclose, sqrt
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
PREVIOUS = run_path(str(WORK / "source-less-native-structure" / "resolved-branch" / "resolved-records.py"))
API = run_path(str(WORK / "standalone-feature-writer.py"))
RESOLVED = PREVIOUS["RESOLVED"]
PARTITION = PREVIOUS["PARTITION"]
KEYWORDS = PREVIOUS["KEYWORDS"]
DECL = PREVIOUS["declaration"]
WIDE = PREVIOUS["wide"]
SKETCH_MARKS = (8092, 8326, 8350, 11555, 11579)
EXTRUSION_MARKS = (11595, 12083, 12107)
VERSION = 17000
TEMPLATE_TIME = 1792477983
DOCUMENT_TIME = 1795852175
FEATURE_TIME = 1795852177
FACE_NAMESPACE = 0x54b249ad2594c37d


def le(layout, *values):
    return pack("<" + layout, *values)


@dataclass(frozen=True)
class Binding:
    owner_path: str
    owner_title: str
    configuration: str = "Default"
    sketch_id: int = 26
    boss_id: int = 33
    sketch_object: int = 183
    atom_object: int = 58
    body_id: int = 101
    origin_id: int = 5
    front_plane_id: int = 2
    plane_reference_id: int = 104
    origin_projection_id: int = 131


@dataclass(frozen=True)
class FeatureStamp:
    revision: int
    filetime_low: int
    cached_value: float = 0.0
    filetime_high: int = 31293197
    mark_revision: int = 9


STABLE_SKETCH = FeatureStamp(132, 80840597, 0.015)
STABLE_BOSS = FeatureStamp(133, 80860593)
ALTERNATE_SKETCH = FeatureStamp(174, 85420287)
ALTERNATE_BOSS = FeatureStamp(175, 85430292, mark_revision=15)


def named_feature(name, object_id, family=0):
    return (le("H", 0x8004) + WIDE(name) + le("IHBBII", 0, family, 0, 0x40, object_id, 0)
            + WIDE(""))


def feature_block(stamp, inputs=()):
    date = 2024282
    head = (le("IHH", 0, 0, len(inputs)) + le(f"{len(inputs)}H", *inputs) + bytes(12)
            + le("IIBIIIdIH", stamp.revision, 0, 0, VERSION, date, VERSION, stamp.cached_value, date, 0)
            + WIDE(""))
    tail = (le("6B", 0, 255, 255, 0, 0, 3) + bytes([255]) * 8
            + le("f6II2IH3I", -1.0, 0, 0, 0, 327680, 0, 0, 0xffffffff,
                 stamp.filetime_high, stamp.filetime_low, 2, 350108, 1, 0))
    return head + tail


def user_sketch_head(binding, stamp):
    return (DECL("moProfileFeature_c") + named_feature("Sketch1", binding.sketch_id) + feature_block(stamp)
            + bytes(10) + le("HI3HI", 0x80ad, 3, 0, 0, 0, 2))


def component(word):
    return (le("H", 0x802b) + le("HH", 2, 0) + bytes(11) + le("I", word) + bytes(24)
            + bytes([255]) * 16 + bytes(20) + le("I", VERSION))


def point_handle(slot):
    return le("H", 0x80af) + PREVIOUS["handle"](slot)


def projected_origin(binding):
    projection = (DECL("sgExtEnt_c") + DECL("moSketchExtRef_w") + DECL("moCompSketchEntHandle_c")
                  + component(10001) + le("II", binding.origin_id, TEMPLATE_TIME) + point_handle(0)
                  + le("IHHII", 1, 0, 0, 0, binding.origin_projection_id) + bytes(12)
                  + le("3iII", -12345, -12345, -12345, 0, VERSION) + bytes(12) + le("iH", -1, 0)
                  + DECL("moPointBackedUpData_c") + le("3d", 0.0, 0.0, 0.0) + bytes(6) + WIDE("Point1@Origin"))
    point = PREVIOUS["point_record"](kind=1, locus=(4, 2), point=(0.0, 0.0), role=6, uses=0,
                                     handles=bytes(6), next_array=0, next_id=0)
    arc_list = le("HIHIHH", 0, 1, 0, 1, 1, 0)
    return point[:35] + projection + point[37:] + arc_list


def center_coincidence():
    groups = le("5H", 0, 0, 0, 0, 1)
    relation = (bytes(8) + le("i", -1) + bytes(16) + le("IIHI", 9, 2, 0, 0xfffe)
                + point_handle(2) + point_handle(0) + bytes(8) + le("2i", -1, -1) + bytes(24))
    return groups + relation + bytes(12) + le("HH", 0x8052, 1)


def front_plane(binding):
    return (component(0) + le("II3HB4d", binding.front_plane_id, TEMPLATE_TIME, 0, 3, 0, 0,
                             0.0, 0.0, 0.0, 1.0)
            + bytes(3) + le("IiIIIHH", 4, -1, 0, binding.plane_reference_id, 1, 0, 0) + bytes(4))


def boss_head(binding, stamp):
    body = (bytes(6) + le("4H", 1, 0, 1, binding.atom_object)
            + le("IH5I2H", 0, 0, 1, binding.body_id, 3, 0, 1, 1, 1))
    return (DECL("moExtrusion_c") + named_feature("Boss-Extrude1", binding.boss_id, family=0x140)
            + feature_block(stamp, (binding.sketch_object,)) + body)


def face_head():
    return le("5I2QH", 1, 0, 3, 0x300, 0, FACE_NAMESPACE, FACE_NAMESPACE, 0)


def face_tail():
    return bytes(8) + le("3I", VERSION, 0, 0)


def end_or_wall(binding, face, *, new_class=False):
    if face == "wall":
        tag = DECL("moFromSktEntSurfIdRep_c") if new_class else le("H", 0x80f0)
        subidentity = le("I", 1)
    else:
        tag = le("H", 0x80e7)
        subidentity = le("2I", face, 0)
    return tag + le("3H2I", 0, 0x80e9, 0x00ec, binding.boss_id, FEATURE_TIME) + subidentity


def owner(binding):
    return (DECL("moExtObject_c") + DECL("moCStringHandle_c") + WIDE(binding.owner_path)
            + le("H", 0x80ed) + WIDE(binding.owner_title) + le("HBI", 2, 0, DOCUMENT_TIME)
            + WIDE("") * 3 + bytes(18) + WIDE(binding.configuration) + bytes(16))


def boss_chooser(binding):
    # The first cap introduces the producer, document and face-hop classes used by the second cap.
    cap_start = (DECL("moEndFaceSurfIdRep_c") + le("H", 0) + DECL("moFR_c") + owner(binding)
                 + le("4I", binding.boss_id, FEATURE_TIME, 0, 0))
    first = DECL("moFaceRef_c") + face_head() + cap_start + end_or_wall(binding, "wall", new_class=True)
    second = le("H", 0x80e5) + face_head() + end_or_wall(binding, 1) + end_or_wall(binding, "wall")
    return (DECL("moPerBodyChooserData_c") + le("H", 2) + first + le("H", 0) + face_tail()
            + second + le("H", 0) + face_tail() + le("2H", 0, 1))


def box_selection(cap_object, wall_object):
    return le("H", 0x80e5) + face_head() + le("3H", cap_object, wall_object, 0) + face_tail()


def boss_boxes(radius_mm, depth_mm, mark_revision):
    radius, half_depth = radius_mm / 1000, depth_mm / 2000
    diameter = 2 * sqrt(2 * radius * radius + half_depth * half_depth)
    coordinates = le("I4d2I", 1, 0.0, 0.0, half_depth, diameter, 0, 0)
    first = (DECL("moBBoxCenterData_c") + coordinates
             + le("2I3HIHI3H", 1, 0, 0, 225, 1, 1, 225, 1, 1, 1, 0x80e3))
    faces = le("H", 2) + box_selection(0x00e8, 0x00f1) + box_selection(0x00f4, 0x00f6)
    second = le("3H", 0, 1, 0x80f8) + coordinates + le("2I3H3I", 1, 0, 0, 225, 0, 0, 0, 1)
    mark_record = le("HI", 0x8067, mark_revision) + bytes(62)
    return first + faces + second + mark_record


def from_sketch_plane():
    return (DECL("moFromEndSpec_c") + le("5I", 0, 0xb660cff2, 0, 0x42f4d989, 0x060a9ee0)
            + le("Idi2H", 0, 0.0, -1, 0, 0))


def build_additions(binding, sketch=STABLE_SKETCH, boss=STABLE_BOSS, box=(10.0, 15.0)):
    """Generate semantic reference and feature records with no original serialized data."""
    return {
        "sketch named head and input block": (5835, 6052, user_sketch_head(binding, sketch)),
        "projected origin point": (6361, 6842, projected_origin(binding)),
        "coincident origin relation and display-list head": (7174, 7306, center_coincidence()),
        "front plane reference and sketch support": (9258, 9421, front_plane(binding)),
        "boss named head, sketch input and atom reference": (9421, 9665, boss_head(binding, boss)),
        "per-body chooser and producer identity hops": (9665, 10320, boss_chooser(binding)),
        "nested box selections and mark record": (10320, 10696, boss_boxes(*box, boss.mark_revision)),
        "boss start on sketch plane": (12633, 12694, from_sketch_plane()),
    }


def qualify(body, records):
    for name, (start, end, expected) in records.items():
        actual = body[start:end]
        if actual == expected:
            continue
        first = next((i for i, (left, right) in enumerate(zip(expected, actual)) if left != right), None)
        raise ValueError(f"{name}: native {len(actual)}, generated {len(expected)}; first mismatch {first} "
                         f"(native {actual[first:first+16].hex()}, generated {expected[first:first+16].hex()})"
                         if first is not None else f"{name}: generated record length does not match native")


def write_history(body, original_binding, binding, radius, depth, *, update_boxes):
    old_radius = unpack_from("<d", body, 7056)[0] * 1000
    old_depth = unpack_from("<d", body, 11524)[0] * 1000
    if not isclose(hypot(*unpack_from("<2d", body, 6260)) * 1000, old_radius, rel_tol=1e-13):
        raise ValueError("Original radius parameter and geometric sketch radius disagree")
    original_pieces = PREVIOUS["build_pieces"](old_radius, old_depth)
    PREVIOUS["verify_reference"](body, old_radius, old_depth)
    additions = build_additions(original_binding)
    qualify(body, additions)

    result = bytearray(body)
    for offsets, old, new in ((SKETCH_MARKS, old_radius, radius), ((11752,), -old_radius, -radius),
                              (EXTRUSION_MARKS, old_depth, depth)):
        for offset in offsets:
            if not isclose(unpack_from("<d", body, offset)[0] * 1000, old, rel_tol=1e-13):
                raise ValueError(f"Unexpected dimension cache at {offset}")
            pack_into("<d", result, offset, new / 1000)
    replacements = PREVIOUS["build_pieces"](radius, depth)
    replacements.update(build_additions(binding, box=(radius, depth) if update_boxes else (10.0, 15.0)))
    for start, end, data in sorted(replacements.values(), reverse=True):
        result[start:end] = data
    generated_size = sum(len(piece[2]) for piece in original_pieces.values())
    generated_size += sum(len(piece[2]) for piece in additions.values())
    return bytes(result), generated_size


def updated_keywords(payload, old_radius, old_depth, radius, depth):
    for prefix, old, new in (("R", old_radius, radius), ("", old_depth, depth)):
        source = f">{prefix}{old / 25.4:.2f}</".encode("ascii")
        destination = f">{prefix}{new / 25.4:.2f}</".encode("ascii")
        if payload.count(source) != 1:
            raise ValueError(f"Expected one searchable original dimension {source!r}")
        payload = payload.replace(source, destination)
    return payload


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("core", type=Path)
    parser.add_argument("native_reference", type=Path)
    parser.add_argument("model_path", help="Original path of the witness as stored in its producer reference")
    parser.add_argument("xt", type=Path)
    parser.add_argument("output", type=Path, nargs="?", default=HERE)
    args = parser.parse_args()
    core = API["read_archive"](args.core)
    native = API["read_archive"](args.native_reference)
    binding = Binding(args.model_path, PureWindowsPath(args.model_path).stem)
    alternate = replace(binding, plane_reference_id=107, origin_projection_id=173)
    qualify(native.streams[RESOLVED].expanded, build_additions(alternate, ALTERNATE_SKETCH, ALTERNATE_BOSS))
    if len(core.streams) != 12:
        raise ValueError("Expected the verified twelve-stream cylinder core")

    radius, depth = 8.2, 24.75
    generation = run_path(str(WORK / "generate-parasolid-13006-cylinder.py"))
    xt = generation["GRAPH"]["load_xt"](args.xt)
    body_graph = generation["generate"](xt, radius, depth)
    partition = API["parse_archive"](generation["geometry_carrier"](body_graph)).streams[PARTITION].expanded
    search = updated_keywords(core.streams[KEYWORDS].expanded, 6.95, 20.4, radius, depth)
    history = core.streams[RESOLVED].expanded
    variants = (
        ("01-generated-sketch-and-boss-records", binding, False),
        ("02-generated-records-and-current-selection-boxes", binding, True),
        ("03-generated-records-with-relative-producer", replace(binding, owner_path=args.core.name,
                                                                owner_title=args.core.stem), False),
    )
    for name, owner_binding, update_boxes in variants:
        generated, count = write_history(history, binding, owner_binding, radius, depth, update_boxes=update_boxes)
        PREVIOUS["save_control"](API, core, args.output / (name + ".SLDPRT"), {
            RESOLVED: generated, PARTITION: partition, KEYWORDS: search,
        })
        print(f"Encoded {count} original history bytes from typed records for {name}")


if __name__ == "__main__":
    main()
