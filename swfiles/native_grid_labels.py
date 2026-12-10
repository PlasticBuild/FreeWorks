# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rename archive records in the measured native grid part by feature ID."""

import re
from struct import pack
from xml.sax.saxutils import escape

from .native_counterbore_pmi import PMI, caption_string
from .native_patterned_pmi import PAGE_SIZE, _database, read_hash_rows as _hash_rows
from .native_supporting_formats.iso_pipe_profile import require
from .sldtree.archive import read_names
from .sldtree.linear_grid import feature_records


HISTORY = "Contents/Config-0-ResolvedFeatures"
KEYWORDS = "swXmlContents/KeyWords"
LIGHTWEIGHT = "Contents/Config-0-LWDATA"
MODEL_HEADER = "Contents/Config-0-ModelHeader"
DOCUMENT_CONTENTS = "SwDocContentMgr/SwDocContentMgrInfo"
EXPERIENCE = "Contents/3DExperienceExchange2"
DIMENSIONS = {25: (1, 2), 33: (1,), 47: (1, 2, 3, 4, 5, 6), 49: (1,), 56: (1,)}
_WIDE = bytes.fromhex("ff fe ff")
_CAD_CAPTION = b"\xa7cadText"


def _wide(label):
    text = label.encode("utf-16-le")
    units = len(text) // 2
    require(0 < units <= 128, "Choose a native feature name with 1 to 128 UTF-16 characters")
    return _WIDE + bytes((units,)) + text


def _msgpack(text):
    return caption_string(text.encode())


def _xml(label):
    return escape(label, {'"': "&quot;"}).encode()


def _replace_record(data, before, after):
    require(data.count(before) == 1, "Expected exactly one native record for the renamed feature")
    return data.replace(before, after)


def _rewrite_hash(payload, substitutions):
    rows = _hash_rows(payload)
    applied = set()
    updated = []
    for key, data in rows:
        edits = [(before, after) for before, after in substitutions.items() if before in data]
        for before, after in edits:
            require(before not in applied, "The renamed annotation appears more than once")
            applied.add(before)
            data = _replace_record(data, before, after)
        updated.append((key, data))
    require(applied == substitutions.keys(), "The renamed feature annotation is missing")
    result = payload[:PAGE_SIZE * 2] + _database(reversed(updated))[PAGE_SIZE * 2:]
    require(_hash_rows(result) == updated, "The native annotation rewrite could not be verified")
    return result


def rename_streams(streams, changes, target):
    """Return replacements for all measured copies of the changed feature labels."""
    history = streams[HISTORY]
    owners = feature_records(read_names(history))
    changed = {key: (owners[key].value, label) for key, label in target.items() if owners[key].value != label}
    if not changed:
        return changes
    labels = [target.get(key, item.value) for key, item in owners.items()]
    require(len({label.casefold() for label in labels}) == len(labels), "Choose unique native feature names")
    require(all(label == label.strip() and not any(ch in label for ch in "@\x00\r\n\t") for label in labels),
            "Choose feature names with no leading or trailing whitespace, control characters, or @")
    result = dict(changes)
    payload = streams | changes
    edited = payload[HISTORY]
    current = feature_records(read_names(edited))
    for key, record in reversed(tuple(current.items())):
        if key in changed:
            old, new = changed[key]
            offset = record.offset + 2
            previous = _wide(old)
            require(edited.startswith(previous, offset), "The original native feature name record changed")
            edited = edited[:offset] + _wide(new) + edited[offset + len(previous):]
    require({key: record.value for key, record in feature_records(read_names(edited)).items()}
            == dict(zip(owners, labels)), "The native feature name rewrite did not read back")
    result[HISTORY] = edited
    keyword = payload[KEYWORDS]
    for key, (old, new) in changed.items():
        anchor = rb'id="%d" Name="' % key
        keyword = _replace_record(keyword, anchor + _xml(old) + b'"', anchor + _xml(new) + b'"')
    result[KEYWORDS] = keyword
    for stream in ("Header2", MODEL_HEADER):
        header = payload[stream]
        for key, (old, new) in changed.items():
            anchor = pack("<I", key)
            header = _replace_record(header, anchor + _wide(old), anchor + _wide(new))
        result[stream] = header
    if 49 in changed:
        old, new = changed[49]
        anchor = "Plane_c".encode("utf-16-le")
        result[LIGHTWEIGHT] = _replace_record(payload[LIGHTWEIGHT], anchor + _wide(old), anchor + _wide(new))
        result[EXPERIENCE] = _rewrite_hash(payload[EXPERIENCE], {
            key + _msgpack(old): key + _msgpack(new) for key in (b"\xabdescription", b"\xa4name")
        })
    if 57 in changed:
        old, new = changed[57]
        anchor = pack("<I", 105)
        result[DOCUMENT_CONTENTS] = _replace_record(payload[DOCUMENT_CONTENTS], anchor + _wide(old),
                                                    anchor + _wide(new))
    pmi = {
        _CAD_CAPTION + _msgpack(f"D{number}@{old}"): _CAD_CAPTION + _msgpack(f"D{number}@{new}")
        for key, (old, new) in changed.items() for number in DIMENSIONS.get(key, ())
    }
    if pmi:
        result[PMI] = _rewrite_hash(payload[PMI], pmi)
    return result
