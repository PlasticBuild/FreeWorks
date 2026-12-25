# SPDX-License-Identifier: LGPL-2.1-or-later
"""showsections-050: the Loft and Sweep pages get SolidWorks' Show Sections.

SolidWorks' Loft PropertyManager has, in Centerline Parameters under Number of sections, Show Sections (the
eyeglasses button) and a section number spin box: with it on, the graphics area shows the loft's section at that
number, so the sections along the centerline can be stepped through and checked one by one. Its Sweep
PropertyManager has the same in Guide Curves, to check the sections that the guide curves shape along the path.
FreeWorks' Loft and Sweep pages had Number of sections, the guide curves and Curvature Display, but no way to see
one section.

With this on, on a FreeWorks Loft or Cut-Loft page with a centerline, and on a Sweep or Cut-Sweep page:
- Show sections (a toggle button) and Section number (1 to Number of sections for the loft, 1 to SWEEP_SECTIONS
  for the sweep) are added under Number of sections (Loft) or under the guide curves (Sweep);
- while Show sections is down, the section of the feature's own material (its AddSubShape, what the loft or
  sweep adds or cuts) square to the centerline or path at that station is drawn in the graphics area as a thick
  orange outline, section 1 at the start and the last one at the end; the drawing follows every rebuild and
  every change of the number;
- a loft with no centerline yet has no row (left out, not greyed); the outline goes with the page.

On unless User parameter:BaseApp/Preferences/Mod/FreeWorks/LoftSweepShowSections is off (bool; read at start-up,
when the pages are set up).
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


import FreeCAD as App

PARAM = "LoftSweepShowSections"
LOFTS = ("Loft", "Cut-Loft")
SWEEPS = ("Sweep", "Cut-Sweep")
SWEEP_SECTIONS = 20                 # the sweep has no Number of sections: the path is cut into this many
COLOUR = (1.0, 0.5, 0.0)
WIDTH = 3
POLL_MS = 400
NAME = "SWStyle_ShowSections"
EPS = 1e-9


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return True


# ---------------------------------------------------------------- what a section is
def kind_of(obj):
    kind = getattr(obj, "SWStyleKind", None)
    return "loft" if kind in LOFTS else ("sweep" if kind in SWEEPS else None)


def spine(obj):
    """The centerline (loft) or path (sweep) as one wire, or None."""
    from . import simplefeature as sf
    import Part
    field = "Centerline" if kind_of(obj) == "loft" else "Path"
    edges = []
    try:
        for _o, shape in sf.elements(obj, field):
            edges += [shape] if shape.ShapeType == "Edge" else list(shape.Edges)
    except Exception as _fw_err:
        _fw_log("showsections.py:spine", _fw_err)
        return None
    if not edges:
        return None
    try:
        return Part.Wire(Part.__sortEdges__(edges)) if len(edges) > 1 else Part.Wire(edges)
    except Exception as _fw_err:
        _fw_log("showsections.py:wire", _fw_err)
        return None


def count(obj):
    if kind_of(obj) == "loft":
        return max(int(getattr(obj, "Sections", 12) or 12), 2)
    return SWEEP_SECTIONS


def station(wire, number, total):
    """(point, unit tangent) of section number (1 = the start, total = the end) along the wire."""
    from . import patterns
    length, at = patterns.along(wire)
    point, tangent = at(length * (number - 1) / float(max(total - 1, 1)))
    return point, tangent.normalize()


def material(obj):
    """The feature's own material in global coordinates (what it adds or cuts), or None."""
    try:
        tool = obj.AddSubShape
        if tool is None or tool.isNull():
            return None
        shape = tool.copy()
        shape.Placement = obj.Placement.multiply(tool.Placement)
        return shape
    except Exception as _fw_err:
        _fw_log("showsections.py:material", _fw_err)
        return None


def backwards(obj, wire):
    """A loft's centerline was drawn from its last profile to the first one: section 1 is at the first profile."""
    if kind_of(obj) != "loft":
        return False
    try:
        from . import simplefeature as sf
        first, last = [sf.elements(obj, "Profiles")[i][1] for i in (0, -1)]
        start, end = [wire.OrderedVertexes[i].Point for i in (0, -1)]
        near = lambda shape, p: (shape.BoundBox.Center - p).Length
        return near(first, start) + near(last, end) > near(first, end) + near(last, start)
    except Exception as _fw_err:
        _fw_log("showsections.py:backwards", _fw_err)
        return False


def nearest_loops(wires, point):
    """The section's loops at the station: the loop nearest the point and the loops inside its reach (a hollow
    profile's inner loop), not the far ones a bent centerline's plane also cuts."""
    import Part
    if not wires:
        return []
    mark = Part.Vertex(point)
    rated = sorted(((w.distToShape(mark)[0], w) for w in wires), key=lambda dw: dw[0])
    first_d, first = rated[0]
    reach = first_d + first.BoundBox.DiagonalLength
    return [w for d, w in rated if d <= reach + 1e-6]


def section(obj, number):
    """The wires of section number of the feature, or []."""
    wire = spine(obj)
    shape = material(obj)
    if wire is None or shape is None:
        return []
    total = count(obj)
    number = min(max(int(number), 1), total)
    if backwards(obj, wire):
        number = total + 1 - number
    point, tangent = station(wire, number, total)
    if tangent.Length < EPS:
        return []
    # the first and last sections lie in the feature's end faces, where a cut finds nothing: just inside them
    inside = -1.0 if number > total / 2.0 else 1.0
    for nudge in (0.0, 1e-5, 1e-3):
        try:
            wires = shape.slice(tangent, tangent.dot(point) + inside * nudge * wire.Length)
        except Exception as _fw_err:
            _fw_log("showsections.py:slice", _fw_err)
            return []
        if wires:
            break
    return nearest_loops(wires, point)


