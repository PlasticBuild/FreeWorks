# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Up To Body end condition on Extruded Boss/Base and Extruded Cut.

SolidWorks extrudes up to the body that is picked, also when the part has several bodies. FreeCAD's
"Up to shape" stops at the faces it is given, and a whole closed body (or a face of it plus "Select
all faces") makes it fail ("Unable to reach the selected shape"), since the body's side and far
faces lie along the way. Here, whenever an extrude's Up To Body pick changes, the faces it keeps
become the faces of the picked bodies that look back at the profile; the extrude then stops where
it meets that body, as in SolidWorks. A pick of one face of a body stands for the whole body.

Up To Next of an opened SOLIDWORKS part goes up to all faces of the solid before it (swfiles.rebuild_api._end_on_next).
FreeCAD names faces anew when that solid is rebuilt, and the extrude ended on the ones that kept their name only. All of
its faces are named again as soon as the solid has its new shape, before the extrude is rebuilt.

Up To Surface of an opened SOLIDWORKS part can need the face beside the picked one as well (rebuild_api._end_on_named).
Those two are no picked body and stay as they are (AX108C).

An App document observer (no Gui slots); the rewrite runs after the change, outside the recompute (Up To Next: in it).
"""
import FreeCAD as App

try:
    from PySide import QtCore
except ImportError:
    QtCore = None

TYPES = ("PartDesign::Pad", "PartDesign::Pocket")
NEXT = "FwUpToNext"     # + "" or "2": how many faces an extrude that ends Up To Next was given
SURFACE = "FwUpToSurface"   # the same for one that ends Up To Surface at more than one face
V = App.Vector
_busy = set()


def profile_shape(feature):
    """The profile's shape in the body's own coordinates: the sketch's, the binder's, or only the face picked."""
    profile, subs = feature.Profile if isinstance(feature.Profile, tuple) else (feature.Profile, [])
    if subs and str(subs[0]).startswith("Face"):
        return profile.Shape.getElement(subs[0])
    return profile.Shape


def own_direction(feature, side2=False):
    """The way the extrude goes (side2: its Direction 2), in its body's own coordinates, where its Profile, Direction
    and Shape are. None when it is not known."""
    try:
        profile = feature.Profile[0] if isinstance(feature.Profile, tuple) else feature.Profile
        axis = getattr(feature, "ReferenceAxis", None)
        if getattr(feature, "UseCustomVector", False) or (axis and (axis[1] or [""])[0] != "N_Axis") \
                or not profile.isDerivedFrom("Part::Part2DObject"):
            d = V(feature.Direction)            # FreeCAD keeps a cut's real way there, not the reference's; and a
                                                # binder's or a face's own, which its Placement does not tell
        else:
            d = profile.Placement.Rotation.multVec(V(0, 0, 1))
            if feature.TypeId == "PartDesign::Pocket":
                d = -d                          # a cut goes into the sketch's back
        if bool(getattr(feature, "Reversed", False)) != bool(side2):
            d = -d
        return d.normalize() if d.Length > 1e-12 else None
    except Exception:
        return None


def _frame(obj):
    """Where obj's own coordinates are in the model: its body's placement."""
    group = obj.getParentGeoFeatureGroup()
    return group.getGlobalPlacement() if group is not None else App.Placement()


def _seen_from(feature, obj):
    """(the extrude's way, its profile's middle) in obj's own coordinates; (None, None) when not known."""
    d, start = own_direction(feature), _start(feature)
    if d is None:
        return None, None
    turn = _frame(obj).inverse().multiply(_frame(feature))
    return turn.Rotation.multVec(d), None if start is None else turn.multVec(start)


def _normal(face):
    u0, u1, v0, v1 = face.ParameterRange
    return face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)


def solids_picked(obj, subs):
    shape = obj.Shape
    if not subs:
        return list(shape.Solids)
    out = []
    for sub in subs:
        try:
            el = shape.getElement(sub)
        except Exception:
            continue
        for s in shape.Solids:
            if any(el.isSame(f) for f in s.Faces) or any(el.isSame(e) for e in s.Edges) or \
                    any(el.isSame(v) for v in s.Vertexes):
                if not any(s.isSame(o) for o in out):
                    out.append(s)
    return out


def _start(feature):
    try:
        return profile_shape(feature).BoundBox.Center
    except Exception:
        return None


def facing_faces(obj, solids, d, start=None):
    """Face names of obj on these solids whose outside looks against d (the near side), ahead of
    the profile (start) when it is known."""
    names = []
    for i, f in enumerate(obj.Shape.Faces):
        if not any(any(f.isSame(g) for g in s.Faces) for s in solids):
            continue
        try:
            if _normal(f).dot(d) < -1e-6 and (start is None or (f.CenterOfMass - start).dot(d) > 1e-6):
                names.append("Face%d" % (i + 1))
        except Exception:
            continue
    return names


