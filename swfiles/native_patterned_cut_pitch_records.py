# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and update the measured one-direction LPattern1 pitch outside the partition."""

from dataclasses import dataclass
from math import isclose, isfinite
import re
from struct import pack_into, unpack_from

from .native_counterbore_pmi import caption_offset
from .native_patterned_cut_count_records import INDEX as PATTERN_INDEX, inspect_count
from .sldtree.archive import has_outer_dimension_cache, read_names, read_scalars


RF = 'Contents/Config-0-ResolvedFeatures'
KEYWORDS = 'swXmlContents/KeyWords'
PMI = 'Contents/PMISemanticDataDB'
COPIES = (0, 389, 413, 559, 583)
SEED = 31
COPY = 55
PATTERN_STAMP = b'\xff\xff\x01\x00\x0c\x00moLPattern_c'
DIMENSION_INDEX = re.compile(rb'<Dimension Name="(D[13])">([0-9.]+)</Dimension>')
OWNERS = ((40, 'Cut-Extrude1'), (47, 'LPattern1'), (48, 'Mirror1'), (50, 'Fillet1'))


def need(condition, error):
    if not condition:
        raise ValueError(error)


def near(a, b):
    return isclose(a, b, rel_tol=0., abs_tol=2e-13)


@dataclass(frozen=True)
class Pitch:
    value_m: float
    offset: int
    pmi: int


def index_slot(payload, value, count=2):
    hits = tuple(PATTERN_INDEX.finditer(payload))
    need(len(hits) == 1 and payload.count(b'Name="LPattern1"') == 1, 'Expected one native LPattern1 index')
    dimensions = tuple(DIMENSION_INDEX.finditer(payload, hits[0].start(1), hits[0].end(1)))
    fields = {field[1]: field[2] for field in dimensions}
    need(len(dimensions) == 2 and fields.get(b'D1') == str(count).encode('ascii') and fields.get(b'D3') in (
        imperial_text(value), f'{value / .0254:.2f}'.encode('ascii')),
        'The pattern count or pitch index disagrees')
    return next(field.span(2) for field in dimensions if field[1] == b'D3')


def imperial_text(value):
    return f'{value / .0254:.2f}'.rstrip('0').rstrip('.').encode('ascii')


def inspect_pitch(streams, cut_x_m):
    """Bind the owned native D3, copied coordinates, Keywords and PMI in metres."""
    return _inspect_pitch(streams, cut_x_m, inspect_count(streams))


def _inspect_pitch(streams, cut_x_m, count):
    need({RF, KEYWORDS, PMI} <= streams.keys() and isfinite(cut_x_m) and cut_x_m > 0,
         'Expected the native pattern records and a positively offset Sketch2')
    history = streams[RF]
    names = read_names(history)
    offsets = []
    for ident, label in OWNERS:
        candidates = [item for item in names if item.value == label]
        need(len(candidates) == 1 and candidates[0].object_id == ident,
             f'The native {label} owner is missing or ambiguous')
        offsets.append(candidates[0].offset)
    cut, pattern, mirror, fillet = offsets
    need(cut < pattern < mirror < fillet and history.startswith(PATTERN_STAMP, pattern-18),
         'Unexpected pattern and downstream owner order')
    labels = {item.offset: item.value for item in names if pattern < item.offset < mirror}
    matches = [item for item in read_scalars(history, names) if labels.get(item.name_offset) == 'D3']
    need(len(matches) == 1 and matches[0].object_id == 42, 'Expected one owned D3 pitch scalar')
    scalar = matches[0]
    at, pitch = scalar.offset, scalar.value
    parameter = history[at-40:at-22]
    known_parameter = parameter == bytes.fromhex('0981010000000b810480fffeff0244003300') or (
        parameter in (bytes.fromhex('118101000000da800480fffeff0244003300'),
                      bytes.fromhex('168101000000da800480fffeff0244003300'))
        and has_outer_dimension_cache(history))
    need((at-pattern, mirror-pattern) in ((3088, 10679), (3115, 10706))
         and at-count.rf == 1500 and at-scalar.name_offset == 32
         and known_parameter,
         'Unmeasured native LPattern1 parameter layout')
    need(isfinite(pitch) and pitch > 0 and all(near(unpack_from('<d', history, at+n)[0], pitch) for n in COPIES),
         'Redundant native pitch values disagree')
    source = unpack_from('<3d', history, at+SEED)
    placed = unpack_from('<3d', history, at+COPY)
    need(all(map(isfinite, (*source, *placed))) and near(source[0], cut_x_m)
         and near(placed[0], source[0]+pitch) and placed[1:] == source[1:] and near(source[2], 0),
         'Pattern points do not describe the measured positive X translation')
    pmi = streams[PMI]
    need(len(pmi) == 12288 and pmi.startswith(b"unqlite\xdb|'\x12"), 'Unexpected native linear-pattern PMI page')
    pmi_at = caption_offset(pmi, b'D3@LPattern1', b'<DIM>', dimension_type=1)
    need(near(unpack_from('>d', pmi, pmi_at)[0], pitch), 'Native PMI pitch differs from D3')
    index_slot(streams[KEYWORDS], pitch, count.count)
    return Pitch(pitch, at, pmi_at)


def pitch_replacements(streams, old_pitch, new_pitch_m, cut_x_m):
    """Return changed expanded RF/PMI/Keywords. Check resulting solid separately."""
    count = inspect_count(streams)
    need(_inspect_pitch(streams, cut_x_m, count) == old_pitch, 'The pitch source changed before the write')
    need(isfinite(new_pitch_m) and new_pitch_m > 0, 'Expected a positive pattern pitch in metres')
    if near(new_pitch_m, old_pitch.value_m):
        return {}
    history = bytearray(streams[RF])
    at = old_pitch.offset
    for relative in COPIES:
        pack_into('<d', history, at+relative, new_pitch_m)
    source_x, = unpack_from('<d', history, at+SEED)
    pack_into('<d', history, at+COPY, source_x+new_pitch_m)
    pmi = bytearray(streams[PMI])
    pack_into('>d', pmi, old_pitch.pmi, new_pitch_m)
    keywords = streams[KEYWORDS]
    start, end = index_slot(keywords, old_pitch.value_m, count.count)
    changes = {RF: bytes(history), PMI: bytes(pmi),
               KEYWORDS: keywords[:start]+imperial_text(new_pitch_m)+keywords[end:]}
    updated = streams | changes
    checked_count = inspect_count(updated)
    need(checked_count == count and _inspect_pitch(updated, cut_x_m, checked_count) == Pitch(new_pitch_m, at, old_pitch.pmi),
         'The edited pitch did not match its typed owners')
    return {name: payload for name, payload in changes.items() if payload != streams[name]}
