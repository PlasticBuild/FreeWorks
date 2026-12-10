# SPDX-License-Identifier: LGPL-2.1-or-later
"""Bind authored obround feature and dimension labels to their native persistent owners."""
from struct import pack
from xml.etree.ElementTree import fromstring, tostring

from .native_body_position import HISTORY, KEYWORDS, PARTITION, require
from .native_corner_mirror_depth import _face_paths
from .native_corner_mirror_labels import history_labels
from .native_corner_pattern_pitch_geometry import _decoded
from .native_corner_pocket_labels import _located, _names, _replace
from .native_corner_replay_input import _keys, _name
from .native_counterbore_pmi import PMI, caption_offset
from .native_grid_labels import DOCUMENT_CONTENTS, MODEL_HEADER, _msgpack, _rewrite_hash, _wide
from .native_mirror_body_names import set_active_name
from .native_obround_bore_geometry import stages
from .native_patterned_pmi import read_hash_rows
from .native_patterned_cut_radius_rollback import frame
from .sldtree.archive import read_names, read_scalars
from .sw2fc import xt


_OWNERS = {26: (27, 28, 29), 35: (30,)}
_EDITABLE = {26, 27, 28, 29, 35}
_ANNOTATIONS = {27:(10,b"Linear",b"<DIM>"), 28:(11,b"Radial",b"R<DIM>"),
                29:(12,b"Diameter",b"<MOD-DIAM><DIM>"), 30:(0,b"Linear",b"<DIM>")}


def _name_rows(history, *, pocket=False):
    names = read_names(history)
    bounds = [row for row in names if row.object_id is not None]
    rows = {row.object_id: row for row in bounds if row.object_id in _OWNERS}
    expected = [26,35,36,44] if pocket else [26,35]
    require(len(rows) == 2 and [row.object_id for row in bounds[-len(expected):]] == expected,
            "The obround feature roster has changed")
    scalars = read_scalars(history, names, sw_version=17000)
    by_offset = {row.offset:row for row in names}
    for owner, members in _OWNERS.items():
        lower = rows[owner].offset
        upper = rows[35].offset if owner == 26 else (bounds[-2].offset if pocket else len(history))
        selected = [s for s in scalars if lower < s.name_offset < upper and not s.retired]
        require(len(selected) == len(members) and {s.object_id for s in selected} == set(members),
                "The obround driving parameters no longer match their original owners")
        rows.update({s.object_id:by_offset[s.name_offset] for s in selected})
    require(rows[30].value == "D1", "Expected the original blind Pad driver")
    return rows


def _body_label(partition, old, new):
    graph, tail, delta = _decoded(partition)
    active, before_pad, before_sketch = stages(graph, delta)
    require(all(n.type != 98 for s in (before_pad, before_sketch) for n in s.values()),
            "Unexpected retained native body names before this Pad")
    keys = _keys(active)
    names = [n for n in active.values() if n.type == 98]
    require(len(names) == 1 and keys[names[0].index] == (98, 176, 0) and _name(names[0]) == old,
            "The active name is not this obround's implicit Pad body name")
    name = names[0]
    attributes = [n for n in active.values() if n.type == 81 and n["fields"] == [name.index, 0]]
    bodies = [n for n in active.values() if n.type == 12]
    require(len(attributes) == len(bodies) == 1 and attributes[0]["owner"] == bodies[0].index and
            keys[attributes[0]["definition"]] == (80, "SWIMPLICITBODYNAME_ID_U"),
            "The body name attribute is not attached to the original native solid")
    paths = _face_paths(active)
    require(len(paths) == 7 and all(len(group) == 1 and group[0][:2] in ([40, 35], [74, 35])
                                    for group in paths.values()), "An obround face belongs to another feature")
    if old == new:
        return partition
    set_active_name(graph, name.index, expected=old, name=new)
    return frame(graph.encode(xt)) + tail


def relabel_obround(streams, labels, *, pocket=False):
    """Name the original sketch, Pad and dimensions. A Pocket already owns its named rollback Pad."""
    require(set(labels) == _EDITABLE and all(isinstance(v, str) for v in labels.values()),
            "The original sketch, Pad, span, end radius and hole diameter must be named")
    _names([labels[26], labels[35]])
    _names([labels[n] for n in _OWNERS[26]])
    reserved = {r.value.casefold() for r in read_names(streams[HISTORY])
                if r.object_id is not None and r.object_id not in _OWNERS}
    require(all(labels[n].casefold() not in reserved for n in _OWNERS),
            "An obround feature name collides with another native tree item")
    rows = _name_rows(streams[HISTORY],pocket=pocket)
    old = {key:r.value for key, r in rows.items()}
    target = {**labels, 30:"D1"}
    require(len(read_hash_rows(streams[PMI])) == (6 if pocket else 4), "Unexpected native obround annotations")
    require(streams[MODEL_HEADER] == streams["Header2"], "The two native feature headers disagree")
    require(DOCUMENT_CONTENTS not in streams, "The fresh obround envelope cannot contain saved body metadata")
    header = streams[MODEL_HEADER]
    header_edits = []
    xml = streams[KEYWORDS]
    pos = xml.index(b"<?xml ")
    root = fromstring(xml[pos:])
    substitutions = {}
    for owner, dimensions in _OWNERS.items():
        entry = [item for item in root if item.get("id") == str(owner)]
        tag = "Sketch" if owner == 26 else "Extrusion"
        require(len(entry) == 1 and entry[0].tag == tag and entry[0].get("Name") == old[owner],
                "The native search index refers to a different feature")
        entry = entry[0]
        entry.set("Name", target[owner])
        nodes = entry.findall("Dimension")
        require(len(nodes) == len(dimensions) and {n.get("Name") for n in nodes} == {old[d] for d in dimensions},
                "The obround search index disagrees with its native dimensions")
        mapping = {old[d]:target[d] for d in dimensions}
        for node in nodes:
            node.set("Name", mapping[node.get("Name")])
        prefix = pack("<I", owner)
        header_edits.append(_located(header, prefix+_wide(old[owner]), prefix+_wide(target[owner])))
        for d in dimensions:
            obj, subtype, display = _ANNOTATIONS[d]
            bare = f"<objID={obj}>".encode("ascii")
            caption_offset(streams[PMI], (old[d]+"@"+old[owner]).encode(), display, subtype,
                           dimension_type=int(d == 30), object_id=obj, reference_owner=bare)
            before = b"\xa7cadText" + _msgpack(old[d]+"@"+old[owner])
            after = b"\xa7cadText" + _msgpack(target[d]+"@"+target[owner])
            substitutions[before] = after
    changes = dict(streams)
    changes[HISTORY] = history_labels(streams[HISTORY], rows, target)
    changes["Header2"] = changes[MODEL_HEADER] = _replace(header, header_edits)
    changes[PMI] = _rewrite_hash(streams[PMI], substitutions)
    changes[KEYWORDS] = xml[:xml.index(b"?>", pos)+2] + b"\r\n" + tostring(root, encoding="utf-8") + b"\r\n"
    if not pocket:
        changes[PARTITION] = _body_label(streams[PARTITION], old[35], target[35])
    require({key:r.value for key, r in _name_rows(changes[HISTORY],pocket=pocket).items()} == target,
            "The renamed native obround failed its owner-bound history readback")
    return changes
