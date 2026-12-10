# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add a face-supported circular Pocket to the measured native 2024 obround Pad."""
from functools import lru_cache
from hashlib import sha256
import json
from math import dist, isfinite
from struct import pack
import zlib

from .native_body_position import require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_corner_pocket_append import _patch
from .native_corner_pocket_journal import IMAGE_TYPES
from .native_corner_replay_input import _name
from .native_loft_author import TRIAL
from .native_mirror_body_names import _NameJournal, _words, set_active_name
from .native_obround_bore_geometry import rewrite_partition as resize_bore, stages
from .native_obround_hole_position_geometry import rewrite_partition as move_bore
from .native_obround_pad_geometry import _sweep_magnitude, rewrite_partition as resize_pad
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


_CANON_CENTER = (.010, 0.)
_CANON_DIAMETER = .006125
_CANON_HEIGHT = .01075
_CANON_PAD = "ObroundHolePad"
_CANON_POCKET = "BlindPocket"
_CANON_STAMP = 1796286781
_GEOMETRY = {
    29: ("pvec",), 30: ("pvec", "direction"), 31: ("centre", "normal", "x_axis", "radius"),
    50: ("pvec", "normal", "x_axis"), 51: ("pvec", "axis", "x_axis", "radius"),
}
_NEW_SUPPORT = {(51,217), (50,219), (31,220), (31,221)}


class _CurvedPocketJournal(_NameJournal):
    image_types = IMAGE_TYPES | {31, 51}

    def __init__(self, raw, graph, count=4):
        self.geometry_spans = {}
        super().__init__(raw, graph, count)

    def image(self):
        node = super().image()
        if node.type in _GEOMETRY:
            fields = self.image_bytes[node]
            start = self.reader.p - sum(len(data) for _,data in fields)
            for name,data in fields:
                if name in _GEOMETRY[node.type]:
                    self.geometry_spans[node,name] = start, start + len(data)
                start += len(data)
        return node


_LAYOUTS = {
    ("75d56bcef7bb40e678088071bda6afcff25b814a6dd769bc2742485bbd34ee2c",
     "dc4b80c62ccf28cce1023923c70f4d692f79a266b08ee6f32eda277a938d45e8"):
    ("obround-blind-pocket-geometry-2024.bin","b4ac20c7f7b3605b19fb17b07ddbcb901ab2b89903427a0553afeaa48f93f1a2",_CANON_STAMP),
    ("483a7a40b8a4cd82927a74ea6258c654c202bfeeb059f2725d0cf27f3669a884",
     "dc7fb64249bf8cf049a9756361c1a4cb4ed2f02625e220b8b88ae9ca6ce3ba68"):
    ("obround-blind-pocket-return-2024.bin","bdbbf6e35b81d04a00aea29bbf916ea5b6fc23f0d3a941bf5f5767e7709c4fda",1796287062),
    ("ad0ef36f1f8957f54caa242c246b0e93abe138834c0a6c67729617a7896ca1f4",
     "c89e5a709e901c84e71c7b65c1e1952b5a2ca3b4e276d9ce8129e0fb0a0435d6"):
    ("obround-blind-pocket-trimmed-2024.bin","98b5356ee49a62928bc3a99dfe5473e9fb613cbc47a8a09805b977dab798afc7",1796287149),
}


@lru_cache(maxsize=3)
def _records(name, checksum):
    data = (TRIAL / name).read_bytes()
    require(sha256(data).hexdigest() == checksum,
            "The measured curved Pocket partition insertion resource changed")
    return json.loads(zlib.decompress(data))


def _geometry_fields(state):
    objects = {}
    for node in state.values():
        if node.type in _GEOMETRY:
            key = (node.type, node["node_id"])
            require(key not in objects, "The native Pad has duplicate geometry identities")
            objects[key] = {f:node[f] for f in _GEOMETRY[node.type]}
    return objects


def _stock(partition, center, diameter, height):
    graph, _, raw = _decoded(partition)
    original, _, _ = stages(graph,raw)
    physical = _geometry_fields(original)
    labels = [n for n in original.values() if n.type == 98]
    require(len(labels) == 1 and len(physical) == 29,
            "Expected the original obround Pad with one implicit body name")
    parent = _name(labels[0])
    if parent != _CANON_PAD:
        set_active_name(graph, labels[0].index, expected=parent, name=_CANON_PAD)
        partition = frame(graph.encode(xt)) + frame(raw)
    neutral = move_bore(partition, center, _CANON_CENTER, diameter, height)
    neutral = resize_bore(neutral, diameter, _CANON_DIAMETER, depth=height)
    neutral = resize_pad(neutral, height, _CANON_HEIGHT)
    base, _, old_journal = _decoded(neutral)
    primary = base.encode(xt)
    layout = _LAYOUTS.get((sha256(primary).hexdigest(), sha256(old_journal).hexdigest()))
    require(layout is not None, "Unmeasured obround Pad geometry or rollback for Pocket insertion")
    resource, checksum, stamp = layout
    before, after = _records(resource,checksum)
    return frame(_patch(primary,before)) + frame(_patch(old_journal,after)), physical, parent, stamp


