# SPDX-License-Identifier: LGPL-2.1-or-later
"""ctrlplane-050: Ctrl+drag a plane's edge to make an offset plane, as in SolidWorks.

SolidWorks makes a new reference plane when a shown plane is picked and its edge is dragged with Ctrl held: a
copy of the plane comes off it and follows the pointer, and on release the Plane PropertyManager opens with the
new plane at that Offset distance from the first (Flip offset when it was dragged the other way), ready for a
typed value. FreeWorks had the Plane PropertyManager with every constraint, and drag handles that resize a
plane (planehandles.py), but no way to pull a new plane off an old one.

With this on, with a plane picked (Front, Top or Right, or a datum plane):
- Ctrl and a left press on one of its four edges (not on a resize handle) starts the drag; a plain press, or a
  press away from the edge, does what it did before (Ctrl+click still adds to the selection);
- while dragging, an orange outline of the plane shows at the offset, and the status bar says the distance;
- on release the Plane PropertyManager opens with the plane as First Reference, Offset distance at the dragged
  distance (rounded to 0.01 mm), Flip offset when dragged against the plane's normal; the plane is made there at
  once, and the check keeps it, the cross takes it back (as the Plane PropertyManager always does);
- Esc while dragging, or a release where it started, makes nothing.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/CtrlDragPlane (bool; read at start-up, and on
every press).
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


from . import viewpixel
import FreeCAD as App

PARAM = "CtrlDragPlane"
GRAB_PX = 7.0
LEAST = 0.01                 # mm: a release closer than this to the start makes nothing
COLOUR = (1.0, 0.55, 0.0)
ORIGINAL = {}
_watch = {}                  # id(view) -> (view, callback)
drag = None                  # the Drag going on, at most one


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ---------------------------------------------------------------- screen maths
def seg_distance(p, a, b):
    """Screen distance from p to the segment a-b (all (x, y))."""
    ax, ay = a
    bx, by = b
    px, py = p
    dx, dy = bx - ax, by - ay
    den = dx * dx + dy * dy
    t = 0.0 if den <= 1e-12 else max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / den))
    qx, qy = ax + dx * t, ay + dy * t
    return ((px - qx) ** 2 + (py - qy) ** 2) ** 0.5


def on_border(screen_corners, pos, grab=GRAB_PX):
    """(edge index, distance) when pos is within grab of the square's border, else None."""
    best = None
    n = len(screen_corners)
    for i in range(n):
        d = seg_distance(pos, screen_corners[i], screen_corners[(i + 1) % n])
        if d <= grab and (best is None or d < best[1]):
            best = (i, d)
    return best


def offset_value(offset):
    """(distance, flip) the Plane PropertyManager takes for a signed offset along the plane's normal."""
    return round(abs(offset), 2), offset < 0


# ---------------------------------------------------------------- the planes
def _planes():
    from . import planes
    return planes


def _handles():
    from . import planehandles
    return planehandles


def picked_planes(doc):
    """The datum and origin planes picked in doc."""
    try:
        return _handles()._picked_datums(doc)
    except Exception as _fw_err:
        _fw_log("ctrlplane.py:picked", _fw_err)
        return []


def normal_of(plane):
    pl = plane.getGlobalPlacement()
    return pl.Base, pl.Rotation.multVec(App.Vector(0, 0, 1))


def _screen(view, p):
    x, y = viewpixel.on_screen(view, p)
    return float(x), float(y)


def grab(view, doc, pos):
    """(plane, model point on the grabbed edge) for a press at pos on a picked plane's edge, else None."""
    try:
        if _handles().hit(view, pos) is not None:
            return None                     # a resize handle: planehandles drags it
    except Exception as _fw_err:
        _fw_log("ctrlplane.py:handle", _fw_err)
    best = None
    for plane in picked_planes(doc):
        try:
            corners = _planes().corners(plane)
        except Exception as _fw_err:
            _fw_log("ctrlplane.py:corners", _fw_err)
            continue
        hit = on_border([_screen(view, c) for c in corners], pos)
        if hit is not None and (best is None or hit[1] < best[0]):
            a, b = corners[hit[0]], corners[(hit[0] + 1) % len(corners)]
            best = (hit[1], plane, (a + b) * 0.5)
    return best[1:] if best else None


