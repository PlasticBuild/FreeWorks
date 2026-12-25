# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Flip side to cut (Cut-Extrude): the cut takes away the material OUTSIDE the
profile instead of inside it.

FreeCAD's Pocket cuts inside its profile only. Here the Pocket's profile becomes a helper
sketch in the body, made from the person's sketch: every edge of it (external geometry that
follows the sketch, kept defining so it is part of the profile) inside a square larger than the
part. The profile is then "everything but the sketch", and the Pocket cuts that away, with all
its end conditions, depth, draft and both directions as before.

- The helper is hidden, sits right after the person's sketch, is named after it ("Sketch2
  Flip side"), and is rebuilt whenever that sketch changes (new or deleted entities).
- Turning the option off puts the person's sketch back as the profile and deletes the helper.
- The person's sketch stays the one to edit; the Cut-Extrude still depends on it.
- Cut-Revolve (SolidWorks 2024): the same on a Groove. The outside is a rectangle that starts at the
  axis of revolution and lies on the profile's side of it (a profile region may not cross the axis),
  so the groove takes away everything outside the revolved profile within its angle. A centreline of
  the sketch used as the axis is copied into the helper as its own construction line.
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

PROP = "SWFlipSource"
AXIS = "SWFlipAxis"          # Groove: the source sketch's axis name ("Axis1") copied into the helper
LABEL = " Flip side"

_observer = None
_pending = set()


def helper_of(pocket):
    """The helper sketch the pocket's profile is, else None."""
    try:
        prof = pocket.Profile[0] if pocket.Profile else None
    except Exception:
        return None
    return prof if prof is not None and PROP in prof.PropertiesList else None


def source_of(pocket):
    h = helper_of(pocket)
    if h is not None:
        return h.getPropertyByName(PROP)
    try:
        return pocket.Profile[0] if pocket.Profile else None
    except Exception:
        return None


def _contours(pocket):
    """The pocket's Selected Contours profile object, else None."""
    try:
        from . import contours
        return contours.helper_of(pocket)
    except Exception:
        return None


def is_flipped(pocket):
    c = _contours(pocket)
    if c is not None:
        from . import contours
        return contours.flipped(c)
    return helper_of(pocket) is not None


def _edges(src):
    """The sketch's profile edges by their shape names: construction lines and points are not in the
    sketch's shape, so Edge<n> counts the other geometry only (a centreline drawn first no longer
    shifts every name by one)."""
    out = []
    for i, g in enumerate(src.Geometry):
        try:
            if src.getConstruction(i):
                continue
        except Exception as _fw_err:
            _fw_log("flipside.py:87", _fw_err)
        if type(g).__name__ == "Point":
            continue
        out.append("Edge%d" % (len(out) + 1))
    return out


def reach(size):
    """How far the cut goes past a part of this size. The square is made once, and what the part has grown to
    outside it stayed standing: ten times the size, and at least a metre."""
    return 10.0 * size + 1000.0


def _square(h, base):
    """Corners of a square round the part, in the sketch's own coordinates."""
    V = App.Vector
    size = 100.0
    cx = cy = 0.0
    try:
        inv = h.Placement.inverse()         # base.Shape is in the body's coordinates, as h is
        shape = base.Shape.copy()
        shape.transformShape(inv.toMatrix())
        bb = shape.BoundBox
        size = max(bb.XLength, bb.YLength, 1.0)
        cx, cy = (bb.XMin + bb.XMax) / 2.0, (bb.YMin + bb.YMax) / 2.0
    except Exception as _fw_err:
        _fw_log("flipside.py:107", _fw_err)
    r = reach(size)
    return [V(cx - r, cy - r, 0), V(cx + r, cy - r, 0), V(cx + r, cy + r, 0), V(cx - r, cy + r, 0)]


