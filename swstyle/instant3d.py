# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks Instant3D (Features tab, last button): pick the end face of an extrude and an
arrow comes out of it; drag the arrow and the extrude follows the pointer, with its depth shown
by the arrow. Letting go keeps the new depth as one undo step, Escape during the drag puts the
old depth back. While dragging, a ruler runs beside the arrow from zero depth; with the pointer on
the ruler the depth snaps to its marks, off it the depth follows the pointer freely (SolidWorks'
Instant3D ruler).

Pick a sketch with a closed profile that no feature uses yet and the arrow comes out of it too:
dragging it makes a new extrude, a boss when dragged away from the part and a cut when dragged
into it; M during the drag makes it Mid Plane (SolidWorks' Instant3D on a sketch).

Pick a sketch, or a feature built on one, in the tree and its dimensions get blue handles without
editing the sketch: drag a handle to change the dimension (the ruler snaps it as above), or click
one to type a new value (SolidWorks' Instant3D sketch manipulators). An angle dimension's handle
sits on the line it turns: drag it round the corner (the protractor snaps it to its marks) or click
it to type the angle.

Works on PartDesign Pad and Pocket with a Length or Two Lengths depth (the far face drives
Length, the face on the other side of the sketch drives Length2; Mid Plane grows both sides).
FreeCAD 1.1's pivy dragger callbacks crash, so the arrow is plain Coin nodes, the pointer is
followed with a Qt event filter on the 3D view and the selection is watched from a QTimer.
"""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

from . import viewpixel
import math
import time
import weakref

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtCore, QtWidgets

from . import events
from . import checkstate, paths, teardown

PARAM = "Instant3D"          # bool in the addon's parameters, on by default as in SolidWorks
ARROW_PX = 70                # arrow length on screen
HIT_PX = 9                   # pointer this close to the arrow grabs it
COLOR = (0.16, 0.42, 0.85)   # SolidWorks' handle blue
HOVER = (1.0, 0.55, 0.0)     # orange under the pointer, as SolidWorks highlights
# SolidWorks 2024 read 80 (sw-80-*.jpg): the Instant3D arrow is ORANGE (~255,150,15) and turns TEAL (~25,170,175)
# under the pointer. Mod/FreeWorks Instant3DArrowSW (default on); off = the blue/orange above.
SW_COLOR = (1.0, 0.59, 0.06)
SW_HOVER = (0.10, 0.67, 0.69)


def _arrow_sw():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("Instant3DArrowSW", True)
    except Exception:
        return True


def _beside_pick():
    """Mod/FreeWorks Instant3DBesidePick (default on): SolidWorks 2024 read 80 (sw-80-face-click-triad-arrow.jpg):
    a face clicked in the view shows a small X/Y triad (orange arrows, white dot, light-blue quarter ring) AT the
    click, and the depth arrow stands apart from it, lower-left along the face."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("Instant3DBesidePick", True)
    except Exception:
        return True


def _face_axes(normal):
    """The face's X and Y (global): X along the global X seen on the face (Z when the face looks along X)."""
    n = App.Vector(normal)
    n.normalize()
    for ref in (App.Vector(1, 0, 0), App.Vector(0, 0, 1), App.Vector(0, 1, 0)):
        u = ref - n * n.dot(ref)
        if u.Length > 0.3:
            u.normalize()
            v = n.cross(u)
            v.normalize()
            return u, v
    return None


BESIDE = 1.15       # the arrow's foot this many arrow lengths from the click, lower-left on the face


def _beside(face, gpl, out, base, length):
    """(arrow foot, face X, face Y) beside the click, or None (no room on the face: the arrow stays)."""
    axes = _face_axes(gpl.Rotation.multVec(out))
    if axes is None:
        return None
    u, v = axes
    foot = base - (u + v) * (BESIDE * length / 1.4142)
    try:
        local = gpl.inverse().multVec(foot)
        if not _pick_inside(face, local):
            return None
    except Exception as err:
        _fw_log("instant3d.beside", err)
        return None
    return foot, u, v


def _pick_triad_node(triad, length):
    from pivy import coin
    at, u, v = triad
    arm = length * 0.95
    sep = coin.SoSeparator()
    # the light-blue quarter ring between the arms
    fan = coin.SoSeparator()
    fm = coin.SoMaterial()
    fm.diffuseColor.setValue(0.62, 0.84, 1.0)
    fm.transparency.setValue(0.45)
    pts = [at]
    r = arm * 0.62
    for k in range(13):
        a = math.pi / 2 * k / 12
        pts.append(at + u * (r * math.cos(a)) + v * (r * math.sin(a)))
    fc = coin.SoCoordinate3()
    fc.point.setValues(0, len(pts), [(p.x, p.y, p.z) for p in pts])
    fs = coin.SoIndexedFaceSet()
    idx = []
    for k in range(1, len(pts) - 1):
        idx += [0, k, k + 1, -1]
    fs.coordIndex.setValues(0, len(idx), idx)
    for child in (fm, fc, fs):
        fan.addChild(child)
    sep.addChild(fan)
    for axis, name in ((u, "X"), (v, "Y")):
        part = coin.SoSeparator()
        m = coin.SoMaterial()
        m.diffuseColor.setValue(*SW_COLOR)
        line = coin.SoCoordinate3()
        tip = at + axis * arm
        line.point.setValues(0, 2, [(at.x, at.y, at.z), (tip.x, tip.y, tip.z)])
        style = coin.SoDrawStyle()
        style.lineWidth.setValue(3)
        ls = coin.SoLineSet()
        head = coin.SoSeparator()
        hx = coin.SoTransform()
        hx.translation.setValue(tip.x, tip.y, tip.z)
        hx.rotation.setValue(coin.SbRotation(coin.SbVec3f(0, 1, 0), coin.SbVec3f(axis.x, axis.y, axis.z)))
        cone = coin.SoCone()
        cone.bottomRadius.setValue(length * 0.07)
        cone.height.setValue(length * 0.18)
        head.addChild(hx)
        head.addChild(cone)
        label = coin.SoSeparator()
        lm = coin.SoMaterial()
        lm.diffuseColor.setValue(0.0, 0.0, 0.0)
        spot = at + axis * (arm + length * 0.22)
        lt = coin.SoTranslation()
        lt.translation.setValue(spot.x, spot.y, spot.z)
        lf = coin.SoFont()
        lf.size.setValue(14)
        txt = coin.SoText2()
        txt.string.setValue(name)
        for child in (lm, lt, lf, txt):
            label.addChild(child)
        for child in (m, style, line, ls, head, label):
            part.addChild(child)
        sep.addChild(part)
    dot = coin.SoSeparator()
    dm = coin.SoMaterial()
    dm.diffuseColor.setValue(1.0, 1.0, 1.0)
    dt = coin.SoTranslation()
    dt.translation.setValue(at.x, at.y, at.z)
    ball = coin.SoSphere()
    ball.radius.setValue(length * 0.06)
    for child in (dm, dt, ball):
        dot.addChild(child)
    sep.addChild(dot)
    return sep


def _color():
    return SW_COLOR if _arrow_sw() else COLOR


def _hover():
    return SW_HOVER if _arrow_sw() else HOVER


def handle_hover():
    """The hover colour of FreeWorks' drag handles (PropertyManager arrows too): SolidWorks' teal with
    Instant3DArrowSW on, else the old orange (review N1, handlesw r1)."""
    return _hover()
STEP = 0.01                  # mm the depth is rounded to while dragging
MIN_DEPTH = 0.01
RULER_GAP_PX = 40            # ruler this far beside the arrow
RULER_SNAP_PX = 14           # pointer this close to the ruler snaps to its marks
TICK_MIN_PX = 8              # marks at least this far apart on screen
RULER_COLOR = (0.15, 0.15, 0.15)


def nice_step(raw):
    """The smallest 1, 2 or 5 x 10^n at least raw."""
    if raw <= 0:
        return 1.0
    e = math.floor(math.log10(raw))
    for m in (1, 2, 5, 10):
        step = m * 10 ** e
        if step >= raw * (1 - 1e-9):
            return float(step)
    return float(10 ** (e + 1))


def _say(text):
    try:
        Gui.getMainWindow().statusBar().showMessage(text, 6000)
    except Exception as _fw_err:
        _fw_log("instant3d.py:status", _fw_err)


def unit_mm(doc=None):
    """One of the part's length units in mm: a ruler's marks are round numbers in it."""
    try:
        from . import dimensionpm
        return float(dimensionpm.unit_of({}, doc or App.ActiveDocument)[1]) or 1.0
    except Exception as _fw_err:
        _fw_log("instant3d.py:unit", _fw_err)
        return 1.0


def enabled():
    return paths.params().GetBool(PARAM, True)


def _plane_of(face):
    """(point, unit normal) of a planar face, or None."""
    try:
        surf = face.Surface
        if not hasattr(surf, "Axis") or surf.__class__.__name__ != "Plane":
            return None
        n = App.Vector(face.normalAt(0, 0))
        n.normalize()
        return App.Vector(face.CenterOfMass), n
    except Exception:
        return None


_PICK = {}          # what was measured on the face picked last


def _on_pick(face, what, measure):
    """measure() of the picked face, kept until another face is picked. The arrow's place is looked at seven times a second as
    long as a face is selected, once for every feature: a big face with hundreds of holes takes 0.05 s each time."""
    if not (_PICK and _PICK["face"].isEqual(face)):
        _PICK.clear()
        _PICK["face"] = face
    if what not in _PICK:
        if len(_PICK) > 64:             # one entry for every place on the face the arrow was tried at
            _PICK.clear()
            _PICK["face"] = face
        _PICK[what] = measure()
    return _PICK[what]


def _pick_plane(face):
    plane = _on_pick(face, "plane", lambda: _plane_of(face))
    return plane and (App.Vector(plane[0]), App.Vector(plane[1]))


def _pick_centre(face):
    return App.Vector(_on_pick(face, "centre", lambda: _centre(face)))


def _pick_inside(face, point):
    return _on_pick(face, tuple(point), lambda: face.isInside(point, 1e-5, True))


def _same_plane(face, plane, tol=1e-5):
    p = _plane_of(face)
    if p is None:
        return False
    c, n = p
    pc, pn = plane
    return abs(abs(n.dot(pn)) - 1) < 1e-7 and abs((c - pc).dot(pn)) < tol


def _in_tool(feature, plane):
    """A plane of the body in the coordinates of the feature's AddSubShape, the feature's own: they are the body's only
    while the part's first sketch is on the Top Plane."""
    at = feature.Placement.inverse()
    return at.multVec(plane[0]), at.Rotation.multVec(plane[1])


def _sketch_plane(feature):
    """(origin, normal) of the feature's sketch, in the body's coordinates."""
    profile = feature.Profile[0] if isinstance(feature.Profile, tuple) else feature.Profile
    if profile is None or not hasattr(profile, "Placement"):
        return None
    pl = profile.Placement
    return pl.Base, pl.Rotation.multVec(App.Vector(0, 0, 1))


def _sides(feature):
    """'one', 'two' or 'symmetric'. FreeCAD 1.1 has SideType (One side / Two sides / Symmetric)
    with Type and Type2 per side; older files have Midplane and a TwoLengths Type."""
    side = getattr(feature, "SideType", "One side")
    if side == "Symmetric" or getattr(feature, "Midplane", False):
        return "symmetric"
    if side == "Two sides" or str(feature.Type).lstrip("?") == "TwoLengths":
        return "two"
    return "one"


def depth_handle(feature, face):
    """For a picked face of a Pad/Pocket, what dragging it changes: (property, unit direction
    the face moves for a bigger value, factor) or None. factor is 2 for Symmetric (both sides
    grow, the picked face moves half the change)."""
    if feature.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
        return None
    plane = _sketch_plane(feature)
    sub = getattr(feature, "AddSubShape", None)
    if plane is None or sub is None or sub.isNull():
        return None
    from . import bossthrough
    origin, normal = plane
    fp = _pick_plane(face)
    if fp is None or abs(abs(fp[1].dot(normal)) - 1) > 1e-7:
        return None
    sides, picked = _sides(feature), _in_tool(feature, fp)
    # the caps of the added/removed prism parallel to the sketch, and which one the face sits on
    for cap in sub.Faces:
        if not _same_plane(cap, picked):
            continue
        dist = (feature.Placement.multVec(cap.CenterOfMass) - origin).dot(normal)
        if abs(dist) < 1e-6:
            return None          # the face on the sketch plane does not move
        out = normal * (1 if dist > 0 else -1)
        if sides == "symmetric":
            return ("Length", out, 2.0) if feature.Type == "Length" else None
        if sides == "two":
            # Length goes along the extrude direction; Length2 the other way
            first = out.dot(_extrude_direction(feature, normal)) > 0
            if str(feature.Type).lstrip("?") == "TwoLengths":
                return ("Length" if first else "Length2"), out, 1.0
            kind = feature.Type if first else getattr(feature, "Type2", "Length")
            if bossthrough.has(feature, 1 if first else 2):
                return None         # Through All: the part says how far
            return (("Length" if first else "Length2"), out, 1.0) if kind == "Length" else None
        return ("Length", out, 1.0) if feature.Type == "Length" and not bossthrough.has(feature) else None
    return None


def _value_text(v, unit, doc=None):
    """T3/CG-1153: lengths in the part's unit and decimals (FreeCAD's UserString follows the live schema)."""
    if unit == App.Units.Length:
        try:
            from . import pmlength
            return pmlength.doc_length_text(v, doc=doc)
        except Exception:
            pass
    return App.Units.Quantity(v, unit).UserString


class _SketchDatum:
    """A driving length dimension of an extrude's sketch, as Instant3D sees it: its value as Value
    (SolidWorks: drag a side face of an extrude and the sketch dimension behind it follows)."""
    TypeId = "SWStyle::SketchDatum"

    def __init__(self, sketch, index):
        self.sketch, self.index = sketch, index
        self.Document, self.Label = sketch.Document, sketch.Label
        self.Name = "%s.%d" % (sketch.Name, index)

    @property
    def InList(self):
        return self.sketch.InList

    @property
    def Visibility(self):
        return True

    @property
    def Value(self):
        return App.Units.Quantity(float(self.sketch.Constraints[self.index].Value), App.Units.Length)

    @Value.setter
    def Value(self, value):
        v = float(getattr(value, "Value", value))
        if abs(float(self.sketch.Constraints[self.index].Value) - v) > 1e-12:
            from .fwsketch import modifybox
            modifybox.set_value(self.sketch, self.index, App.Units.Quantity(v, App.Units.Length))


def side_handle(feature, face):
    """A side face of a Pad/Pocket (square to its sketch): the sketch's length dimension that moves
    it, as (_SketchDatum, direction the face moves for a bigger value, factor) or None."""
    plane = _sketch_plane(feature)
    sub = getattr(feature, "AddSubShape", None)
    fp = _pick_plane(face)
    if plane is None or fp is None or sub is None or sub.isNull():
        return None
    origin, normal = plane
    if abs(fp[1].dot(normal)) > 1e-7:
        return None
    picked = _in_tool(feature, fp)
    if not any(_same_plane(f, picked) for f in sub.Faces):
        return None
    sketch = feature.Profile[0] if isinstance(feature.Profile, tuple) else feature.Profile
    if sketch is None or sketch.TypeId != "Sketcher::SketchObject":
        return None
    rot = sketch.Placement.Rotation
    local_n = rot.inverted().multVec(fp[1])
    for i, _name, p, d, factor, _signed in dimension_handles(sketch):
        c = sketch.Constraints[i]
        if c.Type not in ("Distance", "DistanceX", "DistanceY") or float(c.Value) <= 0:
            continue
        if abs(abs(d.dot(local_n)) - 1) > 1e-7:
            continue
        if abs((sketch.Placement.multVec(p) - fp[0]).dot(fp[1])) > 1e-6:
            continue                 # the dimension's moving end is not on this face
        return _SketchDatum(sketch, i), rot.multVec(d), factor
    return None


DRESS_TYPES = ("PartDesign::Fillet", "PartDesign::Chamfer", "PartDesign::Revolution", "PartDesign::Groove",
               "PartDesign::Hole", "PartDesign::Thickness")


def _new_face(feature, face):
    """True when the face is one this feature made (not in the shape it started from)."""
    base = getattr(feature, "BaseFeature", None)
    if base is None or base.Shape.isNull():
        return True
    c, a = face.CenterOfMass, face.Area
    return not any(abs(f.Area - a) < 1e-6 and f.CenterOfMass.distanceToPoint(c) < 1e-6 for f in base.Shape.Faces)


def dress_handle(feature, face):
    """SolidWorks' Instant3D on a fillet, chamfer or revolve face: (property, direction, factor).
    A fillet face drags its Radius, a chamfer face its Size (both by pulling the face into the
    corner), the end face of a revolve or groove turns its Angle (factor: degrees per mm)."""
    kind = feature.TypeId
    if kind in ("PartDesign::Fillet", "PartDesign::Chamfer"):
        if not _new_face(feature, face):
            return None
        surf = type(face.Surface).__name__
        if kind == "PartDesign::Fillet":
            radius = float(feature.Radius)
            r = getattr(face.Surface, "Radius", getattr(face.Surface, "MinorRadius", None))
            if r is None or abs(r - radius) > 1e-4 * max(radius, 1.0):
                return None
            prop = "Radius"
        else:
            if surf != "Plane" or str(getattr(feature, "ChamferType", "Equal distance")) != "Equal distance":
                return None
            prop = "Size"
        from . import filletpm
        point = filletpm._point_inside(face)
        if point is None:
            return None
        u, v = face.Surface.parameter(point)
        # normalAt already accounts for reversed faces. A larger
        # outside bevel removes material, an inside one fills the
        # corner. Classify the picked patch, not the whole feature.
        normal = App.Vector(face.normalAt(u, v))
        if feature.BaseFeature.Shape.isInside(point, 1e-7, True):
            normal = normal * -1
        return prop, normal, 1.0
    if kind == "PartDesign::Hole":
        return _hole_handle(feature, face)
    if kind == "PartDesign::Thickness":
        # a shell's inside face: dragging it into the hollow makes the wall thicker
        if not _new_face(feature, face) or str(getattr(feature, "Mode", "Skin")) != "Skin":
            return None
        u, v = face.Surface.parameter(_centre(face))     # inward or outward, the new wall face moves out of the material
        n = App.Vector(face.normalAt(u, v))
        if face.Orientation == "Reversed":
            n = n * -1
        return "Value", n, 1.0
    if kind in ("PartDesign::Revolution", "PartDesign::Groove"):
        if str(getattr(feature, "Type", "Angle")) not in ("Angle", "0") or _sides(feature) != "one":
            return None
        fp = _plane_of(face)
        if fp is None:
            return None
        base, axis = App.Vector(feature.Base), App.Vector(feature.Axis)
        if axis.Length < 1e-9 or abs(fp[1].dot(axis)) > 1e-6:
            return None
        axis.normalize()
        plane = _sketch_plane(feature)
        centre = _centre(face)
        if plane is not None and abs((centre - plane[0]).dot(plane[1])) < 1e-6:
            return None              # the face on the sketch plane stays put
        r = centre - base
        r = r - axis * r.dot(axis)
        if r.Length < 1e-6:
            return None
        way = axis.cross(r)
        way.normalize()
        # the way the end face moves for more angle: away from the sketch plane round the axis
        if plane is not None and (centre + way * 1e-3 - plane[0]).dot(plane[1]) * (centre - plane[0]).dot(plane[1]) < 0:
            way = way * -1
        return "Angle", way, 180.0 / (math.pi * r.Length)
    return None


def _rotary(feat, prop, gpl, base, direction):
    """A revolve's or groove's end face turns round its axis: {"centre" (on the axis, level with
    the face), "axis", "arm" (axis to face centre), "zero" (unit arm at angle 0, the sketch
    plane), "sign" (+1 when more angle turns the right-hand way round axis)}. None otherwise."""
    if prop != "Angle" or feat.TypeId not in ("PartDesign::Revolution", "PartDesign::Groove"):
        return None
    try:
        origin = gpl.multVec(App.Vector(feat.Base))
        axis = gpl.Rotation.multVec(App.Vector(feat.Axis))
    except Exception:
        return None
    if axis.Length < 1e-9:
        return None
    axis.normalize()
    r = base - origin
    centre = origin + axis * r.dot(axis)
    arm = base - centre
    if arm.Length < 1e-6:
        return None
    sign = 1.0 if axis.cross(arm).dot(direction) > 0 else -1.0
    angle = float(feat.Angle.Value)
    zero = App.Rotation(axis, -sign * angle).multVec(arm)
    zero.normalize()
    return {"centre": centre, "axis": axis, "arm": arm, "zero": zero, "sign": sign}


class _PlaneOffset:
    """A reference plane made at an Offset distance (refplane), as Instant3D sees it: its distance as
    a length property, Offset (SolidWorks: pick the plane and drag its arrow)."""
    TypeId = "SWStyle::PlaneOffset"

    def __init__(self, plane, sign):
        self.plane, self.sign = plane, sign
        self.Document, self.Name, self.Label = plane.Document, plane.Name, plane.Label

    @property
    def Visibility(self):
        return self.plane.Visibility

    @property
    def Offset(self):
        return App.Units.Quantity(abs(self.plane.AttachmentOffset.Base.z), App.Units.Length)

    @Offset.setter
    def Offset(self, value):
        import json
        v = float(getattr(value, "Value", value))
        off = App.Placement(self.plane.AttachmentOffset)
        off.Base = App.Vector(off.Base.x, off.Base.y, self.sign * v)
        self.plane.AttachmentOffset = off
        if "SWPlaneD1" in self.plane.PropertiesList:
            self.plane.SWPlaneD1 = v        # the plane is rebuilt from its dimension
        try:
            data = json.loads(self.plane.Constraints)
            data["refs"][0]["value"] = v        # Edit Feature opens with the dragged distance
            self.plane.Constraints = json.dumps(data)
        except Exception as _fw_err:
            _fw_log("instant3d.py:plane-constraints", _fw_err)


def plane_handle(obj):
    """For a picked plane made at an Offset distance from one plane or face: (_PlaneOffset, base in
    body coordinates, unit direction a bigger distance moves it) or None."""
    import json
    if getattr(obj, "TypeId", "") != "PartDesign::Plane" or "Constraints" not in obj.PropertiesList:
        return None
    try:
        refs = json.loads(obj.Constraints or "{}").get("refs", [])
    except Exception:
        return None
    if len(refs) != 1 or refs[0].get("constraint") != "Distance" or int(refs[0].get("count", 1)) != 1:
        return None
    if obj.MapMode == "Deactivated" or obj.AttachmentOffset.Rotation.Angle > 1e-9 and not refs[0].get("flip_normal"):
        return None
    z = obj.AttachmentOffset.Base.z
    sign = -1.0 if (z < 0 or (abs(z) < 1e-12 and refs[0].get("flip"))) else 1.0
    frame = obj.Placement.multiply(obj.AttachmentOffset.inverse())     # the reference's own frame
    direction = frame.Rotation.multVec(App.Vector(0, 0, 1)) * sign
    origin = App.Vector(obj.Placement.Base)
    centre = origin
    body = _body_of(obj)
    try:
        shape = body.Shape if body is not None else None
        if shape is not None and not shape.isNull():
            c = App.Vector(shape.BoundBox.Center)
            centre = c - direction * (c - origin).dot(direction)      # over the model, as the plane is drawn
    except Exception as _fw_err:
        _fw_log("instant3d.py:plane-centre", _fw_err)
    return _PlaneOffset(obj, sign), centre, direction


def _hole_handle(feature, face, faces=None):
    """The bottom of a Hole Wizard hole (its flat end or drill point) drags the hole's Depth."""
    if (str(getattr(feature, "DepthType", "Dimension")) != "Dimension"
            or getattr(feature, "HoleEnd", "")):
        # Hole Wizard Up To and Offset depths are driven by their target.
        return None
    surf = face.Surface
    name = type(surf).__name__
    if name not in ("Plane", "Cone"):
        return None
    plane = _sketch_plane(feature)
    if plane is None:
        return None
    origin, normal = plane
    down = normal * (1 if getattr(feature, "Reversed", False) else -1)
    if name == "Plane":
        fp = _plane_of(face)
        if fp is None or abs(abs(fp[1].dot(normal)) - 1) > 1e-7:
            return None
        centre = fp[0]
    else:
        if abs(abs(App.Vector(surf.Axis).dot(normal)) - 1) > 1e-6:
            return None
        centre = _centre(face)
    depth = (centre - origin).dot(down)
    if depth < 1e-6 or not _new_face(feature, face):
        return None
    # A counterbore floor is above the end. Only deeper faces can
    # disqualify it, so equal-depth holes never need pairwise distances.
    reach = 10 * feature.Diameter.Value
    for other in (feature.Shape.Faces if faces is None else faces):
        if type(other.Surface).__name__ not in ("Plane", "Cone"):
            continue
        if (other.CenterOfMass - origin).dot(down) <= depth + 1e-6:
            continue
        if _new_face(feature, other) and other.distToShape(face)[0] < reach:
            return None
    return "Depth", down, 1.0


def _extrude_direction(feature, normal):
    """The side Length goes: the sketch normal for a Pad, against it for a Pocket, flipped
    when Reversed."""
    d = App.Vector(normal)
    if feature.TypeId == "PartDesign::Pocket":
        d = d * -1
    if getattr(feature, "Reversed", False):
        d = d * -1
    return d


def feature_for_face(obj, sub):
    """The Pad/Pocket in obj's history whose end face is obj's sub-element: (feature, face,
    handle) or None. obj is the picked feature (often a later one) or its Body."""
    if obj is None or not sub.startswith("Face"):
        return None
    body = obj if obj.TypeId == "PartDesign::Body" else _body_of(obj)
    shape_obj = obj
    if obj.TypeId == "PartDesign::Body":
        shape_obj = obj.Tip
        if shape_obj is None:
            return None
    try:
        face = shape_obj.Shape.getElement(sub)
    except Exception:
        return None
    feats = body.Group if body is not None else [shape_obj]
    if shape_obj in feats:
        feats = feats[:feats.index(shape_obj) + 1]
    owner = None
    for feat in reversed(feats):
        if feat.TypeId in DRESS_TYPES:
            if feat.TypeId in ("PartDesign::Chamfer", "PartDesign::Fillet"):
                # A bevel changes the area and centre of adjacent faces.
                # Use the same owner as Edit Feature before offering a
                # handle that would edit the wrong dimension.
                if owner is None:
                    from . import contextbar
                    owner = contextbar.owner_feature(shape_obj, sub)
                if owner is not feat:
                    continue
            try:
                handle = dress_handle(feat, face)
            except Exception:
                handle = None
            if handle is not None:
                return feat, face, handle
            continue
        if feat.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket"):
            continue
        handle = depth_handle(feat, face)
        if handle is not None:
            return feat, face, handle
        try:
            side = side_handle(feat, face)
        except Exception as _fw_err:
            _fw_log("instant3d.py:side", _fw_err)
            side = None
        if side is not None:
            datum, out, factor = side
            return datum, face, ("Value", out, factor)
    return None


_TREE_FACE = {}


def _page_open():
    """A task page (PropertyManager) is open. SolidWorks shows Instant3D's arrows with no command
    running; inside a command a click on a face is that command's pick (a lofted part's top face lies
    on the top profile's sketch, and the sketch's arrow at the face's centre took the Shell click)."""
    try:
        from . import measure
        return measure.current() is not None or bool(Gui.Control.activeDialog())
    except Exception:
        return False


def tree_face(obj):
    """A feature picked in the FeatureManager tree (no face): the face of its own that carries its
    handle, so its arrow shows as SolidWorks' Instant3D shows a selected feature's depth or radius
    (the far end face of an extrude first)."""
    if obj is None or obj.TypeId not in ("PartDesign::Pad", "PartDesign::Pocket") + tuple(DRESS_TYPES):
        return None
    try:
        shape = obj.Shape
        count = shape.countElement("Face") if hasattr(shape, "countElement") else len(shape.Faces)
        key = (obj.Document.Name, obj.Name, shape.hashCode(), count)
    except Exception:
        return None
    if key in _TREE_FACE:
        return _TREE_FACE[key]
    best = None
    # A Hole only owns Depth. Looking at older features for every
    # candidate cannot change which face first drives this Hole.
    hole = obj.TypeId == "PartDesign::Hole"
    if hole and str(getattr(obj, "DepthType", "Dimension")) != "Dimension":
        return None
    faces = shape.Faces if hole else None
    for i in range(1, count + 1):
        try:
            if hole:
                if _hole_handle(obj, faces[i-1], faces) is not None:
                    best = "Face%d" % i
                    break
                continue
            found = feature_for_face(obj, "Face%d" % i)
        except Exception:
            found = None
        if found is None or found[0] is not obj:
            continue
        prop = found[2][0]
        if prop in ("Length", "Radius", "Size") or best is None:
            best = "Face%d" % i
            if prop in ("Length", "Radius", "Size"):
                break
    if len(_TREE_FACE) > 64:
        _TREE_FACE.clear()
    _TREE_FACE[key] = best
    return best


PROFILE_FEATURES = ("PartDesign::Pad", "PartDesign::Pocket", "PartDesign::Revolution",
                    "PartDesign::Groove", "PartDesign::AdditivePipe", "PartDesign::SubtractivePipe",
                    "PartDesign::AdditiveLoft", "PartDesign::SubtractiveLoft", "PartDesign::AdditiveHelix",
                    "PartDesign::SubtractiveHelix", "PartDesign::Hole")


def _centre(shape):
    """The area centre of a face or of several (a sketch with two separate outlines gives a
    Compound of faces, which has no CenterOfMass)."""
    if hasattr(shape, "CenterOfMass"):
        return App.Vector(shape.CenterOfMass)
    faces = shape.Faces
    total = sum(f.Area for f in faces)
    if not faces or total <= 0:
        return App.Vector(shape.BoundBox.Center)
    centre = App.Vector()
    for f in faces:
        centre += App.Vector(f.CenterOfMass) * (f.Area / total)
    return centre


def _profile_face(sketch):
    """The sketch's closed profiles as one face (holes inside outlines), or None."""
    import Part
    shape = sketch.Shape
    wires = [w for w in shape.Wires if w.isClosed()]
    if not wires:
        return None
    try:
        face = Part.makeFace(wires, "Part::FaceMakerBullseye")
        return face if face.Faces else None
    except Exception:
        return None


def _sketch_users(sketch):
    """The features built on the sketch, straight or through its Selected Contours."""
    out = []
    for user in sketch.InList:
        if getattr(getattr(user, "Proxy", None), "Type", "") == "SWStyle::SelectedContours":
            out += [u for u in user.InList if u.TypeId in PROFILE_FEATURES]
            continue
        prof = getattr(user, "Profile", None)
        if user.TypeId in PROFILE_FEATURES and prof is not None and (prof[0] if isinstance(prof, tuple) else prof) is sketch:
            out.append(user)
    return out


def _contour_face(sketch, sub):
    """The closed contour the picked sketch edge is on, as a face in the sketch's place, or None."""
    import Part
    try:
        from . import contours
        wire = contours.contour_of(sketch, sub)
    except Exception:
        wire = None
    if wire is None:
        return None
    try:
        face = Part.Face(wire)
    except Exception:
        return None
    face.Placement = sketch.Placement.multiply(face.Placement)
    return face


def sketch_for(obj, sub, previous=None):
    """A sketch in a body, picked whole or by one of its edges, with a closed profile and no
    feature built on it: (sketch, body, profile face in body coordinates) or None.
    A sketch a feature already uses (a shared sketch): the contour of the picked edge, as SolidWorks
    gives Instant3D a contour of a used sketch; the new extrude is made from that contour only."""
    if obj is None or obj.TypeId != "Sketcher::SketchObject" or not (sub == "" or sub.startswith("Edge")):
        return None
    body = _body_of(obj)
    if body is None:
        return None
    if _sketch_users(obj):
        face = _contour_face(obj, sub) if sub else None
        if face is None:
            return None
        _CONTOUR[obj.Name] = "C:" + sub
        return (obj, body, face)
    _CONTOUR.pop(obj.Name, None)
    # The selection timer runs every 150 ms. Reuse only the current arrow's
    # whole profile, after checking again for new users and body changes.
    if (previous is not None and previous.get("source") is obj and previous["body"] is body
            and not previous["pick"] and previous["shape"].isEqual(obj.Shape)):
        return obj, body, previous["face"]
    face = _profile_face(obj)
    return (obj, body, face) if face is not None else None


_CONTOUR = {}           # sketch name -> the contour pick the Instant3D arrow of a used sketch makes


def _solid_sides(body, face, normal):
    """(solid on the + side, solid on the - side) of the profile: what the part had before."""
    tip = body.Tip
    solid = tip.Shape if tip is not None and hasattr(tip, "Shape") else None
    if solid is None or solid.isNull() or not solid.Solids:
        return False, False
    pts = []
    try:
        u0, u1, v0, v1 = face.Faces[0].ParameterRange
        surf = face.Faces[0].Surface
        for i in range(1, 6):
            for j in range(1, 6):
                p = surf.value(u0 + (u1 - u0) * i / 6.0, v0 + (v1 - v0) * j / 6.0)
                if face.isInside(p, 1e-6, True):
                    pts.append(p)
    except Exception as _fw_err:
        _fw_log("instant3d.py:436", _fw_err)
    if not pts:
        pts = [_centre(face)]
    eps = 0.05
    plus = sum(1 for p in pts if solid.isInside(p + normal * eps, 1e-6, False))
    minus = sum(1 for p in pts if solid.isInside(p - normal * eps, 1e-6, False))
    return plus * 2 > len(pts), minus * 2 > len(pts)


def _body_of(obj):
    for parent in obj.InList:
        if parent.TypeId == "PartDesign::Body":
            return parent
    return None


def _same_body(obj, feature):
    """obj is feature's body, or another feature of it."""
    body = _body_of(feature)
    return body is not None and (obj is body or _body_of(obj) is body)


def _ray_param(view, pos, base, direction):
    """Where the view ray under the pointer passes closest to the line base + t*direction: t."""
    q = view.getPoint(int(pos[0]), int(pos[1]))
    r = App.Vector(view.getViewDirection())
    if view.getCameraType() != "Orthographic":
        cam = _camera_position(view)
        if cam is not None:
            r = q - cam
    r.normalize()
    w = base - q
    a, b, c = direction.dot(direction), direction.dot(r), r.dot(r)
    d, e = direction.dot(w), r.dot(w)
    den = a * c - b * b
    if abs(den) < 1e-12:
        return None              # looking straight down the arrow
    return (b * e - c * d) / den


def _camera_position(view):
    try:
        from pivy import coin  # noqa: F401  (loads the SWIG wrapper for getCameraNode)
        return App.Vector(*view.getCameraNode().position.getValue().getValue())
    except Exception:
        return None


def _pointer_viewport(owner, *args):
    """Wait for a live viewport. Never reattach a cleared or replaced handle."""
    widget = _viewport()
    from .widgets import alive
    if isinstance(widget, QtWidgets.QWidget) and alive(widget):
        return widget
    if not getattr(owner, "_pointer_pending", False):
        owner._pointer_pending = True
        key = owner.key

        def retry():
            try:
                if owner.key is key and key is not None:
                    owner._hook(*args)
            finally:
                owner._pointer_pending = False

        QtCore.QTimer.singleShot(60, retry)
    return None


def _viewport():
    """The active 3D view's viewport widget (Gui::View3DInventorViewer's)."""
    mw = Gui.getMainWindow()
    mdi = mw.findChild(QtWidgets.QMdiArea) if mw is not None else None
    sub = mdi.activeSubWindow() if mdi is not None else None
    view = sub.widget() if sub is not None else None
    if view is None:
        return None
    for w in view.findChildren(QtWidgets.QWidget):
        if w.metaObject().className() == "Gui::View3DInventorViewer" and hasattr(w, "viewport"):
            return w.viewport()
    return None


DRAG_EVENTS = (QtCore.QEvent.KeyPress, QtCore.QEvent.KeyRelease, QtCore.QEvent.ShortcutOverride, QtCore.QEvent.MouseButtonPress, QtCore.QEvent.MouseButtonRelease, QtCore.QEvent.MouseButtonDblClick, QtCore.QEvent.MouseMove,)


class _Filter(QtCore.QObject):
    def __init__(self, owner):
        super().__init__()
        self.owner = owner

    def eventFilter(self, obj, event):
        if not isinstance(event, QtCore.QEvent):
            return False        # a stale PySide wrapper (QLayoutItem etc.) can arrive here
        try:
            eaten = bool(self.owner.on_event(event))
        except Exception as error:
            App.Console.PrintLog("Instant3D: %s\n" % error)
            return False
        if event.type() in _QUIET_ON and handle_busy():
            _quiet_tip()
        return eaten


# While the pointer is on a handle or drags one, no hover tip (feature name) shows, as in SW.
_QUIET_ON = (QtCore.QEvent.MouseMove, QtCore.QEvent.MouseButtonPress)


def handle_busy():
    """An arrow or handle is hovered or being dragged."""
    for owner in list(_ALL):
        try:
            if getattr(owner, "drag", None) is not None or getattr(owner, "hover", False):
                return True
        except Exception:
            continue
    return False


def _quiet_tip():
    try:
        from . import edgetip
        if edgetip._tip is not None:
            edgetip._tip.hide()
    except Exception as error:
        App.Console.PrintLog("Instant3D tip: %s\n" % error)


def _seg_dist(p, a, b):
    ax, ay = b[0] - a[0], b[1] - a[1]
    px, py = p[0] - a[0], p[1] - a[1]
    ll = ax * ax + ay * ay
    t = 0.0 if ll == 0 else max(0.0, min(1.0, (px * ax + py * ay) / ll))
    dx, dy = px - t * ax, py - t * ay
    return math.hypot(dx, dy)


_ALL = weakref.WeakSet()       # every arrow owner (face arrow, Extrude page arrows, sketch dims)


def on_any_handle(event):
    """The press is on an arrow or handle one of the owners has drawn (not a document object)."""
    for owner in list(_ALL):
        try:
            if owner.widget is not None and owner.over_arrow(owner.coin_pos(event)):
                return True
        except Exception:
            continue
    return False


def _detach_overlay(view, sep):
    # A 150 ms selection poll may run after the document closed. The
    # viewer can already be deleted, or alive with no scene graph.
    if not teardown.alive(view):
        return
    graph = view.getSceneGraph()
    if graph is not None and graph.findChild(sep) >= 0:
        graph.removeChild(sep)


class _Instant3D:
    """The arrow on the picked face, and the drag."""

    def __init__(self):
        self.timer = None
        self.sep = None            # Coin root of the arrow
        self.parts = None          # (transform, material, text, shaft scale)
        self.view = None
        self.widget = None         # viewport watched for the mouse
        self.swallow = False       # Escape ended the drag with the button still down
        self.refused = False       # the press was on the arrow of a size an equation sets
        self.filter = None
        self.target = None         # (feature, prop, world base, world dir, factor, body placement)
        self.key = None
        self._handle_hit = None
        self._pick_point = None
        self.drag = None           # {"t0", "v0", "doc", "pending"}
        self.hover = False
        self.length = 0.0          # arrow length in mm at the current zoom
        self.recompute_timer = None
        self.sketch = None         # {"body", "face", "normal"} when the arrow is on a sketch
        self.rotary = None         # {"centre", "axis", "arm", "sign"} on a revolve's end face
        _ALL.add(self)

    # ---------------------------------------------------------------- watching the selection
    def start(self):
        if self.timer is None:
            self.timer = QtCore.QTimer()
            self.timer.setInterval(150)
            self.timer.timeout.connect(self.poll)
        self.timer.start()

    def stop(self):
        if self.timer is not None:
            self.timer.stop()
        self.cancel()
        self.clear()

    def _face_handle(self, obj, sub):
        # One positive result, only when the picked feature itself
        # drives this face. Keep the actual shapes to compare topology
        # and placement. The body transform and screen scale are
        # applied separately on every poll, including while orbiting.
        kind = obj.TypeId
        if sub.startswith("Face") and kind in ("PartDesign::Hole", "PartDesign::Chamfer", "PartDesign::Fillet"):
            try:
                base = obj.BaseFeature
                shape, prior = obj.Shape, base.Shape
                if kind == "PartDesign::Hole":
                    origin, axis = _sketch_plane(obj)
                    args = (obj.DepthType, getattr(obj, "HoleEnd", ""), obj.Reversed,
                            obj.Diameter.Value, obj.Depth.Value, tuple(origin), tuple(axis))
                elif kind == "PartDesign::Chamfer":
                    args = (obj.ChamferType, obj.Size.Value)
                else:
                    args = (obj.Radius.Value,)
                hit = self._handle_hit
                if hit:
                    feature, name, source, settings, solid, before, found = hit
                    if (feature is obj and name == sub and source is base and settings == args
                            and solid.isEqual(shape) and before.isEqual(prior)
                            and found[1].isEqual(shape.getElement(sub))):
                        return found, hit
            except Exception:
                # Some earlier files have no BaseFeature or profile.
                pass
            else:
                result = feature_for_face(obj, sub)
                if result and result[0] is obj:
                    return result, (obj, sub, base, args, shape, prior, result)
                return result, None
        return feature_for_face(obj, sub), None

    def _depth_anchor(self, face, placement, axis):
        """Keep a viewport pick on the cap as its depth changes."""
        centre = _pick_centre(face)
        point = self._pick_point
        if point is not None and point.Length > 1e-9:
            try:
                local = placement.inverse().multVec(point)
                local += axis * axis.dot(centre - local)
                # A later cut can leave the old point in empty space.
                if _pick_inside(face, local):
                    return placement.multVec(local)
            except Exception as err:
                _fw_log("instant3d.depth_anchor", err)
        return placement.multVec(centre)

    def _picked(self):
        self._pick_point = None
        sel = Gui.Selection.getSelectionEx("", 0)
        if len(sel) != 1:
            return None
        if len(sel[0].SubElementNames) > 1:
            # A tree row highlights the generated faces. Only this
            # exact pick has the same depth handle as a whole Hole.
            from . import fmtree
            hole = fmtree.highlighted_hole()
            return (hole, "") if hole is not None else None
        s = sel[0]
        obj, sub = s.Object, (s.SubElementNames[0] if s.SubElementNames else "")
        # a full path from the document (Body.Pad.Face6) resolves to the deepest object
        if "." in sub:
            parts = sub.split(".")
            doc = obj.Document
            for name in parts[:-1]:
                child = doc.getObject(name)
                if child is not None:
                    obj = child
            sub = parts[-1]
        if not sub and getattr(obj, "TypeId", "") == "Sketcher::SketchObject":
            from . import featureflow
            if featureflow.handing_off(obj):
                return None  # The feature owns this pick. No transient arrow or ruler.
        if sub.startswith("Face"):
            points = getattr(s, "PickedPoints", ())
            if points:
                self._pick_point = App.Vector(points[0])
        return obj, sub

    def poll(self):
        if self.drag is not None:
            return
        if not enabled() or Gui.ActiveDocument is None:
            self.clear()
            return
        from .sketchextras import sketch_in_edit
        try:
            in_edit = Gui.ActiveDocument.getInEdit() is not None
        except Exception:
            in_edit = sketch_in_edit() is not None
        if not in_edit and _page_open():
            in_edit = True      # a PropertyManager is open (Shell, Fillet...): its picks, not Instant3D's arrow
        picked = None if in_edit else self._picked()
        if picked is not None and not picked[1]:
            face = tree_face(picked[0])
            if face is not None:
                picked = (picked[0], face)
        view = Gui.ActiveDocument.ActiveView
        if picked is None or not hasattr(view, "getPoint"):
            self.clear()
            return
        self.pick_triad = None
        plane = plane_handle(picked[0]) if not picked[1] or picked[1].startswith("Face") else None
        found, hit = self._face_handle(*picked) if plane is None else (None, None)
        sketch = sketch_for(*picked, previous=self.sketch) if found is None and plane is None else None
        if found is None and sketch is None and plane is None:
            self.clear()
            return
        if plane is not None:
            # SolidWorks: a picked offset plane gets an arrow; dragging it changes the distance
            feat, base_local, out = plane
            prop, factor = "Offset", 1.0
            body = _body_of(feat.plane)
            gpl = body.getGlobalPlacement() if body is not None else App.Placement()
            base = gpl.multVec(base_local)
            value = feat.Offset.Value
        elif sketch is not None:
            feat, body, face = sketch
            prop, factor = None, 1.0
            out = feat.Placement.Rotation.multVec(App.Vector(0, 0, 1))
            gpl = body.getGlobalPlacement()
            base = gpl.multVec(_centre(face))
            value = 0.0
        else:
            feat, face, (prop, out, factor) = found
            body = _body_of(feat)
            gpl = body.getGlobalPlacement() if body is not None else App.Placement()
            if prop in ("Length", "Length2") and feat.TypeId in ("PartDesign::Pad", "PartDesign::Pocket"):
                base = self._depth_anchor(face, gpl, out)
                if self._pick_point is not None and _beside_pick():
                    moved = _beside(face, gpl, out, base, self._arrow_mm(view, base))
                    if moved is not None:
                        self.pick_triad = (base, moved[1], moved[2])
                        base = moved[0]
            else:
                base = gpl.multVec(_pick_centre(face))
            value = getattr(feat, prop).Value
        direction = gpl.Rotation.multVec(out)
        length = self._arrow_mm(view, base)
        key = (feat.Name, prop, tuple(round(x, 6) for x in base), tuple(round(x, 6) for x in direction),
               round(length, 4), value, id(view))
        if key == self.key and (hit is None or (self.target and self.target[0] is feat)):
            self._handle_hit = hit
            if sketch is None or (self.sketch is not None and (self.sketch["face"] is face or
                    (self.sketch["pick"] and self.sketch["pick"] == _CONTOUR.get(feat.Name)
                     and self.sketch["source"] is feat and self.sketch["shape"].isEqual(feat.Shape)))):
                return
            # A hole or outline can change without moving the arrow's centre.
        self.clear()
        self._handle_hit = hit
        self.target = (feat, prop, base, direction, factor)
        self.sketch = None if sketch is None else {"body": body, "face": face, "normal": out,
                                                   "source": feat, "shape": feat.Shape,
                                                   "pick": _CONTOUR.get(feat.Name)}
        self.rotary = _rotary(feat, prop, gpl, base, direction) if sketch is None else None
        self.length = length
        self.key = key
        self._draw(view)

    def _arrow_mm(self, view, base):
        """mm that make ARROW_PX on screen at the face."""
        try:
            s = viewpixel.on_screen(view, base)
            a = view.getPoint(int(s[0]), int(s[1]))
            b = view.getPoint(int(s[0]) + 100, int(s[1]))
            return max((b - a).Length / 100.0 * ARROW_PX, 1e-6)
        except Exception:
            return 10.0

    # ---------------------------------------------------------------- the arrow
    def _draw(self, view):
        from pivy import coin
        feat, prop, base, direction, factor = self.target
        root = coin.SoAnnotation()           # drawn over the model, like SolidWorks' handles
        pick = coin.SoPickStyle()
        pick.style.setValue(coin.SoPickStyle.UNPICKABLE)
        light = coin.SoLightModel()
        light.model.setValue(coin.SoLightModel.BASE_COLOR)
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*_color())
        xf = coin.SoTransform()
        root.addChild(pick)
        root.addChild(light)
        root.addChild(mat)
        root.addChild(xf)
        L = self.length
        tip = self._arrow_geometry(root, mat, light)
        # the depth, next to the arrow head while dragging
        label = coin.SoSeparator()
        lt = coin.SoTranslation()
        lt.translation.setValue(L * 0.12, tip + L * 0.05, 0)
        font = coin.SoFont()
        font.size.setValue(14)
        tmat = coin.SoMaterial()
        tmat.diffuseColor.setValue(0.05, 0.05, 0.05)
        text = coin.SoText2()
        label.addChild(lt)
        label.addChild(font)
        label.addChild(tmat)
        label.addChild(text)
        root.addChild(label)
        self._place(xf, base, direction)
        triad = getattr(self, "pick_triad", None)
        self.triad_xf = None
        if triad is not None:
            try:
                # its own translation, so the X/Y triad rides along with the arrow while the depth is dragged
                tsep = coin.SoSeparator()
                self.triad_xf = coin.SoTranslation()
                tsep.addChild(self.triad_xf)
                tsep.addChild(_pick_triad_node(triad, self.length))
                root.insertChild(tsep, 2)
            except Exception as err:
                _fw_log("instant3d.pick_triad", err)
        view.getSceneGraph().addChild(root)
        self.sep, self.view = root, view
        self.parts = (xf, mat, text)
        self._hook(view)
        if self.widget is not None and prop in ("Length", "Length2"):
            from PySide import QtGui
            cursor = self.widget.mapFromGlobal(QtGui.QCursor.pos())
            scale = self.widget.devicePixelRatioF()
            self._set_hover(self.over_arrow((cursor.x() * scale, (self.widget.height() - cursor.y()) * scale)))

    def _arrow_geometry(self, root, mat, light):
        from pivy import coin
        L = self.length
        shaft = coin.SoSeparator()
        st = coin.SoTranslation()
        st.translation.setValue(0, L * 0.36, 0)
        cyl = coin.SoCylinder()
        cyl.radius.setValue(L * 0.035)
        cyl.height.setValue(L * 0.72)
        shaft.addChild(st)
        shaft.addChild(cyl)
        head = coin.SoSeparator()
        ht = coin.SoTranslation()
        ht.translation.setValue(0, L * 0.86, 0)
        cone = coin.SoCone()
        cone.bottomRadius.setValue(L * 0.1)
        cone.height.setValue(L * 0.28)
        head.addChild(ht)
        head.addChild(cone)
        root.addChild(shaft)
        root.addChild(head)
        return L

    def _place(self, xf, base, direction):
        from pivy import coin
        xf.translation.setValue(base.x, base.y, base.z)
        rot = App.Rotation(App.Vector(0, 1, 0), direction)
        q = rot.Q
        xf.rotation.setValue(coin.SbRotation(q[0], q[1], q[2], q[3]))

    def clear(self):
        if self.sep is not None and self.view is not None:
            try:
                _detach_overlay(self.view, self.sep)
            except Exception as _fw_err:
                _fw_log("instant3d.py:711", _fw_err)
        self._unhook()
        self.view = None
        self.sep, self.parts, self.target, self.key = None, None, None, None
        self._handle_hit = None
        self.sketch = None
        self.hover = False

    def tip_on_screen(self):
        """(base, tip) of the arrow in screen pixels, from the view's own projection."""
        feat, prop, base, direction, factor = self.target
        offset = self.drag["shift"] if self.drag else 0.0
        b = base + direction * offset
        t = b + direction * self.length
        return viewpixel.on_screen(self.view, b), viewpixel.on_screen(self.view, t)

    def over_arrow(self, pos):
        if self.target is None or self.view is None:
            return False
        try:
            a, b = self.tip_on_screen()
        except Exception:
            return False
        return _seg_dist(pos, a, b) <= HIT_PX

    def _set_hover(self, on):
        if self.parts is None or on == self.hover:
            return
        self.hover = on
        self.parts[1].diffuseColor.setValue(*(_hover() if on else _color()))

    # ---------------------------------------------------------------- the pointer
    # A Qt filter on the view's viewport sees the mouse before FreeCAD: a press on the arrow
    # never reaches the selection or the navigation style, so the picked face stays picked.
    def _hook(self, view):
        widget = _pointer_viewport(self, view)
        if widget is None or widget is self.widget:
            return
        self._unhook()
        if self.filter is None:
            self.filter = _Filter(self)
        widget.installEventFilter(self.filter)
        widget.setMouseTracking(True)
        # keys (Escape) go to the viewer itself, not its viewport
        if widget.parentWidget() is not None:
            widget.parentWidget().installEventFilter(self.filter)
        self.widget = widget

    def _unhook(self):
        if self.widget is not None and teardown.alive(self.widget):
            try:
                self.widget.removeEventFilter(self.filter)
                if self.widget.parentWidget() is not None:
                    self.widget.parentWidget().removeEventFilter(self.filter)
            except Exception as _fw_err:
                _fw_log("instant3d.py:764", _fw_err)
        self.widget = None

    def coin_pos(self, event):
        """The pointer -> the viewport pixels Coin and getPointOnScreen use. Taken from the
        screen position, as during a drag the event may be for another widget."""
        g = event.globalPosition().toPoint() if hasattr(event, "globalPosition") else event.globalPos()
        qpos = self.widget.mapFromGlobal(g)
        ratio = self.widget.devicePixelRatioF()
        return qpos.x() * ratio, (self.widget.height() - qpos.y()) * ratio

    def on_event(self, event):
        t = event.type()
        QE = QtCore.QEvent
        if t == QE.ShortcutOverride and self.drag is not None:
            event.accept()           # no shortcut (Escape leaves sketches...) while dragging
            return True
        if t == QE.KeyPress:
            if self.drag is None:
                return False
            if event.key() == QtCore.Qt.Key_Escape:
                self.cancel()
            elif event.key() == QtCore.Qt.Key_M and self.sketch is not None and not event.isAutoRepeat():
                self.toggle_mid()
            return True
        if not hasattr(event, "button"):
            return False
        if t == QE.MouseButtonPress and event.button() == QtCore.Qt.LeftButton:
            if self.swallow:
                self.swallow = self.refused = False
                self._show_value_clear()
            pos = self.coin_pos(event)
            if self.drag is None and self.over_arrow(pos):
                return self.press(pos)
        elif t == QE.MouseMove:
            pos = self.coin_pos(event)
            if self.drag is not None:
                self.move(pos)
                return True
            if self.refused:
                if event.buttons() & QtCore.Qt.LeftButton:
                    from . import equations
                    _say(equations.HELD)
                    return True
                self.refused = self.swallow = False
            self._set_hover(self.over_arrow(pos))
        elif t == QE.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton and self.drag is not None:
            self.release()
            return True
        elif t == QE.MouseButtonRelease and event.button() == QtCore.Qt.LeftButton and self.swallow:
            # the button coming up after Escape: FreeCAD never saw the press, so not this either
            if self.refused:
                from . import equations
                _say(equations.HELD)
            self.swallow = self.refused = False
            self._show_value_clear()
            return True
        elif t == QE.MouseButtonDblClick and self.drag is not None:
            return True
        return False

    # ---------------------------------------------------------------- the drag
    def press(self, pos):
        feat, prop, base, direction, factor = self.target
        t0 = _ray_param(self.view, pos, base, direction)
        if t0 is None:
            return False
        doc = feat.Document
        boss = (self.sketch is None and prop == "Length" and getattr(feat, "TypeId", None) == "PartDesign::Pad"
                and feat.BaseFeature is not None and _sides(feat) == "one")
        if boss and (doc.HasPendingTransaction or self._drag_id(doc) or App.getActiveTransaction() is not None):
            App.Console.PrintWarning("Finish the current edit before dragging this boss.\n")
            return False
        doc.openTransaction("Instant3D" if self.sketch is None else "Instant3D Extrude")
        try:
            v0 = getattr(feat, prop).Value if self.sketch is None else 0.0
            self.drag = {"t0": t0, "v0": v0, "doc": doc, "shift": 0.0, "value": None,
                         "snapped": False, "made": None, "mid": False}
            if self.sketch is None:
                self.drag["body_shape"] = self._body_shape(feat)
            if boss:
                self.drag["boss"] = self._drag_id(doc)
                if not self.drag["boss"] or doc.HasPendingTransaction:
                    return self._lost_boss_drag()
            if self.sketch is None:
                from . import equations
                self.drag["linked"] = bool(equations.linked_name(feat, prop))
                self.drag["back"] = equations.let_go(feat, prop)
                if self.drag["back"] is None:
                    doc.abortTransaction()
                    self.drag = None
                    self.swallow = self.refused = True      # the rest of this press is ours too
                    _say(equations.HELD)
                    return True
            if prop == "Depth" and feat.TypeId == "PartDesign::Hole":
                # FreeCAD clips ThreadDepth immediately on a short preview.
                # Keep the initial usable length even if the mouse doubles back.
                minimum = MIN_DEPTH
                if feat.Threaded and str(feat.ThreadDepthType) == "Dimension":
                    minimum = max(minimum, feat.ThreadDepth.Value)
                if feat.DrillForDepth and str(feat.DrillPoint) == "Angled":
                    from .holetipdepth import tip_length
                    minimum += tip_length(feat)
                self.drag["hole_min"] = minimum
            if self.sketch is not None:
                sk = self.sketch
                self.drag["sides"] = _solid_sides(sk["body"], sk["face"], sk["normal"])
                self.drag["shown"] = feat.Visibility
            self._ruler_start()
            # ahead of every other filter while dragging, so Escape comes here first
            events.register("instant3d-%d" % id(self), DRAG_EVENTS, self.filter.eventFilter)
        except BaseException:
            try:
                doc.abortTransaction()
            except Exception:
                pass
            raise
        self._set_hover(True)
        self._show_value(self.drag["v0"])
        return True

    def value_at(self, pos):
        if getattr(self, "rotary", None) is not None:
            return self._angle_at(pos)
        feat, prop, base, direction, factor = self.target
        r = self.drag.get("ruler")
        if r is not None and self._on_ruler(pos):
            t = _ray_param(self.view, pos, r["zero"], direction)
            if t is not None:
                self.drag["snapped"] = True
                value = round(t * factor / r["tick"]) * r["tick"]
                return value if self.drag.get("boss") else max(r["tick"], value)
        g = self._geometry_snap(pos)
        if g is not None:
            self.drag["snapped"] = "geometry"
            if self.sketch is None and not self.drag.get("boss"):
                g = max(MIN_DEPTH, g)
                if prop == "Angle":
                    g = min(g, 360.0)
            return round(g, 6)
        self.drag["snapped"] = False
        t = _ray_param(self.view, pos, base, direction)
        if t is None:
            return None
        v = self.drag["v0"] + (t - self.drag["t0"]) * factor
        if self.sketch is not None or self.drag.get("boss"):
            return round(v / STEP) * STEP     # either way off the sketch
        v = max(MIN_DEPTH, round(v / STEP) * STEP)
        if prop == "Angle":
            v = min(round(v, 1), 360.0)       # a revolve turns at most once round
        return v

    def _geometry_snap(self, pos):
        """SolidWorks' Instant3D snap to the model: with the pointer on a vertex or edge (or a face
        parallel to the moving face) of another part of the model, the depth goes to it."""
        if self.view is None or not hasattr(self.view, "getObjectInfo"):
            return None
        feat, prop, base, direction, factor = self.target
        if prop == "Angle":
            return None                      # a turn has no straight depth to reach
        try:
            info = self.view.getObjectInfo((int(pos[0]), int(pos[1])))
        except Exception:
            info = None
        if not info or not info.get("Component"):
            return None
        comp = info["Component"]
        point = App.Vector(info["x"], info["y"], info["z"])
        # a PropertyManager handle (Shell thickness, pmhandles) moves a field, not a feature
        doc = feat.Document if feat is not None else App.ActiveDocument
        if doc is None:
            return None
        obj = doc.getObject(info.get("Object", ""))
        # A blind drill handle is inside the stock. The entry face in
        # front of it would snap the depth straight back to zero.
        if "hole_min" in self.drag and (obj is feat or obj is _body_of(feat)):
            return None
        if comp.startswith("Vertex") and obj is not None:
            try:
                parent = obj.getGlobalPlacement().multiply(obj.Placement.inverse())
                point = parent.multVec(obj.Shape.getElement(comp).Point)
            except Exception as _fw_err:
                _fw_log("instant3d.py:894", _fw_err)
        elif comp.startswith("Face"):
            try:
                face = obj.Shape.getElement(comp)
                fp = _plane_of(face)
            except Exception:
                fp = None
            if fp is None or abs(abs(fp[1].dot(direction)) - 1) > 1e-6:
                return None
            point = obj.getGlobalPlacement().multiply(obj.Placement.inverse()).multVec(fp[0])
        elif not comp.startswith("Edge"):
            return None
        v = self.drag["v0"] + (point - base).dot(direction) * factor
        # The boss's own support plane would trap the handle at zero on the way into the solid.
        if (self.drag.get("boss") and abs(v) < MIN_DEPTH and obj is not None
                and obj in (feat, feat.BaseFeature, _body_of(feat), self.drag.get("made"))):
            return None
        # A cut or a boss of a feature has no depth of zero: over the face it starts at, the depth follows the
        # pointer (it jumped to 0.01).
        if self.sketch is None and not self.drag.get("boss") and v < MIN_DEPTH:
            return None
        now = self.drag.get("value")
        if now is None:
            now = self.drag["v0"]
        if abs(v - now) < 1e-6:
            if (self.drag.get("snapped") == "geometry" and self.drag.get("snap_to") == (info.get("Object"), comp)
                    and obj is not None and feat is not None and obj is not feat and obj is not _body_of(feat)):
                return v                     # still on the face it snapped to (a repeat move there)
            return None                      # the moving face itself
        # A face of the part belongs to its newest feature here, not to the one being dragged.
        if obj is not None and feat is not None and (obj is feat or _same_body(obj, feat)) \
                and not self._own_level(v, comp):
            return None
        self.drag["snap_to"] = (info.get("Object"), comp)
        return v

    def _own_level(self, v, comp):
        """A snap to the dragged feature's own part, at value v: only to a flat face, corner or edge that was
        at that height when the drag began and is still there. The face being dragged is not (the depth
        jumped back to it, and stayed: the view shows it where the last rebuild left it), nor is what moves
        with it (each rebuild would send the depth further on)."""
        d = self.drag
        try:
            built = getattr(self.target[0], self.target[1]).Value
        except Exception:
            return False                        # a new boss, or a page's field: no part of its own yet
        if abs(built - d["v0"]) < 1e-9 or abs(v - d["v0"]) < 1e-6:
            return False                        # nothing moved yet: which faces go along can't be told
        if d.get("levels") is None:
            d["levels"] = self._levels(d.get("body_shape"))
        near = 1e-3 if comp.startswith("Edge") else 1e-5      # an edge gives the picked point, in single precision
        return any(abs(v - level) < near for level in d["levels"])

    def _levels(self, start):
        """The values at which the dragged face would meet a flat face or a corner of the part."""
        if start is None:
            return ()
        shape, frame = start
        _feat, _prop, base, direction, factor = self.target
        local, back = App.Vector(direction), frame.inverse()
        local = back.Rotation.multVec(local)
        base = back.multVec(base)
        points = [q.Point for q in shape.Vertexes]
        for face in shape.Faces:
            plane = _plane_of(face)
            if plane is not None and abs(abs(plane[1].dot(local)) - 1) < 1e-6:
                points.append(plane[0])
        return {round(self.drag["v0"] + (q - base).dot(local) * factor, 7) for q in points}

    @staticmethod
    def _body_shape(feat):
        """(shape, its place) of the part the dragged feature belongs to, as it is when the drag begins."""
        body = _body_of(feat)
        tip = getattr(body, "Tip", None)
        if tip is None or tip.Shape.isNull():
            return None
        return tip.Shape, tip.getGlobalPlacement().multiply(tip.Placement.inverse())

    # ---------------------------------------------------------------- a revolve's turn
    def _turn_point(self, v, radius=None):
        """World point at angle v (degrees from the sketch plane) round the revolve's axis, at the
        end face's distance from the axis (or radius)."""
        ro = self.rotary
        arm = ro["zero"] * (ro["arm"].Length if radius is None else radius)
        return ro["centre"] + App.Rotation(ro["axis"], ro["sign"] * v).multVec(arm)

    def _pointer_angle(self, pos):
        """The pointer's angle round the axis (degrees from the sketch plane, continuous through
        360 from the last one), on the plane through the end face square to the axis."""
        ro = self.rotary
        try:
            ray_from = App.Vector(self.view.getPoint(int(pos[0]), int(pos[1])))
            look = App.Vector(self.view.getViewDirection())
        except Exception:
            return None
        denom = look.dot(ro["axis"])
        if abs(denom) < 0.05:
            return None                      # looking along the plane: no turn to read
        t = (ro["centre"] - ray_from).dot(ro["axis"]) / denom
        hit = ray_from + look * t
        r = hit - ro["centre"]
        r = r - ro["axis"] * r.dot(ro["axis"])
        if r.Length < 1e-9:
            return None
        x = r.dot(ro["zero"])
        y = r.dot(ro["axis"].cross(ro["zero"]) * ro["sign"])
        a = math.degrees(math.atan2(y, x)) % 360.0
        last = self.drag.get("value")
        last = self.drag["v0"] if last is None else last
        # the turn closest to the last value (no jump at 0 / 360)
        a += 360.0 * round((last - a) / 360.0)
        return a

    def _angle_at(self, pos):
        a = self._pointer_angle(pos)
        if a is None:
            return None
        r = self.drag.get("ruler")
        if r is not None and self._on_ruler(pos):
            self.drag["snapped"] = True
            a = round(a / r["tick"]) * r["tick"]
        else:
            self.drag["snapped"] = False
            a = round(a, 1)
        return min(max(a, 0.1), 360.0)        # a revolve turns at most once round

    def _rotary_ruler_start(self):
        mm_px = self.length / ARROW_PX
        radius = self.rotary["arm"].Length + RULER_GAP_PX * mm_px
        # degrees between marks: at least TICK_MIN_PX apart on screen at the ruler's radius
        tick = nice_step(math.degrees(TICK_MIN_PX * mm_px / max(radius, 1e-6)))
        tick = min(max(tick, 1.0), 10.0)
        major = 10.0 if tick < 5 else 30.0
        self.drag["ruler"] = {"zero": None, "side": None, "tick": tick, "major": major, "mm_px": mm_px,
                              "end": 360.0, "node": None, "radius": radius}
        self._rotary_ruler_draw()

    def _rotary_ruler_draw(self):
        """SolidWorks' protractor: an arc round the axis from the sketch plane, a mark every tick,
        the major marks labelled in degrees."""
        from pivy import coin
        r = self.drag.get("ruler")
        if r is None or self.sep is None or r["node"] is not None:
            return
        node = coin.SoSeparator()
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*RULER_COLOR)
        node.addChild(mat)
        rad = r["radius"]
        arc = [self._turn_point(k, rad) for k in range(0, 361, 2)]
        pts, counts = list(arc), [len(arc)]
        labels = []
        n = int(round(360.0 / r["tick"]))
        for k in range(n):
            v = k * r["tick"]
            major = abs(v / r["major"] - round(v / r["major"])) < 1e-6
            p = self._turn_point(v, rad)
            q = self._turn_point(v, rad + r["mm_px"] * (10 if major else 5))
            pts += [p, q]
            counts.append(2)
            if major:
                labels.append((v, self._turn_point(v, rad + r["mm_px"] * 22)))
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(pts), [(q.x, q.y, q.z) for q in pts])
        lines = coin.SoLineSet()
        lines.numVertices.setValues(0, len(counts), counts)
        style = coin.SoDrawStyle()
        style.lineWidth.setValue(1.5)
        node.addChild(style)
        node.addChild(coords)
        node.addChild(lines)
        font = coin.SoFont()
        font.size.setValue(11)
        node.addChild(font)
        for v, q in labels:
            lab = coin.SoSeparator()
            tr = coin.SoTranslation()
            tr.translation.setValue(q.x, q.y, q.z)
            txt = coin.SoText2()
            txt.justification.setValue(coin.SoText2.CENTER)
            txt.string.setValue("%g°" % round(v, 6))
            lab.addChild(tr)
            lab.addChild(txt)
            node.addChild(lab)
        self.sep.insertChild(node, 3)
        r["node"] = node

    def _on_rotary_ruler(self, pos):
        r = self.drag.get("ruler")
        try:
            pts = [viewpixel.on_screen(self.view, self._turn_point(k, r["radius"])) for k in range(0, 361, 5)]
        except Exception:
            return False
        return any(_seg_dist(pos, a, b) <= RULER_SNAP_PX for a, b in zip(pts, pts[1:]))

    # ---------------------------------------------------------------- the ruler
    def _ruler_start(self):
        """Ruler from zero depth along the arrow, set off to the side the screen shows best."""
        if getattr(self, "rotary", None) is not None:
            self._rotary_ruler_start()
            return
        feat, prop, base, direction, factor = self.target
        try:
            look = App.Vector(self.view.getViewDirection())
        except Exception:
            return
        side = direction.cross(look)
        if side.Length < 0.2:
            return                       # looking (nearly) along the arrow: no room for a ruler
        side.normalize()
        # on the screen's left of the arrow, so its numbers stay clear of the depth by the arrow head
        try:
            if viewpixel.on_screen(self.view, base + side)[0] > viewpixel.on_screen(self.view, base)[0]:
                side = side * -1
        except Exception as _fw_err:
            _fw_log("instant3d.py:1052", _fw_err)
        mm_px = self.length / ARROW_PX
        v0 = self.drag["v0"]
        zero = base - direction * (v0 / factor) + side * (RULER_GAP_PX * mm_px)
        unit = unit_mm(feat.Document if feat is not None else None)
        tick = nice_step(TICK_MIN_PX * mm_px * factor / unit)
        # labelled marks at the next power of ten (1 -> 10, 2 -> 10, 5 -> 10)
        major = 10 ** (math.floor(math.log10(tick) + 1e-9) + 1)
        self.drag["ruler"] = {"zero": zero, "side": side, "tick": tick * unit, "major": float(major) * unit,
                              "mm_px": mm_px, "end": 0.0, "node": None, "unit": unit}
        self._ruler_draw(max(v0, 0.0))

    def ruler_point(self, v):
        """World point on the ruler at depth value v."""
        r = self.drag["ruler"]
        return r["zero"] + self.target[3] * (v / self.target[4])

    def _on_ruler(self, pos):
        r = self.drag.get("ruler")
        if r is None:
            return False
        if getattr(self, "rotary", None) is not None:
            return self._on_rotary_ruler(pos)
        try:
            a = viewpixel.on_screen(self.view, self.ruler_point(0.0))
            b = viewpixel.on_screen(self.view, self.ruler_point(r["end"]))
        except Exception:
            return False
        return _seg_dist(pos, a, b) <= RULER_SNAP_PX

    def _ruler_draw(self, value):
        """(Re)build the ruler so it reaches well past value."""
        from pivy import coin
        r = self.drag.get("ruler")
        if r is None or self.sep is None:
            return
        if getattr(self, "rotary", None) is not None:
            self._rotary_ruler_draw()
            return
        reach = value + 3 * ARROW_PX * r["mm_px"] * self.target[4]
        if r["node"] is not None and r["end"] >= reach - 1e-9:
            return
        end = math.ceil(reach / r["major"]) * r["major"]
        if r["node"] is not None:
            self.sep.removeChild(r["node"])
        node = coin.SoSeparator()
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(*RULER_COLOR)
        node.addChild(mat)
        pts, counts = [self.ruler_point(0.0), self.ruler_point(end)], [2]
        n = int(round(end / r["tick"]))
        labels = []
        for k in range(n + 1):
            v = k * r["tick"]
            major = abs(v / r["major"] - round(v / r["major"])) < 1e-6
            p = self.ruler_point(v)
            pts += [p, p + r["side"] * (r["mm_px"] * (10 if major else 5))]
            counts.append(2)
            if major:
                labels.append((v, p + r["side"] * (r["mm_px"] * 13)))
        coords = coin.SoCoordinate3()
        coords.point.setValues(0, len(pts), [(q.x, q.y, q.z) for q in pts])
        lines = coin.SoLineSet()
        lines.numVertices.setValues(0, len(counts), counts)
        style = coin.SoDrawStyle()
        style.lineWidth.setValue(1.5)
        node.addChild(style)
        node.addChild(coords)
        node.addChild(lines)
        font = coin.SoFont()
        font.size.setValue(11)
        node.addChild(font)
        for v, q in labels:
            lab = coin.SoSeparator()
            tr = coin.SoTranslation()
            tr.translation.setValue(q.x, q.y, q.z)
            txt = coin.SoText2()
            txt.justification.setValue(coin.SoText2.RIGHT)   # ends at the mark, away from the ruler
            txt.string.setValue("%g" % round(v / r.get("unit", 1.0), 6))
            lab.addChild(tr)
            lab.addChild(txt)
            node.addChild(lab)
        # before the arrow's transform, so the ruler is in world coordinates
        self.sep.insertChild(node, 3)
        r["node"], r["end"] = node, end

    def _ruler_clear(self):
        r = self.drag.get("ruler") if self.drag else None
        if r is not None and r["node"] is not None and self.sep is not None:
            try:
                self.sep.removeChild(r["node"])
            except Exception as _fw_err:
                _fw_log("instant3d.py:1143", _fw_err)

    def move(self, pos):
        if self.drag is None:
            return
        v = self.value_at(pos)
        if v is None:
            return
        feat, prop, base, direction, factor = self.target
        if "hole_min" in self.drag and v < self.drag["hole_min"]:
            v = self.drag["hole_min"]
            self.drag["snapped"] = False
        self.drag["value"] = v
        self.drag["shift"] = (v - self.drag["v0"]) / factor
        if getattr(self, "rotary", None) is not None:
            turn = App.Rotation(self.rotary["axis"], self.rotary["sign"] * (v - self.drag["v0"]))
            self._place(self.parts[0], self.rotary["centre"] + turn.multVec(base - self.rotary["centre"]),
                        turn.multVec(direction))
        else:
            self._place(self.parts[0], base + direction * self.drag["shift"], direction)
            self._triad_shift(direction * self.drag["shift"])
        self._ruler_draw(v)
        self._show_value(v)
        # the model follows, at most every 80 ms so a heavy part keeps up with the pointer
        if self.recompute_timer is None:
            self.recompute_timer = QtCore.QTimer()
            self.recompute_timer.setSingleShot(True)
            self.recompute_timer.setInterval(80)
            from . import safetimer
            self.recompute_timer.timeout.connect(safetimer.calm(self._apply))
        if not self.recompute_timer.isActive():
            self.recompute_timer.start()

    def _triad_shift(self, offset):
        xf = getattr(self, "triad_xf", None)
        if xf is None:
            return
        try:
            xf.translation.setValue(offset.x, offset.y, offset.z)
        except Exception as err:
            _fw_log("instant3d.triad_shift", err)

    @staticmethod
    def _drag_id(doc):
        from .holespec import HoleSpecPanel
        return HoleSpecPanel._transaction_id(doc)

    def _owns_boss_drag(self):
        if "boss" not in self.drag:
            return True
        doc = self.drag["doc"]
        try:
            if self.target[0].Document is doc and self.drag["boss"] and self._drag_id(doc) == self.drag["boss"]:
                return True
        except (ReferenceError, RuntimeError):
            pass
        return self._lost_boss_drag()

    def _lost_boss_drag(self):
        App.Console.PrintWarning("Instant3D: the edit changed. Check the feature before continuing.\n")
        if self.recompute_timer is not None:
            self.recompute_timer.stop()
        self._ruler_clear()
        self.drag = self.key = None
        self._show_value_clear()
        return False

    def _boss_cut(self, pad, depth):
        # A native Pad only adds. Keep it suppressed in history and reuse its sketch for the cut.
        d = self.drag
        doc = d["doc"]
        if d["made"] is None:
            body = _body_of(pad)
            profile, subs = pad.Profile
            if (body is None or body.Tip is not pad or body.Group[-1] is not pad
                    or any(parent is not body for parent in pad.InList) or body.InList
                    or pad.ExpressionEngine or d.get("linked") or pad.Suppressed or not pad.isValid()
                    or subs or profile.TypeId != "Sketcher::SketchObject" or profile not in body.Group
                    or pad.StartType != "Profile plane" or pad.UseCustomVector or pad.TaperAngle.Value
                    or not pad.AlongSketchNormal or not doc.UndoMode):
                raise ValueError("Use a plain, unreferenced boss at the end of the body or create a separate cut.")
            pad.Length = d["v0"]
            if self.drag is not d or not self._owns_boss_drag():
                return
            pad.Suppressed = True
            if self.drag is not d or not self._owns_boss_drag():
                return
            doc.recompute()
            # A document observer can close the preview and open an unrelated edit.
            if self.drag is not d or not self._owns_boss_drag():
                return
            if not pad.isValid() or not pad.Suppressed or pad.Shape.isNull():
                raise ValueError("Could not restore the solid under the boss.")
            cut = body.newObject("PartDesign::Pocket", "Pocket")
            edits = [(cut, "Profile", profile), (cut, "Reversed", pad.Reversed), (cut, "Refine", pad.Refine)]
            if App.GuiUp:
                edits.extend(((pad, "Visibility", False), (profile, "Visibility", False), (cut, "Visibility", True)))
            for obj, prop, value in edits:
                if self.drag is not d or not self._owns_boss_drag():
                    return
                setattr(obj, prop, value)
            d["made"] = cut
        if self.drag is not d or not self._owns_boss_drag():
            return
        cut = d["made"]
        cut.Length = depth
        if self.drag is not d or not self._owns_boss_drag():
            return
        doc.recompute()
        if self.drag is not d or not self._owns_boss_drag():
            return
        if (not cut.isValid() or cut.Shape.isNull() or len(cut.Shape.Solids) != 1
                or cut.Shape.Volume >= pad.Shape.Volume - 1e-9):
            raise ValueError("Drag into solid material without splitting or removing the entire part.")

    def _apply(self):
        if self.drag is None or self.drag["value"] is None or not self._owns_boss_drag():
            return
        if self.sketch is not None:
            self._apply_extrude()
            return
        feat, prop = self.target[0], self.target[1]
        if self.drag.get("boss"):
            d = self.drag
            value = d["value"]
            if value < MIN_DEPTH:
                try:
                    if value > -MIN_DEPTH:
                        raise ValueError("Drag past the sketch plane or keep a positive depth.")
                    self._boss_cut(feat, -value)
                    d.pop("cut_error", None)
                except Exception as error:
                    d["cut_error"] = str(error)
                return
            if d["made"] is not None or "cut_error" in d:
                # Returning through the plane discards only the owned preview and its suppression.
                doc = d["doc"]
                doc.abortTransaction()
                for rebuild in (True, False):
                    if self.drag is not d:
                        return
                    if (doc.HasPendingTransaction or self._drag_id(doc) or App.getActiveTransaction() is not None
                            or feat.Document is not doc or self.target[0] is not feat):
                        self._lost_boss_drag()
                        return
                    if rebuild:
                        doc.recompute()
                doc.openTransaction("Instant3D")
                if self.drag is not d:
                    return
                d["boss"] = self._drag_id(doc)
                if not d["boss"] or doc.HasPendingTransaction:
                    self._lost_boss_drag()
                    return
                if not self._owns_boss_drag():
                    return
                d["made"] = None
                d.pop("cut_error", None)
                from . import equations
                d["back"] = equations.let_go(feat, prop) or d["back"]
        if abs(getattr(feat, prop).Value - self.drag["value"]) > 1e-9:
            setattr(feat, prop, self.drag["value"])
            feat.Document.recompute()

    # ---------------------------------------------------------------- a new extrude from a sketch
    def extrude_kind(self, v):
        """('Pad' or 'Pocket', Reversed) for a drag to signed depth v: into the part cuts, away
        from it adds."""
        plus, minus = self.drag["sides"]
        into = plus if v > 0 else minus
        if into:
            return "Pocket", v > 0          # a Pocket goes against the sketch normal unless reversed
        return "Pad", v < 0

    def _apply_extrude(self):
        v = self.drag["value"]
        sketch = self.target[0]
        body = self.sketch["body"]
        doc = sketch.Document
        made = self.drag["made"]
        if abs(v) < MIN_DEPTH:
            if made is not None:
                body.removeObject(made)
                doc.removeObject(made.Name)
                self.drag["made"] = None
                doc.recompute()
            return
        kind, rev = self.extrude_kind(v)
        if made is not None and made.TypeId != "PartDesign::" + kind:
            body.removeObject(made)
            doc.removeObject(made.Name)
            made = None
        if made is None:
            made = body.newObject("PartDesign::" + kind, kind)
            made.Profile = sketch
            pick = self.sketch.get("pick")
            if pick:
                from . import contours
                contours.set_picks(made, [pick])        # a shared sketch: from the picked contour only
            if App.GuiUp:
                sketch.ViewObject.Visibility = False
            self.drag["made"] = made
        made.Reversed = rev
        made.SideType = "Symmetric" if self.drag["mid"] else "One side"
        made.Length = abs(v) * (2 if self.drag["mid"] else 1)
        doc.recompute()

    def toggle_mid(self):
        """M: Mid Plane on and off during the drag, as in SolidWorks."""
        if self.drag is None or self.sketch is None:
            return
        self.drag["mid"] = not self.drag["mid"]
        if self.drag["value"] is not None:
            self._apply_extrude()

    def _show_value(self, v):
        if self.parts is None:
            return
        unit = App.Units.Angle if self.target is not None and self.target[1] == "Angle" else App.Units.Length
        self.parts[2].string.setValue(_value_text(v, unit))

    def release(self):
        if self.drag is None:
            return
        if self.recompute_timer is not None:
            self.recompute_timer.stop()
        drag = self.drag
        self._apply()
        if self.drag is not drag or not self._owns_boss_drag():
            return
        if self.drag.get("boss") and self.drag["made"] is not None and "cut_error" not in self.drag:
            try:
                if not self.drag["made"].Shape.isValid():
                    self.drag["cut_error"] = "Invalid cut. Check the sketch and depth."
            except Exception as error:
                self.drag["cut_error"] = str(error)
        if "cut_error" in self.drag:
            App.Console.PrintWarning("Instant3D: %s\n" % self.drag["cut_error"])
            self.cancel()
            self.swallow = False
            self._show_value_clear()
            return
        doc = self.drag["doc"]
        self._ruler_clear()
        changed = self.drag["value"] is not None and abs(self.drag["value"] - self.drag["v0"]) > 1e-9
        if self.sketch is not None:
            made = self.drag["made"]
            changed = made is not None and made.isValid()
            if made is not None and not changed:
                App.Console.PrintWarning("Instant3D: %s\n" % made.getStatusString())
        if changed and "hole_min" in self.drag:
            from . import holespec
            hole = self.target[0]
            spec = holespec.stored(hole)
            if not hole.isValid():
                App.Console.PrintWarning("Instant3D: %s\n" % hole.getStatusString())
                self.cancel()
                return
            if spec and spec.get("end", "Blind") == "Blind":
                holespec.store(hole, dict(spec, depth=hole.Depth.Value))
                doc.recompute()
        if changed:
            if self.drag.get("linked"):
                self.drag["back"]()
                doc.recompute()
            doc.commitTransaction()
        else:
            doc.abortTransaction()
        self.drag = None
        self.key = None
        self._show_value_clear()

    def cancel(self):
        if self.drag is None or not self._owns_boss_drag():
            return
        if self.recompute_timer is not None:
            self.recompute_timer.stop()
        feat, prop = self.target[0], self.target[1]
        self._triad_shift(App.Vector())
        if self.sketch is None and not self.drag.get("boss"):
            setattr(feat, prop, self.drag["v0"])
        self._ruler_clear()
        doc = self.drag["doc"]
        doc.abortTransaction()           # takes a new extrude away again too
        if self.sketch is not None and self.drag.get("shown") and App.GuiUp:
            feat.ViewObject.Visibility = True
        doc.recompute()
        self.drag = None
        self.key = None
        # a drag only lives while the button is down: its release still has to come
        self.swallow = True
        if self.parts is not None:
            self.parts[2].string.setValue("")

    def _show_value_clear(self):
        events.unregister("instant3d-%d" % id(self))
        if self.parts is not None:
            self.parts[2].string.setValue("")


