"""Rebuild a measured through-all Countersink and its driving section."""

from math import radians, tan

import FreeCAD as App
import Part
import Sketcher

from .counterbore_profile import add_property, bind_native_id, section_placement


GROUP = 'Native Countersink'


def build_section(sketch, source, pad, dimensions):
    through = dimensions['through_diameter_mm']
    mouth = dimensions['countersink_diameter_mm']
    angle = dimensions['countersink_angle_deg']
    height = dimensions['through_depth_mm']
    depth = (mouth - through) / (2 * tan(radians(angle) / 2))
    for kind, name, value, label in (
        ('Length', 'ThroughDiameter', through, 'Native through diameter'),
        ('Length', 'ThroughDepth', height, 'Through-all depth from the support Pad'),
        ('Length', 'CountersinkDiameter', mouth, 'Native countersink diameter'),
        ('Angle', 'CountersinkAngle', angle, 'Native included countersink angle'),
        ('Length', 'CountersinkDepth', depth, 'Cone depth derived from the two diameters and included angle'),
    ):
        add_property(sketch, 'App::Property' + kind, name, value, label, group=GROUP)
    sketch.setExpression('ThroughDepth', f'{pad.Name}.Length')
    sketch.setExpression('CountersinkDepth', '(CountersinkDiameter - ThroughDiameter) / (2 * tan(CountersinkAngle / 2))')
    section_placement(sketch, source)
    points = [App.Vector(x, y, 0) for x, y in dimensions['vertices_mm']]
    for first, second in zip(points, points[1:] + points[:1], strict=True):
        sketch.addGeometry(Part.LineSegment(first, second), False)
    for index in range(5):
        sketch.addConstraint(Sketcher.Constraint('Coincident', index, 2, (index + 1) % 5, 1))
    for relation, index in (('Horizontal', 0), ('Vertical', 2), ('Horizontal', 3), ('Vertical', 4)):
        sketch.addConstraint(Sketcher.Constraint(relation, index))
    sketch.addConstraint(Sketcher.Constraint('Coincident', 0, 1, -1, 1))
    for axis, edge, value, expression in (
        ('X', 0, mouth / 2, 'CountersinkDiameter / 2'),
        ('X', 2, through / 2, 'ThroughDiameter / 2'),
        ('Y', 1, depth, 'CountersinkDepth'),
        ('Y', 2, height, 'ThroughDepth'),
    ):
        position = sketch.addConstraint(Sketcher.Constraint('Distance' + axis, edge, 2, value))
        sketch.setExpression(f'Constraints[{position}]', expression)
    sketch.recompute()
    if not sketch.FullyConstrained:
        raise ValueError('The measured countersink section did not solve')


def new_countersink(body, pad, placement, section, derived, feature):
    hole = body.newObject('PartDesign::Hole', 'Hole')
    hole.Label = feature['name']
    hole.BaseFeature = pad
    hole.Profile = placement
    hole.DepthType = 'ThroughAll'
    hole.DrillPoint = 'Flat'
    hole.HoleCutType = 'Countersink'
    hole.HoleCutCustomValues = True
    hole.Refine = True
    for name, source in (('Diameter', 'ThroughDiameter'), ('HoleCutDiameter', 'CountersinkDiameter'),
                         ('HoleCutCountersinkAngle', 'CountersinkAngle')):
        setattr(hole, name, getattr(section, source))
        hole.setExpression(name, f'{section.Name}.{source}')
    add_property(hole, 'App::PropertyLink', 'FwNativeSectionSketch', section,
                 'Native countersink section and its driving dimensions', read_only=True, group=GROUP)
    add_property(hole, 'App::PropertyLink', 'FwNativeDerivedPosition', derived,
                 'Native single-point 3D placement relation', read_only=True, group=GROUP)
    bind_native_id(hole, feature['native_object_id'], group=GROUP)
    return hole
