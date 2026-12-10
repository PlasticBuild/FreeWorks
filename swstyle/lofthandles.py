# SPDX-License-Identifier: LGPL-2.1-or-later
"""lofthandles-050: the Loft and Cut-Loft pages get SolidWorks' tangent length handles in the graphics area.

SolidWorks' Loft PropertyManager, with a Start or End constraint other than None (Direction Vector, Normal To
Profile, Tangency To Face, Curvature To Face), draws a handle at that profile in the graphics area, an arrow
along the direction the loft leaves the profile; dragging it changes the Tangent length, and the preview
follows. FreeWorks' Loft page had the constraints, the Tangent length fields, Reverse direction and the draft,
but no handle: the tangent length could only be typed (pmgaps050 says so: "SOLIDWORKS sets these with a
handle ... here they are typed").

With this on, while a FreeWorks Loft or Cut-Loft page is open:
- each end with a constraint has a grey arrow (orange under the pointer, as the other page handles) along the
  direction the loft leaves that profile (the constraint's own direction: the profile's normal, the picked
  vector, or the face beside the profile edge, averaged), turned round by Reverse direction;
- the arrow sits where the tangent reaches: the profile's centre plus the tangent length times the loft's
  own handle size (the profile gap times 0.4, 0.6 for Curvature To Face), so a longer tangent puts it
  further out;
- dragging it writes the page's "Start tangent length" or "End tangent length" field (0 to 10), the value
  beside the arrow head; the page stays in charge of the feature and its Undo step; Escape puts the old
  value back; a click on it without a drag picks nothing;
- a constraint of None, a closed loft, or a hidden length field: no arrow. The arrows go with the page.

They are page handles (pmhandles.HandleSet), so Escape and the PC checks see them like the others.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/LoftTangentHandles (bool; read while the page is
open, so it takes effect at once).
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

V = App.Vector
PARAM = "LoftTangentHandles"
KINDS = ("Loft", "Cut-Loft")                 # simplefeature SWStyleKind of FreeWorks' solid lofts
HANDLE = {"Tangency To Face": 0.4, "Curvature To Face": 0.6, "Normal To Profile": 0.4, "Direction Vector": 0.4}
LOW, HIGH = 0.0, 10.0                         # the page's tangent length field
SAMPLES = 16


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _sp():
    from . import surfacepms
    return surfacepms


def _profiles(feature):
    """The loft's profiles as wires (first to last), as the Loft builds them."""
    from . import loftsweep
    return _sp().profiles(loftsweep._links(feature, "Profiles"))


def _spin(view, end):
    from PySide import QtWidgets
    try:
        w = view.findChild(QtWidgets.QAbstractSpinBox, "SWField_%sLength" % end)
        if w is None or not w.isVisible():
            return None
        w.objectName()
        return w
    except RuntimeError:
        return None


def direction(feature, end, kind, wire, here, there):
    """The unit direction the loft leaves the end profile with (Reverse direction applied), or None."""
    sp = _sp()
    try:
        pts = wire.discretize(Number=SAMPLES) if hasattr(wire, "discretize") else [here]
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


def target(view, feature, end):
    """pmhandles target: (spin, base, direction, factor, value, unit) for one end's tangent length, or None."""
    if feature is None or getattr(feature, "SWStyleKind", None) not in KINDS or not enabled():
        return None
    kind = str(getattr(feature, end + "Constraint", "None"))
    if kind not in HANDLE or getattr(feature, "Close", False):
        return None
    spin = _spin(view, end)
    if spin is None:
        return None
    ps = _profiles(feature)
    if len(ps) < 2:
        return None
    sp = _sp()
    wire, nxt = (ps[0], ps[1]) if end == "Start" else (ps[-1], ps[-2])
    here, there = V(sp._centre(wire)), V(sp._centre(nxt))
    gap = (there - here).Length
    if gap < 1e-9:
        return None
    way = direction(feature, end, kind, wire, here, there)
    if way is None:
        return None
    size = gap * HANDLE[kind]                  # mm of tangent per unit of tangent length
    value = float(spin.value())
    base = here + way * (size * value)
    return spin, base, way, 1.0 / size, value, App.Units.Unit()


def handles(view):
    """pmhandles.HandleSet: the two tangent handles. The task view's handle set lives as long as FreeCAD, so the
    handles are always made and draw nothing while the switch is off (target reads it on every poll)."""
    from . import pmhandles

    class TangentHandle(pmhandles.PMHandle):
        """A tangent length: a plain number (no ruler, no snap to the model), 0 to 10."""

        def _ruler_start(self):
            return

        def _ruler_draw(self, v):
            return

        def _geometry_snap(self, pos):
            return None

        def _pick_under(self, pos):
            return      # a click on the arrow is not a pick: the Profiles box would take what lies under it

        def value_at(self, pos):
            from . import instant3d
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

    return [TangentHandle(view, "loft-start", lambda v, f: target(v, f, "Start")),
            TangentHandle(view, "loft-end", lambda v, f: target(v, f, "End"))]


def clamp(v):
    return min(max(round(v, 2), LOW), HIGH)
