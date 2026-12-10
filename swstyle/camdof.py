# SPDX-License-Identifier: LGPL-2.1-or-later
"""camdof-050: the camera's Depth of Field, as SolidWorks' Camera PropertyManager has it.

SolidWorks' camera has a depth of field: a distance that is in focus and a range around it. It "is indicated
by three planes. The middle plane is the focus point, beyond the two outside planes the camera starts to become
out of focus", and it is set "using the depth of field box on the camera property manager"; renders through
the camera are sharp between the outer planes and blur beyond them (SolidWorks blog, "Snapshots of PhotoView
360: Viewpoint", 2013). FreeWorks' Camera PropertyManager (cameras.py) had Camera Type, Target Point, Camera
Position, Camera Rotation and Field of View, but no Depth of Field.

With this on:
- the Camera PropertyManager ends with a Depth of Field group (ticked in its header to use it): Selection for
  in-focus (pick a vertex, edge or face: the in-focus distance becomes the distance to it along the camera's
  line of sight), Distance (camera to the in-focus plane) and Range (between the two outer planes). A camera
  starts with the in-focus plane at its target and a range of a fifth of that distance. Cancel puts them back;
- the camera's symbol draws the three planes across what it sees (the middle one at the in-focus distance,
  the outer two at half the range before and after it) while Depth of Field is ticked;
- a render (Render Tools: Integrated Preview, Preview Window, Final Render, Schedule Render) made while the
  view looks through such a camera (Camera View) is blurred by distance: sharp between the outer planes,
  more blurred the further outside them. The distances come from a depth picture of the same view (the
  model drawn white, fading to black with distance, by Coin's linear fog), so a ray-traced render is
  blurred the same way.

Off by default: User parameter:BaseApp/Preferences/Mod/FreeWorks/CameraDepthOfField (bool; the Camera
PropertyManager at its next opening, renders at once).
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

import FreeCAD as App

PARAM = "CameraDepthOfField"
PROPS = (("DepthOfField", "App::PropertyBool", "Depth of Field: renders through the camera blur outside the range"),
         ("FocusDistance", "App::PropertyDistance", "Depth of Field: distance from the camera to the in-focus plane"),
         ("FocusRange", "App::PropertyDistance", "Depth of Field: distance between the two outer planes"))
LEVELS = 4              # blur steps: 1, 2, 4, 8 x shrink
FAR_FACTOR = 3.0        # the depth picture reaches out to this many times the far plane


def enabled():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(PARAM, False)
    except Exception:
        return False


def _length(obj):
    try:
        return max((obj.Target - obj.Position).Length, 1e-3)
    except Exception:
        return 100.0


def ensure(obj):
    """The three properties on a camera (a camera made before gets its in-focus plane at the target)."""
    for name, kind, tip in PROPS:
        if name not in obj.PropertiesList:
            obj.addProperty(kind, name, "Depth of Field", tip)
            if name == "FocusDistance":
                obj.FocusDistance = _length(obj)
            elif name == "FocusRange":
                obj.FocusRange = _length(obj) * 0.2


def _f(v):
    try:
        return float(getattr(v, "Value", v))
    except Exception:
        return 0.0


def on(obj):
    return enabled() and bool(getattr(obj, "DepthOfField", False))


def planes(obj):
    """(near, focus, far) distances from the camera."""
    focus = max(_f(obj.FocusDistance), 1e-3)
    half = max(_f(obj.FocusRange), 0.0) / 2.0
    return max(focus - half, 1e-3), focus, focus + half


def plane_corners(obj, d, side, up, aspect=1.33):
    """[[4 corners] for near, focus, far]: rectangles across the camera's view (cameras.CameraObject.execute)."""
    t = math.tan(math.radians(float(obj.FieldOfView)) / 2.0)
    out = []
    for s in planes(obj):
        half = s * t
        base = obj.Position + d * s
        out.append([base + side * (sx * half * aspect) + up * (sy * half)
                    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))])
    return out


def plane_edges(obj, d, side, up):
    """Part edges of the three planes while Depth of Field is on, else []."""
    if not on(obj):
        return []
    import Part
    edges = []
    for corners in plane_corners(obj, d, side, up):
        edges += [Part.LineSegment(corners[i], corners[(i + 1) % 4]).toShape() for i in range(4)]
    return edges


def focus_from(position, target, point):
    """The in-focus distance for a picked point: along the camera's line of sight."""
    d = target - position
    if d.Length < 1e-9:
        return (point - position).Length
    d = App.Vector(d).normalize()
    return max((point - position).dot(d), 1e-3)


# ---------------------------------------------------------------- the PropertyManager
def snapshot(obj):
    return tuple(getattr(obj, n, None) for n, _k, _t in PROPS) if enabled() else None


