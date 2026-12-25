# SPDX-License-Identifier: LGPL-2.1-or-later
"""The connectors of a Loft or a Surface-Loft in the view while its page is open.

A line with a green dot on each profile shows where the loft joins its profiles. A dot can be pulled to another corner of
its profile, or anywhere along a circle; the loft follows when it is let go, Escape puts the dot back. The right-click menu
has Show All Connectors (the other corners that go with each other, in blue: they can be pulled too), Hide All Connectors,
Add Connector on a profile, Reset Connectors and Undo Connector Edit. An added connector goes anywhere along its profile.

What is picked stays in the feature's Connectors (loftjoin), which the page lists.

User parameter:BaseApp/Preferences/Mod/FreeWorks/LoftConnectorLines off: no lines and no menu items."""
import math

import FreeCAD as App
import FreeCADGui as Gui

from . import instant3d, loftends, loftjoin, ownframe, pmevents, pmhandles, viewpixel

V = App.Vector
PARAM = "LoftConnectorLines"
BLUE = (0.05, 0.35, 0.95)
SPOTS = 240             # places along a profile that are compared with the pointer before the nearest is worked out
CORNER_PX = 12          # this close to a corner it is the corner
PROFILE_PX = 12         # a right-click this close to a profile is on it
GUIDED = "The guide curves say how the profiles go with each other. The connectors are not used."

_page = [None]          # the open Loft page


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, True)
    except Exception:
        return True


# --------------------------------------------------------------------------- the page
def _state(obj):
    """What the feature keeps of its connectors, to compare and to put back."""
    from . import surfacepms as sp
    return sp.items(getattr(obj, "Connectors", None)), list(getattr(obj, "ConnectorAt", None) or [])


def _profiles(obj):
    """(the profiles, the objects they are picked on), in the loft's own coordinates: call it in ownframe.reading()."""
    from . import surfacepms as sp
    return sp.loft_profiles(obj), [picks[0][0] for picks in sp.profile_picks(obj)]


def _listed(obj):
    from . import surfacepms as sp
    return [[(source.Name, sub) for source, sub in picks] for picks in sp.profile_picks(obj)]


class Page:
    """The connector edits of one open page."""

    def __init__(self, panel):
        self.panel, self.obj = panel, panel.obj
        self.mode = "one"           # or "all", "none"
        self.edits, self.known, self.undoing, self.listed = [], _state(panel.obj), False, _listed(panel.obj)

    def look(self):
        """After every change on the page: a changed connector can be undone, picked in the page's box as well. When a
        profile was added or taken out, the connectors get or lose their points on it."""
        listed = _listed(self.obj)
        if listed != self.listed:
            self.listed = listed
            if self.known[0] and self._followed():
                self._quietly(self.panel._changed)
        now = _state(self.obj)
        if now != self.known:
            if not self.undoing:
                self.edits.append(self.known)
            self.known = now

    def _followed(self):
        with ownframe.reading(self.obj):
            profiles, sources = _profiles(self.obj)
            return len(profiles) == len(sources) and loftjoin.follow(self.obj, profiles, sources)

    def _quietly(self, change):
        """A change of the connectors that is no step of its own for Undo Connector Edit."""
        self.undoing = True
        try:
            change()
        finally:
            self.undoing = False

    def put(self, picks):
        loftjoin.write(self.obj, picks)
        self.panel._changed()

    def undo(self):
        if not self.edits:
            return
        links, places = self.edits.pop()
        if hasattr(self.obj, "ConnectorAt"):
            self.obj.ConnectorAt = places
        self.obj.Connectors = [(source, [sub]) for source, sub in links]
        if links:
            self._followed()        # the profiles may have changed since
        self._quietly(self.panel._changed)


def shown(panel):
    """The Loft page calls this whenever it has shown a change."""
    page = _page[0]
    if page is None or page.panel is not panel:
        page = _page[0] = Page(panel)
    page.look()
    tell_places(panel)
    _tell_guides(panel)


def closed(panel):
    if _page[0] is not None and _page[0].panel is panel:
        _page[0] = None
    loftjoin.forget(panel.obj)


