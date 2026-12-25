# SPDX-License-Identifier: LGPL-2.1-or-later
"""The tools' own drawing in the 3D view: preview, inference lines, snap markers, readout text.

Coin nodes in an SoAnnotation (drawn over the sketch, never picked), in the sketch's own
coordinates through the edit transform. Colours and line patterns follow the FreeWorks C++
(EditModeCoinManagerParameters) and the Sketcher view parameters when set."""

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

from . import overpart

VIEW_GROUP = "User parameter:BaseApp/Preferences/View"   # FreeCAD keeps the Sketcher colours here, the add-on writes ours here too
# Defaults as the FreeWorks C++: faint candidate lines, the relation in use, snap-only lines.
DEFAULT_COLORS = {"SnapGuideCandidateColor": (0.90, 0.93, 0.63), "SnapGuideRelationColor": (0.41, 0.37, 0.89),
                  "SnapGuideSnapColor": (0.41, 0.37, 0.89), "CursorTextColor": (0.0, 0.0, 1.0),
                  "PreselectColor": (1.0, 0.55, 0.0), "CreateLineColor": (1.0, 1.0, 1.0),
                  "ConstructionColor": (0.0, 0.0, 0.86),
                  # SolidWorks' inference dot on the point the pointer snaps to: orange, not the yellow
                  # preselection (tester, Beginners 1 on the dark background)
                  "SnapPointColor": (1.0, 0.55, 0.0)}
# SolidWorks 2024 on our PC (solidworks-study shots 34-35) and the 2026 recording: the candidates
# dotted, the relation in use a SOLID blue line, an alignment that only places the point dotted blue.
CANDIDATE_PATTERN, LOCKED_PATTERN, SNAP_PATTERN = 0x9249, 0xFFFF, 0xAAAA
SW_READOUTS_OPTION = "FwSketchReadoutsSW"   # Mod/Sketcher/Snap bool, default on
# SolidWorks' Polygon preview: the whole polygon and its radius line in yellow (solidworks-study shot 42a)
POLYGON_PREVIEW_COLOR = (1.0, 1.0, 0.0)


def sw_readouts():
    """(on by default) Tool readouts and previews as SolidWorks shows them (SKETCHGAP-1217):
    Centerpoint Arc "A = 90°" (SW-READ-snap-gui-02 G1), 3 Point Corner Rectangle width "d = 0.8"
    (FINDINGS shot 39), Polygon "0.79, 0°" with a yellow preview and its radius line (shot 42a).
    False = the earlier readouts and preview."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/Sketcher/Snap").GetBool(SW_READOUTS_OPTION, True)
    except Exception:
        return True


# the small yellow diamonds SolidWorks puts on the quadrants of a woken circle or arc
QUADRANT_COLOR = (1.0, 0.92, 0.16)
# midsnap r1: a line the pointer snaps to at its midpoint, as SolidWorks draws it (shots 33, 35): pale dotted line
# (light blue dots on pale green), blue squares on its ends, a yellow square on its midpoint, dark square edges
WAKE_BASE_COLOR = (0xA4 / 255.0, 0xDA / 255.0, 0xBC / 255.0)
WAKE_DOT_COLOR = (0x4F / 255.0, 0xA8 / 255.0, 0xE8 / 255.0)
WAKE_DOT_PATTERN = 0xCCCC
WAKE_END_COLOR = (0x55 / 255.0, 0xA8 / 255.0, 0xFF / 255.0)
WAKE_MID_COLOR = (0xFD / 255.0, 0xFD / 255.0, 0x13 / 255.0)
WAKE_EDGE_COLOR = (0x1E / 255.0, 0x2A / 255.0, 0x3A / 255.0)
CONSTRUCTION_PATTERN = 0xFFCC  # dash-dot, as the look sets for construction lines
# SolidWorks' "Item Conflicts" yellow and "Item is Unsolvable" red (packages 26 and 34)
CONFLICT_COLOR = (0xD6 / 255.0, 0xE4 / 255.0, 0x0C / 255.0)


def _packed(name, default):
    """(r, g, b) 0-1 of View/<name> (0xRRGGBBAA), or default when unset."""
    try:
        packed = App.ParamGet(VIEW_GROUP).GetUnsigned(name, 0)
    except Exception:
        packed = 0
    if not packed:
        return default
    return ((packed >> 24) & 0xFF) / 255.0, ((packed >> 16) & 0xFF) / 255.0, ((packed >> 8) & 0xFF) / 255.0


def middle_ticks(middle, pixel):
    """The two pairs of short strokes SolidWorks 2024 draws beside the yellow square on the middle of a lit line, up
    left and down right of it whichever way the line runs (shots 33 to 35), as point pairs in the sketch."""
    out = []
    for side in (-1.0, 1.0):
        for off in (-2.0, 2.0):
            a, b = 5.0, 12.0
            out.append([(middle[0] + (side * t + off) * 0.7071 * pixel, middle[1] - (side * t - off) * 0.7071 * pixel) for t in (a, b)])
    return out


def conflict_color():
    """View/OverDefinedColor, the colour the look's settings page sets; SolidWorks' yellow."""
    return _packed("OverDefinedColor", CONFLICT_COLOR)


def unsolvable_color():
    """View/UnsolvableColor; SolidWorks' red."""
    return _packed("UnsolvableColor", UNSOLVABLE_COLOR)


