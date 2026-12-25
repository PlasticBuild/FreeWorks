# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketch options laid out like SolidWorks' System Options > Sketch and > Relations/Snaps.

Two pages in the Sketcher group of FreeCAD's Preferences (the Options button), plus a checkable
Automatic Relations command like SolidWorks' Tools > Sketch Settings > Automatic Relations. The pages
only read and write FreeCAD parameters: the sketcher watches the snap and automatic-relation
parameters, so a change applies to a sketch that is already open, and it reads the others each time
it uses them.
"""
import copy

import FreeCAD as App
import FreeCADGui as Gui
from PySide import QtWidgets

PREFERENCES = "User parameter:BaseApp/Preferences/"
SKETCHER = "Mod/Sketcher"
GENERAL = "Mod/Sketcher/General"
SNAP = "Mod/Sketcher/Snap"
GROUP = "Sketcher"   # FreeCAD's own group, so the pages sit next to its sketcher pages


def _param(path):
    return App.ParamGet(PREFERENCES + path)


class Setting:
    """One parameter. Only a value changed on the page is written: FreeCAD's own pages show some of
    the same parameters, and a page saved after theirs must not undo a change made there."""

    def __init__(self, path, key, default, text, tip="", needs=None, indent=False):
        self.path, self.key, self.default, self.text, self.tip = path, key, default, text, tip
        self.needs = needs   # key of the checkbox that must be on for this one to apply
        self.indent = indent

    def tag(self, widget):
        # FreeCAD's Reset button removes the parameters named by these two properties
        widget.setProperty("prefPath", self.path)
        widget.setProperty("prefEntry", self.key)
        widget.setToolTip(self.tip)

    def changed(self):
        return self.value() != self.loaded


class Bool(Setting):
    def widget(self):
        self.box = QtWidgets.QCheckBox(self.text)
        self.tag(self.box)
        if not self.indent:
            return self.box
        row = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(row)
        lay.setContentsMargins(20, 0, 0, 0)
        lay.addWidget(self.box)
        return row

    def value(self):
        return self.box.isChecked()

    def load(self):
        self.box.setChecked(_param(self.path).GetBool(self.key, self.default))
        self.loaded = self.value()

    def save(self):
        # FreeCAD's own widget for the same parameter, if any, follows the write by itself
        if self.changed():
            _param(self.path).SetBool(self.key, self.value())
            self.loaded = self.value()


class Number(Setting):
    """An integer (pixels) or a float (degrees), with its unit after the box."""

    def __init__(self, path, key, default, text, unit, low, high, decimals=0, tip="", needs=None):
        super().__init__(path, key, default, text, tip, needs)
        self.unit, self.low, self.high, self.decimals = unit, low, high, decimals

    def widget(self):
        if self.decimals:
            self.box = QtWidgets.QDoubleSpinBox()
            self.box.setDecimals(self.decimals)
        else:
            self.box = QtWidgets.QSpinBox()
        self.box.setRange(self.low, self.high)
        self.box.setSuffix(" " + self.unit)
        self.tag(self.box)
        row = QtWidgets.QWidget()
        lay = QtWidgets.QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        self.label = QtWidgets.QLabel(self.text)
        self.label.setToolTip(self.tip)
        self.label.setBuddy(self.box)
        lay.addWidget(self.label)
        lay.addWidget(self.box)
        lay.addStretch(1)
        return row

    def value(self):
        return self.box.value()

    def load(self):
        grp = _param(self.path)
        if self.decimals:
            self.box.setValue(grp.GetFloat(self.key, self.default))
        else:
            self.box.setValue(grp.GetInt(self.key, self.default))
        self.loaded = self.value()

    def save(self):
        if not self.changed():
            return
        if self.decimals:
            _param(self.path).SetFloat(self.key, self.value())
        else:
            _param(self.path).SetInt(self.key, self.value())
        self.loaded = self.value()


# Each page: (title, [(section heading or None, [settings])]), in SolidWorks' order.
RELATIONS_SNAPS = ("Relations/Snaps", [
    (None, [
        Bool(SNAP, "Snap", True, "Enable snapping",
             "Snap the pointer to sketch points, edges and inference lines while a sketch tool runs"),
        Bool(SNAP, "SnapToModel", True, "Snap to model geometry",
             "Also snap to edges and corners of the part; they become reference geometry",
             needs="Snap"),
        Bool(GENERAL, "AutoConstraints", True, "Automatic relations",
             "Add relations (Coincident, Horizontal, Tangent...) while drawing. Hold Ctrl to leave "
             "them out for one click"),
        Bool(SNAP, "FwCtrlSuppressesAllRelations", True, "Ctrl leaves out relations in every tool",
             "Holding Ctrl also leaves out the relations a tool adds by itself: a line start on an "
             "existing end point, a centerpoint arc end level with its center (also left out with "
             "Automatic relations off), a tangent arc's Tangent when Ctrl is held at its end click. "
             "A rectangle's own sides stay"),
        Bool(SNAP, "FwAutoOffBareRectangle", True, "Rectangles add no relations of their own with Automatic relations off",
             "With Automatic relations off, a rectangle or parallelogram is placed with no Horizontal, "
             "Vertical, Parallel, Perpendicular or Equal on its sides. The corners still join"),
        Bool(SNAP, "FwAutoOffBareCenterPoint", True, "Center Rectangle's center point stays free with Automatic relations off",
             "With Automatic relations off the center point gets no relation to the construction diagonals. "
             "Off: it stays on them"),
        Bool(SNAP, "FwTangentArcAutomatic", True, "Tangent arc's tangency is an automatic relation",
             "Holding Ctrl at the tangent arc's end click leaves out its Tangent; the arc still starts "
             "at the end point", needs="FwCtrlSuppressesAllRelations", indent=True),
        Bool(SNAP, "FwQuadrantKeepsCenter", True, "Quadrant start keeps the relation to the center",
             "A line leaving a circle's quadrant along the circle gets Tangent and keeps Vertical "
             "(Horizontal) to the circle's center, in place of the line's own Horizontal (Vertical)",
             needs="AutoConstraints", indent=True),
        Bool(SNAP, "FwNormalLineThroughCenter", True, "Line along an arc's radius passes through its center",
             "A line leaving an arc's end along the arc's radius gets the arc's center On the line",
             needs="AutoConstraints", indent=True),
        Bool(SNAP, "FwIntersectionOnAxisLine", True, "Crossing with a line on an axis keeps both relations",
             "An end placed where a curve crosses a sketch line lying on the X or Y axis is On both: the "
             "crossing curve and that line", needs="AutoConstraints", indent=True),
        Bool(SNAP, "FwPartialEllipseEnds", True, "Partial ellipse ends join what they are clicked on",
             "The start and the end of a partial ellipse get Coincident on a point, On a line or curve, and "
             "Midpoint on a line's middle, as an arc's ends do", needs="AutoConstraints", indent=True),
        Bool(SNAP, "FwQuickSnapWhenSnapOff", True, "Quick Snaps work with Enable snapping cleared",
             "A Quick Snap snaps for the next entity even when Enable snapping is cleared. "
             "Off: with snapping cleared a Quick Snap does nothing"),
        Bool(SNAP, "FwQuickSnaps3DQuadrant", True, "3D sketch Quick Snaps offer Quadrant",
             "In a 3D sketch, the Quick Snaps menu has Quadrant Snap: over a circle or arc of the sketch or the "
             "model, the point goes to its nearest quadrant point"),
        Bool(SNAP, "FwQuickSnaps3DIntersection", False, "3D sketch Quick Snaps offer Intersection",
             "In a 3D sketch, the Quick Snaps menu has Intersection Snap: the point goes to where two lines, "
             "circles or arcs of the sketch meet in space, and is On both"),
        Bool(SNAP, "FwQuickSnaps3DTanPerpPar", True, "3D sketch Quick Snaps offer Tangent, Perpendicular, Parallel",
             "In a 3D sketch, the Quick Snaps menu has Tangent, Perpendicular and Parallel Snap for the line being "
             "drawn: tangent to a circle or arc, perpendicular onto a line, or parallel to a line passed over"),
        Bool(SNAP, "FwQuickSnaps3DAngle", True, "3D sketch Quick Snaps offer Angle",
             "In a 3D sketch, the Quick Snaps menu has Angle Snap: the line being drawn turns in steps of the "
             "snap angle on the sketch plane in use. Snap only: no relation is added"),
        Bool(SNAP, "FwQuickSnaps3DLength", True, "3D sketch Quick Snaps offer Length",
             "In a 3D sketch, the Quick Snaps menu has Length Snap: the line being drawn keeps the pointer's "
             "direction and its length goes in steps of the grid spacing. Snap only: no relation is added"),
        Bool(SNAP, "FwSnap3DOnSpline", True, "3D sketch points snap onto splines",
             "In a 3D sketch, a point placed on one of the sketch's splines lands on it and gets Coincident, "
             "and stays on it when the spline's points move"),
        Bool(SNAP, "FwSnap3DArcMidpoint", True, "3D sketch points snap to arc midpoints",
             "In a 3D sketch, a point placed at the middle of one of the sketch's arcs lands there and gets "
             "Midpoint (also with the Midpoint Quick Snap)"),
        Bool(SNAP, "FwQuickSnaps3DModel", True, "3D sketch Quick Snaps snap to the model",
             "In a 3D sketch, Point, Midpoint, Center Point and Nearest Quick Snaps also work on model edges "
             "(end, middle, circle centre, on the edge), not only on the sketch's own entities"),
        Bool(SNAP, "FwSnapModelCurves", True, "Snap to model ellipse and spline edges",
             "Sketching on or parallel to a model face, its ellipse, elliptical arc and spline edges are snap "
             "targets too (end points, on the edge), like its lines, circles and arcs"),
        Bool(SNAP, "FwDragAltNoRelations", False, "Alt while dragging a point adds no relations",
             "Hold Alt while dragging a sketch point: it goes where the pointer is, with no snap and no relation, "
             "as with Ctrl"),
        Bool(SNAP, "FwInferenceLinesSW2024", True, "Inference lines across the whole view",
             "The candidate line through the point solid pale yellow and the relation in use dotted grey, "
             "both across the whole view; the line being drawn in the sketch blue", needs="Snap"),
    ]),
    ("Sketch snaps", [
        # SolidWorks' list, in its order
        Bool(SNAP, "SnapToEndPoints", True, "End points and sketch points", needs="Snap"),
        Bool(SNAP, "SnapToCenterPoints", True, "Center Points", needs="Snap"),
        Bool(SNAP, "SnapToMidpoints", True, "Mid-points", needs="Snap"),
        Bool(SNAP, "SnapToQuadrants", True, "Quadrant Points", needs="Snap"),
        Bool(SNAP, "SnapToIntersections", True, "Intersections", needs="Snap"),
        Bool(SNAP, "SnapToNearest", True, "Nearest", "Snap onto the curve under the pointer", needs="Snap"),
        Bool(SNAP, "SnapToTangent", True, "Tangent", "Tangent points on arcs and circles from the line's start",
             needs="Snap"),
        Bool(SNAP, "FwTangentSnapCurves", True, "Tangent on ellipses and splines",
             "Tangent also snaps to tangent points on ellipses, elliptical arcs, parabolas, hyperbolas and "
             "splines; a line ending there on an ellipse or conic gets Tangent", needs="SnapToTangent", indent=True),
        Bool(SNAP, "FwThreePointArcTangent", True, "Tangent for 3 Point Arcs",
             "A 3 Point Arc with an end on the end of a line or arc snaps tangent to it when the pointer comes "
             "near that arc, and gets Tangent there", needs="SnapToTangent", indent=True),
        Bool(SNAP, "SnapToPerpendicular", True, "Perpendicular",
             "Perpendicular points and dotted lines square to a line the pointer passed over", needs="Snap"),
        Bool(SNAP, "SnapToParallel", True, "Parallel",
             "Dotted lines parallel to a line the pointer passed over", needs="Snap"),
        Bool(SNAP, "FwQuickParallelLevelLines", True, "Parallel/Perpendicular also to level lines",
             "With Horizontal/vertical lines off (the Parallel or Perpendicular Quick Snap), a line along or "
             "across a horizontal or vertical line the pointer passed over still snaps (and gets Horizontal "
             "or Vertical)", needs="Snap", indent=True),
        Bool(SNAP, "SnapToHVLines", True, "Horizontal/vertical lines",
             "Lines snap level or upright and get the Horizontal or Vertical relation", needs="Snap"),
        Bool(SNAP, "SnapToAlignments", True, "Horizontal/vertical to points",
             "Dotted lines level with, or straight above or below, other points", needs="Snap"),
        Bool(SNAP, "SnapToLength", True, "Length",
             "Hold Shift while drawing to round a line's length to the grid step", needs="Snap"),
        Bool(SNAP, "SnapToGrid", False, "Grid", needs="Snap"),
        Bool(SNAP, "SnapToGridWhenShown", True, "Snap only when grid is displayed", needs="SnapToGrid", indent=True),
        Bool(SNAP, "SnapToAngle", True, "Angle",
             "Lines snap to multiples of the snap angle from the X axis or from the line being "
             "continued. Snap only: no relation is added", needs="Snap"),
        Bool(SNAP, "SnapToExtensions", True, "Extensions of lines", needs="Snap"),
        Bool(SNAP, "ExtensionAddsRelation", False, "Extensions add a relation",
             "A point placed on the extension of a line gets a point-on-line (Coincident) relation",
             needs="SnapToExtensions", indent=True),
    ]),
    ("Angle and distance", [
        Number(SNAP, "SnapAngle", 45.0, "Snap angle", "°", 0.01, 90.0, 2, needs="SnapToAngle"),
        Number(SNAP, "AxisBandAngle", 0.5, "Horizontal/vertical within", "°", 0.1, 15.0, 1,
               "How close to level or upright a line must be to snap there and get the relation"),
        Number(SNAP, "SnapRadius", 5, "Snap distance", "pixels", 1, 50,
               tip="How close the pointer must come to a point or an edge", needs="Snap"),
    ]),
])

SKETCH = ("Sketch", [
    ("Dimensions", [
        Bool(SKETCHER, "ShowDialogOnDistanceConstraint", True, "Input dimension value",
             "Open the value box when a dimension is placed"),
        Bool(SKETCHER, "KeepDimensionOnCancel", True,
             "Keep a new dimension when its value box is canceled",
             "It keeps the measured size. Off: Cancel removes the dimension",
             needs="ShowDialogOnDistanceConstraint", indent=True),
    ]),
    ("Over defining dimensions", [
        Bool(SKETCHER, "PromptDrivenState", True, "Prompt to set driven state",
             "A dimension that would over-define the sketch asks \"Make Dimension Driven?\" when it "
             "is placed"),
        Bool(SKETCHER, "DrivenWhenOverDefining", True, "Set driven by default",
             "A dimension that would over-define the sketch is added as a driven (reference) "
             "dimension; with the prompt on, the box offers driven first. Off: it is added as "
             "driving and the sketch shows the conflict"),
    ]),
    ("Drawing", [
        Bool(SKETCHER, "ClickDragDrawing", True, "Draw with press, drag and release",
             "A line, rectangle, circle or arc in one press, drag and release, as well as with two "
             "clicks"),
        Bool(SKETCHER, "ContinuousCreationMode", True, "Sketch tools stay active after drawing"),
        Bool(SKETCHER, "EscapeEndsTool", True, "Esc ends the sketch tool",
             "Off: the first Esc only cancels what is being drawn"),
        Bool(SKETCHER, "LeaveSketchWithEscape", False, "Esc with no tool running leaves the sketch",
             "Off: Esc ends the tool and clears the selection, and you stay in the "
             "sketch (leave it with the confirmation corner or Exit Sketch)"),
        Bool(GENERAL, "AvoidRedundantAutoconstraints", True,
             "Leave out automatic relations that would over-define the sketch"),
        Bool(GENERAL, "OnScreenNumericInput", False,
             "Enable on-screen numeric input on entity creation",
             "Type a line's length while drawing it: Enter ends the line at that length, keeps it "
             "as a dimension and the next line goes on"),
        Bool(GENERAL, "CenterRectangleDiagonals", True,
             "Center Rectangle adds construction lines from corners",
             "Two construction diagonals, the center point where they cross"),
        Bool(GENERAL, "FwCenterRectOnDiagonals", True,
             "Center Rectangle: center point Coincident with both diagonals",
             "The center point gets a Coincident with each construction diagonal. "
             "Off: it sits at the Midpoint of one diagonal"),
        Bool(GENERAL, "FwEllipseAxisEndCoincident", True,
             "Ellipse: an axis end placed on a point stays at that point",
             "Placing an ellipse's first axis end on an existing point makes the point Coincident with the "
             "axis end, so it stays there when the ellipse moves. Off: the point lies on the ellipse and can slide along it"),
        Bool(GENERAL, "FwSlotAlignCenterline", True,
             "Slots: Horizontal or Vertical goes on the centerline",
             "A straight slot drawn level or upright gets its Horizontal or Vertical on the construction "
             "centerline. Off: on a side line"),
        Bool(GENERAL, "LineContextMenu", True,
             "Right-click in the Line tool shows its menu",
             "Select, End Chain and Switch to Arc. Off: a right-click ends the chain"),
        Bool(GENERAL, "FwFilletConstrainedCorners", True,
             "Sketch Fillet keeps only constrained corners",
             "Keep constrained corners leaves a corner point only where the corner has dimensions or "
             "relations; cleared, a corner with dimensions or relations asks before they are deleted"),
        Bool(GENERAL, "FwFilletSwRows", True,
             "Relations list shows a sketch fillet's Radius and no kept corner",
             "Display/Delete Relations lists a fillet's two Tangents and its Radius, and no relations for the "
             "corner that is kept. Off: the Radius is a dimension only and the kept corner's relations are listed"),
        Bool(GENERAL, "FwSlotSwRows", True,
             "Relations list leaves out a slot's own relations",
             "Only the relations that place a slot are listed (Horizontal on its centerline, its center on the "
             "origin). Off: the Tangent, Equal, Concentric and Midpoint relations that shape it are listed too"),
        Bool(GENERAL, "FwPolygonSwRows", True,
             "Relations list shows a polygon in two rows",
             "One Tangent (Coincident with a circumscribed circle) and one Patterned; deleting the Tangent frees the "
             "construction circle and the polygon stays regular. Off: a Tangent for every side"),
        Bool(GENERAL, "FwPatternSwRows", True,
             "Relations list shows a sketch pattern as one Patterned",
             "The copies of a Linear or Circular Sketch Pattern are tied to the original by one Patterned relation; "
             "right-click it for Edit Pattern. Off: an Equal, Tangent or Parallel for every entity of every copy"),
        Bool(GENERAL, "FwSketchOverPart", True,
             "Draw the open sketch over the part",
             "The sketch being edited shows through the part, with its dimensions, and a Section View does not cut it. "
             "Off: what lies inside or behind the part is hidden"),
        Bool(GENERAL, "FwSketchLinesOnly", True,
             "A closed sketch shows its lines only",
             "Its areas are not filled, and a click there picks the face behind the sketch. Off: they are filled and "
             "take the click"),
        Bool(GENERAL, "FwFilletEqualChain", True,
             "Sketch Fillet ties each fillet Equal to the one before",
             "Filleting several corners at once makes each fillet Equal to the previous one (Equal1 to Equal2, "
             "Equal2 to Equal3). Off: every fillet is Equal to the first"),
        Bool(GENERAL, "FwNoCurvePerpendicular", True,
             "Perpendicular relates two lines only",
             "A line ending on a circle or arc along its radius gets the center On the line instead of a "
             "Perpendicular to the curve. Off: it gets Perpendicular"),
        Bool(GENERAL, "FwOffsetEndsHidden", True,
             "Offset Entities adds no lines at the ends of an open chain",
             "The lines that hold the open ends of an offset square are not drawn. Off: they are construction lines"),
        Bool(GENERAL, "FwSketch3DCtrlClickPlane", True,
             "3D sketch: Ctrl+click a plane to sketch on it",
             "With a 3D sketch tool running, Ctrl+click on a plane, a flat face or a coordinate system draws on it "
             "from then on. Off: Ctrl+click places a point there"),
        Bool(GENERAL, "FwMirrorOnLineKept", True,
             "Mirror Entities takes points, keeps entities on the mirror line single",
             "Sketch points can be picked to mirror. A point or line lying on the mirror line is its own "
             "mirror image: it is not doubled (nor removed with Copy cleared)"),
        Bool(GENERAL, "FwCircularPatternRigid", True,
             "Circular Sketch Pattern copies turn with the seed",
             "Each instance is the seed turned by the spacing angle: dragging the seed or a copy keeps "
             "every copy's turn, instead of letting a copy line swing about its own spoke"),
        Bool(GENERAL, "FwLinearPatternRigid", True,
             "Linear Sketch Pattern copies move with the seed",
             "Every copy is the seed moved by the spacing, whatever is patterned: several shapes at once, arcs and "
             "ellipses too. Off: only the copies of the first shape are held in place"),
        Bool(GENERAL, "FwPatternSplinePoints", True,
             "The copies of a patterned spline follow all of its points",
             "Off: only the two ends of each copy are held, and its shape stays as it was when it was made"),
        Bool(GENERAL, "FwMoveKeepFollows", True,
             "Move and Rotate Entities with Keep relations: the rest of the sketch follows",
             "The moved or rotated entities go exactly where they are sent; entities tied to them by a kept "
             "relation or dimension (On, Tangent, Parallel...) follow, instead of the solver meeting them halfway. "
             "A fixed entity never moves"),
        Bool(GENERAL, "FwSolveMoveLeast", True,
             "Move only the newest geometry when a relation or dimension is applied",
             "A dimension edit or an added relation moves the most recently drawn entities and leaves the older "
             "ones where they are"),
        Bool(GENERAL, "FwRelationsHideExisting", False,
             "Add Relations leaves out relations the selection already has",
             "A relation the picked entities already have among themselves (two lines already Parallel, a line "
             "already Horizontal) is listed under Existing Relations and not offered again under Add Relations"),
        Bool(GENERAL, "FwRelationsModelFaces", False,
             "Add Relations takes planar model faces",
             "A planar part face standing upright to the sketch, picked with sketch entities, is related as the line "
             "the sketch sees it as: Coincident for a point, Collinear, Parallel or Perpendicular for a line"),
        Bool(GENERAL, "FwRelationsOneRow", True,
             "Coradial and Symmetric as one relation",
             "Display/Delete Relations lists Coradial on two arcs, and Symmetric on two lines and a centerline, as one "
             "relation each."),
        Bool(GENERAL, "FwTrimKeepCollinear", True,
             "Trim keeps the pieces of a line Collinear",
             "A line trimmed in its middle leaves two pieces related Collinear, as the arcs of a trimmed circle "
             "stay Coradial"),
        Bool(GENERAL, "FwTrimCornerArcs", True,
             "Trim Corner takes arcs",
             "Corner in Trim Entities extends or trims a line and an arc, or two arcs, to where they meet, "
             "not only two lines"),
        Bool(GENERAL, "FwSplitLineSafe", True,
             "Split Entities splits lines without FreeCAD's split",
             "A line is split without FreeCAD's split, which closes FreeCAD on a line that has an Angle"),
        Bool(GENERAL, "FwSplitClosedTie", True,
             "Split Entities ties a split circle at both split points",
             "A circle split at two points becomes two arcs joined at both points (FreeCAD left them free at "
             "the first one, and could not split some circles at all)"),
        Bool(GENERAL, "FwSplitCircleDeleteJoins", _param(GENERAL).GetBool("FwSplitPointDeleteJoins", True),
             "Deleting a split point restores the circle",
             "Combine two complementary arcs when their split points have no extra relations"),
        Bool(GENERAL, "FwSplitPointDeleteJoins", True,
             "Deleting a split point combines lines and open arcs",
             "Combine two collinear segments or two arcs of an open curve at the selected point"),
        Bool(GENERAL, "FwJogLineDrag", False,
             "Jog Line: click, move the pointer, click",
             "Jog Line starts where the line is clicked; the pointer sets the jog's width and depth (previewed) "
             "and a second click places it. Off: a click centres a jog of the page's width and depth"),
        Bool(GENERAL, "FwTangentArcCurveEnds", True,
             "Tangent Arc starts from spline and ellipse ends",
             "Tangent Arc also starts from the end of a spline or of an elliptical, parabolic or hyperbolic arc, "
             "tangent to it, and gets Tangent there"),
        Bool(GENERAL, "FwVirtualSharpArcs", True,
             "Virtual sharps between lines and arcs",
             "With a line and an arc, or two arcs, picked, Point adds a virtual sharp where they would meet if they "
             "ran on (the arcs round their circles), not only between two lines"),
        Bool(GENERAL, "FwConstructionNeedsPick", True,
             "Construction Geometry with nothing picked says what to do first",
             "Construction Geometry clicked in a sketch with nothing picked tells you to pick the entities first "
             "(it switched a hidden mode the sketch tools do not use, so nothing happened)"),
    ]),
])


# Options that only work with a sketch patch in the running FreeCAD (native.py); stock FreeCAD
# leaves them off the pages
NEEDS_PATCH = {
    "SnapToModel": "snap_points", "SnapToMidpoints": "snap_points", "SnapToQuadrants": "snap_points",
    "SnapToIntersections": "snap_points", "SnapRadius": "snap_points",
    "SnapToParallels": "inference_lines", "SnapToAlignments": "inference_lines",
    "SnapToExtensions": "inference_lines", "ExtensionAddsRelation": "inference_lines",
    "AxisBandAngle": "inference_lines",
    "SnapToLength": "length_snap",
    "PromptDrivenState": "driven_prompt",
    "DrivenWhenOverDefining": "drag_relations", "KeepDimensionOnCancel": "drag_relations",
    "ClickDragDrawing": "click_drag",
    "EscapeEndsTool": "escape_ends_tool",
    "OnScreenNumericInput": "numeric_input",
    "CenterRectangleDiagonals": "center_diagonals",
    "LineContextMenu": "line_menu",
}


def _tool_menu_owns_right_click():
    """True when the look's sketch-tool menu is installed and on (Mod/FreeWorks SketchToolMenu)."""
    try:
        from . import sketchtoolmenu
        return bool(sketchtoolmenu.enabled())
    except Exception:
        return False


