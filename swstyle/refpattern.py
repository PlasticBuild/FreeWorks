# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: reference geometry (planes, axes, points) in Linear Pattern, Circular Pattern and
Mirror.

FreeCAD's PartDesign patterns copy solid features only. Planes, axes and points picked in Features
to Pattern are kept on the pattern (FwRefSeeds), and one datum per instance is made in the body
(FwRefCopies), unattached, placed by the instance's move. The moves are worked out here from the
pattern's own settings (direction, spacing, count, angle, axis, the instances skipped, the mirror
plane) for FreeCAD's LinearPattern / PolarPattern / Mirrored and FreeWorks' own Linear, Circular
and Mirror. When the pattern or a seed changes, the copies follow (a document observer); when the
pattern is deleted they go with it. Sketches can sit on the patterned planes as on any datum.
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

SEEDS = "FwRefSeeds"
COPIES = "FwRefCopies"
KEY = "FwRefCopyOf"         # on a copy: its seed and instance, "Plane001|2,1"
DATUMS = ("PartDesign::Plane", "PartDesign::Line", "PartDesign::Point")
V = App.Vector


def is_datum(obj):
    return obj is not None and obj.TypeId in DATUMS


def pattern_of(obj):
    """The pattern or mirror that made obj, one of its patterned planes, axes and points; None for anything else."""
    if not is_datum(obj) or KEY not in obj.PropertiesList:
        return None
    # (FreeCAD leaves the pattern out of obj.InList: its link is a hidden one)
    return next((p for p in obj.Document.Objects if COPIES in p.PropertiesList and obj in (getattr(p, COPIES) or [])), None)


def gone(obj):
    """obj is a patterned plane, axis or point that its pattern does not make any more (one instance less, one skipped).
    It is kept out of sight, where it was, while something is built on it."""
    if not is_datum(obj) or KEY not in obj.PropertiesList or getattr(obj.ViewObject, "ShowInTree", True):
        return False
    p = pattern_of(obj)
    return p is not None and not getattr(p, "Suppressed", False)


def _skips(obj):
    try:
        from . import patterns
        return patterns.parse_skip(getattr(obj, "Skip", "") or "")
    except Exception:
        return set()


def _pick(link):
    """(object, element, the way of its axis in a sketch or None) of a direction, axis or plane. FreeCAD takes a
    sketch's own axes too (H_Axis, V_Axis, N_Axis; no element is its normal), which are no part of its shape."""
    o, subs = link[0] if isinstance(link, list) else link
    sub = subs[0] if subs else ""
    way = {"H_Axis": V(1, 0, 0), "V_Axis": V(0, 1, 0), "N_Axis": V(0, 0, 1), "": V(0, 0, 1)}.get(sub)
    return o, sub, o.Placement.Rotation.multVec(way) if way and o.isDerivedFrom("Sketcher::SketchObject") else None


def _stock_way(obj, sub):
    """The way FreeCAD's own patterns go along a straight edge or a flat face: its line's or plane's own way, also
    where the edge or face is turned round in the part. None for any other pick (AxisN: a sketch's construction line)."""
    shape = obj.Shape.getElement(sub) if sub and not sub.startswith("Axis") else None
    if shape is None or type(getattr(shape, "Surface", None) or shape.Curve).__name__ not in ("Plane", "Line"):
        return None
    return V(shape.Surface.Axis if shape.ShapeType == "Face" else shape.Curve.Direction).normalize()


def _dir(link):
    from . import patterns
    o, sub, way = _pick(link)
    return way or _stock_way(o, sub) or patterns.direction_of(o, sub)


def _axis(link):
    from . import patterns
    o, sub, way = _pick(link)
    if way:
        return V(o.Placement.Base), way
    point, axis = patterns.axis_of(o, sub)
    return point, _stock_way(o, sub) or axis


def native_skips(p):
    """{(i, j)}: the copies suppressed in FreeCAD's own pattern, as moves() names them ("i,j")."""
    if p.TypeId not in ("PartDesign::LinearPattern", "PartDesign::PolarPattern"):
        return set()
    from . import patternpm
    return patternpm.read_native_skip(p, p.TypeId == "PartDesign::PolarPattern")