GEO_UNDEF = -2000
LENGTH_TYPES = ("Distance", "DistanceX", "DistanceY", "Radius", "Diameter")


def dimension_handles(sketch):
    """The sketch's driving length dimensions as handles: [(constraint index, name, point,
    direction, factor, signed)] in sketch coordinates. Dragging the point along direction makes
    the value grow by factor per mm; signed values (DistanceX/Y) may go below zero."""
    out = []
    geos = sketch.Geometry

    def pt(geo, pos):
        try:
            return App.Vector(sketch.getPoint(geo, pos))
        except Exception:
            return None

    def is_line(g):
        return 0 <= g < len(geos) and geos[g].__class__.__name__ == "LineSegment"

    for i, c in enumerate(sketch.Constraints):
        if c.Type not in LENGTH_TYPES or not c.Driving or c.InVirtualSpace:     # hidden: no handle to drag it by
            continue
        handle = None
        if c.Type in ("Radius", "Diameter"):
            g = geos[c.First] if 0 <= c.First < len(geos) else None
            if g is None or not hasattr(g, "Radius"):
                continue
            centre = App.Vector(g.Center)
            if hasattr(g, "FirstParameter") and g.__class__.__name__ in ("ArcOfCircle",):
                ang = 0.5 * (g.FirstParameter + g.LastParameter)
            else:
                ang = math.pi / 4
            d = App.Vector(math.cos(ang), math.sin(ang), 0)
            handle = (centre + d * g.Radius, d, 2.0 if c.Type == "Diameter" else 1.0, False)
        elif c.Second == GEO_UNDEF and is_line(c.First):
            # a line's own length (or its width / height)
            a, b = pt(c.First, 1), pt(c.First, 2)
            if a is None or b is None:
                continue
            if c.Type == "Distance":
                d = b - a
                if d.Length < 1e-9:
                    continue
                d.normalize()
                handle = (b, d, 1.0, False)
            else:
                d = App.Vector(1, 0, 0) if c.Type == "DistanceX" else App.Vector(0, 1, 0)
                handle = (b, d, 1.0, True)
        elif c.Second != GEO_UNDEF:
            a = pt(c.First, c.FirstPos) if c.FirstPos else None
            if c.SecondPos == 0 and is_line(c.Second) and a is not None and c.Type == "Distance":
                # point to line: the point moves square off the line
                l0, l1 = pt(c.Second, 1), pt(c.Second, 2)
                u = l1 - l0
                u.normalize()
                foot = l0 + u * (a - l0).dot(u)
                d = a - foot
                if d.Length < 1e-9:
                    continue
                d.normalize()
                handle = (a, d, 1.0, False)
            else:
                b = pt(c.Second, c.SecondPos) if c.SecondPos else None
                if a is None or b is None:
                    continue
                if c.Type == "Distance":
                    d = b - a
                    if d.Length < 1e-9:
                        continue
                    d.normalize()
                    handle = (b, d, 1.0, False)
                else:
                    d = App.Vector(1, 0, 0) if c.Type == "DistanceX" else App.Vector(0, 1, 0)
                    handle = (b, d, 1.0, True)
        if handle is not None:
            out.append((i, c.Name or "", handle[0], handle[1], handle[2], handle[3]))
    return out


