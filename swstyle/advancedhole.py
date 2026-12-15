# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks Advanced Hole: one hole made of a stack of elements.

SolidWorks: Insert > Features > Advanced Hole. Pick the near-side face; the Near Side and Far
Side element stacks list Counterbore, Countersink, Straight, Straight Tap and Tapered elements,
each with its own diameter and depth; Positions are sketch points on the face.

The PropertyManager shows SolidWorks' Near Side and Far Side element lists: Insert Element is a
flyout of the element types, each element row is edited in Element Specification (standard,
size, diameter, end condition, depth or angle), and the Far Side check turns the far stack on.
The lists are stored as a short text, one element per line, near side first:
    Counterbore 11 6.5
    Straight 6.6 through
    Countersink 12 90
A line "far" switches to the far-side stack (those elements are cut from the other side, the
first one at the far face). Each element is: kind, diameter, then depth (mm, or "through") or
the angle for a countersink. Instead of a diameter an element can name a standard and a size, as
SolidWorks' element list does from the Hole Wizard tables (holedata.py):
    Counterbore ISO M6            the head of an M6 socket head cap screw
    Straight ISO M6 through       its Normal clearance hole
    Tap ISO M6 12                 the tap drill, 12 deep
    Countersink ANSI-Inch 1/4     an 82 degree flat head countersink