def _reach(p, n, second, step):
    """[how far each instance is from the seed], the seed first: step apart, or by the spacings FreeCAD has for each gap (-1:
    none of its own) and by its list of spacings, which starts again at its end. It uses both by spacing only."""
    tail = "2" if second else ""
    own, turn = [], []
    if getattr(p, "Mode" + tail, "Extent") == "Spacing":
        own = [float(x) for x in getattr(p, "Spacings" + tail, None) or []]
        turn = [float(x) for x in getattr(p, "SpacingPattern" + tail, None) or []]
    out = [0.0]
    for gap in range(n - 1):
        if gap < len(own) and own[gap] != -1.0:
            out.append(out[-1] + own[gap])
        elif len(turn) > 1:
            out.append(out[-1] + turn[gap % len(turn)])
        else:
            out.append(out[-1] + step)
    return out


def _native_linear(p):
    out = []
    skips = _skips(p)

    def steps(k):
        link = getattr(p, "Direction" if k == 1 else "Direction2", None)
        n = int(getattr(p, "Occurrences" if k == 1 else "Occurrences2", 1) or 1)
        if n < 2:
            return None, [0.0], 1
        if not link:
            if k == 2:
                return None, [0.0], 1
            raise RuntimeError("no direction")
        d = _dir(link)
        if getattr(p, "Reversed" if k == 1 else "Reversed2", False):
            d = d * -1
        mode = getattr(p, "Mode" if k == 1 else "Mode2", "Extent")
        if mode == "Spacing":
            s = float(getattr(p, "Offset" if k == 1 else "Offset2").Value)
        else:
            s = float(getattr(p, "Length" if k == 1 else "Length2").Value) / (n - 1)
        return d, _reach(p, n, k == 2, s), n
    d1, s1, n1 = steps(1)
    d2, s2, n2 = steps(2)
    if d1 is None:
        return []
    for i in range(n1):
        for j in range(n2):
            if (i == 0 and j == 0) or (i + 1, j + 1) in skips:
                continue
            move = d1 * s1[i] + (d2 * s2[j] if d2 is not None else V())
            out.append(("%d,%d" % (i + 1, j + 1), App.Placement(move, App.Rotation())))
    return out


def _native_polar(p):
    if not getattr(p, "Axis", None):
        raise RuntimeError("no axis")
    point, axis = _axis(p.Axis)
    if p.Reversed:
        axis = axis * -1
    n = int(p.Occurrences)
    if n < 2:
        return []
    if getattr(p, "Mode", "Extent") == "Spacing":
        step = float(p.Offset.Value)
    else:
        total = float(p.Angle.Value)
        step = total / n if abs(total - 360.0) < 1e-6 else total / (n - 1)
    skips = {i for i, _j in _skips(p)}
    turns = _reach(p, n, False, step)
    return [("%d,1" % (k + 1), App.Placement(V(), App.Rotation(axis, turns[k]), point)) for k in range(1, n)
            if (k + 1) not in skips]


def _plane_of(link, body):
    """(point, normal) in the body's coordinates, where the seeds and the copies are."""
    from . import patterns
    o, sub, way = _pick(link)
    if way:         # the plane through a sketch's axis stands on the sketch
        across = {"H_Axis": V(0, 1, 0), "V_Axis": V(1, 0, 0)}.get(sub)
        return V(o.Placement.Base), o.Placement.Rotation.multVec(across) if across else way
    return patterns.mirror_plane(o, sub, body)


def _reflection(point, n):
    n = V(n).normalize()
    m = App.Matrix(1 - 2 * n.x * n.x, -2 * n.x * n.y, -2 * n.x * n.z, 0,
                   -2 * n.x * n.y, 1 - 2 * n.y * n.y, -2 * n.y * n.z, 0,
                   -2 * n.x * n.z, -2 * n.y * n.z, 1 - 2 * n.z * n.z, 0)
    d = point - m.multVec(point)
    m.A14, m.A24, m.A34 = d.x, d.y, d.z
    return m


def _mirror_matrices(p):
    """The mirror as [(instance, matrix)], one per copy: about the plane, then about the secondary plane the seed and, unless
    Mirror seed only is on, its first copy (the order the mirror makes them in)."""
    link = getattr(p, "MirrorPlane", None) or getattr(p, "Plane", None)
    if not link:
        raise RuntimeError("no mirror plane")
    first = _reflection(*_plane_of(link, _body(p)))
    out = [("1", first)]
    if getattr(p, "Plane2", None):
        second = _reflection(*_plane_of(p.Plane2, _body(p)))
        out.append(("2", second))
        if not getattr(p, "SeedOnly", False):
            out.append(("3", second.multiply(first)))
    return out