def available(setting):
    """False for an option the running FreeCAD's Sketcher cannot honour."""
    if setting.key == "LineContextMenu" and _tool_menu_owns_right_click():
        return False    # the look's sketch-tool menu has the right-click
    feature = NEEDS_PATCH.get(setting.key)
    if feature is None:
        return True
    try:
        from . import native
        return native.has(feature)
    except Exception:
        return True


class Page:
    """A page for Gui.addPreferencePage, which takes the class and makes one for each dialog."""

    PAGE = None

    def __init__(self):
        title, sections = self.PAGE
        self.form = QtWidgets.QWidget()
        self.form.setWindowTitle(title)
        self.settings = []
        lay = QtWidgets.QVBoxLayout(self.form)
        for heading, settings in sections:
            settings = [s for s in settings if available(s)]
            if not settings:
                continue
            if heading:
                box = QtWidgets.QGroupBox(heading)
                inner = QtWidgets.QVBoxLayout(box)
                lay.addWidget(box)
            else:
                inner = lay
            for setting in settings:
                setting = copy.copy(setting)   # each dialog gets its own widgets
                setting.row = setting.widget()
                inner.addWidget(setting.row)
                self.settings.append(setting)
        lay.addStretch(1)
        self.boxes = {s.key: s.box for s in self.settings if isinstance(s, Bool)}
        for box in self.boxes.values():
            box.toggled.connect(self.update_enabled)

    def update_enabled(self):
        """Greys out an option while one it needs is off, like SolidWorks' snap list."""
        for setting in self.settings:
            on, key = True, setting.needs
            while on and key in self.boxes:
                on = self.boxes[key].isChecked()
                key = next((s.needs for s in self.settings if s.key == key), None)
            setting.row.setEnabled(on)

    def loadSettings(self):
        try:
            _sw_snaps_on()
        except Exception:
            pass
        for setting in self.settings:
            setting.load()
        self.update_enabled()

    def saveSettings(self):
        for setting in self.settings:
            setting.save()


