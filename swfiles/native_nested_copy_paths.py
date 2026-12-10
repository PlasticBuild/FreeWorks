# SPDX-License-Identifier: LGPL-2.1-or-later
"""Relocate only the authenticated destination paths of a raw CopyDocument bundle."""

from pathlib import PureWindowsPath
from struct import error as StructError
from xml.etree.ElementTree import ParseError

from . import native_nested_copy_refs as refs


def _native_directory(value):
    directory = PureWindowsPath(value)
    refs.require(directory.is_absolute() and len(directory.drive) == 2
                 and directory.drive[0].isascii() and directory.drive[0].isalpha()
                 and directory.drive[1] == ":",
                 "Use an absolute Windows drive path for the published CopyDocument bundle")
    for piece in directory.parts[1:]:
        refs.require(piece == piece.rstrip(" .") and all(char.isprintable() and char not in ':<>|"?*' for char in piece)
                     and not PureWindowsPath(piece).is_reserved(), "Invalid CopyDocument destination directory")
    return directory


def _encode_destination(path):
    text = str(path)
    refs._path(text, allow_relative_leaf=True)
    raw = text.encode("utf-16-le")
    units = len(raw) // 2
    refs.require(0 < units < 255, "CopyDocument destination exceeds the compact UTF-16 path limit")
    return refs.PREFIX + bytes((units,)) + raw


def _replace_spans(payload, spans):
    pieces = []
    offset = 0
    for start, end, current, target in spans:
        pieces.append(payload[offset:start])
        pieces.append(payload[start:end] if current == target else _encode_destination(target))
        offset = end
    pieces.append(payload[offset:])
    return b"".join(pieces)


def _replace_ref(payload, targets, published):
    offset = 4
    spans = []
    for role, current in targets.items():
        _, start = refs._wide(payload, offset)
        _, end = refs._wide(payload, start)
        spans.append((start, end, current, published[role]))
        offset = end
    return _replace_spans(payload, spans)


def _replace_header(payload, rows, published):
    fields = refs._model_header_fields(payload, allow_relative_dependencies=True)
    spans = ((start, end, path, published[row.leaf]) for (path, start, end), row in zip(fields[:2], rows, strict=True))
    return _replace_spans(payload, spans)


def _validated_archive(archive, owner):
    refs.require(refs._owner(archive[refs.XML_ASSEMBLY]) == (owner, "ASSEMBLY"),
                 "Unexpected logical CopyDocument archive owner")
    rows, inlined = refs._direct(archive, owner)
    return rows, inlined, refs._reference_targets(archive, owner, rows)


def _relocate_archive(archive, owner, rows, targets, directory):
    published = {role: directory / current.name for role, current in targets.items()}
    replacements = {
        refs.REPLACE: _replace_ref(archive[refs.REPLACE], targets, published),
        refs.HEADER_COPY: _replace_header(archive[refs.HEADER_COPY], rows, published),
    }
    refs.require(refs._reference_targets({**archive, **replacements}, owner, rows) == published,
                 "Retargeted CopyDocument path carriers failed exact readback")
    return {name: payload for name, payload in replacements.items() if payload != archive[name]}


def relocate_copy_streams(carrier, child, target_directory=None):
    """Return expanded-stream replacements for the carrier and child, respectively.

    Use bare sibling destinations by default. To retain absolute Windows paths, pass the
    final published directory. Physical leaves and their counted titles always stay unchanged.
    Preserve both part archives and every unlisted stream. This function does no file I/O.
    """
    directory = PureWindowsPath() if target_directory is None else _native_directory(target_directory)
    try:
        carrier_rows, inlined, carrier_targets = _validated_archive(carrier, refs.CARRIER)
        child_rows, _, child_targets = _validated_archive(child, refs.INNER)
        refs.require(inlined == child_rows and carrier_targets[refs.FIXED] == child_targets[refs.FIXED],
                     "CopyDocument carrier and child disagree on the shared physical destination")
        carrier_mates = carrier[refs.native_mates.MATES_STREAM]
        refs.require(len(carrier_mates) == 6 and carrier_mates[4:] == bytes(2),
                     "Unexpected native mates on the CopyDocument carrier")
        refs._child_mates(child, child_rows)
        return (_relocate_archive(carrier, refs.CARRIER, carrier_rows, carrier_targets, directory),
                _relocate_archive(child, refs.INNER, child_rows, child_targets, directory))
    except (KeyError, IndexError, ParseError, StructError) as error:
        raise ValueError("Incomplete or malformed native CopyDocument stream framing") from error
