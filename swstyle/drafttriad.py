# SPDX-License-Identifier: LGPL-2.1-or-later
"""drafttriad-050: Draft Analysis' Adjust Triad turns the direction of pull, as SolidWorks' does.

SolidWorks' Draft Analysis PropertyManager has an Adjust triad check box under Direction of Pull: it shows
a triad on the part that "lets you change the direction dynamically" (Hawk Ridge Systems, "Feeling the
Draft, Part 2: Exploring the Options in Draft Analysis", 2016); the face colours follow the new direction.
FreeWorks' check box (evalpanel.DraftPanel, "Adjust Triad") only drew a fixed arrow: nothing could be
adjusted, so the only way to try another direction was to pick another face or edge.

With this on, Adjust Triad shows a rotate handle (a Coin spherical rotate dragger, the ball FreeCAD's own
transform tools use) at the middle of the part with the direction-of-pull arrow through it. Dragging it
turns the arrow while the mouse moves; when the mouse is let go the arrow's direction becomes the direction
of pull and the faces are coloured again for it ("Direction of pull: Triad"). Reverse Direction still turns
it round; picking a face, edge or plane in the Direction of Pull box sets it as before.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/DraftTriadAdjust (bool; the next time
Adjust Triad is ticked).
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

PARAM = "DraftTriadAdjust"
NAME = "Triad"          # what the window's Direction of pull label says after a drag
Y = (0.0, 1.0, 0.0)     # the arrow is drawn along +Y under its rotations


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _v(t):
    return App.Vector(*t) if not isinstance(t, App.Vector) else t


def align(d):
    """The rotation taking +Y to the direction d."""
    return App.Rotation(_v(Y), _v(d))


def turned(d0, quat):
    """The direction after the dragger turned by the quaternion (x, y, z, w): the dragger's rotation
    sits under the rotation that lines +Y up with d0, so +Y is turned by the dragger first."""
    drag = App.Rotation(*quat)
    out = align(d0).multVec(drag.multVec(_v(Y)))
    return out.normalize() if out.Length > 1e-12 else _v(d0)


def pull_after(d_shown, reverse):
    """The window's pull from the direction the arrow shows (Reverse Direction keeps its meaning)."""
    return d_shown * (-1.0) if reverse else d_shown


class Triad:
    """The rotate handle and arrow in the 3D view; done(direction) is called when a drag ends."""

    def __init__(self, view, centre, size, direction, done, moved=None):
        from pivy import coin
        self.view, self.done, self.moved = view, done, moved
        self.d0 = _v(direction).normalize()
        self.root = coin.SoSeparator()
        place = coin.SoTranslation()
        place.translation.setValue(centre.x, centre.y, centre.z)
        scale = coin.SoScale()
        s = max(float(size), 1e-3)
        scale.scaleFactor.setValue(s, s, s)
        self.base = coin.SoRotation()
        self.dragger = coin.SoRotateSphericalDragger()
        self.turn = coin.SoRotation()
        self.turn.rotation.connectFrom(self.dragger.rotation)
        arrow = coin.SoSeparator()
        mat = coin.SoMaterial()
        mat.diffuseColor.setValue(0.1, 0.5, 1.0)
        mat.emissiveColor.setValue(0.05, 0.25, 0.5)
        shaft_at = coin.SoTranslation()
        shaft_at.translation.setValue(0, 0.6, 0)
        shaft = coin.SoCylinder()
        shaft.radius.setValue(0.03)
        shaft.height.setValue(1.2)
        head_at = coin.SoTranslation()
        head_at.translation.setValue(0, 0.7, 0)
        head = coin.SoCone()
        head.bottomRadius.setValue(0.09)
        head.height.setValue(0.2)
        for n in (mat, shaft_at, shaft, head_at, head):
            arrow.addChild(n)
        for n in (place, scale, self.base, self.dragger, self.turn, arrow):
            self.root.addChild(n)
        self._set_base(self.d0)
        self.dragger.addMotionCallback(self._motion, None)
        self.dragger.addFinishCallback(self._finish, None)
        view.getSceneGraph().addChild(self.root)

    def _set_base(self, d):
        r = align(d)
        q = r.Q
        self.base.rotation.setValue(q[0], q[1], q[2], q[3])
        self.dragger.rotation.setValue(0, 0, 0, 1)

    def _quat(self):
        return tuple(self.dragger.rotation.getValue().getValue())

    def direction(self):
        return turned(self.d0, self._quat())

    def _motion(self, _data, _dragger):
        if self.moved is not None:
            try:
                self.moved(self.direction())
            except Exception as _fw_err:
                _fw_log("drafttriad.py:motion", _fw_err)

    def _finish(self, _data, _dragger):
        d = self.direction()
        self.d0 = d
        self._set_base(d)           # the next drag starts from here
        try:
            self.done(d)
        except Exception as _fw_err:
            _fw_log("drafttriad.py:finish", _fw_err)

    def remove(self):
        try:
            self.view.getSceneGraph().removeChild(self.root)
        except Exception as _fw_err:
            _fw_log("drafttriad.py:remove", _fw_err)


def apply(win, d_shown):
    """A drag ended: the window's pull becomes the arrow's direction and the faces are coloured again."""
    win.pull = pull_after(_v(d_shown), win.reverse.isChecked())
    win.direction_name = NAME
    try:
        win.direction.setText(NAME)
    except Exception as _fw_err:
        _fw_log("drafttriad.py:label", _fw_err)
    try:
        import FreeCADGui as Gui
        Gui.Selection.clearSelection()      # the window takes a picked face first; the triad's direction wins now
    except Exception as _fw_err:
        _fw_log("drafttriad.py:clear", _fw_err)
    win.refresh()


def show(panel):
    """evalpanel.DraftPanel._triad with the switch on: the triad, or None (then the fixed arrow is drawn)."""
    if not enabled():
        return None
    try:
        import FreeCADGui as Gui
        from . import evaluate
        objs = evaluate.visible_bodies()
        view = Gui.ActiveDocument.ActiveView if Gui.ActiveDocument else None
        if not objs or view is None:
            return None
        box = evaluate.in_place(objs[0]).Shape.BoundBox
        win = panel.win
        shown = win.pull * (-1.0 if win.reverse.isChecked() else 1.0)
        return Triad(view, App.Vector(box.Center), (box.DiagonalLength * 0.5) or 10.0, shown,
                     lambda d: apply(win, d))
    except Exception as _fw_err:
        _fw_log("drafttriad.py:show", _fw_err)
        return None