class SketchPage(Page):
    PAGE = SKETCH


class RelationsSnapsPage(Page):
    PAGE = RELATIONS_SNAPS


def _sketch_in_edit():
    doc = Gui.ActiveDocument
    vp = doc.getInEdit() if doc else None
    return vp if vp is not None and hasattr(vp, "Autoconstraints") else None


class AutomaticRelationsCommand:
    """Tools > Sketch Settings > Automatic Relations: on or off for every sketch, and at once for
    the sketch being edited."""

    def GetResources(self):
        return {
            "MenuText": "Automatic Relations",
            "ToolTip": "Ties new sketch entities together as you draw",
            "Checkable": _param(GENERAL).GetBool("AutoConstraints", True),
            # Without it FreeCAD greys the command out while the sketch's task panel is open
            "CmdType": "ForEdit",
        }

    def Activated(self, checked):
        on = bool(checked)
        _param(GENERAL).SetBool("AutoConstraints", on)
        vp = _sketch_in_edit()
        if vp is not None:
            vp.Autoconstraints = on

    def IsActive(self):
        # Follow changes made elsewhere: the Options page, the sketcher's task panel
        vp = _sketch_in_edit()
        on = vp.Autoconstraints if vp is not None else _param(GENERAL).GetBool("AutoConstraints", True)
        try:
            actions = Gui.Command.get("SWStyle_AutomaticRelations").getAction()
        except Exception:
            actions = []
        for action in actions:
            if action.isChecked() != on:
                blocked = action.blockSignals(True)
                action.setChecked(on)
                action.blockSignals(blocked)
        return App.ActiveDocument is not None     # SolidWorks greys it with no document open


