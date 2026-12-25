# SPDX-License-Identifier: LGPL-2.1-or-later
"""Names FreeCAD takes away in 27.2, put back for us when they are gone.

FreeCAD 26.3 marked these as outdated; it plans to remove them in 27.2. We use them in about 1,400 places. On a FreeCAD that
still has a name nothing is touched, and up to 27.0 nothing is even looked at. Where a name is gone it is added to FreeCAD's
class again and does the same with what FreeCAD offers instead:

obj.getGlobalPlacement()                    the places of all the groups around obj, multiplied
circle.Center, also of ellipses and arcs    Location
shape.multiFuse(shapes, tolerance)          fuse
view.ShapeColor                             ShapeAppearance: read from the first, written to all
material.PhysicalProperties and
material.AppearanceProperties               PropertyObjects, as texts
Gui.SendMsgToActiveView(message)            sendMessage of the active window
Part.insert(path, document name)            Shape.read (we use it for .brep only)

install() runs when the add-on is loaded, and again when FreeCAD's window is there. What could not be put back stands in the
Report view."""
import FreeCAD as App

LOOK_FROM = (27, 1)
restored, failed = [], []


def install():
    try:
        if tuple(int(n) for n in App.Version()[:2]) >= LOOK_FROM:
            _look()
    except Exception as error:
        _fail("names", error)


def _look():
    import Materials
    import Part
    _put(App.GeoFeature, "getGlobalPlacement", _place)
    for kind in (Part.Conic, Part.ArcOfConic):
        _put(kind, "Center", property(lambda self: self.Location, _set_centre))
    _put(Part.Shape, "multiFuse", _multi_fuse)
    for name, belongs in (("PhysicalProperties", "hasPhysicalProperty"), ("AppearanceProperties", "hasAppearanceProperty")):
        _put(Materials.Material, name, property(lambda self, belongs=belongs: _texts(self, belongs)))
    _put(Part, "insert", _insert)
    if App.GuiUp:
        import FreeCADGui as Gui
        if hasattr(Gui, "getMainWindow"):
            _put(Gui, "SendMsgToActiveView", _send)
        _put_colour()


# ---- putting a name back
def _put(place, name, what):
    title = "%s.%s" % (place.__name__, name)
    if title in failed or hasattr(place, name):
        return
    try:
        if isinstance(place, type):
            _into_class(place, name, what)
        else:
            setattr(place, name, what)
        restored.append(title)
    except Exception as error:
        _fail(title, error)


def _into_class(kind, name, what):
    """FreeCAD's classes are written in C++ and refuse setattr, so it goes into the class's own dictionary."""
    import ctypes
    import gc
    inside = [each for each in gc.get_referents(kind.__dict__) if isinstance(each, dict)]
    if len(inside) != 1:
        raise RuntimeError("the class cannot be added to")
    inside[0][name] = what
    ctypes.pythonapi.PyType_Modified(ctypes.py_object(kind))        # Python remembers what a class has
    if not hasattr(kind, name):
        raise RuntimeError("the class does not show it")


def _fail(title, error):
    if title not in failed:
        failed.append(title)
        App.Console.PrintWarning("This FreeCAD no longer has %s, and it could not be replaced (%s). Commands that use it will stop with an "
                                 "error.\n" % (title, error))


# ---- what the names do
def _place(self):
    """As FreeCAD 26.3 does it (App/GeoFeature.cpp, GeoFeatureGroupExtension.cpp)."""
    place = getattr(self, "Placement", None)
    if not isinstance(place, App.Placement):
        return App.Placement()
    around, group = [], self.getParentGeoFeatureGroup()
    if group is not None and "Recompute" in group.State:
        raise RuntimeError("Global placement cannot be calculated on recompute")
    while group is not None and group not in around:
        around.append(group)
        group = group.getParentGeoFeatureGroup()
    result = None
    for each in [g.Placement for g in reversed(around)] + [place]:      # from the outside in, as FreeCAD multiplies
        result = each if result is None else result.multiply(each)
    return result


def _set_centre(self, point):
    self.Location = point


def _multi_fuse(self, *args, **more):
    return self.fuse(*args, **more)


def _send(message):
    import FreeCADGui as Gui
    window = Gui.getMainWindow().getActiveWindow()
    if window is not None:
        window.sendMessage(message)


def _insert(path, document):
    import os
    import Part
    doc = App.getDocument(document)
    shape = Part.Shape()
    shape.read(path)
    doc.addObject("Part::Feature", os.path.splitext(os.path.basename(path))[0]).Shape = shape
    doc.recompute()


def _texts(material, belongs):
    texts = {name: _text(each) for name, each in material.PropertyObjects.items() if getattr(material, belongs)(name)}
    return {name: text for name, text in texts.items() if text is not None}


def _text(each):
    """One property as the old lists have it, "2.7e-06 kg/mm^3"; None for one without a value."""
    if each.Empty:
        return None
    value, kind = each.Value, each.Type
    if kind in ("List", "FileList", "ImageList", "2DArray", "3DArray"):
        return ""
    if kind == "Quantity":
        unit = str(App.Units.Quantity(1.0, value.Unit)).partition(" ")[2]      # "1.0 kg/mm^3"
        return "%.6g %s" % (value.Value, unit)
    if kind == "Float":
        return "%.6g" % value
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


# ---- the colour of a shape. FreeCAD answers for ShapeColor in C++ before it asks the class, so the class can't tell whether it is gone:
#      ours is always added and stays unused as long as FreeCAD answers.
#      A component's link has no ShapeColor in 26.3 either: linkmat.py is for those.


def _put_colour():
    kinds, seen = [App.Vector.__mro__[-2]], set()       # FreeCAD's class above all others
    while kinds:
        kind = kinds.pop()
        kinds += [k for k in type.__subclasses__(kind) if k not in seen]
        seen.update(kinds)
        if kind.__name__ == "ViewProviderGeometryObject":
            _put(kind, "ShapeColor", property(_colour, _set_colour))


def _looks(view):
    looks = view.ShapeAppearance        # an AttributeError here is the right answer too: no colour
    return looks if isinstance(looks, (tuple, list)) else (looks,)


def _colour(self):
    return _looks(self)[0].DiffuseColor


def _set_colour(self, colour):
    looks = _looks(self)
    for look in looks:
        look.DiffuseColor = colour
    self.ShapeAppearance = looks
