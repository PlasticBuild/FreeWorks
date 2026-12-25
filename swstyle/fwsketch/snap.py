# SPDX-License-Identifier: LGPL-2.1-or-later
"""The snap decision for one pointer move while a FreeWorks tool runs: the port of the FreeWorks
SnapManager (Sketcher C++) to Python over the stock sketch API.

Priority, as SolidWorks: 0 Ctrl held = no snapping; 2 the point or curve near the pointer
(vertices, midpoints, quadrants, intersections, the part's edges and corners, tangent and normal
points of a circle seen from the anchor, where the drawing direction crosses a curve); 3 guide
lines (direction from the anchor, level with / plumb to a point, a line's extension, their
crossings); 4 Shift = length in grid steps; 5 grid.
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


import math
import time
from contextvars import ContextVar

import FreeCAD as App
import Part

from PySide import QtCore, QtWidgets

from .vec import sub, add, mul, dot, cross, length, dist, unit, FLAT
from . import inference as I
from . import guides as G
from . import model as M

SNAP_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/Snap"

# Winners
DISABLED, FREE, SUPPRESSED = "Disabled", "Free", "Suppressed"
SKETCH_POINT, SKETCH_CURVE, AXIS, AXIS_GRID, GRID = "SketchPoint", "SketchCurve", "Axis", "AxisGrid", "Grid"
MIDPOINT, QUADRANT, INTERSECTION = "Midpoint", "Quadrant", "Intersection"
LINE_MIDPOINT = "LineMidpoint"   # the line being drawn has a woken point (or the origin) at its middle
AXIS_ALIGN, AXIS_ALIGN_GRID, ALIGNMENT, EXTENSION = "AxisAlign", "AxisAlignGrid", "Alignment", "Extension"
PARALLEL, PERPENDICULAR = "Parallel", "Perpendicular"
TANGENT_POINT, NORMAL_POINT = "TangentPoint", "NormalPoint"
ARC_TANGENT, ARC_RADIAL, ANGLE_STEP = "ArcTangent", "ArcRadial", "AngleStep"

MODEL_BASE = -1000000  # snap targets on the 3D model: geo ids from here down
MAX_WOKEN = 3
ENTRIES_MAX_AGE = 2.0      # seconds an unchanged sketch's entries are kept between moves (no change watch)
ENTRIES_WATCHED_AGE = 30.0  # the same while the change watch below tells of every geometry change
SHARED_ENTRIES = "FwSharedEntries"   # Mod/Sketcher/Snap bool, default on: see Snapper.entries / warm
_SHARED = {}                # watched entries key -> (time read, entries list), shared by every tool's Snapper (4 kept)


GC_FREEZE = "FwGcFreeze"    # Mod/Sketcher/Snap bool, default on: see Snapper._hold_gc
_GC_HELD = [0]


def gc_freeze_on():
    try:
        return App.ParamGet(SNAP_GROUP).GetBool(GC_FREEZE, True)
    except Exception:
        return False


def _release_gc():
    _GC_HELD[0] = max(0, _GC_HELD[0] - 1)
    if _GC_HELD[0] == 0:
        import gc
        gc.unfreeze()


def shared_entries_on():
    try:
        return App.ParamGet(SNAP_GROUP).GetBool(SHARED_ENTRIES, True)
    except Exception:
        return False


def _same_entries(old, new):
    """The re-read entries hold the same geometry as the kept list (cheap: no boxes, no shapes)."""
    if len(old) != len(new):
        return False
    try:
        for (i, g), (j, h) in zip(old, new):
            if i != j or type(g) is not type(h):
                return False
            if g is not h and not g.isSame(h, 1e-9, 1e-9):
                return False
    except Exception:
        return False
    return True
RECENT_COUNT = 4


def is_model_geo(geo):
    return geo <= MODEL_BASE


def is_part_edge(geo):
    """An edge or corner of a part: a model target, or one the sketch already refers to (-3, -4, ...).
    The two must snap alike: the first relation to an edge makes it a reference of the sketch."""
    return geo <= -3 and geo != I.GEO_UNDEF


# Change watch: an App document observer that counts the writes to any sketch's Geometry or
# ExternalGeo (a solve, a drag, an expression's rebuild, Undo: all of them write the property). With
# it entries() knows an unchanged sketch without reading it, so a dense sketch is not read again
# every ENTRIES_MAX_AGE seconds (3000 entities: a 28 ms pointer move every 2 s, and the shape,
# grid and guide caches built on the list went with it).
_CHANGES = [0]
_change_watch = [None]
_RELATION_CHANGES = [0]


class _ChangeWatch:
    def slotChangedObject(self, obj, prop):
        if prop == "Geometry" or prop == "ExternalGeo":
            _CHANGES[0] += 1
        elif prop == "Constraints":
            _RELATION_CHANGES[0] += 1

    def slotUndoDocument(self, doc):       # Undo and Redo put the properties back without the signal above
        _CHANGES[0] += 1

    def slotRedoDocument(self, doc):
        _CHANGES[0] += 1

    def slotDeletedDocument(self, doc):
        _CHANGES[0] += 1


GEOMETRY_CACHE = "FwGeometryCache"     # Mod/Sketcher/Snap: false reads sk.Geometry on every geometry() call again


def geometry_cache_on():
    try:
        return App.ParamGet(SNAP_GROUP).GetBool(GEOMETRY_CACHE, True)
    except Exception:
        return True


def watch_changes():
    """Starts the change watch once. False when FreeCAD refuses the observer: entries() then
    keeps its short age."""
    if _change_watch[0] is None:
        try:
            w = _ChangeWatch()
            App.addDocumentObserver(w)
            _change_watch[0] = w
        except Exception as error:
            App.Console.PrintLog("fwsketch: no change watch for the snap entries: %s\n" % error)
            _change_watch[0] = False
    return bool(_change_watch[0])


class Decision:
    def __init__(self, position, winner=FREE):
        self.position = position
        self.winner = winner
        self.geo = I.GEO_UNDEF
        self.pos = I.NONE
        self.geo2 = I.GEO_UNDEF
        self.aligned_points = []   # (geo, pos, horizontal) from alignment guides
        self.length_snapped = False
        self.ellipse_tangent_jump = False

    def __repr__(self):
        return "Decision(%s at (%.4g, %.4g) geo=%s pos=%s geo2=%s)" % (
            self.winner, self.position[0], self.position[1], self.geo, self.pos, self.geo2)


class Params:
    """The snap preferences, read once per tool start (Mod/Sketcher/Snap)."""

    def __init__(self):
        p = App.ParamGet(SNAP_GROUP)
        self.snap = p.GetBool("Snap", True)
        if not self.snap:
            try:
                from .. import quicksnaps
                self.snap = quicksnaps.overrides_snap_off()     # FwQuickSnapWhenSnapOff
            except Exception as _fw_err:
                _fw_log("fwsketch/snap.py: quick snap with snapping off", _fw_err)
        self.shift_turns_on = p.GetBool("ShiftTurnsOnSnapping", False)   # Shift switches snapping on while it is off
        objects = p.GetBool("SnapToObjects", True)     # the older single switch: the default of each below
        # SolidWorks' Options > Relations/Snaps, one switch per sketch snap
        self.endpoints = p.GetBool("SnapToEndPoints", objects)        # End points and sketch points
        self.centers = p.GetBool("SnapToCenterPoints", objects)       # Center Points
        self.nearest = p.GetBool("SnapToNearest", objects)            # Nearest (on the curve)
        self.tangent = p.GetBool("SnapToTangent", objects)            # Tangent
        self.perpendicular = p.GetBool("SnapToPerpendicular", p.GetBool("SnapToParallels", True))
        self.parallel = p.GetBool("SnapToParallel", p.GetBool("SnapToParallels", True))
        self.hv_lines = p.GetBool("SnapToHVLines", True)              # Horizontal/vertical lines
        self.grid_shown_only = p.GetBool("SnapToGridWhenShown", True)  # Snap only when grid is displayed
        self.grid = p.GetBool("SnapToGrid", False)
        self.angle = math.fmod(math.radians(p.GetFloat("SnapAngle", 45.0)), 2 * math.pi)
        self.radius = max(1, p.GetInt("SnapRadius", 5))          # logical pixels
        self.filter = I.Filter(self.endpoints or self.centers, p.GetBool("SnapToMidpoints", True),
                               p.GetBool("SnapToQuadrants", True), p.GetBool("SnapToIntersections", True))
        # fix235: Parallel, Horizontal/Vertical lines, Horizontal/Vertical to points and Angle count
        # too: with one of them alone (its Quick Snap) the pointer must still wake the lines, and
        # the relation it shows must be added
        self.objects = objects and (self.endpoints or self.centers or self.nearest or self.tangent
                                    or self.perpendicular or self.filter.midpoints or self.filter.quadrants
                                    or self.filter.intersections or self.parallel or self.hv_lines
                                    or p.GetBool("SnapToAlignments", True) or p.GetBool("SnapToAngle", True))
        self.model = p.GetBool("SnapToModel", True)
        self.guides = G.GuideFilter(True, self.parallel or self.perpendicular, p.GetBool("SnapToAlignments", True),
                                    p.GetBool("SnapToExtensions", True), p.GetBool("SnapToAngle", True))
        self.extension_adds_relation = p.GetBool("ExtensionAddsRelation", False)
        self.alignment_adds_relation = p.GetBool("AlignmentAddsRelation", False)
        self.length = p.GetBool("SnapToLength", True)
        self.midpoint_guides = p.GetBool("MidpointGuides", True)
        # SolidWorks' level/upright band (PC recheck 11-11): 1 px off over 186 px snaps, 2 px does
        # not; parallel, perpendicular, tangent and the angle steps keep the wider 1.5 degrees
        self.hv_angle = math.radians(p.GetFloat("AxisBandAngle", 0.5))
        self.band_angle = math.radians(p.GetFloat("DirectionBandAngle", 1.5))
        self.band_pixels = p.GetFloat("AxisBandPixels", 1.5)
        self.min_direction_pixels = p.GetFloat("DirectionMinPixels", 20.0)


def toggle_snaps():
    """SolidWorks' F3: sketch snaps on or off (Mod/Sketcher/Snap Snap, the Sketch options' Enable
    snapping), at once in a running tool too. Returns the new state."""
    p = App.ParamGet(SNAP_GROUP)
    on = not p.GetBool("Snap", True)
    p.SetBool("Snap", on)
    try:
        from . import toolbase
        running = toolbase.active()
        snapper = getattr(running, "snapper", None) if running is not None else None
        if snapper is not None:
            snapper.p.snap = on
    except Exception as _fw_err:
        _fw_log("fwsketch/snap.py:165", _fw_err)
    try:
        import FreeCADGui as Gui
        Gui.getMainWindow().statusBar().showMessage("Sketch snaps %s" % ("on" if on else "off"), 3000)
    except Exception as _fw_err:
        _fw_log("fwsketch/snap.py:170", _fw_err)
    return on


def refresh_params():
    """fix286: a Quick Snap picked while a sketch tool runs (SolidWorks' right-click > Quick Snaps in the
    Line tool) changes the switches at once: the running tool's snapper reads them again."""
    try:
        from . import toolbase
        running = toolbase.active()
        snapper = getattr(running, "snapper", None) if running is not None else None
        if snapper is not None:
            snapper.p = Params()
            snapper._entries_cache = None
    except Exception as _fw_err:
        _fw_log("fwsketch/snap.py:refresh_params", _fw_err)