def tell_places(panel):
    """The box says how far along its edge a connector stands: Sketch.Edge1 (25 %)."""
    box = getattr(panel, "widgets", None) or panel.boxes      # the Loft's page, the Surface-Loft's
    box = box.get("Connectors")
    links, places = _state(panel.obj)
    if box is None or not places or box.count() != len(links):
        return
    for i, (_source, sub) in enumerate(links):
        if sub.startswith("Edge") and places:
            place = " (%g %%)" % round(100.0 * places.pop(0), 1)
            if not box.item(i).text().endswith(place):
                box.item(i).setText(box.item(i).text() + place)


def _tell_guides(panel):
    obj = panel.obj
    text = GUIDED if (getattr(obj, "Connectors", None) and getattr(obj, "Guides", None)
                      and not getattr(obj, "Centerline", None)) else ""
    label = getattr(panel, "_fw_guided", None)
    if label is None:
        if not text:
            return
        from PySide import QtWidgets
        label = panel._fw_guided = QtWidgets.QLabel("")
        label.setObjectName("SWStyle_ConnectorNote")
        label.setWordWrap(True)
        if hasattr(panel, "_fw_groups"):
            panel._fw_groups["Profiles"][0].layout().insertRow(0, label)
        else:
            panel.pages[0].layout().insertWidget(0, label)
    label.setText(text)
    label.setVisible(bool(text))


# --------------------------------------------------------------------------- what is joined
class Model:
    """The connectors of a loft as the view shows them. lines: [a point on each profile] in the loft's own coordinates;
    picks: for each line what is picked there, None for a line that comes from the profiles themselves."""

    def __init__(self, obj, everything):
        self.obj, self.where = obj, ownframe.own(obj)
        self.lines, self.picks, self.firsts = [], [], 0
        with ownframe.reading(obj):
            self.profiles, self.sources = _profiles(obj)
            if (len(self.profiles) != len(self.sources) or len(self.profiles) < 2
                    or any(not hasattr(p, "OrderedEdges") for p in self.profiles)
                    or len({p.isClosed() for p in self.profiles}) > 1):
                self.profiles = []
                return
            self.outlines = [loftends._Outline(p) for p in self.profiles]
            try:
                rows = loftjoin.rows(obj, self.profiles)
            except ValueError:          # the page says what is wrong
                rows = []
            for row in rows:
                self.lines.append([point for point, _pick in row])
                self.picks.append([pick for _point, pick in row])
            self.firsts = len(self.lines)
            if not rows or everything:
                self._others(everything)
        self.firsts = max(self.firsts, min(1, len(self.lines)))

    def _others(self, everything):
        """The lines along which the loft joins its profiles without being told."""
        try:
            if self.lines:
                found = self.joined().points()
            else:
                made = loftjoin.built(self.obj)
                if made is None:
                    from . import loftsweep, surfacepms as sp
                    if sp.is_loft(self.obj):
                        self.obj.Proxy.made(self.obj)
                    else:
                        loftsweep.loft_builder(self.obj)[0](0.0)
                    made = loftjoin.built(self.obj)
                start = self.profiles[0].OrderedVertexes[0].Point
                first = loftjoin.rails(*made, start)
                found = first + (loftjoin.rails(*made) if everything else [])
        except Exception as error:
            App.Console.PrintLog("FreeCAD joinhandles.py:others: %s\n" % error)
            return
        for row in found:
            if not any(all((p - q).Length < 1e-4 for p, q in zip(row, line)) for line in self.lines):
                self.lines.append(row)
                self.picks.append(None)

    def joined(self, lines=None):
        """How the profiles go with each other all the way round, with these connectors."""
        return loftjoin.Joined(self.profiles, loftends.level(self.profiles), lines or self.lines[:max(1, self.firsts)],
                               bool(self.obj.MergeTangent))

    def picked(self, lines):
        """The picks of these lines, by number: what is picked already as it is, the rest found on the profiles."""
        with ownframe.reading(self.obj):
            return [self.picks[k] or [(source,) + loftjoin.locate(source, point)
                                      for source, point in zip(self.sources, self.lines[k])] for k in lines]

    def moved(self, k, i, point):
        """Every connector's picks when line k has this point on profile i. A line that wasn't a connector is one now."""
        numbers = sorted({*range(self.firsts), k})
        out = self.picked(numbers)
        with ownframe.reading(self.obj):
            out[numbers.index(k)][i] = (self.sources[i],) + loftjoin.locate(self.sources[i], point)
        return out

    def added(self, i, point):
        """Every connector's picks and one more through this point of profile i."""
        self_lines = [line for line in self.lines] if not self.picks or self.picks[0] is None else self.lines[:self.firsts]
        joined = self.joined(self_lines)
        share = loftjoin.share(joined.lines[i], point)
        share = (share - joined.lines[i].shift) % 1.0 if joined.closed else share
        row = [V(*q) for q in joined.at(joined._back_from(i, share))]
        row[i] = point
        with ownframe.reading(self.obj):
            new = [(source,) + loftjoin.locate(source, q) for source, q in zip(self.sources, row)]
        return self.picked(range(self.firsts)) + [new]


