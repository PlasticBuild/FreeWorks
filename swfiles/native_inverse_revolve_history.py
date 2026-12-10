# SPDX-License-Identifier: LGPL-2.1-or-later
"""Restore the measured rounded partial revolve's original full-turn history."""

from dataclasses import dataclass
from math import hypot, isclose, pi, tau
from struct import error as StructError, pack, unpack_from
from xml.etree.ElementTree import ParseError

from . import native_full_revolve_history as history
from .native_full_revolve_records import _qualify_index


HISTORY = history.HISTORY
PMI = history.PMI
KEYWORDS = history.KEYWORDS
PARTIAL_BOUNDS_WIDTH = 509
FULL_BACKUP_POSITION = 352


@dataclass(frozen=True)
class PartialHistory:
    sweep: history.Sweep
    chooser: int
    box: int
    axis: int
    owner_path: str
    owner_title: str
    owner_record: bytes
    producer: tuple[int, int]


def _partial_history(raw):
    sweep = history.inspect_turn(raw)
    history.require(pi < sweep.radians < 1.5 * pi and sweep.feature_name == "Revolve1",
                    "Expected the measured partial-turn source")
    declarations = history.read_classes(raw)
    required = (history.CHOOSER, history.BOX, history.AXIS, history.OWNER, history.CAP, history.WALL)
    locations = {name: [offset for offset, kind in declarations if kind == name] for name in required}
    history.require(all(len(offsets) == 1 for offsets in locations.values()),
                    "Ambiguous partial-turn history declarations")
    chooser, box, axis, owner_at, cap_at, wall_at = (locations[name][0] for name in required)
    history.require(chooser == 8725 and chooser < cap_at < owner_at < wall_at < box
                    and axis - box == PARTIAL_BOUNDS_WIDTH and sweep.end_spec - axis == 280,
                    "The partial source lacks the measured history layout and prior full-bound backup")
    path, title, owner = history._read_owner(raw, owner_at)
    feature, stamp, cap, reserved = unpack_from("<4I", raw, owner_at + len(owner))
    producer = feature, stamp
    history.require(feature == sweep.feature_id and stamp > 0 and (cap, reserved) == (0, 0)
                    and raw[chooser:box] == history._partial_chooser(owner, producer),
                    "The measured partial chooser and its owning revolve disagree")
    return PartialHistory(sweep, chooser, box, axis, path, title, owner, producer)


def _full_chooser(opening):
    decl = history._decl
    first = (decl(history.FACE) + history._face_header(5, 0x43F) + decl(history.WALL) + bytes(2) + decl("moFR_c")
             + opening.owner_record + pack("<3I", *opening.producer, 5)
             + history._inline_reference(4, opening.producer, 0x80D5) + bytes(2)
             + history._inline_reference(6, opening.producer, 0x80D5))
    second = (pack("<H", 0x80D3) + history._face_header(5, 0x448)
              + history._wall_group((4, 5, 3), opening.producer, 0x80D5))
    return decl(history.CHOOSER) + pack("<H", 2) + first + history._face_end() + second + history._face_end() + pack("<2H", 0, 1)


def _full_bounds_history(partial, producer):
    history.require(len(partial) == PARTIAL_BOUNDS_WIDTH and partial[:24] == history._decl(history.BOX),
                    "Unexpected partial history bounds record")
    kind, x, y, z, diagonal = unpack_from("<I4d", partial, 24)
    # This leading envelope can describe the previous partial edit. The stored full
    # backup is authoritative for the inverse and structured readback checks it below.
    history.require(kind == 1 and -.0045 <= z <= 0. and isclose(x, 0., rel_tol=0., abs_tol=2e-14)
                    and isclose(y, .005, rel_tol=0., abs_tol=2e-14)
                    and isclose(diagonal, 2 * hypot(.009, y, z + .009), rel_tol=0., abs_tol=2e-14),
                    "Invalid cached partial revolve extent")
    compact_slots = ((0x00D6, 0x00DE, 0, 0x00E0), (0x00E3, 0x00E5, 0, 0x00E7))
    groups = b"".join(pack("<H", 0x80D3) + history._face_header(5) + pack("<4H", *slots) + history._face_end()
                      for slots in compact_slots)
    # The later bounds object identifies the class by a two-byte alias and retains
    # the original full bounds in its payload.
    backup = FULL_BACKUP_POSITION + 2
    full_tail = partial[backup:422] + pack("<I", 7) + partial[426:]
    full = (history._decl(history.BOX) + partial[backup:backup + 36] + partial[60:68] + partial[72:100]
            + groups + pack("<3H", 0, 1, 0x80E9) + full_tail)
    regenerated = history._partial_box(full, producer, 220.)
    history.require(len(full) == 397 and regenerated[:28] == partial[:28] and regenerated[60:] == partial[60:],
                    "The partial history no longer retains the original full-bound reference records")
    return full


def inverse_metadata(streams):
    """Return the expanded full-turn history, PMI and Keywords for the qualified layout.

    The caller owns the outer bounds and primary Parasolid replacements. Other streams
    are left with the input context. This function uses only the supplied expanded bytes.
    """
    try:
        raw = streams[HISTORY]
        opening = _partial_history(raw)
        _qualify_index(streams, opening)
        converted = history.transition_parameter_streams(streams, opening.sweep, 360.)
        tail = opening.sweep.end_spec
        restored = (raw[:opening.chooser] + _full_chooser(opening)
                    + _full_bounds_history(raw[opening.box:opening.axis], opening.producer)
                    + raw[opening.axis:tail] + converted[HISTORY][tail:])
        verified = history.inspect_full_history(restored)
        history.require(verified.sweep.radians == tau and verified.producer == opening.producer
                        and verified.owner_record == opening.owner_record,
                        "The restored full-turn history lost its owning feature or axis")
        result = {**converted, HISTORY: restored}
        history.require(not history.transition_parameter_streams({**streams, **result}, verified.sweep, 360.),
                        "The restored full-turn annotations failed readback")
        return result
    except (KeyError, IndexError, ParseError, StructError) as error:
        raise ValueError("Incomplete or malformed partial-to-full revolve history") from error
