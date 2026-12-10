"""Generate the default feature-tree prefix before Sketch1 in native history."""

from argparse import ArgumentParser
from dataclasses import dataclass, replace
from pathlib import Path
from runpy import run_path


HERE = Path(__file__).resolve().parent
CONFIG = run_path(str(HERE.parent / "config-tail" / "encode-tail.py"))
RF = CONFIG["RESOLVED"]
API = RF["API"]
DECL, WIDE, le = RF["DECL"], RF["WIDE"], RF["le"]
named, feature_block = CONFIG["named"], CONFIG["feature_block"]
POINT_HANDLE = RF["PREVIOUS"]["handle"]
RESOLVED = RF["RESOLVED"]
TEMPLATE_HIGH = 31293197


@dataclass(frozen=True)
class Defaults:
    map_index: int = 110
    visible_objects: int = 21
    sketch_id: int = 26
    boss_id: int = 33
    environment_object: int = 70
    comments_revision: int = 121
    display_margin: float = 0.011


def plain_folder(tag, name, identifier, *fields, **stamp):
    return (DECL(tag) + named(name, identifier) + feature_block(*fields, **stamp) + bytes(4))


def early_folder(tag, name, identifier, revision, *, filetime=80820577, final_word=1):
    return plain_folder(tag, name, identifier, revision, TEMPLATE_HIGH, filetime,
                        created=True, suffix=final_word)


def history_item(feature_id, first):
    item = DECL("moHistoryFeatItemData_c") if first else le("H", 0x8077)
    feature = DECL("moCompFeature_c") if first else le("H", 0x8079)
    return (item + le("H4I", 0, 1, 0x40000000, 0xffffffff, 0) + WIDE("") + feature
            + RF["component"](0) + le("2I", feature_id, RF["FEATURE_TIME"]))


def annotation_folders():
    def notes_tag(first):
        tag = DECL("moNotesAreaFtrFolder_c") if first else le("H", 0x808b)
        title, object_id = ("Notes", 17) if first else ("Notes1___EndTag___", 18)
        return tag + named(title, object_id) + feature_block(101, TEMPLATE_HIGH, 48392710, suffix=1) + bytes(4)

    selection = le("H", 0x008c) + bytes(8) + le("6IH", 1, 1, 1, 0, 1, 1, 0x008e)
    cabinet = (DECL("moDetailCabinet_c") + named("Annotations", 1) + le("IHH", 0, 0, 2)
               + notes_tag(True) + notes_tag(False) + selection
               + feature_block(126, TEMPLATE_HIGH, 80820577, created=True, inline=True))
    return cabinet + le("H2d", 0, 1.0, 1.0) + bytes(10)


def folders(options=Defaults()):
    header = le("IH", options.map_index, options.visible_objects - 2)
    comments = early_folder("moCommentsFolder_c", "Comments", 8, options.comments_revision,
                            filetime=80810593, final_word=0)
    favorites = early_folder("moFavoriteFolder_c", "Favorites", 23, 122, filetime=80810593) + le("II", 0, 1)
    history = (early_folder("moHistoryFolder_c", "History", 24, 123) + le("H", 2)
               + history_item(options.sketch_id, True) + history_item(options.boss_id, False))
    selections = early_folder("moSelectionSetFolder_c", "Selection Sets", 25, 124) + le("HI", 0, 1)
    sensors = plain_folder("moSensorFolder_c", "Sensors", 22, 101, TEMPLATE_HIGH, 48392710, suffix=1)
    binder = early_folder("moDocsFolder_c", "Design Binder", 7, 125)
    surfaces = early_folder("moSurfaceBodyFolder_c", "Surface Bodies", 10, 127) + bytes(12)
    solids = (early_folder("moSolidBodyFolder_c", "Solid Bodies", 9, 128) + bytes(12)
              + le("H", options.environment_object))
    markups = plain_folder("moInkMarkupFolder_c", "Markups", 21, 101, TEMPLATE_HIGH, 48392710, suffix=1)
    equations = plain_folder("moEqnFolder_c", "Equations", 16, 101, 31285340, 3692981927, suffix=1)
    material = early_folder("moMaterialFolder_c", "Material <not specified>", 11, 130) + WIDE("") + bytes(4)
    return (header + comments + favorites + history + selections + sensors + binder + annotation_folders()
            + surfaces + solids + markups + equations + material)


