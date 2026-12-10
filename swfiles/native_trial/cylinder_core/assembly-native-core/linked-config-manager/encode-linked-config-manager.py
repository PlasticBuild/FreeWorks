"""Serialize the measured linked SOLIDWORKS configuration manager."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, pack_into, unpack_from


HERE = Path(__file__).resolve().parent
BASE = run_path(str(HERE.parent / "configuration-manager/encode-config-manager.py"))
tag, wide = BASE["tag"], BASE["wide"]
STREAM = BASE["MANAGER_STREAM"]
ASSEMBLY_CREATED = 1795860289
LINKED_MANAGER_TIME = (0x01dd7f1f, 0xe77d2ec7)
ACTIVE_ITEM_ID = 28
FIXED_OBJECT_ID = 24
MOVING_OBJECT_ID = 25
OWNER_INSERTION = 343
OBJECT_LIST_OFFSET = 423
CONFIGURATION_COUNT_OFFSET = 182


def le(layout, *values):
    return pack("<" + layout, *values)


def display_state():
    config_state = BASE["configuration_state"](1)
    return (le("2H", 0x800a, 0x8007) + config_state[:44]
            + wide("<Default>_Display State 1") + le("I28x", 1))


def context_chain(*, initial):
    if initial:
        return (tag("moContextChainComponent_c") + le("H", 0)
                + tag("moReferenceChain_c") + le("H", 0)
                + tag("moExtFeatureList_c") + le("I", 1) + tag("moExtFeature_c"))
    return le("5HIH", 0x800f, 0, 0x8011, 0, 0x8013, 1, 0x8015)


def source_document(assembly, created, *, initial):
    if initial:
        identity = (tag("moCStringHandle_c") + wide(str(assembly))
                    + le("H", 0x8017) + wide(assembly.stem))
    else:
        identity = le("2H", FIXED_OBJECT_ID, MOVING_OBJECT_ID)
    return identity + le("HBI", 3, 0, created) + wide("") * 3


def component_binding(assembly, alias, feature, created, *, initial):
    source = source_document(assembly, created, initial=initial)
    reference = le("B", 0) + wide("") + le("iIBH", -1, feature, 0, 0x8017)
    reference += wide(alias) + le("HiI", 0, -1, 0) + wide("") + le("iI", -1, 203)

    action = tag("moExtObject_c") if initial else le("H", 0x801b)
    action += source_document(assembly, created, initial=False)
    action += le("10xIi", 1, -1) + wide("Default") + bytes(20) + wide("Default")
    action += le("8xI6x2H16x", 101, 0x0111, 16) + wide("") + bytes(5)
    return display_state() + context_chain(initial=initial) + source + reference + action


def linked_configuration_objects(assembly, fixed, moving, created):
    objects = bytearray(BASE["configuration_objects"]())
    if unpack_from("<I", objects, CONFIGURATION_COUNT_OFFSET)[0] != 1 or unpack_from(
            "<H", objects, OBJECT_LIST_OFFSET)[0] != 0x800d:
        raise ValueError("The generated empty configuration-object layout changed")
    pack_into("<I", objects, CONFIGURATION_COUNT_OFFSET, 3)
    pack_into("<H", objects, OBJECT_LIST_OFFSET, 0x8025)
    moving_link = component_binding(assembly, moving.stem + "-1", MOVING_OBJECT_ID << 8 | 0x6e,
                                    created, initial=True)
    fixed_link = component_binding(assembly, fixed.stem + "-1", FIXED_OBJECT_ID << 8 | 0x69,
                                   created, initial=False)
    return bytes(objects[:OWNER_INSERTION]) + moving_link + fixed_link + bytes(objects[OWNER_INSERTION:])


def encode_config_manager(assembly_path, fixed_path, moving_path, angle_degrees=30, *,
                          revision=None, created=ASSEMBLY_CREATED, manager_time=LINKED_MANAGER_TIME):
    """Build the linked manager from document identities and the saved revision."""
    assembly, fixed, moving = map(PureWindowsPath, (assembly_path, fixed_path, moving_path))
    if assembly.suffix.casefold() != ".sldasm" or any(
            path.suffix.casefold() != ".sldprt" for path in (fixed, moving)) or fixed == moving:
        raise ValueError("Expected one assembly path and two distinct part paths")
    if revision is None:
        revision = {30: 107, 45: 109}.get(angle_degrees)
        if revision is None:
            raise ValueError("Supply the saved configuration revision for another assembly pose")
    manager = BASE["manager_properties"]()
    pack_into("<2I", manager, 121, *manager_time)
    environment = bytearray(BASE["active_configuration"](ACTIVE_ITEM_ID, revision))
    pack_into("<I", environment, 4, 2)
    return (tag("moConfigurationMgr_c") + bytes(manager)
            + tag("moConfiguration_c") + tag("moNodeName_c") + wide("Default")
            + BASE["model_properties"](manager) + bytes(environment)
            + linked_configuration_objects(assembly, fixed, moving, created))


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    for name in ("assembly_path", "fixed_path", "moving_path"):
        parser.add_argument(name)
    parser.add_argument("output", type=Path)
    parser.add_argument("--angle", type=int, choices=(30, 45), default=30)
    args = vars(parser.parse_args())
    output = args.pop("output")
    args["angle_degrees"] = args.pop("angle")
    data = encode_config_manager(**args)
    with output.open("xb") as file:
        file.write(data)
    print(f"{len(data)} bytes SHA-256 {sha256(data).hexdigest()}")