def restore(obj, snap):
    if snap is None:
        return
    for (name, _k, _t), value in zip(PROPS, snap):
        if value is not None:
            setattr(obj, name, value)


def section(panel, lay):
    """CameraPanel: the Depth of Field group at the end (None while off)."""
    if not enabled():
        return None
    from PySide import QtWidgets
    obj = panel.obj
    ensure(obj)
    box = QtWidgets.QGroupBox("Depth of Field")
    box.setObjectName("SWCameraDepthOfField")
    box.setCheckable(True)
    box.setChecked(bool(obj.DepthOfField))
    box.setToolTip("Renders through this camera are sharp between the outer planes and blur beyond them.")
    g = QtWidgets.QGridLayout(box)
    by = QtWidgets.QCheckBox("Selection for in-focus")
    by.setObjectName("SWCameraFocusBySelection")
    by.setToolTip("Pick a vertex, edge or face in the graphics area: it becomes the in-focus distance.")
    by.toggled.connect(lambda checked: panel._by_selection("Focus", checked))
    g.addWidget(by, 0, 0, 1, 2)
    picked = QtWidgets.QLineEdit()
    picked.setObjectName("SWCameraFocusPicked")
    picked.setReadOnly(True)
    picked.setPlaceholderText("Pick a vertex, edge or face")
    picked.setVisible(False)
    g.addWidget(picked, 1, 0, 1, 2)
    panel.by_sel["Focus"], panel.picked["Focus"] = by, picked
    spins = {}
    for row, (key, label, tip) in enumerate((("FocusDistance", "Distance:", "From the camera to the in-focus plane"),
                                             ("FocusRange", "Range:", "Between the two outer planes"))):
        s = QtWidgets.QDoubleSpinBox()
        s.setObjectName("SWCamera" + key)
        s.setRange(0.0 if key == "FocusRange" else 0.01, 1e7)
        s.setDecimals(2)
        s.setSuffix(" mm")
        s.setValue(_f(getattr(obj, key)))
        s.setToolTip(tip)
        s.valueChanged.connect(lambda *a: changed(panel))
        g.addWidget(QtWidgets.QLabel(label), 2 + row, 0)
        g.addWidget(s, 2 + row, 1)
        spins[key] = s
    box.toggled.connect(lambda *a: changed(panel))
    panel.dof = {"box": box, "spins": spins}
    lay.addWidget(box)
    return box


def changed(panel):
    dof = getattr(panel, "dof", None)
    if not dof:
        return
    o = panel.obj
    o.DepthOfField = dof["box"].isChecked()
    o.FocusDistance = dof["spins"]["FocusDistance"].value()
    o.FocusRange = dof["spins"]["FocusRange"].value()
    o.recompute()


def picked_point(panel, point):
    """CameraPanel.addSelection while Selection for in-focus is on."""
    dof = getattr(panel, "dof", None)
    if not dof:
        return
    o = panel.obj
    dof["spins"]["FocusDistance"].setValue(focus_from(o.Position, o.Target, point))


# ---------------------------------------------------------------- renders
def active(view):
    """The camera the view looks through, when its Depth of Field is on; else None."""
    if not enabled() or view is None:
        return None
    try:
        from . import cameras
        looking = cameras._looking.get(id(view))
        if not looking:
            return None
        doc = App.getDocument(looking[0])
        cam = doc.getObject(looking[1]) if doc is not None else None
        return cam if cam is not None and on(cam) else None
    except Exception as _fw_err:
        _fw_log("camdof.py:active", _fw_err)
        return None


def depth_image(view, w, h, far):
    """A grey picture of the view: white at the eye, black at far and beyond (and on the background)."""
    from pivy import coin
    import os
    import tempfile
    import time
    from PySide import QtGui
    try:        # the whole scene, so the floor shadow and Ambient Occlusion's skin are drawn white too
        root = view.getViewer().getSoRenderManager().getSceneGraph()
    except Exception:
        root = view.getSceneGraph()
    shader = False
    try:        # RealView's shader draws its own colour: off for the depth picture, back on after
        from . import viewsettings
        shader = viewsettings.realview_on(view)
        if shader:
            viewsettings.set_realview(False, view)
    except Exception as _fw_err:
        _fw_log("camdof.py:realview", _fw_err)
    model = coin.SoLightModel()
    model.model = coin.SoLightModel.BASE_COLOR
    model.setOverride(True)
    mat = coin.SoMaterial()
    mat.diffuseColor.setValue(1.0, 1.0, 1.0)
    mat.emissiveColor.setValue(1.0, 1.0, 1.0)
    mat.transparency.setValue(0.0)
    mat.setOverride(True)
    env = coin.SoEnvironment()
    env.fogType = coin.SoEnvironment.LINEAR
    env.fogColor.setValue(0.0, 0.0, 0.0)
    env.fogVisibility = float(far)
    nodes = (env, model, mat)
    for i, n in enumerate(nodes):
        root.insertChild(n, i)
    tmp = os.path.join(tempfile.gettempdir(), "fw_depth_%d.png" % int(time.time() * 1000))
    try:
        view.saveImage(tmp, int(w), int(h), "Black")
        img = QtGui.QImage(tmp)
    finally:
        for n in nodes:
            root.removeChild(n)
        if shader:
            try:
                from . import viewsettings
                viewsettings.set_realview(True, view)
            except Exception as _fw_err:
                _fw_log("camdof.py:realview-back", _fw_err)
        try:
            os.remove(tmp)
        except OSError:
            pass
    return img