def _line_pts(sketch, g):
    """(start, end) of a sketch line, or of the H / V axis (-1 / -2), in sketch coordinates."""
    if g == -1:
        return App.Vector(0, 0, 0), App.Vector(1, 0, 0)
    if g == -2:
        return App.Vector(0, 0, 0), App.Vector(0, 1, 0)
    geos = sketch.Geometry
    if 0 <= g < len(geos) and geos[g].__class__.__name__ == "LineSegment":
        return App.Vector(geos[g].StartPoint), App.Vector(geos[g].EndPoint)
    return None


def _angle_geom(sketch, c):
    """A driving angle between two lines (or a line and the horizontal): {"pivot" (the corner),
    "point" (the handle, on the line that turns), "tangent", "rel" (degrees from the other line
    to the turning one)} in sketch coordinates, or None."""
    if c.Type != "Angle" or not c.Driving or getattr(c, "Third", GEO_UNDEF) != GEO_UNDEF:
        return None
    if c.Second == GEO_UNDEF:
        mine, other = _line_pts(sketch, c.First), _line_pts(sketch, -1)
        if mine is None:
            return None              # an arc's own span: no corner to turn round
        pivot = mine[0]
    else:
        l1, l2 = _line_pts(sketch, c.First), _line_pts(sketch, c.Second)
        if l1 is None or l2 is None:
            return None
        mine, other = (l1, l2) if c.Second < 0 else (l2, l1)     # the axis never turns
        d1, d2 = other[1] - other[0], mine[1] - mine[0]
        den = d1.x * d2.y - d1.y * d2.x
        if abs(den) < 1e-9 * max(d1.Length * d2.Length, 1e-12):
            return None              # parallel lines: no corner
        w = mine[0] - other[0]
        pivot = other[0] + d1 * ((w.x * d2.y - w.y * d2.x) / den)
    dm, do = mine[1] - mine[0], other[1] - other[0]
    if dm.Length < 1e-9 or do.Length < 1e-9:
        return None
    mid = (mine[0] + mine[1]) * 0.5
    if (mid - pivot).Length >= 0.25 * dm.Length:
        point = mid
    else:
        point = max(mine, key=lambda q: (q - pivot).Length)
    arm = point - pivot
    if arm.Length < 1e-9:
        return None
    tangent = App.Vector(-arm.y, arm.x, 0)
    tangent.normalize()
    rel = math.degrees(math.atan2(do.x * dm.y - do.y * dm.x, do.x * dm.x + do.y * dm.y))
    return {"pivot": App.Vector(pivot.x, pivot.y, 0), "point": App.Vector(point.x, point.y, 0),
            "tangent": tangent, "rel": rel}


