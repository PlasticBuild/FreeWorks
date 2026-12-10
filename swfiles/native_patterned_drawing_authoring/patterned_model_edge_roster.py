# SPDX-License-Identifier: LGPL-2.1-or-later
"""Generate the front-view model edge roster after its typed hole list."""

from dataclasses import dataclass
from pathlib import PureWindowsPath
from struct import pack, pack_into


@dataclass(frozen=True)
class ProducerEpochs:
    document: int
    cap: int
    cut: int
    pattern: int
    mirror: int
    fillet: int


@dataclass(frozen=True)
class EdgeClassLayout:
    # Tokens already allocated by this drawing's RD1 and projection records.
    repeated_model_owner: bool
    mirror_alias: int
    occurrence_role: int = 1

    @classmethod
    def fresh(cls, instances, occurrence_role=1):
        """Allocate the inline layout when preceding projection aliases follow it."""
        copied_alias = 0x80FB + 2 * instances
        mirror_alias = {0: copied_alias - 2, -1: 0x80AB}.get(occurrence_role, copied_alias)
        return cls(False, mirror_alias, occurrence_role)


def _wide(label):
    text = label.encode("utf-16-le")
    units = len(text) // 2
    if units >= 255:
        raise ValueError("The measured model owner uses short counted Unicode names")
    return pack("<4B", 0xFF, 0xFE, 0xFF, units) + text


def _surface(alias, epochs, producer, stamp, *, owner_words=(0x80A8, 0x802C, 47, 48)):
    # The embedded FR core refers to the local owner by object ID 47, uses
    # Default, and ends with the owning feature's persistent ID and stamp.
    return (pack("<7HBI", alias, 0, *owner_words, 2, 0, epochs.document)
            + _wide("") * 3 + pack("<BI9xI", 0, 8, 0xFFFFFFFF) + _wide("Default")
            + pack("<16x2I", producer, stamp))


def _edge_frame(alias=0x80A4):
    result = bytearray(40)
    pack_into("<HI4xI", result, 0, alias, 1, 4)
    result[15] = 3
    namespace = 0x54B249AD2594C37D
    pack_into("<2Q", result, 22, namespace, namespace)
    return bytes(result)


def emit_model_edge_roster(model_leaf, *, instances, epochs, layout):
    """Generate the model$$0 header through the byte before uoSketch.

    `instances` counts the seed in LPattern1. The bore mirrored separately by
    Mirror1 is additional. `layout` must match earlier CArchive declarations.
    """
    path = PureWindowsPath(model_leaf)
    if (type(instances) is not int or not 2 <= instances <= 4
            or path.name != model_leaf or path.suffix.casefold() != ".sldprt"
            or not path.stem or not model_leaf.isprintable() or path.is_reserved()
            or any(char in model_leaf for char in '<>:"/\\|?*@') or "$$" in path.stem):
        raise ValueError("Expected the measured patterned model and adjacent part leaf")
    if type(layout.repeated_model_owner) is not bool or type(layout.mirror_alias) is not int:
        raise ValueError("Expected assigned native drawing classes")
    rebase = int(layout.repeated_model_owner)
    occurrence_role = layout.occurrence_role
    if occurrence_role != 1 and (occurrence_role not in (0, -1) or rebase):
        raise ValueError("Expected a measured seed or mirrored projection roster")
    first_mirror_alias = EdgeClassLayout.fresh(instances, occurrence_role).mirror_alias + rebase
    extra_mirror_classes = (2,) if instances == 3 and rebase else ()
    if (layout.mirror_alias - first_mirror_alias not in (0, *extra_mirror_classes) or any(
                type(value) is not int or not 0 < value < 0xFFFFFFFF for value in (
                    epochs.document, epochs.cap, epochs.cut, epochs.pattern, epochs.mirror, epochs.fillet,
                ))):
        raise ValueError("Expected assigned native classes and producer epochs")

    stem = _wide(path.stem.lower())
    head = _wide(path.stem + "$$0") + pack("<I", instances + 3) + stem + pack("<I", instances + 6)
    role_one = pack("<I", 1)
    first_alias, cap_alias, fillet_alias, cut_alias, pattern_alias = {
        1: (0x80CC + rebase, 0x80AE + rebase, 0x80CF + rebase, 0x80AB + rebase, 0x80A6),
        0: (0x80C9, 0x80AB, 0x80CC, 0x80A6, 0x80E1),
        -1: (0x80D0, 0x80A6, 0x80D3, 0x80AE, 0x80E8),
    }[occurrence_role]
    first_cap = _surface(first_alias, epochs, 32, epochs.cap) + role_one
    cap = _surface(cap_alias, epochs, 32, epochs.cap) + role_one + bytes(4)
    fillet = _surface(fillet_alias, epochs, 50, epochs.fillet) + role_one
    cut = _surface(cut_alias, epochs, 40, epochs.cut) + pack("<IiI", 1, -1, 0)
    pattern = _surface(pattern_alias, epochs, 47, epochs.pattern)
    mirror = _surface(layout.mirror_alias, epochs, 48, epochs.mirror)
    edge = _edge_frame()
    tail = pack("<6xf6x", 58.)
    row_bodies = [first_cap + fillet * 3, cap + fillet * 3, cut + cap * 3]
    row_bodies.extend(pattern + cut + pack("<2I", copy, 0) + cap * 3 for copy in range(1, instances))
    rows = b"".join(edge + role + tail + stem + pack("<I", instances + 7 + index * 2)
                    for index, role in enumerate(row_bodies))
    final = edge + cap + (mirror + cut) * 3 + tail + pack("<6xI6x", 1)
    return head + rows + final


def emit_two_view_edge_roster(model_leaf, epochs):
    """Emit the measured three-instance Front/Top roster, including the extra cap row."""
    model = PureWindowsPath(model_leaf)
    if (model.name != model_leaf or model.suffix.casefold() != ".sldprt"
            or not model.stem or "$$" in model.stem):
        raise ValueError("Expected an adjacent native part for the two-view edge roster")
    stem = _wide(model.stem.lower())
    head = _wide(model.stem + "$$0") + pack("<I", 7) + stem + pack("<I", 9)
    owner_words = (0x80B4, 0x8038, 59, 60)

    def surface(alias, feature, epoch):
        return _surface(alias, epochs, feature, epoch, owner_words=owner_words)

    upper_cap = surface(0x80D9, 32, epochs.cap) + pack("<I", 1)
    cap = surface(0x80BB, 32, epochs.cap) + pack("<2I", 1, 0)
    opposite_cap = surface(0x80BB, 32, epochs.cap) + bytes(8)
    fillet = surface(0x80DC, 50, epochs.fillet) + pack("<I", 1)
    cut = surface(0x80B8, 40, epochs.cut) + pack("<IiI", 1, -1, 0)
    pattern = surface(0x80B2, 47, epochs.pattern)
    mirror = surface(0x810E, 48, epochs.mirror)
    edge = _edge_frame(0x80B0)
    tail = pack("<6xf6x", 58.)
    records = (
        (10, upper_cap + fillet * 3),
        (11, cap + fillet * 3),
        (12, upper_cap + opposite_cap * 3),
        (14, cut + cap * 3),
        (16, pattern + cut + pack("<2I", 1, 0) + cap * 3),
        (18, pattern + cut + pack("<2I", 2, 0) + cap * 3),
    )
    rows = b"".join(edge + row + tail + stem + pack("<I", index) for index, row in records)
    return head + rows + edge + cap + (mirror + cut) * 3 + tail + pack("<6xI6x", 1)
