# SPDX-License-Identifier: LGPL-2.1-or-later
"""Change the measured native full-turn boss into an editable partial sweep."""

from hashlib import sha256
from math import isclose
from struct import unpack_from
from xml.etree.ElementTree import ParseError

from . import native_partial_revolve as partial
from . import native_revolve_inner_profile as inner_profile
from . import native_revolve_outer_profile as outline_profile
from .native_counterbore_write_records import tools
from .native_full_revolve_geometry import qualify_full_partition, write_full_to_partial_partition
from .native_full_revolve_records import _transition_bounds, qualify_full_metadata, transition_metadata
from .native_rebuild_full_geometry import FULL_BYTES as REBUILT_FULL_BYTES


MARKER = "FreeWorksNativeFullRevolve"
SOURCE_PIN = "FreeWorksNativeFullRevolveSource"


def rewrite(source_bytes, target_degrees):
    """Keep the measured native sketch and rebuild its solid at a new sweep angle."""
    codec, _ = tools()
    archive = codec["parse_archive"](source_bytes)
    streams = partial._part_streams(archive)
    partition = streams[partial.PARTITION]
    full_turn = isclose(target_degrees, 360., rel_tol=0., abs_tol=1e-10)
    if partial._primary_size(partition) == REBUILT_FULL_BYTES:
        replacements = _rebuilt_transition(streams, partition, target_degrees, full_turn)
        if not replacements:
            return source_bytes
    elif full_turn:
        qualify_full_metadata(streams)
        partial.require(qualify_full_partition(partition),
                        "The original full-turn body does not match the measured native shape")
        return source_bytes
    else:
        replacements = transition_metadata(streams, target_degrees)
        replacements[partial.PARTITION] = write_full_to_partial_partition(partition, target_degrees)
    result, _ = partial._rewrite_streams(codec, archive, streams, replacements)
    partial.require(partial.rewrite(result, target_degrees) == result,
                    "The generated native partial sweep failed typed readback")
    return result


def _rebuilt_transition(streams, partition, target_degrees, full_turn):
    from .native_rebuild_forward_geometry import qualify_native_127_full_partition, write_native_127_to_partial_partition
    from .native_stock_revolve_history import forward_returned_metadata, qualify_returned_full_history

    opening = qualify_returned_full_history(streams)
    axis_revision, = unpack_from("<I", streams[partial.HISTORY], opening.axis + 163)
    binding = {"producer": opening.producer, "axis_revision": axis_revision}
    if full_turn:
        qualify_full_metadata(streams)
        partial.require(qualify_native_127_full_partition(partition, **binding),
                        "The restored full body lost its native automation record or geometry")
        return {}
    metadata = forward_returned_metadata(streams, target_degrees)
    geometry = write_native_127_to_partial_partition(partition, target_degrees, **binding)
    return {**metadata, **_transition_bounds(streams, target_degrees), partial.PARTITION: geometry}


def remember(doc, body, source, tree):
    angle = partial._selected_angle(tree)
    if angle is None or not isclose(angle, 360., rel_tol=0., abs_tol=1e-10):
        return
    try:
        data = partial._read_source(source)
        state = partial._signature(body)
        partial.require(isclose(body.Tip.Angle.Value, 360., rel_tol=0., abs_tol=1e-9),
                        "The rebuilt full turn lost its driving angle")
        profile = inner_profile.remembered_signature(data, body, 360.)
        outline = outline_profile.remembered_signature(data, body)
        if profile is None and outline is None:
            partial.require(rewrite(data, 360.) == data, "The loaded full-turn source differs from its native records")
    except (AttributeError, IndexError, KeyError, OSError, TypeError, ValueError, ParseError):
        return
    doc.Meta = {**doc.Meta, MARKER: state, SOURCE_PIN: sha256(data).hexdigest()}
    if profile is not None:
        doc.Meta = {**doc.Meta, inner_profile.PROFILE_MARKER: profile}
    if outline is not None:
        doc.Meta = {**doc.Meta, outline_profile.PROFILE_MARKER: outline}


def write(doc, body, target):
    if (isclose(body.Tip.Angle.Value, 360., rel_tol=0., abs_tol=1e-9)
            and outline_profile.has_outer_profile_edit(doc, body, inner_profile.PROFILE_MARKER)):
        outline_profile.write(doc, body, target, SOURCE_PIN)
        return
    if inner_profile.has_profile_edit(doc, body, MARKER):
        inner_profile.write(doc, body, target, SOURCE_PIN)
        return
    partial._write(doc, body, target, MARKER, SOURCE_PIN, rewrite)
