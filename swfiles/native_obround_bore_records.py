# SPDX-License-Identifier: LGPL-2.1-or-later
"""Typed native sketch and diameter display fields of the measured obround profile."""
from math import hypot, isclose
from struct import pack, pack_into, unpack_from

from .native_body_position import require
from .native_double_bore_records import _display_caches
from .sldtree.archive import read_names, read_scalars
from .sldtree.raw_array_sketches import _record_heads, _tables


def _close(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-12)


def rewrite_history(data, sketch_name, pad_name, hole_name, before, after, *, attached_pocket=False, pattern_followers=0):
    names = read_names(data)
    owners = [n for n in names if n.object_id is not None]
    owners = [(sk, pad) for sk, pad in zip(owners, owners[1:])
              if sk.value == sketch_name and pad.value == pad_name]
    require(len(owners) == 1, 'Missing adjacent native obround sketch and Pad records')
    sk, pad = owners[0]
    dimensions = [n for n in names if sk.offset < n.offset < pad.offset]
    scalars = read_scalars(data, dimensions, sw_version=17000)
    holes = [s for s in scalars for n in dimensions if s.name_offset == n.offset and n.value == hole_name]
    require(len(scalars) == 3 and len(holes) == 1, 'Expected three sketch dimensions with one named diameter')
    hole = holes[0]
    require(not hole.retired and hole.object_id == 29 and hole.value == before,
            'The native driving diameter changed unexpectedly')
    require(unpack_from('<BBIii', data, hole.offset+29) == (0, 0, 15, 2, 0),
            'Unexpected native diameter state')
    cls, slot, empty, sub = unpack_from('<HHii', data, hole.offset+43)
    selection_alias, display_alias = (0x80c3,0x80e4) if attached_pocket else (0x80bc,0x80dd)
    require(pattern_followers in (0,1,2) and (not pattern_followers or attached_pocket), "Unexpected native pattern owners")
    selection_alias += 4*pattern_followers
    display_alias += 4*pattern_followers
    require((cls, empty, sub) == (selection_alias, -1, 0), 'Unexpected native diameter curve reference')
    sketch = data[sk.offset:pad.offset]
    tables = _tables(sketch, _record_heads(sketch))
    groups = [i for i, (_, rows, points) in enumerate(tables) if points]
    require(len(groups) == 1 and len(tables)-groups[0] == 3, 'Unexpected sketch entity groups')
    pt, lines, arcs = (table[1] for table in tables[groups[0]:])
    require((len(pt), len(lines), len(arcs)) == (8, 2, 3) and slot < len(arcs),
            'Unexpected obround point, line or curve counts')
    curve = arcs[slot]
    radial, end = unpack_from('<HH', sketch, curve+64)
    center, = unpack_from('<H', sketch, curve+84)
    require(radial == end and radial != center and max(radial, center) < len(pt),
            'The diameter must reference the complete inner circle')
    rp, cp = sk.offset+pt[radial]+66, sk.offset+pt[center]+66
    x, y = unpack_from('<dd', data, cp)
    rx, ry = unpack_from('<dd', data, rp)
    radius = hypot(rx-x, ry-y)
    require(_close(2*radius, before),
            'The circle points disagree with their native diameter')
    displays = _display_caches(data, scalars[-1].offset, pad.offset, aliases=(pack('<H',display_alias),))
    require(len(displays) == 1, 'Expected one diameter display in the sketch')
    direct, cached = displays[0]
    prefix = bytes.fromhex('ff fe ff 0a') + '<MOD-DIAM>'.encode('utf-16-le')
    require(data.startswith(prefix, direct-76) and all(unpack_from('<2d', data, p) == (x, y)
            for p in (direct+16, direct+64)) and _close(unpack_from('<d', data, cached-24)[0], hypot(x, y)),
            'Native dimension display does not belong to the hole')
    values = (hole.offset, direct, cached)
    require(all(unpack_from('<d', data, v)[0] == before for v in values),
            'Sketch and displayed hole diameters disagree')
    changed = bytearray(data)
    pack_into('<dd', changed, rp, x+(rx-x)/radius*after/2, y+(ry-y)/radius*after/2)
    for offset in values:
        pack_into('<d', changed, offset, after)
    return bytes(changed)