def angle_handles(sketch):
    """The sketch's driving angle dimensions as handles: [(constraint index, name, point, tangent,
    pivot)] in sketch coordinates."""
    out = []
    for i, c in enumerate(sketch.Constraints):
        if c.Type != "Angle" or c.InVirtualSpace:
            continue
        try:
            g = _angle_geom(sketch, c)
        except Exception:
            g = None
        if g is not None:
            out.append((i, c.Name or "", g["point"], g["tangent"], g["pivot"]))
    return out


def sketch_of(obj):
    """The sketch whose dimensions to show for a picked sketch or sketch-based feature."""
    if obj is None:
        return None
    if obj.TypeId == "Sketcher::SketchObject":
        return obj
    prof = getattr(obj, "Profile", None)
    prof = prof[0] if isinstance(prof, tuple) else prof
    if prof is not None and getattr(prof, "TypeId", "") == "Sketcher::SketchObject":
        return prof
    return None


class _ValueEdit(QtWidgets.QLineEdit):
    """The box a clicked dimension is typed into; Escape closes it unchanged."""
    cancelled = QtCore.Signal()
    submitted = QtCore.Signal()

    def focusOutEvent(self, event):
        super().focusOutEvent(event)
        self.cancelled.emit()

    def keyPressEvent(self, event):
        if event.key() in (QtCore.Qt.Key_Return, QtCore.Qt.Key_Enter):
            # Invalid edits must stay editable. QLineEdit also emits
            # editingFinished on Return, which would dismiss the box.
            self.submitted.emit()
            return
        if event.key() == QtCore.Qt.Key_Escape:
            self.cancelled.emit()
            return
        super().keyPressEvent(event)


