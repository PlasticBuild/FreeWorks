# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' tool pages switch to the entity just drawn: once a line is placed the Insert Line
page becomes "Line Properties" (Existing Relations, Add Relations, Options, Parameters,
Additional Parameters of that line), and an arc's page lists the arc's relations the same way
(Ati's SolidWorks 2026 recording 0:47-0:52). The groups here are built once by a tool page and
filled for the last entity drawn; every box acts on that entity at once, as one undo step.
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
from PySide import QtCore, QtWidgets
from PySide.QtCore import Qt

from . import relationspm as R
from . import unitbox


def _move_before(page, group, before):
    """Put group just above before in the page's column."""
    page.column.removeWidget(group)
    page.column.insertWidget(page.column.indexOf(before), group)


class CurrentEntity(QtCore.QObject):
    """Existing Relations + Add Relations (inserted above before), and Parameters/Additional
    Parameters (added where the page is building) for the entity last drawn."""

    def __init__(self, page, before, parameters=True):
        super().__init__(page)
        self.page = page
        self.geo = None
        self._ids = ()
        self._filling = False
        self.rel_group = page.group("Existing Relations")
        self.list = QtWidgets.QListWidget(self.rel_group.body)
        self.list.setObjectName("SWCurrentRelations")
        self.list.setFixedHeight(80)
        self.list.setFocusPolicy(Qt.NoFocus)
        self.state = QtWidgets.QLabel("", self.rel_group.body)
        self.state.setObjectName("SWCurrentState")
        self.rel_group.content.addWidget(self.list)
        self.rel_group.content.addWidget(self.state)
        self.add_group = page.group("Add Relations")
        self.add_box = QtWidgets.QVBoxLayout()
        self.add_box.setSpacing(0)
        self.add_group.content.addLayout(self.add_box)
        self.buttons = []
        _move_before(page, self.rel_group, before)
        _move_before(page, self.add_group, before)
        self.params = self.more = None
        self.fields = {}
        if parameters:
            self.params = page.group("Parameters")
            self.params.setObjectName("SWGroup_CurrentParameters")
            self.more = page.group("Additional Parameters")
            self.more.setObjectName("SWGroup_CurrentAdditional")
            self.more.toggle()          # SolidWorks shows it folded
        self.groups = [g for g in (self.rel_group, self.add_group, self.params, self.more) if g is not None]
        for g in self.groups:
            g.hide()

    # ------------------------------------------------------------------ state
    def sketch(self):
        return self.page.sketch

    def _current(self):
        # Undo and deletion can reuse a slot, including a non-leading edge of a group.
        try:
            sk = self.sketch()
            return self.geo is not None and all(
                0 <= i < sk.GeometryCount and sk.getGeometryId(i) == gid for i, gid in self._ids)
        except Exception:
            return False

    def item(self):
        if not self._current():
            return None
        try:
            items = R.items_of(self.sketch(), ["Edge%d" % (self.geo + 1)])
        except Exception as _fw_err:
            _fw_log("currententity.py:item", _fw_err)
            return None
        return items[0] if items else None

    def items(self):
        """Every entity followed: one, or the whole shape just drawn (follow with a tuple)."""
        geos = getattr(self, "geos", None) or ((self.geo,) if self.geo is not None else ())
        if not self._current():
            return []
        if len(geos) <= 1:
            one = self.item()
            return [one] if one is not None else []
        try:
            return list(R.items_of(self.sketch(), ["Edge%d" % (g + 1) for g in geos]))
        except Exception as _fw_err:
            _fw_log("currententity.py:items", _fw_err)
            return []

    def show_for(self, geo, *, geometry=None):
        if isinstance(geo, (tuple, list)):
            self.geos = tuple(geo)
            geo = geo[0] if geo else None
        else:
            self.geos = None
        self.geo = geo
        try:
            sk = self.sketch()
            ids = tuple((i, sk.getGeometryId(i)) for i in (self.geos or (geo,))) if geo is not None else ()
        except Exception:
            self.hide()
            return False
        if self._ids != ids:
            for box in self.fields.values():
                if box.lineEdit() is not None:
                    box.lineEdit().setModified(False)
        self._ids = ids
        if not self._current():
            self.hide()
            return False
        # fill validates the actual items without enumerating names for
        # every edge in the sketch. It hides invalid targets.
        for g in self.groups:
            g.show()
        if geometry is None:
            self.fill()
        else:
            self.fill(geometry=geometry)
        return self.active()

    def follow(self, geo):
        """Show (or keep up to date) the groups for geo; None hides them. Cheap when nothing changed."""
        if geo is None:
            if self.active():
                self.hide()
            return
        if isinstance(geo, (tuple, list)) and not geo:
            if self.active():
                self.hide()
            return
        try:
            sk = self.sketch()
            first = geo[0] if isinstance(geo, (tuple, list)) else geo
            if isinstance(geo, list):
                geo = tuple(geo)
            if self.active() and not self._current():
                self.hide()
                return
            from .fwsketch import snap
            import time
            watched = snap.geometry_cache_on() and snap.watch_changes()
            now = time.monotonic()
            sig = (geo, self._ids, sk.ConstraintCount, sk.GeometryCount, bool(sk.getConstruction(first)),
                   snap._CHANGES[0], snap._RELATION_CHANGES[0])
        except Exception:
            return
        if geo != (getattr(self, "geos", None) if isinstance(geo, (tuple, list)) else self.geo):
            self.show_for(geo)
        elif (not watched or sig != getattr(self, "_sig", None)
              or now - getattr(self, "_last_poll", 0.) >= 1.0):
            self.fill()
        else:
            return
        self._last_poll = now
        # A field skipped during typing needs a refresh once focus leaves it.
        self._sig = sig if watched and not any(_typing(b) for b in self.fields.values()) else None

    def hide(self):
        self.geo = None
        self.geos = None
        self._ids = ()
        self._sig = None
        self._relation_rows = None
        for g in self.groups:
            g.hide()

    def active(self):
        return self.geo is not None

    def fill(self, *, geometry=None):
        if not self._current():
            self.hide()
            return
        sk = self.sketch()
        from . import paramedit
        # Share the watched display subset with the parameter panel.
        # The panel shows relation names and parameters, never the edge labels.
        geos = getattr(self, "geos", None) or (self.geo,)
        try:
            if geometry is None:
                geometry = paramedit.display_geometry(self.page, sk, geos)
            items = R.items_of(sk, ["Edge%d" % (g + 1) for g in geos],
                               geometry=geometry, edge_names=False)
        except Exception as error:
            _fw_log("currententity.py:fill", error)
            self.hide()
            return
        if not items or items[0].geo != self.geo:
            self.hide()
            return
        item = items[0]
        self._filling = True
        try:
            try:
                rows = R.existing_relations(sk, items, dimensions=True, any_of=len(items) > 1)
                identity = (self._ids, tuple(rows))
                if identity != getattr(self, "_relation_rows", None):
                    self.list.clear()
                    for _, name in rows:
                        self.list.addItem(name)
                    self._relation_rows = identity
            except Exception as _fw_err:
                _fw_log("currententity.py:list", _fw_err)
            try:
                self.state.setText(R.defined_state(sk, items))
            except Exception as _fw_err:
                _fw_log("currententity.py:state", _fw_err)
            keys = [k for k in R.relations_for(items)] + ["Fix"]
            keys = list(dict.fromkeys(keys))
            if [b.key for b in self.buttons] != keys:
                for b in self.buttons:
                    b.setParent(None)
                    b.deleteLater()
                self.buttons = []
                for k in keys:
                    b = R.RelationButton(k, self.add_group.body)
                    b.clicked.connect(lambda checked=False, k=k: self._add(k))
                    self.add_box.addWidget(b)
                    self.buttons.append(b)
            if self.params is not None:
                self._fill_parameters(item, geometry)
                if item.kind == "line" and getattr(self.page, "current", None) is self:
                    for name, value in (("construction", self.construction()),
                                        ("infinite", R.is_infinite(sk, self.geo, geometry))):
                        box = getattr(self.page, name, None)
                        if box is not None and box.isChecked() != value:
                            previous = box.blockSignals(True)
                            try:
                                box.setChecked(value)
                            finally:
                                box.blockSignals(previous)
        finally:
            self._filling = False

    def _fill_parameters(self, item, geometry=None):
        sk = self.sketch()
        keys = R.parameter_keys(sk, [item], geometry=geometry) or ((), ())
        want = list(keys[0]) + list(keys[1])
        if sorted(self.fields) != sorted(want):
            for box in list(self.fields.values()):
                box.parentWidget().setParent(None)
            self.fields = {}
            for group, names in ((self.params, keys[0]), (self.more, keys[1])):
                for key in names:
                    row = QtWidgets.QWidget(group.body)
                    lay = QtWidgets.QHBoxLayout(row)
                    lay.setContentsMargins(0, 0, 0, 0)
                    label = QtWidgets.QLabel(R._NAMES.get(key, key), row)
                    box = unitbox.UnitSpinBox(row)
                    box.setObjectName("SWCurrent_" + key)
                    box.setDecimals(8 if item.kind == "line" or key in ("length", "angle") else 2)
                    if item.kind == "line":
                        # Use the selected line's parameter icons here too.
                        # A wrapped caption plus the longest possible value
                        # can push the arrows underneath the scroll bar.
                        label.setToolTip(label.text())
                        box.setAccessibleName(label.text())
                        label.setPixmap(R._parameter_icon(key).pixmap(16, 16))
                        label.setProperty("fw_param_glyph", key)
                        label.setFixedSize(20, 20)
                        label.setAlignment(Qt.AlignCenter)
                        label.setBuddy(box)
                        box.setSizePolicy(QtWidgets.QSizePolicy.Ignored, QtWidgets.QSizePolicy.Fixed)
                        box.setMinimumWidth(60)
                    from . import pmlength
                    if key in R.ANGLES:
                        box.setRange(-360.0, 360.0)
                        pmlength.convert_angle(box, sk.Document, sketch=True)
                    else:
                        box.setRange(0.0 if key == "length" else -1e7, 1e7)
                        pmlength.sketch_length(box, sk.Document)
                    box.setToolTip(R._NAMES.get(key, key))
                    box.setKeyboardTracking(False)
                    box.valueChanged.connect(lambda v, key=key, source=box: self._set(key, v) if self.fields.get(key) is source else None)
                    lay.addWidget(label, 0 if item.kind == "line" else 1)
                    lay.addWidget(box, 1)
                    group.content.addWidget(row)
                    self.fields[key] = box
        values = R.parameter_values(sk, item, geometry=geometry)
        for key, box in self.fields.items():
            if key in values and not _typing(box):
                refresh = getattr(box, "_refresh_sketch_units", None)
                if refresh is not None:
                    refresh()
                box.blockSignals(True)
                box.setValue(values[key])
                box.blockSignals(False)

    # ------------------------------------------------------------------ edits
    def _note(self, text):
        try:
            if text:
                self.page.show_note(text, warning=True)
        except Exception as _fw_err:
            _fw_log("currententity.py:note", _fw_err)

    def _can_edit(self, option=None):
        from . import paramedit
        if paramedit.document_ready(self.sketch()):
            return True
        if option and self._current():
            box = getattr(self.page, option, None)
            if box is not None and hasattr(box, "setChecked"):
                previous = box.blockSignals(True)
                try:
                    box.setChecked(getattr(self, option)())
                finally:
                    box.blockSignals(previous)
        self._note("Return to the sketch and finish any other edit before changing its properties.")
        return False

    def _add(self, key):
        if not self._can_edit():
            return
        item = self.item()
        if item is None:
            return
        try:
            added, message = R.add_relation(self.sketch(), key, self.items() or [item])
        except Exception as error:
            added, message = False, str(error)
        if not added:
            self._note(message)
        self.fill()

    def _set(self, key, value):
        if self._filling:
            return
        if not self._can_edit():
            box = self.fields.get(key)
            if box is not None and box.lineEdit() is not None:
                box.lineEdit().setModified(False)
            self.fill()
            return
        item = self.item()
        if item is None:
            return
        try:
            from .fwsketch import line, toolbase
            tool = getattr(self.page, "_own_tool", lambda: None)()
            active_line = isinstance(tool, line.LineTool)
            midpoint = isinstance(tool, line.MidpointLineTool)
            if (active_line or midpoint) and (toolbase.active() is not tool or tool.sketch is not self.sketch()):
                return
            result = None
            if midpoint and key in ("length", "angle"):
                from . import paramedit
                if item.geo not in paramedit.last_group(tool, self.sketch()):
                    return
            if ((midpoint or active_line) and key in ("length", "angle")
                    and R.is_infinite(self.sketch(), item.geo)):
                result = R.set_parameter(self.sketch(), item, key, value)
            elif midpoint and key in ("length", "angle"):
                result = _midline_edit(self.sketch(), item.geo, key, value)
            elif active_line and key == "length":
                result = _line_size(self.sketch(), item.geo, value)
            elif active_line and key == "angle":
                result = _line_angle(self.sketch(), item.geo, value)
            changed, message = result if result is not None else R.set_parameter(self.sketch(), item, key, value)
            if changed and (active_line or midpoint):
                tool.snapper.sketch_changed()
                if active_line and tool.state == tool.SECOND and tool.previous_curve == item.geo:
                    tool._update_transition_data()
                    tool.snapper.set_reference(tool.start)
                    tool.end_point = tool.start
                    tool.sug2 = []
                self.page.show_note("")
        except Exception as error:
            changed, message = False, str(error)
        if not changed:
            self._note(message)
        box = self.fields.get(key)
        try:
            if box is not None and box.lineEdit() is not None:
                box.lineEdit().setModified(False)       # the typed value is in: refreshes show the sketch again
        except RuntimeError as _fw_err:
            _fw_log("currententity.py:typed", _fw_err)
        self.fill()

    def set_construction(self, on):
        if not self._can_edit("construction"):
            return
        item = self.item()
        if item is not None:
            R.set_construction(self.sketch(), [item], bool(on))

    def construction(self):
        try:
            return bool(self.sketch().getConstruction(self.geo))
        except Exception:
            return False

    def set_infinite(self, on):
        if not self._current() or not self._can_edit("infinite"):
            return
        try:
            from .fwsketch import line, toolbase
            tool = getattr(self.page, "_own_tool", lambda: None)()
            drawing = isinstance(tool, (line.LineTool, line.MidpointLineTool))
            if drawing and (tool is not toolbase.active() or tool.sketch is not self.sketch()):
                self.fill()
                return
            if not R.set_infinite(self.sketch(), self.geo, bool(on)):
                self._note("Cannot change Infinite length. Check the line's dimensions and endpoint relations.")
            else:
                self.page.show_note("")
                if drawing:
                    tool.snapper.sketch_changed()
                    if isinstance(tool, line.LineTool) and tool.state == tool.SECOND and tool.previous_curve == self.geo:
                        # A converted line no longer ends at the last click.
                        tool.reset()
                        tool.preview([])
                        tool.readout(None, "")
        except Exception as error:
            self._note(str(error))
        self.fill()

    def infinite(self):
        try:
            return bool(R.is_infinite(self.sketch(), self.geo))
        except Exception:
            return False


def _midline_edit(sketch, geo, key, value, *, infinite_span=None, reverse=False):
    """Resize or rotate the just-drawn line about its original middle."""
    import math
    import Sketcher
    from . import geomkeep
    from .fwsketch import helpers, inference as I
    if not math.isfinite(value) or (key == "length" and value <= 1e-9):
        return False, "Enter a positive length." if key == "length" else "Enter an angle."
    first, last = sketch.getPoint(geo, 1), sketch.getPoint(geo, 2)
    center = (first + last) * .5
    delta = last - first
    if key == "length":
        half = delta.normalize() * ((-.5 if reverse else .5) * value)
    else:
        a = math.radians(value)
        half = App.Vector(math.cos(a), math.sin(a), 0) * (.5 * delta.Length)
    # Work only with the tool's own length, direction and midpoint
    # relations. Leave other forms of endpoint editing to the normal solver.
    geometry = None
    symmetric = at_origin = False
    relations = [(i, c) for i, c in enumerate(sketch.Constraints)
                 if c.IsActive and c.Driving and geo in (c.First, c.Second, c.Third)]
    helper = None
    for _, c in relations:
        if c.Type == "Symmetric" and c.First == c.Second == geo:
            symmetric = True
            at_origin = (c.Third, c.ThirdPos) == (I.ROOT, I.START)
            if c.Third >= 0 and c.ThirdPos == I.MID:
                geometry = geomkeep.read(sketch)
                if helpers.tag_of(geometry[c.Third]) == ("midline", 3):
                    helper = c.Third
    if infinite_span is not None and not symmetric and key == "angle":
        # A single click snapped to an existing point fixes a natural
        # pivot on an infinite line. Other on-line points must stay put.
        anchor = next((c for _, c in relations if c.Type == "PointOnObject" and c.Second == geo), None)
        if anchor is not None:
            center = sketch.getPoint(anchor.First, anchor.FirstPos)
    start, end = center - half, center + half
    if (end - last).Length < 1e-9 and (start - first).Length < 1e-9:
        return False, ""
    datum = None
    for i, c in relations:
        if c.Type == "Block":
            return False, "The selected geometry is fixed."
        if c.Type == "Symmetric" and c.First == c.Second == geo and {c.FirstPos, c.SecondPos} == {1, 2}:
            continue
        if helper is not None and c.Type == "PointOnObject" and c.First == geo and c.Second == helper:
            continue
        if infinite_span is not None and c.Type == "PointOnObject" and c.Second == geo:
            point = sketch.getPoint(c.First, c.FirstPos)
            if (point - center).cross(half).Length > 1e-7 * half.Length:
                return False, "This angle would move a point on the line."
            continue
        if (c.First != geo or c.FirstPos != 0 or c.Second not in (-2000, None)
                or c.Type not in ("Distance", "Angle", "Horizontal", "Vertical")):
            return None
        if ((c.Type == "Horizontal" and abs(half.y) > 1e-8)
                or (c.Type == "Vertical" and abs(half.x) > 1e-8)):
            return False, "The line direction is fixed by a relation."
        if reverse and c.Type == "Angle":
            return False, "The angle dimension holds this line direction."
        if c.Type == ("Distance" if key == "length" else "Angle"):
            targets = {"Constraints[%d]" % i, "Constraints." + c.Name}
            if any(path.lstrip(".") in targets for path, _ in sketch.ExpressionEngine):
                return False, "Edit the equation that controls the line %s." % key
            datum = i

    kinds = {c.Type for _, c in relations}
    reverse_axis = key == "angle" and kinds.intersection(("Horizontal", "Vertical"))
    if (symmetric and not at_origin) or reverse_axis or infinite_span is not None:
        # A midpoint on another entity can already be partially fixed.
        # A horizontal or vertical reversal needs both ends exchanged
        # explicitly, since the axis relation has no direction.
        if geometry is None:
            geometry = geomkeep.read(sketch)
        if helper is not None and key == "length":
            geometry[helper].Radius = value * .5
        return _apply_line_span(sketch, geo, geometry, start, end, key, value, datum,
                                infinite_span=infinite_span)

    # Only the two endpoints change. Supply missing degrees of freedom
    # temporarily instead of assigning the entire sketch's Geometry list.
    pins = []
    if not at_origin:
        pins.extend((Sketcher.Constraint("DistanceX", geo, 1, start.x),
                     Sketcher.Constraint("DistanceY", geo, 1, start.y)))
    if "Distance" not in kinds:
        pins.append(Sketcher.Constraint("Distance", geo, (end - start).Length))
    if not kinds.intersection(("Angle", "Horizontal", "Vertical")):
        pins.append(Sketcher.Constraint("Angle", geo, math.atan2(half.y, half.x)))
    return _apply_line_span(sketch, geo, None, start, end, key, value, datum, pins)


def _apply_line_span(sketch, geo, geometry, start, end, key, value, datum, pins=(), *, infinite_span=None):
    if geometry is not None:
        # Preserve the original tag and extensions. Translating first also
        # avoids coincident endpoints halfway through a 180-degree reversal.
        segment = geometry[geo]
        offset = start - segment.StartPoint
        if offset.Length:
            segment.translate(offset)
        segment.EndPoint = end
        if infinite_span is not None:
            from . import geomkeep
            if infinite_span:
                geomkeep.mark_infinite(segment, infinite_span)
            else:
                geomkeep.clear_infinite(segment)
    doc = sketch.Document
    doc.openTransaction("Change line %s" % key)
    try:
        if geometry is not None:
            sketch.Geometry = geometry
        indices = sketch.addConstraint(pins) if pins else []
        try:
            if datum is not None:
                unit = "mm" if key == "length" else "deg"
                sketch.setDatum(datum, App.Units.Quantity("%.15g %s" % (value, unit)))
            elif indices and sketch.solve():
                raise ValueError("The sketch cannot take this %s." % key)
        finally:
            for j in reversed(indices):
                sketch.delConstraint(j)
        if (sketch.solve() or (sketch.getPoint(geo, 1) - start).Length > 1e-6
                or (sketch.getPoint(geo, 2) - end).Length > 1e-6):
            raise ValueError("The sketch cannot take this %s without moving other points." % key)
        doc.commitTransaction()
    except Exception:
        doc.abortTransaction()
        raise
    R._auto_recompute(sketch)
    return True, ""


def _line_angle(sketch, geo, value):
    """Rotate a line at its start, including a start joined to the previous segment."""
    import math
    import Sketcher
    from . import geomkeep
    from .fwsketch import inference as I
    datum = None
    fixed_length = at_origin = False
    joins = {}
    constraints = sketch.Constraints
    for i, c in enumerate(constraints):
        if not c.IsActive or not c.Driving or geo not in (c.First, c.Second, c.Third):
            continue
        if c.Type == "Coincident" and ((c.First == geo and c.FirstPos == 1)
                                       or (c.Second == geo and c.SecondPos == 1)):
            joins[i] = c.Second if c.First == geo else c.First
            if (I.ROOT, I.START) in ((c.First, c.FirstPos), (c.Second, c.SecondPos)):
                at_origin = True
            continue
        # Leave angles between edges and constrained end points to the
        # general parameter handler. Only the line's own angle is editable here.
        if c.First != geo or c.FirstPos != 0 or c.Second not in (-2000, None):
            return None
        if c.Type == "Distance":
            fixed_length = True
            continue
        if c.Type != "Angle" or datum is not None:
            return None
        targets = {"Constraints[%d]" % i, "Constraints." + c.Name}
        if any(path.lstrip(".") in targets for path, _ in sketch.ExpressionEngine):
            return False, "Edit the equation that controls the line angle."
        datum = i
    if datum is None:
        return None
    start = sketch.getPoint(geo, 1)
    end = sketch.getPoint(geo, 2)
    angle = math.radians(value)
    target = start + App.Vector(math.cos(angle), math.sin(angle)) * (end - start).Length
    if (end - target).Length < 1e-9:
        return False, ""
    # A lone join to an otherwise translatable point or line can
    # share the temporary start coordinates. Keep the preceding line's
    # span as well, or solver drift can accumulate at its far endpoint.
    hold = []
    if joins and not at_origin:
        import Part
        other = next(iter(joins.values()))
        related = [c for i, c in enumerate(constraints) if i not in joins and c.IsActive
                   and c.Driving and other in (c.First, c.Second, c.Third)]
        if (len(joins) > 1 or other < 0 or any(
                c.First != other or c.FirstPos != 0 or c.Second != I.GEO_UNDEF
                or c.Type not in ("Horizontal", "Vertical", "Angle", "Distance") for c in related)):
            return _apply_line_span(sketch, geo, geomkeep.read(sketch), start, target, "angle", value, datum)
        previous = sketch.Geometry[other]
        if isinstance(previous, Part.LineSegment):
            offset = previous.EndPoint - previous.StartPoint
            kinds = {c.Type for c in related}
            if "Distance" not in kinds:
                hold.append(Sketcher.Constraint("Distance", other, offset.Length))
            if not kinds.intersection(("Horizontal", "Vertical", "Angle")):
                hold.append(Sketcher.Constraint("Angle", other, math.atan2(offset.y, offset.x)))
        elif not isinstance(previous, Part.Point):
            return _apply_line_span(sketch, geo, geomkeep.read(sketch), start, target, "angle", value, datum)
    # The origin is already pinned by its Coincident relation.
    pins = hold
    if not at_origin:
        pins.extend((Sketcher.Constraint("DistanceX", geo, 1, start.x),
                     Sketcher.Constraint("DistanceY", geo, 1, start.y)))
    if not fixed_length:
        pins.append(Sketcher.Constraint("Distance", geo, (end - start).Length))
    return _apply_line_span(sketch, geo, None, start, target, "angle", value, datum, pins)


def _line_size(sketch, geo, value):
    """Edit the length retained by typed line creation, without adding another dimension."""
    import math
    import Sketcher
    constraints = sketch.Constraints
    for i, c in enumerate(constraints):
        if (c.Type != "Distance" or c.First != geo or c.FirstPos != 0 or c.Second not in (-2000, None)
                or not c.IsActive or not c.Driving):
            continue
        if not math.isfinite(value) or value <= 1e-9:
            return False, "Enter a positive length."
        targets = {"Constraints[%d]" % i, "Constraints." + c.Name}
        if any(path.lstrip(".") in targets for path, _ in sketch.ExpressionEngine):
            return False, "Edit the equation that controls the line length."
        doc = sketch.Document
        doc.openTransaction("Change line length")
        try:
            # Pin a free start during the solve. Leave a joined start to its existing relations.
            pins = []
            target = None
            others = [k for j, k in enumerate(constraints) if j != i and k.IsActive and k.Driving
                      and geo in (k.First, k.Second, k.Third)]
            orientations = [k for k in others if k.Type in ("Horizontal", "Vertical", "Angle")
                            and k.First == geo and k.FirstPos == 0 and k.Second == -2000]
            joins = [k for k in others if k.Type == "Coincident" and
                     ((k.First == geo and k.FirstPos == 1) or (k.Second == geo and k.SecondPos == 1))]
            if len(orientations) + len(joins) == len(others):
                p = sketch.getPoint(geo, 1)
                direction = sketch.getPoint(geo, 2) - p
                target = p + direction.normalize() * value
                hold = [Sketcher.Constraint("DistanceX", geo, 1, p.x),
                        Sketcher.Constraint("DistanceY", geo, 1, p.y)]
                # With only a start and length, the solver may rotate an
                # oblique line. Hold its direction only during this edit.
                if not orientations:
                    hold.append(Sketcher.Constraint("Angle", geo, math.atan2(direction.y, direction.x)))
                if joins:
                    # Let the last endpoint move without pulling earlier
                    # segments. Solve after changing the driving flag so
                    # the drag uses the updated constraint set.
                    sketch.setDriving(i, False)
                    if sketch.solve():
                        raise ValueError("Cannot release the line length.")
                    sketch.moveGeometry(geo, 2, target, False)
                    if sketch.solve():
                        raise ValueError("Cannot move the line endpoint.")
                    sketch.setDriving(i, True)
                else:
                    pins = sketch.addConstraint(hold)
            try:
                sketch.setDatum(i, App.Units.Quantity("%.15g mm" % value))
            finally:
                for j in reversed(pins):
                    sketch.delConstraint(j)
            if (sketch.solve() or abs(sketch.Geometry[geo].length() - value) > 1e-6
                    or (target is not None and ((sketch.getPoint(geo, 1) - p).Length > 1e-6
                                                or (sketch.getPoint(geo, 2) - target).Length > 1e-6))):
                raise ValueError("The sketch cannot take this length.")
            doc.commitTransaction()
        except Exception:
            doc.abortTransaction()
            raise
        R._auto_recompute(sketch)
        return True, ""
    return None


def _typing(box):
    """True while the user is typing in box: the page's refresh leaves its text alone (the Line
    Properties page refreshes on every tick while the tool runs, which wiped a typed Length)."""
    try:
        edit = box.lineEdit()
        return box.hasFocus() and edit is not None and edit.isModified()
    except RuntimeError:
        return False


def last_placed(page, types):
    """The last entity the page's tool placed whose geometry type is one of types, else None."""
    try:
        from . import paramedit
        tool = paramedit._tool(page)
        sketch = page.sketch
        ids = paramedit.last_group(tool, sketch) if tool is not None else []
        geometry = paramedit.display_geometry(page, sketch, ids) if ids else ()
        for g in ids:
            if type(geometry[g]).__name__ in types:
                return g
    except Exception as _fw_err:
        _fw_log("currententity.py:last_placed", _fw_err)
    return None


# --------------------------------------------------------------------------- shapes (off by default)
SHAPE_SETTING = "ShapeRelations"    # Mod/FreeWorks/SketchTools: Rectangle, Slot and Polygon pages


def shape_relations_on():
    """Existing Relations / Add Relations for the shape just drawn on the Rectangle, Slot and Polygon
    pages, and the Slot's Parameters as centre, length and width (as SOLIDWORKS' pages, per the 12-04
    read). Off by default until the side-by-side SOLIDWORKS check (SW-GUI-CHECKS E) confirms it."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SketchTools").GetBool(
            SHAPE_SETTING, False)
    except Exception:
        return False


def last_shape(page, types):
    """The geo ids of the tool's last placement whose type is one of types (construction left out),
    as a tuple, else None."""
    try:
        from . import paramedit
        tool = paramedit._tool(page)
        sketch = page.sketch
        ids = paramedit.last_group(tool, sketch) if tool is not None else []
        geometry = paramedit.display_geometry(page, sketch, ids) if ids else ()
        out = tuple(g for g in ids if type(geometry[g]).__name__ in types
                    and not sketch.getConstruction(g))
        return out or None
    except Exception as _fw_err:
        _fw_log("currententity.py:last_shape", _fw_err)
    return None


def attach_shape(page, before):
    """Adds the relations groups to a shape page when the setting is on (before: the group they go above)."""
    if not shape_relations_on() or before is None or getattr(page, "shape_current", None) is not None:
        return None
    try:
        page.shape_current = CurrentEntity(page, before, parameters=False)
    except Exception as _fw_err:
        _fw_log("currententity.py:attach_shape", _fw_err)
        page.shape_current = None
    return page.shape_current


def shape_tick(page, types):
    cur = getattr(page, "shape_current", None)
    if cur is None:
        return
    try:
        cur.follow(last_shape(page, types))
    except Exception as _fw_err:
        _fw_log("currententity.py:shape_tick", _fw_err)
