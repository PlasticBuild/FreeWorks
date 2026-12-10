# SPDX-License-Identifier: LGPL-2.1-or-later
"""Relabel the four authored corner-pocket features and their native dimension owners."""
from struct import pack
from xml.etree.ElementTree import fromstring

from .native_body_position import HISTORY, KEYWORDS, require
from .native_counterbore_pmi import PMI
from .native_grid_labels import DOCUMENT_CONTENTS, MODEL_HEADER, _wide, _msgpack, _rewrite_hash
from .sldtree.archive import read_names, read_scalars


FEATURES = {26: "Stock outline", 34: "Two-sided stock", 35: "Pocket outline", 44: "Dual-depth machining"}
DIMENSIONS = {26: {27: "Width", 28: "Height"}, 34: {29: "D1", 30: "D2"},
              35: {36: "Width", 37: "Height"}, 44: {39: "D1", 40: "D2"}}


def _replace(data, changes):
    for start, old, new in sorted(changes, reverse=True):
        require(data.startswith(old, start), "The native feature name record changed layout")
        data = data[:start] + new + data[start + len(old):]
    return data


def _located(data, before, after):
    require(data.count(before) == 1, "The native feature label has an ambiguous owner")
    return data.index(before), before, after


def _names(values):
    require(all(v and v == v.strip() and v.isprintable() and "@" not in v and len(v.encode("utf-8")) <= 120
                for v in values) and len(set(v.casefold() for v in values)) == len(values),
            "Choose distinct native names without control characters or @")


def apply_labels(streams, labels, dimensions, xml_stream):
    _names(labels.values())
    history = streams[HISTORY]
    names = read_names(history)
    names_at = {n.offset: n for n in names}
    scalars = {r.object_id: names_at[r.name_offset] for r in read_scalars(history, names, sw_version=17000)}
    history_edits, header_edits, pmi_edits = [], [], {}
    header = streams[MODEL_HEADER]
    keywords = streams[KEYWORDS]
    document = fromstring(keywords[keywords.index(b"<?xml "):])
    for owner, original in FEATURES.items():
        label = labels[owner]
        node, = [n for n in document if n.get("id") == str(owner) and n.get("Name") == original]
        if original != label:
            row, = [n for n in names if n.object_id == owner and n.value == original]
            history_edits.append((row.offset + 2, _wide(original), _wide(label)))
            prefix = pack("<I", owner)
            header_edits.append(_located(header, prefix + _wide(original), prefix + _wide(label)))
            node.set("Name", label)
        updated = {old: dimensions.get(identifier, old) for identifier, old in DIMENSIONS[owner].items()}
        _names(updated.values())
        for identifier, old in DIMENSIONS[owner].items():
            new = updated[old]
            require(scalars[identifier].value == old, "The native scalar owner changed")
            if old != new:
                history_edits.append((scalars[identifier].offset + 2, _wide(old), _wide(new)))
            if old != new or label != original:
                pmi_edits[b"\xa7cadText" + _msgpack(old + "@" + original)] = b"\xa7cadText" + _msgpack(new + "@" + label)
        for dim in node.findall("Dimension"):
            dim.set("Name", updated[dim.get("Name")])
    if header_edits or history_edits:
        streams[HISTORY] = _replace(history, history_edits)
        streams[MODEL_HEADER] = _replace(header, header_edits)
        streams[KEYWORDS] = xml_stream(document, keywords[:1])
        streams[PMI] = _rewrite_hash(streams[PMI], pmi_edits)
    if labels[44] != FEATURES[44]:
        contents = streams[DOCUMENT_CONTENTS]
        streams[DOCUMENT_CONTENTS] = _replace(contents, [_located(contents, _wide(FEATURES[44]), _wide(labels[44]))])