# ---------------------------------------------------------------- the drawing
class Outline:
    """A thick orange outline in the active 3D view, drawn over the part."""

    def __init__(self):
        self.node = None
        self.view = None

    def show(self, wires):
        self.clear()
        if not wires:
            return
        try:
            import FreeCADGui as Gui
            from pivy import coin
            sep = coin.SoSeparator()
            depth = coin.SoDepthBuffer()
            depth.test = False
            sep.addChild(depth)
            colour = coin.SoBaseColor()
            colour.rgb = COLOUR
            style = coin.SoDrawStyle()
            style.lineWidth = WIDTH
            sep.addChild(colour)
            sep.addChild(style)
            for wire in wires:
                for edge in wire.Edges:
                    pts = edge.discretize(Deflection=0.02)
                    if len(pts) < 2:
                        continue
                    coords = coin.SoCoordinate3()
                    coords.point.setValues(0, len(pts), [(p.x, p.y, p.z) for p in pts])
                    line = coin.SoLineSet()
                    line.numVertices.setValue(len(pts))
                    sep.addChild(coords)
                    sep.addChild(line)
            self.view = Gui.ActiveDocument.ActiveView
            self.view.getSceneGraph().addChild(sep)
            self.node = sep
        except Exception as _fw_err:
            _fw_log("showsections.py:draw", _fw_err)

    def clear(self):
        if self.node is not None and self.view is not None:
            try:
                self.view.getSceneGraph().removeChild(self.node)
            except Exception as _fw_err:
                _fw_log("showsections.py:clear", _fw_err)
        self.node = None
        self.view = None


# ---------------------------------------------------------------- the page
def _box(panel, title):
    forms = panel.form if isinstance(panel.form, list) else [panel.form]
    return next((b for b in forms if b.windowTitle() == title), None)


class Rows:
    """Show sections and Section number on one page, and the outline they draw."""

    def __init__(self, panel):
        from PySide import QtCore, QtWidgets
        self.panel = panel
        self.obj = panel.obj
        self.kind = kind_of(self.obj)
        title = "Centerline Parameters" if self.kind == "loft" else "Guide Curves"
        box = _box(panel, title)
        if box is None:
            raise RuntimeError("no %s group on the page" % title)
        self.button = QtWidgets.QToolButton(box)
        self.button.setObjectName(NAME)
        self.button.setText("Show sections")
        self.button.setCheckable(True)
        self.button.setToolTip("Shows one section of the %s in the graphics area" % self.kind)
        self.spin = QtWidgets.QSpinBox(box)
        self.spin.setObjectName(NAME + "Number")
        self.spin.setToolTip("Which section to show (1 = at the start)")
        self.spin.setMinimum(1)
        self.label = QtWidgets.QLabel("Section number", box)
        row = QtWidgets.QWidget(box)
        row.setObjectName(NAME + "Row")
        lay = QtWidgets.QHBoxLayout(row)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addWidget(self.button)
        lay.addWidget(self.label)
        lay.addWidget(self.spin, 1)
        box.layout().addRow(row)
        self.row = row
        self.outline = Outline()
        self.shown = None
        self.button.toggled.connect(lambda _on: self.refresh(True))
        self.spin.valueChanged.connect(lambda _v: self.refresh(True))
        self.timer = QtCore.QTimer(box)
        self.timer.setInterval(POLL_MS)
        self.timer.timeout.connect(self.refresh)
        self.timer.start()
        box.destroyed.connect(lambda *_a: self.close())
        self.refresh(True)

    def _state(self):
        try:
            tool = self.obj.AddSubShape
            stamp = (tool.hashCode() if hasattr(tool, "hashCode") else id(tool), str(self.obj.Placement))
        except Exception:
            stamp = None
        return (self.button.isChecked(), self.spin.value(), self.spin.maximum(), stamp)

    def refresh(self, force=False):
        try:
            self.obj.Name
        except Exception:
            self.close()
            return
        usable = self.kind == "sweep" or spine(self.obj) is not None
        self.row.setVisible(usable)                      # a loft with no centerline: no row
        total = count(self.obj)
        if self.spin.maximum() != total:
            self.spin.setMaximum(total)
        self.spin.setVisible(self.button.isChecked())
        self.label.setVisible(self.button.isChecked())
        state = self._state()
        if not force and state == self.shown:
            return
        self.shown = state
        if usable and self.button.isChecked():
            self.outline.show(section(self.obj, self.spin.value()))
        else:
            self.outline.clear()

    def close(self):
        try:
            self.timer.stop()
        except Exception as _fw_err:
            _fw_log("showsections.py:timer", _fw_err)
        self.outline.clear()


def page_class(base):
    """A page class that adds the rows to base (simplefeature's Panel, or the page class the spec already has)."""

    class ShowSectionsPanel(base):
        def __init__(self, obj):
            base.__init__(self, obj)
            self._fw_sections = None
            if enabled():
                try:
                    self._fw_sections = Rows(self)
                except Exception as _fw_err:
                    _fw_log("showsections.py:rows", _fw_err)

        def _close(self):
            if getattr(self, "_fw_sections", None) is not None:
                self._fw_sections.close()
            return base._close(self)

    ShowSectionsPanel._fw_show_sections = True
    return ShowSectionsPanel


def install():
    """startup: the Loft, Cut-Loft, Sweep and Cut-Sweep pages get the rows (switch on)."""
    if not enabled():
        return False
    from . import loftsweep, simplefeature as sf
    done = 0
    for spec in loftsweep.ALL:
        base = spec.panel or sf.Panel
        if getattr(base, "_fw_show_sections", False):
            continue
        spec.panel = page_class(base)
        done += 1
    return done
