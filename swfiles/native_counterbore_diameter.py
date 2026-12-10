# SPDX-License-Identifier: LGPL-2.1-or-later
"""Guard the native through-all counterbore dimensions in Save As."""

from hashlib import sha256
import json
from math import isclose
from pathlib import Path

import FreeCAD as App

from . import native_counterbore_combined_records as combined_records
from . import native_counterbore_depth_records as depth_records
from . import native_counterbore_through_records as through_records
from . import native_counterbore_write_records as outer_records
from .native_tall_depth import _empty_material_row, original
from .native_upper_block import CONSTRAINT_FIELDS, _normal


MARKER = 'FreeWorksNativeCounterboreDiameterState'
THROUGH_MARKER = 'FreeWorksNativeThroughDiameterState'
DEPTH_MARKER = 'FreeWorksNativeCounterboreDepthState'
COMBINED_MARKER = 'FreeWorksNativeCounterboreCombinedState'
SOURCE_DIGEST = 'FreeWorksNativeCounterboreSourceHash'
EDITABLE = {
    'counterbore': (outer_records, outer_records.validate_diameter, outer_records.COUNTERBORE_MM,
                    'CounterboreDiameter', 'HoleCutDiameter', 'Constraints[13]', MARKER, .5),
    'through': (through_records, through_records.validate_diameter, outer_records.THROUGH_MM,
                'ThroughDiameter', 'Diameter', 'Constraints[15]', THROUGH_MARKER, .5),
    'depth': (depth_records, depth_records.validate_depth, outer_records.COUNTERBORE_DEPTH_MM,
              'CounterboreDepth', 'HoleCutDepth', 'Constraints[14]', DEPTH_MARKER, 1.),
}
OPERATIONS = (
    ('Sketch1', 'Sketcher::SketchObject'), ('Boss-Extrude1', 'PartDesign::Pad'),
    ('Sketch2', 'Sketcher::SketchObject'), ('Sketch3', 'Sketcher::SketchObject'),
    ('3DSketch1', 'Sketcher::SketchObject'), ('Counterbore1', 'PartDesign::Hole'),
)
DERIVED_PROPERTIES = {'Visibility', '_ElementMapVersion', '_ExternalGeoVersion', '_GroupTouched'}
SKETCH_PROPERTIES = {'Constraints', 'Geometry', 'ExternalGeo'}


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def supported_feature(body):
    tip = body.Tip
    return (tip is not None and tip.TypeId == 'PartDesign::Hole' and
            getattr(tip, 'FwNativeFeatureId', None) == 39 and 'FwNativeSectionSketch' in tip.PropertiesList)


def remembered(doc):
    return bool(doc.Meta.get(COMBINED_MARKER)) or any(
        doc.Meta.get(marker) for *_, marker, _scale in EDITABLE.values())


def near(a, b):
    return isclose(a, b, rel_tol=0, abs_tol=1e-9)


def normal_property(value, doc):
    if isinstance(value, (list, tuple)):
        return [normal_property(item, doc) for item in value]
    if hasattr(value, 'Document') and hasattr(value, 'Name'):
        require(value.Document == doc and doc.getObject(value.Name) == value, 'A native counterbore link was replaced')
    if getattr(value, 'TypeId', None) == 'Materials::Material':
        return value.Name, value.UUID
    return _normal(value)


def coordinates(geometry):
    if geometry.TypeId == 'Part::GeomLineSegment':
        return geometry.StartPoint, geometry.EndPoint
    if geometry.TypeId == 'Part::GeomPoint':
        return geometry.X, geometry.Y, geometry.Z
    raise ValueError('Only the measured counterbore sketch geometry is supported')