"""
import math
from copy import copy

import FreeCAD as App
import Part

from . import simplefeature as sf
from .i18n import tr
from .simplefeature import Field

V = App.Vector
KINDS = ("counterbore", "countersink", "straight", "tapered", "tap", "cone")   # longer names first
DEFAULT = "Counterbore 11 6.5\nStraight 6.6 through"
FIT_NAMES = ("Close", "Normal", "Loose")      # SolidWorks' Fit (holedata.FITS)


def parse(text):
    """([(kind, diameter, depth_or_angle)], far stack)."""
    near, far, stack = [], [], None
    stack = near
    for line in text.splitlines():
        words = line.replace(",", " ").split()
        if not words:
            continue
        head = words[0].lower()
        if head in ("far", "far:", "farside", "far-side"):
            stack = far
            continue
        if head in ("near", "near:"):
            stack = near
            continue
        kind = head if head in KINDS else \
            next((k for k in KINDS if k.startswith(head) or head.startswith(k)), None)
        if kind is None or len(words) < 2:
            raise RuntimeError("Hole element not understood: %s" % line.strip())
        standard = _standard(words[1])
        if standard is not None and len(words) > 2:
            rest = words[3:]
            fit = "Normal"
            if rest and rest[0].capitalize() in FIT_NAMES:      # SolidWorks' Fit: Close / Normal / Loose
                fit = rest[0].capitalize()
                rest = rest[1:]
            diameter, value = from_standard(kind, standard, words[2].replace("_", " "), fit)
            if rest and rest[0].lower().startswith("through"):
                amount = None
            elif rest:
                amount = float(rest[0])
            else:
                amount = value
            stack.append((kind, diameter, amount))
            continue
        diameter = float(words[1])
        if len(words) > 2 and words[2].lower().startswith("through"):
            amount = None
        else:
            amount = float(words[2]) if len(words) > 2 else (90.0 if kind == "countersink" else None)
        stack.append((kind, diameter, amount))
    return near, far


def _standard(word):
    from . import holedata
    w = word.replace("-", " ").replace("_", " ").lower()
    alias = {"inch": "ANSI Inch", "ansi inch": "ANSI Inch", "metric": "ANSI Metric", "ansi metric": "ANSI Metric"}
    if w in alias:
        return alias[w]
    return next((s for s in holedata.STANDARDS if s.lower() == w), None)


def from_standard(kind, standard, size, fit="Normal"):
    """(diameter, depth or angle) of an element from the Hole Wizard tables; fit is SolidWorks'
    Close / Normal / Loose (clearance holes, counterbores and countersinks)."""
    from . import holedata
    if kind == "counterbore":
        t = holedata.types("Counterbore", standard)[0]
        d = holedata.dims("Counterbore", standard, t, size, fit)
        return d["head_d"], d["head_depth"]
    if kind == "countersink":
        t = holedata.types("Countersink", standard)[0]
        d = holedata.dims("Countersink", standard, t, size, fit)
        return d["head_d"], d["head_angle"]
    if kind in ("tap", "tapered"):
        family = "Tapered Tap" if kind == "tapered" else "Straight Tap"
        t = holedata.types(family, standard)[0]
        d = holedata.dims(family, standard, t, size)
        return d["tap_drill"], 2 * d["major"]
    return holedata.clearance(standard, size, fit), None


def _profile(stack, through):
    """Revolve profile points (radius, depth) going down the hole, depth positive into material."""
    points = []
    depth = 0.0
    radius_above = None
    for index, (kind, diameter, amount) in enumerate(stack):
        radius = diameter / 2.0
        if kind == "countersink":
            angle = math.radians(amount or 90.0)
            below = stack[index + 1][1] / 2.0 if index + 1 < len(stack) else radius * 0.5
            drop = (radius - below) / math.tan(angle / 2.0)
            points += [(radius, depth), (below, depth + drop)]
            depth += drop
            radius_above = below
            continue
        length = through if amount is None else amount
        if kind in ("tapered", "cone") and amount is not None:
            tip = radius * 0.6
            points += [(radius, depth), (tip, depth + length)]
        else:
            if radius_above is not None and abs(radius_above - radius) > 1e-9:
                points.append((radius_above, depth))
            points += [(radius, depth), (radius, depth + length)]
        depth += length
        radius_above = radius
        if amount is None:
            break
    return points, depth


def _solid(points, top, down):
    """A solid of revolution about the axis through top along down."""
    if not points:
        return None
    outline = [V(0, 0, 0)] + [V(r, 0, d) for r, d in points] + [V(0, 0, points[-1][1])]
    clean = [outline[0]]
    for p in outline[1:]:
        if (p - clean[-1]).Length > 1e-9:
            clean.append(p)
    wire = Part.makePolygon(clean + [clean[0]])
    solid = Part.Face(wire).revolve(V(0, 0, 0), V(0, 0, 1), 360)
    solid = Part.Solid(Part.Shell(solid.Faces)) if solid.ShapeType != "Solid" else solid
    if solid.Volume < 0:
        solid.reverse()
    solid.Placement = App.Placement(top, App.Rotation(V(0, 0, 1), down))
    return solid


def _points(obj, face):
    sketch = obj.Positions
    if sketch is None:
        clicked = list(getattr(obj, "PositionPoints", []) or [])     # pkg468: Positions clicked on the face
        return [V(p) for p in clicked] or [face.CenterOfMass]
    placement = sketch.getGlobalPlacement() if hasattr(sketch, "getGlobalPlacement") else sketch.Placement
    out = []
    for index, geometry in enumerate(sketch.Geometry):
        if sketch.getConstruction(index):
            continue
        if isinstance(geometry, Part.Point):
            out.append(placement.multVec(V(geometry.X, geometry.Y, geometry.Z)))
        elif isinstance(geometry, (Part.Circle, Part.ArcOfCircle)):
            out.append(placement.multVec(geometry.Center))
    return out or [face.CenterOfMass]


def _face_tool(stack, through, origin, inward):
    """Extend only the mouth outside the stock. Depth zero is the picked face."""
    points, _ = _profile(stack, through)
    if not points:
        return None
    radius = points[0][0]
    # Keep the on-face point on a sloped wall so the diameter of a
    # countersink or taper stays exact. A straight wall needs no seam.
    start = 1 if len(points) > 1 and points[1][0] == radius else 0
    return _solid([(radius, -0.01)] + points[start:], origin, inward)


def _advanced_hole(obj, base):
    picked = sf.elements(obj, "Face")
    if not picked:
        return None, None
    face = picked[0][1]
    if not isinstance(face.Surface, Part.Plane):
        raise RuntimeError("Advanced Hole needs a flat near-side face")
    near, far = parse(obj.Elements)
    if not near and not far:
        raise RuntimeError("Add at least one hole element")
    center = face.CenterOfMass
    out = face.normalAt(*face.Surface.parameter(center))
    down = -out
    through = base.BoundBox.DiagonalLength * 2
    tools = []
    for point in _points(obj, face):
        top = point - out * out.dot(point - face.Surface.Position)    # onto the face plane
        if near:
            tools.append(_face_tool(near, through, top, down))
        if far:
            # the far face: where a line down the axis leaves the part
            line = Part.LineSegment(top, top + down * through).toShape()
            hits = line.common(base)
            exit_point = max((v.Point for v in hits.Vertexes), key=lambda p: (p - top).Length) if hits.Vertexes else top + down * through
            tools.append(_face_tool(far, through, exit_point, -down))
    tools = [t for t in tools if t is not None]
    if not tools:
        return None, None
    result = base.cut(tools, 1e-6)
    return result, Part.makeCompound(tools)


# --------------------------------------------------------------------------- element lists
TYPES = ["Counterbore", "Countersink", "Straight", "Straight Tap", "Tapered Tap"]
_WORD = {"Counterbore": "Counterbore", "Countersink": "Countersink", "Straight": "Straight",
         "Straight Tap": "Tap", "Tapered Tap": "Tapered"}
_TYPE = {"counterbore": "Counterbore", "countersink": "Countersink", "straight": "Straight",
         "tap": "Straight Tap", "tapered": "Tapered Tap", "cone": "Tapered Tap"}
_FAMILY = {"Counterbore": "Counterbore", "Countersink": "Countersink", "Straight": "Hole",
           "Straight Tap": "Straight Tap", "Tapered Tap": "Tapered Tap"}
CUSTOM = "Custom size"


def element(type_name="Straight", standard=None, size="", diameter=6.6, amount=None, fit="Normal"):
    """One row of a Near Side / Far Side list. amount: depth (None = Through All) or a countersink's angle."""
    return {"type": type_name, "standard": standard, "size": size, "diameter": float(diameter),
            "amount": amount, "fit": fit}


