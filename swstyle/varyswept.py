# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sweeps and Lofts made again with other dimensions, for Variable Pattern and Instances to Vary.

SolidWorks varies the dimensions of every sketch of such a feature: the profiles, the path, the guide curves. Here each sketch
that changes is solved beside the part, and the feature is made again from the changed curves. FreeCAD's own Loft and Pipe are
made by FreeCAD in a hidden document, with all their options; FreeWorks' Loft and Sweep (loftsweep) by their own rule, which
reads the changed sketches in place of the part's.

A profile that is attached to the path goes along with it, also over a plane. What takes its edges from a sketch that changes
(external geometry) could not follow, and says so.
"""
import re

import FreeCAD as App
import Part

from . import copynames

NATIVE = {"PartDesign::AdditivePipe": ("Profile", "Sections", "Spine", "AuxiliarySpine"),
          "PartDesign::SubtractivePipe": ("Profile", "Sections", "Spine", "AuxiliarySpine"),
          "PartDesign::AdditiveLoft": ("Profile", "Sections"), "PartDesign::SubtractiveLoft": ("Profile", "Sections")}
OWN = {"Loft": ("Profiles", "Guides", "Centerline"), "Cut-Loft": ("Profiles", "Guides", "Centerline"),
       "Sweep": ("Profile", "Path", "Guides"), "Cut-Sweep": ("Profile", "Path", "Guides")}
# picks of theirs that are no curves of the shape, but can be on a sketch that changes
ALSO = ("Connectors", "StartVector", "EndVector", "GuideVector", "DirectionVector")
SETTINGS = ("Mode", "Binormal", "AuxiliaryCurvilinear", "AuxiliarySpineTangent", "SpineTangent", "Transformation", "Transition",
            "Closed", "Ruled", "AllowMultiFace", "Refine", "Reversed", "Midplane", "FuzzyTolerance")
SKETCH = "Sketcher::SketchObject"
SCRATCH = "FreeWorksVarySwept"


def _own(feature):
    """The boxes with picks of FreeWorks' Loft or Sweep, None for another feature."""
    return OWN.get(str(getattr(feature, "SWStyleKind", "")))


def takes(feature):
    """A Sweep or Loft that can be made again. A Solid Profile is a body, which has no dimensions here."""
    if feature.TypeId in NATIVE:
        return True
    return _own(feature) is not None and str(getattr(feature, "ProfileType", "")) != "Solid Profile"


def _picks(feature, name):
    """[(object, [names])] of one of its boxes."""
    value = getattr(feature, name, None)
    if not value:
        return []
    if isinstance(value, App.DocumentObject):
        return [(value, [])]
    if isinstance(value, tuple) and isinstance(value[0], App.DocumentObject):
        value = [value]
    out = []
    for item in value:
        source, subs = (item, []) if isinstance(item, App.DocumentObject) else item
        out.append((source, [subs] if isinstance(subs, str) else list(subs)))
    return [(source, subs) for source, subs in out if source is not None]


def _sources(feature, also=()):
    """What the feature is made from, each once."""
    names = (NATIVE.get(feature.TypeId) or _own(feature) or ()) + tuple(also)
    return list(dict.fromkeys(source for name in names for source, _subs in _picks(feature, name)))


def sketches(feature):
    """The sketches whose dimensions are the feature's, in its order: profiles, path, guide curves."""
    return [source for source in _sources(feature) if source.TypeId == SKETCH]


def own(feature):
    """[(property, unit)] of its own dimensions."""
    if _own(feature) is None:
        return []
    out = []
    if str(getattr(feature, "ProfileType", "")) == "Circular Profile":
        out.append(("Diameter", "mm"))
    if getattr(feature, "Thin", False):
        out.append(("Thickness", "mm"))
        if str(getattr(feature, "ThinType", "")) == "Two-Direction":
            out.append(("Thickness2", "mm"))
    return out


class _Changed:
    """A sketch with other curves, for code that reads it as it reads the sketch."""

    def __init__(self, sketch, shape):
        self.__dict__.update(_sketch=sketch, Shape=shape)

    def __getattr__(self, name):
        return getattr(self._sketch, name)


