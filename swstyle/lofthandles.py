# SPDX-License-Identifier: LGPL-2.1-or-later
"""lofthandles-050: the Loft, Cut-Loft and Surface-Loft pages get SolidWorks' tangent length handles in the graphics area.

SolidWorks' Loft PropertyManager, with a Start or End constraint other than None (Direction Vector, Normal To
Profile, Tangency To Face, Curvature To Face), draws a handle at that profile in the graphics area, an arrow
along the direction the loft leaves the profile; dragging it changes the Tangent length, and the preview
follows. FreeWorks' Loft page had the constraints, the Tangent length fields, Reverse direction and the draft,
but no handle: the tangent length could only be typed (pmgaps050 says so: "SOLIDWORKS sets these with a
handle ... here they are typed").

While a FreeWorks Loft, Cut-Loft or Surface-Loft page is open:
- each end with a constraint has a grey arrow (orange under the pointer, as the other page handles) along the
  direction the loft leaves that profile (the constraint's own direction: the profile's normal, the picked
  vector, or the face beside the profile edge, averaged), turned round by Reverse direction;
- the arrow sits where the tangent reaches: the profile's centre plus the tangent length times the loft's
  own step (the profile gap times 0.2, 0.4 for Curvature To Face), so a longer tangent puts it further
  out; a thin line joins it to the profile it belongs to;
- dragging it writes the page's "Start tangent length" or "End tangent length" field (0 to 10), the value
  beside the arrow head; the page stays in charge of the feature and its Undo step; Escape puts the old
  value back; a click on it without a drag picks nothing;
- with Apply to all off there is one arrow for each segment of the profile instead, at the segment's middle
  (SolidWorks: "clear this option to display multiple handles"). It writes that segment's number in "tangent
  length per segment"; the segment's place in that list shows beside the arrow under the pointer;
- a constraint of None, a closed loft, or a hidden length field: no arrow. The arrows go with the page.

They are page handles (pmhandles.HandleSet), so Escape and the PC checks see them like the others.

User parameter:BaseApp/Preferences/Mod/FreeWorks/LoftTangentHandles off: no arrows (read while the page is open, so
it takes effect at once).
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

from . import instant3d, pmhandles

V = App.Vector
PARAM = "LoftTangentHandles"
KINDS = ("Loft", "Cut-Loft")                 # simplefeature SWStyleKind of FreeWorks' solid lofts
# how far out a tangent length of 1 puts the arrow, by the distance to the next profile (as the loft's own helper sections)
HANDLE = {"Tangency To Face": 0.2, "Curvature To Face": 0.4, "Normal To Profile": 0.2, "Direction Vector": 0.2}
LOW, HIGH = 0.0, 10.0                         # the page's tangent length field
SAMPLES = 16
MOST = 60                                     # arrows at one end with Apply to all off


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return True


def _sp():
    from . import surfacepms
    return surfacepms


def _field(view, name, kind):
    """The page's field of this name, None while the page doesn't show it."""
    try:
        w = view.findChild(kind, "SWField_" + name)
        if w is None:
            w = view.findChild(kind, "SWSurf" + name)       # Surface-Loft: its group on the page may be folded up
            if w is None or w.isHidden():
                return None
        elif not w.isVisible():
            return None
        w.objectName()
        return w
    except RuntimeError:
        return None


def direction(feature, end, kind, wire, here, there, pts=None):
    """The unit direction the loft leaves the end profile with, or leaves it with at these points of it (Reverse
    direction applied), or None."""
    sp = _sp()
    try:
        pts = pts or (wire.discretize(Number=SAMPLES) if hasattr(wire, "discretize") else [here])
        ways = sp.SurfaceLoft._ways(object.__new__(sp.SurfaceLoft), feature, end, kind, pts, here, there)
    except Exception as _fw_err:
        _fw_log("lofthandles.py:ways", _fw_err)
        return None
    w = V()
    for n in ways:
        w += V(n)
    if w.Length < 1e-9:
        return None
    w.normalize()
    if getattr(feature, end + "Reverse", False):
        w = w * -1
    return w


def _kind(feature, end):
    """The end's constraint when it has a tangent length to pull, else None."""
    if feature is None or not enabled() or not (getattr(feature, "SWStyleKind", None) in KINDS or _sp().is_loft(feature)):
        return None
    kind = str(getattr(feature, end + "Constraint", "None"))
    return None if kind not in HANDLE or getattr(feature, "Close", False) else kind