def moves(p):
    """('place', [(instance, Placement)]) or ('mirror', [(instance, Matrix)]) for every instance but the seed."""
    t = p.TypeId
    kind = getattr(p, "SWStyleKind", "")
    from . import patterns
    if t == "PartDesign::LinearPattern":
        return "place", _native_linear(p)
    if t == "PartDesign::PolarPattern":
        return "place", _native_polar(p)
    if t == "PartDesign::Mirrored":
        return "mirror", _mirror_matrices(p)
    if kind == patterns.LINEAR.internal:
        return "place", [("%d,%d" % (i + 1, j + 1), pl) for i, j, pl in patterns._linear_grid(p)]
    if kind == patterns.CIRCULAR.internal:
        return "place", [("%d,1" % (k + 1 if k > 0 else k), pl) for k, pl in patterns._circular_ring(p)]
    if kind == patterns.MIRROR.internal:
        return "mirror", _mirror_matrices(p)
    return "place", []


def plain_moves(p):
    """('place', [Placement]) or ('mirror', [(point, normal)]) of the copies FreeCAD's own linear, polar or mirror feature
    has, or None when its settings are not ones moves() knows."""
    if p.TypeId not in ("PartDesign::LinearPattern", "PartDesign::PolarPattern", "PartDesign::Mirrored"):
        return None
    try:
        if p.TypeId == "PartDesign::Mirrored":
            return "mirror", [_plane_of(p.MirrorPlane, _body(p))]
        off = {"%d,%d" % skip for skip in native_skips(p)}
        return "place", [place for key, place in moves(p)[1] if key not in off]
    except Exception as error:
        _fw_log("refpattern.py:plain moves", error)
        return None


def _mirrored(m, place):
    """A datum's placement reflected: its origin reflected and its frame kept right-handed
    (the reflected Z, which is what a plane's normal and an axis' direction mean)."""
    base = m.multVec(place.Base)
    r = place.Rotation
    lin = App.Matrix(m)
    lin.A14 = lin.A24 = lin.A34 = 0
    z = lin.multVec(r.multVec(V(0, 0, 1)))
    x = lin.multVec(r.multVec(V(1, 0, 0)))
    y = z.cross(x)
    rot = App.Rotation(x, y, z, "ZXY")
    return App.Placement(base, rot)


def wanted(p):
    """[(seed, instance, placement)] of every copy the pattern should have, in order; None while its direction, axis or
    plane is missing: the copies then stay as they are, with what is built on them."""
    seeds = [s for s in (getattr(p, SEEDS, None) or []) if is_datum(s)]
    if not seeds:
        return []
    try:
        kind, ms = moves(p)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: patterned reference geometry: %s\n" % error)
        return None
    off = {"%d,%d" % skip for skip in native_skips(p)}
    ms = [(key, m) for key, m in ms if key not in off]
    out = []
    for s in seeds:
        for key, m in ms:
            out.append((s, key, _mirrored(m, s.Placement) if kind == "mirror" else m.multiply(s.Placement)))
    return out


def _add(p):
    if SEEDS not in p.PropertiesList:
        p.addProperty("App::PropertyLinkListHidden", SEEDS, "FreeCAD", "Reference geometry patterned")
        p.addProperty("App::PropertyLinkListHidden", COPIES, "FreeCAD", "The patterned reference geometry")


def hand_over(old, new):
    """A pattern swapped for one of another type (Edit) keeps its copies, with what is built on them."""
    if SEEDS in old.PropertiesList:
        _add(new)
        setattr(new, SEEDS, list(getattr(old, SEEDS) or []))
        setattr(new, COPIES, list(getattr(old, COPIES) or []))
        setattr(old, COPIES, [])


def set_seeds(p, seeds):
    _add(p)
    if list(getattr(p, SEEDS)) != list(seeds):
        setattr(p, SEEDS, list(seeds))


def _body(p):
    try:
        return p.getParentGeoFeatureGroup()
    except Exception:
        return None


_older = {}     # (document, copy): its seed and instance, for the copies of older files, taken as the file opens


