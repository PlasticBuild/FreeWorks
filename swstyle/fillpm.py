# SPDX-License-Identifier: LGPL-2.1-or-later
"""The Fill Pattern page: what Fill Boundary takes, and the sizes of a seed cut that belong together.

Fill Boundary takes a flat face, more faces in its plane, a closed sketch (a click on any of its lines takes the
sketch) and the edges of a closed outline. After a face or a sketch the clicks go on to the next empty box; a face
in the same plane still joins the boundary then, any other face is the seed."""
import math

from . import simplefeature as sf

_LINKED = {"SeedSide": lambda v, sides: v * math.sqrt(2),
           "SeedInner": lambda v, sides: v * 2.0,
           "SeedOuter": lambda v, sides: v * 2.0 * math.cos(math.pi / sides)}
_SIZE = {"Circle": "Diameter", "Square": "Dimension", "Diamond": "Diagonal"}


def _makes_seed(obj):
    return getattr(obj, "Seed", "") == "Create seed cut"


def _level(shapes, holder, element):
    """True when a face or a sketch lies in the plane of the shapes picked before it; None when there are none."""
    import Part
    from . import patterns
    try:
        if not shapes:
            return None
        shape = Part.getShape(holder)
        face = shape.getElement(element) if element else patterns._closed_region(shape.Edges)[0]
        there = shapes[0].Surface if shapes[0].ShapeType == "Face" else Part.makeCompound(shapes).findPlane()
        mine = face.Surface
        if not isinstance(mine, Part.Plane) or not isinstance(there, Part.Plane):
            return False
        axis = there.Axis.normalize()
        return abs(abs(mine.Axis.normalize().dot(axis)) - 1.0) < 1e-9 and abs(
            (mine.Position - there.Position).dot(axis)) < 1e-5
    except Exception as err:
        sf._fw_log("fillpm.py:plane", err)
        return False


def _in_plane(obj, holder, element):
    try:
        return _level([s for _o, s in sf.elements(obj, "Boundary")], holder, element)
    except Exception as err:
        sf._fw_log("fillpm.py:boundary", err)
        return False


def picked_before(pairs):
    """({box: picks}) of what was selected before the command: the first face and the ones in its plane are the
    boundary, a face of another plane names the feature to pattern."""
    import Part
    boundary, seeds, shapes = [], [], []
    for holder, element in pairs:
        if element.startswith("Face") and _level(shapes, holder, element) is False:
            maker = sf._face_maker(holder, element, None)
            if maker is not None and maker not in seeds:
                seeds.append(maker)
            continue
        boundary.append((holder, element))
        shapes.append(Part.getShape(holder).getElement(element) if element else Part.getShape(holder))
    return dict({"Boundary": boundary}, **({"Features": seeds} if seeds else {}))


def route(obj, active, holder, element):
    """The box a click belongs to."""
    if element.startswith("Face") and active in ("Direction", "SeedPoint"):
        if _in_plane(obj, holder, element):
            return "Boundary"
        return active if _makes_seed(obj) else "Features"
    if (active == "Boundary" and not element and not _makes_seed(obj) and obj.Boundary
            and getattr(holder, "TypeId", "").startswith("PartDesign::")
            and not holder.TypeId.startswith(sf._NOT_SEEDS)):
        return "Features"       # a feature clicked in the tree
    return active


def take(obj, name, holder, element):
    """(element, True to take the place of what is there) of a pick, None to leave it."""
    if name != "Boundary":
        return element, False
    from . import patterns
    if patterns._is_sketch(holder):
        return "", _in_plane(obj, holder, "") is False if obj is not None else False
    if not element:
        kind = getattr(holder, "TypeId", "")
        if kind in sf._PLANES + sf._LINES or kind == "PartDesign::Body":
            return None
        shape = getattr(holder, "Shape", None)
        if shape is None or shape.isNull() or shape.Faces or not shape.Edges:
            return None         # a feature, a plane, an axis: no outline
        return "", False
    if element.startswith("Face"):
        return element, obj is not None and _in_plane(obj, holder, element) is False
    return element, False


class Page(sf.Panel):
    def _changed(self, *args):
        if not self.busy and not getattr(self, "_fw_closed", False):
            try:
                self._link()
            except Exception as err:
                sf._fw_log("fillpm.py:link", err)
        super()._changed(*args)

    def _link(self):
        """A diamond's side or a polygon's radius typed: the size they stand for goes with it."""
        for name, size in _LINKED.items():
            box = self.widgets[name]
            if getattr(box, "_fw_typed", False) or box.value() != box._fw_shown:
                self._put("SeedSize", size(box.value(), max(3, self.widgets["SeedSides"].value())))
                return

    def _put(self, name, value, shown=False):
        box = self.widgets[name]
        blocked = box.blockSignals(True)
        box.setValue(value)
        box.blockSignals(blocked)
        if shown:
            box._fw_shown = box.value()

    def _name(self, name, text):
        box = self.widgets[name]
        form = box.parentWidget().layout() if box.parentWidget() is not None else None
        label = form.labelForField(box) if hasattr(form, "labelForField") else None
        if label is not None and label.text() != text:
            label.setText(text)

    def _show(self):
        super()._show()
        obj = self.obj
        for name in _LINKED:
            self._put(name, float(getattr(obj, name)), shown=True)
        self._name("SeedSize", _SIZE.get(obj.SeedShape, "Diameter"))
        each = "Instances per side" if obj.Layout in ("Square", "Polygon") else "Instances per loop"
        self._name("PerLoop", each)
        button = self.widgets["SpacingMode"].buttons.get("Instances per loop")
        if button is not None:
            button.setText(each)


def install(spec):
    spec.signed, spec.picked_before = ("Margin",), picked_before
    spec.panel, spec.route, spec.take, spec.hand_on = Page, route, take, ("Boundary",)
