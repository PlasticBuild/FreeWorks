# SPDX-License-Identifier: LGPL-2.1-or-later
"""Guard native Save As for editable Countersink section dimensions."""

from hashlib import sha256
import json
from math import radians, tan
from pathlib import Path

import FreeCAD as App

from . import native_countersink_records as records
from . import native_countersink_drive_records as drives
from .native_counterbore_diameter import (
    CONSTRAINT_FIELDS, DERIVED_PROPERTIES, SKETCH_PROPERTIES, coordinates, near, normal_property,
)
from .native_tall_depth import _empty_material_row, original
from .native_upper_block import _normal
from .native_countersink_layout import inspect_layout
from .sldtree.countersink_history import FEATURES


MARKER = 'FreeWorksNativeCountersinkMouthState'
DRIVES_MARKER = 'FreeWorksNativeCountersinkDriveState'
SOURCE_DIGEST = 'FreeWorksNativeCountersinkSourceHash'
SKETCH = 'Sketcher::SketchObject'
FEATURE_TYPES = (SKETCH,'PartDesign::Pad',SKETCH,SKETCH,SKETCH,'PartDesign::Hole')
PARENTS = ['Sketch2','Sketch3','3DSketch1','Boss-Extrude1']


def remembered(doc):
    return bool(doc.Meta.get(MARKER) or doc.Meta.get(DRIVES_MARKER))


def supported_feature(body):
    hole = body.Tip
    if hole is None or hole.TypeId!='PartDesign::Hole' or getattr(hole,'FwNativeFeatureId',None)!=39:
        return False
    section = getattr(hole,'FwNativeSectionSketch',None)
    return section is not None and 'CountersinkDiameter' in section.PropertiesList


def sketch_state(sketch,section,adjustable,vertices):
    curves = tuple(sketch.Geometry)
    if sketch == section:
        expressions = dict(sketch.ExpressionEngine)
        records.require(sketch.FullyConstrained and len(curves)==len(vertices) and all(
            expressions.get(key)==value[0] for key,value in adjustable.items()),
            'The Countersink profile or its dimensions changed outside the measured section')
        for index,(curve,start,end) in enumerate(zip(curves,vertices,vertices[1:]+vertices[:1],strict=True)):
            first,last = coordinates(curve)
            records.require((first-start).Length<1e-8 and (last-end).Length<1e-8 and not sketch.getConstruction(index),
                            'The Countersink profile is outside its original axial geometry')
        geometry = tuple(curve.TypeId for curve in curves)
    else:
        geometry = tuple((curve.TypeId,sketch.getConstruction(index),coordinates(curve)) for index,curve in enumerate(curves))
    constraints = []
    for index,row in enumerate(sketch.Constraints):
        fields = CONSTRAINT_FIELDS
        key = f'Constraints[{index}]'
        if sketch==section and key in adjustable:
            records.require(near(row.Value,adjustable[key][1]),'The Countersink diameter drive no longer matches its profile')
            fields = tuple(field for field in fields if field!='Value')
        constraints.append(tuple((field,getattr(row,field)) for field in fields))
    external = tuple((curve.TypeId,coordinates(curve)) for curve in sketch.ExternalGeo)
    return geometry,tuple(constraints),external