def ghost_color():
    """View/DragGhostColor (0xRRGGBBAA, package 35) as (r, g, b) 0-1; light grey when unset."""
    try:
        packed = App.ParamGet("User parameter:BaseApp/Preferences/View").GetUnsigned("DragGhostColor", 0x9E9E9EFF)
    except Exception:
        packed = 0x9E9E9EFF
    return ((packed >> 24) & 0xFF) / 255.0, ((packed >> 16) & 0xFF) / 255.0, ((packed >> 8) & 0xFF) / 255.0
UNSOLVABLE_COLOR = (0xEB / 255.0, 0.0, 0x08 / 255.0)
# SolidWorks' "Dangling" brown: geometry whose relation or dimension lost the model edge it was to
DANGLING_COLOR = (0x9C / 255.0, 0x5A / 255.0, 0x1E / 255.0)


def dangling_color():
    """View/DanglingColor; SolidWorks' brown."""
    return _packed("DanglingColor", DANGLING_COLOR)


# SolidWorks 2024 colours read from our 12-04 screenshot (light background): the relation in use
# dotted slate grey, the line being drawn sketch blue (option Snap/FwInferenceLinesSW2024)
SW2024_COLORS = {"SnapGuideRelationColor": (0x7C / 255.0, 0x7E / 255.0, 0x8D / 255.0),
                 "CreateLineColor": (0x65 / 255.0, 0x6A / 255.0, 0xAF / 255.0)}


def _sw2024():
    try:
        from .snap import sw2024_inference_lines
        return sw2024_inference_lines()
    except Exception:
        return False


def color(name):
    """(r, g, b) of a Sketcher view colour parameter (packed 0xRRGGBBAA), or the default."""
    try:
        packed = App.ParamGet(VIEW_GROUP).GetUnsigned(name, 0)
    except Exception:
        packed = 0
    if packed:
        return ((packed >> 24) & 0xFF) / 255.0, ((packed >> 16) & 0xFF) / 255.0, ((packed >> 8) & 0xFF) / 255.0
    if name in SW2024_COLORS and _sw2024():
        return SW2024_COLORS[name]
    return DEFAULT_COLORS[name]


def _marker(kind, size, ratio=1.0):
    """Coin marker index of a dot size logical pixels across: bigger on a 150 % or 200 % screen, as
    the inference lines and SolidWorks' dots are (Coin draws markers in device pixels)."""
    from pivy import coin
    fixed = getattr(coin.SoMarkerSet, "%s_%d_%d" % (kind, size, size))
    try:
        ratio = float(ratio or 1.0)
    except Exception:
        ratio = 1.0
    if ratio <= 1.05:
        return fixed
    px = int(size * ratio + 1e-6)
    px += 0 if px % 2 else 1            # odd sizes keep the dot on the point: 9 -> 13 at 150 %, 19 at 200 %
    try:
        import FreeCADGui as Gui
        return Gui.getMarkerIndex(kind, px)
    except Exception:
        return fixed