def _sketch_axis(sk, sub):
    """(point, direction) in sk's own coordinates of an axis named by sub, else None."""
    V = App.Vector
    if sub == "H_Axis":
        return V(0, 0, 0), V(1, 0, 0)
    if sub == "V_Axis":
        return V(0, 0, 0), V(0, 1, 0)
    lines = []
    if sub.startswith("Axis"):
        for i, g in enumerate(sk.Geometry):
            try:
                if sk.getConstruction(i) and type(g).__name__ == "LineSegment":
                    lines.append(g)
            except Exception as _fw_err:
                _fw_log("flipside.py:126", _fw_err)
        n = int(sub[4:] or 0)
    elif sub.startswith("Edge"):
        n = int(sub[4:]) - 1
        lines = list(sk.Geometry)
    else:
        return None
    if 0 <= n < len(lines) and type(lines[n]).__name__ == "LineSegment":
        g = lines[n]
        return V(g.StartPoint), V(g.EndPoint) - V(g.StartPoint)
    return None


def _axis_in(h, groove):
    """The groove's axis in the helper's coordinates (point, unit direction), z dropped, else None."""
    V = App.Vector
    try:
        ref = groove.ReferenceAxis
        obj, sub = (ref[0], (ref[1] or [""])[0]) if ref else (None, "")
    except Exception:
        obj, sub = None, ""
    p = d = None
    if obj is not None and obj.TypeId == "Sketcher::SketchObject":
        own = AXIS in h.PropertiesList          # (False: h is the person's sketch, not a helper)
        local = _sketch_axis(obj, sub) if obj is not h else None
        if obj is h and own and h.getPropertyByName(AXIS):
            local = _sketch_axis(h.getPropertyByName(PROP), h.getPropertyByName(AXIS))
            obj = h.getPropertyByName(PROP)
        elif obj is h:
            local = _sketch_axis(h, sub)
        if local is not None:
            pl = obj.getGlobalPlacement()
            p, d = pl.multVec(local[0]), pl.Rotation.multVec(local[1])
    if p is None:
        try:
            p, d = V(groove.Base), V(groove.Axis)
        except Exception:
            return None
        inv = h.Placement.inverse()         # these are in the body's coordinates, as h is
    else:
        inv = h.getGlobalPlacement().inverse()
    p, d = inv.multVec(p), inv.Rotation.multVec(d)
    p.z = d.z = 0.0
    if d.Length < 1e-9:
        return None
    return p, d.normalize()


def axis_line(groove, sketch):
    """The groove's axis in the sketch's own coordinates (point, unit direction), else None. For a groove made from
    a Selected Contours object, whose own axes stand for the sketch's."""
    ref = groove.ReferenceAxis
    obj, sub = (ref[0], (ref[1] or [""])[0]) if ref else (None, "")
    if obj is not None and obj is _contours(groove):
        line = _sketch_axis(sketch, getattr(obj, "AxisRef", "") if sub == "V_Axis" and getattr(obj, "AxisRef", "")
                            else sub)
        if line is not None:
            return line[0], App.Vector(line[1]).normalize()
    return _axis_in(sketch, groove)


def _half(h, base, src, groove):
    """Corners of a rectangle from the groove's axis out past the part, on the profile's side, in the
    helper's coordinates; None when the axis is unknown."""
    V = App.Vector
    axis = _axis_in(h, groove)
    if axis is None:
        return None
    p, d = axis
    n = V(-d.y, d.x, 0)
    size, centre = 100.0, None
    inv = h.Placement.inverse()             # the shapes are in the body's coordinates, as h is
    try:
        shape = (base if base is not None else src).Shape.copy()
        shape.transformShape(inv.toMatrix())
        bb = shape.BoundBox
        size = max(bb.XLength, bb.YLength, bb.ZLength, 1.0)
        centre = V((bb.XMin + bb.XMax) / 2.0, (bb.YMin + bb.YMax) / 2.0, 0)
    except Exception as _fw_err:
        _fw_log("flipside.py:189", _fw_err)
    try:
        # the side the profile is on: its edges' middle (src: the person's sketch, own coordinates)
        mids = [e.valueAt((e.FirstParameter + e.LastParameter) / 2.0) for e in src.Shape.Edges]
        if mids:
            m = sum(mids, V()) * (1.0 / len(mids))
            if (m - p).dot(n) < 0:
                n = n * -1
    except Exception as _fw_err:
        _fw_log("flipside.py:198", _fw_err)
    far = (centre - p).Length if centre is not None else 0.0
    r = reach(size) + far
    a, b = p - d * r, p + d * r
    return [a, b, b + n * r, a + n * r]


