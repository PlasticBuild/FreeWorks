# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reframe and replay both pre-Revolution worlds of a completed bearing."""
from struct import pack

from .native_bearing_full_rollback import (
    _BearingJournal, _graph, _map_bytes, _mark_pointers, _ordered, _prior_states,
    _ptr, _restored_definitions, verify_full_rollback,
)
from .native_body_position import require
from .native_cylinder_2022_parasolid import split_partition
from .native_patterned_cut_radius_rollback import frame


def close_journal(partition,primary,indices):
    previous, delta_frame = split_partition(partition)
    raw, end = split_partition(delta_frame)
    require(not end,"Expected two native bearing partition frames")
    original, full = _graph(previous), _graph(primary)
    journal = _BearingJournal(raw, original)
    prior = _prior_states(journal)
    current, middle, first = _ordered(journal)
    for state in prior[1:]:
        _restored_definitions(state)
    require(original.schema_name == full.schema_name and current.counts == (465,0,0)
            and (current.key,middle.key,first.key)==(1,4,0)
            and full.value(full.nodes[1],"current_id")==current.identifier+3,
            "Unqualified sector rollback lineage")
    baseline = {indices[i] for i in prior[1]}
    owned = {i:n.kind for i,n in full.nodes.items() if i not in baseline}
    require(len(owned)==219,"Unexpected retained objects in completed bearing")
    new_current = max(full.nodes)+2
    shift = new_current-current.index
    start = journal.mark_starts[current.index]
    part = start-11
    require(raw[part:part+8] == _ptr(current.index-1)+_ptr(current.index)+pack(">I",current.identifier),
            "Unexpected source partition mark descriptor")
    changes = [(part,part+8,_ptr(new_current-1)+_ptr(new_current)+pack(">I",current.identifier+3)),
               (start+10,start+14,pack(">I",261)),(start+27,start+31,pack(">I",current.identifier+3)),
               (*journal.map_spans[0],_map_bytes(owned))]
    for mark in (current,middle,first):
        pos=journal.mark_starts[mark.index]
        changes.append((pos,pos+10,_mark_pointers(mark,shift)))
    out=bytearray(raw)
    for lo,hi,error_free in sorted(changes,reverse=True):
        out[lo:hi]=error_free
    new = _BearingJournal(bytes(out),full)
    states = _prior_states(new)
    for old, now in zip(prior[1:],states[1:],strict=True):
        require({indices[i] for i in old} == now.keys(),"An earlier bearing world changed during completion")
        for old_index,record in old.items():
            saved = now[indices[old_index]]
            require(record.type==saved.type,"An earlier bearing record changed type")
            for field,kind,count,transmitted in original.schemas[record.type].fields:
                before=record[field]
                if kind=="p" and transmitted:
                    before = (indices.get(before,0) if count==1 else [indices.get(i,0) for i in before])
                require(before==saved[field],"Completing the bearing changed a prior native world field")
    result=frame(primary)+frame(bytes(out))
    verify_full_rollback(result,expected_current=current.identifier+3)
    return result