def _near_faces(feature, obj, solids):
    """The faces of these solids that the extrude meets. FreeCAD goes to the picked shape also with Reverse Direction on;
    a body on that other side is seen from there."""
    d, start = _seen_from(feature, obj)
    if d is None:
        return []
    return facing_faces(obj, solids, d, start) or facing_faces(obj, solids, -d, start)


def _body_of(obj):
    for b in getattr(obj, "InList", []) or []:
        if b.TypeId == "PartDesign::Body" and obj in b.Group:
            return b
    return None


def _current(obj, feature):
    """SolidWorks' Up To Body is the body as it is now: a feature of another body stands for that body's tip."""
    b = _body_of(obj)
    if b is None or b is _body_of(feature) or b.Tip is None or b.Tip is obj or not b.Tip.Shape.Solids:
        return obj
    return b.Tip


def ends_on_next(feature, side=""):
    """Whether Up To Shape stands for Up To Next. FreeCAD keeps a name for each face, also for one it has lost, so a list
    of another length is what the user picked since."""
    faces = getattr(feature, NEXT + side, 0)
    refs = getattr(feature, "UpToShape" + side, None) if faces else None
    return bool(refs) and getattr(feature, "Type" + side) == "UpToShape" and len(refs) == 1 and len(refs[0][1]) == faces


def ends_on_surface(feature):
    """Whether the faces in Up To Shape are the ones the file was opened with. Another number, or faces of another body,
    is what the user picked since."""
    refs = feature.UpToShape
    return len(refs) == 1 and 0 < getattr(feature, SURFACE, 0) == len(refs[0][1]) and _body_of(refs[0][0]) is _body_of(feature)


def name_again(feature):
    """An extrude that ends Up To Next gets the names of all faces the solid before it has now."""
    base, key = feature.BaseFeature, (feature.Document.Name, feature.Name)
    if base is None or key in _busy:
        return
    for side in ("", "2"):
        if not ends_on_next(feature, side):
            continue
        faces = tuple("Face%d" % (i + 1) for i in range(len(base.Shape.Faces)))
        if faces and getattr(feature, "UpToShape" + side) != [(base, faces)]:
            _busy.add(key)
            try:
                setattr(feature, NEXT + side, len(faces))
                setattr(feature, "UpToShape" + side, [(base, faces)])
            finally:
                _busy.discard(key)


def normalised(feature):
    """The UpToShape value SolidWorks' Up To Body means, or None when it is right already."""
    if feature.TypeId not in TYPES or getattr(feature, "Type", "") != "UpToShape" or ends_on_next(feature) \
            or ends_on_surface(feature):
        return None
    if own_direction(feature) is None:
        return None
    refs = list(getattr(feature, "UpToShape", []) or [])
    out = []
    for obj, subs in refs:
        if obj is None or obj.Shape.isNull() or not obj.Shape.Solids:
            out.append((obj, subs))
            continue
        now = _current(obj, feature)
        if now is not obj:
            names = _near_faces(feature, now, solids_picked(now, []))
            out.append((now, names) if names else (obj, subs))
            continue
        names = _near_faces(feature, obj, solids_picked(obj, list(subs)))
        out.append((obj, names or list(subs)))
    same = len(out) == len(refs) and all(a[0] is b[0] and sorted(a[1]) == sorted(b[1]) for a, b in zip(out, refs))
    return None if same else out


def fix(feature):
    key = (feature.Document.Name, feature.Name)
    if key in _busy:
        return False
    value = normalised(feature)
    if value is None:
        return False
    _busy.add(key)
    try:
        feature.UpToShape = value
        feature.Document.recompute()
    finally:
        _busy.discard(key)
    return True


def turned_round(feature):
    """Reverse Direction was pressed: both directions get the faces of the picked bodies on their new sides at once, not
    only on OK, so that the preview shows what OK makes. In the same Undo step as Reversed itself: written later, an Undo
    in the Properties panel took back Reversed alone, and the extrude stayed on the wrong side."""
    key = (feature.Document.Name, feature.Name)
    if key in _busy or getattr(feature, "Type", "") != "UpToShape" and getattr(feature, "Type2", "") != "UpToShape":
        return
    first, second = normalised(feature), _second_way(feature)
    if first is None and second is None:
        return
    _busy.add(key)
    try:
        if first is not None:
            feature.UpToShape = first
        if second is not None:
            feature.UpToShape2 = second
    finally:
        _busy.discard(key)


def _second_way(feature):
    """The UpToShape2 value for the side Direction 2 goes to now, or None when it is right already."""
    refs = list(getattr(feature, "UpToShape2", None) or [])
    if getattr(feature, "SideType", "") != "Two sides" or feature.Type2 != "UpToShape" or len(refs) != 1 \
            or refs[0][0] is None or ends_on_next(feature, "2"):
        return None
    from .pmfields import first_face
    target, faces = refs[0]
    name = first_face(feature, target, side2=True)      # as a pick in its box does; None: nothing there, it says so
    return None if name is None or name in faces else [(target, [name])]


