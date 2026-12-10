"""Typed ResolvedFeatures records for the observed one-direction cut pattern."""

from dataclasses import replace
from math import isfinite, nextafter
from pathlib import Path
from runpy import run_path


HERE = Path(__file__).resolve().parent
CUT = run_path(str(HERE.parent / "through-cut" / "encode-cut-base.py"))
RF, DISPLAY = CUT["RF"], CUT["DISPLAY"]
DECL, WIDE, le = CUT["DECL"], CUT["WIDE"], CUT["le"]
PATTERN_ID = 47
PREVIOUS_BODY_ID = 102
RESULT_BODY_ID = 103
SEED_CUT_OBJECT = 0x0118
HEAD_START = 13762
HEAD_END = 14602


def result_body_header():
    # Existing-body references, then the new result body and its active body support.
    return bytes(6) + le("4HI3H4IH", 1, 0, 1, 58, 1, 1, 59, 0, 1, RESULT_BODY_ID, 0, 1, 1)


def original_body_selection():
    component = (le("3H", 0x802b, 2, 0) + bytes(3) + le("2I", PREVIOUS_BODY_ID, PREVIOUS_BODY_ID)
                 + bytes(28) + bytes([255]) * 16 + bytes(20) + le("I", RF["VERSION"]))
    producer = le("2H2I", 0x80e6, 0x00e9, CUT["BOSS_ID"], CUT["BOSS_TIME"])
    wall = le("2H", 0x80ed, 0) + producer + le("I", 1)
    cap = le("2H", 0x80e4, 0) + producer
    faces = wall + cap + le("2IH", 1, 0, 0) + cap + le("2IH", 0, 0, 0)
    signature = RF["FACE_NAMESPACE"]
    face_reference = le("H5I2QH", 0x80e2, 1, 0, 5, 0, 0, signature, signature, 0)
    return le("H", 0x811a) + component + face_reference + faces + RF["face_tail"]()


def selections_and_mark():
    body_scope = le("4I8xIHI16xI", 2, PREVIOUS_BODY_ID, 101, CUT["BOSS_ID"], 1, 0, 1, 1)
    mark = le("HI", 0x8069, 38) + bytes(62)
    return body_scope + mark


def seed_list(*objects):
    return le(f"2H{len(objects)}H", 0x8054, len(objects), *objects)


def pattern_settings():
    directions = le("IHH3x", 1, 0, 1)
    # This selector block uses the disabled direction and no skipped instances.
    selectors = DISPLAY["Layout"](228)
    selectors.set(7, "H", 1)
    selectors.set(10, "H", 1)
    selectors.set(50, "2B", 1, 1)
    selectors.set(66, "I", 1)
    for offset in (100, 181):
        selectors.set(offset, "q", -1)
    for offset in (128, 209):
        selectors.set(offset, "i", -1)
    selectors.set(147, "I", 1)
    return (seed_list(SEED_CUT_OBJECT) + seed_list() + directions + seed_list()
            + selectors.raw + seed_list()[:-2] + bytes(13))


def head():
    stamp = replace(RF["STABLE_BOSS"], revision=205, filetime_high=0x01dd7f07, filetime_low=0x6b8092b5)
    base = DECL("moLPattern_c") + RF["named_feature"]("LPattern1", PATTERN_ID) + RF["feature_block"](stamp)
    return base + result_body_header() + original_body_selection() + selections_and_mark() + pattern_settings()


def display_style(number, point, *, first=False, active=False):
    count = number in (1, 2)
    class_name = "moDisplayDim_c" if count else "moDisplayDistanceDim_c"
    identifier = {1: 201, 3: 200}.get(number, 0)
    style = DISPLAY["dimension_style"](class_name, identifier, point, 0 if count else 18)
    declaration = DECL(class_name)
    if first:
        return style
    body = style[len(declaration):]
    if not active:
        body = body[:151] + body[155:]
    return le("H", 0x814d if count else 0x80fe) + body


def display_handle(number):
    header = le("H", 0x8100) + DISPLAY["handle_component"]()
    if number == 1:
        return header + DECL("moNumberDim_c") + le("I", 1) + DECL("moIntegerParameter_c")
    dimension, parameter = (0x8150, 0x8152) if number == 2 else (0x8102, 0x8104)
    return header + le("HIH", dimension, 1, parameter)


def pattern_parameter(number, value, *, count):
    object_id = {1: 41, 3: 42, 2: 43, 4: 44, 5: 45, 6: 46}[number]
    units = "i" if count else "d"
    return (le("H", 0x8004) + WIDE(f"D{number}") + le("IHBBII", 0, 0, 0, 0x40, 0xffffffff, 0)
            + WIDE("") + le(f"H{units}BHI", 0, value, 0, 0, object_id) + bytes(16))


