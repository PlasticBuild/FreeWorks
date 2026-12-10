# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the mouth dimension of the measured native through-all Countersink."""

from hashlib import sha256
from math import isfinite, pi
from pathlib import Path
from struct import pack_into, unpack_from
from xml.etree.ElementTree import ParseError, fromstring
from xml.sax.saxutils import escape
from zlib import decompressobj

from .native_counterbore_pmi import PMI, caption_offset
from .native_counterbore_write_records import (
    AXIS, CENTRE, HISTORY, KEYWORDS, PARTITION, PLATE, encode_partition, graph_differences,
    keyword_previous_text, near, partition_graph, require, tools, vector_near,
)
from .sldtree.archive import read_names, read_scalars
from .sldtree.counterbore_history import position
from .sldtree.countersink_history import DIMENSIONS, IDENTITIES, section
from .sldtree.selected_contour_records import declaration, node_name


SOURCE_SHA256 = 'c6152b1a14f0cd0dff3423f55d5a637bca3b45c5c61e809f66192979cbf53a3c'
SOURCE_MOUTHS = {
    SOURCE_SHA256:12.5,
    'b8ed5b906ae7ad3d5d97cacd838969c5a5f2dffff01903a56f8d83839a33fa95':13.75,
}
THROUGH = .0066
HEIGHT = PLATE[2]/1000
ANGLE = pi/2
# These fixed operands preserve the verified 90-degree history bytes across math libraries.
SIN_HALF = float.fromhex('0x1.6a09e667f3bcdp-1')
TAN_HALF = float.fromhex('0x1.fffffffffffffp-1')
GHOST = 'Contents/Config-0-GhostPartition'
CAPTIONS = (
    (b'Thru Hole Dia.@Sketch3',b'<MOD-DIAM><DIM>'), (b'Thru Hole Depth@Sketch3',b'<DIM>'),
    (b"Near C'Sink Dia.@Sketch3",b'<MOD-DIAM><DIM>'), (b"Near C'Sink Angle@Sketch3",b'<DIM>',b'Angle'),
)
RF_SCALARS = (40388,40837,41288,41741)


def depth(mouth):
    return (mouth-THROUGH)/(2*TAN_HALF)


def validate_diameter(mm):
    clear = min(AXIS[0],PLATE[0]-AXIS[0],AXIS[1],PLATE[1]-AXIS[1])
    require(isfinite(mm) and THROUGH*1000<mm<2*clear and 0<depth(mm/1000)<HEIGHT,
            'The countersink mouth must exceed the through diameter and fit inside the original Pad')


def source_mouth(archive):
    millimetres = SOURCE_MOUTHS.get(sha256(archive.data).hexdigest())
    require(millimetres is not None, 'Countersink Save As requires the measured native mouth source')
    return millimetres


def history_layout(data,mouth):
    names = read_names(data)
    owners = {}
    for name,identity in IDENTITIES.items():
        hit, = [row for row in names if row.value==name and row.object_id==identity]
        owners[name] = hit.offset
    sketch = owners['Sketch3']
    offset = sketch-20744
    require(len(data)==52921+offset and abs(offset)<1024 and data.count(declaration('moHoleWzd_c'))==1
            and owners['Sketch1']==6097 and owners['Boss-Extrude1']==12161
            and owners['Sketch2']<owners['Countersink1']<owners['3DSketch1']<sketch,
            'Unexpected native countersink history framing')
    for name,marker in (('Sketch2',b'\xbe\x80'),('Sketch3',b'\xbe\x80'),
                        ('Countersink1',declaration('moHoleWzd_c')),('3DSketch1',declaration('mo3DProfileFeature_c'))):
        require(data.startswith(marker+node_name(name),owners[name]-len(marker)), f'Unexpected native {name} owner class')
    center = position(data,owners,HEIGHT,0,hole_name='Countersink1')
    require(vector_near(center,(*CENTRE,HEIGHT)), 'Unexpected native countersink position or Pad support')
    names_by_at = {row.offset:row.value for row in names}
    scalars = read_scalars(data,names)
    for (identity,label,_kind),at in zip(DIMENSIONS,RF_SCALARS,strict=True):
        value, = [row for row in scalars if row.object_id==identity and names_by_at.get(row.name_offset)==label]
        require(value.offset==at+offset, f'Unexpected native countersink drive position for {label}')
    dims = section(data,owners,names,scalars,center)
    require(vector_near((dims['through_diameter_mm']/1000,dims['through_depth_mm']/1000,
                         dims['countersink_diameter_mm']/1000,dims['countersink_angle_deg']),
                        (THROUGH,HEIGHT,mouth,90.)), 'Unexpected native countersink driving dimensions')
    return offset


