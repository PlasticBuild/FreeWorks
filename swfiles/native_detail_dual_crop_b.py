# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write the measured B-only paper crop change from 12 to 11 mm."""

from dataclasses import dataclass, fields
from hashlib import sha256
from math import dist, hypot, nextafter
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into, unpack_from


from . import native_detail_dual_crop_b_cache as CACHE
from . import native_detail_set as TWO


CODEC = Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"
require = TWO.require
DEFINITION = TWO.DEFINITION
DISPLAY = TWO.DISPLAY
HEADER = TWO.HEADER
GEOMETRY = TWO.GEOMETRY
Detail = TWO.Detail

FRONT = 9805
RELATION_MANAGER = 35202
FRONT_CENTER = (.12275, .081625)
OLD_LOCAL_X = -.008999999999999998
NEW_LOCAL_X = -.009
FRONT_PROFILE = 14343
B_PRODUCER = 34608
PREFIX_SHAPES = {
    DEFINITION: (RELATION_MANAGER, "d0d01ce917becbeb4e7a25e2d382b91a66d0b7d4b287fc675e07808ee95083d0"),
    DISPLAY: (9518, "ccd9ec3a062dc063294d4bb5876518c25855894037bed1e7200d5b97ce5aaa1c"),
    HEADER: (3021, "7594ed015587fc0fa792dfbaa527790ef5727eb791ad1dd427ad981752064f1e"),
}
SAVE_STATES = {
    DEFINITION: ((2820, 0x23, 0x26), (7401, 0x81, 0x82), (10865, 0xA2, 0xAF), (15093, 0x70, 0x71),
                 (18562, 0, 1), (23431, 0x69, 0x75), (31442, 0x35, 0x43), (32800, 0x6A, 0x6B)),
    DISPLAY: (),
    HEADER: ((2767, 0x23, 0x26),),
}
DEFINITION_SUFFIXES = {
    "e7319070fead05b6d72095f8c2b61c35a82767b4d935cc20ad5e8d7a9859433a",
    "8892ab0a251d8b8b4823206436d00d236d39a3a16ad6c5a26d877367d7d4e6ca",
}
GEOMETRY_HASHES = {
    CACHE.STOCK_SHA,
    "327c5b9b95ba93ef60ad76b0d06a33330b35958a1913ac887b83f19586b5822c",
    "30cbb80dbba14c353d54afea26a9980723c4d941f4b829de24607690c9548e54",
}


def shifted_frames():
    """Rebase the proven dual frames by the 24-byte Definition header change."""
    frame_type = TWO.Frame
    keys = fields(frame_type)
    return tuple(frame_type(*(getattr(frame, field.name) - (0 if field.name.startswith("display_") else 24)
                              for field in keys)) for frame in TWO.DUAL)


A, B = shifted_frames()


@dataclass(frozen=True)
class Projection:
    center: tuple[float, float]
    outline: tuple[float, float, float, float]
    caption_yz: tuple[float, float]
    detail_lines_y: tuple[float, float]


STOCK = Projection(
    (.13096841305186915, .08165662917057107),
    (.06196844732006954, .04865667399624417, .12796840982278754, .11465646886089871),
    (.09498379118382846, -7.09535246441753e-16), (.04479597946578691, .04027028493532965),
)
EDITED = Projection(
    (.13096836648574042, .08165662265131304),
    (.0643685035928147, .051056673272047735, .1255683535500424, .11225646958509514),
    (.09398710546954273, -7.025754272975127e-16), (.047195978741590476, .04267028421113322),
)


@dataclass(frozen=True)
class DualCrop:
    a: Detail
    b: Detail
    producer: bytes
    cache_sha256: str


def matches_layout(streams):
    return (len(streams[DEFINITION]) in (58631, 58837) and
            len(streams[DISPLAY]) == 9518 and len(streams[HEADER]) == 3021)


def inherited_outlines(definition):
    """Use Detail A's unchanged bounds for the right, bottom and top sheet limits."""
    _, bottom, right, top = unpack_from("<4d", definition, A.child_xy + 2168)
    return bottom, right, top