def grid_shown():
    """The sketch's grid is on screen (Snap only when grid is displayed)."""
    try:
        import FreeCADGui as Gui
        vp = Gui.ActiveDocument.getInEdit()
        return bool(getattr(vp, "ShowGrid", True))
    except Exception:
        return True


# A mouse event may be delivered after Ctrl or Shift has changed. Resolve
# that pick with its recorded keys. Timer and keyboard hovers use live keys.
mouse_modifiers = ContextVar("sketch_mouse_modifiers", default=None)


def modifiers():
    recorded = mouse_modifiers.get()
    if recorded is not None:
        return recorded
    return QtWidgets.QApplication.queryKeyboardModifiers()


FORCED = [0]     # >0: a typed (numeric input) point is being placed: no snaps, no relations (fix65)


def inference_suppressed():
    return bool(FORCED[0]) or bool(modifiers() & QtCore.Qt.ControlModifier)


CTRL_ALL_GROUP = "User parameter:BaseApp/Preferences/Mod/Sketcher/Snap"
CTRL_ALL_OPTION = "FwCtrlSuppressesAllRelations"


def ctrl_all_on():
    """Options > Sketch > Relations/Snaps "Ctrl suppresses automatic relations in every tool"
    (off by default): SolidWorks' Ctrl while sketching adds no automatic relation in any tool,
    also the ones a tool finds by itself (a start on an existing end point, an arc end level
    with its centre). The tool's own relations (a rectangle's sides, a tangent arc) stay."""
    try:
        import FreeCAD as App
        return App.ParamGet(CTRL_ALL_GROUP).GetBool(CTRL_ALL_OPTION, False)
    except Exception:
        return False


def _snap_option(key):
    try:
        import FreeCAD as App
        return App.ParamGet(CTRL_ALL_GROUP).GetBool(key, False)
    except Exception:
        return False


QUADRANT_CENTER_OPTION = "FwQuadrantKeepsCenter"
NORMAL_CENTER_OPTION = "FwNormalLineThroughCenter"
QUICK_LEVEL_OPTION = "FwQuickParallelLevelLines"
SW2024_LINES_OPTION = "FwInferenceLinesSW2024"


def sw2024_inference_lines():
    """(off by default) Inference lines as SolidWorks 2024 draws them (our 12-04 screenshot): the
    candidate line solid pale yellow and the relation in use dotted slate grey, both across the whole
    view, and the line being drawn in the sketch blue (scene.py takes the look)."""
    return _snap_option(SW2024_LINES_OPTION)


def quadrant_keeps_center():
    """(off by default) A line leaving a circle's quadrant along the circle (tangent there) keeps the
    Vertical/Horizontal to the circle's centre, as SolidWorks (sw-snap-01 s03)."""
    return _snap_option(QUADRANT_CENTER_OPTION)


def normal_line_through_center():
    """(off by default) A line leaving an arc's end along its radius gets the arc's centre On the
    line, as SolidWorks (sw-snap-01 s05)."""
    return _snap_option(NORMAL_CENTER_OPTION)


AXIS_LINE_OPTION = "FwIntersectionOnAxisLine"
AXIS_ALIGN_LOOK_OPTION = "FwAxisShowsAsAlignment"   # Mod/Sketcher/Snap bool, default on


def axis_shows_as_alignment():
    """(on by default) A point the pointer puts on the sketch's X or Y axis is shown the way SolidWorks
    shows a point level with (or plumb over) the origin, which has no axis lines: a white H or V glyph
    beside the pointer (solidworks-study shot 35: yellow Horizontal + white Vertical, shot 37: no relation),
    and the line readout keeps its angle (shot 32 "1.7, 0 deg" along the X axis from the origin)."""
    try:
        import FreeCAD as App
        return App.ParamGet(CTRL_ALL_GROUP).GetBool(AXIS_ALIGN_LOOK_OPTION, True)
    except Exception:
        return True


def _shown(key):
    """A Mod/Sketcher/Snap switch that is on until the user turns it off."""
    try:
        return App.ParamGet(SNAP_GROUP).GetBool(key, True)
    except Exception:
        return True


def guide_lines_from_lines_only():
    """(on by default) The faint guide lines through the start of the line being drawn come from what it starts on:
    see guides.candidate_directions."""
    return _shown("FwGuideLinesFromLines")


def intersection_on_axis_line():
    """(off by default) An end snapped where a curve crosses a sketch line lying on the X or Y axis
    gets both On relations (SolidWorks' Intersection), not only the one to the crossing curve."""
    return _snap_option(AXIS_LINE_OPTION)


def all_suppressed():
    """Ctrl (or a typed point) suppresses also the relations a tool finds outside seek()."""
    return ctrl_all_on() and inference_suppressed()


def shift_held():
    return bool(modifiers() & QtCore.Qt.ShiftModifier)


SHOWN_SOLIDS_MAX = 12


def _shown_solids(sketch):
    """SolidWorks infers every body of the part, not only the face sketched on: a sketch outside a
    Body (on a plane, or on one part's face) also snaps to the other solids shown at the top of the
    document. A Body's sketch snaps to them too (model_targets), and its relation to one goes through
    the Body's hidden ExtRef binder (references.add), which does not make that solid "used"."""
    out = []
    try:
        objects = sketch.Document.Objects
    except Exception:
        return out
    for obj in objects:
        try:
            if obj == sketch or not obj.Visibility or not hasattr(obj, "Shape") \
                    or obj.isDerivedFrom("Sketcher::SketchObject") or obj.isDerivedFrom("Part::Part2DObject") \
                    or obj.isDerivedFrom("Part::Datum") or obj.isDerivedFrom("App::Origin") \
                    or obj.isDerivedFrom("App::OriginFeature"):
                continue
            if any(not p.isDerivedFrom("App::DocumentObjectGroup") and not hasattr(p, "FWExtRefOf")
                   for p in obj.InList if p != sketch):
                continue           # used by a later feature: that one is the solid shown
            if obj.getParentGeoFeatureGroup() is not None:
                continue
            shape = obj.Shape
            if shape.isNull() or not shape.Faces:
                continue
        except Exception:
            continue
        out.append(obj)
        if len(out) >= SHOWN_SOLIDS_MAX:
            break
    return out