# --------------------------------------------------------------------------- the lines and dots
class Handles(pmhandles.Connectors):
    """The lines and their dots, polled with the page's other handles."""

    name = "connectors"

    def __init__(self, view):
        super().__init__()
        self.pm_view, self.model, self.dots, self.seen, self.hot, self.pointer = view, None, [], None, None, None

    def _hook_name(self):
        return "pm.joinhandles.%d" % id(self)

    def _wanted(self):
        """The open page's feature when it is a loft that takes connectors."""
        page = _page[0]
        if page is None or not enabled() or getattr(page.panel, "_fw_closed", False):
            return None
        obj = page.obj
        if pmhandles._edited() is not obj:
            return None
        return None if getattr(obj, "Guides", None) and not getattr(obj, "Centerline", None) else obj

    def poll(self):
        if self.drag is not None:
            return
        view = Gui.ActiveDocument.ActiveView if Gui.ActiveDocument is not None else None
        obj = self._wanted() if view is not None and hasattr(view, "getSceneGraph") else None
        if obj is None:
            self.clear()
            return
        self.look(obj, view)

    def look(self, obj, view):
        from . import surfacepms as sp
        shapes = [source.Shape for picks in sp.profile_picks(obj) for source, _sub in picks]
        key = (id(view), obj.Name, _page[0].mode, _listed(obj),
               [(o.Name, sub) for o, sub in _state(obj)[0]], _state(obj)[1], bool(obj.MergeTangent), "Invalid" in obj.State,
               str(ownframe.own(obj).Matrix))
        made = loftjoin.built(obj)
        if (self.seen is not None and self.seen[0] == key and self.seen[1] is made and len(self.seen[2]) == len(shapes)
                and all(a.isEqual(b) for a, b in zip(self.seen[2], shapes))):
            return
        self.clear()
        model = Model(obj, _page[0].mode == "all")
        self.seen = key, loftjoin.built(obj), shapes
        self.model = model if model.profiles else None
        self._hook()            # the menu asks where the pointer is, without lines too
        if self.model is not None and self.model.lines and _page[0].mode != "none":
            self.show(view)

    def show(self, view):
        from pivy import coin
        model, self.view = self.model, view
        closed = bool(getattr(model.obj, "Close", False))
        self.points = [model.where.multVec(p) for line in model.lines for p in line]
        self.dots = [(k, i) for k, line in enumerate(model.lines) for i in range(len(line))]
        width = len(model.profiles)
        root = coin.SoAnnotation()
        pick = coin.SoPickStyle()
        pick.style.setValue(coin.SoPickStyle.UNPICKABLE)
        light = coin.SoLightModel()
        light.model.setValue(coin.SoLightModel.BASE_COLOR)
        style = coin.SoDrawStyle()
        style.lineWidth.setValue(1.5)
        self.coords = coin.SoCoordinate3()
        self.coords.point.setValues(0, len(self.points), [[float(x) for x in p] for p in self.points])
        for node in (pick, light, style, self.coords):
            root.addChild(node)
        for some, color, line_color in ((range(model.firsts), pmhandles.CONNECTOR, pmhandles.CONNECTOR_LINE),
                                        (range(model.firsts, len(model.lines)), BLUE, BLUE)):
            if not len(some):
                continue
            rows = [[k * width + i for i in range(width)] + ([k * width] if closed else []) for k in some]
            root.addChild(self._material(coin, line_color))
            lines = coin.SoIndexedLineSet()
            numbers = [n for row in rows for n in row + [-1]]
            lines.coordIndex.setValues(0, len(numbers), numbers)
            root.addChild(lines)
            numbers = [n for row in rows for n in row[:width]]
            for size, shade in ((13, pmhandles.CONNECTOR_LINE), (10, color)):
                root.addChild(self._material(coin, shade))
                root.addChild(self._markers(coin, size, numbers))
        self.mat = self._material(coin, instant3d.handle_hover())
        root.addChild(self.mat)
        self.hot = self._markers(coin, 10, [])
        root.addChild(self.hot)
        view.getSceneGraph().addChild(root)
        self.sep = root

    @staticmethod
    def _material(coin, color):
        material = coin.SoMaterial()
        material.diffuseColor.setValue(*color)
        return material

    @staticmethod
    def _markers(coin, size, numbers):
        dots = coin.SoIndexedMarkerSet()
        dots.coordIndex.setValues(0, max(1, len(numbers)), numbers or [-1])
        dots.markerIndex.setValues(0, max(1, len(numbers)), [pmhandles._connector_marker(size)] * max(1, len(numbers)))
        return dots

    # ------------------------------------------------------------ the pointer
    def on_event(self, event):
        if event.type() == event.Type.MouseMove or event.type() == event.Type.MouseButtonPress:
            self.pointer = self.coin_pos(event)
            if self.drag is None and self.sep is not None:
                self._heat(self.over_end(self.pointer))
        return super().on_event(event)

    def _set_hover(self, on):
        self.hover = on             # _heat() shows which one

    def _heat(self, k):
        if self.hot is not None:
            self.hot.coordIndex.setValue(-1 if k is None else k)

    def on_screen(self, point):
        """The pixel at which a point in the loft's own coordinates is seen."""
        at = viewpixel.on_screen(self.view, self.model.where.multVec(point))
        return float(at[0]), float(at[1])

    def press(self, k, pos):
        line, i = self.dots[k]
        outline = self.model.outlines[i]
        corners = [outline.at(s) for s in outline.joints[:-1 if outline.closed else None]] if len(outline.legs) > 1 else []
        self.drag = {"k": k, "line": line, "i": i, "at": self.model.lines[line][i], "to": None, "corners": corners,
                     "free": not corners or 0 < line, "from": pos}
        self.drag["spots"] = self._spots(i) if self.drag["free"] else None
        pmevents.hook(self._hook_name(), pmhandles.DRAG_EVENTS, self.filter.eventFilter)
        self._heat(k)
        return True

    def _spots(self, i):
        outline = self.model.outlines[i]
        shares = [s / float(SPOTS) for s in range(SPOTS + (0 if outline.closed else 1))]
        return [(s, point, self.on_screen(point)) for s, point in ((s, outline.at(s)) for s in shares)]

    @staticmethod
    def _away(at, pos):
        return math.hypot(at[0] - pos[0], at[1] - pos[1])

    def _best(self, spots, pos, was=None):
        """The one of these spots (what it is, its point, its pixel) that is seen nearest to the pointer. Of two behind each
        other, as in a view along the profile's plane, the one on the side where the dot was, or else the one in front."""
        least = min(self._away(at, pos) for _what, _point, at in spots)
        eye, way = self._sight(pos)

        def behind(point):
            deep = (point - eye).dot(way)
            return deep if was is None else (point - was).Length + 0.25 * deep
        return min((spot for spot in spots if self._away(spot[2], pos) <= least + 2.0), key=lambda spot: behind(spot[1]))

    def nearest(self, i, pos, spots=None, was=None):
        """(how many pixels away, the point): the place on profile i that is seen nearest to the pointer."""
        share = self._best(spots or self._spots(i), pos, was)[0]
        # pixels are whole numbers: between two spots it is the place nearest to the line of sight through the pointer
        sight = self._sight(pos)
        point = loftjoin.nearest(self.model.outlines[i], share, 1.0 / SPOTS, lambda p: self._beside(p, sight))
        return self._away(self.on_screen(point), pos), point

    def _sight(self, pos):
        """(a point, the direction) of what the pointer looks along, in the loft's own coordinates."""
        back = self.model.where.inverse()
        spot = V(*self.view.getPoint(int(round(pos[0])), int(round(pos[1]))))
        way = V(*self.view.getViewDirection())
        if self.view.getCameraType() == "Perspective":
            way = spot - V(*self.view.getCameraNode().position.getValue().getValue())
        return back.multVec(spot), back.Rotation.multVec(way).normalize()

    @staticmethod
    def _beside(point, sight):
        off = point - sight[0]
        return (off - sight[1] * off.dot(sight[1])).Length

    def place(self, i, pos, corners, free, spots=None, was=None):
        """Where a dot of profile i goes with the pointer here: to a corner, or anywhere along the profile."""
        if corners:
            _what, corner, at = self._best([(None, p, self.on_screen(p)) for p in corners], pos, was)
            if not free or self._away(at, pos) <= CORNER_PX:
                return corner
        return self.nearest(i, pos, spots, was)[1]

    def move(self, pos):
        d = self.drag
        if d is None or d["to"] is None and self._away(pos, d["from"]) < 3:
            return
        d["to"] = self.place(d["i"], pos, d["corners"], d["free"], d["spots"], d["to"] or d["at"])
        self._put(self.model.where.multVec(d["to"]))

    def _put(self, p):
        if self.coords is not None:
            self.coords.point.set1Value(self.drag["k"], float(p.x), float(p.y), float(p.z))

    def release(self):
        if self.drag is None:
            return
        pmevents.unhook(self._hook_name())
        d, self.drag = self.drag, None
        self._heat(None)
        if d["to"] is None or (d["to"] - d["at"]).Length < 1e-6:
            self.seen = None        # drawn again where it was
            return
        self.change(lambda: self.model.moved(d["line"], d["i"], d["to"]))

    def cancel(self):
        if self.drag is None:
            return
        pmevents.unhook(self._hook_name())
        self._put(self.model.where.multVec(self.drag["at"]))
        self.drag, self.swallow = None, True
        self._heat(None)

    def change(self, picks):
        page = _page[0]
        self.seen = None
        try:
            page.put(picks())
        except Exception as error:
            App.Console.PrintError("The connector was not changed: %s\n" % error)

    def clear(self):
        super().clear()
        self.model, self.dots, self.seen, self.hot = None, [], None, None

    # ------------------------------------------------------------ the menu
    def under_pointer(self):
        """(the number of the profile right under the pointer, the point on it), or None."""
        if self.model is None or self.pointer is None:
            return None
        self.view = self.view or Gui.ActiveDocument.ActiveView
        (away, point), i = min(((self.nearest(i, self.pointer), i) for i in range(len(self.model.profiles))),
                               key=lambda found: found[0][0])
        if away > PROFILE_PX:
            return None
        outline = self.model.outlines[i]
        corners = [outline.at(s) for s in outline.joints] if len(outline.legs) > 1 else []
        return i, self.place(i, self.pointer, corners, True)


def _handles():
    for handles in list(pmhandles._sets.values()):
        for handle in handles.handles:
            if isinstance(handle, Handles) and handle.model is not None:
                return handle
    return None


def menu_entries():
    """[(key, text, run, enabled)] for the page's right-click menu, [] while no Loft page is open."""
    page, handle = _page[0], _handles()
    if page is None or handle is None or handle._wanted() is None:
        return []

    def mode(name):
        page.mode = name

    def add(on):
        page.mode = "one" if page.mode == "none" else page.mode
        handle.change(lambda: handle.model.added(*on))

    def reset():
        page.mode = "one" if page.mode == "none" else page.mode
        page.put([])
    found = handle.under_pointer()
    return ([("AddConnector", "Add Connector", lambda: add(found), True)] if found is not None else []) + [
        ("ShowAllConnectors", "Show All Connectors", lambda: mode("all"), page.mode != "all"),
        ("HideAllConnectors", "Hide All Connectors", lambda: mode("none"), page.mode != "none"),
        ("ResetConnectors", "Reset Connectors", reset, bool(getattr(page.obj, "Connectors", None))),
        ("UndoConnectorEdit", "Undo Connector Edit", page.undo, bool(page.edits))]


def handles(view):
    return [Handles(view)]
