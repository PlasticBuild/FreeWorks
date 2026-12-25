# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Legacy Hole (the Hole Wizard's ninth type, SolidWorks' old Simple Hole dialog):
Simple, Tapered, Counterbored, Countersunk or Counterdrilled, each sized by hand with no
standard behind it.

A feature of our own: at each point of the position sketch, the hole's section (a drill with
its 118° point when Blind, or Through All) with a counterbore, a countersink, or a
counterbore with a countersink under it (Counterdrilled) on top, cut down into the part.
"""
import math

import FreeCAD as App
import Part

from . import advancedhole
from . import simplefeature as sf
from .simplefeature import Field

V = App.Vector
TYPES = ("Simple", "Tapered", "Counterbored", "Countersunk", "Counterdrilled")


def check_section(kind, radius, depth, head_radius, head_depth, head_angle, taper):
    if not radius > 0 or not depth > 0:
        raise ValueError("Enter a positive hole diameter and depth.")
    if kind in ("Counterbored", "Countersunk", "Counterdrilled") and not head_radius > radius:
        raise ValueError("The head diameter must be larger than the hole diameter.")
    if kind in ("Counterbored", "Counterdrilled") and not head_depth > 0:
        raise ValueError("Enter a positive head depth.")
    if kind in ("Countersunk", "Counterdrilled") and not 0 < head_angle < 180:
        raise ValueError("The head angle must be greater than 0° and less than 180°.")
    if kind == "Tapered" and not 0 < taper < 90:
        raise ValueError("The taper angle must be greater than 0° and less than 90°.")


def _through_taper(base, top, down, radius, angle):
    """Preserve the slope, even when the projected apex is inside the stock's bounding box."""
    from . import holeends
    slope = math.tan(math.radians(angle))
    bounds = base.BoundBox
    # Only stock in the cutting direction matters. A wide, thin plate
    # usually needs no per-position ray intersection at all.
    extent = (abs(down.x) * bounds.XLength + abs(down.y) * bounds.YLength
              + abs(down.z) * bounds.ZLength) / 2.
    reach = (bounds.Center - top).dot(down) + extent + 0.001
    if reach <= 0:
        raise ValueError("The hole points away from the part.")
    if radius - reach * slope > 1e-6:
        return reach
    # Unlike a straight drill, extending a cone beyond its tip changes
    # the cut. Check the last piece of stock along each bore separately.
    inside = holeends._ray(top - down * 1e-6, down).common(base)
    exit_depth = max(((v.Point - top).dot(down) for v in inside.Vertexes), default=0.)
    if radius - exit_depth * slope <= 1e-6:
        raise ValueError("The taper closes before passing through the part. Reduce the angle or increase the diameter.")
    return (radius - 1e-6) / slope


def profile(kind, radius, depth, through, head_radius, head_depth, head_angle, taper, drill_angle, limited=False, exact=True):
    """[(radius, depth)] down the hole from the top face."""
    if exact:
        check_section(kind, radius, depth, head_radius, head_depth, head_angle, taper)
    points = []
    d = 0.0
    angle = head_angle if exact else max(1.0, min(head_angle, 179.0))
    if kind in ("Counterbored", "Counterdrilled") and head_radius > radius:
        points += [(head_radius, 0.0), (head_radius, head_depth)]
        d = head_depth
    if kind == "Countersunk" and head_radius > radius:
        drop = (head_radius - radius) / math.tan(math.radians(angle) / 2.0)
        points += [(head_radius, 0.0), (radius, drop)]
        d = drop
    if kind == "Counterdrilled" and head_radius > radius:
        drop = (head_radius - radius) / math.tan(math.radians(angle) / 2.0)
        points += [(radius, d + drop)]
        d += drop
    if kind == "Tapered":
        bottom = radius - depth * math.tan(math.radians(taper))
        if not exact:
            bottom = max(bottom, 0.01)
        elif bottom <= 1e-7:
            raise ValueError("The taper closes before the selected depth. Reduce the angle or increase the diameter.")
        points += [(radius, d), (bottom, d + depth)]
        return points
    if limited and d >= depth:
        raise ValueError("The hole head extends past the selected end.")
    end = depth - d if limited else depth
    points += [(radius, d), (radius, d + end)]
    if not limited and not through and drill_angle < 179.0:
        # The axis closes the profile in advancedhole._solid. A fixed
        # radius at this end produced a flat and changed the drill angle.
        points.append((0.0 if exact else 0.001, d + end + radius / math.tan(math.radians(drill_angle) / 2.0)))
    return points


def _legacy(obj, base):
    sketch = obj.Positions
    if sketch is None:
        raise RuntimeError("Pick a sketch with one point per hole")
    from . import holeslot
    points, normal, xaxis = holeslot.sketch_points(sketch, obj)
    if not points:
        raise RuntimeError("The position sketch has no points")
    down = -normal
    reach = base.BoundBox.DiagonalLength * 2
    through = bool(obj.ThroughAll)
    depth = reach if through else float(obj.Depth)
    tools = []
    from . import holeends
    rows, down = holeends.custom_depths(obj, points, normal, depth)
    for top, depth in rows:
        if obj.ExactSection and through and obj.HoleType == "Tapered":
            radius, angle = float(obj.Diameter) / 2., float(obj.TaperAngle)
            check_section("Tapered", radius, depth, 0., 0., 0., angle)
            depth = _through_taper(base, top, down, radius, angle)
        pts = profile(obj.HoleType, float(obj.Diameter) / 2.0, depth, through, float(obj.HeadDiameter) / 2.0,
                      float(obj.HeadDepth), float(obj.HeadAngle), float(obj.TaperAngle), float(obj.DrillAngle),
                      limited=bool(getattr(obj, "WizardEnd", "")) and not through, exact=obj.ExactSection)
        # Do not extend behind the sketch. A reversed cutter pointing
        # away from the stock would otherwise leave a shallow recess.
        high = 0.0
        if obj.Mouth:       # in a bore the face curves over the hole
            from . import holeoptions
            high = max([up for _at, up in holeoptions.covered(sketch, base, [top], -down, pts[0][0])] or [0.0])
        solid = advancedhole._solid(advancedhole.raised(pts, high, high <= holeoptions.LEAST) if high else pts, top, down, -high)
        if solid is not None:
            tools.append(solid)
    if not tools:
        return None, None
    return base.cut(tools, 1e-6), Part.makeCompound(tools)