def target(view, feature, end):
    """pmhandles target: (spin, base, direction, factor, value, unit) for one end's tangent length, or None."""
    from PySide import QtWidgets
    kind = _kind(feature, end)
    spin = kind and _field(view, end + "Length", QtWidgets.QAbstractSpinBox)
    if not spin or _table(view, feature, end) is not None:
        return None
    found = _arrows(feature, end, kind)
    return found and _placed(feature, spin, found[0], found[1], found[2], float(spin.value()))


def segment(view, feature, end, i):
    """The same for segment i of the end profile while Apply to all is off, or None."""
    kind = _kind(feature, end)
    table = kind and _table(view, feature, end)
    found = table and _arrows(feature, end, kind)
    if not found or i >= len(found[3]):
        return None
    given = _numbers(table)
    value = given[i] if i < len(given) and given[i] is not None else float(getattr(feature, end + "Length"))
    foot, way = found[3][i]
    return _placed(feature, table, foot, way, found[2], value)


def _table(view, feature, end):
    """The field with a tangent length for each segment while the page shows it (Apply to all is off), else None: the
    Loft's is a line of numbers, the Surface-Loft's a table."""
    from PySide import QtWidgets
    if getattr(feature, end + "ApplyAll", True):
        return None
    return (_field(view, end + "Lengths", QtWidgets.QPlainTextEdit)
            or _field(view, end + "Lengths", QtWidgets.QTableWidget))


def _parts(table):
    if hasattr(table, "rowCount"):
        return [table.item(i, 1).text() for i in range(table.rowCount())]
    return [x.strip() for x in table.toPlainText().replace(";", ",").replace("\n", ",").split(",")]


def _put_parts(table, parts):
    if hasattr(table, "rowCount"):
        for i, part in enumerate(parts[:table.rowCount()]):
            if table.item(i, 1).text() != part:
                table.item(i, 1).setText(part)
        return
    text = ", ".join(parts)
    if text != table.toPlainText():
        table.setPlainText(text)


def _numbers(table):
    """What the field says for each segment; None where it says nothing (loftsweep.typed_lengths)."""
    out = []
    for part in _parts(table):
        try:
            out.append(float(part))
        except ValueError:
            out.append(None)
    return out


def _placed(feature, field, foot, way, size, value):
    from . import ownframe
    where = ownframe.own(feature)       # the loft is worked out in its own coordinates, the arrow stands in the document's
    foot, way = where.multVec(foot), where.Rotation.multVec(way)
    return field, foot + way * (size * value), way, 1.0 / size, value, App.Units.Unit()


_worked = {}            # end: (what the arrows were worked out from, the arrows); a page asks several times a second


def _arrows(feature, end, kind):
    """(the profile's centre, the unit direction, mm of tangent per unit of tangent length, [(the middle, the direction) of
    each segment]) at one end, or None."""
    from . import ownframe
    sp = _sp()
    picks = [pick for picks in sp.profile_picks(feature) for pick in picks] + sp.items(getattr(feature, end + "Vector", None))
    names = (feature.Document.Name, feature.Name, kind, bool(getattr(feature, end + "Reverse", False)),
             tuple((o.Name, sub) for o, sub in picks), str(list(getattr(feature, "ProfileGroups", None) or [])),
             str(ownframe.own(feature).Matrix),
             # a pick in another body: its shape stays the same when that body is moved
             str([ownframe.holder(o).Matrix for o, _sub in picks]))
    shapes = [o.Shape for o, _sub in picks]
    was = _worked.get(end)
    if was is None or was[0] != names or len(was[1]) != len(shapes) or not all(a.isEqual(b) for a, b in zip(was[1], shapes)):
        with ownframe.reading(feature):
            was = _worked[end] = names, shapes, _work_out(feature, end, kind)
    return was[2]


def _work_out(feature, end, kind):
    import Part
    sp = _sp()
    ps = sp.loft_profiles(feature)
    if len(ps) < 2:
        return None
    wire, nxt = (ps[0], ps[1]) if end == "Start" else (ps[-1], ps[-2])
    here, there = V(sp._centre(wire)), V(sp._centre(nxt))
    gap = (there - here).Length
    if gap < 1e-9 or isinstance(wire, Part.Vertex):
        return None
    way = direction(feature, end, kind, wire, here, there)
    if way is None:
        return None
    segments = []
    edges = sp._segments(wire)
    if 1 < len(edges) <= MOST:
        for e in edges:
            foot = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
            leaves = direction(feature, end, kind, e, here, there, [foot]) if kind.endswith("To Face") else way
            segments.append((foot, leaves or way))
    return here, way, gap * HANDLE[kind], segments