def operands(radius_mm, a_limits):
    """Author the typed B profile, display, projection, and sheet aggregate operands."""
    require(radius_mm in (11, 12), "Expected a measured 12 or 11 mm paper crop")
    if radius_mm == 11:
        projection = EDITED
        local_x = NEW_LOCAL_X
        local_rim = (local_x + radius_mm / 2000, 0.0)
        profile = local_rim
        normal_length = nextafter(1.0, 0.0)
    else:
        projection = STOCK
        local_x = OLD_LOCAL_X
        local_rim = (local_x, .006000000000000001)
        profile = (-.0032621714642217872, .001754230228336424)
        normal_length = 1.0
    paper_x = FRONT_CENTER[0] + 2 * local_x
    paper_y = FRONT_CENTER[1]
    if radius_mm == 11:
        paper_rim = (paper_x + radius_mm / 1000, paper_y)
    else:
        paper_rim = (paper_x, paper_y + radius_mm / 1000)
    parent_caption_y = .09728825714285716 + (radius_mm - 12) / 1000
    x, y = projection.center
    left, bottom, right, top = projection.outline
    # The measured right model bound rounds one ULP inward from the drawing-box inset.
    model_box = (left + .0042, bottom + .0042, nextafter(right - .0042, 0.0), top - .0042)
    detail_label_y = bottom + .000665
    sheet_bottom, sheet_right, sheet_top = a_limits
    aggregate = ((left + sheet_right) / 2, left, hypot(sheet_right - left, sheet_top - sheet_bottom) / 2)

    definition = {
        2914: aggregate[0], 2962: aggregate[1], 2986: aggregate[2],
        FRONT_PROFILE: profile[0], FRONT_PROFILE + 8: profile[1],
        17638: paper_x, 17646: parent_caption_y, B.center: local_x,
        B.center + 24: local_rim[0], B.center + 32: local_rim[1], B.center + 68: normal_length,
    }
    definition.update((at, detail_label_y) for at in (27327, 27554, 29961, 29993))
    for at in (B.child_xy, B.child_xy + 2067, B.child_xy + 2232):
        definition.update({at: x, at + 8: y})
    for at in (B.child_xy + 49, B.child_xy + 777):
        definition.update({at: -x / 4, at + 8: -y / 4})
    definition.update(zip(range(34144, 34208, 8), (*projection.outline, *model_box), strict=True))
    definition.update(zip(range(34817, 34849, 8), (x - .04, y - .04, x + .04, y + .04), strict=True))

    display = {
        B.display_crop: paper_rim[0], B.display_crop + 8: paper_rim[1],
        B.display_crop + 24: paper_rim[0], B.display_crop + 32: paper_rim[1], B.display_crop + 48: paper_x,
        4859: projection.caption_yz[0], 4867: projection.caption_yz[1],
        8447: projection.detail_lines_y[0], 8741: projection.detail_lines_y[1],
        8982: x, 8990: y, B.display_model: x, B.display_model + 8: y,
    }
    display.update(zip(range(9019, 9083, 8), (*projection.outline, *model_box), strict=True))
    header = {at - 53: definition[at] for at in (2914, 2962, 2986)}
    return {DEFINITION: definition, DISPLAY: display, HEADER: header}


def qualify_words(streams, expected):
    """Guard the complete measured owner prefixes and all typed operand bytes."""
    for name, offsets in expected.items():
        end, pinned = PREFIX_SHAPES[name]
        raw = streams[name]
        frame = bytearray(raw[:end])
        for at, value in offsets.items():
            require(frame[at:at + 8] == pack("<d", value), f"Unexpected native B crop operand in {name} at {at}")
            frame[at:at + 8] = bytes(8)
        for at, before, after in SAVE_STATES[name]:
            require(frame[at] in (before, after), f"Unexpected native save-state byte in {name} at {at}")
            frame[at] = 0
        require(sha256(frame).hexdigest() == pinned, f"Unqualified native B crop owner frames in {name}")


