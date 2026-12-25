# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a pick of a feature's page looks like in the graphics area, for pagepicks.py: its shape where it stands in
the document.

A face, an edge, a sketch or a surface is shown as it is. A feature picked as a whole shows the faces it made, a body
its edges, a plane a see-through sheet as big as the view draws it, an axis a line a little longer than the model, a
coordinate system its three directions. All of it on the model as it was before the feature of the page, so nothing
moves while its values change. None for what cannot be told for sure: a body in several pieces, a feature with no
faces left."""

import re
from collections import namedtuple

import FreeCAD as App
import Part

from . import ownframe

ELEMENT = re.compile(r"(?<![A-Za-z0-9])(?:Face|Edge|Vertex)[1-9][0-9]*(?![0-9A-Za-z<])")
MOST = 300              # edges of one sketch or surface
BODY_EDGES = 2000       # edges of a body
PLANES = ("App::Plane", "PartDesign::Plane")
AXES = ("App::Line", "PartDesign::Line")
POINTS = ("App::Point", "PartDesign::Point")
SYSTEMS = ("App::LocalCoordinateSystem", "PartDesign::CoordinateSystem", "App::Origin")
WAYS = App.Vector(1, 0, 0), App.Vector(0, 1, 0), App.Vector(0, 0, 1)

# kind: "face" (faces filled), "surface" (the same; the feature may stand over it), "sheet" (a plane) or "line" (an
# axis or its like); body: the name of the body it is on, or of the object itself
Pick = namedtuple("Pick", "shape kind body")
_made = {}              # what _feature_faces found last


def _copies(maker, obj):
    """True when maker is a pattern or mirror of obj, or of a pattern or mirror of it."""
    made_from = getattr(maker, "Originals", None) or getattr(maker, "Features", None) or ()
    return any(o is obj or o == obj or o is not maker and _copies(o, obj) for o in made_from)


def before(feature, obj):
    """The model obj is on, without what the page's feature does: the solid feature before it, or the last one of
    obj's body when the page works on another; None when there is none."""
    body = obj if obj.isDerivedFrom("PartDesign::Body") else obj.getParentGeoFeatureGroup()
    last = getattr(feature, "BaseFeature", None)
    if last is None or body is not None and last.getParentGeoFeatureGroup() is not body:
        last = getattr(body, "Tip", None)
        # the page's feature is not known: not the model with copies of obj in it, a copy's face would pass for obj's
        while last is not None and _copies(last, obj):
            last = getattr(last, "BaseFeature", None)
    return last if last is not None and last is not feature and not last.Shape.isNull() else None


def _moved(shape, place):
    """A copy with a mesh of its own: one made here must not stand in for the model's (its boxes and its look are
    read from it)."""
    out = shape.copy(True, True)
    out.Placement = place.multiply(out.Placement)
    return out


def _corners(model):
    box = model.Shape.BoundBox if model is not None else App.BoundBox(-10, -10, -10, 10, 10, 10)
    return [App.Vector(x, y, z) for x in (box.XMin, box.XMax) for y in (box.YMin, box.YMax) for z in (box.ZMin, box.ZMax)]


def _along(point, way, model):
    """The line through point, a little longer than the model."""
    at = [(corner - point).dot(way) for corner in _corners(model)]
    more = max(1.0, 0.1 * (max(at) - min(at)))
    return Part.makeLine(point + way * (min(at) - more), point + way * (max(at) + more))


def _sketch_axis(sketch, sub, model):
    """The line an axis pick names in a sketch: "V_Axis" and its like, or "Axis1", its second construction line."""
    from . import revolvepm
    name = revolvepm._sketch_axis_name(sketch, sub)
    if name in ("H_Axis", "V_Axis", "N_Axis"):
        return _along(sketch.Placement.Base, sketch.Placement.Rotation.multVec(WAYS["HVN".index(name[0])]), model)
    if not re.fullmatch("Axis[0-9]*", name) or not hasattr(sketch, "getConstruction"):
        return None
    lines = [g for i, g in enumerate(sketch.Geometry) if sketch.getConstruction(i) and isinstance(g, Part.LineSegment)]
    n = int(name[4:] or 0)
    return _moved(lines[n].toShape(), sketch.Placement) if n < len(lines) else None


def _feature_faces(feature, model):
    """The faces a feature made, as they are on the model."""
    from . import treehover
    key = feature.Document.Name, feature.Name, feature.Shape.hashCode(), model.Name, model.Shape.hashCode()
    if key not in _made:
        if len(_made) > 40:
            _made.clear()
        _made[key] = treehover.feature_faces(feature, model)
    return _made[key]


def _edges(solid):
    return (Part.makeCompound(solid.Edges), "face") if len(solid.Edges) <= BODY_EDGES else None