def immutable_state(doc,body,*,all_drives=False):
    features = [obj for obj in body.Group if obj.TypeId not in ('PartDesign::Line','PartDesign::Plane')]
    records.require(tuple((obj.Label,obj.TypeId) for obj in features)==tuple(zip(FEATURES,FEATURE_TYPES,strict=True))
                    and body.Tip==features[-1] and supported_feature(body),'Expected the original native Countersink feature tree')
    outline,pad,position,section,derived,hole = features
    records.require(pad.Profile[0]==outline and hole.Profile[0]==position and hole.BaseFeature==pad
                    and hole.FwNativeSectionSketch==section and hole.FwNativeDerivedPosition==derived
                    and derived.FwNativePositionSource==position,'The native Countersink feature or sketch links changed')
    mouth = section.CountersinkDiameter.Value
    through,height,angle,depth = (getattr(section,name).Value for name in
                                   ('ThroughDiameter','ThroughDepth','CountersinkAngle','CountersinkDepth'))
    dimensions = drives.Dimensions(through,mouth,angle)
    if all_drives:
        drives.validate_dimensions(dimensions)
    else:
        records.validate_diameter(mouth)
        records.require(near(through,records.THROUGH*1000) and near(angle,90.),
                        'Native Countersink Save As supports only the mouth diameter for this source')
    tangent = tan(radians(angle)/2)
    records.require(near(height,records.PLATE[2]) and near(depth,(mouth-through)/(2*tangent)),
                    'The native Countersink must retain its Pad thickness and derived cone depth')
    records.require(hole.HoleCutType=='Countersink' and hole.DepthType=='ThroughAll' and hole.DrillPoint=='Flat'
                    and hole.HoleCutCustomValues and not hole.Suppressed and not hole.Reversed and not hole.Threaded,
                    'Expected the original through-all Countersink mode')
    holedims = {'Diameter':('ThroughDiameter',through),'HoleCutDiameter':('CountersinkDiameter',mouth),
                'HoleCutCountersinkAngle':('CountersinkAngle',angle)}
    expressions = dict(hole.ExpressionEngine)
    records.require(near(hole.HoleCutDepth.Value,mouth/(2*tangent)) and near(hole.ThreadDiameter.Value,through)
                    and all(near(getattr(hole,field).Value,wanted) and expressions.get(field)==f'{section.Name}.{drive}'
                        for field,(drive,wanted) in holedims.items()),'The Countersink dimensions must stay linked to Sketch3')
    vertices = tuple(App.Vector(x,y,0.) for x,y in ((0.,0.),(mouth/2,0.),(through/2,depth),(through/2,height),(0.,height)))
    adjustable = {'Constraints[10]':('CountersinkDiameter / 2',mouth/2),'Constraints[12]':('CountersinkDepth',depth)}
    section_mutable = {'CountersinkDiameter','CountersinkDepth'}
    hole_mutable = {'HoleCutDiameter','HoleCutDepth'}
    if all_drives:
        adjustable['Constraints[11]'] = ('ThroughDiameter / 2',through/2)
        section_mutable.update(('ThroughDiameter','CountersinkAngle'))
        hole_mutable.update(('Diameter','ThreadDiameter','HoleCutCountersinkAngle'))
    state = []
    for obj in doc.Objects:
        if _empty_material_row(obj):
            continue
        props = []
        for name in sorted(obj.PropertiesList):
            if (name in DERIVED_PROPERTIES or name in SKETCH_PROPERTIES or
                    obj.getTypeIdOfProperty(name)=='Part::PropertyPartShape'):
                continue
            if (obj==section and name in section_mutable) or (obj==hole and name in hole_mutable):
                continue
            props.append((name,normal_property(obj.getPropertyByName(name),doc)))
        if obj.TypeId==SKETCH:
            props.append(('sketch',_normal(sketch_state(obj,section,adjustable,vertices))))
        state.append((obj.Name,obj.Label,obj.TypeId,props))
    return sha256(json.dumps(state,ensure_ascii=True).encode()).hexdigest(),dimensions if all_drives else mouth


def remember(doc,body,path):
    from .sw2fc import xt

    try:
        archive = original(Path(path))
        digest = sha256(archive.data).hexdigest()
        layout = inspect_layout(archive,xt)
        state,values = immutable_state(doc,body,all_drives=True)
        if not all(near(a,b) for a,b in zip(values,layout.dimensions,strict=True)):
            return
        metadata = {DRIVES_MARKER:state,SOURCE_DIGEST:digest}
        if digest in records.SOURCE_MOUTHS:
            state,mouth = immutable_state(doc,body)
            if near(mouth,records.SOURCE_MOUTHS[digest]):
                metadata[MARKER] = state
        doc.Meta = {**doc.Meta,**metadata}
    except (AttributeError,KeyError,OSError,TypeError,ValueError):
        return


def write(doc,body,source,target):
    from .part import _closed, configured_bodies
    from .sldtree import read_tree
    from .sw2fc import xt

    records.require(remembered(doc),'Reopen a measured native Countersink source before Save As')
    archive = original(Path(source))
    digest = sha256(archive.data).hexdigest()
    records.require(digest==doc.Meta.get(SOURCE_DIGEST)
                    and Path(body.FwSourceFile).resolve()==Path(source).resolve(), 'The original native Countersink source changed')
    layout = inspect_layout(archive,xt)
    previous = layout.dimensions
    section = body.Tip.FwNativeSectionSketch
    values = drives.Dimensions(section.ThroughDiameter.Value,section.CountersinkDiameter.Value,section.CountersinkAngle.Value)
    if (doc.Meta.get(MARKER) and digest in records.SOURCE_MOUTHS and near(values.through,previous.through)
            and near(values.angle,previous.angle)):
        state,mouth = immutable_state(doc,body)
        records.require(state==doc.Meta[MARKER],'The document changed outside the native Countersink mouth diameter')
        records.write(archive,target,xt,mouth)
    else:
        state,values = immutable_state(doc,body,all_drives=True)
        records.require(state==doc.Meta.get(DRIVES_MARKER),
                        'The document changed outside the original native Countersink section dimensions')
        drives.write(archive,target,xt,previous,values,layout.displacement)
    tree = read_tree(target)
    records.require(tree is not None and not tree['errors'],'The saved native Countersink feature tree did not reopen')
    terminal = tree['features'][-1]
    parameters = terminal.get('native_countersink_parameters',{})
    records.require(terminal.get('native_object_id')==39 and terminal.get('parents')==PARENTS
                    and all(near(parameters.get(name,0.),value) for name,value in
                            (('countersink_diameter_mm',values.mouth),('countersink_angle_deg',values.angle),
                             ('through_depth_mm',records.PLATE[2]),('through_diameter_mm',values.through))),
                    'The saved Countersink lost its parents or driving dimensions')
    (_label,saved,_appearance), = configured_bodies(target,0)
    live = body.Shape
    records.require(len(saved.Faces)==len(live.Faces)==8 and _closed(saved) and _closed(live)
                    and live.cut(saved).Volume+saved.cut(live).Volume<1e-7,
                    'The saved native Countersink solid differs from the edited FreeCAD body')