def _by_user(feature):
    """Whether Reversed changes because someone changes it: not while a file opens, in an undo or a rebuild, nor when
    FreeWorks turns the extrude round for a moment to compute it."""
    doc = feature.Document
    if doc.Restoring or doc.Transacting or doc.Recomputing:
        return False
    from . import draftends, uptoends
    return not uptoends.busy(feature) and not draftends.busy(feature)


class _Watch:
    def slotChangedObject(self, obj, prop):     # an App observer: FreeCAD allows this one
        if prop == "Reversed":
            try:
                if obj.TypeId in TYPES and _by_user(obj):
                    turned_round(obj)
            except Exception as err:
                App.Console.PrintLog("FreeCAD: upbody.py:reverse direction: %s\n" % err)
            return
        if prop == "Shape" or prop.startswith("UpToShape"):
            # the solid before an Up To Next is new, or FreeCAD has just put a "?" before the names it lost by that
            try:
                if not obj.Document.Transacting and not obj.Document.Restoring:     # an undo brings the old names back too
                    # (InList names the extrude once for every face it has in its list)
                    for feature in {x.Name: x for x in obj.InList}.values() if prop == "Shape" else [obj]:
                        if getattr(feature, "TypeId", "") in TYPES and (prop != "Shape" or feature.BaseFeature is obj):
                            name_again(feature)
            except Exception as err:
                App.Console.PrintLog("FreeCAD: upbody.py:up to next: %s\n" % err)
        if prop not in ("UpToShape", "Type") or getattr(obj, "TypeId", "") not in TYPES:
            return
        try:
            key = (obj.Document.Name, obj.Name)
        except Exception:
            return
        if key in _busy or QtCore is None:
            return
        from . import calmpanel as _calm      # (Pad-close audit) not inside a panel's close or an undo
        _calm.later(lambda d=key[0], n=key[1]: _later(d, n), obj.Document, obj, ms=1)

    def slotRecomputedObject(self, obj):
        """The body an extrude goes up to changed (a feature added, or edited so its faces are numbered again):
        its near faces are found again."""
        try:
            if QtCore is None or getattr(obj, "TypeId", "") == "PartDesign::Body":
                return
            body = _body_of(obj)
            if body is None:
                return
            doc = obj.Document
            for x in doc.Objects:
                if x.TypeId not in TYPES or getattr(x, "Type", "") != "UpToShape" or (doc.Name, x.Name) in _busy:
                    continue
                if any(o is not None and _body_of(o) is body and (o is obj and getattr(o, "FwDatumRef", "") or _body_of(x) is not body)
                       for o, _s in (x.UpToShape or [])):      # (otherbody.whole: the copy of another body is in this one)
                    from . import calmpanel as _calm
                    _calm.later(lambda d=doc.Name, n=x.Name: _later(d, n), doc, x, ms=1)
        except Exception:
            return

    def slotDeletedObject(self, obj):
        """A feature of that body deleted (or its making undone): the extrude goes up to the body's tip then."""
        try:
            if QtCore is None:
                return
            body = _body_of(obj)
            if body is None:
                return
            # not in the body itself: there FreeCAD goes up to the solid before the extrude, and the tip may be the extrude
            names = [x.Name for x in obj.InList if x.TypeId in TYPES and getattr(x, "Type", "") == "UpToShape"
                     and _body_of(x) is not body and any(o is obj for o, _s in (x.UpToShape or []))]
            if names:
                from . import calmpanel as _calm      # a Cancel deletes the feature: after the panel's close
                _calm.calm(lambda d=obj.Document.Name, b=body.Name, ns=names: _refill(d, b, ns), obj.Document, body, tries=3000)    # 10 min (review N1)
        except Exception:
            return


def _refill(doc_name, body_name, names):
    try:
        doc = App.getDocument(doc_name)
        body = doc.getObject(body_name)
    except Exception:
        return
    tip = getattr(body, "Tip", None) if body is not None else None
    if tip is None or tip.Shape.isNull() or not tip.Shape.Solids:
        return
    for n in names:
        x = doc.getObject(n)
        if x is None or getattr(x, "Type", "") != "UpToShape":
            continue
        refs = [(o, s) for o, s in (x.UpToShape or []) if o is not None]
        if any(_body_of(o) is body for o, _s in refs):
            continue
        faces = _near_faces(x, tip, list(tip.Shape.Solids))
        if not faces:
            continue
        key = (doc.Name, x.Name)
        _busy.add(key)
        try:
            x.UpToShape = refs + [(tip, faces)]
            doc.recompute()
        finally:
            _busy.discard(key)


def _later(doc_name, name):
    try:
        feature = App.getDocument(doc_name).getObject(name)
    except Exception:
        return
    if feature is not None:
        fix(feature)


WATCH = [None]


def install():
    if WATCH[0] is None:
        WATCH[0] = _Watch()
        App.addDocumentObserver(WATCH[0])