class _SketchDims(_Instant3D):
    """Blue handles on a picked sketch's dimensions; drag one or click it to type."""

    def on_event(self, event):
        """The second click of a double-click on a value. The first one opened its box; the second press takes
        the keyboard from it, which closes it, and in the view it would deselect the sketch, so that all the
        dimensions went. It opens the box again instead."""
        t = event.type()
        QE = QtCore.QEvent
        if t == QE.MouseButtonPress:
            self.again = None           # another window took the release of the last double-click
        if t == QE.MouseButtonDblClick and event.button() == QtCore.Qt.LeftButton and self.typed is not None:
            k, pos, sketch, at = self.typed
            now = self.coin_pos(event)
            if self.drag is None and sketch is self.sketch_obj and k < len(self.handles) \
                    and time.monotonic() - at < QtWidgets.QApplication.doubleClickInterval() / 1000.0 + 0.15 \
                    and math.hypot(now[0] - pos[0], now[1] - pos[1]) < 8 * self.widget.devicePixelRatioF():
                self.again = (k, pos)
                return True
        elif t == QE.MouseButtonRelease and self.again is not None:
            (k, pos), self.again = self.again, None
            if self.editor is None and k < len(self.handles):
                self.open_editor(k, pos)
            return True
        return super().on_event(event)

    def __init__(self):
        super().__init__()
        self.sketch_obj = None
        self.handles = []          # [(index, name, world point, world dir, factor, signed)]
        self.nodes = []            # per handle: (transform, material, text, line points or None, text place, lines)
        self.active = None         # index into handles under the pointer / being dragged
        self.editor = None
        self.typed = None          # (handle, place, sketch, time) of the click that opened the last box
        self.again = None          # its double-click's second press is down: (handle, place)
        self.press_pos = None

    def poll(self):
        if self.drag is not None or self.editor is not None:
            return
        if not enabled() or Gui.ActiveDocument is None:
            self.clear()
            return
        try:
            in_edit = Gui.ActiveDocument.getInEdit() is not None
        except Exception:
            in_edit = False
        if not in_edit and _page_open():
            in_edit = True      # a PropertyManager is open: no sketch handles over its picks
        picked = None if in_edit else self._picked()
        sketch = sketch_of(picked[0]) if picked is not None and picked[1] == "" else None
        view = Gui.ActiveDocument.ActiveView
        if sketch is None or not hasattr(view, "getPoint"):
            self.clear()
            return
        handles = self._world_handles(sketch, view)
        cons = sketch.Constraints if handles else []      # once: each .Constraints builds the whole list (fix152)
        from . import previewstyle
        size = previewstyle._text_size(sketch) if handles else None     # arrowheads and gaps go with the zoom
        key = (sketch.Name, id(view), tuple((h[0], tuple(round(x, 6) for x in h[2])) for h in handles),
               tuple((round(cons[h[0]].Value, 9), cons[h[0]].LabelDistance, cons[h[0]].LabelPosition) for h in handles),
               round(12 * math.log(size)) if size else None)
        if key == self.key:
            return
        self.clear()
        if not handles:
            return
        self.sketch_obj, self.handles, self.key, self.view = sketch, handles, key, view
        self.length = self._arrow_mm(view, handles[0][2])
        self._draw(view)

    def _world_handles(self, sketch, view=None):
        gpl = sketch.getGlobalPlacement()
        view = view or self.view
        out = []
        cells = {}      # 1e-5 grid of the handle points: "same point" without a scan of all (fix152)
        constraints = None
        for i, name, p, d, factor, signed in dimension_handles(sketch):
            if factor == 2.0:
                if constraints is None:
                    constraints = sketch.Constraints
                c = constraints[i]
                if c.Type == "Diameter" and c.LabelDistance > 0:
                    # Keep the drag handle on the rim, aligned to the placed leader.
                    centre = p - d * (c.Value * 0.5)
                    d = App.Vector(math.cos(c.LabelPosition), math.sin(c.LabelPosition), 0)
                    p = centre + d * (c.Value * 0.5)
            w = gpl.Rotation.multVec(d)
            w.normalize()
            q = gpl.multVec(p)
            # two dimensions on one point (a centre placed by X and Y): set the later ones a
            # little way along their own direction so each can be seen and grabbed
            cx, cy, cz = int(math.floor(q.x * 1e5)), int(math.floor(q.y * 1e5)), int(math.floor(q.z * 1e5))
            same = sum(1 for ax in (cx - 1, cx, cx + 1) for ay in (cy - 1, cy, cy + 1) for az in (cz - 1, cz, cz + 1)
                       for p0 in cells.get((ax, ay, az), ()) if (p0 - q).Length < 1e-6)
            cells.setdefault((cx, cy, cz), []).append(q)
            if same and view is not None:
                q_shown = q + w * (same * 30 * self._arrow_mm(view, q) / ARROW_PX)
            else:
                q_shown = q
            out.append((i, name, q_shown, w, factor, signed, q))
        # angle dimensions: factor holds the corner the handle turns round
        for i, name, p, d, pivot in angle_handles(sketch):
            w = gpl.Rotation.multVec(d)
            w.normalize()
            q = gpl.multVec(p)
            out.append((i, name, q, w, gpl.multVec(pivot), "angle", q))
        return out

    def _is_angle(self, index):
        return self.sketch_obj.Constraints[index].Type == "Angle"

    def _value(self, index):
        """The dimension's value as dragged and typed: mm, or degrees for an angle."""
        v = self.sketch_obj.Constraints[index].Value
        return math.degrees(v) if self._is_angle(index) else v

    def _quantity(self, index, v):
        return App.Units.Quantity(v, App.Units.Angle if self._is_angle(index) else App.Units.Length)

    def _draw(self, view):
        from pivy import coin
        root = coin.SoAnnotation()
        pick = coin.SoPickStyle()
        pick.style.setValue(coin.SoPickStyle.UNPICKABLE)
        light = coin.SoLightModel()
        light.model.setValue(coin.SoLightModel.BASE_COLOR)
        spacer = coin.SoSeparator()      # keeps the ruler's insert position (3) ahead of the handles
        root.addChild(pick)
        root.addChild(light)
        root.addChild(spacer)
        self.nodes = []
        places = self._places()
        for h in self.handles:
            sep = coin.SoSeparator()
            mat = coin.SoMaterial()
            mat.diffuseColor.setValue(*_color())
            xf = coin.SoTranslation()
            xf.translation.setValue(h[2].x, h[2].y, h[2].z)
            ball = coin.SoSphere()
            ball.radius.setValue(self.length * 0.07)
            label = coin.SoSeparator()
            lt = coin.SoTranslation()
            lt.translation.setValue(self.length * 0.12, self.length * 0.12, 0)
            font = coin.SoFont()
            font.size.setValue(13)
            text = coin.SoText2()
            text.string.setValue(self._label(h))
            leader = lines = None
            if h[0] in places:
                leader = coin.SoCoordinate3()
                lines = coin.SoLineSet()
                font.name = "Arial"
                font.size = 15 * self._viewport_ratio(view)
                text.justification = coin.SoText2.CENTER
                self._lay(h, places[h[0]], leader, lt, lines)
            label.addChild(lt)
            label.addChild(font)
            label.addChild(text)
            sep.addChild(mat)
            sep.addChild(xf)
            sep.addChild(ball)
            if leader is not None:
                ink = coin.SoBaseColor()
                from .featuredimshow import driving_color
                ink.rgb.setValue(*driving_color())
                sep.addChild(ink)
                sep.addChild(leader)
                sep.addChild(lines)
            sep.addChild(label)
            root.addChild(sep)
            self.nodes.append((xf, mat, text, leader, lt, lines))
        view.getSceneGraph().addChild(root)
        self.sep = root
        self._hook(view)

    @staticmethod
    def _viewport_ratio(view):
        try:
            return view.graphicsView().viewport().devicePixelRatioF()
        except (AttributeError, RuntimeError):
            return 1.0

    def _places(self):
        """Where the dimensions stand in the sketch: {constraint number: (text point, lines)}, in the part."""
        from . import previewstyle
        sketch, out, memo = self.sketch_obj, {}, {}
        size = previewstyle._text_size(sketch)
        if size is None:
            return out
        placement, constraints = sketch.getGlobalPlacement(), sketch.Constraints
        for h in self.handles:
            try:
                layout = previewstyle.dim_layout(sketch, h[0], constraints[h[0]], size, True, memo)
                if layout is not None:
                    out[h[0]] = placement.multVec(layout[0]), [[placement.multVec(p) for p in run] for run in layout[2]]
            except Exception as error:
                _fw_log("instant3d.places", error)
        return out

    @staticmethod
    def _lay(h, place, leader, label, lines):
        # Positions are relative to the movable handle's transform.
        point, runs = place
        label.translation.setValue(*tuple(point - h[2]))
        points = [tuple(p - h[2]) for run in runs for p in run]
        leader.point.setNum(len(points))
        leader.point.setValues(0, len(points), points)
        lines.numVertices.setNum(len(runs))
        lines.numVertices.setValues(0, len(runs), [len(run) for run in runs])

    def _label(self, h):
        c = self.sketch_obj.Constraints[h[0]]
        try:
            from . import featuredims
            sk = self.sketch_obj
            return featuredims._styled(sk.Document, sk, h[0], c).replace("⌀", "Ø")
        except Exception as error:
            _fw_log("instant3d.label", error)
        v = c.Value
        if c.Type == "Angle":
            return App.Units.Quantity(math.degrees(v), App.Units.Angle).UserString
        prefix = "R" if c.Type == "Radius" else ("\u00d8" if c.Type == "Diameter" else "")
        return prefix + _value_text(v, App.Units.Length, self.sketch_obj.Document)

    def clear(self):
        self.close_editor()
        super().clear()
        self.rotary = None         # an angle handle's turn, set again on each press
        self.sketch_obj, self.handles, self.nodes, self.active = None, [], [], None

    def _hit(self, pos):
        best, best_d = None, HIT_PX + 1
        for k, h in enumerate(self.handles):
            try:
                s = viewpixel.on_screen(self.view, h[2])
            except Exception:
                continue
            d = math.hypot(s[0] - pos[0], s[1] - pos[1])
            if d < best_d:
                best, best_d = k, d
        if best is None:
            for k, (h, node) in enumerate(zip(self.handles, self.nodes)):
                if node[3] is None:
                    continue
                offset = App.Vector(*node[4].translation.getValue().getValue())
                px, py = viewpixel.on_screen(self.view, h[2] + offset)
                ratio = self._viewport_ratio(self.view)
                if abs(px - pos[0]) <= max(14, 4.5 * len(str(node[2].string[0]))) * ratio and -3 <= pos[1] - py <= 16 * ratio:
                    return k
        return best

    def over_arrow(self, pos):
        if not self.handles or self.view is None:
            return False
        k = self._hit(pos)
        if self.drag is None:
            self._hover_handle(k)
        return k is not None

    def _hover_handle(self, k):
        if k == self.active:
            return
        for j, n in enumerate(self.nodes):
            n[1].diffuseColor.setValue(*(_hover() if j == k else _color()))
        self.active = k

    def _set_hover(self, on):
        self.hover = on

    def press(self, pos):
        k = self._hit(pos)
        if k is None:
            return False
        h = self.handles[k]
        self.active = k
        self.rotary = None
        if h[5] == "angle":
            return self._press_angle(h, pos)
        self.target = (self.sketch_obj, h[0], h[2], h[3], h[4])
        t0 = _ray_param(self.view, pos, h[2], h[3])
        if t0 is None:
            return False
        doc = self.sketch_obj.Document
        doc.openTransaction("Instant3D")
        try:
            v0 = self.sketch_obj.Constraints[h[0]].Value
            self.drag = {"t0": t0, "v0": v0, "doc": doc, "shift": 0.0, "value": None, "snapped": False,
                         "good": v0, "moved": False, "pos": pos, "back": self._let_go(h[0])}
            events.register("instant3d-%d" % id(self), DRAG_EVENTS, self.filter.eventFilter)
        except BaseException:
            try:
                doc.abortTransaction()
            except Exception:
                pass
            raise
        if v0 > 0:
            self._ruler_start()
        return True

    def _let_go(self, index):
        from . import equations
        return equations.let_go(self.sketch_obj, "Constraints[%d]" % index)

    def _press_angle(self, h, pos):
        """Grab an angle handle: it turns round the corner, with SolidWorks' protractor."""
        sk, index = self.sketch_obj, h[0]
        gpl = sk.getGlobalPlacement()
        axis = gpl.Rotation.multVec(App.Vector(0, 0, 1))
        axis.normalize()
        centre, arm = h[4], h[6] - h[4]
        if arm.Length < 1e-9:
            return False
        doc = sk.Document
        doc.openTransaction("Instant3D")
        try:
            back = self._let_go(index)
            v0 = self._value(index)
            # which way the line turns for more angle: try one degree more and put it back
            sign = 1.0
            try:
                r0 = _angle_geom(sk, sk.Constraints[index])["rel"]
                sk.setDatum(index, App.Units.Quantity(v0 + 1.0, App.Units.Angle))
                doc.recompute()
                g1 = _angle_geom(sk, sk.Constraints[index])
                if g1 is not None:
                    d = (g1["rel"] - r0 + 180.0) % 360.0 - 180.0
                    sign = 1.0 if d >= 0 else -1.0
            except Exception as _fw_err:
                _fw_log("instant3d.py:angle-probe", _fw_err)
            sk.setDatum(index, App.Units.Quantity(v0, App.Units.Angle))
            doc.recompute()
            zero = App.Rotation(axis, -sign * v0).multVec(arm)
            zero.normalize()
            self.rotary = {"centre": centre, "axis": axis, "arm": arm, "zero": zero, "sign": sign}
            self.target = (sk, index, h[2], h[3], 1.0)
            self.drag = {"t0": 0.0, "v0": v0, "doc": doc, "shift": 0.0, "value": None, "snapped": False,
                         "good": v0, "moved": False, "pos": pos, "angle": True, "back": back}
            events.register("instant3d-%d" % id(self), DRAG_EVENTS, self.filter.eventFilter)
        except BaseException:
            self.rotary = None
            try:
                doc.abortTransaction()
            except Exception:
                pass
            raise
        self._ruler_start()
        return True

    def value_at(self, pos):
        if self.drag.get("angle"):
            a = self._pointer_angle(pos)
            if a is None:
                return None
            r = self.drag.get("ruler")
            if r is not None and self._on_ruler(pos):
                self.drag["snapped"] = True
                a = round(a / r["tick"]) * r["tick"]
            else:
                self.drag["snapped"] = False
                a = round(a, 1)
            return min(max(a, 0.1), 359.9)      # never through zero: the lines would fold over
        if self.drag.get("ruler") is not None and self._on_ruler(pos):
            return super().value_at(pos)
        self.drag["snapped"] = False
        sketch, index, base, direction, factor = self.target
        t = _ray_param(self.view, pos, base, direction)
        if t is None:
            return None
        v0 = self.drag["v0"]
        v = round((v0 + (t - self.drag["t0"]) * factor) / STEP) * STEP
        # never through zero: the solver would flip the geometry over
        return max(v, MIN_DEPTH) if v0 > 0 else min(v, -MIN_DEPTH)

    def move(self, pos):
        if self.drag is None:
            return
        p0 = self.drag["pos"]
        if not self.drag["moved"] and math.hypot(pos[0] - p0[0], pos[1] - p0[1]) < 3:
            return
        if self.drag["back"] is None:
            from . import equations
            self.cancel()
            _say(equations.HELD)
            return
        self.drag["moved"] = True
        v = self.value_at(pos)
        if v is None:
            return
        self.drag["value"] = v
        self._ruler_draw(abs(v))
        self.nodes[self.active][2].string.setValue(self._quantity(self.target[1], v).UserString)
        if self.recompute_timer is None:
            self.recompute_timer = QtCore.QTimer()
            self.recompute_timer.setSingleShot(True)
            self.recompute_timer.setInterval(80)
            from . import safetimer
            self.recompute_timer.timeout.connect(safetimer.calm(self._apply))
        if not self.recompute_timer.isActive():
            self.recompute_timer.start()

    def set_value(self, index, v):
        """Set the dimension and solve; a value the sketch can't take is put back. True if kept."""
        sk = self.sketch_obj
        old = self._value(index)
        try:
            from .fwsketch import modifybox
            modifybox.set_datum(sk, index, self._quantity(index, v), sk.Constraints[index].Type)
            sk.Document.recompute()
            ok = sk.isValid() and (not hasattr(sk, "solve") or sk.solve() == 0)
        except Exception:
            ok = False
        if not ok:
            try:
                sk.setDatum(index, self._quantity(index, old))
                sk.Document.recompute()
            except Exception as _fw_err:
                _fw_log("instant3d.py:1604", _fw_err)
        return ok

    def _apply(self):
        if self.drag is None or self.drag["value"] is None:
            return
        index = self.target[1]
        if abs(self._value(index) - self.drag["value"]) < 1e-9:
            return
        drag = self.drag
        value = drag["value"]
        if self.set_value(index, value):
            drag["good"] = value
        if self.drag is drag:       # a rebuild lets events in: the button may be up by now
            self._follow()

    def _follow(self):
        """Handles to where the solved geometry is now."""
        handles = self._world_handles(self.sketch_obj)
        if len(handles) != len(self.handles):
            return
        self.handles = handles
        places = self._places()
        for h, n in zip(handles, self.nodes):
            n[0].translation.setValue(h[2].x, h[2].y, h[2].z)
            if n[3] is not None and h[0] in places:
                self._lay(h, places[h[0]], n[3], n[4], n[5])
            if self.drag is None or h[0] != self.target[1]:
                n[2].string.setValue(self._label(h))

    def release(self):
        if self.drag is None:
            return
        if not self.drag["moved"]:
            # a click: type the value instead
            doc = self.drag["doc"]
            doc.abortTransaction()
            pos = self.drag["pos"]
            self.drag = None
            self._show_value_clear()
            self.typed = (self.active, pos, self.sketch_obj, time.monotonic()) if self.active is not None else None
            self.open_editor(self.active, pos)
            return
        if self.recompute_timer is not None:
            self.recompute_timer.stop()
        self._apply()
        self._ruler_clear()
        doc = self.drag["doc"]
        changed = abs(self._value(self.target[1]) - self.drag["v0"]) > 1e-9
        if changed:
            self.drag["back"]()
            doc.recompute()
            doc.commitTransaction()
        else:
            doc.abortTransaction()
        self.drag = None
        self.key = None
        self._show_value_clear()

    def cancel(self):
        if self.drag is None:
            return
        if self.recompute_timer is not None:
            self.recompute_timer.stop()
        self._ruler_clear()
        doc = self.drag["doc"]
        doc.abortTransaction()
        doc.recompute()
        self.drag = None
        self.key = None
        self.swallow = True

    def _show_value_clear(self):
        events.unregister("instant3d-%d" % id(self))

    # ---------------------------------------------------------------- click to type
    def open_editor(self, k, pos):
        if k is None or self.widget is None:
            return
        h = self.handles[k]
        index = h[0]
        from . import pmlength, unitbox
        sketch = self.sketch_obj
        target = sketch.Constraints[index]
        original = target.Content
        angle = target.Type == "Angle"
        initial = math.degrees(target.Value) if angle else target.Value
        edit = _ValueEdit(self.widget)
        if angle:
            shown = self._quantity(index, initial).UserString
        else:
            symbol, scale = unitbox.sketch_unit(sketch)
            places = pmlength.length_decimals(sketch.Document)
            shown = pmlength._sketch_number(initial / scale, places) + " " + symbol
            unitbox.bind_sketch_unit(edit, sketch)
        edit.setText(shown)
        edit.selectAll()
        ratio = self.widget.devicePixelRatioF()
        edit.move(int(pos[0] / ratio) + 8, int(self.widget.height() - pos[1] / ratio) - 10)
        edit.setFixedWidth(max(110, edit.fontMetrics().horizontalAdvance(shown) + 26))
        edit.show()
        edit.setFocus()
        self.editor = edit

        def done():
            if self.editor is not edit:
                return
            try:
                current = (self.sketch_obj is sketch and sketch.Document is App.ActiveDocument
                           and sketch.Constraints[index].Content == original)
            except Exception:
                current = False
            text = edit.text()
            if not current or text == shown or self.type_value(index, text, getattr(edit, "_fw_input_unit", None)):
                self.close_editor(edit)
                return
            edit.setToolTip("Enter a valid angle." if angle else "Enter a length such as 25.4 mm or 1 in.")
            edit.selectAll()

        def retired(*args):
            if self.editor is edit:
                self.editor = None
                self.key = None

        edit.destroyed.connect(retired)
        edit.cancelled.connect(lambda: self.close_editor(edit))
        edit.submitted.connect(done)

    def close_editor(self, edit=None):
        edit = edit or self.editor
        if edit is not None and self.editor is edit:
            self.editor = None
            edit.deleteLater()
            self.key = None

    def type_value(self, index, text, input_unit=None):
        """A typed value (with or without units) for the dimension: one undo step."""
        from . import unitbox
        try:
            if self._is_angle(index):
                import re
                from . import pmlength
                degrees = text.replace("°", " deg")
                if not re.fullmatch(r"(?:[0-9.,\s+*/^()eE-]|deg|rad)+", degrees):
                    return False
                v = unitbox.parse(pmlength.bare_terms(degrees, "deg"), unit="deg")
            else:
                unit = input_unit or unitbox.sketch_unit(self.sketch_obj)
                v = unitbox.parse_length(text, *unit)
            if v is None or not math.isfinite(v):
                return False
        except Exception:
            return False
        doc = self.sketch_obj.Document
        doc.openTransaction("Instant3D")
        got = []
        from . import equations
        equations.set_plain(self.sketch_obj, "Constraints[%d]" % index, lambda: got.append(self.set_value(index, v)))
        ok = got[0]
        if ok:
            doc.commitTransaction()
        else:
            doc.abortTransaction()
        self.key = None
        return ok


