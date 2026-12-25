# SPDX-License-Identifier: LGPL-2.1-or-later
"""facetriad-050: SolidWorks' drag handles in Move Face (Direct Editing), in the graphics area.

SolidWorks' Move Face PropertyManager puts handles on the picked faces as soon as there are some:
- Translate: a triad at the faces' centre; dragging an arm (X red, Y green, Z blue) moves the faces
  along it, and Delta X / Delta Y / Delta Z follow;
- Offset: an arrow square off the (first) face; dragging it offsets the faces, and Distance and
  Reverse direction follow (dragged into the part the offset turns round);
- Rotate: once the axis is picked, a ring round it at the faces; dragging the ring turns the faces,
  and Angle and Reverse direction follow.
FreeWorks' Move Face (moveface.py) had the PropertyManager only: values were typed.

The handles are Move/Copy Body's triad (bodytriad.py: drawing, hover, the drag, Esc puts the value
back) given Move Face's handles. Values snap to 0.01 mm and 1 degree, as there. The page keeps the
preview, OK/Cancel and the Undo step: a drag only sets its boxes.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/MoveFaceHandles (bool; read at
start-up). moveface.py and bodytriad.py are not edited: MoveFacePanel is wrapped at start-up.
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
import math

import FreeCAD as App

V = App.Vector
PARAM = "MoveFaceHandles"
ORIGINAL = {}
AXES = (V(1, 0, 0), V(0, 1, 0), V(0, 0, 1))


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


# ---------------------------------------------------------------- where the handles go
def picked_faces(obj):
    """The picked faces (shapes) of a Move Face feature, on the part before it."""
    try:
        if obj.Faces is None or not obj.Faces[1]:
            return []
        source, subs = obj.Faces
        shape = source.Shape
        return [shape.getElement(s) for s in subs if s.startswith("Face")]
    except Exception as _fw_err:
        _fw_log("facetriad.py:faces", _fw_err)
        return []


def centre(faces):
    c = V()
    for f in faces:
        c = c + f.CenterOfMass
    return c * (1.0 / len(faces)) if faces else None


def face_normal(face):
    """The face's outward normal at its centre (the face's orientation counts)."""
    try:
        u, v = face.Surface.parameter(face.CenterOfMass)
    except Exception:
        u0, u1, v0, v1 = face.ParameterRange
        u, v = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
    n = V(face.normalAt(u, v))
    n.normalize()
    return n


def signed(value, reverse):
    return -value if reverse else value


def foot(point, axis_point, axis_dir):
    """The point on the axis line nearest point."""
    d = V(axis_dir)
    d.normalize()
    return axis_point + d * (point - axis_point).dot(d)


def handles(obj, axis_of=None):
    """[(kind, key, base, direction)] for the feature as it is now: kind "arm" or "ring"; key names
    the value it drives ("x", "y", "z", "offset", "angle")."""
    faces = picked_faces(obj)
    if not faces:
        return []
    c = centre(faces)
    mode = getattr(obj, "Mode", "Offset")
    if mode == "Translate":
        base = c + V(obj.Delta)
        return [("arm", k, base, AXES[i]) for i, k in enumerate(("x", "y", "z"))]
    if mode == "Offset":
        n = face_normal(faces[0])
        d = signed(float(getattr(obj.Distance, "Value", obj.Distance)), obj.Reverse)
        return [("arm", "offset", faces[0].CenterOfMass + n * d, n)]
    if mode == "Rotate":
        axis = axis_of(obj.Axis) if (axis_of is not None and obj.Axis) else None
        if axis is None or V(axis[1]).Length < 1e-12:
            return []
        d = V(axis[1])
        d.normalize()
        return [("ring", "angle", foot(c, V(axis[0]), d), d)]
    return []


def ring_points(base, axis, radius, segments=48):
    """A circle of radius round base, square to axis."""
    a = V(axis)
    a.normalize()
    helper = V(1, 0, 0) if abs(a.x) < 0.9 else V(0, 1, 0)
    u = a.cross(helper)
    u.normalize()
    w = a.cross(u)
    return [base + u * (radius * math.cos(2 * math.pi * k / segments)) + w * (radius * math.sin(2 * math.pi * k / segments))
            for k in range(segments + 1)]


# ---------------------------------------------------------------- the page's values
class Values:
    """Reads and sets the Move Face page's boxes for a handle key."""

    def __init__(self, panel):
        self.panel = panel

    def get(self, key):
        p = self.panel
        if key in ("x", "y", "z"):
            return getattr(p, "d" + key).value()
        if key == "offset":
            return signed(p.distance.value(), p.reverse.isChecked())
        if key == "angle":
            return signed(p.angle.value(), p.reverse.isChecked())
        return 0.0

    def set(self, key, value):
        p = self.panel
        if key in ("x", "y", "z"):
            box = getattr(p, "d" + key)
            if abs(box.value() - value) > 1e-9:
                box.setValue(value)
            return
        box = p.distance if key == "offset" else p.angle
        size, back = abs(value), value < 0
        if abs(box.value() - size) < 1e-9 and p.reverse.isChecked() == back:
            return
        for w in (box, p.reverse):
            w.blockSignals(True)
        try:
            box.setValue(size)
            p.reverse.setChecked(back)
        finally:
            for w in (box, p.reverse):
                w.blockSignals(False)
        p._changed()        # one rebuild for both


