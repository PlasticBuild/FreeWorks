# SPDX-License-Identifier: LGPL-2.1-or-later
"""Identify the supported native counterbore by its configuration and typed records."""

from dataclasses import dataclass
from struct import error as StructError, pack, unpack_from
from xml.etree.ElementTree import ParseError, fromstring

from . import native_counterbore_depth_records as depth
from . import native_counterbore_through_records as through
from . import native_counterbore_write_records as outer
from .native_counterbore_combined_records import Dimensions, geometry, validate_dimensions
from .native_counterbore_pmi import PMI, inspect_pmi
from .sldtree.archive import read_names, read_scalars
from .sldtree.counterbore_history import DIMENSIONS, IDENTITIES, position, section
from .sldtree.keywords import read_history
from .sldtree.selected_contour_records import declaration, node_name


MANIFEST = 'swXmlContents/Features'
NS = '{http://www.solidworks.com/sw2003/schema}'
EXPECTED_XML = {
    'Sketch1': 'Sketch', 'Boss-Extrude1': 'Boss-Extrude', 'Sketch2': 'Sketch',
    'Sketch3': 'Sketch', '3DSketch1': '3DSketch', 'Counterbore1': 'HoleWizard',
}
FOLDERS = {'Annotations', 'Surface Bodies', 'SOLIDWORKS Materials', 'Ambient', 'Directional', 'Equations',
           'Notes', 'Exploded Views', 'Markups', 'Sensors', 'Favorites', 'History', 'Selection Sets',
           'Lights and Cameras', 'Design Binder', 'Comments', 'Solid Bodies', 'Plane', 'Origin'}
SCALAR_SLOTS = (37171, 37620, 38061, 38504)
PART_CONFIG = 'Contents/Config-0'
DIMENSION_ROLES = ('through', 'thickness', 'counterbore', 'depth')


@dataclass(frozen=True)
class Layout:
    through_m: float
    thickness_m: float
    counterbore_m: float
    depth_m: float
    displacement: int
    section_alias: int
    pmi_offsets: tuple[int, ...]

    @property
    def dimensions(self):
        return Dimensions(self.through_m*1000,self.counterbore_m*1000,self.depth_m*1000)


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def xml_configuration(streams):
    features = streams[MANIFEST]
    root = fromstring(features[features.index(b'<?xml'):])
    require(root.tag == NS+'swSolidWorks' and root.get('swVersion') == '17000',
            'Unsupported native counterbore archive schema')
    files = root.findall(f'./{NS}swHeader/{NS}swFile')
    configurations = root.findall(f'./{NS}swConfigurationList/{NS}swConfiguration')
    models = root.findall(f'./{NS}swModelList/{NS}swModel')
    require(len(files)==len(configurations)==len(models)==1, 'Expected one native part and one configuration')
    file, config, model = files[0], configurations[0], models[0]
    require(file.get('swDocType')=='PART' and model.get('swFileRef')==file.get('id')
            and model.get('swConfigurationId')=='0' and model.get('swConfigurationName')=='Default'
            and config.get('swID')=='0' and config.get('swName')=='Default' and config.get('swModelRef')==model.get('id')
            and config.get('swMostRecentConfiguration')=='YES' and config.get('swConfigurationNeedsUpdate')=='NO'
            and config.get('swDefeatureConfiguration')=='NO', 'Unsupported native configuration scope')
    external = root.find(f'./{NS}swExtFeatureList')
    require(external is not None and len(external)==0 and external.get('swObjCount')=='0',
            'Unexpected external native features')
    require(all(name==PART_CONFIG or name.startswith(PART_CONFIG+'-')
                for name in streams if name.startswith('Contents/Config-')), 'Additional native configurations')