def sketch_state(sketch, section, adjustable, dimensions):
    measured_section = sketch == section
    curves = tuple(sketch.Geometry)
    if measured_section:
        inner, outer, depth = dimensions
        outer_radius, inner_radius = outer / 2, inner / 2
        vertices = ((0., 0.), (outer_radius, 0.), (outer_radius, depth), (inner_radius, depth),
                    (inner_radius, 12.), (0., 12.))
        expect = [App.Vector(x, y, 0.) for x, y in vertices]
        expressions = dict(sketch.ExpressionEngine)
        require(len(curves) == 6 and all(expressions.get(key) == expr for key, (expr, _) in adjustable.items()),
                'The measured section dimension drive or profile was replaced')
        for index, (curve, start, end) in enumerate(zip(curves, expect, expect[1:] + expect[:1], strict=True)):
            first, last = coordinates(curve)
            require((first - start).Length < 1e-8 and (last - end).Length < 1e-8 and not sketch.getConstruction(index),
                    'Native counterbore Save As supports only the original axial section')
        geometry = tuple(curve.TypeId for curve in curves)
    else:
        geometry = tuple((curve.TypeId, sketch.getConstruction(index), coordinates(curve)) for index, curve in enumerate(curves))

    constraints = []
    for index, row in enumerate(sketch.Constraints):
        fields = CONSTRAINT_FIELDS
        key = f'Constraints[{index}]'
        if measured_section and key in adjustable:
            require(near(row.Value, adjustable[key][1]), 'The native profile constraints differ from the edited dimensions')
            fields = tuple(field for field in fields if field != 'Value')
        constraints.append(tuple((field, getattr(row, field)) for field in fields))
    external = tuple((curve.TypeId, coordinates(curve)) for curve in sketch.ExternalGeo)
    return geometry, tuple(constraints), external


def immutable_state(doc, body, mode='counterbore'):
    group = tuple(body.Group)
    operations = [item for item in group if item.TypeId not in ('PartDesign::Line', 'PartDesign::Plane')]
    require(tuple((item.Label, item.TypeId) for item in operations) == OPERATIONS and body.Tip == operations[-1],
            'Expected the original native counterbore feature tree')
    outline, pad, position, section, derived, hole = operations
    require(pad.Profile[0] == outline and hole.Profile[0] == position and hole.BaseFeature == pad and
            hole.FwNativeSectionSketch == section and hole.FwNativeDerivedPosition == derived and
            derived.FwNativePositionSource == position and supported_feature(body),
            'The original native counterbore sketches and Hole links are required')
    dimensions = section_dimensions(section)
    if mode == 'combined':
        combined_records.validate_dimensions(dimensions)
        dimension = dimensions
        modes = tuple(EDITABLE)
    else:
        validate, _, field, *_fields = EDITABLE[mode][1:]
        dimension = getattr(section, field).Value
        validate(dimension)
        modes = (mode,)
    require(not hole.Threaded and near(hole.ThreadDiameter.Value, dimensions.through),
            'The through hole must stay linked to the measured axial section')
    require(hole.HoleCutType == 'Counterbore' and hole.DepthType == 'ThroughAll' and hole.HoleCutCustomValues
            and not hole.Suppressed and not hole.Reversed,
            'Expected the original through-all Hole Wizard mode')

    adjustable = {}
    section_fields, hole_fields = set(), set()
    hole_expressions = dict(hole.ExpressionEngine)
    for lane in modes:
        _, _, _, section_property, hole_property, constraint, _, scale = EDITABLE[lane]
        value = getattr(section, section_property).Value
        require(near(getattr(hole, hole_property).Value, value) and
                hole_expressions.get(hole_property) == f'{section.Name}.{section_property}',
                'The Hole dimension must stay linked to the measured axial section')
        expression = section_property + (' / 2' if scale == .5 else '')
        adjustable[constraint] = (expression, value * scale)
        section_fields.add(section_property)
        hole_fields.add(hole_property)
    if 'through' in modes:
        hole_fields.add('ThreadDiameter')

    records = []
    for item in doc.Objects:
        if _empty_material_row(item):
            continue
        properties = []
        for name in sorted(item.PropertiesList):
            if name in DERIVED_PROPERTIES or name in SKETCH_PROPERTIES or item.getTypeIdOfProperty(name) == 'Part::PropertyPartShape':
                continue
            if item == section and name in section_fields or item == hole and name in hole_fields:
                continue
            properties.append((name, normal_property(item.getPropertyByName(name), doc)))
        if item.TypeId == 'Sketcher::SketchObject':
            properties.append(('sketch', _normal(sketch_state(item, section, adjustable, dimensions))))
        records.append((item.Name, item.Label, item.TypeId, properties))
    return sha256(json.dumps(records, ensure_ascii=True).encode()).hexdigest(), dimension


