# SPDX-License-Identifier: LGPL-2.1-or-later
"""Validate full-grid B-reps and every rollback entry across measured native rebuilds."""
from functools import partial
from hashlib import sha256
from struct import pack, unpack_from

from . import native_corner_two_direction_pitch_geometry as rows
from . import native_corner_two_direction_x_pitch_geometry as columns
from .native_body_position import codecs, require
from .native_corner_pattern_pitch_geometry import pitch_m
from .native_corner_pocket_journal import Journal, _NEW
from .native_patterned_cut_radius_rollback import frame
from .sw2fc import xt


class _AttributeJournal(Journal):
    def __init__(self, data, graph, mirrored):
        self.integer_spans = {}
        self.deletion_maps = []
        super().__init__(data, _NEW, graph, expected_marks=5+int(mirrored), max_bytes=65536)

    def index_map(self):
        start = self.reader.p
        removed = super().index_map()
        # Indexed removal is unordered. The measured arrays have short native
        # indices, followed by the null pointer and unchanged map-end word.
        length = 4*len(removed)
        short = all(0 < i < 32767 for i in removed)
        if short and self.reader.p == start + length + 6:
            original = b"".join(pack(">HH",i+1,t) for i,t in removed.items())
            require(original == self.reader.b[start:start+length], "Invalid native deletion map")
            self.deletion_maps.append((start,tuple(removed.items())))
        return removed

    def image(self):
        node = super().image()
        if node.type == 82:
            value = pack(f">{len(node['values'])}i", *node["values"])
            require(self.image_bytes[node] == [("values",value)], "Unexpected native array image")
            self.integer_spans[node] = (self.reader.p-len(value), self.reader.p)
        return node


def _frames(partition, x, y, count, mirrored, target_y):
    reader = partial(columns._column_geometry, y_pitch=y)
    state = rows._inspect(partition, count, x, mirrored, grid_reader=reader)
    base_x = .017375 if count == 2 else .012125
    shifted = columns._encode(state, base_x)
    state = rows._inspect(shifted, count, y, mirrored)
    corner, slope = rows._row_corner(state, y, mirrored)
    require(corner["pvec"][0] == slope*(y+.01), "The final-row geometry differs from its source sketch")
    return rows._encode(state, target_y, corner=corner, corner_x=slope*(target_y+.01))


def _payload_digest(primary, journal):
    return sha256(pack(">I",len(primary)) + primary + journal).hexdigest()


