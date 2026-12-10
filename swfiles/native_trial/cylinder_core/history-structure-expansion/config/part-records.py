"""Encode the 17000 single-body part's configuration and atom records."""

from dataclasses import dataclass
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into


WORK = Path(__file__).resolve().parents[2]
SERIAL = run_path(str(WORK / "source-less-native-structure/definition.py"))
wide = SERIAL["wide"]
class_tag = SERIAL["class_tag"]
VERSION = 17000
UNIT_ANGLE = 0.78539816339745


@dataclass(frozen=True)
class RolledBackBody:
    body_id: int
    producer_id: int


@dataclass(frozen=True)
class PartIdentity:
    title: str
    body_id: int = 101
    producer_id: int = 33
    body_match_id: int = 757
    marker_next_id: int = 104
    rollback: tuple[RolledBackBody, ...] = ()


class Archive:
    """One short-tag MFC object map starting at the part's first class slot."""

    def __init__(self):
        self.data = bytearray()
        self.classes = {}
        self.next_slot = 2

    def put(self, form, *values):
        self.data.extend(pack("<" + form, *values))

    def object(self, name, schema=1):
        if name not in self.classes:
            self.classes[name] = self.next_slot
            self.next_slot += 1
            self.data.extend(class_tag(name, schema))
        else:
            self.put("H", 0x8000 | self.classes[name])
        index = self.next_slot
        self.next_slot += 1
        return index

    def text(self, value):
        self.data.extend(wide(value))


def named_fields(*, prefix=0, identifier=0xffffffff, flags=0):
    return pack("<IHBBII", prefix, 0, 0, 0x40, identifier, flags) + wide("")


def unit_base(*, rule=1, step=.01, places=10, kind=1, display_hint=0):
    return pack("<IIdIIdIIIIdIH", 2, rule, step, places, 1, UNIT_ANGLE,
                kind, 0, 1, 1, display_hint, 0, 0)


def length_units(archive):
    archive.object("moLengthUserUnits_c")
    archive.data.extend(unit_base(step=.0254, places=4, kind=8, display_hint=.59))
    archive.put("H", 3)
    archive.object("moLengthUserUnits_c")
    archive.data.extend(unit_base(rule=0, step=1, places=1, kind=2))
    archive.put("2H", 0, 0)


def units_table(archive):
    unit_suffixes = (
        ("moAngleUserUnits_c", ("H", 0)), ("moNumberUserUnits_c", ()),
        ("moDensityUnits_c", ("HHBHI", 8, 3, 0, 3, 0)),
        ("moFloatNumberUserUnits_c", ()), ("moSpringConstantUnits_c", ()),
        ("moUnitSysUnits_c", ("H", 2)), ("moForceUnits_c", ("H", 5)),
        ("moStressUnits_c", ()), ("moGravityUnits_c", ()),
        ("moLinearMotorUnits_c", ()), ("moRotaryMotorUnits_c", ()),
        ("moPowerUnits_c", ("H", 0)), ("moEnergyUnits_c", ("H", 2)),
        ("moTimeUnits_c", ("H", 0)), ("moFrequencyUserUnits_c", ()),
    )
    archive.object("moUnitsTable_c")
    archive.put("H", 1 + len(unit_suffixes))
    length_units(archive)
    for name, suffix in unit_suffixes:
        archive.object(name)
        archive.data.extend(unit_base())
        if suffix:
            archive.put(*suffix)


def visual_defaults(archive):
    archive.object("moVisualProperties_c")
    archive.put("3I", 0x00eed1ca, 0, 0)
    archive.text("")
    archive.text("")
    archive.put("6d6I", 1, 1, .5, .3125, 0, 0, 0, 1, 0, 1, 1, 1)
    archive.text("")
    archive.put("2I", 1, 0)
    archive.text("")
    archive.put("2I", 0, 0)
    archive.text("")
    archive.put("2I", 0, 1)
    archive.text("")
    archive.put("20xI", 0)


def part_settings(archive, identity):
    archive.object("moUnitComponent_c")
    archive.put("HB2IB", 2, 0, 0, 0, 0)
    archive.object("gcCurvatureObject_c")
    archive.put("5dQ", 1000, 31.6, 4, 1.2, 1, 132223104000000000)
    archive.object("moTransRefPlaneData_c")
    archive.put("6IBII", 1, 1, 0x00f78453, 0x00672305, 95, 0, 0, 0, 0)
    archive.put("16x2dIH", 1000, 1e-8, 2, 0)
    archive.put("4I78xIH", 0xaaaaaaaa, 0xbbbbbbbb, 0, 1, identity.marker_next_id, 0)
    archive.object("gcXhatch_c")
    archive.text("ANSI31 (Iron BrickStone)")
    archive.put("3d4I", 0, 1, 0, 1, 0xffffffff, 0xffffffff, 0)
    archive.object("moMaterial_c")
    archive.object("moDensityParameter_c")
    archive.put("H", 0)
    archive.data.extend(named_fields())
    archive.put("HdB", 0, 1000, 0)
    archive.object("uoModelData_c")
    archive.put("6x2I20x", 0, 0)


def body_atom(archive, body_id, producer_id, match_id, rollback_index):
    index = archive.object("moAtom_c")
    archive.put("H", 0)
    archive.data.extend(named_fields(prefix=1))
    # An atom's model/body key and producer occupy fixed slots. The two
    # match tags connect this atom to the configuration history's body list.
    archive.put("12xIIII12xIIIIII", body_id, rollback_index, producer_id, producer_id,
                1, 0xffffffff, match_id, 1, match_id, 6)
    return index


def part_membership(archive, identity):
    archive.put("IH2I", 0, 0, identity.body_id, 1 + len(identity.rollback))
    atom_index = body_atom(archive, identity.body_id, identity.producer_id, identity.body_match_id, 0)
    for index, body in enumerate(identity.rollback, 1):
        slot = body_atom(archive, body.body_id, body.producer_id, identity.body_match_id, 1)
        if slot != atom_index + index:
            raise ValueError("Unexpected relative position for the rolled-back body atom")
    archive.put("11I", VERSION, 10001, 0x20000001, 10001, 20, 0, 0xffffffff,
                1, 0xffffffff, 0, 0)
    return atom_index


def prefix(identity, ending_size):
    """Write all configuration fields preceding the relation manager."""
    archive = Archive()
    archive.object("moPart_c")
    part_length_at = len(archive.data)
    archive.put("3I", 0, 0, VERSION)
    archive.object("moNodeName_c")
    archive.text(identity.title)
    archive.data.extend(named_fields(identifier=0, flags=288))
    archive.put("I", 0)
    visual_defaults(archive)
    units_table(archive)
    part_settings(archive, identity)
    section_length_at = len(archive.data)
    archive.put("I", 0)
    atom_slot = part_membership(archive, identity)
    if atom_slot != 58:
        raise ValueError(f"Body atom disagrees with known feature continuation map at {atom_slot}")
    pack_into("<I", archive.data, part_length_at, section_length_at - part_length_at - 4)
    pack_into("<I", archive.data, section_length_at, len(archive.data) + ending_size - section_length_at - 4)
    return bytes(archive.data)