def has_fit(row):
    """SolidWorks shows Fit for a clearance hole, a counterbore and a countersink from a standard."""
    return bool(row.get("standard")) and row["type"] in ("Straight", "Counterbore", "Countersink")


def rows(text):
    """The Near Side and Far Side lists of an Elements text: ([element], [element])."""
    near, far = [], []
    stack = near
    for line in (text or "").splitlines():
        words = line.replace(",", " ").split()
        if not words:
            continue
        head = words[0].lower()
        if head in ("far", "far:", "farside", "far-side"):
            stack = far
            continue
        if head in ("near", "near:"):
            stack = near
            continue
        (kind, diameter, amount), = parse(line)[0]
        standard = _standard(words[1]) if len(words) > 2 else None
        size = words[2].replace("_", " ") if standard else ""
        fit = words[3].capitalize() if standard and len(words) > 3 and words[3].capitalize() in FIT_NAMES else "Normal"
        stack.append(element(_TYPE.get(kind, "Straight"), standard, size, diameter, amount, fit))
    return near, far


def _number(value):
    # Elements is the feature definition. Preserve the editor precision.
    return ("%.10f" % value).rstrip("0").rstrip(".")


def _line(row):
    word = _WORD.get(row["type"], "Straight")
    amount = row.get("amount")
    if row["type"] == "Countersink":
        tail = _number(amount if amount is not None else 90.0)
    else:
        tail = "through" if amount is None else _number(amount)
    if row.get("standard") and row.get("size"):
        fit = row.get("fit", "Normal")
        fit = (" " + fit) if fit != "Normal" and has_fit(row) else ""
        return "%s %s %s%s %s" % (word, row["standard"].replace(" ", "-"), row["size"].replace(" ", "_"), fit, tail)
    return "%s %s %s" % (word, _number(row["diameter"]), tail)