def _idle_generation(graph, journal, states, raw, count, mirrored, cmgr):
    from .native_grid_semantic_witnesses import IDLE_GEOMETRY

    baseline = IDLE_GEOMETRY.get((count,mirrored))
    require(baseline is not None, "Unknown native idle-save geometry")
    reference_highest, exact = baseline
    active = states[0]
    bodies = [n for n in active.values() if n.type == 12]
    require(len(bodies)==1, "Expected one active native body")
    body = bodies[0]
    faces = {n.index for n in active.values() if n.type==14}
    edges = {n.index for n in active.values() if n.type==16}
    highest = body["highest_node_id"]
    # Both native idle captures advanced this visual-properties serial once
    # per group of fresh edge/body automation IDs, while feature times stayed fixed.
    require(cmgr[252:278] == b"\xff\xff\x01\x00\x14\x00moVisualProperties_c" and
            cmgr[380:392] == b"\xff\xfe\xff\x00\x01\x00\x00\x00\x01\x00\x00\x00" and
            cmgr[396:432] == bytes(4) + b"\xff\xfe\xff\x0e" + "defaultplastic".encode("utf-16-le"),
            "Unknown native visual-properties serial")
    serial = unpack_from("<I",cmgr,392)[0]
    shift = highest-reference_highest
    groups = serial - (8 if mirrored else 9)
    require(groups >= 0 and shift == groups*(len(faces)+len(edges)+8),
            "The native automation IDs belong to a different saved configuration")
    body_slots = {"SDL/TYSA_TRANSLUCENCY_2":0, "SDL/TYSA_COLOUR_2":1,
                  "BODY_RECIPE_2001":len(faces)+len(edges)+5, "BODY_AUTOMATION_2_2001":len(faces)+len(edges)+4}
    earlier = {n for state in states[1:] for n in state.values()}
    items = {}
    found_body = set()
    edge_items = {}
    for n in active.values():
        if n.type != 81:
            continue
        kind = active[active[n["definition"]]["identifier"]]["string"]
        if kind == "EDGE_AUTOMATION_2_2001":
            require(n["owner"] in edges and n["owner"] not in edge_items, "Duplicated edge automation owner")
            edge_items[n["owner"]] = n["node_id"]
        elif kind in body_slots:
            require(n["owner"] == body.index and n["node_id"] == highest-body_slots[kind] and kind not in found_body,
                    "Wrong current body attribute generation")
            found_body.add(kind)
        else:
            continue
        require(n not in earlier, "An older feature shares the renumbered attribute")
        items[n.index] = n
    require(found_body == body_slots.keys() and edge_items.keys() == edges and
            set(edge_items.values()) == set(range(highest-len(edges)-1, highest-1)) and body not in earlier,
            "The active edges lack one complete generation of automation attributes")
    for index,node in items.items():
        graph.set_value(graph.nodes[index],"node_id",node["node_id"]-shift)
    graph.set_value(graph.nodes[body.index],"highest_node_id",reference_highest)
    # Sort only deletion entries for these known active attributes. Keep all
    # other deletions, order, indices, types, map ends and rollback bytes exact.
    for start,entries in journal.deletion_maps:
        slots = [offset for offset,(index,kind) in enumerate(entries) if index in items and kind == 81]
        ordered = sorted(entries[offset] for offset in slots)
        for offset,(index,kind) in zip(slots,ordered):
            pos = start+4*offset
            raw[pos:pos+4] = pack(">HH",index+1,kind)
    key = _payload_digest(graph.encode(xt),raw)
    require(key == exact, "Unknown complete idle-save topology or rollback graph")
    return key