ESCAPE_MOVED = "EscapeStaysInSketchSet"   # in the look's own group: the move below is done


BAND_SET = "AxisBandSolidWorksSet"


def _band_once():
    """SolidWorks snaps a line level or upright only within about 1.5 pixels (PC recheck 11-11:
    1 px low over 186 px got Horizontal, 2 px did not). The earlier default was 1.5 degrees: a
    stored 1.5 goes to 0.5 once. After that, the value is the user's."""
    from . import paths
    own = paths.params()
    if own.GetBool(BAND_SET, False):
        return
    p = _param("Mod/Sketcher/Snap")
    if abs(p.GetFloat("AxisBandAngle", 0.5) - 1.5) < 1e-9:
        p.SetFloat("AxisBandAngle", 0.5)
    own.SetBool(BAND_SET, True)


def _escape_leaves_sketch_once():
    """Esc with no tool running keeps you in the sketch, as in SolidWorks (PC sketch verify 11-08:
    the second Esc left the sketch). An earlier version set FreeCAD's LeaveSketchWithEscape on: set
    it off once. After that, the box is the user's."""
    from . import paths
    own = paths.params()
    if own.GetBool(ESCAPE_MOVED, False):
        return
    _param(SKETCHER).SetBool("LeaveSketchWithEscape", False)
    own.SetBool(ESCAPE_MOVED, True)