def _on_axis(src, axis):
    """[(from, to, name)] along the axis (point, unit direction): the profile's lines that lie on it, in order."""
    p, d = axis
    out = []
    names = iter(_edges(src))
    for i, g in enumerate(src.Geometry):
        if src.getConstruction(i) or type(g).__name__ == "Point":
            continue
        name = next(names)
        if type(g).__name__ != "LineSegment":
            continue
        ends = [g.StartPoint - p, g.EndPoint - p]
        if all((e - d * e.dot(d)).Length < 1e-6 for e in ends):
            t = sorted(e.dot(d) for e in ends)
            out.append((t[0], t[1], name))
    return sorted(out)


def _touches(src, axis, gaps):
    """The profile meets the axis in a point, not along a line. What is left inside such a profile would hold together
    in one point only, which is no solid (SolidWorks refuses it as zero-thickness geometry)."""
    import Part
    p, d = axis
    line = Part.makeLine(p - d * 1e5, p + d * 1e5)
    ends = [p + d * t for g in gaps for t in g[:2]]
    for i, g in enumerate(src.Geometry):
        if src.getConstruction(i) or type(g).__name__ == "Point":
            continue
        dist, near, _info = g.toShape().distToShape(line)
        if dist < 1e-6 and any(all((q - e).Length > 1e-5 for e in ends) for q, _on in near):
            return True
    return False


def _profile_edges(h, src, groove=None):
    """(names of the person's edges the helper takes, the edges on the axis). A line of the profile on the axis of a
    Cut-Revolve is no part of the outside: taken as well, it lay on the rectangle's own side there, the profile was no
    hole in it any more, and the cut took the whole part away."""
    names = _edges(src)
    if groove is None or groove.TypeId != "PartDesign::Groove":
        return names, []
    axis = _axis_in(h, groove)
    gaps = _on_axis(src, axis) if axis is not None else []
    skip = {g[2] for g in gaps}
    return [n for n in names if n not in skip], gaps


def _taken(h):
    """The names of the person's edges the helper has now."""
    return [sub for _obj, subs in h.ExternalGeometry for sub in subs]


def _add_half(h, pts, axis, gaps):
    """The outside rectangle, its side on the axis left open where the profile lies on it. The ends there are tied to the
    profile's corners and move with them."""
    import Part
    import Sketcher
    a, b, c, e = pts
    p, d = axis
    corners = [(-3 - i, pos, q) for i, g in enumerate(list(h.ExternalGeo)[2:]) if hasattr(g, "StartPoint")
               for pos, q in ((1, g.StartPoint), (2, g.EndPoint))]
    stops = [(a - p).dot(d)] + [t for g in gaps for t in g[:2]] + [(b - p).dot(d)]
    last = len(stops) - 1
    for k in range(0, last, 2):
        if stops[k + 1] - stops[k] < 1e-7:
            continue            # two lines of the profile meet on the axis
        i = h.addGeometry(Part.LineSegment(p + d * stops[k], p + d * stops[k + 1]), False)
        for own, at in ((1, k), (2, k + 1)):
            q = p + d * stops[at]
            near = [x for x in corners if (x[2] - q).Length < 1e-6] if 0 < at < last else []
            if near:
                h.addConstraint(Sketcher.Constraint("Coincident", i, own, near[0][0], near[0][1]))
    for u, v in ((b, c), (c, e), (e, a)):
        h.addGeometry(Part.LineSegment(u, v), False)