def _array(img):
    """A QImage as a numpy array (h, w, 4) of floats 0..1, RGBA."""
    import numpy as np
    from PySide import QtGui
    img = img.convertToFormat(QtGui.QImage.Format_RGBA8888)
    w, h, line = img.width(), img.height(), img.bytesPerLine()
    bits = img.constBits()
    try:
        raw = bytes(bits)
    except TypeError:
        bits.setsize(line * h)
        raw = bytes(bits)
    a = np.frombuffer(raw, np.uint8)[:line * h].reshape(h, line)[:, :w * 4].reshape(h, w, 4)
    return a.astype(np.float32) / 255.0


def _image(a):
    import numpy as np
    from PySide import QtGui
    h, w = a.shape[:2]
    data = np.ascontiguousarray((np.clip(a, 0.0, 1.0) * 255.0 + 0.5).astype(np.uint8))
    img = QtGui.QImage(data.tobytes(), w, h, w * 4, QtGui.QImage.Format_RGBA8888)
    return img.copy()


def amount(depth, near, far, rng):
    """0 (sharp) .. 1 (most blurred) for distances: 0 between near and far, rising over one range outside."""
    import numpy as np
    span = max(float(rng), 1e-6)
    out = np.maximum(near - depth, 0.0) + np.maximum(depth - far, 0.0)
    return np.clip(out / span, 0.0, 1.0)


def _soft(img, k):
    """img shrunk k times and grown back: a blur about k pixels wide."""
    from PySide import QtCore
    w, h = img.width(), img.height()
    small = img.scaled(max(1, w // k), max(1, h // k), QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)
    return small.scaled(w, h, QtCore.Qt.IgnoreAspectRatio, QtCore.Qt.SmoothTransformation)


def blur(img, depth_img, cam, far_reach):
    """The render blurred by distance from the camera (depth_img: depth_image of the same view)."""
    import numpy as np
    from PySide import QtCore
    if depth_img is None or depth_img.isNull() or img.isNull():
        return img
    if depth_img.size() != img.size():
        depth_img = depth_img.scaled(img.width(), img.height(), QtCore.Qt.IgnoreAspectRatio,
                                     QtCore.Qt.FastTransformation)
    near, focus, far = planes(cam)
    v = _array(depth_img)[:, :, 0]
    depth = (1.0 - v) * float(far_reach)
    t = amount(depth, near, far, max(_f(cam.FocusRange), focus * 0.05)) * (LEVELS - 1)
    out = None
    for i in range(LEVELS):           # one blur step at a time: each pixel takes the two steps around its t
        weight = np.maximum(0.0, 1.0 - np.abs(t - i))[:, :, None]
        if not weight.any():
            continue
        level = _array(img if i == 0 else _soft(img, 2 ** i))
        out = level * weight if out is None else out + level * weight
    return _image(out) if out is not None else img


def wrap(done, w, h, with_camera, view):
    """renderout.grab: done(image, note) with the picture blurred when the view looks through a camera with
    Depth of Field on. The depth picture is taken now, through the same camera, at the render's size."""
    cam = active(view)
    if cam is None:
        return done
    try:
        reach = planes(cam)[2] * FAR_FACTOR
        depth = with_camera(lambda: depth_image(view, w, h, reach))
    except Exception as _fw_err:
        _fw_log("camdof.py:depth", _fw_err)
        return done

    def blurred(img, note=""):
        try:
            img = blur(img, depth, cam, reach)
            note = (note + "; " if note else "") + "depth of field of %s" % cam.Label
        except Exception as _fw_err:
            _fw_log("camdof.py:blur", _fw_err)
            note = (note + "; " if note else "") + "depth of field left out (%s)" % _fw_err
        done(img, note)
    return blurred