def planes(options=Defaults()):
    extent, half_depth = options.display_margin, 0.0075
    short_box = 0.00825
    front_lower = -0.011
    plane_data = (
        ("Front Plane", 2, (0, 0, 1), None, (front_lower, 0.011, 0), extent, extent, 0.0),
        ("Top Plane", 3, (0, 1, 0), CONFIG["VIEWS"][5][1], (front_lower, 0, -0.0007500000000000007),
         extent, short_box, half_depth),
        ("Right Plane", 4, (1, 0, 0), (-0.0, 0, 1, -0.0, 1, 0, -1, 0, 0),
         (0, 0.011, 0.01575), short_box, extent, half_depth),
    )
    out = bytearray()
    for i, (name, object_id, normal, pose, bounds, old_width, old_height, center) in enumerate(plane_data):
        tag = DECL("moRefPlane_c") if i == 0 else le("H", 0x809f)
        out.extend(tag + named(name, object_id, geometric=True) + feature_block(101, TEMPLATE_HIGH, 80820577))
        out.extend(bytes(34) + le("I", 1) + bytes(16) + le("I", 1) + bytes(54) + le("3dI", *bounds, 5) + bytes(10))
        data = DECL("moDefaultRefPlnData_c") if i == 0 else le("H", 0x80a2)
        rotation = le("B", 0) if pose is None else le("B9d", 1, *pose)
        out.extend(data + le("6d", 0.0, 0.0, 0.0, *normal) + rotation)
        out.extend(le("4dB4d", 0.0, 0.0, 0.0, 1.0, 0, old_width, -old_width, old_height, -old_height))
        out.extend(bytes(6) + le("2iB3dI", -4, -4, 0, 0.0, 0.0, center, 1) + bytes(12))
    return bytes(out)


def origin():
    feature = (DECL("moOriginProfileFeature_c") + named("Origin", 5, geometric=True)
               + feature_block(131, TEMPLATE_HIGH, 80830588, created=True) + bytes(10))
    sketch = DECL("sgSketch") + le("I3HI", 1, 0, 1, 0, 1)
    standard_head = RF["PREVIOUS"]["record_head"](1, (4, 2), 0)
    point = (standard_head[:41] + le("I", 1) + standard_head[45:] + le("H2d2H", 0x1f, 0.0, 0.0, 1, 0)
             + bytes(6) + le("i", -2) + bytes(46))
    fixed = (bytes(10) + le("H", 1) + bytes(8) + le("i", -1) + bytes(16) + le("IIHI", 17, 2, 0, 0xfffe)
             + DECL("sgPointHandle") + POINT_HANDLE() + bytes(14) + le("2H", 0x8052, 0))
    settings = (bytes(12) + le("2H4I", 2, 1, 2, 2, 1, 1) + le("10I", *([1] * 10))
                + le("II", 0, 1) + bytes(8))
    settings += WIDE("") + le("HfiiIi", 0xffff, -1.0, -1, 1, 0xffffffff, 0)[:-4]
    settings += bytes(24) + le("I", 1) + bytes(32)
    profile = le("2H", 0x8052, 0) + bytes(38) + le("IBIHII2H", 3, 1, 0, 0, 0, 100000, 0, 0)
    plane = DECL("moCompRefPlane_c") + RF["front_plane"](RF["Binding"]("", "", plane_reference_id=103))
    plane = plane[:-24] + le("iIIIHH", -7, 0, 103, 0, 0, 0) + bytes(4)
    return feature + sketch + point + bytes(36) + fixed + settings + profile + plane


def encode(options=Defaults()):
    return folders(options) + planes(options) + origin()


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("core", type=Path)
    parser.add_argument("output", nargs="?", default=HERE, type=Path)
    args = parser.parse_args()
    source = API["read_archive"](args.core)
    history = source.streams[RESOLVED].expanded
    pristine = encode()
    if pristine != history[:5835]:
        mismatch = [(i, have, want) for i, (have, want) in enumerate(zip(pristine, history)) if have != want]
        raise ValueError(f"Native prefix differs; lengths {len(pristine)} / 5835; first differences {mismatch[:10]}")
    edited = encode(replace(Defaults(), comments_revision=142))
    RF["PREVIOUS"]["save_control"](API, source, args.output / "01-generated-resolved-default-history.SLDPRT",
                                  {RESOLVED: edited + history[5835:]})
    print(f"Generated {len(pristine)} prefix bytes and preserved the default MFC class order.")


if __name__ == "__main__":
    main()
