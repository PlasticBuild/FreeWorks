# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and write compact history for the measured native revolve return."""

from math import hypot, isclose, pi, radians, sin, tau
from struct import error as StructError, pack, unpack_from
from xml.etree.ElementTree import ParseError

from . import native_inverse_revolve_history as inverse


HISTORY = inverse.HISTORY
history = inverse.history
COMPACT_BOX_SIZE = 413
RETURNED_OWNER_FLAGS = b"\x00\x08" + bytes(16)
RETURNED_MARK = 16
RETURNED_AXIS_REVISION = 151
RETURNED_PRODUCER = (31, 1795908433)
OWNER_MARKS = {bytes(18): 11, RETURNED_OWNER_FLAGS: RETURNED_MARK}
FULL_GROUPS = ((0xD6, 0xDE, 0, 0xE0), (0xE3, 0xE5, 0, 0xE7))
PARTIAL_GROUPS = ((0xD6, 0xDF, 0xE1, 0xE3, 0xE5, 0xE7), (0xEA, 0xEC, 0xEE, 0xF0, 0xF2, 0xF4))


def _groups(slots, words):
    return b"".join(pack("<H", 0x80D3) + history._face_header(slots)
                   + pack(f"<{len(row)}H", *row) + history._face_end() for row in words)


def _owner_flags(owner_record):
    # The owner ends with its configuration string and sixteen zero bytes.
    tail = len(history._wide("Default")) + 16
    return owner_record[-tail - 18:-tail]


def _compact_box(full, geometry, mark):
    tail = (geometry + full[278:286] + pack("<I", 1) + full[286:310]
            + pack("<I", mark) + full[314:])
    return (history._decl(history.BOX) + geometry + full[60:68] + pack("<I", 1) + full[68:96]
            + _groups(7, PARTIAL_GROUPS) + pack("<3H", 0, 1, 0x80F6) + tail)


def _full_box(compact, owner_record):
    require = history.require
    require(len(compact) == COMPACT_BOX_SIZE and compact[:24] == history._decl(history.BOX),
            "Unexpected later partial bounds declaration")
    kind, x, y, z, diagonal = unpack_from("<I4d", compact, 24)
    require(kind == 1 and -.0045 <= z <= 0.
            and all(isclose(a, b, rel_tol=0., abs_tol=2e-14) for a, b in (
                (x, 0.), (y, .005), (diagonal, 2 * hypot(.009, y, z + .009))))
            and compact[24:60] == compact[254:290],
            "The later partial history lacks its two measured cached bounds")
    mark = OWNER_MARKS.get(_owner_flags(owner_record))
    require(mark is not None and unpack_from("<I", compact, 326) == (mark,),
            "Unexpected later partial history epoch for its typed owner record")
    full_geometry = pack("<I4d", 1, 0., y, 0., 2 * hypot(.009, y, .009))
    full_tail = full_geometry + compact[290:298] + compact[302:326] + pack("<I", 7) + compact[330:]
    full = (history._decl(history.BOX) + full_geometry + compact[60:68] + compact[72:100]
            + _groups(5, FULL_GROUPS) + pack("<3H", 0, 1, 0x80E9) + full_tail)
    require(compact == _compact_box(full, compact[24:60], mark),
            "Unexpected compact face-reference roles or later partial epoch")
    return full


def inspect_compact_history(raw):
    """Return the typed partial owner, sweep and layout for the measured compact record width."""
    sweep = history.inspect_turn(raw)
    history.require(pi < sweep.radians < 1.5 * pi and sweep.feature_name == "Revolve1",
                    "Expected the measured later partial-turn source")
    declarations = history.read_classes(raw)
    anchors = (history.CHOOSER, history.BOX, history.AXIS, history.OWNER, history.CAP, history.WALL)
    positions = [[index for index, kind in declarations if kind == label] for label in anchors]
    history.require(all(len(items) == 1 for items in positions), "Ambiguous later partial history classes")
    chooser, box, axis, owner_at, cap_at, wall_at = (items[0] for items in positions)
    history.require(chooser == 8725 and chooser < cap_at < owner_at < wall_at < box
                    and axis - box == COMPACT_BOX_SIZE and sweep.end_spec - axis == 280,
                    "Unexpected later partial history order")
    path, title, owner = history._read_owner(raw, owner_at)
    feature_id, stamp, cap, reserved = unpack_from("<4I", raw, owner_at + len(owner))
    producer = feature_id, stamp
    history.require(feature_id == sweep.feature_id and stamp > 0 and (cap, reserved) == (0, 0)
                    and raw[chooser:box] == history._partial_chooser(owner, producer),
                    "The later partial chooser disagrees with the owning revolve")
    return inverse.PartialHistory(sweep, chooser, box, axis, path, title, owner, producer)