def secondary_display_placement(*, count, active_instances=0):
    fields = DISPLAY["Layout"](382 if count else 410)
    fields.set(78, "2H", 1, 1)
    for position in (84, 88, 92, 96):
        fields.text(position)
    for position, value in ((100, 1.0), (124, 0.5), (148, -1.0)):
        fields.set(position, "d", value)
    fields.set(286, "4H", 5, 2, 2 if count else 3, 2)
    field_offset = 318 if count else 346
    fields.set(field_offset, "4H", 2, 2, 0x0427, 0x8000)
    fields.text(field_offset + 16)
    fields.set(field_offset + 24, "id4Id", -1, active_instances, 8, 16, 1, 1, active_instances)
    fields.text(field_offset + 60)
    return fields.raw


def pitch_placement(pitch):
    fields = DISPLAY["Layout"](564)
    for position, value in ((0, pitch / 2), (24, 0.015), (74, 1.0), (114, 1.0),
                            (125, 1.0), (165, -1.0), (181, 1.0), (197, -pitch / 2),
                            (221, 1.0), (262, 1.0), (278, 0.4999999999999999), (302, -1.0),
                            (358, nextafter(pitch, 0.0)), (382, nextafter(pitch, 0.0)), (448, 1.0)):
        fields.set(position, "d", value)
    fields.set(72, "H", 1)
    fields.set(122, "3B", 1, 0, 1)
    fields.set(140, "B", 0x80)
    fields.set(232, "2H", 1, 1)
    for position in (238, 242, 246, 250, 516, 560):
        fields.text(position)
    fields.set(440, "4H", 5, 2, 3, 2)
    fields.set(500, "4H", 2, 2, 0x0427, 0x8000)
    fields.set(524, "id4Id", -1, nextafter(pitch, 0.0), 8, 16, 1, 1, pitch)
    return fields.raw


def dimension_favorite(number):
    favorite = DISPLAY["favorite_base"](radial=False)
    fields = DISPLAY["Layout"](len(favorite))
    fields.raw[:] = favorite
    if number in (1, 2):
        fields.set(20, "2H", 4, 0xffff)
        fields.set(240, "I", 0x000f5a75)
        fields.set(278, "I", 0)
        if number == 2:
            fields.set(230, "B", 0)
            fields.set(342, "I", 0x91e89b4e)
        favorite = fields.raw[:382]
    else:
        if number == 3:
            fields.set(342, "I", 0xb8b06c7f)
        if number == 6:
            fields.set(344, "H", 0x0ac8)
        favorite = fields.raw
    return le("H", 0x8107) + favorite


def dimension(number, pitch, *, instances=2):
    count = number in (1, 2)
    active = number in (1, 3)
    if number == 1:
        point = (nextafter(pitch / 2, 0.0), 0.0, 0.0)
    elif number == 2:
        point = (0.005, 0.0, 0.0)
    elif number == 4:
        point = (0.005, 0.02, 0.0)
    else:
        point = (0.0, 0.0, 0.0)
    value = {1: instances, 2: 1, 3: pitch, 4: 0.01, 5: 0.0, 6: 0.0}[number]
    placement = (pitch_placement(pitch) if number == 3 else
                 secondary_display_placement(count=count, active_instances=instances if number == 1 else 0))
    return (display_style(number, point, first=number == 1, active=active) + display_handle(number)
            + pattern_parameter(number, value, count=count) + placement + dimension_favorite(number))


def first_direction(depth):
    # The original pattern references the stock Right Plane. Its normal points along X.
    reference = DECL("moLineRef_w") + le("H", 0x80be) + RF["component"](0)
    plane = le("IIHIIH2xI12x3iII12xi8x", 4, RF["TEMPLATE_TIME"], 0, 1, 1, 0, 204,
               -12345, -12345, -12345, 0, RF["VERSION"], -1)
    axes = le("7d", 1.0, 0.0, 0.0, depth / 2, 1.0, 0.0, 0.0)
    return bytes(6) + reference + plane + axes + bytes(36)


def pattern_records(pitch, depth, *, instances=2):
    """Generate version-17000 records for one direction of the existing cut."""
    if not all(isfinite(value) and value > 0 for value in (pitch, depth)):
        raise ValueError("Positive finite pattern pitch and boss depth are required")
    if not isinstance(instances, int) or not 2 <= instances < 2**31:
        raise ValueError("The linear pattern requires a native integer instance count of at least two")
    before_axis = b"".join(dimension(number, pitch, instances=instances) for number in (1, 3, 2, 4))
    after_axis = b"".join(dimension(number, pitch, instances=instances) for number in (5, 6))
    return head() + before_axis + first_direction(depth) + after_axis + bytes(13)
