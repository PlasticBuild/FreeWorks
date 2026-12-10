"""Rebuild the measured through-all Hole Wizard and its owned sketches."""

import FreeCAD as App
import Part
import Sketcher


def add_property(obj, kind, name, value, help_text, *, read_only=False, group='Native Counterbore'):
    obj.addProperty(kind, name, group, help_text)
    setattr(obj, name, value)
    if read_only:
        obj.setEditorMode(name, 1)


def bind_native_id(obj, source_id, *, group='Native Counterbore'):
    add_property(obj, 'App::PropertyInteger', 'FwNativeFeatureId', source_id,
                 'Original SOLIDWORKS feature ID', read_only=True, group=group)


def attach_position(sketch, pad, point):
    point = App.Vector(*point)
    faces = [f'Face{index}' for index, face in enumerate(pad.Shape.Faces, 1)
             if isinstance(face.Surface, Part.Plane) and abs(face.Surface.Axis.z) > .999999
             and abs(face.CenterOfMass.z - point.z) < 1e-8 and face.isInside(point, 1e-7, False)]
    if len(faces) != 1:
        raise ValueError('The native counterbore requires one top support face')
    sketch.AttachmentSupport = [(pad, faces)]
    sketch.MapMode = 'FlatFace'
    sketch.recompute()
    local = sketch.Placement.inverse().multVec(point)
    if abs(local.z) > 1e-8:
        raise ValueError('Native position does not lie on the attached face')
    add_point(sketch, local)


def add_point(sketch, local):
    index = sketch.addGeometry(Part.Point(App.Vector(local.x, local.y, 0)), False)
    for axis, coordinate in (('X', local.x), ('Y', local.y)):
        identifier = sketch.addConstraint(Sketcher.Constraint('Distance' + axis, index, 1, coordinate))
        sketch.renameConstraint(identifier, 'Position' + axis)
    sketch.recompute()
    if not sketch.FullyConstrained:
        raise ValueError('The native counterbore position did not solve')


def derive_position(sketch, source, *, group='Native Counterbore'):
    sketch.Placement = source.Placement
    sketch.setExpression('Placement', f'{source.Name}.Placement')
    add_point(sketch, source.Geometry[0].toShape().Point)
    for axis in ('X', 'Y'):
        field = f'Constraints.Position{axis}'
        sketch.setExpression(field, f'{source.Name}.{field}')
    add_property(sketch, 'App::PropertyLink', 'FwNativePositionSource', source,
                 'Native Point1 coincidence with Sketch2', read_only=True, group=group)
    sketch.recompute()


def section_placement(sketch, source):
    point = source.Placement.multVec(source.Geometry[0].toShape().Point)
    frame = App.Rotation(App.Vector(1, 0, 0), App.Vector(0, 0, -1), App.Vector(0, 1, 0), 'ZXY')
    sketch.Placement = App.Placement(point, frame)
    vectors = [source.Placement.Rotation.multVec(axis) for axis in (App.Vector(1, 0, 0), App.Vector(0, 1, 0))]
    for axis in 'xyz':
        expression = f'{source.Name}.Placement.Base.{axis}'
        for coefficient, dimension in zip((getattr(vector, axis) for vector in vectors), ('PositionX', 'PositionY'), strict=True):
            if abs(coefficient) > 1e-12:
                expression += f' + ({coefficient:.16g}) * {source.Name}.Constraints.{dimension}'
        sketch.setExpression(f'Placement.Base.{axis}', expression)


def build_section(sketch, source, pad, dimensions):
    for name, value, help_text in (
        ('ThroughDiameter', dimensions['through_diameter_mm'], 'Native Thru Hole Dia. drive'),
        ('ThroughDepth', dimensions['through_depth_mm'], 'Through-all depth derived from the support Pad'),
        ('CounterboreDiameter', dimensions['counterbore_diameter_mm'], 'Native counterbore diameter drive'),
        ('CounterboreDepth', dimensions['counterbore_depth_mm'], 'Native counterbore depth drive'),
    ):
        add_property(sketch, 'App::PropertyLength', name, value, help_text)
    sketch.setExpression('ThroughDepth', f'{pad.Name}.Length')
    section_placement(sketch, source)
    points = [App.Vector(x, y, 0) for x, y in dimensions['vertices_mm']]
    edges = [Part.LineSegment(first, second) for first, second in zip(points, points[1:] + points[:1], strict=True)]
    for index, edge in enumerate(edges):
        sketch.addGeometry(edge, False)
    for index in range(len(edges)):
        sketch.addConstraint(Sketcher.Constraint('Horizontal' if index % 2 == 0 else 'Vertical', index))
        sketch.addConstraint(Sketcher.Constraint('Coincident', index, 2, (index + 1) % len(edges), 1))
    sketch.addConstraint(Sketcher.Constraint('Coincident', 0, 1, -1, 1))
    for angle, edge, drive, value, factor in (
        ('X', 0, 'CounterboreDiameter', dimensions['counterbore_diameter_mm'], .5),
        ('Y', 1, 'CounterboreDepth', dimensions['counterbore_depth_mm'], 1),
        ('X', 3, 'ThroughDiameter', dimensions['through_diameter_mm'], .5),
        ('Y', 3, 'ThroughDepth', dimensions['through_depth_mm'], 1),
    ):
        identifier = sketch.addConstraint(Sketcher.Constraint('Distance' + angle, edge, 2, value * factor))
        sketch.setExpression(f'Constraints[{identifier}]', drive + (' / 2' if factor == .5 else ''))
    sketch.recompute()
    if not sketch.FullyConstrained:
        raise ValueError('The measured six-edge counterbore section did not solve')


def new_counterbore(body, pad, placement, profile, derived, feature):
    hole = body.newObject('PartDesign::Hole', 'Hole')
    hole.Label = feature['name']
    hole.BaseFeature = pad
    hole.Profile = placement
    hole.DepthType = 'ThroughAll'
    hole.DrillPoint = 'Flat'
    hole.HoleCutType = 'Counterbore'
    hole.HoleCutCustomValues = True
    hole.Refine = True
    for name, field in (('Diameter', 'ThroughDiameter'), ('HoleCutDiameter', 'CounterboreDiameter'),
                        ('HoleCutDepth', 'CounterboreDepth')):
        setattr(hole, name, getattr(profile, field))
        hole.setExpression(name, f'{profile.Name}.{field}')
    add_property(hole, 'App::PropertyLink', 'FwNativeSectionSketch', profile,
                 'Native axial sketch with the counterbore drives', read_only=True)
    add_property(hole, 'App::PropertyLink', 'FwNativeDerivedPosition', derived,
                 'Native single-point 3D placement relation', read_only=True)
    bind_native_id(hole, feature['native_object_id'])
    return hole