class Snapper:
    def __init__(self, sketch, params=None, grid_size=None, view_box=None):
        self.sketch = sketch
        self.p = params or Params()
        self.grid_size = grid_size      # callable -> sketch units, or None
        self.view_box = view_box        # callable -> (xmin, ymin, xmax, ymax) or None
        self.reference = None           # the tool's anchor (previous click) or None
        self.excluded = set()           # geo ids (and axes) that are no snap target
        self.pixel_size = 0.0           # sketch units per logical pixel
        self.gauge = FLAT               # distances as they look in the view (tilted: vec.Gauge)
        self.reset()

    # --- state ----------------------------------------------------------------------------
    def reset(self):
        self._quick_crossings = None
        self._spline_half = None
        self.woken = []
        self._anchored = False          # the last move had a point the new element runs from
        self.near_curve = I.GEO_UNDEF
        self.last = None
        self.last_input = None
        self.current_geometry = []
        self.current_direction = G.Guide()
        self.current_candidates = []
        self.last_guides = G.GuideResult((0.0, 0.0))
        self._model_found = False
        self._model_targets = []        # (source object, ModelElement)
        try:
            QtCore.QTimer.singleShot(0, self.warm)      # snapwarm050: the grid index before the first move
        except Exception as _fw_err:
            _fw_log("fwsketch/snap.py: warm timer", _fw_err)

    def set_reference(self, point):
        self.reference = point
        self.mirror_midpoint = False    # the line tool turns it on for a free line's second point

    def sketch_changed(self):
        """Geometry or references were added: the model targets are read again."""
        self._model_found = False

    # --- geometry ---------------------------------------------------------------------------
    def model_targets(self):
        if self._model_found:
            return self._model_targets
        self._model_found = True
        self._model_targets = []
        sk = self.sketch
        if not self.p.model or sk is None:
            return self._model_targets
        candidates = [link[0] for link in (sk.AttachmentSupport or [])]
        body = sk.getParentGeoFeatureGroup() if hasattr(sk, "getParentGeoFeatureGroup") else None
        if body is not None and body.TypeId == "PartDesign::Body" and body.Tip is not None:
            candidates.append(body.Tip)
        outside = []
        if body is None:
            candidates += _shown_solids(sk)
        elif body.TypeId == "PartDesign::Body":
            # SolidWorks infers every body shown; outside the Body the snap is kept through the
            # hidden ExtRef binder (convertentities.binder_for), so the relation still follows it
            outside = [o for o in _shown_solids(sk) if o is not body]
            candidates += outside
        placement = sk.Placement
        sources = []
        seen = M._GeometryIndex()
        for obj in candidates:
            if obj is None or obj == sk or obj in sources or not hasattr(obj, "Shape") \
                    or obj.isDerivedFrom("Part::Datum") or obj.isDerivedFrom("App::Origin") \
                    or obj.isDerivedFrom("App::OriginFeature"):
                continue
            sources.append(obj)
            try:
                elements = M.model_elements(obj.Shape, sk.getGlobalPlacement() if obj in outside else placement)
            except Exception as e:  # a shape the kernel cannot walk: no targets from it
                App.Console.PrintLog("fwsketch: no snap targets on %s: %s\n" % (obj.Name, e))
                continue
            for el in elements:
                if not seen.contains(el.geometry):
                    seen.add(el.geometry)
                    self._model_targets.append((obj, el))
        from . import neighbours
        self._model_targets += neighbours.targets(sk, seen, getattr(getattr(body, "Tip", None), "Shape", None))
        return self._model_targets

    def entries(self):
        """(geo id, geometry) the inference engine sees: sketch geometry, externals, the model last.
        Kept between pointer moves while the sketch is unchanged (sk.Geometry copies every
        entity on each read: a dense sketch would cost a frame per move); read again after any
        change (the change watch counts them) and at least every ENTRIES_WATCHED_AGE seconds;
        without the watch every ENTRIES_MAX_AGE seconds."""
        sk = self.sketch
        watched = watch_changes()
        try:
            doc = sk.Document
            if watched:
                key = (_CHANGES[0], sk.GeometryCount, sk.ConstraintCount, doc.UndoCount, doc.RedoCount,
                       tuple(sorted(self.excluded)), id(sk), len(self.model_targets()))
            else:
                key = (sk.GeometryCount, sk.ConstraintCount, len(sk.ExternalGeo), doc.UndoCount, doc.RedoCount,
                       tuple(sorted(self.excluded)), id(sk), len(self.model_targets()))
        except Exception:
            key = None
        cached = getattr(self, "_entries_cache", None)
        now = time.monotonic()
        if key is not None and cached is not None and cached[0] == key \
                and now - cached[1] < (ENTRIES_WATCHED_AGE if watched else ENTRIES_MAX_AGE):
            return cached[2]
        # snapwarm050: the SAME list for every tool while the sketch is unchanged (watched), so the
        # inference engine's grid index (built once per entries list: ~70-100 ms at 1500 lines) is not
        # built again on the first pointer move of each new tool, nor when the 30 s age runs out
        share = watched and key is not None and shared_entries_on()
        if share:
            hit = _SHARED.get(key)
            if hit is not None and now - hit[0] < ENTRIES_WATCHED_AGE:
                self._entries_cache = (key, hit[0], hit[1])
                return hit[1]
        out = self._read_entries()
        if share:
            old = _SHARED.get(key, (None, None))[1]
            if old is None and cached is not None and cached[0] == key:
                old = cached[2]
            if old is not None and _same_entries(old, out):
                out = old           # unchanged: keep the list (and its grid index)
            _SHARED[key] = (now, out)
            while len(_SHARED) > 4:     # a few recent sketch states (a tool's own exclusions make another key)
                _SHARED.pop(min(_SHARED, key=lambda k: _SHARED[k][0]))
        self._entries_cache = (key, now, out)
        return out

    def _hold_gc(self):
        """Python's full garbage collection pass walks every object FreeCAD holds; in a sketch tool it
        landed on a pointer move now and then (PC 12-05: 80-400 ms hover spikes, cProfile: 92 ms charged
        to one small object's __init__). While a tool's Snapper lives, the objects that existed when it
        started are moved out of the collector's sight (gc.freeze); they are given back when the last
        Snapper goes (gc.unfreeze). New garbage is still collected as usual."""
        if not gc_freeze_on() or getattr(self, "_gc_held", False):
            return
        import gc
        import weakref
        if _GC_HELD[0] == 0:
            gc.freeze()
        _GC_HELD[0] += 1
        self._gc_held = True
        weakref.finalize(self, _release_gc)

    def _step_only(self):
        # Neither grid step command uses geometry. The same tool may
        # resume ordinary snapping immediately after the next click.
        if self.p.objects:
            return False
        from ..quicksnaps import ONE_SHOT
        return ONE_SHOT.key in ("Length", "Grid") and ONE_SHOT.sketch is self.sketch

    def warm(self):
        """Read the entries and build the inference grid index now (idle, just after the tool starts),
        not on the first pointer move (PC 12-05: first move 80-400 ms, then ~3 ms)."""
        try:
            if self.sketch is None or not shared_entries_on() or self._step_only():
                return
            self._hold_gc()
            try:
                # the line tools' first move imports it (dynamic mirror preview): ~17 ms once a session
                from .. import dimcommands  # noqa: F401
            except Exception as _fw_err:
                _fw_log("fwsketch/snap.py: warm import", _fw_err)
            entries = self.entries()
            nearby = getattr(I, "nearby", None)
            if nearby is not None and entries:
                nearby(entries, (0.0, 0.0), 1.0)
        except ReferenceError:
            return
        except Exception as _fw_err:
            _fw_log("fwsketch/snap.py: warm", _fw_err)

    def _read_entries(self):
        sk = self.sketch
        out = []
        geos = sk.Geometry
        hidden = self._spline_poles(geos)
        for i, g in enumerate(geos):
            if i not in self.excluded and i not in hidden:
                out.append((i, g))
        ext = sk.ExternalGeo
        for i in range(2, len(ext)):
            if -i - 1 not in self.excluded:
                out.append((-i - 1, ext[i]))
        for i, t in enumerate(self.model_targets()):
            out.append((MODEL_BASE - i, t[1].geometry))
        return out

    def _spline_poles(self, geos):
        """Control-point circles of splines and the hidden lines of a Proportional spline: FreeWorks
        hides them (splineedit), so no target."""
        sk = self.sketch
        # A replacement can move a hidden helper to another index without
        # changing either count. Scan the same snapshot that entries caches.
        poles = set()
        try:
            for c in sk.Constraints:
                if c.Type == "InternalAlignment" and 0 <= c.First < len(geos) and 0 <= c.Second < len(geos) \
                        and isinstance(geos[c.First], Part.Circle) and isinstance(geos[c.Second], Part.BSplineCurve):
                    poles.add(c.First)
            from . import splineedit
            for i, g in enumerate(geos):
                if i not in poles and isinstance(g, Part.LineSegment) and splineedit._is_hidden(g):
                    poles.add(i)
                elif i not in poles and g.hasExtensionOfName("fw-helper"):
                    poles.add(i)        # a hidden helper (fwsketch/helpers.py, review 1119)
        except Exception as _fw_err:
            _fw_log("fwsketch/snap.py:368", _fw_err)
        return poles

    def _sketch_geometry(self):
        """sk.Geometry, read once while the change watch sees no write to it. sk.Geometry copies every
        entity on each read: geometry() did that for one entity several times per pointer move (1500
        lines: 3 ms a read, about 12 ms a move). Without the watch it is read every time, as before."""
        sk = self.sketch
        if not geometry_cache_on() or not watch_changes():
            return sk.Geometry
        try:
            doc = sk.Document
            key = (_CHANGES[0], sk.GeometryCount, doc.UndoCount, doc.RedoCount, id(sk))
        except Exception:
            return sk.Geometry
        cached = getattr(self, "_geometry_cache", None)
        if cached is not None and cached[0] == key:
            return cached[1]
        geos = sk.Geometry
        self._geometry_cache = (key, geos)
        return geos

    def geometry(self, geo):
        if is_model_geo(geo):
            i = MODEL_BASE - geo
            t = self.model_targets()
            return t[i][1].geometry if 0 <= i < len(t) else None
        if geo == I.GEO_UNDEF or geo in (I.H_AXIS, I.V_AXIS):
            return None
        if geo >= 0:
            geos = self._sketch_geometry()
            return geos[geo].copy() if geo < len(geos) else None      # a copy: a caller may change it
        ext = self.sketch.ExternalGeo
        i = -geo - 1
        return ext[i] if i < len(ext) else None

    def resolve_model_reference(self, geo, pos):
        """(sketch geo id, pos) of the external reference for point pos of model target geo,
        adding the reference when missing. None when it cannot be referenced."""
        if not is_model_geo(geo):
            return None
        i = MODEL_BASE - geo
        t = self.model_targets()
        if not 0 <= i < len(t):
            return None
        return self.resolve_model_target(*t[i], pos)

    def resolve_model_target(self, obj, el, pos):
        """Reference the original model object and element, independently of snap list order."""
        if M.is_silhouette(el):
            # SolidWorks ties the relation to the Silhouette Edge; a hidden outline object
            # (silhouette.py, as Add Relations uses) stands in for it
            return self._silhouette_reference(obj, el, pos)
        name, rpos = M.reference_target(el, pos)
        from . import neighbours
        if neighbours.is_neighbour(self.sketch, obj):
            ref = neighbours.reference(self.sketch, obj, name)
        else:
            ref = M.add_reference(self.sketch, obj, name)
        return None if ref is None else (ref, rpos)

    def _silhouette_reference(self, obj, el, pos):
        try:
            from . import frames, silhouette
            head = el.name[len(M.SILHOUETTE):]
            face = int(head.split("_")[0]) - 1
            g = el.geometry
            sk = self.sketch
            normal = frames.direction_in(obj, silhouette._sketch_normal(sk))
            kind = type(obj.Shape.Faces[face].Surface).__name__
            to_sketch = sk.getGlobalPlacement().inverse().multiply(frames.container_placement(obj))
            # the outline (side 0 or 1) that is this element: the one lying on it in the sketch
            probe = I.point_of(g, I.MID) if type(g) is Part.Circle else \
                ((g.StartPoint.x + g.EndPoint.x) / 2.0, (g.StartPoint.y + g.EndPoint.y) / 2.0)
            side = None
            for k in (0, 1):
                e = silhouette.outline(obj.Shape.Faces[face], kind, k, normal)
                if e is None:
                    continue
                m = to_sketch.multVec(e.valueAt(0.5 * (e.FirstParameter + e.LastParameter)))
                c = to_sketch.multVec(e.Curve.Center) if kind == "Sphere" else m
                if dist((c.x, c.y), probe) <= 1e-6 * (1.0 + length(probe)):
                    side = k
                    break
            if side is None:
                return None
            sil = silhouette.make(sk, obj, face, side)
            ref = M.add_reference(sk, sil, "Edge1")
            if ref is None:
                return None
            if pos in (I.START, I.END) and type(g) is not Part.Circle:
                want = g.StartPoint if pos == I.START else g.EndPoint
                ext = self.geometry(ref)
                if ext is not None and hasattr(ext, "StartPoint"):
                    a, b = ext.StartPoint, ext.EndPoint
                    pos = I.START if (a - want).Length <= (b - want).Length else I.END
            return ref, pos
        except Exception as _fw_err:
            _fw_log("fwsketch/snap.py:silhouette", _fw_err)
            return None

    def wake(self, geo):
        if geo in self.woken:
            self.woken.remove(geo)
        self.woken.insert(0, geo)
        del self.woken[MAX_WOKEN:]

    def recent(self):
        entries = self.current_geometry
        kept = getattr(self, "_recent_kept", None)
        if kept is not None and kept[0] is entries and kept[1] == len(entries):
            return list(kept[2])        # the same entries list (held here, so it cannot be another one): the same answer
        ids = sorted((e[0] for e in entries if e[0] >= 0 and e[1] is not None), reverse=True)
        out = ids[:RECENT_COUNT]
        self._recent_kept = (entries, len(entries), out)
        return list(out)

    # --- the band -----------------------------------------------------------------------------
    def axis_band(self, direction):
        """'Horizontal', 'Vertical' or None for a drawing direction, as the snap and the H/V
        relation share it."""
        n = length(direction)
        if not n > 0.0:
            return None
        if not self.p.hv_lines:
            # Horizontal/vertical lines off: no H/V snap and no H/V relation, unless the Parallel or
            # Perpendicular Quick Snap took a level/upright line (FwQuickParallelLevelLines)
            if not (self._level_reference(G.HORIZONTAL) or self._level_reference(G.VERTICAL)):
                return None
        screen = self.pixel_size > 0.0
        if screen and self.gauge.length(direction) < self.p.min_direction_pixels * self.pixel_size:
            return None
        band = self.p.band_pixels * self.pixel_size if screen else 0.0
        tol = self.p.hv_angle
        angle = math.atan2(abs(direction[1]), abs(direction[0]))
        nearer_h = abs(direction[1]) <= abs(direction[0])
        kind = None
        if angle <= tol or (nearer_h and self.gauge.beside((1.0, 0.0), direction) <= band):
            kind = "Horizontal"
        elif math.pi / 2 - angle <= tol or (not nearer_h and self.gauge.beside((0.0, 1.0), direction) <= band):
            kind = "Vertical"
        if kind is not None and not self.p.hv_lines and \
                not self._level_reference(G.HORIZONTAL if kind == "Horizontal" else G.VERTICAL):
            return None
        return kind

    # --- queries ----------------------------------------------------------------------------
    def guide_query(self, cursor, allow_point=True, allow_edge=True, allow_angle=True):
        p = self.p
        q = G.GuideQuery(cursor, p.radius * self.pixel_size, angle_tolerance=p.band_angle,
                         anchor=self.reference if allow_angle else None, woken=self.woken,
                         align_all_points=False, recent=self.recent(),
                         filter=G.GuideFilter(p.guides.directions, p.guides.parallels, p.guides.alignments,
                                              p.guides.extensions, p.guides.angles),
                         point_filter=p.filter, axis_band=p.band_pixels * self.pixel_size,
                         min_direction_length=p.min_direction_pixels * self.pixel_size,
                         angle_step=p.angle if p.guides.angles else 0.0)
        q.gauge = self.gauge
        q.hv_tolerance = p.hv_angle
        q.axis_candidates = not guide_lines_from_lines_only()
        q.angle_only = not p.hv_lines and p.guides.angles and self._quick_snap_active("Angle")
        if not q.has_anchor:
            q.filter.directions = False
        if not p.objects:
            q.filter.parallels = q.filter.alignments = q.filter.extensions = False
        if not allow_point:
            q.filter.alignments = False
        if not allow_edge:
            q.filter.extensions = False
        return q

    # --- the decision -----------------------------------------------------------------------
    def snap(self, cursor, pixel_size, allow_point=True, allow_edge=True, allow_angle=True, allow_grid=True, gauge=FLAT):
        self.gauge = gauge
        self.pixel_size = pixel_size if gauge.flat else gauge.pixel
        self.last_input = cursor
        d = self._find(cursor, allow_point, allow_edge, allow_angle, allow_grid)
        if allow_point and d.winner not in (SKETCH_POINT, MIDPOINT, QUADRANT, INTERSECTION, TANGENT_POINT, NORMAL_POINT,
                                            DISABLED, SUPPRESSED):
            self._on_a_point(d)
        self.last = d
        return d

    def ctrl_vertex(self, d, *, circle_center=False):
        """Keep the Point tool's circle center and Tangent Arc's required start.

        Use the normal vertex tolerance. An exact-coordinate lookup misses
        even a centered click when a pixel spans a fraction of a millimeter.
        """
        if d.winner != SUPPRESSED or FORCED[0] or not self.p.objects or not self.p.filter.vertices:
            return False
        if not (self.p.centers if circle_center else self.p.endpoints):
            return False
        query = I.Query(d.position, self.p.radius * self.pixel_size, include_axes=False,
                        filter=I.Filter(midpoints=False, quadrants=False, intersections=False), gauge=self.gauge)

        def eligible(geo, geometry, pos):
            if geo < 0 or is_model_geo(geo):
                return False
            if circle_center:
                return pos == I.MID and isinstance(geometry, Part.Circle)
            return pos in (I.START, I.END)

        c = I.find_point_candidate(self.entries(), query, vertex_allowed=eligible)
        if not c.valid():
            return False
        d.winner, d.position, d.geo, d.pos = SKETCH_POINT, c.position, c.geo, c.pos
        return True

    def _point_candidate(self, entries, query, near_curves=None, candidates=None):
        p = self.p
        allowed = None
        if not (p.endpoints and p.centers):
            def allowed(geo, g, pos):
                return p.centers if pos == I.MID else p.endpoints
        return I.find_point_candidate(entries, query, near_curves=near_curves,
                                      candidates=candidates, vertex_allowed=allowed)

    def _on_a_point(self, d):
        """fix299 (Interface automatic-relations run): an axis and a point's plumb line (or two dotted lines)
        crossing put the end exactly on a point, the origin 4 px off, with no relation: it looked tied but
        dragged away. Landing on a point is that point's snap, with its Coincident (SolidWorks)."""
        try:
            tiny = max(1e-7, 1e-3 * self.pixel_size)
            q = I.Query(d.position, tiny, filter=self.p.filter)
            q.woken = list(self.woken)
            c = self._point_candidate(self.current_geometry, q)
            if c is None or not c.valid() or dist(c.position, d.position) > tiny:
                return False
            d.winner = {I.VERTEX: SKETCH_POINT, I.MIDPOINT: MIDPOINT, I.QUADRANT: QUADRANT,
                        I.INTERSECTION: INTERSECTION}[c.kind]
            d.geo, d.pos, d.geo2 = c.geo, c.pos, c.geo2
            d.position = c.position
            d.aligned_points = []
            return True
        except Exception as _fw_err:
            _fw_log("fwsketch/snap.py:on a point", _fw_err)
            return False

    def _find(self, cursor, allow_point, allow_edge, allow_angle, allow_grid):
        p = self.p
        self.near_curve = I.GEO_UNDEF
        self.current_geometry = []
        self.current_direction = G.Guide()
        self.current_candidates = []
        self.last_guides = G.GuideResult(cursor)
        if not p.snap and not (p.shift_turns_on and shift_held()):
            return Decision(cursor, DISABLED)
        if inference_suppressed():
            return Decision(cursor, SUPPRESSED)

        if not self._step_only():
            self.current_geometry = self.entries()
        anchored = self._anchored = allow_angle and self.reference is not None
        if anchored:
            q = self.guide_query(cursor, allow_point, allow_edge, allow_angle)
            self.current_direction = G.find_direction_guide(self.current_geometry, q)
            if self.current_direction.valid() and not self._kind_allowed(self.current_direction):
                self.current_direction = G.Guide()
            self.current_candidates = [c for c in G.candidate_directions(self.current_geometry, q)
                                       if self._kind_allowed(c)]

        d = Decision(cursor, FREE)
        if (allow_point or allow_edge) and p.objects:
            found = self._snap_to_object(cursor, d, allow_point, allow_edge)
            if anchored and allow_point and self._mirror_midpoint(cursor, d):
                return d
            if found:
                return d

        lock_x = lock_y = False
        if d.winner == FREE:
            guides = G.find_guides(self.current_geometry, self.guide_query(cursor, allow_point, allow_edge, allow_angle))
            if guides.valid() and not self._kind_allowed(guides.direction()):
                guides = G.GuideResult(cursor)
            if guides.valid():
                if anchored and guides.direction() is None:
                    guides = self._level_from_start(cursor, guides)
                self.last_guides = guides
                pos = guides.position
                for g in guides.guides:
                    if g.kind in (G.ALIGN_H, G.ALIGN_V) and g.pos != I.NONE:
                        d.aligned_points.append((g.geo, g.pos, g.kind == G.ALIGN_H))
                first = guides.guides[0]
                full = guides.crossing
                direction = guides.direction()
                if direction is not None:
                    k = direction.kind
                    if k in (G.PARALLEL, G.PERPENDICULAR, G.ARC_TANGENT, G.ARC_RADIAL, G.ANGLE_STEP):
                        d.winner = {G.PARALLEL: PARALLEL, G.PERPENDICULAR: PERPENDICULAR, G.ARC_TANGENT: ARC_TANGENT,
                                    G.ARC_RADIAL: ARC_RADIAL, G.ANGLE_STEP: ANGLE_STEP}[k]
                        d.geo, d.pos = direction.geo, direction.pos
                        full = True
                    else:
                        d.winner = AXIS_ALIGN
                else:
                    d.winner = EXTENSION if first.kind == G.EXTENSION else ALIGNMENT
                    d.geo, d.pos = first.geo, first.pos
                    if len(guides.guides) > 1:
                        d.geo2 = guides.guides[1].geo
                    full = full or first.kind == G.EXTENSION
                if full and allow_point and self._aligned_on_point(guides, d, pos):
                    return d      # level with and plumb to the same point: that point (Coincident)
                if full:
                    d.position = pos
                    self._snap_length(d, allow_angle)
                    return d
                if abs(first.direction[0]) <= abs(first.direction[1]):
                    lock_x = True
                else:
                    lock_y = True
                d.position = pos

        if self._snap_length(d, allow_angle):
            return d

        if allow_grid and p.grid and self.grid_size and (not p.grid_shown_only or grid_shown()):
            step = self.grid_size()
            if step and step > 0.0:
                from . import sysopts
                step = step / sysopts.snap_points_per_minor()
                x, y = d.position
                gx, gy = round(x / step) * step, round(y / step) * step
                tol = step / 5
                snapped = False
                if abs(x - gx) < tol and not lock_x:
                    x, snapped = gx, True
                if abs(y - gy) < tol and not lock_y:
                    y, snapped = gy, True
                if snapped:
                    d.winner = {AXIS: AXIS_GRID, AXIS_ALIGN: AXIS_ALIGN_GRID, ALIGNMENT: ALIGNMENT}.get(d.winner, GRID)
                    d.position = (x, y)
        return d

    def _level_from_start(self, cursor, guides):
        """An alignment with another point can pull the end so near to level with (or plumb over) the start that the line
        gets its Horizontal or Vertical, which then puts the end beside the dotted line that was shown. The relation goes
        first: the end stands level with the start from the outset, and only an alignment across it stays."""
        kind = self.axis_band(sub(guides.position, self.reference))
        if kind is None:
            return guides
        flat = {(g.geo, g.pos) for g in guides.guides if g.kind == G.ALIGN_H and g.pos != I.NONE}
        if any(g.kind == G.ALIGN_V and (g.geo, g.pos) in flat for g in guides.guides):
            return guides       # level with and plumb over one point: the end is on that point (_aligned_on_point)
        level = kind == "Horizontal"
        start = G.Guide(G.HORIZONTAL if level else G.VERTICAL, self.reference, (1.0, 0.0) if level else (0.0, 1.0))
        out = G.GuideResult(cursor)
        out.guides = [start]
        out.position = G.project_onto(start, guides.position)
        for g in guides.guides:
            if g.kind == (G.ALIGN_V if level else G.ALIGN_H):
                out.guides.append(g)
                out.crossing = True
        self.current_direction = start
        return out

    def _aligned_on_point(self, guides, d, pos):
        """SolidWorks: where a point's level and plumb alignments cross, the pointer is on that point
        itself, so it lands there as a point snap and gets its Coincident (it used to land on the
        point with no relation: a loose end on top of another)."""
        h = [(g.geo, g.pos) for g in guides.guides if g.kind == G.ALIGN_H and g.pos != I.NONE]
        v = [(g.geo, g.pos) for g in guides.guides if g.kind == G.ALIGN_V and g.pos != I.NONE]
        both = [k for k in h if k in v]
        if not both or not self.p.endpoints:
            return False
        geo, ppos = both[0]
        try:
            q = I.point_of(self.geometry(geo), ppos)
        except Exception:
            return False
        if q is None or dist(q, pos) > 1e-6 * (1.0 + length(q)) + 1e-9:
            return False
        d.winner, d.geo, d.pos, d.geo2 = SKETCH_POINT, geo, ppos, I.GEO_UNDEF
        d.position = q
        d.aligned_points = []
        return True

    def _kind_allowed(self, direction):
        """False for a direction guide whose snap is switched off (Parallel, Perpendicular, Tangent,
        Horizontal/vertical lines) in Options > Relations/Snaps."""
        if direction is None:
            return True
        k = direction.kind
        if k == G.PARALLEL:
            return self.p.parallel
        if k == G.PERPENDICULAR:
            return self.p.perpendicular
        if k == G.ARC_TANGENT:
            return self.p.tangent
        if k in (G.HORIZONTAL, G.VERTICAL):
            return self.p.hv_lines or self._level_reference(k)
        return True

    def _level_reference(self, kind):
        """Option FwQuickParallelLevelLines (off by default): with Horizontal/vertical lines off
        (the Parallel or Perpendicular Quick Snap), a line along or across a level/upright line the
        pointer woke still snaps. The guide finder calls that direction Horizontal/Vertical (SolidWorks'
        rule for level lines), which the switch would otherwise drop, so the Quick Snap did nothing."""
        if not _snap_option(QUICK_LEVEL_OPTION) or not (self.p.parallel or self.p.perpendicular):
            return False
        for geo in list(getattr(self, "woken", ()) or ()):
            try:
                g = self.geometry(geo)
            except Exception:
                continue
            if type(g).__name__ != "LineSegment":
                continue
            dx, dy = abs(g.EndPoint.x - g.StartPoint.x), abs(g.EndPoint.y - g.StartPoint.y)
            if dx <= 1e-9 and dy <= 1e-9:
                continue
            level = dy <= 1e-9 * max(dx, 1.0)
            upright = dx <= 1e-9 * max(dy, 1.0)
            if not (level or upright):
                continue
            along = (kind == G.HORIZONTAL) == level      # the new line runs along the woken line
            if (along and self.p.parallel) or (not along and self.p.perpendicular):
                return True
        return False

    def _quick_snap_active(self, key):
        from .. import quicksnaps
        active = quicksnaps.ONE_SHOT
        return active.key == key and active.sketch is self.sketch

    def _snap_length(self, d, allow_angle):
        p = self.p
        if not allow_angle or not p.length or self.reference is None:
            return False
        # Shift rounds an ordinary line. Choosing Length explicitly asks
        # for the same behavior on this sketch's next entity.
        if not shift_held() and not self._quick_snap_active("Length"):
            return False
        if d.winner not in (FREE, AXIS, AXIS_ALIGN, PARALLEL, PERPENDICULAR, ARC_TANGENT, ARC_RADIAL, ANGLE_STEP):
            return False
        if self.last_guides.crossing:
            return False
        step = self.grid_size() if self.grid_size else 0.0
        along = sub(d.position, self.reference)
        n = length(along)
        if d.winner == AXIS and min(abs(along[0]), abs(along[1])) > 1e-9:
            return False          # extapps162: a line along a sketch axis is snapped to a length (its start is on that axis); one that only meets the axis keeps it
        if not step or not math.isfinite(step) or not step > 0.0 or not n > 0.0:
            return False
        rounded = max(step, round(n / step) * step)
        d.position = add(self.reference, mul(along, rounded / n))
        d.length_snapped = True
        return True

    def _snap_to_object(self, cursor, d, allow_point, allow_edge):
        p = self.p
        if not self.pixel_size > 0.0:
            return False
        geometry = self.current_geometry
        radius = p.radius * self.pixel_size
        q = I.Query(cursor, radius, filter=p.filter, gauge=self.gauge)

        # The curve pass already projects every candidate. Reuse its hits
        # only for the intersection pass of this same pointer event.
        hits = [] if allow_point and q.filter.intersections else None
        # These passes share the exact same center, radius and snapshot.
        # The later check at the final snapped point needs its own query.
        candidates = I.nearby(geometry, cursor, radius * self.gauge.reach)
        near = I.find_curve_candidate(geometry, q, near_curves=hits, candidates=candidates)
        if near.valid():
            self.near_curve = near.geo
            self.wake(near.geo)

        if allow_point and near.valid() and self._quick_jump(cursor, near, d):
            return True

        if allow_point:
            # with the curves in reach, not only the nearest: of two lines that lie on each other each has its midpoint
            q.woken = self.woken + [geo for geo, _curve in hits or () if geo not in self.woken]
            c = self._point_candidate(geometry, q, hits, candidates)
            if c is not None and c.valid():
                d.winner = {I.VERTEX: SKETCH_POINT, I.MIDPOINT: MIDPOINT, I.QUADRANT: QUADRANT,
                            I.INTERSECTION: INTERSECTION}[c.kind]
                d.geo, d.pos, d.geo2 = c.geo, c.pos, c.geo2
                d.position = c.position
                return True

        if not allow_edge:
            return False

        level, plumb = self.gauge.beside((1.0, 0.0), cursor), self.gauge.beside((0.0, 1.0), cursor)
        axis_distance = min(level, plumb)
        # an axis that shows as a dotted line ranks below a curve, as the other dotted lines do: a pixel nearer to it, the end was
        # put beside the curve under the pointer, tied to nothing
        if near.valid() and (near.distance <= axis_distance or axis_shows_as_alignment()):
            entry = (near.geo, self.geometry(near.geo))
            pos = self._circle_point(cursor, entry, d)
            if pos is not None:
                d.position = pos
                return True
            if not self.p.nearest:
                return False         # Nearest off: no snap onto the curve itself
            pos = self._direction_crossing(cursor, entry)
            if pos is None:
                pos = self._level_crossing(near.position, cursor, entry)
            d.position = pos if pos is not None else near.position
            d.winner, d.geo, d.pos, d.geo2 = SKETCH_CURVE, near.geo, I.NONE, I.GEO_UNDEF
            if pos is None or self._is_line(entry):
                self._align_nearer(cursor, entry, d, pos)
            return True
        axis = I.H_AXIS if level <= plumb else I.V_AXIS
        if axis_distance <= radius and axis not in self.excluded:
            pos = self._direction_crossing(cursor, (axis, None))
            if pos is not None:
                d.position = pos
                d.winner, d.geo = SKETCH_CURVE, axis
                self._align_nearer(cursor, (axis, None), d, pos)
                return True
            if self._level_beside_axis(cursor, axis):
                return False      # the guides hold the line level: on the axis it would be drawn at a slant
            d.position = (cursor[0], 0.0) if axis == I.H_AXIS else (0.0, cursor[1])
            d.winner, d.geo = AXIS, axis
            if self._align_on_curve(cursor, (axis, None), d):
                return True   # level with (or plumb to) a woken point: that crossing, not the grid
            return False  # the grid may take the other coordinate
        return False

    def _quick_jump(self, cursor, near, d):
        """A Midpoint, Center Point or Quadrant Quick Snap, SolidWorks' way: the pointer over a
        curve jumps to that curve's midpoint, centre or nearest quadrant (not only when it is
        already near the point)."""
        try:
            from .. import quicksnaps
            key = quicksnaps.ONE_SHOT.key
        except Exception:
            key = None
        if key not in ("Midpoint", "CenterPoint", "Quadrant", "Tangent", "Perpendicular", "Intersection"):
            return False
        entry = (near.geo, self.geometry(near.geo))
        if entry[1] is None or I.is_axis(near.geo):
            return False
        if key in ("Tangent", "Perpendicular", "Intersection"):
            return self._quick_jump_to(key, cursor, entry, d)
        if key == "CenterPoint":
            g = entry[1]
            c = getattr(g, "Center", None)
            if c is None or isinstance(g, Part.LineSegment):
                return False
            d.winner, d.geo, d.pos, d.geo2 = SKETCH_POINT, near.geo, I.MID, I.GEO_UNDEF
            d.position = (c.x, c.y)
            return True
        if key == "Midpoint" and isinstance(entry[1], Part.BSplineCurve):
            # Only for an explicit jump. A closed spline has no unique
            # starting point, and the parameter midpoint is not half length.
            spline = entry[1]
            try:
                if spline.isClosed() or spline.isPeriodic():
                    return False
                saved = getattr(self, "_spline_half", None)
                if (saved and saved[0] is self.current_geometry and saved[1] == near.geo
                        and saved[2].isSame(spline, 1e-10, 1e-10)):
                    d.winner, d.geo, d.pos, d.geo2 = MIDPOINT, near.geo, I.NONE, I.GEO_UNDEF
                    d.position = saved[3]
                    return True
                edge = spline.toShape()
                t = edge.getParameterByLength(edge.Length * .5)
                if not spline.FirstParameter < t < spline.LastParameter:
                    return False
                point = spline.value(t)
            except Exception as error:
                _fw_log("snap.py:spline midpoint", error)
                return False
            d.winner, d.geo, d.pos, d.geo2 = MIDPOINT, near.geo, I.NONE, I.GEO_UNDEF
            d.position = (point.x, point.y)
            self._spline_half = (self.current_geometry, near.geo, spline.copy(), d.position)
            return True
        if key == "Midpoint" and isinstance(entry[1], Part.ArcOfEllipse):
            # Explicit jump only. An ellipse's parameter does not advance
            # uniformly with distance. Reuse the parameter while hovering,
            # evaluating the current placement and axes on every move.
            arc = entry[1]
            try:
                shape = (arc.MajorRadius, arc.MinorRadius, arc.FirstParameter, arc.LastParameter)
                saved = getattr(self, "_ellipse_half", None)
                if saved and saved[0] == shape:
                    t = saved[1]
                else:
                    edge = arc.toShape()
                    t = edge.getParameterByLength(edge.Length * 0.5)
                    if not arc.FirstParameter < t < arc.LastParameter:
                        return False
                    self._ellipse_half = (shape, t)
                point = arc.value(t)
            except Exception as error:
                _fw_log("snap.py:ellipse midpoint", error)
                return False
            d.winner, d.geo, d.pos, d.geo2 = MIDPOINT, near.geo, I.NONE, I.GEO_UNDEF
            d.position = (point.x, point.y)
            return True
        kind = I.MIDPOINT if key == "Midpoint" else I.QUADRANT
        # The normal inference list merges coincident targets, preferring
        # Quadrant. An explicit Midpoint request must keep the arc midpoint.
        filt = I.Filter(midpoints=kind == I.MIDPOINT, quadrants=kind == I.QUADRANT)
        cands = [c for c in I.virtual_points(entry, filt) if c.kind == kind]
        if not cands:
            return False
        c = min(cands, key=lambda c: dist(c.position, cursor))
        d.winner = MIDPOINT if kind == I.MIDPOINT else QUADRANT
        d.geo, d.pos, d.geo2 = c.geo, c.pos, c.geo2
        d.position = c.position
        return True

    def _quick_jump_to(self, key, cursor, entry, d):
        """fix235: the Tangent, Perpendicular and Intersection Quick Snaps, as Midpoint's: the
        pointer anywhere over a curve takes the end to that curve's tangent point (from the line's
        start), the foot of the perpendicular, or the nearest crossing with another sketch curve."""
        g = entry[1]
        if key == "Intersection":
            # The entries list is a snapshot shared across pointer moves.
            # Only reuse crossings for this curve in this exact snapshot.
            saved = getattr(self, "_quick_crossings", None)
            points = None
            if saved and saved[0] is self.current_geometry and saved[1] == entry[0]:
                try:
                    if saved[2] is g or saved[2].isSame(g, 1e-9, 1e-9):
                        points = saved[3]
                except Exception:
                    pass
            if points is None:
                points = []
                for other in I.crossing_candidates(self.current_geometry, entry):
                    if other[0] == entry[0] or other[1] is None or I.is_axis(other[0]) or is_model_geo(other[0]):
                        continue
                    try:
                        crossings = I.intersections(entry, other)
                    except Exception:
                        continue
                    for x in crossings:
                        points.append((x, other[0]))
                self._quick_crossings = (self.current_geometry, entry[0], g, points)
            best = None
            for x, geo in points:
                dd = dist(x, cursor)
                if best is None or dd < best[0]:
                    best = (dd, x, geo)
            if best is None:
                return False
            d.winner, d.geo, d.pos, d.geo2 = INTERSECTION, entry[0], I.NONE, best[2]
            d.position = best[1]
            return True
        if self.reference is None or is_part_edge(entry[0]):
            return False
        if key == "Tangent" and type(g) in (Part.Ellipse, Part.ArcOfEllipse):
            # The one-shot command explicitly asks for this contact even
            # when automatic curve tangents are disabled.
            points = G.curve_tangent_points(self.reference, g)
            if not points:
                return False
            d.winner, d.geo, d.pos, d.geo2 = TANGENT_POINT, entry[0], I.NONE, I.GEO_UNDEF
            d.position = min(points, key=lambda p: dist(p, cursor))
            d.ellipse_tangent_jump = True
            return True
        if type(g) in (Part.Circle, Part.ArcOfCircle) or (key == "Tangent" and G.is_tangent_curve(g)
                                                          and G.curve_tangent_on()):
            want = G.CirclePoint.TANGENT if key == "Tangent" else G.CirclePoint.NORMAL
            cands = [cp for cp in G.circle_points(self.reference, entry) if cp.kind == want]
            if not cands:
                return False
            cp = min(cands, key=lambda cp: dist(cp.position, cursor))
            d.winner = TANGENT_POINT if key == "Tangent" else NORMAL_POINT
            d.geo, d.pos, d.geo2 = entry[0], I.NONE, I.GEO_UNDEF
            d.position = cp.position
            return True
        if key == "Perpendicular" and type(g) in (Part.Ellipse, Part.ArcOfEllipse):
            # An interior anchor can have four normals. Choose by cursor,
            # without extending a trimmed arc or accepting a zero-length line.
            try:
                start = App.Vector(self.reference[0], self.reference[1], 0)
                feet = []
                for t in g.projectPoint(start, "Parameter"):
                    if not g.FirstParameter <= t <= g.LastParameter:
                        continue
                    point = g.value(t)
                    offset = point - start
                    if offset.Length <= 1e-9 * (1.0 + g.MajorRadius):
                        continue
                    if abs(offset.dot(g.tangent(t)[0])) <= 1e-7 * offset.Length:
                        feet.append((point.x, point.y))
            except Exception as error:
                _fw_log("snap.py:ellipse normal", error)
                return False
            if not feet:
                return False
            d.winner, d.geo, d.pos, d.geo2 = NORMAL_POINT, entry[0], I.NONE, I.GEO_UNDEF
            d.position = min(feet, key=lambda p: dist(p, cursor))
            return True
        if key == "Perpendicular" and type(g) is Part.LineSegment:
            a, b = (g.StartPoint.x, g.StartPoint.y), (g.EndPoint.x, g.EndPoint.y)
            along = sub(b, a)
            n2 = dot(along, along)
            if not n2 > 0.0:
                return False
            t = dot(sub(self.reference, a), along) / n2
            if not -1e-9 <= t <= 1.0 + 1e-9:
                return False       # the foot is off the line
            foot = add(a, mul(along, t))
            if dist(foot, self.reference) <= 1e-9 * (1.0 + length(foot)):
                return False       # the line starts on it
            d.winner, d.geo, d.pos, d.geo2 = NORMAL_POINT, entry[0], I.NONE, I.GEO_UNDEF
            d.position = foot
            return True
        return False

    def _mirror_points(self):
        """Points a drawn line may have at its middle: the origin, and the ends and centres of the
        curves the pointer woke."""
        pts = [((0.0, 0.0), -1, I.START)]
        for geo in self.woken:
            g = self.geometry(geo)
            if g is None:
                continue
            for pos in ((I.MID,) if not isinstance(g, Part.LineSegment) else (I.START, I.END)):
                try:
                    v = I.point_of(g, pos)
                except Exception:
                    v = None
                if v is not None:
                    pts.append(((v[0], v[1]), geo, pos))
        return pts

    def _mirror_midpoint(self, cursor, d):
        """SolidWorks: a line dragged across the origin (or a woken point) lights that point when the
        pointer reaches the mirror of the start, and the end lands there with a Midpoint relation
        (Engine Cover 2:41-2:44). Only over empty space, the axes or the grid: a real point wins."""
        if not getattr(self, "mirror_midpoint", False) or self.reference is None or not self.pixel_size > 0.0:
            return False
        if d.winner not in (FREE, AXIS, AXIS_GRID, GRID) and not (d.winner == SKETCH_CURVE and d.geo in (I.H_AXIS, I.V_AXIS)):
            return False
        a = self.reference
        tol = self.p.radius * self.pixel_size
        best = None
        for (px, py), geo, pos in self._mirror_points():
            if self.gauge.gap((px, py), a) <= tol:
                continue
            m = (2.0 * px - a[0], 2.0 * py - a[1])
            dd = self.gauge.gap(m, cursor)
            if dd <= tol and (best is None or dd < best[0]):
                best = (dd, m, geo, pos)
        if best is None:
            return False
        d.position = best[1]
        d.winner, d.geo, d.pos, d.geo2 = LINE_MIDPOINT, best[2], best[3], I.GEO_UNDEF
        d.aligned_points = []
        return True

    def _is_line(self, entry):
        try:
            return type(entry[1]) is Part.LineSegment
        except Exception:
            return False

    def _align_on_curve(self, cursor, entry, d):
        """On a curve (or along the drawing direction lying on it), the point also slides to where a
        dotted inference line from a woken point crosses that curve, as SolidWorks does: drawing up from
        the origin, the end stops level with a circle's centre the pointer passed over."""
        if not self.p.guides.alignments or not self.pixel_size > 0.0:
            return False
        q = self.guide_query(cursor)
        q.filter.directions = q.filter.parallels = q.filter.extensions = q.filter.angles = False
        try:
            res = G.find_guides(self.current_geometry, q)
        except Exception:
            return False
        best, found, guide = self.p.radius * self.pixel_size * G.SQRT2, None, None
        for g in res.guides:
            if g.kind not in (G.ALIGN_H, G.ALIGN_V):
                continue
            for x in I.intersect_line(g.origin, g.direction, entry):
                dd = self.gauge.gap(x, cursor)
                if dd <= best:
                    best, found, guide = dd, x, g
        if found is None:
            return False
        d.position = found
        if guide.pos != I.NONE:
            d.aligned_points.append((guide.geo, guide.pos, guide.kind == G.ALIGN_H))
        self.last_guides = G.GuideResult(cursor)
        self.last_guides.guides = [guide]
        self.last_guides.position = found
        return True

    def _align_nearer(self, cursor, entry, d, along):
        """fix274: where the drawing direction (level or upright from the last point) crosses the curve,
        a woken point's dotted line moves the end only when its crossing is nearer the pointer: the
        level line beat a midpoint 5 px below (Beginners-1 3:50, top line onto the origin's plumb line)."""
        if along is None:
            return self._align_on_curve(cursor, entry, d)
        kept, marks = d.position, len(d.aligned_points)
        if self._align_on_curve(cursor, entry, d) and self.gauge.gap(d.position, cursor) > self.gauge.gap(kept, cursor) + 1e-12:
            d.position = kept
            del d.aligned_points[marks:]
            self.last_guides = G.GuideResult(cursor)
            return False
        return True

    def _direction_crossing(self, cursor, entry):
        if not self.current_direction.valid() or not self.pixel_size > 0.0:
            return None
        best, found = self.p.radius * self.pixel_size, None
        for x in I.intersect_line(self.current_direction.origin, self.current_direction.direction, entry):
            dd = self.gauge.gap(x, cursor)
            if dd <= best:
                best, found = dd, x
        return found

    def _level_crossing(self, point, cursor, entry):
        """The pointer is outside the level (plumb) band but its nearest point on the curve is in it: where
        the level line itself crosses the curve, when that is within reach. On the curve beside it the end
        would look level and be neither level nor Horizontal."""
        if not self._anchored or self.reference is None or not self.pixel_size > 0.0:
            return None
        kind = self.axis_band(sub(point, self.reference))
        if kind is None:
            return None
        best, found = self.p.radius * self.pixel_size, None
        for x in I.intersect_line(self.reference, (1.0, 0.0) if kind == "Horizontal" else (0.0, 1.0), entry):
            dd = self.gauge.gap(x, cursor)
            if dd <= best:
                best, found = dd, x
        return found

    def _level_beside_axis(self, cursor, axis):
        """A line that starts a little beside the X (Y) axis and runs along it: it gets Horizontal (Vertical),
        so its end is level with its start, not on the axis, where it would only move away at the click."""
        if not self._anchored or self.reference is None or not self.current_direction.valid():
            return False
        level = axis == I.H_AXIS
        off = self.reference[1 if level else 0]
        along = self.current_direction.direction
        if abs(off) <= 1e-7 or abs(along[1 if level else 0]) > 1e-9:
            return False
        end = (cursor[0], 0.0) if level else (0.0, cursor[1])
        return self.axis_band(sub(end, self.reference)) == ("Horizontal" if level else "Vertical")

    def _circle_point(self, cursor, entry, d):
        if self.reference is None or not self.p.guides.directions or not self.pixel_size > 0.0:
            return None
        if is_part_edge(entry[0]):
            # SolidWorks infers tangent and normal points on sketch arcs and circles only; a line
            # ending on a part's round edge gets Coincident there (tester E14B-03: toe to crown)
            return None
        best, found = self.p.radius * self.pixel_size, None
        for cp in G.circle_points(self.reference, entry):
            dd = self.gauge.gap(cp.position, cursor)
            if dd <= best:
                best, found = dd, cp
        if found is None:
            return None
        if not (self.p.tangent if found.kind == G.CirclePoint.TANGENT else self.p.perpendicular):
            return None
        d.winner = TANGENT_POINT if found.kind == G.CirclePoint.TANGENT else NORMAL_POINT
        d.geo, d.pos, d.geo2 = entry[0], I.NONE, I.GEO_UNDEF
        return found.position

    # --- what the click uses -------------------------------------------------------------------
    def last_decision_at(self, position):
        if self.last is None:
            return None
        tol = 1e-9 * (1.0 + length(position))
        return self.last if dist(self.last.position, position) <= tol else None

    def last_direction_guide_along(self, direction):
        if self.last is None or not self.current_direction.valid():
            return None
        n = length(direction)
        if not n > 0.0:
            return None
        u = mul(direction, 1.0 / n)
        sine = u[0] * self.current_direction.direction[1] - u[1] * self.current_direction.direction[0]
        return self.current_direction if abs(sine) <= 1e-9 else None

    def last_alignments_at(self, position):
        """(horizontal, vertical): alignments that only placed the point, for the white glyphs."""
        if self.p.alignment_adds_relation or self.last_decision_at(position) is None \
                or self.last.winner in (SUPPRESSED, DISABLED):
            return False, False
        # the extension of a level (or upright) line is also level with (or plumb over) its end, and shows as that
        ends = [g for g in self.last_guides.guides if g.kind == G.EXTENSION and not self.p.extension_adds_relation]
        h = any(g.kind == G.ALIGN_H for g in self.last_guides.guides) or any(abs(g.direction[1]) <= 1e-9 for g in ends)
        v = any(g.kind == G.ALIGN_V for g in self.last_guides.guides) or any(abs(g.direction[0]) <= 1e-9 for g in ends)
        return h, v

    def axis_alignment_at(self, d, suggestions=()):
        """(horizontal, vertical) for a point placed on the X (horizontal) or Y (vertical) axis away from
        the origin with no relation to that axis: SolidWorks' white alignment glyph (no axis lines there)."""
        try:
            if not axis_shows_as_alignment() or d.winner not in (SKETCH_CURVE, AXIS, AXIS_GRID) \
                    or d.geo not in (I.H_AXIS, I.V_AXIS):
                return False, False
            if not self.pixel_size > 0.0 or dist(d.position, (0.0, 0.0)) <= 2.0 * self.p.radius * self.pixel_size:
                return False, False
            if any(getattr(s, "geo", None) == d.geo or getattr(s, "geo2", None) == d.geo for s in suggestions):
                return False, False
            return d.geo == I.H_AXIS, d.geo == I.V_AXIS
        except Exception as _fw_err:
            _fw_log("fwsketch/snap.py:axis_alignment_at", _fw_err)
            return False, False

    # --- what is drawn -----------------------------------------------------------------------
    def markers(self, d):
        """(hints, active): hollow markers for the midpoint/quadrants of the curve near the
        pointer, a filled one where the point will go."""
        hints, active = [], []
        self.quadrant_marks = []
        if d.winner in (SUPPRESSED, DISABLED):
            return hints, active
        w = d.winner
        if w in (MIDPOINT, QUADRANT, INTERSECTION, SKETCH_POINT, TANGENT_POINT, NORMAL_POINT, SKETCH_CURVE, AXIS, AXIS_GRID):
            # on the sketch's X or Y axis the point is level with (or plumb over) the origin, no more: the white
            # symbol and the dotted line say so, and SolidWorks shows no dot there (shots 32, 34, 35)
            if not (w in (SKETCH_CURVE, AXIS, AXIS_GRID) and d.geo in (I.H_AXIS, I.V_AXIS) and axis_shows_as_alignment()):
                active.append(d.position)
        elif w == LINE_MIDPOINT and self.reference is not None:
            # the lit point is the one at the line's middle (SolidWorks shows it orange)
            active.append(((d.position[0] + self.reference[0]) / 2.0, (d.position[1] + self.reference[1]) / 2.0))
        elif w in (ALIGNMENT, EXTENSION, PARALLEL, PERPENDICULAR, ARC_TANGENT, ARC_RADIAL, ANGLE_STEP,
                   AXIS_ALIGN, AXIS_ALIGN_GRID) and self.last_guides.crossing:
            active.append(d.position)
        # SolidWorks marks the quadrants of the circles and arcs the pointer woke with small yellow
        # diamonds while a tool runs (triple clamp 2:20, 13:44); the other hints stay hollow dots
        quads = []
        if self.pixel_size > 0.0 and (self.p.filter.midpoints or self.p.filter.quadrants):
            seen = []
            for geo in [self.near_curve] + list(self.woken):
                if geo == I.GEO_UNDEF or geo in seen:
                    continue
                seen.append(geo)
                g = self.geometry(geo)
                if g is None:
                    continue
                for pt in I.virtual_points((geo, g), self.p.filter):
                    if active and dist(pt.position, active[0]) <= 1e-9 * (1.0 + length(pt.position)):
                        continue
                    if pt.kind == I.QUADRANT:
                        quads.append(pt.position)
                    elif geo == self.near_curve:
                        hints.append(pt.position)
        self.quadrant_marks = quads
        return hints, active

    def guide_lines(self, d):
        """(candidate_lines, relation_lines, snap_lines), each a list of ((x, y), (x, y))."""
        candidates, relations, snaps = [], [], []
        if not self.pixel_size > 0.0 or d.winner in (SUPPRESSED, DISABLED):
            return candidates, relations, snaps
        box = self.view_box() if self.view_box else None
        overhang = 40.0 * self.pixel_size
        locked = [None]

        def across(a, b, lines):
            # SolidWorks draws an inference line from the point it comes from to a little past the
            # pointer, never across the whole view (tester E13-13 on the dark floor)
            along = sub(b, a)
            n = length(along)
            if n <= 0.0:
                return
            lines.append((a, add(b, mul(along, overhang / n))))

        def toward(origin, direction, lines):
            """A short line along direction from origin to the pointer's foot on it, and a little past."""
            n = length(direction)
            if n <= 0.0:
                return
            u = mul(direction, 1.0 / n)
            t = dot(sub(d.position, origin), u)
            if abs(t) <= overhang:
                t = overhang if t >= 0.0 else -overhang
            across(origin, add(origin, mul(u, t)), lines)

        def relation(a, b):
            # the relation in use runs on past the point it comes from too (shot 35: the
            # horizontal line passes its start), not only past the pointer
            along = sub(b, a)
            n = length(along)
            if n > 0.0:
                relations.append((sub(a, mul(along, overhang / n)), add(b, mul(along, overhang / n))))
            locked[0] = along

        def segment(a, b):
            if dist(a, b) > 0.0:
                snaps.append((a, b))

        if d.winner in (TANGENT_POINT, NORMAL_POINT) and self.reference is not None:
            relation(self.reference, d.position)
        elif d.winner in (SKETCH_CURVE, AXIS, AXIS_GRID) and self.current_direction.valid():
            cd = self.current_direction
            along = sub(d.position, cd.origin)
            off = abs(along[0] * cd.direction[1] - along[1] * cd.direction[0])
            if off <= 1e-9 * (1.0 + length(along)) and dot(along, cd.direction) > 0.0:
                relation(cd.origin, d.position)
        for g in self.last_guides.guides:
            if g.is_direction():
                if g.adds_relation():
                    relation(g.origin, d.position)
                else:
                    across(g.origin, d.position, snaps)
            elif g.kind == G.EXTENSION:
                if self.p.extension_adds_relation:
                    relation(g.origin, d.position)
                else:
                    segment(g.origin, d.position)
            elif self.p.alignment_adds_relation and g.pos != I.NONE:
                relation(g.origin, d.position)
            else:
                segment(g.origin, d.position)
        if d.winner in (SKETCH_CURVE, AXIS, AXIS_GRID) and d.geo in (I.H_AXIS, I.V_AXIS) \
                and dist(d.position, (0.0, 0.0)) > 2.0 * self.p.radius * self.pixel_size \
                and not any(dist(a, (0.0, 0.0)) <= 1e-9 for a, _ in snaps):
            # level with (or plumb over) the origin: the sketch has no axis lines, so SolidWorks draws
            # the dotted line from the origin to the pointer (Beginners-1 0:24, Engine Cover 2:41)
            segment((0.0, 0.0), d.position)
        # before the first point is placed SolidWorks shows the preview and the badge only: no
        # candidate directions; after it, each one a short line to the pointer's foot on it
        for c in (self.current_candidates if self.reference is not None else ()):
            if locked[0] is not None:
                sine = abs(c.direction[0] * locked[0][1] - c.direction[1] * locked[0][0])
                if sine <= 1e-9 * (1.0 + length(locked[0])):
                    continue
            toward(c.origin, c.direction, candidates)
        if d.winner == MIDPOINT and self.p.midpoint_guides:
            g = self.geometry(d.geo)
            if type(g) is Part.LineSegment:
                a, b = (g.StartPoint.x, g.StartPoint.y), (g.EndPoint.x, g.EndPoint.y)
                along = sub(b, a)
                if length(along) > 0.0:
                    across(a, b, candidates)
                    toward(d.position, (-along[1], along[0]), candidates)
        if box is not None and sw2024_inference_lines():
            # SolidWorks 2024 (our shot, line from a circle's quadrant): the candidate through the
            # point and the relation in use both run across the whole view
            def full(lines):
                out = []
                for a, b in lines:
                    seg = G.line_across_box(a, sub(b, a), box)
                    out.append(seg if seg is not None else (a, b))
                return out
            candidates, relations = full(candidates), full(relations)
        return candidates, relations, snaps
