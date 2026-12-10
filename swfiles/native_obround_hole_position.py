# SPDX-License-Identifier: LGPL-2.1-or-later
"""The movable center of the measured five-segment native obround sketch, in metres."""
from dataclasses import dataclass
from math import cos, dist, hypot, isfinite, radians, sin
from struct import pack, pack_into, unpack_from

from .native_body_position import require
from .native_double_bore_records import _display_caches
from .sldtree.archive import read_names, read_scalars
from .sldtree.raw_array_sketches import _record_heads, _tables


def inside_straight_sides(point, diameter):
    x, y = point
    require(all(map(isfinite, (x, y, diameter))) and 0 < x < .02 and
            diameter > 0 and abs(y) + diameter/2 < .005 - 1e-10,
            "The bore must fit between the obround's straight sides with both rims distinct")


@dataclass(frozen=True)
class Position:
    center: tuple
    radial: tuple
    point_offset: int
    radial_offset: int
    direct: int
    cache: int


def inspect_history(history, sketch, pad, dimension, diameter, *, previous_leader_diameter=None, attached_pocket=False,
                    pattern_followers=0):
    names = read_names(history)
    owners = [n for n in names if n.object_id is not None]
    pair = [(a,b) for a,b in zip(owners, owners[1:]) if (a.object_id,b.object_id) == (26,35)
            and (a.value,b.value) == (sketch,pad)]
    require(len(pair) == 1, "The native sketch and Pad have different owners")
    first, last = pair[0]
    inside = [n for n in names if first.offset < n.offset < last.offset]
    scalars = read_scalars(history, inside, sw_version=17000)
    holes = [s for s in scalars if s.object_id == 29 and not s.retired and
             any(n.offset == s.name_offset and n.value == dimension for n in inside)]
    require(len(scalars) == 3 and len(holes) == 1 and holes[0].value == diameter,
            "The original named diameter must drive the sketch circle")
    h = holes[0].offset
    selection_alias, display_alias = (0x80c3,0x80e4) if attached_pocket else (0x80bc,0x80dd)
    require(pattern_followers in (0,1,2) and (not pattern_followers or attached_pocket), "Unexpected native pattern owners")
    selection_alias += 4*pattern_followers
    display_alias += 4*pattern_followers
    require(unpack_from("<BBIii",history,h+29) == (0,0,15,2,0) and
            unpack_from("<HHii",history,h+43) == (selection_alias,2,-1,0), "Unknown native diameter selection")
    payload = history[first.offset:last.offset]
    tables = _tables(payload, _record_heads(payload))
    groups = [i for i,(_,_,is_points) in enumerate(tables) if is_points]
    require(len(groups) == 1 and len(tables)-groups[0] == 3, "Unknown native sketch point groups")
    points, lines, arcs = [table[1] for table in tables[groups[0]:]]
    require((len(points),len(lines),len(arcs)) == (8,2,3), "Unknown native slot curve roster")
    curve = arcs[2]
    radial,end = unpack_from("<HH",payload,curve+64)
    center = unpack_from("<H",payload,curve+84)[0]
    require((radial,end,center) == (7,7,6), "The bore endpoints are not the two original private sketch points")
    used = {p for offset in [*lines,*arcs[:2]] for p in unpack_from("<HH",payload,offset+64)}
    used.update(unpack_from("<H",payload,o+84)[0] for o in arcs[:2])
    require(not used.intersection((radial,center)), "Another profile segment shares a bore point")
    cp,rp = (first.offset + points[i] + 66 for i in (center,radial))
    xy = unpack_from("<dd",history,cp)
    rim = unpack_from("<dd",history,rp)
    inside_straight_sides(xy, diameter)
    r = dist(xy,rim)
    require(abs(2*r-diameter)<1e-12, "The true native bore radius differs from its dimension")
    axis = ((rim[0]-xy[0])/r, (rim[1]-xy[1])/r)
    native_axis = (cos(radians(17)),sin(radians(17)))
    require(min(dist(axis,(1.,0.)),dist(axis,native_axis))<1e-10,
            "Unknown native full-circle construction point direction")
    displays = _display_caches(history, scalars[-1].offset, last.offset, aliases=(pack("<H",display_alias),))
    require(len(displays) == 1, "Expected one native diameter display")
    direct, cache = displays[0]
    text = direct-329
    leader = unpack_from("<3d",history,text)
    offset = leader[1] - xy[1]
    # The original author placed text 12 mm above the center, 0.1 mm
    # outside its plane. After native center edits the in-plane label kept
    # 9.5 mm clearance from the current bore rim in three independent sizes.
    known_offsets = [.012]
    if leader[2] == 0:
        known_offsets.append(.0095 + diameter/2)
        if previous_leader_diameter is not None:
            known_offsets.append(.0095 + previous_leader_diameter/2)
    # A native diameter-only edit beneath an attached Pocket keeps the prior
    # absolute label, even while the display uses the new radius. The same
    # record independently stores the 9.5-mm clearance. Its saved offset must
    # correspond to an inner circle that could have fitted this 10-mm slot.
    prior_anchor = (attached_pocket and leader[2] == 0 and
                    unpack_from("<2d",history,direct-16) == (4.8,.0095) and
                    0 < offset-.0095 < .005)
    require(history[text-4:text] == bytes.fromhex("fffeff00") and history[text+24:text+28] == pack("<I",17)
            and abs(leader[0]-xy[0])<1e-12 and (prior_anchor or any(abs(offset-v)<1e-12 for v in known_offsets))
            and leader[2] in (0.,.0001)
            and history.startswith(bytes.fromhex("fffeff0a")+"<MOD-DIAM>".encode("utf-16-le"), direct-76)
            and all(unpack_from("<2d",history,direct+k) == xy for k in (16,64))
            and abs(unpack_from("<d",history,cache-24)[0]-hypot(*xy))<1e-12
            and all(unpack_from("<d",history,o)[0] == diameter for o in (direct,cache)),
            "The owned native diameter leader or center cache is different")
    return Position(xy, rim, cp, rp, direct, cache)


