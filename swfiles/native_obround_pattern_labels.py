# SPDX-License-Identifier: LGPL-2.1-or-later
"""Name the existing, owned records of a freshly authored curved Pocket pattern."""
from struct import pack
from xml.etree.ElementTree import fromstring, tostring

from .native_body_position import HEADER, HISTORY, KEYWORDS, PARTITION, require
from .native_corner_mirror_labels import history_labels
from .native_corner_pocket_labels import _located, _names, _replace
from .native_counterbore_pmi import PMI, caption_string
from .native_grid_labels import DOCUMENT_CONTENTS, _wide
from .native_obround_pattern_indices import _inspect
from .native_obround_pattern_owners import relabel_solid_features
from .native_obround_pmi_identity import _ROW_HEAD, _string
from .native_obround_pocket_annotations import _pack
from .native_obround_pocket_parent import _embedded_face
from .sldtree.archive import read_names, read_scalars


_PREFIX_DIMENSIONS = {26:(27,28,29), 35:(30,), 36:(37,), 44:(39,)}


def _owned_names(history, owners):
    names = read_names(history)
    features = [n for n in names if n.object_id is not None]
    require(tuple(n.object_id for n in features[-len(owners):]) == owners,
            "The authored obround feature order changed")
    rows = {n.object_id:n for n in features[-len(owners):]}
    names_at = {n.offset:n for n in names}
    params = read_scalars(history, names, sw_version=17000)
    for owner, dimensions in _PREFIX_DIMENSIONS.items():
        start, stop = rows[owner].offset, rows[owners[owners.index(owner)+1]].offset
        attached = [r for r in params if start < r.name_offset < stop and not r.retired]
        require(len(attached) == len(dimensions) and {r.object_id for r in attached} == set(dimensions),
                "The sketch or feature no longer owns its original driving dimensions")
        rows.update((r.object_id,names_at[r.name_offset]) for r in attached)
    return rows, {n.value.casefold() for n in features[:-len(owners)]}


def relabel(streams, spec):
    parent, child = spec.parent, spec.pocket
    labels = {26:parent.sketch,27:parent.span,28:parent.end_radius,29:parent.bore,30:"D1",
              35:parent.pad,36:child.sketch_name,37:child.diameter_name,39:"D1",
              44:child.pocket_name,51:spec.pattern}
    if spec.mirror is not None:
        labels[52] = spec.mirror
    owners = (26,35,36,44,51,52) if spec.mirror is not None else (26,35,36,44,51)
    names, reserved = _owned_names(streams[HISTORY], owners)
    original = {key:r.value for key,r in names.items()}
    _names([labels[o] for o in owners])
    require(all(labels[o].casefold() not in reserved for o in owners), "A feature name collides with a native tree item")
    require(original[30] == original[39] == "D1", "Unsupported original Pad or Pocket driver")
    header = streams[HEADER]
    require(header == streams["Header2"], "The native headers disagree")
    _, _, annotations, _, _ = _inspect(streams)
    header_edits, captions = [], {}
    xml = streams[KEYWORDS]
    pos = xml.index(b"<?xml ")
    root = fromstring(xml[pos:])
    for owner in owners:
        entry, = [n for n in root if n.get("id") == str(owner)]
        require(entry.get("Name") == original[owner], "Feature label differs from its indexed owner")
        entry.set("Name", labels[owner])
        prefix = pack("<I",owner)
        if labels[owner] != original[owner]:
            header_edits.append(_located(header,prefix+_wide(original[owner]),prefix+_wide(labels[owner])))
        if owner == 51:
            dimensions = {f"D{i}":f"D{i}" for i in range(1,7)}
            indexed = {"D1","D3"}
        else:
            dimensions = {original[d]:labels[d] for d in _PREFIX_DIMENSIONS.get(owner,())}
            _names(list(dimensions.values()))
            indexed = set(dimensions)
        require({n.get("Name") for n in entry} == indexed and len(entry) == len(indexed),
                "The native dimension index and feature disagree")
        for node in entry:
            node.set("Name", dimensions[node.get("Name")])
        for old,new in dimensions.items():
            captions[(old+"@"+original[owner]).encode()] = (new+"@"+labels[owner]).encode()
    updated = []
    for key, row in annotations:
        old, end = _string(row,len(_ROW_HEAD))
        require(old in captions, "An annotation is missing or owned by another feature")
        new = captions.pop(old)
        updated.append((key, row if new == old else _ROW_HEAD + caption_string(new) + row[end:]))
    require(not captions, "An original named dimension is missing its annotation")
    result = dict(streams)
    result[PMI] = _pack(streams[PMI],updated)
    result[HEADER] = result["Header2"] = _replace(header,header_edits)
    result[KEYWORDS] = xml[:xml.index(b"?>",pos)+2] + b"\r\n" + tostring(root,encoding="utf-8") + b"\r\n"
    result[HISTORY] = history_labels(streams[HISTORY], names, labels)
    checked,_ = _owned_names(result[HISTORY], owners)
    require({key:r.value for key,r in checked.items()} == labels, "Unexpected renamed native feature or dimension")
    if labels[35] != original[35]:
        height = parent.depth_mm/1000
        result[HISTORY] = _embedded_face(result[HISTORY],checked[36].offset,checked[44].offset,height,height,
                                         tuple(v/1000 for v in parent.center_mm),parent.diameter_mm/2000,
                                         original[35],labels[35])
    solid_ids = tuple(o for o in owners if o not in (26,36))
    result[PARTITION] = relabel_solid_features(streams[PARTITION],count=len(owners),
                                             before={o:original[o] for o in solid_ids},
                                             after={o:labels[o] for o in solid_ids})
    if DOCUMENT_CONTENTS in result:
        before = pack("<III",1,1,98+len(owners))
        after = pack("<I",1) + _wide("Default")
        doc = result[DOCUMENT_CONTENTS]
        change = _located(doc,before+_wide(original[owners[-1]])+after,before+_wide(labels[owners[-1]])+after)
        result[DOCUMENT_CONTENTS] = _replace(doc,[change])
    _inspect(result)
    return result