INSTANT = _Instant3D()
DIMS = _SketchDims()


def toggle():
    on = not enabled()
    paths.params().SetBool(PARAM, on)
    for part in (INSTANT, DIMS):
        if on:
            part.start()
        else:
            part.stop()


class _Cmd:
    def GetResources(self):
        return {"MenuText": "Instant3D",
                "ToolTip": "Drag the arrow on a picked extrude face to change its depth on screen.",
                "Checkable": enabled()}

    def Activated(self, checked=None):
        # Gui.runCommand passes checked=0 whatever the state, so the setting decides
        toggle()

    def IsActive(self):
        return App.ActiveDocument is not None      # greyed with no document, as SolidWorks


_installed = False


def install():
    global _installed
    if _installed:
        return
    if Gui.Command.get("SWStyle_Instant3D") is None:
        Gui.addCommand("SWStyle_Instant3D", _Cmd())
    checkstate.register("SWStyle_Instant3D", enabled)
    if enabled():
        INSTANT.start()
        DIMS.start()
    try:
        from . import featuredrag
        featuredrag.install()     # Shift+drag moves a feature, Ctrl/Alt+drag copies it (SW Instant3D)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: feature drag not installed: %s\n" % error)
    for name in ("drawholecallpm", "drawballoonpm", "pmnogrey", "toolfirst", "pmlength", "pickprio"):
        try:
            # SolidWorks' Hole Callout (its Dimension PM) and Balloon Leader groups on the Drawings PMs;
            # pmnogrey: a greyed control on any open page is hidden until it can be used (no dead controls);
            # toolfirst: a CommandManager button that cannot run yet opens its page and asks for its pick
            # pmlength: millimetre boxes on any page show and take the part's unit (SolidWorks)
            # pickprio: a click picks the highlighted sketch entity or edge before the plane it lies on
            import importlib
            importlib.import_module("." + name, __package__).install()
        except Exception as error:
            App.Console.PrintLog("FreeCAD: %s not installed: %s\n" % (name, error))
    _installed = True