# ---------------------------------------------------------------------------------- what goes along
def _reads(obj):
    """What obj is placed on or takes edges from: ([its supports], [the objects of its external geometry])."""
    support = getattr(obj, "AttachmentSupport", None) if str(getattr(obj, "MapMode", "Deactivated")) != "Deactivated" else None
    return ([o for o, _subs in support or []], [o for o, _subs in getattr(obj, "ExternalGeometry", None) or []])


def _places(feature, shapes, changed):
    """{name: new placement} of the sketches that stand on one that changed. shapes(sketch): its curves now."""
    places, done = {}, {}

    def moved(obj, trail=()):
        """Whether obj changes with the changed sketches; its place is in places then."""
        if obj.Name in done:
            return done[obj.Name]
        if obj in trail:
            return False
        if obj.TypeId != SKETCH and not hasattr(obj, "AttachmentSupport"):
            if not obj.isDerivedFrom("PartDesign::Feature") and any(changed.get(o.Name) for o in obj.OutListRecursive):
                raise RuntimeError("%s is made from a sketch that would change, and cannot follow it" % obj.Label)
            return False
        supports, taken = _reads(obj)
        if any(changed.get(o.Name) or moved(o, trail + (obj,)) for o in taken):
            raise RuntimeError("%s takes edges from a sketch that would change, and cannot follow it" % obj.Label)
        if not any([changed.get(o.Name) or moved(o, trail + (obj,)) for o in supports]):
            done[obj.Name] = False
            return False
        if all(o.TypeId != SKETCH for o in supports):       # on a plane that goes along
            first = next(o for o in supports if done.get(o.Name))
            place = places[first.Name].multiply(first.Placement.inverse()).multiply(obj.Placement)
        else:
            place = _attached(obj, shapes, places)
        places[obj.Name], done[obj.Name] = place, True
        return True
    for source in _sources(feature, ALSO if _own(feature) else ()):
        moved(source)
    return places


def _attached(obj, shapes, places):
    """Where obj stands when its supports are as shapes(sketch) gives them."""
    doc = _document()
    try:
        references = []
        for source, subs in obj.AttachmentSupport:
            holder = doc.addObject("Part::Feature", "Support")
            holder.Shape = shapes(source) if source.TypeId == SKETCH else source.Shape
            if source.TypeId != SKETCH and source.Name in places:
                raise RuntimeError("%s stands on more than one thing that would change" % obj.Label)
            references += [(holder, sub) for sub in ([subs] if isinstance(subs, str) else subs) or [""]]
        engine = Part.AttachEngine(obj.AttacherType)
        engine.readParametersFromFeature(obj)
        engine.References = references
        place = engine.calculateAttachedPlacement(obj.Placement)
    except (ValueError, Part.OCCError) as error:
        raise RuntimeError("%s cannot be placed again (%s)" % (obj.Label, error))
    finally:
        _close(doc)
    if place is None:
        raise RuntimeError("%s cannot be placed again" % obj.Label)
    return place


# ---------------------------------------------------------------------------------- the solid again
def made(feature, geometry, shape_of, change):
    """The feature's material with other curves. geometry: {sketch name: its geometry}; shape_of(sketch, geometry): the curves of
    a sketch as Sketch.Shape has them; change: {own dimension: how much more}."""
    by_name = {sketch.Name: sketch for sketch in sketches(feature)}
    shapes = {name: shape_of(by_name[name], some) for name, some in geometry.items()}
    places = {}

    def now(sketch):
        shape = shapes.get(sketch.Name)
        if shape is None:
            shape = sketch.Shape
        place = places.get(sketch.Name)
        if place is not None:
            shape = shape.copy()
            shape.Placement = place.multiply(sketch.Placement.inverse()).multiply(shape.Placement)
        return shape
    if geometry:
        places.update(_places(feature, now, {name: True for name in geometry}))
    if feature.TypeId in NATIVE:
        return _native(feature, geometry, places)
    from . import loftsweep, ownframe
    given = {}
    for name in _own(feature) + ALSO:
        links = [(_Changed(source, now(source)) if source.Name in shapes or source.Name in places else source, subs or [""])
                 for source, subs in _picks(feature, name)]
        if links:
            given[name] = links
    for name, more in change.items():
        value = float(getattr(feature, name)) + more
        if value <= 1e-7:
            raise RuntimeError("the size would be %.4g mm" % value)
        given[name] = App.Units.Quantity(value, App.Units.Length)
    settings = _settings(feature, given)
    with ownframe.reading(feature):
        _shape, tool = (loftsweep._sweep if "Path" in _own(feature) else loftsweep._loft)(settings, None)
    if tool is None or tool.isNull():
        return None
    return tool