def readout_font(ratio=1.0):
    """(family, size in device pixels) of the readout beside the pointer: the UI font."""
    try:
        from PySide import QtGui, QtWidgets
        font = QtWidgets.QApplication.font()
        px = QtGui.QFontMetricsF(font).height()
        return font.family(), float(max(12.0, px * max(1.0, float(ratio or 1.0))))
    except Exception:
        return "Sans", 14.0 * max(1.0, float(ratio or 1.0))


class Scene:
    """Line sets: candidates, relations, snaps (inference lines), preview, construction (preview
    of construction geometry), hover (the part's edge under the pointer, preselect colour). Marker
    sets: hints (hollow), active (filled), points, hover, middles (yellow squares); wake_* = a lit line (midsnap r1).
    One text readout."""

    def __init__(self, view, matrix, ratio):
        from pivy import coin
        self.coin = coin
        self.view = view
        self.matrix = matrix
        self.root = coin.SoAnnotation()
        pick = coin.SoPickStyle()
        pick.style = coin.SoPickStyle.UNPICKABLE
        light = coin.SoLightModel()
        light.model = coin.SoLightModel.BASE_COLOR
        self.root.addChild(pick)
        self.root.addChild(light)
        # Setting an unchanged Coin field schedules another scene redraw.
        # Keep only the last rendered coordinates in this tool's own scene.
        self._lines = {}
        self._points = {}
        self._label = None
        self.sets = {}
        sw = _sw2024()
        for name, pattern, col, width in (
                ("candidates", LOCKED_PATTERN if sw else CANDIDATE_PATTERN, color("SnapGuideCandidateColor"), 1),
                ("relations", CANDIDATE_PATTERN if sw else LOCKED_PATTERN, color("SnapGuideRelationColor"), 1),
                # alignments, extensions, angle steps (they only place the point): SolidWorks draws
                # them dotted in the same blue as the relation in use, from the point to the
                # pointer (shot 34: the origin's plumb line with the white glyph)
                ("snaps", SNAP_PATTERN, color("SnapGuideSnapColor"), 1),
                ("construction", CONSTRUCTION_PATTERN, color("ConstructionColor"), 1),
                ("preview", 0xFFFF, color("CreateLineColor"), 2),
                ("previewsw", 0xFFFF, POLYGON_PREVIEW_COLOR, 2),
                ("hover", 0xFFFF, color("PreselectColor"), 3),
                ("conflict", 0xFFFF, conflict_color(), 2),
                ("unsolvable", 0xFFFF, unsolvable_color(), 2),
                ("dangling", 0xFFFF, dangling_color(), 2),
                ("ghost", 0xFFFF, ghost_color(), 1),
                ("wake_base", 0xFFFF, WAKE_BASE_COLOR, 2),
                ("wake_dots", WAKE_DOT_PATTERN, WAKE_DOT_COLOR, 2),
                ("wake_ticks", 0xFFFF, color("CursorTextColor"), 1)):
            sep = coin.SoSeparator()
            c = coin.SoBaseColor()
            c.rgb = col
            style = coin.SoDrawStyle()
            style.lineWidth = width * ratio
            style.linePattern = pattern
            style.linePatternScaleFactor = max(1, int(round(2 * ratio)))
            co = coin.SoCoordinate3()
            co.point.setNum(0)
            ls = coin.SoLineSet()
            ls.numVertices.setNum(0)
            for n in (c, style, co, ls):
                sep.addChild(n)
            self.root.addChild(sep)
            self.sets[name] = (co, ls)
        self.markers = {}
        for name, col, marker in (("hints", color("CursorTextColor"), _marker("CIRCLE_LINE", 9, ratio)),
                                  ("quadrants", QUADRANT_COLOR, _marker("DIAMOND_FILLED", 7, ratio)),
                                  ("active", color("SnapPointColor"), _marker("CIRCLE_FILLED", 9, ratio)),
                                  ("points", color("CreateLineColor"), _marker("CIRCLE_FILLED", 7, ratio)),
                                  ("hover", color("PreselectColor"), _marker("CIRCLE_FILLED", 9, ratio)),
                                  ("conflict", conflict_color(), _marker("CIRCLE_FILLED", 7, ratio)),
                                  ("unsolvable", unsolvable_color(), _marker("CIRCLE_FILLED", 7, ratio)),
                                  ("dangling", dangling_color(), _marker("CIRCLE_FILLED", 7, ratio)),
                                  ("wake_edges", WAKE_EDGE_COLOR, _marker("SQUARE_FILLED", 9, ratio)),
                                  ("wake_ends", WAKE_END_COLOR, _marker("SQUARE_FILLED", 7, ratio)),
                                  ("wake_mid", WAKE_MID_COLOR, _marker("SQUARE_FILLED", 7, ratio)),
                                  ("middle_edges", WAKE_EDGE_COLOR, _marker("SQUARE_FILLED", 9, ratio)),
                                  ("middles", WAKE_MID_COLOR, _marker("SQUARE_FILLED", 7, ratio))):
            sep = coin.SoSeparator()
            c = coin.SoBaseColor()
            c.rgb = col
            co = coin.SoCoordinate3()
            co.point.setNum(0)
            ms = coin.SoMarkerSet()
            ms.markerIndex = marker
            ms.numPoints = 0
            for n in (c, co, ms):
                sep.addChild(n)
            self.root.addChild(sep)
            self.markers[name] = (co, ms)
        # the readout beside the pointer (length and angle, width and height, radius)
        sep = coin.SoSeparator()
        c = coin.SoBaseColor()
        c.rgb = color("CursorTextColor")
        self.text_tr = coin.SoTranslation()
        # the application's font at its own size (Coin's default is a small bitmap font that reads as
        # faint grey on a 200 % screen); SolidWorks' readout is the UI font
        font = coin.SoFont()
        font.name, font.size = readout_font(ratio)
        self.text = coin.SoText2()
        self.text.string = ""
        for n in (c, self.text_tr, font, self.text):
            sep.addChild(n)
        self.root.addChild(sep)
        overpart.add(view, self.root)

    def g(self, p):
        v = self.matrix.multVec(App.Vector(p[0], p[1], 0))
        return (v.x, v.y, v.z)

    @staticmethod
    def _values(field, old, new):
        # Coin grows a multi-field on setValues, but a shorter write
        # leaves the old tail. Only shrink it explicitly in that case.
        if new:
            field.setValues(0, len(new), new)
        if len(new) < len(old):
            field.setNum(len(new))

    def lines(self, name, polylines):
        """polylines: a list of point lists (a pair = one segment)."""
        co, ls = self.sets[name]
        pts, counts = [], []
        for poly in polylines:
            if len(poly) < 2:
                continue
            pts.extend(self.g(p) for p in poly)
            counts.append(len(poly))
        old_pts, old_counts = self._lines.get(name, ([], []))
        if pts != old_pts:
            self._values(co.point, old_pts, pts)
        if counts != old_counts:
            self._values(ls.numVertices, old_counts, counts)
        self._lines[name] = (pts, counts)

    def points(self, name, pts):
        co, ms = self.markers[name]
        g = [self.g(p) for p in pts]
        old = self._points.get(name, [])
        if old == g:
            return
        self._values(co.point, old, g)
        if len(old) != len(g):
            ms.numPoints = len(g)
        self._points[name] = g

    def label(self, p, text):
        if p is None or not text:
            if self._label is not None:
                self.text.string = ""
                self._label = None
            return
        position = self.g(p)
        if self._label is None or self._label[0] != position:
            self.text_tr.translation.setValue(*position)
        if self._label is None or self._label[1] != text:
            self.text.string = text
        self._label = (position, text)

    lit = None      # what toolbase._draw_wake has put on the wake sets

    def clear(self):
        self.lit = None
        for name in self.sets:
            self.lines(name, [])
        for name in self.markers:
            self.points(name, [])
        self.label(None, "")

    def remove(self):
        try:
            self.view.getSceneGraph().removeChild(self.root)
        except Exception as _fw_err:
            _fw_log("fwsketch/scene.py:243", _fw_err)