def sync(h, pocket=None):
    """Rebuild the helper from its source sketch."""
    import Part
    src = h.getPropertyByName(PROP)
    if src is None:
        return
    for prop in ("AttachmentSupport", "MapMode", "AttachmentOffset", "MapReversed"):
        try:
            if getattr(h, prop) != getattr(src, prop):
                setattr(h, prop, getattr(src, prop))
        except Exception as _fw_err:
            _fw_log("flipside.py:216", _fw_err)
    if h.MapMode == "Deactivated" and not h.Placement.isSame(src.Placement, 1e-9):
        h.Placement = src.Placement         # a sketch that is not attached stands where its Placement says
    try:
        h.recompute()
    except Exception as _fw_err:
        _fw_log("flipside.py:220", _fw_err)
    h.deleteAllGeometry()
    for _i in range(len(h.ExternalGeo)):
        if len(h.ExternalGeo) <= 2:      # the two axes come first
            break
        try:
            h.delExternal(len(h.ExternalGeo) - 3)
        except Exception as _fw_err:
            _fw_log("flipside.py:229", _fw_err)
            break
    names, gaps = _profile_edges(h, src, pocket)
    for sub in names:
        try:
            h.addExternal(src.Name, sub, True)       # defining: part of the profile
        except Exception as error:
            App.Console.PrintLog("FreeCAD: Flip side to cut: %s %s\n" % (sub, error))
    base = None
    if pocket is not None:
        base = getattr(pocket, "BaseFeature", None)
    if base is None:
        for o in h.InList:
            if PROP not in o.PropertiesList and getattr(o, "BaseFeature", None) is not None:
                base = o.BaseFeature
                break
    pts = None
    if pocket is not None and pocket.TypeId == "PartDesign::Groove":
        name = h.getPropertyByName(AXIS) if AXIS in h.PropertiesList else ""
        if name:
            line = _sketch_axis(src, name)
            if line is not None:
                import Part as _P
                h.addGeometry(_P.LineSegment(line[0], line[0] + line[1]), True)     # the helper's Axis0
        pts = _half(h, base, src, pocket)
        axis = _axis_in(h, pocket)
        if pts is not None and not _touches(src, axis, gaps):
            _add_half(h, pts, axis, gaps)
            return
        pts = None          # the square goes over the axis: the cut fails with FreeCAD's message, and takes nothing away
    if pts is None:
        pts = _square(h, base) if base is not None else _square(h, src)
    for i in range(4):
        h.addGeometry(Part.LineSegment(pts[i], pts[(i + 1) % 4]), False)


def set_flipped(pocket, on):
    """Flip side to cut on or off for a Pocket; True when it changed."""
    if bool(on) == is_flipped(pocket):
        return False
    doc = pocket.Document
    body = pocket.getParentGeoFeatureGroup()
    if _contours(pocket) is not None:
        # picked regions or contours: the outside of the picks is cut (SolidWorks with Selected Contours)
        from . import contours
        contours.set_options(pocket, FlipSide=bool(on))
        install()
        return True
    if on:
        src = pocket.Profile[0] if pocket.Profile else None
        if src is None or src.TypeId != "Sketcher::SketchObject" or body is None:
            raise RuntimeError("Flip side to cut needs a sketch as the profile.")
        h = doc.addObject("Sketcher::SketchObject", "FlipSide")
        body.insertObject(h, src, True)
        h.addProperty("App::PropertyLink", PROP, "FreeCAD", "The sketch this one is made from")
        h.setPropertyStatus(PROP, "Hidden")
        setattr(h, PROP, src)
        h.Label = src.Label + LABEL
        if pocket.TypeId == "PartDesign::Groove":
            h.addProperty("App::PropertyString", AXIS, "FreeCAD", "The source sketch's axis this one copies")
            h.setPropertyStatus(AXIS, "Hidden")
            try:
                ref = pocket.ReferenceAxis
                sub = (ref[1] or [""])[0] if ref and ref[0] is src else ""
            except Exception:
                sub = ""
            if sub.startswith("Axis"):
                setattr(h, AXIS, sub)
        sync(h, pocket)
        pocket.Profile = h
        _move_refs(pocket, src, h)
        try:
            h.ViewObject.Visibility = False
        except Exception as _fw_err:
            _fw_log("flipside.py:295", _fw_err)
    else:
        h = helper_of(pocket)
        src = h.getPropertyByName(PROP)
        pocket.Profile = src
        _move_refs(pocket, h, src)
        from . import spareprofile
        spareprofile.remove(h, pocket)
    install()
    return True