# ---------------------------------------------------------------- the drag
class Drag:
    """One Ctrl+drag: press on an edge, move, release (or Esc)."""

    def __init__(self, view, doc, plane, at, pos):
        self.view, self.doc, self.plane = view, doc, plane
        _base, self.normal = normal_of(plane)
        self.at = at
        self.t0 = self._t(pos)
        self.offset = 0.0
        self.node = None

    def _t(self, pos):
        from . import instant3d
        t = instant3d._ray_param(self.view, pos, self.at, self.normal)
        return 0.0 if t is None else t

    def move(self, pos):
        t = self._t(pos)
        self.offset = t - self.t0
        self.draw()
        try:
            import FreeCADGui as Gui
            Gui.getMainWindow().statusBar().showMessage("Offset distance: %s mm" % round(self.offset, 2), 2000)
        except Exception as _fw_err:
            _fw_log("ctrlplane.py:status", _fw_err)

    def draw(self):
        self.clear()
        try:
            from pivy import coin
            corners = [c + self.normal * self.offset for c in _planes().corners(self.plane)]
            pts = corners + corners[:1]
            sep = coin.SoSeparator()
            depth = coin.SoDepthBuffer()
            depth.test = False
            colour = coin.SoBaseColor()
            colour.rgb = COLOUR
            style = coin.SoDrawStyle()
            style.lineWidth = 2
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(pts), [(p.x, p.y, p.z) for p in pts])
            line = coin.SoLineSet()
            line.numVertices.setValue(len(pts))
            for n in (depth, colour, style, coords, line):
                sep.addChild(n)
            self.view.getSceneGraph().addChild(sep)
            self.node = sep
        except Exception as _fw_err:
            _fw_log("ctrlplane.py:draw", _fw_err)

    def clear(self):
        if self.node is not None:
            try:
                from . import scenedetach; scenedetach.detach_later(self.view.getSceneGraph(), self.node)   # issue #17: not mid-traversal
            except Exception as _fw_err:
                _fw_log("ctrlplane.py:clear", _fw_err)
            self.node = None

    def release(self):
        """Ends the drag: the Plane PropertyManager with the offset plane, or nothing. Returns the page or None."""
        self.clear()
        distance, flip = offset_value(self.offset)
        if distance < LEAST:
            return None
        return open_plane_page(self.doc, self.plane, distance, flip)

    def cancel(self):
        self.clear()


def open_plane_page(doc, plane, distance, flip):
    """The Plane PropertyManager: plane as First Reference, Offset distance, Flip offset."""
    import FreeCADGui as Gui
    from . import refplane
    try:
        Gui.Selection.clearSelection()
    except Exception as _fw_err:
        _fw_log("ctrlplane.py:clear-sel", _fw_err)
    page = refplane.PlanePanel(doc, refplane.body_of(doc), [(plane, "")])
    ref = page.refs[0]
    if ref is None:
        return None
    ref.constraint = "Distance"
    ref.value = distance
    ref.flip = flip
    page.update(keep=True)
    Gui.Control.showDialog(page)
    return page


def press(view, doc, pos, ctrl):
    """A left press: starts a drag (True: the press is taken) when Ctrl is down on a picked plane's edge."""
    global drag
    if not ctrl or drag is not None or not enabled():
        return False
    try:
        import FreeCADGui as Gui
        if Gui.Control.activeDialog():
            return False                    # a page is open: its picks first
    except Exception as _fw_err:
        _fw_log("ctrlplane.py:dialog", _fw_err)
    got = grab(view, doc, pos)
    if got is None:
        return False
    drag = Drag(view, doc, got[0], got[1], pos)
    return True


def moved(pos):
    if drag is None:
        return False
    drag.move(pos)
    return True


def released():
    global drag
    if drag is None:
        return False
    d, drag = drag, None
    d.release()
    return True


def escaped():
    global drag
    if drag is None:
        return False
    d, drag = drag, None
    d.cancel()
    return True


# ---------------------------------------------------------------- the 3D view
def _callback(view, doc_name):
    from pivy import coin

    def cb(node):
        try:
            ev = node.getEvent()
            pos = ev.getPosition().getValue()
            if ev.isOfType(coin.SoMouseButtonEvent.getClassTypeId()) and ev.getButton() == coin.SoMouseButtonEvent.BUTTON1:
                if ev.getState() == coin.SoButtonEvent.DOWN:
                    if press(view, App.getDocument(doc_name), pos, ev.wasCtrlDown()):
                        node.setHandled()
                elif released():
                    node.setHandled()
            elif ev.isOfType(coin.SoLocation2Event.getClassTypeId()):
                if moved(pos):
                    node.setHandled()
            elif ev.isOfType(coin.SoKeyboardEvent.getClassTypeId()) and ev.getKey() == coin.SoKeyboardEvent.ESCAPE:
                if escaped():
                    node.setHandled()
        except Exception as _fw_err:
            _fw_log("ctrlplane.py:event", _fw_err)
    return cb


def watch(doc_name):
    """Listens on the document's 3D view (once), next to planehandles' resize handles."""
    try:
        import FreeCADGui as Gui
        view = Gui.getDocument(doc_name).ActiveView
    except Exception:
        return
    if not hasattr(view, "addEventCallbackPivy") or id(view) in _watch:
        return
    try:
        from pivy import coin
        cb = _callback(view, doc_name)
        view.addEventCallbackPivy(coin.SoEvent.getClassTypeId(), cb)
        _watch[id(view)] = (view, cb)
    except Exception as _fw_err:
        _fw_log("ctrlplane.py:watch", _fw_err)


def install():
    """startup: wherever planehandles listens on a view (a plane was picked there), this listens too."""
    if not enabled():
        return False
    ph = _handles()
    if getattr(ph.watch, "_fw_ctrlplane", False):
        return True
    ORIGINAL["watch"] = ph.watch

    def both(doc_name):
        ORIGINAL["watch"](doc_name)
        watch(doc_name)
    both._fw_ctrlplane = True
    ph.watch = both
    return True