def _settings(feature, given):
    from . import loftsweep

    class Again(loftsweep._Settings):
        """Not the saved feature: loftsweep compares that with what older versions made."""

        def __getattr__(self, name):
            if name == "AddSubShape":
                return None
            return super().__getattr__(name)
    return Again(feature, **given)


def _native(feature, geometry, places):
    doc = _document()
    doc.UseHasher = False       # names that can be read, see _steady
    try:
        twins = {}
        for source in _sources(feature):
            if source.TypeId == SKETCH:
                twin = _twin(doc, source, geometry.get(source.Name) or source.Geometry)
                twin.Placement = places.get(source.Name, source.Placement)
            else:
                twin = doc.addObject("Part::Feature", "Source")
                twin.Shape = source.Shape
            twins[source.Name] = twin
        again = doc.addObject(feature.TypeId.replace("Subtractive", "Additive"), "Again")
        for name in SETTINGS:
            if name in feature.PropertiesList and name in again.PropertiesList:
                setattr(again, name, getattr(feature, name))
        for name in NATIVE[feature.TypeId]:
            picks = [(twins[source.Name], subs) for source, subs in _picks(feature, name)]
            if picks:
                setattr(again, name, picks if name == "Sections" else picks[0])
        doc.recompute()
        if "Invalid" in again.State or again.AddSubShape.isNull():
            raise RuntimeError(again.getStatusString() if "Invalid" in again.State else "FreeCAD makes no solid of it")
        tool = _steady(again.AddSubShape.copy(), doc.Objects[0].ID)
        tool.Placement = again.Placement.multiply(tool.Placement)
        return tool
    finally:
        _close(doc)


def _steady(shape, first):
    """The names of shape's elements without the numbers that its objects have in the hidden document: they are other ones each
    time, and the same steps are to give the same names."""
    names = {}
    for name, element in shape.ElementMap.items():
        names.setdefault(re.sub(r":H(-?)([0-9a-f]+)(:[0-9a-f]+)?",
                                lambda m: ":H%s%x" % (m[1], abs(int(m[2], 16) - first)), name), element)
    shape.ElementMap = {}
    shape.ElementMap = names
    return shape


def _twin(doc, sketch, geometry):
    twin = doc.addObject(SKETCH, "Curves")
    twin.addGeometry(list(geometry))
    for index in range(sketch.GeometryCount):
        if sketch.getConstruction(index):
            twin.setConstruction(index, True)
    if "MakeInternals" in sketch.PropertiesList:
        twin.MakeInternals = sketch.MakeInternals
    return twin


class Curves:
    """The curves of a sketch with other geometry, as FreeCAD makes them of a sketch: the same order and the same start (a
    plane at the end of a path needs it), with the names that the sketch's have."""

    def __init__(self, sketch):
        self.sketch, self.names = sketch, None

    def shape(self, geometry):
        if self.names is None:
            self.names = copynames.SeedNames(self._plain(self.sketch.Geometry), self.sketch.Shape)
        return self.names.put(self._plain(geometry))

    def _plain(self, geometry):
        doc = _document()
        try:
            twin = _twin(doc, self.sketch, geometry)
            doc.recompute()
            shape = twin.Shape.copy()
            shape.Placement = self.sketch.Placement
            return shape
        finally:
            _close(doc)


def _document():
    from . import scratchdoc
    active = App.ActiveDocument
    doc = scratchdoc.new(SCRATCH)
    scratchdoc.restore_active(active, doc)
    return doc


def _close(doc):
    from . import scratchdoc
    scratchdoc.close_temporary(doc, *(doc.Objects if scratchdoc.is_temporary(doc) else ()))
