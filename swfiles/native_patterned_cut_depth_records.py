# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and rewrite the measured original blind boss depth and dependent history."""

from dataclasses import dataclass
from math import isfinite
import re
from struct import pack_into, unpack_from

from .native_counterbore_pmi import caption_offset
from .native_patterned_cut_fillet_records import TANGENT_Z, declare, inspect_fillet, near, need, owner
from .sldtree.archive import has_outer_dimension_cache, read_names, read_scalars


RF = 'Contents/Config-0-ResolvedFeatures'
PMI = 'Contents/PMISemanticDataDB'
KEYWORDS = 'swXmlContents/KeyWords'
DRIVER = ((0, 1), (71, 1), (397, -1), (421, -1), (559, 1), (583, 1))
INDEX = re.compile(rb'<Extrusion id="32" Name="Boss-Extrude1" Type="Boss-Extrude"><Dimension Name="D1">'
                   rb'([0-9]+(?:\.[0-9]{1,2})?)</Dimension></Extrusion>')


@dataclass(frozen=True)
class Depth:
    value_m: float
    offset: int
    pmi: int
    top: int
    right: int


def plane_fields(top, right, height):
    center = height/2
    extent = center + center*.1
    return ((top+299, center-extent), (top+493, extent), (top+501, -extent), (top+540, center),
            (right+303, center+extent), (right+481, extent), (right+489, -extent), (right+544, center))


def keyword_text(value):
    return f'{value/.0254:.2f}'.rstrip('0').rstrip('.').encode('ascii')


def index_slot(payload, value):
    matches = tuple(INDEX.finditer(payload))
    need(len(matches) == 1 and payload.count(b'Name="Boss-Extrude1"') == 1, 'Expected one owned Boss-Extrude1 D1 keyword')
    hit, = matches
    need(hit[1] in (keyword_text(value), f'{value/.0254:.2f}'.encode('ascii')),
         'The indexed blind boss depth disagrees with its driving scalar')
    return hit.span(1)


def inspect_depth(streams, outer_m):
    """Bind the original D1 depth, reference-plane display, and owned PMI in metres."""
    need({RF, PMI, KEYWORDS} <= streams.keys() and isfinite(outer_m) and outer_m > 0,
         'Expected native blind boss records and positive outer radius')
    history = streams[RF]
    names = read_names(history)
    boss, sketch = owner(names, 32, 'Boss-Extrude1'), owner(names, 33, 'Sketch2')
    need(boss < sketch and history.startswith(declare('moExtrusion_c'), boss-19), 'Unexpected native blind boss owner')
    labels = {item.offset: item.value for item in names if boss < item.offset < sketch}
    candidates = [item for item in read_scalars(history, names) if labels.get(item.name_offset) == 'D1']
    need(tuple(labels.values()).count('D1') == len(candidates) == 1 and candidates[0].object_id == 27,
         'Expected the single driving native boss D1')
    scalar, = candidates
    at, height = scalar.offset, scalar.value
    plane_dim = declare('ParallelPlaneDistanceDim_c') + b'\x01\x00\x00\x00\xda\x80'
    parameter = history.startswith(declare('moLengthParameter_c'), at-57) or (
        history.startswith(plane_dim, at-32-len(plane_dim)) and has_outer_dimension_cache(history))
    need(at-scalar.name_offset == 32 and parameter
         and at+591 < sketch and isfinite(height) and height > 0
         and all(near(unpack_from('<d', history, at+n)[0], sign*height) for n, sign in DRIVER),
         'The native blind boss depth copies disagree')

    front = owner(names, 2, 'Front Plane')
    top, right = owner(names, 3, 'Top Plane'), owner(names, 4, 'Right Plane')
    origin = owner(names, 5, 'Origin')
    need(top-front == 523 and right-top == 566 and origin-right == 598 and origin < boss
         and history.startswith(declare('moRefPlane_c'), front-18)
         and history.startswith(declare('moDefaultRefPlnData_c'), front+325)
         and history[top+307:top+311] == history[right+311:right+315] == b'\x05\x00\x00\x00'
         and all(near(unpack_from('<d', history, off)[0], value) for off, value in plane_fields(top, right, height)),
         'The native reference-plane depth display bounds disagree')
    inspect_fillet(streams, outer_m, height)

    pmi = streams[PMI]
    need(len(pmi) == 12288 and pmi.startswith(b"unqlite\xdb|'\x12"), 'Unexpected native boss PMI page')
    pmi_at = caption_offset(pmi, b'D1@Boss-Extrude1', b'<DIM>', dimension_type=1)
    need(near(unpack_from('>d', pmi, pmi_at)[0], height), 'Native boss PMI disagrees with D1')
    index_slot(streams[KEYWORDS], height)
    return Depth(height, at, pmi_at, top, right)


def depth_replacements(streams, old_depth, new_depth_m, outer_m, fillet_m):
    """Return changed RF, PMI and Keywords, preserving other depth-independent data."""
    need(inspect_depth(streams, outer_m) == old_depth, 'The boss depth source changed before write')
    fillet = inspect_fillet(streams, outer_m, old_depth.value_m)
    need(near(fillet.value_m, fillet_m) and isfinite(new_depth_m) and new_depth_m > fillet.value_m,
         'The blind boss depth must exceed the current top fillet radius')
    if near(new_depth_m, old_depth.value_m):
        return {}
    history = bytearray(streams[RF])
    for relative, sign in DRIVER:
        pack_into('<d', history, old_depth.offset+relative, sign*new_depth_m)
    for at, value in plane_fields(old_depth.top, old_depth.right, new_depth_m):
        pack_into('<d', history, at, value)
    for relative in TANGENT_Z:
        pack_into('<d', history, fillet.offset+relative, new_depth_m-fillet.value_m)
    pmi = bytearray(streams[PMI])
    pack_into('>d', pmi, old_depth.pmi, new_depth_m)
    keywords = streams[KEYWORDS]
    start, stop = index_slot(keywords, old_depth.value_m)
    text = keywords[start:stop] if keyword_text(new_depth_m) == keyword_text(old_depth.value_m) else keyword_text(new_depth_m)
    changes = {RF: bytes(history), PMI: bytes(pmi), KEYWORDS: keywords[:start]+text+keywords[stop:]}
    checked = inspect_depth(streams | changes, outer_m)
    need(checked == Depth(new_depth_m, old_depth.offset, old_depth.pmi, old_depth.top, old_depth.right),
         'The edited boss depth did not match its typed owners')
    return {name: payload for name, payload in changes.items() if payload != streams[name]}