def history_edit(data,old,new,offset):
    fields = (
        ((41288,48781,48805),old,new),
        ((21631,47100,48563,48587,50089),old/2,new/2),
        ((22239,48611,48635,50041),-old/2,-new/2),
        ((21477,22105,45689,45737,50073,50121),depth(old),depth(new)),
        ((50145,),old/(2*TAN_HALF),new/(2*TAN_HALF)),
        ((50740,50756),old/(2*SIN_HALF),new/(2*SIN_HALF)),
    )
    changed = bytearray(data)
    for positions,before,after in fields:
        for at in positions:
            site = at+offset
            require(near(unpack_from('<d',data,site)[0],before), f'Unexpected native countersink operand at {site}')
            pack_into('<d',changed,site,after)
    return bytes(changed)


def keyword_edit(data,old,new):
    xml = data.index(b'<?xml')
    root = fromstring(data[xml:])
    wizard = root.find("./HoleWizard[@Name='Countersink1']")
    profile = root.find("./Sketch[@Name='Sketch3']")
    require(wizard is not None and profile is not None and wizard.get('id')=='39' and profile.get('id')=='36'
            and (wizard.get('DissectableChildren') or '').split()==['36'], 'Unexpected countersink keyword owners')
    row, = [node for node in profile.findall('Dimension') if node.get('Name')=="Near C'Sink Dia."]
    previous = keyword_previous_text(row.text,old,'<MOD-DIAM>')
    updated = f'{round(new*1000/25.4*100)/100:.2f}'
    anchor = b'<Dimension Name="Near C\'Sink Dia.">'
    diameter = escape('<MOD-DIAM>').encode('ascii')
    old_row = anchor+diameter+previous.encode('ascii')+b'</Dimension>'
    begin = data.index(b'<Sketch id="36" Name="Sketch3"',xml)
    end = data.index(b'</Sketch>',begin)
    require(data.count(old_row)==1 and old_row in data[begin:end], 'Unbound Sketch3 countersink mouth keyword')
    return data.replace(old_row,anchor+diameter+updated.encode('ascii')+b'</Dimension>',1)


def pmi_edit(data,old,new):
    require(len(data)==12288 and data.startswith(b"unqlite\xdb|'\x12"), 'Unexpected native countersink PMI pages')
    fields = tuple(caption_offset(data,*caption) for caption in CAPTIONS)
    require(all(near(unpack_from('>d',data,offset)[0],value) for offset,value in
                zip(fields,(THROUGH,HEIGHT,old,ANGLE),strict=True)), 'Unexpected native countersink PMI value')
    changed = bytearray(data)
    pack_into('>d',changed,fields[2],new)
    return bytes(changed)


def guard_ghost(data,primary):
    _,graph_codec = tools()
    frame, = unpack_from('<I',data)
    length,packed = unpack_from('<II',data,20)
    require(data[4:20]==graph_codec['ZLB_GUID'] and frame==32+packed and frame+4==len(data)
            and data[28+packed:]==bytes(8), 'Unexpected countersink ghost partition framing')
    decoder = decompressobj()
    ghost = decoder.decompress(data[28:28+packed],length+1)
    require(decoder.eof and not decoder.unused_data and not decoder.unconsumed_tail
            and len(ghost)==length and ghost and ghost!=primary, 'Unexpected countersink ghost partition payload')