DIAGONALS_SET = "CenterRectangleDiagonalsSet"   # in the look's own group


def _center_diagonals_once():
    """SolidWorks' Center Rectangle draws its construction diagonals by default; the Sketcher's own
    default is off (stock FreeCAD draws none). Set it on once; after that the box is the user's."""
    from . import paths
    own = paths.params()
    if own.GetBool(DIAGONALS_SET, False):
        return
    _param(GENERAL).SetBool("CenterRectangleDiagonals", True)
    own.SetBool(DIAGONALS_SET, True)


LINE_MENU_SET = "LineContextMenuSet"   # in the look's own group


def _line_menu_once():
    """SolidWorks opens a menu on a right-click in the Line tool; the Sketcher's own default ends
    the chain. Set it on once; after that the box is the user's."""
    from . import paths
    own = paths.params()
    if own.GetBool(LINE_MENU_SET, False):
        return
    _param(GENERAL).SetBool("LineContextMenu", True)
    own.SetBool(LINE_MENU_SET, True)


LOOK29_SET = "SolidWorksSketchLookSet"   # in the look's own group


def _sketch_look_once():
    """Package 29, SolidWorks' sketch look: green square relation glyphs, a just-drawn
    rectangle stays picked, dash-dot construction lines. The Sketcher's own defaults are FreeCAD's;
    set them once, after that they are the user's."""
    from . import paths
    own = paths.params()
    if own.GetBool(LOOK29_SET, False):
        return
    _param(GENERAL).SetBool("SolidWorksGlyphs", True)
    _param(GENERAL).SetBool("SelectNewRectangle", True)
    _param("Mod/Sketcher/View").SetInt("ConstructionPattern", 0xFFCC)   # long dash, dot
    # picked sketch lines light blue (picked faces keep the look's SelectionColor)
    _param("View").SetUnsigned("SketchSelectionColor", 0x53A9FFFF)
    own.SetBool(LOOK29_SET, True)


