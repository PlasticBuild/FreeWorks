# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and update the measured single top edge Fillet1 outside the partition."""

from dataclasses import dataclass
from math import isfinite
import re
from struct import pack, pack_into, unpack_from

from .native_counterbore_pmi import caption_offset
from .sldtree.archive import has_outer_dimension_cache, read_classes, read_names, read_scalars


RF = 'Contents/Config-0-ResolvedFeatures'
PMI = 'Contents/PMISemanticDataDB'
KEYWORDS = 'swXmlContents/KeyWords'
RADIUS = (0, 279, 513, 537, 1846)
MAJOR = (31, 55)
NEG_MAJOR = (180, 985, 1009)
TANGENT_Z = (47, 71, 188, 993, 1017)
INDEX = re.compile(rb'<Feature id="50" Name="Fillet1" Type="Fillet"><Dimension Name="D1">'
                   rb'(R[0-9]+(?:\.[0-9]{1,2})?)</Dimension></Feature>')


def need(condition, error):
    if not condition:
        raise ValueError(error)


def near(a, b):
    return abs(a-b) <= 2e-13


def declare(name):
    label = name.encode('ascii')
    return pack('<3H', 0xffff, 1, len(label))+label


def owner(names, ident, label):
    candidates = [item for item in names if item.value == label]
    need(len(candidates) == 1 and candidates[0].object_id == ident,
         f'The native {label} owner is missing or ambiguous')
    return candidates[0].offset


def boss_placement(history, names, classes, outer_m, depth_m):
    boss = owner(names, 32, 'Boss-Extrude1')
    sketch = owner(names, 33, 'Sketch2')
    need(history.startswith(declare('moExtrusion_c'), boss-19), 'Expected the original blind boss owner')
    lengths = [at for at, label in classes if boss < at < sketch and label == 'moLengthParameter_c']
    if not lengths and has_outer_dimension_cache(history):
        candidates = [item for item in read_scalars(history, names)
                      if boss < item.name_offset < sketch and item.object_id == 27]
        need(len(candidates) == 1 and history.startswith(b'\xda\x80\x04\x80', candidates[0].offset - 34),
             'Expected the measured blind boss parameter alias')
        at = candidates[0].offset + 31
    else:
        need(len(lengths) == 1 and lengths[0]+136 < sketch, 'Expected the measured blind boss parameter block')
        at = lengths[0]+88
    r1, r2 = (unpack_from('<d', history, at+n)[0] for n in (0, 24))
    h1, h2 = (unpack_from('<d', history, at+n)[0] for n in (-31, 40))
    need(history[at-20:at-17] == b'\x1b\x00\x00' and history[at+8:at+24] == bytes(16)
         and r1 == r2 and h1 == h2 and isfinite(r1) and r1 > 0 and isfinite(h1) and h1 > 0
         and (outer_m is None or near(r1, outer_m))
         and (depth_m is None or near(h1, depth_m)),
         'Blind boss support radius and depth disagree')
    return r1, h1


def index_slot(payload, value):
    hits = tuple(INDEX.finditer(payload))
    need(len(hits) == 1 and payload.count(b'Name="Fillet1"') == 1, 'Expected one owned Fillet1 D1 keyword')
    hit, = hits
    need(hit[1] in (imperial_text(value), f'R{value/.0254:.2f}'.encode('ascii')),
         'The native Fillet1 search index disagrees with D1')
    return hit.span(1)


def imperial_text(value):
    return f'R{value/.0254:.2f}'.rstrip('0').rstrip('.').encode('ascii')


@dataclass(frozen=True)
class Fillet:
    value_m: float
    offset: int
    pmi: int
    outer_m: float
    depth_m: float


def geometry_values(radius, outer, depth):
    major = outer-radius
    return ((RADIUS, radius), (MAJOR, major), (NEG_MAJOR, -major), (TANGENT_Z, depth-radius))