def _copy_of(p, c):
    """The seed and instance c is the copy of, or None: an older file's copy, or one in a copied body, which still names
    the seed it had there."""
    key = getattr(c, KEY, "") or _older.get((c.Document.Name, c.Name), "")
    seed = c.Document.getObject(key.split("|")[0]) if key else None
    return key if seed is not None and _body(seed) == _body(p) else None


def _known(p, have, want):
    """{seed and instance: copy}. A copy is always the one of its own instance: with one instance less or one skipped,
    what is built on another copy stays there. Copies that do not say (_copy_of) are in the order of want."""
    out = {_copy_of(p, c): c for c in have}
    out.pop(None, None)
    rest = [c for c in have if _copy_of(p, c) is None]
    if rest:
        seeds = len({s.Name for s, _k, _p in want})
        first = [w for w in want if w[1] == "1"]        # before the secondary plane had copies
        order = first if len(rest) == len(first) == seeds else want
        if len(rest) != len(order):
            order = [next((w for w in want if c.Placement.isSame(w[2], 1e-6) and c.TypeId == w[0].TypeId), None)
                     for c in rest]
        for c, w in zip(rest, order):
            if w is not None and c.TypeId == w[0].TypeId:
                out.setdefault("%s|%s" % (w[0].Name, w[1]), c)
    return out


def _aside(c, off, seed=None):
    """Takes a copy out of the view and the tree, or shows it again as its seed is shown."""
    vo = c.ViewObject
    if vo is not None and vo.ShowInTree == bool(off):
        vo.ShowInTree = not off
        vo.Visibility = not off and seed.ViewObject.Visibility


def _follow(doc):
    """After Undo and Redo, which bring no rebuild: the copies are out of sight while their pattern is suppressed."""
    for p in [o for o in doc.Objects if SEEDS in o.PropertiesList]:
        off = bool(getattr(p, "Suppressed", False))
        copies = [c for c in (getattr(p, COPIES) or []) if c is not None and c.ViewObject is not None]
        late = [c for c in copies if c.ViewObject.ShowInTree == off]
        if off:
            for c in late:
                _aside(c, True)
        elif late:
            want = wanted(p) or []
            known = _known(p, copies, want)
            for seed, instance, _place in want:
                c = known.get("%s|%s" % (seed.Name, instance))
                if c is not None:
                    _aside(c, False, seed)


def sync(p):
    """Makes, moves or removes the copies so they match the pattern. Returns the copies."""
    if SEEDS not in p.PropertiesList:
        return []
    want = wanted(p)
    have = [c for c in (getattr(p, COPIES) or []) if c is not None]
    if want is None:
        return have
    body = _body(p)
    doc = p.Document
    out = []
    known = _known(p, have, want)
    off = getattr(p, "Suppressed", False)
    for seed, instance, place in want:
        key = "%s|%s" % (seed.Name, instance)
        c = known.get(key)
        if c is None:
            if body is None:
                break
            c = body.newObject(seed.TypeId, seed.Name + "_Pattern")
            c.MapMode = "Deactivated"
            c.Label = "%s (%s)" % (seed.Label, p.Label)
            for prop in ("ResizeMode", "Length", "Width"):
                try:
                    setattr(c, prop, getattr(seed, prop))
                except Exception as _fw_err:
                    _fw_log("refpattern.py:221", _fw_err)
            try:
                c.ViewObject.Visibility = seed.ViewObject.Visibility
            except Exception as _fw_err:
                _fw_log("refpattern.py:225", _fw_err)
        _aside(c, off, seed)        # one put aside is wanted again, or the pattern is suppressed
        if KEY not in c.PropertiesList:
            c.addProperty("App::PropertyString", KEY, "FreeCAD", "The seed and the instance this is the copy of", 0, False,
                          True)
        if getattr(c, KEY) != key:
            setattr(c, KEY, key)
        if not c.Placement.isSame(place, 1e-9):
            c.Placement = place
        out.append(c)
    between = App.GuiUp and doc.UndoCount and not doc.HasPendingTransaction
    for c in have:
        if c not in out:
            try:
                # Kept while something is built on it, which has the error mark then (lostpicks). Outside a step FreeCAD
                # would make one of its own, which Undo never gets past: it goes at the next step
                if between or any(o is not body for o in c.InList):
                    _aside(c, True)
                    out.append(c)
                    continue
                doc.removeObject(c.Name)
            except Exception as _fw_err:
                _fw_log("refpattern.py:234", _fw_err)
    if list(getattr(p, COPIES)) != out:
        setattr(p, COPIES, out)
    return out


