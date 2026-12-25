# SPDX-License-Identifier: LGPL-2.1-or-later
"""A part keeps its colours when an assembly hole or cut goes through it.

The component then shows a cut copy of the part (asmfeature), and that copy had FreeCAD's default grey. It takes the
appearances of the part: each face those of the part's face it is a piece of, the faces that the cut makes those of the
whole part, as SolidWorks shows them. It follows when the part gets another appearance, and a file from before opens with
the right colours, without counting as changed."""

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

VALUES = ("DiffuseColor", "AmbientColor", "SpecularColor", "EmissiveColor", "Shininess", "Transparency")
PROPS = ("ShapeAppearance", "Transparency")


def _key(material):
    out = []
    for name in VALUES:
        value = getattr(material, name)
        out += [round(v, 4) for v in (value if isinstance(value, tuple) else (value,))]
    return tuple(out)


def _pieces(obj, at=None):
    """[(face, its material, whether that is the whole part's)] of what a component shows, in its own frame."""
    if obj.TypeId == "App::Part":
        out = []
        for o in obj.Group:
            if o.ViewObject is not None and o.ViewObject.Visibility and (o.TypeId == "App::Part" or hasattr(o, "Shape")):
                out += _pieces(o, (at or App.Placement()).multiply(o.Placement))
        return out
    body = obj if obj.TypeId == "PartDesign::Body" else None
    tip = getattr(body, "Tip", None) or obj
    looks = list(tip.ViewObject.ShapeAppearance)
    shape = tip.Shape.copy()
    if body is None:
        shape.Placement = at or App.Placement()
    elif at is not None:
        shape.Placement = at.multiply(shape.Placement)
    faces = shape.Faces
    if len(looks) != len(faces):
        looks = looks[:1] * len(faces)
    keys = [_key(m) for m in looks]
    own = set()
    if body is not None and len(set(keys)) > 1:
        from . import appearance
        if appearance.stored(body):
            appearance.face_colours(body, own)
    if not own or len(own) == len(faces):       # the look that most of it has
        area = {}
        for f, k in zip(faces, keys):
            area[k] = area.get(k, 0.) + f.Area
        most = max(area, key=area.get) if area else None
        own = {i for i, k in enumerate(keys) if k != most}
    return [(f, m, i not in own) for i, (f, m) in enumerate(zip(faces, looks))]


def _points(face):
    from . import appearance
    points = appearance._samples(face)
    if not points:          # its middle is all holes
        points = [e.valueAt((e.FirstParameter + e.LastParameter) / 2) for e in face.Edges[:6] if not e.Degenerated]
    return points


def looks(target, shape):
    """The appearances of shape, a cut copy of target in target's own frame: one, or one for each face."""
    from . import appearance
    pieces = _pieces(target)
    whole = next((m for _f, m, plain in pieces if plain), pieces[0][1] if pieces else None)
    if whole is None:
        return []
    base = _key(whole)
    others = [(f, m, f.BoundBox) for f, m, _plain in pieces if _key(m) != base]
    if not others:
        return [whole]
    out = []
    for face in shape.Faces:
        points, look = None, whole
        for f, m, box in others:
            if type(f.Surface) is not type(face.Surface):
                continue
            points = points if points is not None else _points(face)
            near = App.BoundBox(box)
            near.enlarge(1e-4)
            if all(near.isInside(p) for p in points) and appearance._on(points, f):
                look = m
                break
        out.append(look)
    return out if any(m is not whole for m in out) else [whole]


_SEEN = {}          # cut copy -> what it was painted for. A tool that fades some of its faces for a moment is left alone


def paint(body):
    """The cut copy body gets the colours of the part it stands for."""
    from . import asmfeature as af
    vo = body.ViewObject if App.GuiUp else None
    if vo is None or not hasattr(vo, "ShapeAppearance") or body.Shape.isNull():
        return
    target = af.source(body)
    if target is None or target.ViewObject is None:
        return
    key, stamp = (body.Document.Name, body.Name), (body.Shape.hashCode(), _stamp(target))
    if _SEEN.get(key) == stamp:
        return
    want = looks(target, af._local(body))
    if want and [_key(m) for m in want] != [_key(m) for m in vo.ShapeAppearance]:
        vo.ShapeAppearance = want
    _SEEN[key] = stamp


def _stamp(obj):
    if obj.TypeId == "App::Part":
        return tuple(_stamp(o) + (o.ViewObject.Visibility,) for o in obj.Group
                     if o.ViewObject is not None and (o.TypeId == "App::Part" or hasattr(o, "Shape")))
    tip = getattr(obj, "Tip", None) or obj
    return (tip.Document.Name, tip.Name, tip.Shape.hashCode(), tuple(_key(m) for m in tip.ViewObject.ShapeAppearance))


def _bodies(doc):
    from . import asmfeature as af
    return [o for o in doc.findObjects("Part::FeaturePython") if af.is_body(o)]


def refresh(doc):
    """Not a change by the user: no Undo step, and the file doesn't count as changed."""
    from . import cleanopen
    bodies = _bodies(doc)
    if not bodies:
        return
    with cleanopen.unchanged(doc):
        for body in bodies:
            try:
                paint(body)
            except Exception as err:
                _fw_log("asmcutlook.py:paint", err)


_DUE = []


def _refresh_all():
    _DUE[:] = []
    for doc in list(App.listDocuments().values()):
        try:
            if not doc.Restoring and not doc.Transacting:
                refresh(doc)
        except Exception as err:
            _fw_log("asmcutlook.py:refresh", err)


def _changed(vp, prop):
    """An appearance changed somewhere: the cut copies are looked at once, when FreeCAD is through."""
    if prop not in PROPS or _DUE:
        return
    try:
        obj = vp.Object
        if obj.Document.Restoring or not hasattr(obj, "Shape"):
            return
    except Exception:
        return
    from PySide import QtCore
    _DUE.append(1)
    QtCore.QTimer.singleShot(0, _refresh_all)


def install():
    from . import restorehook, viewwatch
    viewwatch.listen(_changed)
    restorehook.on_restored(refresh)
