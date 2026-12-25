# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks Quick Snaps (Sketch tab > Quick Snaps flyout): a one-shot filter that leaves only
one kind of snap on for the next sketch entity, then puts every snap back as it was.

FreeCAD 1.1 keeps its snaps as Bool switches in Mod/Sketcher/Snap. Each Quick Snap has its own
switch, as SolidWorks' Options > Relations/Snaps (fwsketch-fix51): only that one stays on.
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
import FreeCADGui as Gui
from PySide import QtCore

from . import checkstate, tickcache
from .fwsketch import toolbase

PATH = "User parameter:BaseApp/Preferences/Mod/Sketcher/Snap"
SWITCHES = ("SnapToEndPoints", "SnapToCenterPoints", "SnapToMidpoints", "SnapToQuadrants", "SnapToIntersections",
            "SnapToNearest", "SnapToTangent", "SnapToPerpendicular", "SnapToParallel", "SnapToHVLines",
            "SnapToAlignments", "SnapToLength", "SnapToAngle", "SnapToGrid", "SnapToExtensions")
DEFAULTS = {"SnapToGrid": False}
MASTER = "SnapToObjects"       # the older single switch: kept on while a Quick Snap runs

# key -> (menu text, tooltip, switches left on)
SNAPS = {
    "Point": ("Point Snap", "Snaps to endpoints and sketch points of the next entity only.", ("SnapToEndPoints",)),
    "CenterPoint": ("Center Point Snap", "Snaps to centers of arcs, circles and ellipses for the next entity only.", ("SnapToCenterPoints",)),
    "Midpoint": ("Midpoint Snap", "Snaps to midpoints for the next entity only.", ("SnapToMidpoints",)),
    "Quadrant": ("Quadrant Snap", "Snaps to quadrant points of arcs, circles and ellipses for the next entity only.", ("SnapToQuadrants",)),
    "Intersection": ("Intersection Snap", "Snaps to intersections for the next entity only.", ("SnapToIntersections",)),
    "Nearest": ("Nearest Snap", "Snaps to the nearest point on an entity for the next entity only.", ("SnapToNearest",)),
    "Tangent": ("Tangent Snap", "Snaps tangent to arcs, circles and ellipses for the next entity only.", ("SnapToTangent",)),
    "Perpendicular": ("Perpendicular Snap", "Snaps perpendicular to lines, arcs, circles and ellipses for the next entity only.", ("SnapToPerpendicular",)),
    "Parallel": ("Parallel Snap", "Snaps parallel to lines for the next entity only.", ("SnapToParallel",)),
    "HV": ("Horizontal/Vertical Snap", "Leaves only the horizontal and vertical guides for the next entity.", ("SnapToHVLines",)),
    "HVPoint": ("Horizontal/Vertical to Points Snap", "Lines up with existing points for the next entity only.", ("SnapToAlignments",)),
    "Length": ("Length Snap", "Snaps lengths to grid steps for the next entity only.", ("SnapToLength",)),
    "Grid": ("Grid Snap", "Snaps to grid points for the next entity only.", ("SnapToGrid",)),
    "Angle": ("Angle Snap", "Snaps to angle steps for the next entity only.", ("SnapToAngle",)),
}


def _params():
    return App.ParamGet(PATH)


def read_switches():
    p = _params()
    master = p.GetBool(MASTER, True)
    out = {k: p.GetBool(k, DEFAULTS.get(k, master)) for k in SWITCHES}
    out[MASTER] = master
    return out


def _snapshot():
    # Missing switches inherit defaults from the active sketch preferences,
    # including the older SnapToParallels setting. Preserve absence exactly.
    p = _params()
    values = {}
    for k in SWITCHES + (MASTER,):
        value = p.GetBool(k, True)
        values[k] = value if value == p.GetBool(k, False) else None
    return values


def write_switches(values):
    p = _params()
    for k, v in values.items():
        if v is None:
            p.RemBool(k)
        else:
            p.SetBool(k, bool(v))


def _geometry_count(sketch):
    count = getattr(sketch, "GeometryCount", None)
    return count if count is not None else len(sketch.Geometry)


class _OneShot:
    """The active Quick Snap: which one, the switches to put back, and when."""

    def __init__(self):
        self.key = None
        self.saved = None
        self.sketch = None
        self.count = 0
        self.timer = QtCore.QTimer()
        self.timer.setInterval(150)
        self.timer.timeout.connect(self.poll)

    def start(self, key, sketch):
        if self.key is not None:
            self.finish()
        self.saved = _snapshot()
        # kept on disk too, so a FreeCAD that closes mid-snap gets the snaps back next start
        _params().SetString("QuickSnapSaved", ",".join(
            "%s=%s" % (k, "-" if v is None else int(v)) for k, v in self.saved.items()))
        keep = set(SNAPS[key][2])
        values = {k: (k in keep) for k in SWITCHES}
        values[MASTER] = True
        write_switches(values)
        self.key, self.sketch = key, sketch
        self.count = _geometry_count(sketch)
        self.tool_seen = _tool_running()
        self.timer.start()
        _refresh_tool()

    def finish(self):
        self.timer.stop()
        if self.saved is not None:
            write_switches(self.saved)
        _params().RemString("QuickSnapSaved")
        self.key, self.saved, self.sketch = None, None, None
        _refresh_tool()

    def poll(self):
        from .sketchextras import sketch_in_edit
        try:
            current = sketch_in_edit()
            if current is None or current != self.sketch or _geometry_count(self.sketch) > self.count:
                # the next entity is drawn, or the sketch closed: every snap goes back
                self.finish()
                return
            running = _tool_running()
            if running:
                self.tool_seen = True
            elif self.tool_seen:
                # the sketch tool ended (Esc, another tool) with nothing drawn: back as well
                self.finish()
        except Exception:
            self.finish()