def _opened(doc):
    """An older file, before anything in it is changed: its copies are in the order of its instances."""
    for p in [o for o in doc.Objects if SEEDS in o.PropertiesList]:
        have = [c for c in (getattr(p, COPIES) or []) if c is not None]
        if any(KEY not in c.PropertiesList for c in have):
            for key, c in _known(p, have, wanted(p) or []).items():
                _older[(doc.Name, c.Name)] = key


def remove_copies(p):
    for c in list(getattr(p, COPIES, []) or []):
        try:
            p.Document.removeObject(c.Name)
        except Exception as _fw_err:
            _fw_log("refpattern.py:245", _fw_err)


class _Watch:
    """After each recompute of a document its patterns' copies follow (made, moved, removed);
    a deleted pattern's copies go. Done after the recompute, not inside it (objects are made)."""

    def __init__(self):
        self.busy = False
        self.orphans = []       # (document name, copy names) of deleted patterns

    def slotBeforeCloseTransaction(self, abort):
        """The copies of a deleted pattern go in the same Undo step: taken out after it, FreeCAD crashes when the pattern
        comes back with links to them."""
        if self.busy or abort or not self.orphans:
            return
        self.busy = True
        try:
            for name in {o[0] for o in self.orphans}:
                doc = App.listDocuments().get(name)
                if doc is not None and doc.HasPendingTransaction:
                    self._drop(doc)
        except Exception as _fw_err:
            _fw_log("refpattern.py:orphans", _fw_err)
        finally:
            self.busy = False

    def _drop(self, doc):
        """Takes out the copies of the patterns deleted from doc. (Undo of an edit that swapped the pattern for another
        type deletes that one, but its copies are the old one's again.)"""
        used = {c.Name for p in doc.Objects if self.orphans and SEEDS in p.PropertiesList
                for c in (getattr(p, COPIES) or []) if c is not None}
        for doc_name, names in self.orphans:
            if doc_name == doc.Name:
                for n in names:
                    if n not in used and doc.getObject(n) is not None:
                        doc.removeObject(n)
        self.orphans = [o for o in self.orphans if o[0] != doc.Name]

    def slotRecomputedDocument(self, doc):
        if self.busy:
            return
        self.busy = True
        moved = False
        try:
            self._drop(doc)
            for p in [o for o in doc.Objects if SEEDS in o.PropertiesList]:
                before = [(c.Name, App.Placement(c.Placement)) for c in (getattr(p, COPIES) or []) if c is not None]
                after = [(c.Name, c.Placement) for c in sync(p)]
                if len(before) != len(after) or any(a[0] != b[0] or not a[1].isSame(b[1], 1e-9) for a, b in zip(before, after)):
                    moved = True
        except Exception as error:
            App.Console.PrintLog("FreeCAD: patterned reference geometry: %s\n" % error)
        finally:
            self.busy = False
        if moved and App.GuiUp:
            try:
                from PySide import QtCore      # what sits on the copies follows them
                QtCore.QTimer.singleShot(0, lambda d=doc: d.recompute() if d.Name in App.listDocuments() else None)
            except Exception as _fw_err:
                _fw_log("refpattern.py:282", _fw_err)

    def slotUndoDocument(self, doc):
        try:
            _follow(doc)
        except Exception as _fw_err:
            _fw_log("refpattern.py:undo", _fw_err)

    slotRedoDocument = slotUndoDocument

    def slotDeletedDocument(self, doc):
        for key in [k for k in _older if k[0] == doc.Name]:
            del _older[key]

    def slotDeletedObject(self, obj):
        try:
            if SEEDS in obj.PropertiesList:
                names = [c.Name for c in (getattr(obj, COPIES) or []) if c is not None]
                if names:
                    self.orphans.append((obj.Document.Name, names))
                    if App.GuiUp:
                        from PySide import QtCore
                        doc = obj.Document
                        QtCore.QTimer.singleShot(0, lambda d=doc: self.slotRecomputedDocument(d)
                                                 if d.Name in App.listDocuments() else None)
        except Exception as _fw_err:
            _fw_log("refpattern.py:296", _fw_err)


_watch = []


def install():
    if not _watch:
        _watch.append(_Watch())
        App.addDocumentObserver(_watch[0])
        if App.GuiUp:
            from . import restorehook
            restorehook.on_restored(_opened)