def geometry(graph,expanded,mouth):
    require(len(expanded)==10006 and len(graph.nodes)==269, 'Unexpected native countersink graph size')
    kinds = {kind:[node for node in graph.nodes.values() if node.kind==kind] for kind in (12,13,14,31,50,51,52,133)}
    require(tuple(map(len,kinds.values()))==(1,2,8,3,6,1,1,11), 'Expected eight-face native countersink topology')
    junction = HEIGHT-depth(mouth)
    roles = {}
    axis = (0.,0.,1.)
    for role,radius,height in (('bottom',THROUGH/2,0.),('junction',THROUGH/2,junction),('mouth',mouth/2,HEIGHT)):
        circle, = [node for node in kinds[31] if near(graph.value(node,'radius'),radius)
                   and vector_near(graph.value(node,'centre'),(*CENTRE,height))
                   and vector_near(graph.value(node,'normal'),axis)]
        edge, = [node for node in kinds[133] if graph.value(node,'basis_curve').target==circle.identity.target
                 and all(vector_near(graph.value(node,point),(CENTRE[0]+radius,CENTRE[1],height))
                         for point in ('point_1','point_2'))]
        roles[role] = circle.identity.target
        roles[role+'_edge'] = edge.identity.target
    cylinder, = kinds[51]
    cone, = kinds[52]
    for node,radius in ((cylinder,THROUGH/2),(cone,mouth/2)):
        require(near(graph.value(node,'radius'),radius) and vector_near(graph.value(node,'pvec'),(*CENTRE,HEIGHT))
                and vector_near(graph.value(node,'axis'),axis), 'Unexpected native countersink surface')
    require(vector_near(graph.value(cone,'x_axis'),(1.,0.,0.))
            and near(graph.value(cone,'sin_half_angle'),SIN_HALF)
            and near(graph.value(cone,'cos_half_angle'),SIN_HALF), 'Unexpected native countersink cone angle')
    roles['cone'] = cone.identity.target
    surfaces = (*kinds[50],cylinder,cone)
    require({graph.value(node,'surface').target for node in kinds[14]}=={node.identity.target for node in surfaces},
            'Native countersink faces lost their surface references')
    planes = set()
    limits = tuple(mm/1000 for mm in PLATE)
    for plane in kinds[50]:
        normal,point = (graph.value(plane,name) for name in ('normal','pvec'))
        at, = [index for index,value in enumerate(normal) if near(abs(value),1.)]
        side, = [index for index,value in enumerate((0.,limits[at])) if near(point[at],value)]
        require(all(-1e-12<=coordinate<=limit+1e-12 for coordinate,limit in zip(point,limits,strict=True)),
                'Native countersink face lies outside the measured Pad')
        planes.add((at,side))
    require(len(planes)==6, 'Changed original countersink Pad bounds')
    return roles


def partition_edit(xt,data,ghost,old,new):
    _,graph_codec = tools()
    original,expanded,tail = partition_graph(xt,data)
    guard_ghost(ghost,expanded)
    roles = geometry(original,expanded,old)
    graph = graph_codec['decode'](xt,expanded)
    junction = HEIGHT-depth(new)
    changes = {
        (roles['junction'],'centre'):[*CENTRE,junction],
        (roles['mouth'],'radius'):new/2,
        (roles['cone'],'radius'):new/2,
    }
    for role in ('junction_edge','mouth_edge'):
        key = roles[role]
        for field in ('point_1','point_2'):
            x,y,z = graph.value(graph.nodes[key],field)
            changes[key,field] = [x,y,junction] if role=='junction_edge' else [CENTRE[0]+new/2,y,z]
    for (identity,field),value in changes.items():
        graph.set_value(graph.nodes[identity],field,value)
    require({(identity,field) for identity,field,_,_ in graph_differences(original,graph)}==changes.keys(),
            'Countersink edit changed unintended primary geometry fields')
    updated,payload = encode_partition(xt,graph,expanded,tail)
    checked,reopened,unmodified = partition_graph(xt,updated)
    require(reopened==payload and unmodified==tail and geometry(checked,reopened,new)==roles,
            'The edited countersink geometry failed exact readback')
    return updated


def build(archive,xt,millimetres):
    validate_diameter(millimetres)
    old,new = source_mouth(archive)/1000,millimetres/1000
    if near(old,new):
        return archive.data
    codec,_ = tools()
    base = {name:row.expanded for name,row in archive.streams.items()}
    try:
        offset = history_layout(base[HISTORY],old)
        edits = {HISTORY:history_edit(base[HISTORY],old,new,offset),
                 KEYWORDS:keyword_edit(base[KEYWORDS],old,new),PMI:pmi_edit(base[PMI],old,new),
                 PARTITION:partition_edit(xt,base[PARTITION],base[GHOST],old,new)}
        require(history_layout(edits[HISTORY],new)==offset, 'Countersink history did not retain its editable drivers')
    except (IndexError,KeyError,ParseError) as error:
        raise ValueError('Missing or malformed native countersink data') from error
    result = codec['rewrite_archive'](archive,edits,relocate=True)
    checked = codec['parse_archive'](result)
    require({name:row.expanded for name,row in checked.streams.items()}=={**base,**edits},
            'The native countersink archive failed exact readback')
    return result


def write(archive,target,xt,millimetres):
    data = build(archive,xt,millimetres)
    with Path(target).open('xb') as stream:
        stream.write(data)
