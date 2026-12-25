# SPDX-License-Identifier: LGPL-2.1-or-later
"""Where a point of the model is seen in the 3D view, in device pixels from the lower left corner.

In a view that is taller than wide (two documents side by side) FreeCAD's getPointOnViewport and getPointOnScreen give a
pixel too far from the middle of the view, by height / width: handles, labels and picks that go by it were looked for in
the wrong place. getPoint, the way back from a pixel, is right. All of the look asks here instead."""

import math

import FreeCAD as App

_suited = False     # the camera is given so that FreeCAD is right in a tall view just now (fwsketch/tallpick.py)
_errs = None        # does this FreeCAD give wrong pixels in a tall view: None until a tall view was measured


def on_screen(view, point):
    """The pixel (x, y) at which the point is seen, as view.getPointOnViewport(point) gives it in a wide view."""
    at = view.getPointOnViewport(point)
    try:
        w, h = view.getSize()
        if _suited or not errs(view, w, h):
            return at
        k = float(w) / h
        return type(at)((int(round((w - 1) / 2.0 + (at[0] - (w - 1) / 2.0) * k)),
                         int(round((h - 1) / 2.0 + (at[1] - (h - 1) / 2.0) * k))))
    except Exception as error:
        App.Console.PrintLog("FreeCAD viewpixel: %s\n" % error)
        return at


def errs(view, w, h):
    """FreeCAD's own pixels are wrong in this view of w by h pixels."""
    return w < h and w >= 2 and _wrong(view, w, h)


def across(w, h):
    """How many of the view's w by h pixels the camera's height (or height angle) spans: h, and in a view taller than wide w,
    where FreeCAD widens what is seen until the camera's height fits the width."""
    return max(1, min(w, h))


def fit(view, how=None):
    """Zoom to Fit: view.fitAll(), or how() (another command that zooms to fit). In a view taller than wide Coin allows for the shape
    of the view twice, so the model came out too small, by width / height; here it fills such a view as it fills a wide one."""
    if view is None or not hasattr(view, "getCameraNode"):
        return (how or view.fitAll)()
    w, h = view.getSize()
    field = _field(view) if 2 <= w < h and _fits_far() else None
    if field is None:
        return (how or view.fitAll)()
    before = field.getValue()
    mark = before * 1.001               # tells "nothing to fit" from "it was fitted already"
    field.setValue(mark)
    try:
        done = (how or view.fitAll)()
    finally:
        field = _field(view)            # setCamera() can swap the camera
        far = field.getValue()
        if abs(far - mark) <= 1e-6 * mark:
            field.setValue(before)
        else:
            _nearer(view.getCameraNode(), field, far * float(w) / h)
    return done


def fit_active():
    """The message ViewFit to the window in front: a 3D view as fit() does it, a drawing as FreeCAD does."""
    import FreeCADGui as Gui
    document = Gui.ActiveDocument
    return fit(document.ActiveView if document is not None else None, lambda: Gui.SendMsgToActiveView("ViewFit"))


def fit_selection():
    """FreeCAD's Fit Selection, as fit() does it."""
    import FreeCADGui as Gui
    document = Gui.ActiveDocument
    return fit(document.ActiveView if document is not None else None, lambda: Gui.runCommand("Std_ViewFitSelection", 0))


def _field(view):
    cam = view.getCameraNode()
    return cam.height if hasattr(cam, "height") else cam.focalDistance


def _nearer(cam, field, size):
    if not hasattr(cam, "height"):
        from pivy import coin
        size /= math.cos(cam.heightAngle.getValue() / 2.0)      # what is nearer than the middle is seen larger, and there is no room beside it
        look = cam.orientation.getValue().multVec(coin.SbVec3f(0, 0, -1))
        cam.position.setValue(coin.SbVec3f(cam.position.getValue()) + look * (field.getValue() - size))
    field.setValue(size)


_far = None


def _fits_far():
    """Does this Coin fit a box into a view of half the width with a camera twice as high: asked once."""
    global _far
    if _far is None:
        from pivy import coin
        cam, box, got = coin.SoOrthographicCamera(), coin.SbBox3f(-1, -1, -1, 1, 1, 1), []
        cam.ref()
        for aspect in (0.5, 1.0):
            cam.viewBoundingBox(box, aspect, 1.0)
            got.append(cam.height.getValue())
        cam.unref()
        _far = got[0] > 1.5 * got[1]
    return _far


def suited(on):
    global _suited
    _suited = bool(on)


def _wrong(view, w, h):
    """Measured once, in the first view that is clearly tall: the point under a pixel must be seen at that pixel."""
    global _errs
    if _errs is None:
        if h < 1.1 * w:
            return _measured(view, w, h)
        _errs = _measured(view, w, h)
    return _errs


def _measured(view, w, h):
    back = view.getPointOnViewport(view.getPoint(0, 0))
    # right: (0, 0); wrong: away from the middle by h / w
    miss = (w / 2.0) * (float(h) / w - 1.0)
    return abs(back[0]) > 0.5 * miss and miss > 1.0