def _new_surfaces(center, diameter, depth, height):
    x,y = center
    floor = [x,y,height-depth]
    top = [x,y,height]
    radius = diameter/2
    return {
        (51,217): {"pvec":floor,"axis":[-0.,-0.,_sweep_magnitude(depth)],"radius":radius},
        (50,219): {"pvec":floor},
        (31,220): {"centre":top,"radius":radius},
        (31,221): {"centre":floor,"radius":radius},
    }


def _set_new_time(graph, state, old, stamp):
    new_ids = {204:(83,6,-1),209:(81,1,0)}
    for face in (n for n in state.values() if n.type==14 and n["node_id"] in new_ids):
        kind,role,side = new_ids.pop(face["node_id"])
        matches = []
        for member in (n for n in state.values() if n.type==81 and n["owner"]==face.index):
            definition = state[member["definition"]]
            if state[definition["identifier"]]["string"] == "FACE_ID_2001":
                cells = [state[i] for i in member["fields"] if i]
                require(len(cells)==2 and all(n.type==82 for n in cells), "Unknown native face ID fields")
                matches.append(cells[0])
        require(len(matches)==1 and matches[0]["values"] == [kind,44,old,0,role,side,0],
                "Unknown face ownership on the new blind Pocket")
        graph.set_value(graph.nodes[matches[0].index],"values",[kind,44,stamp,0,role,side,0])
    require(not new_ids, "Both new Pocket faces must have their original owner")


def _field_bytes(value):
    cells = value if isinstance(value,(list,tuple)) else (value,)
    return pack(f">{len(cells)}d", *cells)


def _check_stages(journal):
    states = list(journal.replay())
    counts = [tuple(sum(n.type == t for n in state.values()) for t in (12,14,16)) for state in states]
    require(counts == [(1,9,16),(1,7,14),(0,0,0),(0,0,0)],
            "The new Pocket did not retain its original curved Pad rollback")
    return states


def _check_clearance(original_center, original_diameter, height, center, diameter, depth):
    require(len(center)==2 and len(original_center)==2 and
            all(isfinite(x) for x in (*center,*original_center,diameter,depth,height,original_diameter)) and
            original_diameter>0 and diameter>0 and 0 < depth < height and 0<center[0]<.020 and
            abs(center[1])+diameter/2 < .005-1e-10 and
            dist(center,original_center) > (diameter+original_diameter)/2 + 1e-10,
            "The circular Pocket must fit inside the top cap and clear the original bore")


def insert_partition(source_partition, *, original_center_m, original_diameter_m, original_pad_m,
                     pocket_center_m, pocket_diameter_m, pocket_depth_m, feature_timestamp=_CANON_STAMP,
                     pocket_label=_CANON_POCKET):
    """Return the expanded partition with its original Pad geometry and one editable circular cut."""
    center = tuple(pocket_center_m)
    diameter, depth, height = pocket_diameter_m, pocket_depth_m, original_pad_m
    _check_clearance(original_center_m, original_diameter_m, height, center, diameter, depth)
    require(isinstance(feature_timestamp,int) and 0 < feature_timestamp < 2**31,
            "The Pocket creation time must match its native feature history")
    seed, inherited, parent, stamp = _stock(source_partition,original_center_m,original_diameter_m,height)
    graph, _, raw = _decoded(seed)
    journal = _CurvedPocketJournal(raw,graph)
    active, stock, _, _ = _check_stages(journal)
    before = _geometry_fields(active)
    require(set(before)==set(inherited)|_NEW_SUPPORT and _geometry_fields(stock).keys()==inherited.keys(),
            "The added Pocket must preserve every original geometric support")
    updated = {**inherited, **_new_surfaces(center,diameter,depth,height)}
    for n in (n for n in active.values() if n.type in _GEOMETRY):
        for field,value in updated[n.type,n["node_id"]].items():
            graph.set_value(graph.nodes[n.index],field,value)
    _set_new_time(graph,active,stamp,feature_timestamp)
    active_names = [n for n in active.values() if n.type==98]
    stock_names = [n for n in stock.values() if n.type==98]
    require(len(active_names)==len(stock_names)==1 and _name(stock_names[0])==_CANON_PAD,
            "Unexpected native Pocket or parent body name")
    set_active_name(graph,active_names[0].index,expected=_CANON_POCKET,name=pocket_label)
    changes = []
    for (node,field),(start,end) in journal.geometry_spans.items():
        key = node.type,node["node_id"]
        require(key in inherited and raw[start:end]==_field_bytes(node[field]),
                "Unexpected earlier native Pocket surface or field encoding")
        changes.append((start,end,_field_bytes(inherited[key][field])))
    if parent != _CANON_PAD:
        size,start,end = journal.spans[stock_names[0]]
        name = _words(parent)
        changes.extend(((size,size+4,pack(">I",len(name)//2)),(start,end,name)))
    for start,end,replacement in sorted(changes,reverse=True):
        raw = raw[:start] + replacement + raw[end:]
    final = frame(graph.encode(xt)) + frame(raw)
    g,_,r = _decoded(final)
    current, prior, _, _ = _check_stages(_CurvedPocketJournal(r,g))
    current_fields = _geometry_fields(current)
    require(_geometry_fields(prior)==inherited and
            all(current_fields[k]==v for k,v in inherited.items()) and
            [_name(n) for n in current.values() if n.type==98] == [pocket_label] and
            [_name(n) for n in prior.values() if n.type==98] == [parent],
            "Curved Pocket insertion changed a prior body name or its inherited geometry")
    return final