def solid_named(text, model):
    """(model, "Solid2") for the body of a part with several that a page's row names after its last feature, or None."""
    from . import multibody
    pieces = model.Shape.Solids
    chain = multibody._chain(model.getParentGeoFeatureGroup())
    if model not in chain:
        return None
    chain = chain[:chain.index(model) + 1]
    key = model.Document.Name, model.Name, tuple((f.Label, f.Shape.hashCode()) for f in chain)
    if key not in _made:
        _made[key] = [name.replace("\u200b", "") for name in multibody._history_names(chain, pieces)]
    names = _made[key]
    return (model, "Solid%d" % (names.index(text) + 1)) if names.count(text) == 1 and len(names) == len(pieces) else None


def _whole(obj, model):
    """(shape, kind) of an object picked as a whole, in the coordinates of its container, or None."""
    if obj.TypeId in PLANES:
        from . import planes
        back = ownframe.holder(obj).inverse()
        corners = [back.multVec(c) for c in planes.corners(obj)]
        return Part.Face(Part.makePolygon(corners + corners[:1])), "sheet"
    if obj.TypeId in AXES:
        from . import patterns
        return _along(*patterns.axis_of(obj, ""), model), "line"
    if obj.TypeId in POINTS:
        return Part.Vertex(obj.Placement.Base), "line"
    if obj.TypeId in SYSTEMS:
        corners = _corners(model)
        size = (corners[0] - corners[-1]).Length * 0.15
        ends = [obj.Placement.multVec(way * size) for way in WAYS]
        return Part.makeCompound([Part.makeLine(obj.Placement.Base, end) for end in ends]), "line"
    shape = obj.Shape
    if shape.isNull():
        return None
    if not shape.Solids:
        return (shape, "surface") if shape.Vertexes and len(shape.Edges) <= MOST else None
    if obj.isDerivedFrom("PartDesign::Feature"):
        faces = _feature_faces(obj, model) if model is not None else []
        return (Part.makeCompound(faces), "face") if faces else None
    if model is not None and model.getParentGeoFeatureGroup() is obj:
        shape = _moved(model.Shape, obj.Placement)      # without what the page's feature adds
    return _edges(shape) if len(shape.Solids) == 1 else None


def seen(obj, sub, model):
    """The Pick to draw, or None. model: the feature the model stands at, from before()."""
    element = sub.rsplit(".", 1)[-1]
    if ELEMENT.fullmatch(element):
        found = obj.Shape.getElement(element), "face"
    elif not element:
        found = _whole(obj, model)
    elif re.fullmatch("Solid[1-9][0-9]*", element):
        found = _edges(obj.Shape.Solids[int(element[5:]) - 1])
    elif obj.isDerivedFrom("Part::Part2DObject"):
        found = _sketch_axis(obj, element, model), "line"
    else:
        return None
    if found is None or found[0] is None:
        return None
    body = obj.getParentGeoFeatureGroup()
    name = body.Name if body is not None and body.isDerivedFrom("PartDesign::Body") else obj.Name
    return Pick(_moved(found[0], ownframe.holder(obj)), found[1], name)


def stamp(obj):
    """Changes when what is drawn for obj may have changed."""
    shape = getattr(obj, "Shape", None)
    return shape.hashCode() if shape is not None else 0, str(ownframe.holder(obj)), str(getattr(obj, "Placement", ""))


# --------------------------------------------------------------------------- the section view
def _section(graph):
    """The section view that is on in this view, or None."""
    from . import sectionview
    section = getattr(sectionview._controller, "section", None)
    return section if section is not None and section.attached and graph.findChild(section.clip) >= 0 else None


def section_stamp():
    """Changes when a section view is turned on, off or moved; None while there is none."""
    from . import sectionmore, sectionview
    section = getattr(sectionview._controller, "section", None)
    if section is None or not section.attached:
        return None
    kept = section.settings
    return str([sectionmore.active_frames(kept), kept.graphics_only, kept.method, kept.zones, kept.by_body, kept.bodies,
                kept.include_bodies, kept.trans_on])


def cutter(graph):
    """While a section view draws the cut model by itself, it hides everything after its clip plane. Then:
    (where in the graph to stand, a function that cuts a pick the same way), else None."""
    from . import sectionmore
    section = _section(graph)
    if section is None or not sectionmore.solid_mode(section.settings):
        return None
    kept = section.settings
    region = sectionmore.removed_region(kept, max(section._size, 1.0), section._center)

    def cut(pick):
        if region is None or pick.kind in ("sheet", "line") or not sectionmore.body_cut(kept, pick.body):
            return pick
        rest = pick.shape.cut(region)
        return pick._replace(shape=rest) if not rest.isNull() and rest.Vertexes else None
    return graph.findChild(section.clip), cut
