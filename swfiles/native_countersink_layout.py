# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify compatible native countersink archives from typed feature and solid records."""

from dataclasses import dataclass
from math import radians
from struct import error as StructError, unpack_from
from xml.etree.ElementTree import ParseError, fromstring

from .native_counterbore_layout import FOLDERS, xml_configuration
from .native_counterbore_pmi import PMI, caption_offset
from .native_countersink_drive_records import Dimensions, geometry, qualify_history, validate_dimensions
from .native_countersink_records import (
    CAPTIONS, CENTRE, GHOST, HEIGHT, HISTORY, KEYWORDS, PARTITION, RF_SCALARS,
    guard_ghost, keyword_previous_text, near, partition_graph, require, vector_near,
)
from .sldtree.archive import read_names, read_scalars
from .sldtree.counterbore_history import coincidence, native_string, position
from .sldtree.countersink_history import DIMENSIONS, IDENTITIES, section
from .sldtree.keywords import read_history
from .sldtree.selected_contour_records import declaration, node_name


FEATURE_TYPES = {
    'Sketch1':'Sketch','Boss-Extrude1':'Boss-Extrude','Sketch2':'Sketch','Sketch3':'Sketch',
    '3DSketch1':'3DSketch','Countersink1':'HoleWizard',
}


@dataclass(frozen=True)
class SourceLayout:
    dimensions: Dimensions
    displacement: int


def bound_owner(names,name,identity):
    matches = [row.offset for row in names if row.value==name and row.object_id==identity]
    require(len(matches)==1, f'Expected one native countersink feature owner for {name}')
    return matches[0]


def settings(streams,history):
    rows = read_history(streams,[])
    modeling_types = {row['name']:row for row in rows if row['kind'] not in FOLDERS}
    require(len(modeling_types)==len(IDENTITIES) and set(modeling_types)==IDENTITIES.keys()
            and sum(row['kind'] not in FOLDERS for row in rows)==len(IDENTITIES),
            'Unexpected extra or duplicate native countersink modeling features')
    for name,feature in modeling_types.items():
        require(feature['source_id']==IDENTITIES[name] and feature['kind']==FEATURE_TYPES[name]
                and not feature['suppressed'], f'Unexpected native countersink feature type or identity on {name}')

    names = read_names(history)
    owners = {name:bound_owner(names,name,identity) for name,identity in IDENTITIES.items()}
    sketch = owners['Sketch3']
    displacement = sketch-20744
    require(abs(displacement)<1024 and len(history)-sketch==32177 and owners['Sketch1']==6097
            and owners['Boss-Extrude1']==12161 and history.count(declaration('moHoleWzd_c'))==1
            and owners['Sketch2']<owners['Countersink1']<owners['3DSketch1']<sketch
            and owners['3DSketch1']-owners['Countersink1']==84 and sketch-owners['3DSketch1']==1342,
            'Unqualified native countersink owner-relative RF layout')
    for name,tag in (('Sketch2',b'\xbe\x80'),('Sketch3',b'\xbe\x80'),
                     ('3DSketch1',declaration('mo3DProfileFeature_c')),('Countersink1',declaration('moHoleWzd_c'))):
        at = owners[name]
        require(history.startswith(tag+node_name(name),at-len(tag)),f'Unexpected native class of {name}')
    projection = native_string('Point1@Origin')
    start,end = owners['Sketch1'],owners['Boss-Extrude1']
    require(history.count(projection,start,end)==1 and
            history.count(coincidence(4,0,0),history.index(projection,start,end),end)==1,
            'The native countersink rectangle lost its origin binding')
    point = position(history,owners,HEIGHT,0,hole_name='Countersink1')
    require(vector_near(point,(*CENTRE,HEIGHT)), 'Unexpected native countersink center or support')
    scalars = read_scalars(history,names)
    labels = {row.offset:row.value for row in names}
    for (identity,label,_),base in zip(DIMENSIONS,RF_SCALARS,strict=True):
        row, = [row for row in scalars if row.object_id==identity and labels.get(row.name_offset)==label]
        require(row.offset==base+displacement,f'Unqualified native countersink driver position on {label}')
    dims = section(history,owners,names,scalars,point)
    values = Dimensions(dims['through_diameter_mm'],dims['countersink_diameter_mm'],dims['countersink_angle_deg'])
    validate_dimensions(values)
    qualify_history(history,values,displacement)
    return SourceLayout(values,displacement)


def check_captions(streams,values):
    keywords = streams[KEYWORDS]
    xml_at = keywords.index(b'<?xml')
    root = fromstring(keywords[xml_at:])
    wizard = root.find("./HoleWizard[@Name='Countersink1']")
    sketch = root.find("./Sketch[@Name='Sketch3']")
    require(wizard is not None and sketch is not None and wizard.get('id')=='39' and sketch.get('id')=='36'
            and wizard.get('DissectableChildren')=='36', 'The native countersink caption owners changed')
    captions = tuple((row.get('Name'),row.text) for row in sketch.findall('Dimension'))
    require(len(captions)==len(DIMENSIONS) and {name for name,_ in captions}=={name for _,name,_ in DIMENSIONS},
            'Unexpected native countersink display dimensions')
    labels = dict(captions)
    keyword_previous_text(labels['Thru Hole Dia.'],values.through/1000,'<MOD-DIAM>')
    keyword_previous_text(labels['Thru Hole Depth'],HEIGHT)
    keyword_previous_text(labels["Near C'Sink Dia."],values.mouth/1000,'<MOD-DIAM>')
    angle_text = labels["Near C'Sink Angle"]
    angle = values.angle
    require(angle_text.endswith('°') and abs(float(angle_text[:-1])-angle)<=.005000000001,
            'The native countersink angle display differs from its driver')
    pmi = streams[PMI]
    require(len(pmi)==12288 and pmi.startswith(b"unqlite\xdb|'\x12"),'Unknown native Countersink PMI pages')
    wanted = (values.through/1000,HEIGHT,values.mouth/1000,radians(angle))
    offsets = tuple(caption_offset(pmi,*caption) for caption in CAPTIONS)
    require(all(near(unpack_from('>d',pmi,at)[0],expected) for at,expected in zip(offsets,wanted,strict=True)),
            'The owned native countersink PMI differs from its drivers')


def inspect_layout(archive,xt):
    """Read the previous native drives and RF displacement without using a fixture digest."""
    streams = {name:row.expanded for name,row in archive.streams.items()}
    try:
        xml_configuration(streams)
        layout = settings(streams,streams[HISTORY])
        check_captions(streams,layout.dimensions)
        graph,expanded,_tail = partition_graph(xt,streams[PARTITION])
        guard_ghost(streams[GHOST],expanded)
        geometry(graph,expanded,layout.dimensions)
        return layout
    except (AttributeError,IndexError,KeyError,StructError,ParseError) as error:
        raise ValueError('Missing or malformed native countersink layout') from error
