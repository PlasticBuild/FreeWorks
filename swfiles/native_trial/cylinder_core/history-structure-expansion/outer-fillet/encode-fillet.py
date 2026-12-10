"""Generate the version-17000 constant-radius fillet on the boss's top outer edge."""

from dataclasses import replace
from math import isfinite
from pathlib import Path
from runpy import run_path


HERE = Path(__file__).resolve().parent
CUT = run_path(str(HERE.parent / "through-cut" / "encode-cut-base.py"))
RF, DISPLAY, P = CUT["RF"], CUT["DISPLAY"], CUT["P"]
DECL, le = CUT["DECL"], CUT["le"]
FILLET_ID, BOSS_ID, PREVIOUS_BODY = 42, 32, 102
BOSS_TIME, FILLET_TIME = 0x6b0a7849, 0x6b0a784a
EDGE_CLASS, EDGE_OBJECT = 0x8144, 0x0145
START, END = 13828, 17547
STAMP = replace(RF["STABLE_BOSS"], revision=145, filetime_high=0x01dd7f10, filetime_low=0x9ea99e21)


def producer(feature, timestamp):
    return le("HHII", 0x80e4, 0x00e7, feature, timestamp)


def boss_hops():
    boss = producer(BOSS_ID, BOSS_TIME)
    cap = le("2H", 0x80e2, 0) + boss + le("2I", 1, 0)
    wall = le("2H", 0x80eb, 0) + boss + le("I", 1)
    return cap, wall


def entity_reference(tag, count, selector, identifier, hops):
    signature = RF["FACE_NAMESPACE"]
    return tag + le("5I2QH", 1, 0, count, selector, identifier, signature, signature, 0) + hops + RF["face_tail"]()


def edge_reference(tag, identifier=0):
    cap, wall = boss_hops()
    return entity_reference(tag, 4, 0x200, identifier, cap + wall * 3)


def rounded_face(identifier):
    cap, wall = boss_hops()
    fillet = le("2H", 0x8141, 0) + producer(FILLET_ID, FILLET_TIME) + le("I", 1)
    hops = fillet + wall + bytes(2) + cap + bytes(2)
    return entity_reference(le("H", 0x80e0), 5, 0x300, identifier, hops)


def component(tag, owner=PREVIOUS_BODY, result=PREVIOUS_BODY):
    unit = le("3H3x2I28x", 0x802b, 2, 0, owner, result) + bytes([255]) * 16 + le("20xI", RF["VERSION"])
    return tag + unit + b"\0"


def mark_and_edge():
    mark = le("HI3I16xI30xI", 0x8067, 30, 0x058a, 1, 0x058a, 1, 2)
    origin = le("H", 0x013b) + producer(FILLET_ID, FILLET_TIME)
    hops = DECL("moSurfaceIdRep_c") + origin + DECL("moFilletSurfIdRep_c") + origin + le("I", 1)
    return mark + hops + le("H", 1) + edge_reference(DECL("moEdgeRef_c"), 0x0590) + bytes(2)


def object_list(count):
    return le("2H", 0x8053, count)


def edge_selection():
    edge = component(DECL("moCompEdge_c"), result=0) + le("H", EDGE_OBJECT) + bytes(62)
    return object_list(1) + edge + object_list(0) * 3 + bytes(12) + object_list(1)


def head():
    named = DECL("Fillet_c") + RF["named_feature"]("Fillet1", FILLET_ID) + RF["feature_block"](STAMP)
    operation = le("14xH4xI10xI16xI", 59, 3, 1, 1)
    return named + operation + mark_and_edge() + edge_selection()


def radius_display(radius):
    name = "moDisplayRadialDim_c"
    style = bytearray(DISPLAY["dimension_style"](name, 200, (0.0, 0.0, 0.0), 20))
    style[len(DECL(name)) + 37] = 0
    handle = le("H", 0x80fe) + DISPLAY["handle_component"]()
    dimension = DECL("ThreeDRadiusDim_c") + le("IH", 4, 0x8102) + P["parameter"](radius, 41)
    return DECL("edgeRadiusObject_c") + style + handle + dimension


def radius_placement(tangent_radius, tangent_z, radius):
    fields = DISPLAY["Layout"](518)
    for position, value in ((0, tangent_radius), (16, tangent_z), (24, tangent_radius), (40, tangent_z),
                            (77, 1.0), (117, 1.0), (133, -1.0), (149, -tangent_radius), (157, tangent_z),
                            (173, 1.0), (208, 1.0), (232, 0.5), (248, radius), (256, -1.0), (402, 1.0)):
        fields.set(position, "d", value)
    fields.set(74, "2H", 1, 1)
    fields.set(184, "2H", 1, 1)
    fields.text(190, "R")
    for position in (196, 200, 204, 470, 514):
        fields.text(position)
    fields.set(394, "4H", 5, 2, 3, 2)
    fields.set(454, "4H", 2, 2, 0x0427, 0x8000)
    fields.set(478, "id4Id", -1, radius, 8, 16, 1, 1, radius)
    return fields.raw


def radius_favorite(tangent_radius, tangent_z):
    fields = DISPLAY["Layout"](436)
    fields.raw[:] = DISPLAY["favorite_base"](radial=True)
    fields.set(8, "i", -1)
    fields.set(278, "I", 0)
    fields.set(342, "I", 0x20202020)
    tangent = DISPLAY["Layout"](76)
    for position in (0, 24):
        tangent.set(position, "2d", -tangent_radius, tangent_z)
    tangent.text(54)
    return le("H", 0x8105) + fields.raw[:434] + tangent.raw


def radius_selection():
    edge = component(le("H", 0x814f), owner=0, result=0) + le("H", EDGE_OBJECT) + bytes(66)
    options = DISPLAY["Layout"](62)
    options.set(0, "I", 1)
    options.set(8, "3B", 2, 2, 1)
    options.set(16, "I", 1)
    options.set(21, "2d", 0.5, 0.5)
    for position in (37, 44, 58):
        options.set(position, "I", 1)
    return edge + b"\1" + object_list(0) + options.raw


def ending(radius):
    face = component(DECL("moCompFace_c")) + rounded_face(0x06cb) + bytes(2)
    edge = component(le("H", 0x814f)) + edge_reference(le("H", EDGE_CLASS))
    output = bytes(68) + bytes([255]) * 8 + le("8x3Id", 1, 0, 1, radius)
    tail = le("IH5I20x", 6, 0, 0x5230, 0x19, 0x5b2d, 0x58b7, 0x59d1)
    return face + edge + output + edge + bytes(58) + tail


def fillet_records(outer_radius, height, radius):
    """Create the editable feature and output selectors with metre distances."""
    if not all(isfinite(n) and n > 0 for n in (outer_radius, height, radius)) or radius >= min(outer_radius, height):
        raise ValueError("The round radius must fit inside the circular boss")
    tangent_r, tangent_z = outer_radius - radius, height - radius
    return (head() + radius_display(radius) + radius_placement(tangent_r, tangent_z, radius)
            + radius_favorite(tangent_r, tangent_z) + radius_selection() + ending(radius))
