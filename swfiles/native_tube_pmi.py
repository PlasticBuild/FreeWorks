# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit four owned semantic dimension rows of a materialized tube configuration."""
from math import isclose
from itertools import combinations
from struct import pack_into, unpack_from
from uuid import UUID

from .native_body_position import require
from .native_counterbore_pmi import INSTANCE, PMI, caption_offset
from .native_patterned_pmi import CELL, PAGE_SIZE, _database, _hash
from .sldtree.archive import read_names, read_scalars


_DIMENSIONS = ((b"D1@Sketch1",14,28), (b"D2@Sketch1",16,30),
               (b"D3@Sketch1",18,32), (b"D1@Boss-Extrude1",0,33))


def _cells(data):
    page = 2 * PAGE_SIZE
    pages = len(data) // PAGE_SIZE
    prefix = _database(())[:page]
    require(pages in (3,5) and len(data) == pages*PAGE_SIZE and data[:11] == prefix[:11]
            and data[15:29] == prefix[15:29] and data[PAGE_SIZE:page] == prefix[PAGE_SIZE:],
            "Unexpected tube PMI directory")
    cursor, free, slave = unpack_from(">HHQ", data, page)
    require(not slave and 12 < free <= PAGE_SIZE-4 and unpack_from(">HH",data,page+free)==(0,PAGE_SIZE-free),
            "Unexpected tube PMI free block")
    limit = free
    overflow_pages, keys, rows = set(), set(), []
    while cursor:
        require(12 <= cursor <= limit-CELL.size, "Bad tube PMI bucket chain")
        checksum, ks, vs, next_cursor, overflow = CELL.unpack_from(data, page+cursor)
        require(ks==36 and 190 <= vs <= 320, "Unknown tube PMI row representation")
        start = page+cursor+CELL.size
        if overflow:
            require(cursor+CELL.size==limit and overflow in range(3,pages) and overflow not in overflow_pages,
                    "Incorrect tube PMI overflow link")
            offset = overflow*PAGE_SIZE
            require(unpack_from(">QQH",data,offset)==(0,overflow,18+ks) and 18+ks+vs < PAGE_SIZE,
                    "Invalid two-part tube PMI overflow record")
            overflow_pages.add(overflow)
            start = offset+18
        else:
            require(cursor+CELL.size+ks+vs==limit, "Overlapping or skipped tube PMI rows")
        key = data[start:start+ks]
        require(str(UUID(key.decode("ascii"))).encode("ascii")==key and _hash(key)==checksum and key not in keys,
                "Invalid or repeated native tube annotation UUID")
        keys.add(key)
        rows.append((start+ks, vs))
        limit,cursor = cursor,next_cursor
    require(limit == 12 and overflow_pages==set(range(3,pages)), "Unowned tube PMI bucket bytes")
    return rows[::-1]


def _config_values(history):
    records = read_scalars(history, read_names(history), sw_version=17000)
    by_id = {r.object_id:r.value*1000 for r in records if not r.retired}
    owners = [r.object_id for r in records if not r.retired]
    require(all(owners.count(obj)==1 for _,_,obj in _DIMENSIONS), "Tube configuration has missing or repeated D1-D3 drivers")
    return tuple(by_id[obj] for _,_,obj in _DIMENSIONS)


def _same(first,second):
    return all(isclose(a,b,abs_tol=1e-8,rel_tol=0) for a,b in zip(first,second,strict=True))


def rewrite_pmi(streams, slot, before_mm, after_mm):
    """Return the original or updated database. The 2016 source has no PMI database."""
    data = streams.get(PMI)
    if data is None:
        require(not any(key.endswith("-ModelHeader") for key in streams), "Missing modern tube PMI database")
        return None
    stored = {n:f"Contents/Config-{n}-ResolvedFeatures" for n in range(4)
              if f"Contents/Config-{n}-Partition" in streams}
    rows = _cells(data)
    require(slot in stored and not len(rows)%4 and 0 < len(rows) <= 4*len(stored),
            "Tube PMI groups disagree with its materialized configurations")
    groups = []
    while rows:
        values, offsets = [], []
        for (caption,local,_), (begin,size) in zip(_DIMENSIONS,rows[:4],strict=True):
            row = data[begin:begin+size]
            require(row.startswith(b"\x88\xa8annoType\x01") and row.endswith(INSTANCE), "Unknown tube dimension metadata")
            offset = caption_offset(row,caption,b"<DIM>",dimension_type=int(local==0),
                                    reference_owner=f"<objID={local}>".encode(),object_id=local)
            offsets.append(begin+offset)
            values.append(unpack_from(">d",row,offset)[0]*1000)
        del rows[:4]
        groups.append((values, offsets))
    history = {n:_config_values(streams[key]) for n,key in stored.items()}
    # Independent genuine edits made only to slot 0 and then only to slot 1
    # proved physical group order, even when both neighboring baselines have
    # the same four values. Some native saves omit groups for inactive slots.
    orders = [order for order in combinations(stored,len(groups))
              if all(_same(history[n],values) for n,(values,offsets) in zip(order,groups))]
    require(orders and _same(history[slot],before_mm), "Selected native tube history disagrees with its PMI roster")
    if tuple(before_mm)==tuple(after_mm):
        return data
    matches = {order.index(slot) if slot in order else None for order in orders}
    require(matches != {None}, "The selected tube configuration has no stored PMI rows")
    require(len(matches)==1 and None not in matches,
            "No uniquely attributed tube PMI row exists for the selected configuration")
    offsets = groups[matches.pop()][1]
    output=bytearray(data)
    for i,(old,new) in enumerate(zip(before_mm,after_mm,strict=True)):
        if old!=new:
            pack_into(">d",output,offsets[i],new/1000)
    return bytes(output)
