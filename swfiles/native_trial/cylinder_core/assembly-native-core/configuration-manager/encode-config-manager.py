"""Serialize the measured SOLIDWORKS 2024 assembly configuration manager."""

from pathlib import Path
from runpy import run_path
from struct import pack, pack_into


WORK = Path(__file__).resolve().parents[2]
PART = run_path(str(WORK / "source-less-native-structure" / "config-manager.py"))
FIELD_TABLE = run_path(str(Path(__file__).parents[1] / "resolved-history" / "encode-history.py"))["field_table"]
tag, wide = PART["class_tag"], PART["wide"]
DEFAULT_OBJECT_ID = 101
MANAGER_STREAM = "Contents/CMgr"


def manager_properties():
    properties = PART["manager_settings"](DEFAULT_OBJECT_ID)
    pack_into("<I", properties, 44, 0x80)
    pack_into("<II", properties, 121, 31293207, 1956439062)
    return properties


def model_properties(manager):
    properties = bytearray(manager[2:])
    pack_into("<I", properties, 8, 0)
    pack_into("<I", properties, 42, 0)
    return properties


def active_configuration(item_id, revision):
    defaults = PART["part_environment"](PART["Configuration"]("", producer_id=item_id))
    flags = bytearray(defaults[-456:])
    pack_into("<I", flags, 4, 0)
    pack_into("<H", flags, 10, 0x8004)
    pack_into("<I", flags, 20, revision)
    pack_into("<I", flags, 290, 0)
    pack_into("<II", flags, 404, 0, 0)
    return bytes(flags) + bytes(30)


def configuration_state(slot):
    return (pack("<11I", 2, slot, 1, 0, 2, 0, 0, 0, 6, 1, 0)
            + wide("") + pack("<i12xi12x", -1, -1))


def configuration_objects():
    state_ref = pack("<H", 0x8007)
    config = tag("moConfig_c") + configuration_state(1) + state_ref + configuration_state(1) + pack("<4xI", 1)
    owner = tag("moConfigObject_c") + state_ref + configuration_state(2) + pack("<H", 0)
    owner += FIELD_TABLE(91, (
        (0, "4si", wide(""), -1), (12, "I", DEFAULT_OBJECT_ID), (22, "H", 0x0111),
        (42, "4s", wide("")), (59, "I2xHIHI", 1, 4, 1, 1, 4), (83, "4s", wide("")),
    ))
    object_list = tag("suObList") + pack("<26xH28xI4x4s12xi4x", 0x800d, 2, wide(""), -1)
    return config + owner + object_list


def encode(*, datum=False, template=False):
    manager = manager_properties()
    item_id, revision = (25, 105) if datum else (15, 102 if template else 103)
    return (tag("moConfigurationMgr_c") + manager + tag("moConfiguration_c") + tag("moNodeName_c")
            + wide("Default") + model_properties(manager) + active_configuration(item_id, revision)
            + configuration_objects())