POLYGON31_SET = "SolidWorksPolygonSet"   # in the look's own group


def _polygon_once():
    """Package 31: SolidWorks' Polygon tool starts on "Inscribed circle" (the construction
    circle touches the sides); FreeCAD's default is the circle through the corners. Set once,
    after that it is the user's."""
    from . import paths
    own = paths.params()
    if own.GetBool(POLYGON31_SET, False):
        return
    _param(GENERAL).SetBool("PolygonInscribedCircle", True)
    own.SetBool(POLYGON31_SET, True)


# Relations/Snaps rows that match SolidWorks' snapping and automatic relations: on unless the user
# turned them off. The sketch tools read them with a False default, so the value is stored.
SW_SNAPS_ON = (
    "FwCtrlSuppressesAllRelations", "FwQuadrantKeepsCenter", "FwNormalLineThroughCenter",
    "FwIntersectionOnAxisLine", "FwPartialEllipseEnds", "FwSnapModelCurves", "FwInferenceLinesSW2024",
    "FwTangentSnapCurves", "FwThreePointArcTangent", "FwQuickParallelLevelLines",
    "FwAutoOffBareRectangle", "FwTangentArcAutomatic",   # SW GUI read 02 (G3/G5/G6, G10b)
    "FwAutoOffBareCenterPoint",   # autorel r1: SW GUI read 02 G5 (Center Rectangle, auto off: no centre relations)
    "FwQuickSnapWhenSnapOff",     # SW GUI read 04 QS-2: a Quick Snap snaps with Enable snapping cleared
    # SW GUI read 03 Q1: the 3D sketch Quick Snaps list
    "FwQuickSnaps3DQuadrant", "FwQuickSnaps3DTanPerpPar", "FwQuickSnaps3DAngle", "FwQuickSnaps3DLength",
    # 3D sketch points snap as 2D ones do: onto splines, arc midpoints and model edges. Off, Nearest, Midpoint,
    # Point and Center Point in the 3D Quick Snaps list do nothing there
    "FwSnap3DOnSpline", "FwSnap3DArcMidpoint", "FwQuickSnaps3DModel",
)
SW_GENERAL_ON = (       # Sketch page rows that match SolidWorks, same rule
    "FwRelationsOneRow",
    "FwCenterRectOnDiagonals",      # SW GUI read 02 G23
    "FwSlotAlignCenterline", "FwEllipseAxisEndCoincident",      # SW GUI read 02 G8/G25, G24
    "FwLineCloseKeepsTool",         # SW GUI read 03 T3
    "FwFilletEqualChain",           # sw-snap-02 t15, featcapr7 140 s04: Equal chain, the radius on the last fillet
    "FwFilletConstrainedCorners",   # featcapr7 140 s01/s05: a plain corner keeps no point, a related one does
    "FwNoCurvePerpendicular",       # SW GUI read 03 R1, 02 G13: no line-to-curve Perpendicular, center on the line
    "FwPolygonEditPlaced",          # SW GUI read 03 P1
    "FwPolygonSwRows",              # SW GUI read 02 G21, G21b
    "FwSketchOverPart", "FwSketchLinesOnly",        # on-screen test against SolidWorks, 0.5.5 lesson 1 (F49, F61)
    "FwPatternSwRows",              # Javelin 2023, How to Edit Sketch Patterns: one Patterned relation, Edit Pattern on it
    "FwSlotSwRows",                 # SW GUI read 02 G8, G9, G25
    "FwFilletSwRows",               # SW GUI read 02 G26, 03 F3
    "FwOffsetEndsHidden",           # featcap-sk051c OF-1: an open offset adds no joining lines
    "FwSolveMoveLeast",             # featcapr5 107, featcap-sk051c LP-1: a dimension edit keeps the start still
    "FwTrimKeepCollinear",          # featcap-sktrim051 tm1-tm3: a line trimmed in its middle
    "FwMirrorOnLineKept",           # featcap-skedit051 mo1/mo2
    "FwCircularPatternRigid",       # featcap-skedit051-r2 CP-1: every copy Patterned to the seed
    "FwLinearPatternRigid",         # the same for Linear Sketch Pattern
    "FwPatternSplinePoints",        # the same for splines
    "FwMoveKeepFollows",            # SW GUI read 04 MK-1
    "FwArcMidpointRelation",        # SW GUI read 04 SP-1
    # Smart Dimension help: Dimensions Between Concentric Circles, Locking Dimensions, Changing the Distance
    # Measured (first and second arc condition), Fit Tolerances
    "FwDimConcentricCircles", "FwDimRightClickLock", "FwDimSecondArcCondition", "FwDimFitTolerances",
    # published descriptions of the tools, not read on screen: Trim Entities, Tangent Arcs, Combining Split Entities,
    # Virtual Sharps, splines, Dynamic Mirror Entities, 3D sketch coordinate systems, Fully Define Sketch.
    # FwJogLineDrag, FwRotateFollowPointer, FwRelationsModelFaces: no source found, off until a screen read
    "FwTrimCornerArcs", "FwPowerTrimShiftExtend", "FwTangentArcCurveEnds",
    "FwSplitPointDeleteJoins", "FwVirtualSharpArcs", "FwSplineAddControls", "FwSplineCurvatureControl",
    "FwDynamicMirrorSymbols", "FwSketch3DCtrlClickPlane", "FwFullyDefineEllipses", "FwFullyDefineSplines",
    "FwPatternDeletedInstances",    # off, Edit Pattern draws a deleted instance again
    # no dead or misleading controls
    "FwConstructionNeedsPick", "FwMalformedNotSolved",
)


