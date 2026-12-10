"""Serialize one default SolidWorks 2024 part configuration and its body linkage."""

from dataclasses import dataclass
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into


STRINGS = run_path(str(Path(__file__).with_name("definition.py")))
class_tag = STRINGS["class_tag"]
wide = STRINGS["wide"]
EMPTY_STRING = wide("")
DOCUMENT_TIME = 0x6b0a878f


@dataclass(frozen=True)
class Configuration:
    title: str
    name: str = "Default"
    body_id: int = 101
    producer_id: int = 33
    texture: str = ""
    document_time: int = DOCUMENT_TIME


def layout(size, fields):
    """Write the fixed fields of a measured schema into zero-initialized storage."""
    result = bytearray(size)
    for offset, fmt, *values in fields:
        pack_into("<" + fmt, result, offset, *values)
    return result


def manager_settings(body, *, nested=False):
    settings = layout(139, (
        (36, "I", body), (51, "f", 58.0), (65, "I", 2024282),
        (71, "4s", EMPTY_STRING), (76, "H", 0xffff), (80, "B", 3),
        (81, "2I", 0xffffffff, 0xffffffff), (89, "f", -1.0),
        (107, "B", 5), (117, "3I", 0xffffffff, 31293197, 48232635),
        (129, "HII", 2, 350108, 1),
    ))
    if nested:
        pack_into("<4sI3I", settings, 0, EMPTY_STRING, 0, 1, 0xffffffff, 0)
    else:
        pack_into("<fII4s", settings, 6, 2.0, 0xffffffff, 0, EMPTY_STRING)
    return settings


def visual_properties(texture):
    light_gray = 0x00eed1ca
    material_flags = layout(92, (
        (0, "4d", 1.0, 1.0, 0.5, 0.3125), (52, "I", 1), (60, "3I", 1, 1, 1),
        (72, "4s3I", EMPTY_STRING, 1, 1, 5),
    ))
    texture_flags = layout(81, (
        (0, "BI", 3, light_gray), (5, "f", 1.0), (21, "f", 1.0),
        (41, "fIf", 1.0, 1, 0.15), (57, "3f", -1.0, -1.0, -1.0),
    ))
    return (class_tag("moVisualProperties_c") + pack("<3I", light_gray, 0, 0)
            + EMPTY_STRING + wide("Steel") + material_flags + wide("defaultplastic")
            + texture_flags + wide(texture))


def part_environment(config):
    # Defaults for the local material transform and document display state.
    transform = layout(228, (
        (0, "I2f4s2fI", 0x00ffffff, 0.6, 1.0, EMPTY_STRING, 0.001, 0.001, 0),
        (28, "I", 320), (40, "f", 1.0), (56, "f", 1.0),
        (72, "5f", 1.0, 90.0, 1.0, -1.0, -1.0), (92, "4s", EMPTY_STRING),
        (100, "12s", EMPTY_STRING * 3), (204, "4s", EMPTY_STRING),
        (216, "4sII", EMPTY_STRING, 0, 1),
    ))
    flags = layout(456, (
        (0, "4sI2H4sII", EMPTY_STRING, 0xffffffff, 0x0180, 0x8040,
         EMPTY_STRING, config.producer_id, 134),
        (124, "I", 1), (168, "8s", EMPTY_STRING * 2), (204, "d", 1.0),
        (236, "d", 1.0), (268, "dB", 1.0, 1), (282, "I", 0x259ef1e0),
        (290, "I", 1), (296, "fH", 58.0, 0), (302, "B", 1),
        (312, "B", 1), (324, "H2x2f", 1, -1.0, -1.0), (344, "I", 1),
        (376, "I", 1), (384, "II", 0xffffffff, 1), (404, "2I", 1, config.body_id),
    ))
    return transform + manager_settings(config.body_id, nested=True) + flags


def body_link(config):
    membership = layout(184, (
        (34, "I", 2), (52, "2I", 1, 0xffffffff), (104, "d", -1.0),
        (130, "3I", 0xffffffff, 1, config.body_id), (154, "2I", 0xffffffff, 0xffffffff),
        (170, "HIHHI", 4, 1, 1, 4, 1),
    ))
    return (pack("<2I", 1, config.body_id) + class_tag("moLinkedAtomIdNode_c")
            + pack("<IHI", config.body_id, 1, config.producer_id) + membership)


def source_reference(config):
    # This is a self-reference. A relative leaf name is sufficient for a new part.
    head = (class_tag("moExtObject_c") + class_tag("moCStringHandle_c")
            + wide(f"{config.title}.SLDPRT") + pack("<H", 0x800d) + wide(config.title))
    state = (pack("<BHI", 2, 0, config.document_time) + EMPTY_STRING * 3
             + bytes(18) + wide(config.name) + bytes(20) + EMPTY_STRING + bytes(4))
    log = (class_tag("suObList") + pack("<H4I", 0, 1, config.producer_id, 31293197, 80860593)
           + layout(82, (
               (8, "I", 1), (20, "H", 0x8010), (50, "H", 2),
               (58, "4s", EMPTY_STRING), (74, "I", 0xffffffff),
           )))
    return head + state + log


def encode(config):
    return (class_tag("moConfigurationMgr_c") + manager_settings(config.body_id)
            + class_tag("moPartConfiguration_c") + class_tag("moNodeName_c") + wide(config.name)
            + layout(24, ((0, "d", 2.0), (13, "B", 2), (16, "4s", EMPTY_STRING)))
            + visual_properties(config.texture) + part_environment(config) + body_link(config)
            + source_reference(config))