def _move_refs(pocket, old, new):
    """The Pocket's direction (its sketch normal, an axis of the sketch) follows the profile."""
    for prop in ("ReferenceAxis",):
        try:
            ref = getattr(pocket, prop)
            if not ref or ref[0] is not old:
                continue
            subs = list(ref[1])
            sub = subs[0] if subs else ""
            if sub.startswith("Edge"):
                continue        # a line of the person's sketch: the groove keeps it there
            if sub.startswith("Axis"):
                if AXIS in new.PropertiesList:
                    subs = ["Axis0"]            # the copied centreline is the helper's only one
                elif AXIS in old.PropertiesList and old.getPropertyByName(AXIS):
                    subs = [old.getPropertyByName(AXIS)]
            setattr(pocket, prop, (new, subs))
        except Exception as _fw_err:
            _fw_log("flipside.py:328", _fw_err)


class _Observer:
    """The person's sketch changed: its helpers follow."""

    def slotRecomputedObject(self, obj):
        """The part has grown past the square (one made up to 0.5.4 is only 10 mm larger than the part was), or a line of
        the profile came to lie on the axis (up to 0.5.4 such a Cut-Revolve took the whole part away)."""
        try:
            if obj.TypeId not in ("PartDesign::Pocket", "PartDesign::Groove") or obj.Document.Restoring or \
                    not is_flipped(obj) or (_covers(obj) and not _stale(obj)):
                return
        except Exception as err:
            _fw_log("flipside.py:covers", err)
            return
        state = "%s %s" % (obj.BaseFeature.Shape.BoundBox if obj.BaseFeature is not None else "", _wanted(obj))
        key = ("size", obj.Document.Name, obj.Name)
        if key in _pending or _grown.get(key) == state:         # once for each size
            return
        _grown[key] = state
        _pending.add(key)
        from PySide import QtCore
        QtCore.QTimer.singleShot(0, lambda: _resync_size(key))

    def slotChangedObject(self, obj, prop):
        if prop == "ReferenceAxis":
            self._axis_moved(obj)
            return
        try:
            if prop not in ("Geometry", "AttachmentSupport", "AttachmentOffset", "MapMode", "Placement") or \
                    obj.TypeId != "Sketcher::SketchObject" or PROP in obj.PropertiesList:
                return
            if obj.Document.Restoring:
                return
        except Exception:
            return
        helpers = [o for o in obj.InList if PROP in o.PropertiesList and o.getPropertyByName(PROP) is obj]
        if not helpers:
            return
        key = (obj.Document.Name, obj.Name)
        if key in _pending:
            return
        _pending.add(key)
        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda: _resync(key))
        except Exception:
            _pending.discard(key)

    def slotDeletedDocument(self, doc):
        for key in [k for k in _grown if k[1] == doc.Name]:
            del _grown[key]         # the same part opened again: its square is looked at again

    def _axis_moved(self, obj):
        """A flipped Cut-Revolve got another axis: its outside rectangle follows."""
        try:
            if obj.TypeId != "PartDesign::Groove" or obj.Document.Restoring:
                return
            if helper_of(obj) is None and not (_contours(obj) is not None and is_flipped(obj)):
                return
        except Exception:
            return
        key = ("axis", obj.Document.Name, obj.Name)
        if key in _pending:
            return
        _pending.add(key)
        try:
            from PySide import QtCore
            QtCore.QTimer.singleShot(0, lambda: _resync_axis(key))
        except Exception:
            _pending.discard(key)