def inspect_fillet(streams, outer_m=None, depth_m=None):
    """Bind Fillet1 radius, boss support, display placement and PMI in metres."""
    need({RF, PMI, KEYWORDS} <= streams.keys() and (outer_m is None or (isfinite(outer_m) and outer_m > 0))
         and (depth_m is None or (isfinite(depth_m) and depth_m > 0)),
         'Expected the native fillet records and positive blind boss dimensions')
    history = streams[RF]
    names, classes = read_names(history), read_classes(history)
    outer, depth = boss_placement(history, names, classes, outer_m, depth_m)
    mirror, fillet = owner(names, 48, 'Mirror1'), owner(names, 50, 'Fillet1')
    need(mirror < fillet and history.startswith(declare('Fillet_c'), fillet-14),
         'Unexpected terminal native fillet owner')
    candidates = [item for item in names if item.offset > fillet and item.value == 'D1']
    need(len(candidates) == 1, 'Expected the terminal Fillet1 D1 dimension')
    matches = [item for item in read_scalars(history, names) if item.name_offset == candidates[0].offset]
    need(len(matches) == 1 and matches[0].object_id == 49, 'Expected one owned Fillet1 radius scalar')
    scalar, = matches
    at, value = scalar.offset, scalar.value
    parameter = declare('ThreeDRadiusDim_c')
    alias = history[at-34:at-32]
    need(at-fillet in (1468, 1491, 1515) and at-scalar.name_offset == 32 and len(history)-at == 2190
         and history.startswith(parameter, at-61) and
         (alias == b'\x0b\x81' or (alias == b'\xda\x80' and has_outer_dimension_cache(history))),
         'Unmeasured native constant fillet dimension layout')
    need(isfinite(value) and 0 < value < min(outer, depth)
         and all(near(unpack_from('<d', history, at+n)[0], wanted)
                 for offsets, wanted in geometry_values(value, outer, depth) for n in offsets),
         'Native fillet radius copies and tangent placement disagree')
    pmi = streams[PMI]
    need(len(pmi) == 12288 and pmi.startswith(b"unqlite\xdb|'\x12"), 'Unexpected native fillet PMI page')
    pmi_at = caption_offset(pmi, b'D1@Fillet1', b'R<DIM>', b'Radial', dimension_type=1)
    need(near(unpack_from('>d', pmi, pmi_at)[0], value), 'Native Fillet1 PMI differs from D1')
    index_slot(streams[KEYWORDS], value)
    return Fillet(value, at, pmi_at, outer, depth)


def fillet_replacements(streams, old_fillet, new_fillet_m, outer_m, depth_m):
    """Return changed expanded Fillet1 RF/PMI/Keywords; check the solid separately."""
    need(inspect_fillet(streams, outer_m, depth_m) == old_fillet, 'The fillet source changed before write')
    need(isfinite(new_fillet_m) and 0 < new_fillet_m < min(old_fillet.outer_m, old_fillet.depth_m),
         'The requested fillet radius must fit inside its supporting boss')
    if near(new_fillet_m, old_fillet.value_m):
        return {}
    history = bytearray(streams[RF])
    for offsets, value in geometry_values(new_fillet_m, old_fillet.outer_m, old_fillet.depth_m):
        for at in offsets:
            pack_into('<d', history, old_fillet.offset+at, value)
    pmi = bytearray(streams[PMI])
    pack_into('>d', pmi, old_fillet.pmi, new_fillet_m)
    keywords = streams[KEYWORDS]
    start, stop = index_slot(keywords, old_fillet.value_m)
    text = imperial_text(new_fillet_m)
    if text == imperial_text(old_fillet.value_m):
        text = keywords[start:stop]
    changes = {RF: bytes(history), PMI: bytes(pmi), KEYWORDS: keywords[:start]+text+keywords[stop:]}
    checked = inspect_fillet(streams | changes, outer_m, depth_m)
    need(checked == Fillet(new_fillet_m, old_fillet.offset, old_fillet.pmi, old_fillet.outer_m, old_fillet.depth_m),
         'The edited Fillet1 did not match its typed owners')
    return {name: payload for name, payload in changes.items() if payload != streams[name]}