def _sw_snaps_on():
    """Stores True for each SW_SNAPS_ON / SW_GENERAL_ON key that has no value yet (new profile, or after the page's
    Reset). A value the user set, on or off, stays."""
    for path, keys in ((SNAP, SW_SNAPS_ON), (GENERAL, SW_GENERAL_ON)):
        grp = _param(path)
        for key in keys:
            if grp.GetBool(key, True) != grp.GetBool(key, False):   # no stored value
                grp.SetBool(key, True)


# autorel r3/r4: the four Sketch rows that autorel r1/r2 turned on (SW GUI read 02 G8/G25/G24, read 03 T3,
# sw-snap-02 t15) were off by default before. r3 dropped a stored False once, on the belief that Preferences OK
# stores every row. It does not: every published 0.5.x (v0.5.0-rc1 .. v0.5.3, 0.5.4) writes a row only when its box
# was changed on the page (Setting.save -> changed()), and FreeCAD's own dialog stores nothing for these plain
# check boxes (checked on 26.3: all pages visited + OK on 0.5.4 stores none of the four). So a stored False is
# always the user's own choice and is kept (r4); a row never touched has no stored value and _sw_snaps_on turns it
# on. The marker is still set, so a later version can tell this profile was seen.
AUTOREL_ROWS = ("FwSlotAlignCenterline", "FwEllipseAxisEndCoincident", "FwLineCloseKeepsTool", "FwFilletEqualChain")
AUTOREL_SET = "AutorelDefaultsSet"   # in the look's own group


