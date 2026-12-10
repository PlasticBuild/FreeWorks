# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit through diameter in the measured native counterbore source records."""

from hashlib import sha256
from math import isfinite
from pathlib import Path
from struct import pack_into, unpack_from
from xml.etree.ElementTree import fromstring

from .native_counterbore_write_records import (
    CENTRE, COUNTERBORE_MM, HISTORY, KEYWORDS, PARTITION, SHOULDER, SOURCE_SHA256,
    encode_partition, graph_differences, guard_counterbore_graph, keyword_previous_text, near, partition_graph,
    require, tools, vector_near,
)


SOURCE_LAYOUTS = {
    SOURCE_SHA256: (6.6, 0),
    '25e450d1b0b05eaa76ad0449b69eb9081f3b4ef97136320d2e2bdca71811ad0f': (7.15, 15),
}
PMI = 'Contents/PMISemanticDataDB'
REPLACEMENTS = (HISTORY, PARTITION, KEYWORDS, PMI)
RF_DIAMETER = (37171, 42080, 42104)
RF_RADII = ((21327, 1), (21489, 1), (41910, 1), (41934, 1), (43363, 1), (46313, 1),
            (41862, -1), (41886, -1))
POINT_FIELDS = ((50, 'point_1', SHOULDER), (50, 'point_2', SHOULDER),
                (126, 'point_1', 0.), (126, 'point_2', 0.), (162, 'pvec', SHOULDER))
PMI_OFFSET = 9257
DIMENSION_LABEL = 'Thru Hole Dia.'


def validate_diameter(through_mm):
    require(isfinite(through_mm) and 0 < through_mm < COUNTERBORE_MM,
            'Through diameter must be positive and smaller than the counterbore')


def history_edit(data, old, new, displacement):
    require(len(data) == 49076 + displacement and data.count(b'moHoleWzd_c') == 1,
            'Unexpected native through-hole history framing')
    fields = [(offset, old, new) for offset in RF_DIAMETER]
    fields += [(offset, sign * old / 2, sign * new / 2) for offset, sign in RF_RADII]
    result = bytearray(data)
    for offset, previous, updated in fields:
        at = offset + displacement
        require(near(unpack_from('<d', data, at)[0], previous), f'Unmeasured through dimension at byte {at}')
        pack_into('<d', result, at, updated)
    return bytes(result)


def keyword_display(metres):
    return f'{metres / .0254:.2f}'


def keyword_edit(data, old, new):
    xml_at = data.index(b'<?xml')
    tree = fromstring(data[xml_at:])
    wizard = tree.find("./HoleWizard[@Name='Counterbore1']")
    sketch = tree.find("./Sketch[@Name='Sketch3']")
    require(wizard is not None and sketch is not None and wizard.get('id') == '39' and
            sketch.get('id') == '36' and wizard.get('DissectableChildren') == '36',
            'Unexpected through-hole keyword owners')
    row, = [entry for entry in sketch.findall('./Dimension') if entry.get('Name') == DIMENSION_LABEL]
    previous = keyword_previous_text(row.text,old,'<MOD-DIAM>')
    updated = keyword_display(new)
    prefix = b'<Dimension Name="Thru Hole Dia.">&lt;MOD-DIAM&gt;'
    literal = prefix + previous.encode('ascii') + b'</Dimension>'
    begin = data.index(b'<Sketch id="36" Name="Sketch3"', xml_at)
    end = data.index(b'</Sketch>', begin)
    require(data.count(literal) == 1 and literal in data[begin:end], 'Unbound Sketch3 through-hole keyword')
    return data.replace(literal, prefix + updated.encode('ascii') + b'</Dimension>', 1)


def pmi_edit(data, old, new):
    end = PMI_OFFSET + 8
    require(len(data) == 12288 and data.startswith(b'unqlite') and
            data[PMI_OFFSET - 7:PMI_OFFSET] == b'\xa5value\xcb' and
            data.startswith(b'\xa7dimText\xaf<MOD-DIAM><DIM>', end) and near(unpack_from('>d', data, PMI_OFFSET)[0], old),
            'Unexpected native through-diameter semantic record')
    updated = bytearray(data)
    pack_into('>d', updated, PMI_OFFSET, new)
    return bytes(updated)


def guard_shoulders(graph, radius):
    for key, field, height in POINT_FIELDS:
        node = graph.nodes[key]
        expect = (CENTRE[0] + radius, CENTRE[1], height)
        require(node.kind == (50 if key == 162 else 133) and vector_near(graph.value(node, field), expect),
                'The through-hole endpoint and shoulder references differ from the measured topology')


def partition_edit(xt, data, old, new):
    _, graph_codec = tools()
    graph, expanded, tail = partition_graph(xt, data)
    guard_counterbore_graph(graph, expanded, through_m=old)
    guard_shoulders(graph, old / 2)
    edited = graph_codec['decode'](xt, expanded)
    for key in (128, 131, 170):
        edited.set_value(edited.nodes[key], 'radius', new / 2)
    for key, field, _height in POINT_FIELDS:
        old_point = edited.value(edited.nodes[key], field)
        point = [CENTRE[0] + new / 2, *old_point[1:]]
        edited.set_value(edited.nodes[key], field, point)
    expected = sorted([(key, field) for key, field, _height in POINT_FIELDS] +
                      [(key, 'radius') for key in (128, 131, 170)])
    require(sorted((key, name) for key, name, _old, _new in graph_differences(graph, edited)) == expected,
            'Native through edit changed data outside the measured cylinder, circles and shoulder references')
    updated, raw = encode_partition(xt, edited, expanded, tail)
    reopened, uncompressed, reopened_tail = partition_graph(xt, updated)
    guard_counterbore_graph(reopened, uncompressed, through_m=new)
    guard_shoulders(reopened, new / 2)
    require(reopened.nodes == edited.nodes and uncompressed == raw and reopened_tail == tail,
            'The edited native through body failed exact readback')
    return updated


def build(archive, xt, through_mm):
    validate_diameter(through_mm)
    layout = SOURCE_LAYOUTS.get(sha256(archive.data).hexdigest())
    require(layout is not None, 'Through-diameter Save As requires a measured native through-hole source')
    old_mm, displacement = layout
    if near(through_mm / 1000, old_mm / 1000):
        return archive.data
    old, new = old_mm / 1000, through_mm / 1000
    base = {name: stream.expanded for name, stream in archive.streams.items()}
    require(all(name in base for name in REPLACEMENTS), 'The through-hole source lost a required stream')
    changes = {HISTORY: history_edit(base[HISTORY], old, new, displacement),
               KEYWORDS: keyword_edit(base[KEYWORDS], old, new),
               PMI: pmi_edit(base[PMI], old, new),
               PARTITION: partition_edit(xt, base[PARTITION], old, new)}
    codec, _ = tools()
    data = codec['rewrite_archive'](archive, changes, relocate=True)
    checked = codec['parse_archive'](data)
    require({name: stream.expanded for name, stream in checked.streams.items()} == {**base, **changes},
            'The rewritten native through archive failed exact readback')
    return data


def write(archive, target, xt, through_mm):
    data = build(archive, xt, through_mm)
    with Path(target).open('xb') as destination:
        destination.write(data)
