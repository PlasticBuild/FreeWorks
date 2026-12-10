# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read measured v17000 part configuration identities and object overrides."""

from dataclasses import dataclass
from math import isfinite
from struct import calcsize, unpack


@dataclass(frozen=True)
class ConfigurationParameter:
    value: float
    offset: int


@dataclass(frozen=True)
class FeatureConfiguration:
    suppressed: bool
    state_offset: int
    parameters: dict[str, ConfigurationParameter]


@dataclass(frozen=True)
class PartConfiguration:
    name: str
    active: bool
    features: dict[int, FeatureConfiguration]


class _Archive:
    def __init__(self, data):
        self.data = data
        self.offset = 0
        self.classes = {}
        self.next_ref = 1

    def check(self, condition, message):
        if not condition:
            raise ValueError(f"{message} at configuration archive byte {self.offset}")

    def take(self, length):
        end = self.offset + length
        self.check(end <= len(self.data), "Truncated native configuration record")
        result = self.data[self.offset:end]
        self.offset = end
        return result

    def fields(self, fmt):
        return unpack(fmt, self.take(calcsize(fmt)))

    def expect(self, signature):
        self.check(self.take(len(signature)) == signature, "Unsupported native configuration record layout")

    def wide(self):
        self.expect(b"\xff\xfe\xff")
        length = self.take(1)[0]
        self.check(length < 255, "Unsupported extended native configuration string")
        return self.take(2*length).decode("utf-16-le")

    def object(self, expected):
        tag, = self.fields("<H")
        if tag == 0xffff:
            schema, length = self.fields("<HH")
            self.check(schema == 1 and length == len(expected), "Unsupported native configuration class")
            self.expect(expected)
            self.classes[0x8000 | self.next_ref] = expected
            self.next_ref += 1
        else:
            self.check(self.classes.get(tag) == expected, "Unbound native configuration class")
        self.next_ref += 1

    def end(self):
        self.check(self.offset == len(self.data), "Trailing native configuration data")


def _configuration_slots(data):
    archive = _Archive(data)
    archive.object(b"dmConfigMgrHeader_c")
    count, = archive.fields("<H")
    archive.check(0 < count <= 256, "Invalid native configuration count")
    slots = {}
    for slot in range(count):
        archive.object(b"dmConfigHeader_c")
        active, = archive.fields("<I")
        name = archive.wide()
        stored_slot, _save_stamp = archive.fields("<II")
        repeated_name = archive.wide()
        archive.check(active in (0, 1) and name and name == repeated_name and stored_slot == slot,
                      "Native configuration headers are not in canonical slot order")
        archive.expect(b"\xff\xff\xff\xff" + bytes(4))
        archive.check(archive.wide() == "" and archive.wide() == "", "Extended native configuration header")
        archive.take(16)
        slots[slot] = (name, bool(active))
    archive.take(8)
    archive.end()
    archive.check(len({name for name, _active in slots.values()}) == count
                  and sum(active for _name, active in slots.values()) == 1,
                  "Ambiguous native configuration header")
    return slots


def part_configuration_objects(streams):
    """Bind measured CnfgObjs feature IDs and parameters to ordered CMgrHdr2 slots."""
    slots = _configuration_slots(streams["Contents/CMgrHdr2"])
    archive = _Archive(streams["Contents/CnfgObjs"])
    result = {}
    for slot, (name, active) in slots.items():
        count, = archive.fields("<H")
        archive.check(count <= 4096, "Invalid native configuration override count")
        features = {}
        for _ in range(count):
            archive.object(b"moPartConfigObject_c")
            state_offset = archive.offset
            state, feature, reserved, parameter_count = archive.fields("<IIIH")
            archive.check(state in (0, 1) and feature > 0 and feature not in features and reserved == 0,
                          "Invalid native feature configuration identity")
            archive.check(parameter_count <= 256, "Invalid native parameter override count")
            parameters = {}
            for _ in range(parameter_count):
                archive.object(b"moParameterNameValuePair")
                parameter_name = archive.wide()
                offset = archive.offset
                value, = archive.fields("<d")
                archive.check(parameter_name and parameter_name not in parameters and isfinite(value),
                              "Invalid native configuration parameter")
                archive.expect(bytes.fromhex("00000000 01000000 000000000000f0bf"))
                parameters[parameter_name] = ConfigurationParameter(value, offset)
            archive.expect(bytes(24))
            state_cache, = archive.fields("<I")
            archive.check(state_cache in (0, 1), "Unsupported native feature configuration trailer")
            archive.expect(bytes(10))
            features[feature] = FeatureConfiguration(bool(state), state_offset, parameters)
        archive.expect(bytes(2))
        archive.check(archive.wide() == "" and archive.wide() == "", "Extended native override list")
        result[slot] = PartConfiguration(name, active, features)
    archive.end()
    return result