def owned_features(streams, history):
    names = read_names(history)
    owners = {}
    records = read_history(streams, [])
    for name, identity in IDENTITIES.items():
        choices = [record.offset for record in names if record.value==name and record.object_id==identity]
        rows = [record for record in records if record['name']==name]
        require(len(choices)==len(rows)==1,f'Expected the unique native counterbore owner {name}')
        offset,row = choices[0],rows[0]
        require(row['source_id']==identity and row['kind']==EXPECTED_XML[name] and not row['suppressed'],
                f'Unexpected native feature type or identity on {name}')
        owners[name] = offset
    require(all(row['name'] in IDENTITIES or row['kind'] in FOLDERS for row in records),
            'Extra native modeling features are outside this counterbore profile')

    alias, = unpack_from('<H',history,owners['Sketch2']-2)
    shift = owners['Sketch3']-20744
    require((alias==0x80be or (alias==0x80bd and len(history)==49091)) and abs(shift)<1024
            and len(history)==49076+shift,
            'Unmeasured native counterbore record layout')
    require(owners['Sketch1']==6097 and owners['Boss-Extrude1']==12161
            and owners['Sketch2']<owners['Counterbore1']<owners['3DSketch1']<owners['Sketch3']
            and owners['Counterbore1']==19318+shift and owners['3DSketch1']==19402+shift,
            'Unexpected native feature order or framing')
    profile = pack('<H',alias)
    for name,tag in (('Sketch2',profile),('Sketch3',profile),('3DSketch1',declaration('mo3DProfileFeature_c')),
                     ('Counterbore1',declaration('moHoleWzd_c'))):
        at = owners[name]
        require(history.startswith(tag+node_name(name),at-len(tag)), f'Unexpected native class on {name}')

    scalars = read_scalars(history,names)
    labels = {row.offset:row.value for row in names}
    for (identity,label,_kind), at in zip(DIMENSIONS,SCALAR_SLOTS,strict=True):
        row, = [row for row in scalars if row.object_id==identity and labels.get(row.name_offset)==label]
        require(row.offset==at+shift, f'Unqualified Sketch3 scalar record for {label}')
    expected_center = (*outer.CENTRE,outer.PLATE[2]/1000)
    center = position(history,owners,expected_center[2],alias-0x80be)
    require(outer.vector_near(center,expected_center), 'Changed native counterbore center or Pad support')
    parameters = section(history,owners,names,scalars,center)
    return shift,alias,parameters


def inspect_layout(streams, xt):
    """Qualify a compatible active counterbore from expanded streams and report the drives."""
    try:
        xml_configuration(streams)
        history = streams[outer.HISTORY]
        shift,alias,p = owned_features(streams,history)
        bore = p['through_diameter_mm']/1000
        thickness = p['through_depth_mm']/1000
        recess = p['counterbore_diameter_mm']/1000
        span = p['counterbore_depth_mm']/1000
        dimensions = Dimensions(p['through_diameter_mm'],p['counterbore_diameter_mm'],p['counterbore_depth_mm'])
        validate_dimensions(dimensions)
        through.history_edit(history,bore,bore,shift)
        outer.history_diameter(history,recess,recess,shift)
        depth.history_edit(history,span,span,shift)
        kw = streams[outer.KEYWORDS]
        through.keyword_edit(kw,bore,bore)
        outer.keywords_diameter(kw,recess,recess)
        depth.keyword_edit(kw,span,span)

        pmi = inspect_pmi(streams[PMI])
        require(outer.near(pmi['through'][1],bore) and outer.near(pmi['thickness'][1],thickness)
                and 0 < pmi['counterbore'][1] < .022 and 0 < pmi['depth'][1] < thickness,
                'The native PMI values contradict the supported counterbore')
        graph,expanded,_tail = outer.partition_graph(xt,streams[outer.PARTITION])
        roles = geometry(graph,expanded,dimensions)
        for role in ('through','recess'):
            for side in ('end','shoulder'):
                edge = graph.nodes[roles[(role,side,'edge')]]
                require(graph.value(edge,'basis_curve').target==roles[(role,side,'circle')],
                        'The native rim lost its circle binding')
        guard_plate(graph)
        return Layout(bore,thickness,recess,span,shift,alias,tuple(pmi[role][0] for role in DIMENSION_ROLES))
    except (KeyError,IndexError,StructError,ParseError) as error:
        raise ValueError('Missing or malformed native counterbore records') from error


def guard_plate(graph):
    surfaces = [node for node in graph.nodes.values() if node.kind in (50,51)]
    faces = [node for node in graph.nodes.values() if node.kind==14]
    require({graph.value(node,'surface').target for node in faces} == {node.identity.target for node in surfaces},
            'The nine native faces lost unique plane and cylinder references')
    bounds = set()
    for plane in (node for node in surfaces if node.kind==50):
        normal = graph.value(plane,'normal')
        if abs(normal[2])>1-1e-12:
            continue
        axis, = [index for index in (0,1) if abs(normal[index])>1-1e-12]
        require(abs(normal[2])<1e-12 and abs(normal[1-axis])<1e-12, 'Non-orthogonal native Pad face')
        point = graph.value(plane,'pvec')
        limits = tuple(value/1000 for value in outer.PLATE)
        side, = [index for index,value in enumerate((0.,limits[axis])) if outer.near(point[axis],value)]
        require(all(-1e-12<=coord<=limit+1e-12 for coord,limit in zip(point,limits,strict=True)),
                'The native Pad plane lies outside the measured part size')
        bounds.add((axis,side))
    require(bounds=={(0,0),(0,1),(1,0),(1,1)}, 'Changed native Pad face arrangement')