class TangentHandle(pmhandles.PMHandle):
    """A tangent length: a plain number (no ruler, no snap to the model), 0 to 10."""

    def __init__(self, view, end):
        super().__init__(view, "loft-" + end.lower(), lambda v, f: target(v, f, end))
        self.end, self.segments = end, []
        self.line = None

    def poll(self):
        super().poll()
        feature = pmhandles._edited()
        kind = _kind(feature, self.end)
        found = kind and _table(self.pm_view, feature, self.end) is not None and _arrows(feature, self.end, kind)
        for i in range(len(self.segments), len(found[3]) if found else 0):
            self.segments.append(SegmentHandle(self.pm_view, self.end, i))
            pmhandles.add(self.pm_view, self.segments[-1])

    def _draw(self, view):
        super()._draw(view)
        from pivy import coin
        _f, _p, base, way, factor = self.target
        self.foot = base - way * (self._read() / factor)
        lines, style = coin.SoSeparator(), coin.SoDrawStyle()
        style.lineWidth.setValue(1.5)
        self.line = coin.SoCoordinate3()
        for node in (style, self.line, coin.SoLineSet()):
            lines.addChild(node)
        self._stretch(base)
        self.sep.insertChild(lines, 3)      # in the arrow's colour, before the arrow's own place

    def _stretch(self, base):
        self.line.point.setValues(0, 2, [list(self.foot), list(base)])

    def move(self, pos):
        super().move(pos)
        if self.drag is not None and self.line is not None and self.drag["value"] is not None:
            self._stretch(self.target[2] + self.target[3] * self.drag["shift"])

    def clear(self):
        super().clear()
        self.line = None

    def _ruler_start(self):
        return

    def _ruler_draw(self, v):
        return

    def _geometry_snap(self, pos):
        return None

    def _pick_under(self, pos):
        return      # a click on the arrow is not a pick: the Profiles box would take what lies under it

    def value_at(self, pos):
        if self.drag is None or self.target is None:
            return None
        _f, _p, base, way, factor = self.target
        t = instant3d._ray_param(self.view, pos, base, way)
        if t is None:
            return None
        return clamp(self.drag["v0"] + (t - self.drag["t0"]) * factor)

    def _show_value(self, v):
        if self.parts is not None:
            self.parts[2].string.setValue("%g" % round(v, 2))


class SegmentHandle(TangentHandle):
    """The tangent length of one segment of the end profile: its number in the page's list."""

    def __init__(self, view, end, i):
        pmhandles.PMHandle.__init__(self, view, "loft-%s-%d" % (end.lower(), i + 1), lambda v, f: segment(v, f, end, i))
        self.end, self.i, self.line, self.before = end, i, None, []

    poll = pmhandles.PMHandle.poll

    def _read(self):
        given = _numbers(self.sink)
        if self.i < len(given) and given[self.i] is not None:
            return given[self.i]
        return float(getattr(pmhandles._edited(), self.end + "Length"))

    def _write(self, v):
        parts = _parts(self.sink)
        parts += [""] * (self.i + 1 - len(parts))
        parts[self.i] = "%g" % v
        _put_parts(self.sink, parts)

    def press(self, pos):
        self.before = _parts(self.sink)
        return super().press(pos)

    def cancel(self):
        dragged = self.drag is not None
        super().cancel()
        if dragged:
            _put_parts(self.sink, self.before)      # a segment without a number of its own has none again

    def _set_hover(self, on):
        super()._set_hover(on)
        if self.parts is not None and self.drag is None:
            self.parts[2].string.setValue(self._told(self._read()) if on else "")

    def _told(self, v):
        return "%d: %g" % (self.i + 1, round(v, 2))

    def _show_value(self, v):
        if self.parts is not None:
            self.parts[2].string.setValue(self._told(v))


def handles(view):
    """pmhandles.HandleSet: the two tangent handles. The task view's handle set lives as long as FreeCAD, so the
    handles are always made and draw nothing while the switch is off (target reads it on every poll)."""
    return [TangentHandle(view, "Start"), TangentHandle(view, "End")]


def clamp(v):
    return min(max(round(v, 2), LOW), HIGH)