def section_dimensions(section):
    return combined_records.Dimensions(
        section.ThroughDiameter.Value, section.CounterboreDiameter.Value, section.CounterboreDepth.Value)


def measured_archive(path):
    from .sw2fc import xt

    try:
        archive = original(Path(path))
        layout = combined_records.source_layout(archive, xt)
    except (OSError, ValueError) as error:
        raise ValueError(f'The original native counterbore layout could not be verified. {error}') from error
    digest = sha256(archive.data).hexdigest()
    return archive, digest, layout


def remember(doc, body, path):
    try:
        _archive, digest, layout = measured_archive(path)
        marks = {}
        for mode, (codec, _, _, _, _, _, marker, _) in EDITABLE.items():
            if digest in codec.SOURCE_LAYOUTS:
                state, dimension = immutable_state(doc, body, mode)
                if near(dimension, codec.SOURCE_LAYOUTS[digest][0]):
                    marks[marker] = state
        state, dimensions = immutable_state(doc, body, 'combined')
        if all(near(a, b) for a, b in zip(dimensions, layout.dimensions, strict=True)):
            marks[COMBINED_MARKER] = state
    except (AttributeError, KeyError, TypeError, ValueError):
        return
    if marks:
        doc.Meta = {**doc.Meta, **marks, SOURCE_DIGEST: digest}


def editing_mode(doc, body, digest, layout):
    require(supported_feature(body), 'The original native counterbore feature tree is required')
    section = body.Tip.FwNativeSectionSketch
    before = layout.dimensions
    changed = [mode for mode, live, previous in zip(
        ('through', 'counterbore', 'depth'), section_dimensions(section), before, strict=True)
        if not near(live, previous)]
    if changed:
        codec, *_, marker, _scale = EDITABLE[changed[0]]
        return changed[0] if len(changed) == 1 and digest in codec.SOURCE_LAYOUTS and doc.Meta.get(marker) else 'combined'
    return next((mode for mode, (*_, marker, _scale) in EDITABLE.items() if doc.Meta.get(marker)), 'combined')


def write(doc, body, source, target):
    from .part import _closed, configured_bodies
    from .sldtree import read_tree
    from .sw2fc import xt

    require(remembered(doc), 'This counterbore Save As requires the measured 40 × 28 × 12 mm native source')
    archive, digest, layout = measured_archive(source)
    require(digest == doc.Meta.get(SOURCE_DIGEST) and Path(body.FwSourceFile).resolve() == Path(source).resolve(),
            'Reopen the original native counterbore before Save As')
    mode = editing_mode(doc, body, digest, layout)
    if mode == 'combined':
        codec, marker = combined_records, COMBINED_MARKER
    else:
        codec, *_, marker, _scale = EDITABLE[mode]
    require(doc.Meta.get(marker), 'The selected Sketch3 dimensions need a measured native source layout')
    state, dimension = immutable_state(doc, body, mode)
    require(state == doc.Meta[marker], 'The counterbore tree or properties changed outside the editable Sketch3 dimensions')
    codec.write(archive, target, xt, dimension)
    tree = read_tree(target)
    require(tree is not None and not tree['errors'], 'The saved native counterbore history did not reopen')
    terminal = tree['features'][-1]
    parameters = terminal.get('native_counterbore_parameters', {})
    section = body.Tip.FwNativeSectionSketch
    require(terminal.get('native_object_id') == 39 and terminal.get('parents') ==
            ['Sketch2', 'Sketch3', '3DSketch1', 'Boss-Extrude1'] and
            near(parameters.get('through_diameter_mm', 0.), section.ThroughDiameter.Value) and
            near(parameters.get('counterbore_diameter_mm', 0.), section.CounterboreDiameter.Value) and
            near(parameters.get('counterbore_depth_mm', 0.), section.CounterboreDepth.Value),
            'The saved counterbore did not retain its native parents and geometry drives')
    (_label, saved, _appearance), = configured_bodies(target, 0)
    live = body.Shape
    require(len(saved.Faces) == len(live.Faces) == 9 and _closed(saved) and _closed(live) and
            live.cut(saved).Volume + saved.cut(live).Volume < 1e-7,
            'The saved native counterbore solid differs from the edited FreeCAD body')