def text(near, far=()):
    """The Elements text of two lists."""
    lines = [_line(r) for r in near]
    if far:
        lines.append("far")
        lines += [_line(r) for r in far]
    return "\n".join(lines)


def sizes(type_name, standard):
    from . import holedata
    family = _FAMILY.get(type_name, "Hole")
    try:
        kinds = holedata.types(family, standard)
        if family == "Hole":
            kind = "Screw Clearances"
        else:
            kind = kinds[0] if kinds else ""
        return list(holedata.sizes(family, standard, kind))
    except Exception:
        return []


def with_size(row, standard, size):
    """The row with a standard size: its diameter and default depth / angle from the Hole Wizard tables."""
    out = dict(row)
    if not standard or not size:
        out["standard"], out["size"] = None, ""
        return out
    kind = {"Straight Tap": "tap", "Tapered Tap": "tapered"}.get(row["type"], row["type"].lower())
    diameter, value = from_standard(kind, standard, size, row.get("fit", "Normal") if has_fit(dict(row, standard=standard)) else "Normal")
    out.update(standard=standard, size=size, diameter=float(diameter))
    if row["type"] == "Countersink" or (value is not None and row.get("amount") is not None):
        out["amount"] = value
    return out


try:
    from PySide import QtCore, QtGui, QtWidgets
except ImportError:      # bench without a GUI
    QtWidgets = None