def snap(value, step):
    return round(value / step) * step


# ---------------------------------------------------------------- the handles in the view
def _triad_class():
    from . import bodytriad as bt

    class FaceTriad(bt.BodyTriad):
        """Move/Copy Body's triad with Move Face's handles."""

        def __init__(self, panel):
            self._values = None
            super().__init__(panel)

        @property
        def values(self):
            if self._values is None:
                self._values = Values(self.panel)
            return self._values

        def obj(self):
            return getattr(self.panel, "obj", None)

        def _axis_of(self):
            from . import moveface
            return moveface.axis_of

        def handles(self):
            obj = self.obj()
            try:
                return handles(obj, self._axis_of()) if obj is not None else []
            except Exception as _fw_err:
                _fw_log("facetriad.py:handles", _fw_err)
                return []

        def base(self):
            hs = self.handles()
            return hs[0][2] if hs else None

        def _shapes(self, mm):
            """[(kind, key, points)] in model space for the handles."""
            out = []
            for kind, key, base, d in self.handles():
                if kind == "arm":
                    out.append((kind, key, [base, base + d * (bt.ARM_PX * mm)], d))
                else:
                    out.append((kind, key, ring_points(base, d, bt.RING_PX * mm), d))
            return out

        def redraw(self):
            view = bt._view()
            hs = self.handles()
            if view is None or not hs or not hasattr(view, "getSceneGraph"):
                self.clear()
                return
            base = hs[0][2]
            mm = self._mm_per_px(view, base)
            key = (tuple((k, round(b.x, 6), round(b.y, 6), round(b.z, 6), round(d.x, 6), round(d.y, 6), round(d.z, 6))
                         for _kind, k, b, d in hs), round(mm, 9), self.hover)
            if self.sep is not None and key == self.cache:
                return
            self.clear()
            from pivy import coin
            sep = coin.SoSeparator()
            sep.setName("SWMoveFaceTriad")
            pick = coin.SoPickStyle()
            pick.style = coin.SoPickStyle.UNPICKABLE
            light = coin.SoLightModel()
            light.model = coin.SoLightModel.BASE_COLOR
            depth = coin.SoDepthBuffer()
            depth.test = False
            draw = coin.SoDrawStyle()
            draw.lineWidth = 3
            for child in (pick, light, depth, draw):
                sep.addChild(child)
            colours = {"x": bt.COLOURS[0], "y": bt.COLOURS[1], "z": bt.COLOURS[2]}
            for kind, k, pts, d in self._shapes(mm):
                part = coin.SoSeparator()
                colour = coin.SoBaseColor()
                colour.rgb.setValue(*(bt.HOVER if self.hover == (kind, k) else colours.get(k, bt.COLOURS[2])))
                coords = coin.SoCoordinate3()
                coords.point.setValues(0, len(pts), [(p.x, p.y, p.z) for p in pts])
                line = coin.SoLineSet()
                line.numVertices.setValue(len(pts))
                for child in (colour, coords, line):
                    part.addChild(child)
                if kind == "arm":
                    head = coin.SoSeparator()
                    move = coin.SoTransform()
                    tip = pts[-1]
                    move.translation.setValue(tip.x, tip.y, tip.z)
                    move.rotation.setValue(coin.SbRotation(coin.SbVec3f(0, 1, 0), coin.SbVec3f(d.x, d.y, d.z)))
                    cone = coin.SoCone()
                    cone.bottomRadius = 4 * mm
                    cone.height = 12 * mm
                    head.addChild(move)
                    head.addChild(cone)
                    part.addChild(head)
                sep.addChild(part)
            root = view.getSceneGraph()
            root.addChild(sep)
            self.sep, self.root, self.cache = sep, root, key

        def under(self, pos):
            view = bt._view()
            hs = self.handles()
            if view is None or not hs:
                return None
            mm = self._mm_per_px(view, hs[0][2])
            best = None
            for kind, k, pts, _d in self._shapes(mm):
                if kind == "arm":       # not the arm's root, where the arms meet
                    a, b = pts
                    pts = [a + (b - a) * (j / 8.0) for j in range(2, 9)]
                scr = [viewpixel.on_screen(view, p) for p in pts]
                for a, b in zip(scr, scr[1:]):
                    dist = bt._seg_dist(pos, a, b)
                    if dist <= bt.HIT_PX and (best is None or dist < best[0]):
                        best = (dist, kind, k)
            return best[1:] if best else None

        def press(self, handle, pos):
            kind, k = handle
            view = bt._view()
            found = [h for h in self.handles() if h[0] == kind and h[1] == k]
            if view is None or not found:
                return
            _kind, _k, base, d = found[0]
            drag = {"kind": kind, "key": k, "v0": self.values.get(k), "base": base, "dir": d}
            if kind == "arm":
                drag["t0"] = self._ray_param(view, pos, base, d)
            else:
                drag["a0"] = self._screen_angle(view, pos, base, d)
            self.drag = drag

        def move(self, pos):
            d = self.drag
            view = bt._view()
            if d is None or view is None:
                return
            if d["kind"] == "arm":
                t = self._ray_param(view, pos, d["base"], d["dir"])
                if t is None or d["t0"] is None:
                    return
                value = d["v0"] + snap(t - d["t0"], bt.STEP)
            else:
                a = self._screen_angle(view, pos, d["base"], d["dir"])
                turn = (a - d["a0"] + 180.0) % 360.0 - 180.0
                value = d["v0"] + snap(turn, bt.STEP_DEG)
            self.values.set(d["key"], value)

        def cancel(self):
            d, self.drag = self.drag, None
            if d is not None:
                self.values.set(d["key"], d["v0"])

    return FaceTriad


def show(panel):
    try:
        return _triad_class()(panel)
    except Exception as _fw_err:
        _fw_log("facetriad.py:show", _fw_err)
        return None


def drop(panel):
    t = getattr(panel, "_fw_facetriad", None)
    panel._fw_facetriad = None
    if t is not None:
        try:
            t.remove()
        except Exception as _fw_err:
            _fw_log("facetriad.py:drop", _fw_err)


def install():
    """startup: Move Face's page gets the handles while it is open."""
    if not enabled():
        return False
    from . import moveface
    P = moveface.MoveFacePanel
    if getattr(P.__init__, "_fw_facetriad", False):
        return True
    ORIGINAL["init"], ORIGINAL["close"] = P.__init__, P._close

    def init(self, obj):
        ORIGINAL["init"](self, obj)
        self._fw_facetriad = show(self)

    def close(self):
        drop(self)
        return ORIGINAL["close"](self)
    init._fw_facetriad = True
    close._fw_facetriad = True
    P.__init__, P._close = init, close
    return True