def _autorel_once():
    from . import paths
    own = paths.params()
    if own.GetBool(AUTOREL_SET, False):
        return
    own.SetBool(AUTOREL_SET, True)


SNAP_RADIUS_RESET = "SnapRadiusReset1"   # in Mod/Sketcher/Snap: the 8 px to 5 px move is done


def _snap_radius_once():
    """SolidWorks catches points and edges within about 4-5 px, so the default snap distance went
    from 8 to 5 px. An 8 stored by the old default goes once; a value the user picked stays."""
    grp = _param(SNAP)
    if grp.GetBool(SNAP_RADIUS_RESET, False):
        return
    if grp.GetInt("SnapRadius", 0) == 8:
        grp.RemInt("SnapRadius")
    if grp.GetFloat("SnapRadius", 0.0) == 8.0:
        grp.RemFloat("SnapRadius")
    grp.SetBool(SNAP_RADIUS_RESET, True)


def register():
    """Adds the two pages and the command. Call once while FreeCAD starts."""
    try:
        _autorel_once()      # before _sw_snaps_on: a dropped old-default False is then stored True
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sketch relation defaults not moved: %s\n" % error)
    try:
        _sw_snaps_on()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: snap and relation defaults not set: %s\n" % error)
    try:
        _snap_radius_once()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: snap distance not reset: %s\n" % error)
    try:
        _polygon_once()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: polygon default not set: %s\n" % error)
    try:
        _sketch_look_once()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: sketch look settings not set: %s\n" % error)
    try:
        _escape_leaves_sketch_once()
        _band_once()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Esc setting not moved: %s\n" % error)
    try:
        _center_diagonals_once()
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Center Rectangle setting not set: %s\n" % error)
    try:
        _line_menu_once()
        if _tool_menu_owns_right_click():
            # one menu only: the look's sketch-tool menu, whose End chain needs FreeCAD's own
            # right-click to end the chain
            _param(GENERAL).SetBool("LineContextMenu", False)
    except Exception as error:
        App.Console.PrintWarning("FreeCAD: Line menu setting not set: %s\n" % error)
    Gui.addPreferencePage(SketchPage, GROUP)
    Gui.addPreferencePage(RelationsSnapsPage, GROUP)
    Gui.addCommand("SWStyle_AutomaticRelations", AutomaticRelationsCommand())