def _require_returned_lineage(raw, opening):
    history.require(_owner_flags(opening.owner_record) == RETURNED_OWNER_FLAGS
                    and opening.producer == RETURNED_PRODUCER
                    and unpack_from("<I", raw, opening.axis + 163) == (RETURNED_AXIS_REVISION,),
                    "The revolve owner, producer or axis revision differs from the measured native return")


def qualify_returned_full_history(streams):
    """Validate a restored full-turn history and return its typed owner and sweep."""
    try:
        raw = streams[HISTORY]
        opening = history.inspect_full_history(raw)
        _require_returned_lineage(raw, opening)
        inverse._qualify_index(streams, opening)
        history.require(not history.transition_parameter_streams(streams, opening.sweep, 360.),
                        "The restored full-turn annotations disagree with its sweep")
        return opening
    except (KeyError, IndexError, ParseError, StructError) as error:
        raise ValueError("Incomplete or malformed restored full-turn history") from error


def transition_compact_history(raw, parameters_history, opening_full_history, target_degrees):
    """Serialize the later 413-byte partial bounds and chooser for a verified full history."""
    opening = opening_full_history
    history.require(opening == history.inspect_full_history(raw), "The full-turn history does not match its typed owner")
    _require_returned_lineage(raw, opening)
    angle = radians(target_degrees)
    history.require(pi < angle < 1.5 * pi, "Choose a compact partial sweep between 180 and 270 degrees")
    end = opening.sweep.end_spec
    history.require(parameters_history[:end] == raw[:end]
                    and history.inspect_turn(parameters_history) == history.Sweep(
                        end, opening.sweep.feature_id, opening.sweep.feature_name, angle),
                    "The precomputed partial parameters disagree with the typed full-turn history")

    full_box = raw[opening.box:opening.axis]
    y, = unpack_from("<d", full_box, 36)
    zmax = -.009 * sin(angle)
    zcenter, zhalf = (zmax - .009) / 2, (zmax + .009) / 2
    geometry = pack("<I4d", 1, 0., y, zcenter, 2 * hypot(.009, y, zhalf))
    chooser = history._partial_chooser(opening.owner_record, opening.producer)
    box = _compact_box(full_box, geometry, RETURNED_MARK)
    result = raw[:opening.chooser] + chooser + box + raw[opening.axis:end] + parameters_history[end:]

    written = inspect_compact_history(result)
    _require_returned_lineage(result, written)
    history.require(written.sweep.radians == angle and written.owner_record == opening.owner_record
                    and _full_box(box, opening.owner_record) == full_box,
                    "The written compact history lost its owner, sweep or full-turn bounds on readback")
    return result


def forward_returned_metadata(streams, target_degrees):
    """Return expanded history, PMI and Keywords for a restored later full turn."""
    opening = qualify_returned_full_history(streams)
    try:
        edits = history.transition_parameter_streams(streams, opening.sweep, target_degrees)
        history.require(bool(edits), "Choose a partial sweep for the restored full turn")
        edits[HISTORY] = transition_compact_history(streams[HISTORY], edits[HISTORY], opening, target_degrees)
        written = inspect_compact_history(edits[HISTORY])
        history.require(not history.transition_parameter_streams({**streams, **edits}, written.sweep, target_degrees),
                        "The written compact annotations disagree with the partial sweep")
        return edits
    except (KeyError, IndexError, ParseError, StructError) as error:
        raise ValueError("Incomplete or malformed compact partial-turn history") from error


def inverse_stock_later_metadata(streams):
    """Return the three qualified full-turn history/annotation replacements, without file I/O."""
    try:
        raw = streams[HISTORY]
        opening = inspect_compact_history(raw)
        inverse._qualify_index(streams, opening)
        edits = history.transition_parameter_streams(streams, opening.sweep, 360.)
        end = opening.sweep.end_spec
        edits[HISTORY] = (raw[:opening.chooser] + inverse._full_chooser(opening)
                          + _full_box(raw[opening.box:opening.axis], opening.owner_record)
                          + raw[opening.axis:end] + edits[HISTORY][end:])
        closed = history.inspect_full_history(edits[HISTORY])
        history.require(closed.sweep.radians == tau and closed.producer == opening.producer
                        and closed.owner_record == opening.owner_record, "Restored later history lost its full-turn owner")
        history.require(not history.transition_parameter_streams({**streams, **edits}, closed.sweep, 360.),
                        "Restored later partial annotations failed readback")
        return edits
    except (KeyError, IndexError, ParseError, StructError) as error:
        raise ValueError("Incomplete or malformed later partial revolve history") from error