def rewrite_history(history, sketch, pad, dimension, diameter, before, after, *, attached_pocket=False, pattern_followers=0):
    options = dict(attached_pocket=attached_pocket, pattern_followers=pattern_followers)
    native = inspect_history(history, sketch, pad, dimension, diameter,**options)
    require(dist(native.center,before)<1e-12, "The native bore center differs from the saved sketch")
    inside_straight_sides(after, diameter)
    if native.center == tuple(after):
        return history
    x,y = after
    # The separately stored circular construction point moved onto the native 17-degree
    # ray on the first true center edit and retained that ray across both later edits.
    angle = radians(17)
    radial = (x+diameter/2*cos(angle), y+diameter/2*sin(angle))
    changed = bytearray(history)
    pack_into("<2d",changed,native.radial_offset,*radial)
    for offset in (native.point_offset,native.direct+16,native.direct+64):
        pack_into("<2d",changed,offset,x,y)
    pack_into("<3d",changed,native.direct-329,x,y+.0095+diameter/2,0.)
    pack_into("<d",changed,native.cache-24,hypot(x,y))
    check = inspect_history(bytes(changed), sketch, pad, dimension, diameter,**options)
    require(check.center == tuple(after) and dist(check.radial,radial)<1e-15,
            "Moving the hole failed the native sketch and leader readback")
    return bytes(changed)


def resize_positioned_leader(history, sketch, pad, dimension, before, after, *, attached_pocket=False, pattern_followers=0):
    """Maintain the observed rim clearance when a moved circle later changes diameter."""
    source = inspect_history(history, sketch, pad, dimension, after, previous_leader_diameter=before,
                             attached_pocket=attached_pocket, pattern_followers=pattern_followers)
    offset = source.direct - 329
    if unpack_from("<d", history, offset+16)[0] != 0 or before == after:
        return history
    changed = bytearray(history)
    pack_into("<d", changed, offset+8, source.center[1]+.0095+after/2)
    inspect_history(bytes(changed), sketch, pad, dimension, after,attached_pocket=attached_pocket,pattern_followers=pattern_followers)
    return bytes(changed)