_grown = {}


def _covers(pocket):
    """The outside square of a flipped cut still goes past the part."""
    base = pocket.BaseFeature
    if base is None or base.Shape.isNull():
        return True
    profile = pocket.Profile[0]
    part, square = base.Shape.BoundBox, profile.Shape.BoundBox
    if pocket.TypeId == "PartDesign::Groove":       # (a rectangle from the axis, twice as long as wide)
        return square.DiagonalLength > 1.5 * part.DiagonalLength
    inv = profile.Placement.inverse().toMatrix()    # both shapes are in the body's coordinates
    part, square = part.transformed(inv), square.transformed(inv)
    return square.XMin < part.XMin and square.XMax > part.XMax and square.YMin < part.YMin and \
        square.YMax > part.YMax


def _wanted(pocket):
    """The person's edges the helper of a flipped cut should have now."""
    h = helper_of(pocket)
    return _profile_edges(h, h.getPropertyByName(PROP), pocket)[0] if h is not None else []


def _stale(pocket):
    """The helper has other edges than it should: a line of the profile came to lie on the axis, or left it, or lines were
    deleted and others drawn. FreeCAD keeps a deleted line in the helper as it was and drops only its name, so the same
    number of lines says nothing."""
    h = helper_of(pocket)
    return h is not None and sorted(_taken(h)) != sorted(_wanted(pocket))


def _resync_size(key):
    _pending.discard(key)
    try:
        pocket = App.getDocument(key[1]).getObject(key[2])
        h = helper_of(pocket)
        if h is not None:
            sync(h, pocket)
        else:
            _contours(pocket).touch()
        pocket.Document.recompute()
    except Exception as err:
        _fw_log("flipside.py:size", err)


def _resync_axis(key):
    _pending.discard(key)
    try:
        groove = App.getDocument(key[1]).getObject(key[2])
        h = helper_of(groove)
        if h is None and is_flipped(groove):        # a Selected Contours object: its shape stops at the axis
            _contours(groove).touch()
            groove.Document.recompute()
            return
    except Exception:
        return
    if h is None:
        return
    try:
        ref = groove.ReferenceAxis
        src = h.getPropertyByName(PROP)
        if ref and ref[0] is src and (ref[1] or [""])[0].startswith("Axis"):
            setattr(h, AXIS, ref[1][0])         # a centreline of the person's sketch: copy that one
            sync(h, groove)
            groove.ReferenceAxis = (h, ["Axis0"])
        else:
            if ref and ref[0] is not h:
                setattr(h, AXIS, "")
            sync(h, groove)
        groove.Document.recompute()
    except Exception as error:
        App.Console.PrintLog("FreeCAD: Flip side to cut axis: %s\n" % error)


def _resync(key):
    _pending.discard(key)
    try:
        doc = App.getDocument(key[0])
        src = doc.getObject(key[1])
    except Exception as _fw_err:
        _fw_log("flipside.py:410", _fw_err)
        return
    if src is None:
        return
    changed = False
    for h in [o for o in src.InList if PROP in o.PropertiesList and o.getPropertyByName(PROP) is src]:
        pocket = next((o for o in h.InList if getattr(o, "Profile", None) and o.Profile[0] is h), None)
        wanted = _profile_edges(h, src, pocket)[0]
        if len(wanted) != len(h.ExternalGeo) - 2 or sorted(wanted) != sorted(_taken(h)) or \
                not h.Placement.isSame(src.Placement, 1e-7):
            sync(h, pocket)
            changed = True
    if changed:
        doc.recompute()


def install():
    global _observer
    if _observer is None and App.GuiUp:       # without a window nothing runs its timers, and one left at the end crashes FreeCAD
        _observer = _Observer()
        App.addDocumentObserver(_observer)
