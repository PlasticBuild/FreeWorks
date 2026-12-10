# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and retarget the measured one-direction LPattern1 count metadata."""

from dataclasses import dataclass, replace
import re
from struct import pack_into, unpack_from

from .native_counterbore_pmi import caption_offset
from .sldtree.archive import read_names


RF = 'Contents/Config-0-ResolvedFeatures'
PMI = 'Contents/PMISemanticDataDB'
KEYWORDS = 'swXmlContents/KeyWords'
INTEGER = b'\xff\xff\x01\x00\x14\x00moIntegerParameter_c'
PATTERN = b'\xff\xff\x01\x00\x0c\x00moLPattern_c'
INDEX = re.compile(rb'<Feature id="47" Name="LPattern1" Type="LPattern">([^<]*(?:<Dimension Name="D[13]">'
                   rb'[0-9.]+</Dimension>){2})</Feature>')
D1 = re.compile(rb'<Dimension Name="D1">([0-9]+)</Dimension>')
EDITABLE_COUNTS = (2, 3, 4)


def need(condition, error):
    if not condition:
        raise ValueError(error)


@dataclass(frozen=True)
class Count:
    count: int
    rf: int
    display: tuple[int, int]
    pmi: int


def index_slot(data, count):
    rows = tuple(INDEX.finditer(data))
    need(len(rows) == 1 and data.count(b'Name="LPattern1"') == 1,
         'Expected one native LPattern1 keyword owner')
    values = tuple(D1.finditer(data, *rows[0].span(1)))
    need(len(values) == 1 and values[0][1] == str(count).encode('ascii'),
         'The native pattern keyword count disagrees')
    return values[0].span(1)


def inspect_count(streams):
    """Read the owned D1 integer, both display copies, PMI and Keywords."""
    need({RF, PMI, KEYWORDS} <= streams.keys(), 'Expected the measured native pattern metadata members')
    history = streams[RF]
    names = read_names(history)
    roles = ((40, 'Cut-Extrude1'), (47, 'LPattern1'), (48, 'Mirror1'), (50, 'Fillet1'))
    owners = []
    for identity, name in roles:
        hits = [item for item in names if item.value == name]
        need(len(hits) == 1 and hits[0].object_id == identity, f'Unexpected native {name} owner')
        owners.append(hits[0].offset)
    cut, pattern, mirror, fillet = owners
    need(cut < pattern < mirror < fillet and history.startswith(PATTERN, pattern-18),
         'Unexpected native LPattern1 order or declaration')
    d1 = [item.offset for item in names if pattern < item.offset < mirror and item.value == 'D1']
    d2 = [item.offset for item in names if pattern < item.offset < mirror and item.value == 'D2']
    need(len(d1) == len(d2) == 1 and history.startswith(INTEGER, d1[0]-26),
         'Missing owned native pattern counts')
    at = d1[0]+32
    copies = at+373, at+397
    need((at-pattern, mirror-pattern) in ((1588, 10679), (1615, 10706))
         and d2[0]-at == 3204 and d2[0]+43 < mirror
         and unpack_from('<IBHI', history, d2[0]+32) == (1, 0, 0, 43),
         'Expected the measured one-direction pattern')
    count, _, _, count_id = unpack_from('<IBHI', history, at)
    need(count_id == 41 and count >= 2 and all(unpack_from('<d', history, pos)[0] == count for pos in copies),
         'The measured native pattern count carriers disagree')
    pmi = streams[PMI]
    need(len(pmi) == 12288 and pmi.startswith(b"unqlite\xdb|'\x12"), 'Unexpected pattern PMI database')
    pmi_at = caption_offset(pmi, b'D1@LPattern1', b'<DIM>', b'', dimension_type=1)
    need(unpack_from('>d', pmi, pmi_at)[0] == count, 'The native pattern PMI count disagrees')
    index_slot(streams[KEYWORDS], count)
    return Count(count, at, copies, pmi_at)


def count_replacements(streams, old_count, new_count):
    """Return the measured count metadata changes for each expanded member."""
    need(inspect_count(streams) == old_count, 'The pattern count source changed before write')
    result = replace_count_slots(streams, old_count, new_count)
    need(inspect_count(streams | result) == replace(old_count, count=new_count),
         'The new typed count failed readback')
    return result


def replace_count_slots(streams, old_count, new_count):
    """Write the five slots already checked by a release-specific inspector."""
    need(type(new_count) is int and old_count.count in EDITABLE_COUNTS and new_count in EDITABLE_COUNTS,
         'Expected a measured count of two, three or four')
    if new_count == old_count.count:
        return {}
    history = bytearray(streams[RF])
    pack_into('<I', history, old_count.rf, new_count)
    for at in old_count.display:
        pack_into('<d', history, at, new_count)
    pmi = bytearray(streams[PMI])
    pack_into('>d', pmi, old_count.pmi, new_count)
    keywords = streams[KEYWORDS]
    start, stop = index_slot(keywords, old_count.count)
    return {RF: bytes(history), PMI: bytes(pmi),
              KEYWORDS: keywords[:start]+str(new_count).encode('ascii')+keywords[stop:]}