LEGACY_HOLE = sf.Spec(
    "SWStyle_LegacyHole", "Legacy Hole", "Hole", "Legacy hole: simple, tapered, counterbored, countersunk or counterdrilled.",
    "FEATURES_HOLE_WIZARD", "PartDesign_Hole",
    [Field("Positions", "pick", "Positions", what="Feature", tip="The sketch with one point per hole"),
     Field("HoleType", "enum", "Hole Type", "Simple", values=list(TYPES)),
     Field("Diameter", "length", "Hole Diameter", 10.0),
     Field("ExactSection", "bool", "Use exact section dimensions", True, legacy=False,
           shown=lambda *args: False, tip="Preserve the entered angles and require a valid section"),
     Field("HeadDiameter", "length", "C-Bore / C-Sink / C-Drill Diameter", 16.0),
     Field("HeadDepth", "length", "C-Bore / C-Drill Depth", 5.0),
     Field("HeadAngle", "angle", "C-Sink / C-Drill Angle", 90.0),
     Field("TaperAngle", "angle", "Taper angle", 5.0),
     Field("ThroughAll", "bool", "Through All", False),
     Field("Depth", "length", "Depth", 20.0),
     Field("DrillAngle", "angle", "Drill point angle", 118.0, tip="180 degrees gives a flat bottom"),
     Field("Mouth", "bool", "Open at the face", True, legacy=False, shown=lambda *args: False,
           tip="On a face that curves towards the drill: the hole is open up to the face")],
    _legacy, subtractive=True)


def _wizard_page(obj):
    """Edit Feature on one the Hole Wizard made: its Type tab, with the end condition."""
    from . import holespec
    return holespec.open_edit(obj)


LEGACY_HOLE.opener = _wizard_page


def make(sketch, spec, label="Hole"):
    """The legacy hole on sketch from the Type tab's choices (keys legacy_*)."""
    body = None
    for parent in sketch.InList:
        if parent.TypeId == "PartDesign::Body":
            body = parent
    if body is None:
        return None
    obj = body.newObject(LEGACY_HOLE.type, LEGACY_HOLE.internal)
    sf.Feature(obj, LEGACY_HOLE)
    if App.GuiUp and sketch.ViewObject is not None:
        sf.View(obj.ViewObject)
    obj.Label = label
    obj.Positions = sketch
    return configure(obj, spec)


def configure(obj, spec):
    # Loading and recomputing an older file keeps its original section.
    # Adoption on Hole Wizard edits is part of the same undo transaction.
    obj.ExactSection = obj.Mouth = True
    obj.HoleType = spec.get("legacy_type") if spec.get("legacy_type") in TYPES else "Simple"
    obj.Diameter = float(spec.get("legacy_dia") or 10.0)
    obj.HeadDiameter = float(spec.get("legacy_head_dia") or 16.0)
    obj.HeadDepth = float(spec.get("legacy_head_depth") or 5.0)
    obj.HeadAngle = float(spec.get("legacy_angle") or 90.0)
    obj.TaperAngle = float(spec.get("legacy_taper") or 5.0)
    obj.ThroughAll = spec.get("end") == "Through All"
    obj.Depth = max(float(spec.get("depth") or 20.0), 0.01)
    return obj


SIMPLE = "SWStyle_SimpleHole"


def simple_hole():
    """SolidWorks' Insert > Features > Simple Hole: a plain round hole on a flat face. Here the Hole
    Specification opens on Legacy Hole, type Simple (diameter and end condition), on the face
    picked first or waiting for one."""
    import FreeCADGui as Gui
    from . import holespec, holewizard, sketchstart
    if App.ActiveDocument is None or Gui.Control.activeDialog():
        return None
    face = None
    for sel in Gui.Selection.getSelectionEx():
        subs = [s for s in sel.SubElementNames if s.startswith("Face")]
        if subs and holewizard.placeable(sel.Object, subs[-1]):
            face = (sel.Object, subs[-1])
    body = sketchstart._body()
    if body is None:
        return None
    Gui.Selection.clearSelection()
    panel = holespec.show(body, face, holewizard.start_on_face)
    try:
        panel._set_kind(holespec.LEGACY)
        panel.legacy_type.setCurrentText("Simple")
        panel._changed("legacy")
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Simple Hole: %s\n" % error)
    return panel


class _SimpleHole:
    def GetResources(self):
        return {"MenuText": "Simple Hole", "ToolTip": "A plain round hole on a flat face", "Pixmap": "PartDesign_Hole"}

    def IsActive(self):
        import FreeCADGui as Gui
        return App.ActiveDocument is not None and not Gui.Control.activeDialog()

    def Activated(self):
        simple_hole()


def register():
    sf.register(LEGACY_HOLE)
    try:
        import FreeCADGui as Gui
        if SIMPLE not in Gui.listCommands():
            Gui.addCommand(SIMPLE, _SimpleHole())
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Simple Hole command: %s\n" % error)