def inspect(streams):
    """Verify the two active child links and the supported B profile and placement."""
    required = {*PREFIX_SHAPES, GEOMETRY, TWO.KEYWORDS, TWO.PROPERTIES}
    require(required <= streams.keys(), "Incomplete native dual crop drawing")
    definition, display = streams[DEFINITION], streams[DISPLAY]
    require(matches_layout(streams), "Unqualified dual crop member lengths")
    TWO.declaration(definition, FRONT, "moAbsoluteView")
    TWO.declaration(definition, RELATION_MANAGER, "moRelMgr_c")
    TWO.span(definition, 13660, TWO.counted("Sketch2"), "Front Sketch2 profile")
    require(sha256(definition[RELATION_MANAGER:]).hexdigest() in DEFINITION_SUFFIXES,
            "Unqualified native dual crop definition suffix")
    cache_hash = sha256(streams[GEOMETRY]).hexdigest()
    require(cache_hash in GEOMETRY_HASHES, "Unqualified native dual crop view cache")
    require(TWO.same(TWO.values(definition, FRONT + 3672, 2), FRONT_CENTER),
            "Unexpected native Front placement")
    view_a = TWO.read_child(definition, display, FRONT_CENTER, A, 0)

    local_center = TWO.values(definition, B.center, 3)
    local_rim = TWO.values(definition, B.center + 24, 3)
    require(TWO.same(local_center, (NEW_LOCAL_X, 0.0, 0.0)), "Wrong B crop center")
    local_radius = dist(local_center, local_rim)
    radius_mm = round(2000 * local_radius)
    require(radius_mm in (11, 12) and TWO.same((local_radius,), (radius_mm / 2000,)),
            "Unqualified B crop radius")
    require(radius_mm == 11 or cache_hash == CACHE.STOCK_SHA, "A 12 mm B crop must have the measured stock cache")
    expected = operands(radius_mm, inherited_outlines(definition))
    qualify_words(streams, expected)
    if radius_mm == 12:
        view_b = TWO.read_child(definition, display, FRONT_CENTER, B, 1)
    else:
        paper_center = TWO.values(display, B.display_crop + 48, 3)
        require(TWO.same(paper_center, (FRONT_CENTER[0] + 2 * local_center[0], FRONT_CENTER[1], 0.0)),
                "Wrong B paper center")
        paper_rim = TWO.values(display, B.display_crop, 3)
        require(TWO.same((dist(paper_center, paper_rim),), (.011,)), "Wrong B paper crop radius")
        crop_id, = unpack_from("<I", definition, B.circle_name + 40)
        child_id, = unpack_from("<I", definition, B.child_name + 38)
        model_suffix = "-3"
        model = TWO.MODEL.removesuffix(".SLDPRT") + model_suffix
        component_tag = TWO.counted(model)
        TWO.span(definition, B.model_ref, component_tag, "Detail B model occurrence")
        model_id, = unpack_from("<I", definition, B.model_ref + len(component_tag) + 8)
        require((crop_id, child_id, model_id) == (26, 27, 24), "Wrong Detail B owner or occurrence identity")
        xy = TWO.values(definition, B.child_xy, 2)
        outline = TWO.values(definition, B.child_xy + 2168, 4)
        scale, = TWO.values(definition, B.child_xy + 2091, 1)
        view_b = Detail("B", "Detail View B (4 : 1)", crop_id, child_id, model_id, TWO.millimeters(xy),
                        TWO.millimeters(outline), scale, TWO.millimeters(local_center), local_radius * 1000,
                        TWO.millimeters(paper_center[:2]), local_radius * 2000, B)
    TWO.check_index(streams[TWO.KEYWORDS], streams[TWO.PROPERTIES], (view_a, view_b))
    producer = definition[B_PRODUCER:B_PRODUCER + 8]
    require(unpack_from("<II", producer) == (26, 0x6B0BAC1A), "B does not reference its original crop owner")
    return DualCrop(view_a, view_b, producer, cache_hash)


def rewrite(raw, radius_mm, *, codec=None):
    """Repack the B crop and derive its view cache while preserving the shared model."""
    require(radius_mm in (11, 12), "Only the measured B crop transition is supported")
    codec = codec or run_path(str(CODEC))
    archive = codec["parse_archive"](raw)
    original = {name: row.expanded for name, row in archive.streams.items()}
    before = inspect(original)
    current = round(before.b.crop_sheet_radius_mm)
    if radius_mm == 12:
        require(current == 12, "The measured B crop transition changes 12 mm to 11 mm")
        return raw
    changed = {}
    if current != radius_mm:
        for name, offsets in operands(radius_mm, inherited_outlines(original[DEFINITION])).items():
            expanded = bytearray(original[name])
            for at, value in offsets.items():
                pack_into("<d", expanded, at, value)
            changed[name] = bytes(expanded)
    if before.cache_sha256 == CACHE.STOCK_SHA:
        generated = CACHE.rewrite_cache(original[GEOMETRY], center_x=NEW_LOCAL_X, radius=radius_mm / 2000)
        changed[GEOMETRY] = generated.result
    if not changed:
        return raw

    output = codec["rewrite_archive"](archive, changed, relocate=True)
    verified = codec["parse_archive"](output)
    require(archive.streams.keys() == verified.streams.keys(), "Unexpected dual crop archive inventory")
    for name, old in archive.streams.items():
        new = verified.streams[name]
        require(new.expanded == changed.get(name, old.expanded), f"Unexpected expanded delta in {name}")
        if name not in changed:
            require(raw[old.payload:old.end] == output[new.payload:new.end], f"Unexpected packed delta in {name}")
    after = inspect({name: row.expanded for name, row in verified.streams.items()})
    expected_cache = sha256(changed.get(GEOMETRY, original[GEOMETRY])).hexdigest()
    require(after.a == before.a and after.producer == before.producer and after.cache_sha256 == expected_cache and
            round(after.b.crop_sheet_radius_mm) == radius_mm, "Repacked crop changed A, B's binding, or its cache")
    return output