def _attribute_fingerprint(primary, delta, count, mirrored, body_id, times, cmgr):
    from .native_grid_semantic_witnesses import GEOMETRY

    graph = codecs()[1]["decode"](xt, primary)
    require(graph.schema_name == _NEW and graph.encode(xt) == primary, "Unexpected native modeler schema")
    journal = _AttributeJournal(delta, graph, mirrored)
    states = list(journal.replay())
    fields, stamp_values = {}, set()
    stamp_ids = {v:k for k,v in times.items()}
    roles = {"BODY_MATCH":(12,0), "SWEntUnchanged":(14,0),
             "FACE_ID_2001":(14,3), "DOWNSTREAM_FACE_ID":(14,0)}
    for index,state in enumerate(states):
        bodies = []
        for attr in state.values():
            if attr.type != 81:
                continue
            name = state[state[attr["definition"]]["identifier"]]["string"]
            if name not in roles:
                continue
            owner, slot = roles[name]
            require(state[attr["owner"]].type == owner and len(attr["fields"]) > slot, "Wrong native attribute owner")
            node = state[attr["fields"][slot]]
            require(node.type == 82 and fields.setdefault(node,name) == name, "Ambiguous native attribute")
            value = node["values"]
            if name == "DOWNSTREAM_FACE_ID":
                require(len(value) == 6 and value[0] == 0 and value[3:] == [0,0,0], "Unknown downstream face stamp")
                tick = (value[2] << 32) + (value[1] & 0xffffffff)
                require(tick in stamp_ids, "The face timestamp refers to another feature history")
                stamp_values.add(tick)
            elif name == "FACE_ID_2001":
                require(len(attr["fields"]) == 4 and attr["fields"][:2] == [0,0]
                        and state[attr["fields"][2]].type == 82 and 2 <= len(value) <= 4,
                        "Unknown persistent face attribute")
            else:
                require(len(value) == 1, "Unknown body or entity identifier")
                if name == "BODY_MATCH":
                    bodies.append(value[0])
        require(bodies == ([body_id] if index < len(states)-2 else []), "A rollback body does not own both selected axes")
    ordered = sorted(stamp_values)
    require([stamp_ids[t] for t in ordered] == ([26,35,44,51] if mirrored else [26,35,44]),
            "The grid's historical faces reference different feature revisions")
    order = {stamp:i for i,stamp in enumerate(ordered,1)}
    minimum = min(n["values"][0] for n,name in fields.items() if name == "FACE_ID_2001")

    def normalized(node):
        role = fields[node]
        v = node["values"]
        if role == "BODY_MATCH":
            return [0]
        if role == "FACE_ID_2001":
            return [v[0]-minimum,*v[1:]]
        if role == "SWEntUnchanged":
            value = (v[0]-(body_id << 16)) & 0xffffffff
            return [value if value < 0x80000000 else value-0x100000000]
        stamp = (v[2] << 32) + (v[1] & 0xffffffff)
        return [0,order[stamp],0,0,0,0]

    for node in states[0].values():
        if node in fields:
            graph.set_value(graph.nodes[node.index],"values",normalized(node))
    raw = bytearray(delta)
    for node,(start,end) in journal.integer_spans.items():
        if node in fields:
            fmt = f">{len(node['values'])}i"
            require(raw[start:end] == pack(fmt,*node["values"]), "The attribute span is inconsistent")
            raw[start:end] = pack(fmt,*normalized(node))
    geometry = _payload_digest(graph.encode(xt),raw)
    if geometry in GEOMETRY[count,mirrored]:
        return geometry
    return _idle_generation(graph,journal,states,raw,count,mirrored,cmgr)


def source_signature(partition, x, y, count, mirrored, body_id, times, idle_mirror, cmgr):
    """Hash every original geometry byte except the two qualified pitch-coordinate families."""
    pitch_m(count, x * 1000)
    pitch_m(2, y * 1000)
    require(min(x, y) >= .0100005, "The native cuts touch or lie outside the qualified spacing range")
    base_y = .01525 if count == 2 else .0145
    primary, delta = _frames(partition,x,y,count,mirrored,base_y)
    geometry = _attribute_fingerprint(primary,delta,count,mirrored,body_id,times,cmgr)
    if mirrored:
        from .native_grid_semantic_witnesses import IDLE_GEOMETRY
        idle = IDLE_GEOMETRY.get((count,mirrored), (None,None))[1]
        require(idle_mirror == (geometry == idle), "The Mirror and the native geometry are from different layout families")
    return _payload_digest(primary,delta)


def rewrite(partition, x, y, new_x_mm, new_y_mm, count, mirrored, signature):
    """Accept only the exact previously joined native source, retaining its opaque fields and entity IDs."""
    new_x = pitch_m(count,new_x_mm)
    new_y = pitch_m(2,new_y_mm)
    require(min(new_x_mm,new_y_mm)>=10.0005, "Leave 0.0005 mm between repeated cuts")
    base_y = .01525 if count == 2 else .0145
    require(_payload_digest(*_frames(partition,x,y,count,mirrored,base_y)) == signature,
            "The source partition changed after feature verification")
    primary,delta = _frames(partition,x,y,count,mirrored,new_y)
    intermediate = frame(primary)+frame(delta)
    base_x = .017375 if count == 2 else .012125
    reader = partial(columns._column_geometry,y_pitch=new_y)
    source = rows._inspect(intermediate,count,base_x,mirrored,grid_reader=reader)
    result = columns._encode(source,new_x)
    require(_payload_digest(*_frames(result,new_x,new_y,count,mirrored,base_y)) == signature,
            "A field other than the verified X/Y coordinates changed")
    return result