class Panel(sf.Panel):
    """SolidWorks' Advanced Hole page: Near Side and Far Side element flyout lists and the
    Element Specification of the active element, in place of the Elements text."""

    def addSelection(self, doc, name, sub, point):
        # pkg468: SolidWorks' Positions: with the Positions box active, each click on the part puts a hole
        # centre there (on the near side face's plane), as the Hole Wizard's Positions tab
        if getattr(self, "active", None) == "Positions" and point is not None and sub and \
                sub.split(".")[-1].startswith("Face"):
            p = App.Vector(*point)
            QtCore.QTimer.singleShot(0, lambda: self._alive() and self._place(p))
            return
        sf.Panel.addSelection(self, doc, name, sub, point)

    def _place(self, point):
        """The clicked hole centres are kept on the feature (no sketch object of their own: one Undo or Cancel
        takes them with the hole)."""
        import FreeCADGui as Gui
        obj = self.obj
        if "PositionPoints" not in obj.PropertiesList:
            obj.addProperty("App::PropertyVectorList", "PositionPoints", "Advanced Hole",
                            "Hole centres clicked on the near side face (Positions)")
        obj.PositionPoints = list(obj.PositionPoints) + [point]
        try:
            Gui.Selection.clearSelection()
            Gui.getMainWindow().statusBar().showMessage(tr("%d hole position(s): click for another, or OK") % len(obj.PositionPoints), 6000)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: advanced hole position: %r\n" % (error,))
        self._changed()

    def _add(self, form, field):
        # The shared specification also defines properties on the saved feature.
        display = copy(field)
        display.label = tr("Elements" if field.name == "Elements" else field.label)
        display.tip = tr(field.tip) if field.tip else ""
        super()._add(form, display)

    def __init__(self, obj):
        super().__init__(obj)
        text_box = self.widgets["Elements"]
        text_box.setVisible(False)
        layout = text_box.parentWidget().layout()
        label = layout.labelForField(text_box) if isinstance(layout, QtWidgets.QFormLayout) else None
        if label is not None:
            label.setVisible(False)
        self.near, self.far = rows(obj.Elements)
        self.side = "near"
        self.current = 0 if self.near else -1
        self.lists_ui = {}
        self._side_box(layout, "near")
        far_box = QtWidgets.QWidget()
        far_box.setWindowTitle("Far Side")
        far_layout = QtWidgets.QFormLayout(far_box)
        self.far_on = QtWidgets.QCheckBox(tr("Far Side"))
        self.far_on.setObjectName("SWAdvancedHole_FarSide")
        self.far_on.setToolTip(tr("Adds elements cut from the far side of the part"))
        self.far_on.setChecked(bool(self.far))
        self.far_on.toggled.connect(self._far_toggled)
        far_layout.addRow(self.far_on)
        self._kept_far = list(self.far)
        self._side_box(far_layout, "far")
        spec_box = QtWidgets.QWidget()
        spec_box.setWindowTitle("Element Specification")
        self._spec_box(QtWidgets.QFormLayout(spec_box))
        boxes = self.form if isinstance(self.form, list) else [self.form]
        at = next((i for i, b in enumerate(boxes) if b.windowTitle() == "Near Side"), 0) + 1
        boxes[at:at] = [far_box, spec_box]
        for box in boxes:
            box.setWindowTitle(tr(box.windowTitle()))
        self.form = boxes
        self._fill()
        try:
            from . import advfav       # advfav-050: SolidWorks' Favorite group (switch)
            advfav.install(self)
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD advancedhole.py:advfav: %s\n" % (_fw_err,))
        try:
            from . import advcallout   # advcallout-050: Hole Callout group, Customize Callout (switch)
            advcallout.install(self)
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD advancedhole.py:advcallout: %s\n" % (_fw_err,))

    # ---- the lists
    def _side_box(self, layout, side):
        lst = QtWidgets.QListWidget()
        lst.setObjectName("SWAdvancedHole_%sList" % side.title())
        lst.setToolTip(tr("Elements from the face into the part. Select one to edit it."))
        lst.setMaximumHeight(96)
        lst.setWordWrap(True)
        lst.setTextElideMode(QtCore.Qt.ElideNone)
        from . import pmlength
        # Render from the feature's exact sizes, even while another part
        # is active. The generic table converter must leave these rows alone.
        lst.setProperty(pmlength.KEEP, True)
        lst._refresh_document_units = self._refresh_element_units
        pmlength.watch_view_editor(lst)
        lst.currentRowChanged.connect(lambda row, s=side: self._pick_row(s, row))
        layout.addRow(lst)
        row = QtWidgets.QHBoxLayout()
        add = QtWidgets.QToolButton()
        add.setObjectName("SWAdvancedHole_%sInsert" % side.title())
        add.setText(tr("Insert Element"))
        add.setToolTip(tr("Insert element below active element"))
        add.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        menu = QtWidgets.QMenu(add)
        for type_name in TYPES:
            action = menu.addAction(tr(type_name))
            action.setObjectName("SWAdvancedHole_%sInsert_%s" % (side.title(), type_name.replace(" ", "")))
            action.triggered.connect(lambda checked=False, s=side, t=type_name: self.insert(s, t))
        add.setMenu(menu)
        delete = QtWidgets.QToolButton()
        delete.setObjectName("SWAdvancedHole_%sDelete" % side.title())
        delete.setText(tr("Delete Element"))
        delete.setToolTip(tr("Delete active element"))
        delete.clicked.connect(lambda checked=False, s=side: self.delete(s))
        row.addWidget(add)
        row.addWidget(delete)
        row.addStretch(1)
        holder = QtWidgets.QWidget()
        holder.setLayout(row)
        layout.addRow(holder)
        self.lists_ui[side] = (lst, add, delete, holder)

    def _stack(self, side):
        return self.near if side == "near" else self.far

    def insert(self, side, type_name):
        """Insert Element: a new element of type_name below the active element of that side."""
        if side == "far" and not self.far_on.isChecked():
            self.far_on.setChecked(True)
        stack = self._stack(side)
        before = stack[self.current] if self.side == side and 0 <= self.current < len(stack) else \
            (stack[-1] if stack else None)
        diameter = before["diameter"] * (0.6 if type_name in ("Straight", "Straight Tap") else 1.0) \
            if before else 6.6
        amount = {"Countersink": 90.0}.get(type_name, 5.0)
        if type_name in ("Straight", "Straight Tap") and side == "near" and before is not None:
            amount = None
        new = element(type_name, None, "", round(diameter, 3), amount)
        at = (self.current + 1) if self.side == side and 0 <= self.current < len(stack) else len(stack)
        stack.insert(at, new)
        self.side, self.current = side, at
        self._write()

    def delete(self, side):
        stack = self._stack(side)
        if self.side != side or not (0 <= self.current < len(stack)):
            return
        if side == "near" and len(stack) == 1:
            self.error.setText(tr("The near side keeps at least one element"))
            self.error.setVisible(True)
            return
        del stack[self.current]
        self.current = min(self.current, len(stack) - 1)
        self._write()

    def _far_toggled(self, on):
        if on:
            if not self.far:
                self.far[:] = self._kept_far or [element("Counterbore", None, "", 11.0, 5.0)]
        else:
            self._kept_far = list(self.far)
            self.far[:] = []
            if self.side == "far":
                self.side, self.current = "near", 0
        self._write()

    def _pick_row(self, side, row):
        if getattr(self, "_filling", False) or row < 0:
            return
        self.side, self.current = side, row
        self._filling = True
        try:
            other = self.lists_ui["far" if side == "near" else "near"][0]
            other.clearSelection()
            other.setCurrentRow(-1)
        finally:
            self._filling = False
        self._show_spec()

    # ---- Element Specification
    def _spec_box(self, layout):
        self.e_type = QtWidgets.QComboBox()
        self.e_type.setObjectName("SWAdvancedHole_Type")
        for kind in TYPES:
            self.e_type.addItem(tr(kind), kind)
        self.e_standard = QtWidgets.QComboBox()
        self.e_standard.setObjectName("SWAdvancedHole_Standard")
        from . import holedata
        self.e_standard.addItem(tr(CUSTOM), CUSTOM)
        for standard in holedata.STANDARDS:
            self.e_standard.addItem(standard, standard)
        self.e_size = QtWidgets.QComboBox()
        self.e_size.setObjectName("SWAdvancedHole_Size")
        self.e_fit = QtWidgets.QComboBox()
        self.e_fit.setObjectName("SWAdvancedHole_Fit")
        for fit in FIT_NAMES:
            # Bare "Close" translates as a window command in many native locales.
            source = fit + " fit"
            caption = tr(source)
            self.e_fit.addItem(fit if caption == source else caption, fit)
        # A live valueChanged rewrites the whole element stack. Take
        # the complete edit before updating the preview, including units.
        from .filletpm import _spin
        self.e_diameter = _spin(None, "SWAdvancedHole_Diameter", "mm", 0.01, 10000.0)
        self.e_diameter.setDecimals(10)
        self.e_end = QtWidgets.QComboBox()
        self.e_end.setObjectName("SWAdvancedHole_End")
        for end in ("Blind", "Through All"):
            self.e_end.addItem(tr(end), end)
        self.e_depth = _spin(None, "SWAdvancedHole_Depth", "mm", 0.01, 10000.0)
        self.e_depth.setDecimals(10)
        self.e_angle = _spin(None, "SWAdvancedHole_Angle", "deg", 0.01, 179.99999999)
        self.e_angle.setDecimals(10)
        self.e_amount = self.e_depth
        layout.addRow(tr("Element Type"), self.e_type)
        layout.addRow(tr("Standard"), self.e_standard)
        layout.addRow(tr("Size"), self.e_size)
        layout.addRow(tr("Fit"), self.e_fit)
        layout.addRow(tr("Diameter"), self.e_diameter)
        layout.addRow(tr("End Condition"), self.e_end)
        layout.addRow(tr("Depth"), self.e_depth)
        layout.addRow(tr("Angle"), self.e_angle)
        self.e_layout = layout
        self.e_type.currentIndexChanged.connect(lambda *a: self._edit("type"))
        self.e_standard.currentIndexChanged.connect(lambda *a: self._edit("standard"))
        self.e_size.currentIndexChanged.connect(lambda *a: self._edit("size"))
        self.e_fit.currentIndexChanged.connect(lambda *a: self._edit("fit"))
        self.e_diameter.valueChanged.connect(lambda *a: self._edit("diameter"))
        self.e_end.currentIndexChanged.connect(lambda *a: self._edit("end"))
        for box in (self.e_depth, self.e_angle):
            box.valueChanged.connect(lambda value, source=box: self._edit("amount") if source is self.e_amount else None)

    def active_element(self):
        stack = self._stack(self.side)
        return stack[self.current] if 0 <= self.current < len(stack) else None

    def _show_spec(self):
        row = self.active_element()
        sink = row is not None and row["type"] == "Countersink"
        self.e_amount = self.e_angle if sink else self.e_depth
        for box in (self.e_depth, self.e_angle):
            visible = box is self.e_amount and (row is None or sink or row["amount"] is not None)
            box.setVisible(visible)
            self.e_layout.labelForField(box).setVisible(visible)
        widgets = (self.e_type, self.e_standard, self.e_size, self.e_fit, self.e_diameter, self.e_end, self.e_amount)
        for w in widgets:
            w.setEnabled(row is not None)
        if row is None:
            return
        self._filling = True
        try:
            self.e_type.setCurrentIndex(self.e_type.findData(row["type"]))
            self.e_standard.setCurrentIndex(self.e_standard.findData(row["standard"] or CUSTOM))
            self.e_size.clear()
            if row["standard"]:
                self.e_size.addItems(sizes(row["type"], row["standard"]))
                self.e_size.setCurrentText(row["size"])
            self.e_size.setEnabled(bool(row["standard"]))
            self.e_fit.setCurrentIndex(self.e_fit.findData(row.get("fit", "Normal")))
            self.e_fit.setEnabled(has_fit(row))
            self.e_diameter.setValue(row["diameter"])
            self.e_diameter.setEnabled(not row["standard"])
            self.e_end.setVisible(not sink)
            self.e_layout.labelForField(self.e_end).setVisible(not sink)
            end = "Through All" if row["amount"] is None and not sink else "Blind"
            self.e_end.setCurrentIndex(self.e_end.findData(end))
            if row["amount"] is not None:
                self.e_amount.setValue(row["amount"])
        finally:
            self._filling = False

    def _edit(self, what):
        if getattr(self, "_filling", False):
            return
        row = self.active_element()
        if row is None:
            return
        if what == "type":
            row["type"] = self.e_type.currentData()
            row["standard"], row["size"] = None, ""
            if row["type"] == "Countersink":
                row["amount"] = 90.0
            elif row["amount"] is not None and row["amount"] > 60:
                row["amount"] = 5.0
        elif what == "standard":
            standard = self.e_standard.currentData()
            if standard == CUSTOM:
                row["standard"], row["size"] = None, ""
            else:
                choices = sizes(row["type"], standard)
                if choices:
                    keep = row["size"] if row["size"] in choices else choices[min(len(choices) // 2, len(choices) - 1)]
                    row.update(with_size(row, standard, keep))
        elif what == "size" and row["standard"]:
            if self.e_size.currentText():
                row.update(with_size(row, row["standard"], self.e_size.currentText()))
        elif what == "fit":
            row["fit"] = self.e_fit.currentData()
            if row["standard"] and row["size"]:
                row.update(with_size(row, row["standard"], row["size"]))
        elif what == "diameter":
            row["diameter"] = self.e_diameter.value()
        elif what == "end":
            if self.e_end.currentData() == "Through All":
                row["blind_depth"] = row["amount"]
                row["amount"] = None
            else:
                # The shared spin box may still show another element's depth or countersink angle.
                row["amount"] = row.get("blind_depth", 5.0)
        elif what == "amount":
            row["amount"] = self.e_amount.value()
        self._write()

    def _take_dimensions(self):
        # These custom rows are outside simplefeature.Panel.widgets.
        # The green check can arrive before Qt moves keyboard focus.
        for box in (self.e_diameter, self.e_amount):
            if box.isHidden() or not box.isEnabled():
                continue
            if not box._valid_entry():
                box.setFocus()
                box.selectAll()
                return False
            if box._typed_size or box.lineEdit().isModified():
                box.interpretText()
        return True

    def accept(self):
        if not self._take_dimensions():
            return False
        return super().accept()

    # ---- the stored text
    def _write(self):
        self.obj.Elements = text(self.near, self.far)
        self.widgets["Elements"].blockSignals(True)
        self.widgets["Elements"].setPlainText(self.obj.Elements)
        self.widgets["Elements"].blockSignals(False)
        self._fill()
        self.obj.Document.recompute()
        self._preview()
        self._show()

    def _element_units(self, active=None, display=None, precision=None):
        from . import pmlength
        owner = self.obj.Document
        unit = display if owner is active and display else pmlength.unit(owner)
        return (unit, pmlength._places(owner, "length", precision),
                pmlength._places(owner, "angle", precision))

    def _refresh_element_units(self, active=None, display=None, precision=None):
        settings = self._element_units(active, display, precision)
        if settings == getattr(self, "_list_units", None):
            return
        for side, (lst, *_rest) in self.lists_ui.items():
            for i, row in enumerate(self._stack(side)):
                item = lst.item(i)
                if item is not None:
                    label = _row_text(row, settings)
                    item.setText(label)
                    item.setToolTip(label)
        self._list_units = settings

    def _fill(self):
        self._list_units = self._element_units()
        self._filling = True
        try:
            for side in ("near", "far"):
                lst, add, delete, holder = self.lists_ui[side]
                lst.clear()
                for r in self._stack(side):
                    label = _row_text(r, self._list_units)
                    item = QtWidgets.QListWidgetItem(label)
                    item.setToolTip(label)
                    lst.addItem(item)
                if side == "far":
                    on = self.far_on.isChecked()
                    lst.setVisible(on)
                    holder.setVisible(on)
            lst = self.lists_ui[self.side][0]
            if 0 <= self.current < lst.count():
                lst.setCurrentRow(self.current)
        finally:
            self._filling = False
        self._show_spec()


def _row_text(row, settings):
    from . import pmlength
    from .filletpm import _LengthSpin
    (symbol, factor), places, degrees = settings

    def length(value):
        return _LengthSpin.text_of(value, (factor, symbol), places=places)

    if row["type"] == "Countersink":
        angle = row["amount"] if row["amount"] is not None else 90.0
        end = pmlength._shown(angle, degrees) + "deg"
    else:
        end = tr("Through All") if row["amount"] is None else (tr("%s deep") % length(row["amount"])).replace(" ", "\u00a0")
    size = ("%s %s" % (row["standard"], row["size"])) if row["standard"] else "\u00d8" + length(row["diameter"])
    return "%s  %s  %s" % (tr(row["type"]), size, end)


ADVANCED_HOLE = sf.Spec(
    "SWStyle_AdvancedHole", "Advanced Hole", "Advanced Hole",
    "A hole made of a stack of elements (counterbore, countersink, straight, tapered) from both sides.",
    "FEATURES_ADVANCED_HOLE", "PartDesign_Hole",
    [Field("Face", "pick", "Near side face", what=("Face",), box="Near Side"),
     Field("Elements", "text", "Elements (near side first; a line 'far' starts the far side)", DEFAULT,
           box="Near Side",
           tip="One per line: Counterbore D depth / Countersink D angle / Straight D depth|through / "
               "Tapered D depth"),
     Field("Positions", "pick", "Hole positions (click on the face, or a sketch with points)", what="Feature", box="Positions",
           optional=True)],
    _advanced_hole, subtractive=True, first_pick="Face", panel=Panel if QtWidgets is not None else None)


def register():
    for name in ("advends", "advcallout"):     # advends-050 / advcallout-050: end conditions, drawing callouts (switches)
        try:
            __import__(__package__ + "." + name, fromlist=["extend"]).extend(ADVANCED_HOLE)
        except Exception as _fw_err:
            App.Console.PrintLog("FreeCAD advancedhole.py:%s: %s\n" % (name, _fw_err))
    sf.register(ADVANCED_HOLE)