def _refresh_tool():
    """fix286: the running sketch tool takes the switches at once."""
    try:
        from .fwsketch import snap
        snap.refresh_params()
    except Exception as _fw_err:
        _fw_log("quicksnaps.py:_refresh_tool", _fw_err)


def _tool_running():
    """Also observe cancellation of stock Sketcher tools with a picture cursor."""
    try:
        if toolbase.active() is not None:
            return True
        if not App.GuiUp:
            return False
        from . import nativepms
        return nativepms._tool_running()
    except Exception as _fw_err:
        _fw_log("quicksnaps.py:129", _fw_err)
    return False


ONE_SHOT = _OneShot()


def recover():
    """Put back snaps a Quick Snap left off when FreeCAD closed before the next entity."""
    text = _params().GetString("QuickSnapSaved", "")
    if not text:
        return False
    values = {}
    for item in text.split(","):
        k, _, v = item.partition("=")
        if (k in SWITCHES or k == MASTER) and v in ("0", "1", "-"):
            values[k] = None if v == "-" else v == "1"
    write_switches(values)
    _params().RemString("QuickSnapSaved")
    return True


WHEN_SNAP_OFF = "FwQuickSnapWhenSnapOff"     # Snap group


def overrides_snap_off():
    """A Quick Snap is waiting and FwQuickSnapWhenSnapOff is on: it snaps even with Enable snapping cleared
    (the Quick Snap is the filter for the next entity, not a change to the options)."""
    if ONE_SHOT.key is None:
        return False
    try:
        return _params().GetBool(WHEN_SNAP_OFF, False)
    except Exception:
        return False


_POINT_PICKS = frozenset(("Point", "CenterPoint", "Midpoint", "Quadrant", "Intersection", "Nearest",
                          "HVPoint", "Grid"))
_LINE_START = _POINT_PICKS | {"Tangent"}
_CIRCLE_RIM = (_LINE_START - {"Midpoint", "Quadrant"}) | {"HV", "Length"}


def stage_keys():
    """Picks on the 2D toolbar. None keeps other tools' existing choices."""
    t = toolbase.active()
    if t is None:
        # Only one cursor lookup for the toolbar's fourteen commands.
        return None if tickcache.get("quicksnaps.native", _tool_running) else ()
    kind = type(t).__name__
    if kind == "LineTool":
        return _LINE_START if t.start is None else SNAPS
    if kind == "CircleTool" and t.method == "center":
        return _POINT_PICKS if t.center is None else _CIRCLE_RIM
    if kind == "RectangleTool" and t.method == "corner":
        return _POINT_PICKS
    return None


def blocked_reason(key):
    allowed = stage_keys()
    if allowed is None or key in allowed or key == ONE_SHOT.key:
        return ""
    if not allowed:
        return "Start a sketch drawing tool such as Line or Circle first."
    if allowed == _LINE_START:
        return "Pick the start of the line first."
    if allowed == _CIRCLE_RIM:
        return "Choose a snap for the circle rim, or pick a new center."
    return "Choose a point snap for this pick."


def quick_snap(key):
    from .sketchextras import sketch_in_edit
    sketch = sketch_in_edit()
    if sketch is None:
        return
    if ONE_SHOT.key == key:
        ONE_SHOT.finish()       # pressed again: off
        return
    reason = blocked_reason(key)
    if reason:
        from PySide import QtGui, QtWidgets
        QtWidgets.QToolTip.showText(QtGui.QCursor.pos(), reason)
        return
    ONE_SHOT.start(key, sketch)


class _Cmd:
    def __init__(self, key):
        # Sketch extras install GUI observers. Resolve this only when the
        # GUI builds its commands, outside both module import and polling.
        from .sketchextras import sketch_in_edit
        self._sketch_in_edit = sketch_in_edit
        self.key = key

    def GetResources(self):
        menu, tip, _ = SNAPS[self.key]
        return {"MenuText": menu, "ToolTip": tip, "CmdType": "ForEdit"}

    def Activated(self, checked=None):
        quick_snap(self.key)

    def IsActive(self):
        return self._sketch_in_edit() is not None and not blocked_reason(self.key)


COMMANDS = ["SWStyle_QuickSnap" + k for k in SNAPS]
_installed = False


def install():
    global _installed
    if _installed:
        return
    recover()
    for key in SNAPS:
        name = "SWStyle_QuickSnap" + key
        if Gui.Command.get(name) is None:
            Gui.addCommand(name, _Cmd(key))
        checkstate.register(name, lambda key=key: ONE_SHOT.key == key)
    _installed = True
