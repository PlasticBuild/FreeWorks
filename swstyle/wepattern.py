# SPDX-License-Identifier: LGPL-2.1-or-later
"""Linear and Circular Pattern of bodies in a part without a Part Design body (a weldment's structure
members, a multibody part), as SolidWorks 2025 patterns structure systems: Direction 1 and 2 (an edge, an axis, a plane
or a flat face) with Spacing and Instances, or the Axis (a straight or round edge, an axis, a round face) with the Angle,
Instances and Equal spacing, the other way round too; Bodies to Pattern; Instances to Skip. OK makes one copy per
instance and body (a parametric copy that follows its source); a structure member's copies count in the cut list with it.

Every copy knows the whole pattern (BodyPattern, JSON) and its own place in it ("at"): Edit Feature on any of them opens
the page again. The direction is a link to what was picked, or, on a structural member, the place of the pick on it
(wepick), because a weldment makes its members' shapes again; the copies go along when it changes."""

_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return

import json
import uuid

import FreeCAD as App
import Part

from . import weplace
from .wecopies import PATTERN

try:
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
    _Object = QtCore.QObject
except ImportError:
    Gui, _Object = None, object         # a file with copies opens without a window too

GROUP = "FreeCAD"
DATA, LINKS = "BodyPattern", ("PatternDirection1", "PatternDirection2")
PLANES = ("App::Plane", "PartDesign::Plane", "Part::DatumPlane")


def direction_of(obj, sub, flat=False):
    """(point, unit direction) of a straight edge, an axis, or a round edge / face (its centre and axis). flat: also of a
    plane or a flat face (its normal)."""
    if flat and not sub and obj.TypeId in PLANES:
        pl = obj.getGlobalPlacement()
        return pl.Base, pl.Rotation.multVec(App.Vector(0, 0, 1))
    try:
        s = weplace.placed(obj.getSubObject(sub), weplace.source_place(obj)) if sub else None
    except Exception:
        s = None
    if s is None or s.isNull():
        if obj.TypeId in ("App::Line", "PartDesign::Line", "Part::DatumLine"):
            pl = obj.getGlobalPlacement() if hasattr(obj, "getGlobalPlacement") else obj.Placement
            # an origin axis (App::Line) runs along its local X, a datum axis along its local Z
            local = App.Vector(1, 0, 0) if obj.TypeId == "App::Line" else App.Vector(0, 0, 1)
            return pl.Base, pl.Rotation.multVec(local).normalize()
        edges = getattr(getattr(obj, "Shape", None), "Edges", [])
        s = weplace.placed(edges[0], weplace.source_place(obj)) if len(edges) == 1 else None
    if s is None:
        return None
    if isinstance(s, Part.Edge):
        c = s.Curve
        if isinstance(c, (Part.Line, Part.LineSegment)):
            if len(s.Vertexes) < 2:             # an endless one
                return App.Vector(c.Location), App.Vector(c.Direction).normalize()
            a, b = s.Vertexes[0].Point, s.Vertexes[-1].Point
            return a, (b - a).normalize()
        if isinstance(c, (Part.Circle, Part.ArcOfCircle)) or hasattr(c, "Axis"):
            return c.Center, App.Vector(c.Axis).normalize()
    if isinstance(s, Part.Face) and s.Surface.TypeId in ("Part::GeomCylinder", "Part::GeomCone"):
        return s.Surface.Center, App.Vector(s.Surface.Axis).normalize()
    if flat and isinstance(s, Part.Face) and s.Surface.TypeId == "Part::GeomPlane":
        u0, u1, v0, v1 = s.ParameterRange
        u, v = (u0 + u1) / 2, (v0 + v1) / 2
        return s.valueAt(u, v), App.Vector(s.normalAt(u, v)).normalize()
    return None


# ---------------------------------------------------------------- the pattern: {"kind", "one", "two", "seed_only", "skip"}
def new_data(kind, count=1, value=10.0, equal=False, reverse=False):
    def way(n, v):
        return {"on": False, "count": int(n), "value": float(v), "equal": bool(equal), "reverse": bool(reverse),
                "symmetric": False}
    return {"id": uuid.uuid4().hex, "kind": kind, "one": dict(way(count, value), on=True),
            "two": dict(way(1 if kind == "linear" else 2, value), reverse=False), "seed_only": False, "skip": []}


def _ways(data):
    """Direction 1 and 2 as they count: a symmetric one repeats the first the other way, None is not used."""
    one, two = data["one"], data["two"]
    if data["kind"] == "linear":
        return one, dict(one, reverse=not one["reverse"]) if two["symmetric"] else two if two["count"] > 1 else None
    return one, None if not two["on"] else dict(one if two["symmetric"] else two, reverse=not one["reverse"])


def places(data):
    """Every instance but the seed, [i, j]: i steps along Direction 1 and j along Direction 2."""
    one, two = _ways(data)
    out = [[i, 0] for i in range(1, one["count"])]
    if two is not None:
        alone = data["kind"] == "circular" or data["two"]["symmetric"] or data["seed_only"]
        out += [[i, j] for j in range(1, two["count"]) for i in range(1 if alone else one["count"])]
    return out


def _angle(way):
    """The angle between two instances."""
    count, value = way["count"], way["value"]
    if not way["equal"]:
        return value
    return value / count if abs(value - 360.0) < 1e-9 else value / max(1, count - 1)


def move_at(data, at, ref1, ref2=None):
    """The placement of the instance at [i, j]. ref: (point, direction)."""
    one, two = _ways(data)
    p, d = ref1
    if data["kind"] == "linear":
        go = d * (one["value"] * at[0] * (-1 if one["reverse"] else 1))
        if at[1] and two is not None:
            go += (d if data["two"]["symmetric"] else ref2[1]) * (two["value"] * at[1] * (-1 if two["reverse"] else 1))
        return App.Placement(go, App.Rotation())
    way = two if at[1] else one
    rot = App.Rotation(-d if way["reverse"] else d, _angle(way) * (at[1] or at[0]))
    return App.Placement(p - rot.multVec(p), rot)


def needs_second(data):
    return data["kind"] == "linear" and not data["two"]["symmetric"] and data["two"]["count"] > 1


def _pick(obj, sub, ref):
    """What is kept of a picked direction beside the link: where it is, and for a member the place on it."""
    p, d = ref
    item = {"point": list(p), "dir": list(d), "label": "%s%s" % (obj.Label, ("@" + sub) if sub else "")}
    from . import weplates, wepick
    try:
        member = weplates.ref_of(obj, sub)
    except Exception as _fw_err:
        _fw_log("wepattern.py:pick", _fw_err)
        member = None
    if member is None or not sub:
        return item, None
    e = obj.Shape.getElement(sub)
    if e.ShapeType == "Edge" and e.Curve.TypeId == "Part::GeomLine":
        item["edge"] = True
        item["point"] = list(e.valueAt((e.FirstParameter + e.LastParameter) / 2))
        item["dir"] = list(App.Vector(e.tangentAt(e.FirstParameter)))
    elif e.ShapeType == "Face" and e.Surface.TypeId == "Part::GeomPlane":
        item["normal"] = item["dir"]
    return wepick.keep(dict(item, ref=member), obj), member


def _ref_of(item, link, doc, flat):
    """(point, direction) of a picked direction as it is now. RuntimeError when what was picked is gone from its part."""
    if link is not None:
        obj, subs = link
        found = direction_of(obj, subs[0] if subs else "", flat)
        if found is None:
            raise RuntimeError("The direction of this pattern is gone. Edit the pattern and select it again.")
        return found
    if item.get("ref"):
        from . import weplates, wepick
        body = weplates.tip(doc, item["ref"])
        if body is not None:
            item = wepick.now(item, body)
    return App.Vector(*item["point"]), App.Vector(*(item.get("normal") or item["dir"])).normalize()


def data_of(copy):
    try:
        return json.loads(getattr(copy, DATA, "") or "null")
    except ValueError as _fw_err:
        _fw_log("wepattern.py:data", _fw_err)
        return None


def group_of(copy):
    """All the copies of the pattern that copy belongs to, in the order they were made."""
    data = data_of(copy)
    if data is None:
        return []
    return [o for o in sorted(copy.Document.Objects, key=lambda o: o.ID)
            if DATA in o.PropertiesList and (data_of(o) or {}).get("id") == data["id"]]


def refs_now(copy, data=None):
    """[(point, direction) or None, the same of Direction 2] of the pattern of this copy."""
    data = data or data_of(copy)
    out = []
    for key, prop in zip(("dir1", "dir2"), LINKS):
        item = data.get(key)
        out.append(None if not item else _ref_of(item, getattr(copy, prop, None), copy.Document, data["kind"] == "linear"))
    return out


class PatternCopy:
    """One instance of a patterned body: its source's shape moved by Move."""

    def __init__(self, obj):
        obj.addProperty("App::PropertyLink", "WeldPatternSource", GROUP, "The body this repeats")
        obj.addProperty("App::PropertyPlacement", "Move", GROUP, "Where this instance goes")
        obj.Proxy = self

    def _go(self, obj):
        """The copy goes along with the direction of its pattern."""
        data = data_of(obj) if DATA in obj.PropertiesList else None
        if data is None:
            return              # made by a script, or before the pattern could be edited
        refs = refs_now(obj, data)
        move = move_at(data, data["at"], *refs)
        if not move.isSame(obj.Move, 1e-9):
            obj.Move = move
            # what was picked can be deleted: the copy stays where it is then
            for key, prop, ref in zip(("dir1", "dir2"), LINKS, refs):
                if ref is not None and getattr(obj, prop, None) is not None:
                    data[key].update(point=list(ref[0]), dir=list(ref[1]))
            setattr(obj, DATA, json.dumps(data))

    def execute(self, obj):
        from . import wesuppress
        if wesuppress.without(obj):
            return
        src = obj.WeldPatternSource
        from . import wemember
        if src is None and not wemember.refreshing():       # it vanished without a message
            raise RuntimeError("The body this copy repeats is gone. Undo the change, or delete the copy.")
        if src is None or src.Shape.isNull():
            obj.Shape = Part.Shape()
            return
        self._go(obj)
        # a body in a part that was moved is copied from where it stands. (Copies without data stay as they were made.)
        s = weplace.solid_of(src).copy() if getattr(obj, DATA, "") else src.Shape.copy()
        s.Placement = obj.Move.multiply(s.Placement)
        obj.Shape = Part.makeCompound([s])        # (a feature puts its own Placement on a shape it is given)

    def onDocumentRestored(self, obj):
        if getattr(obj, DATA, ""):
            watch()

    def dumps(self):
        return None

    def loads(self, state):
        return None


class _Watch:
    """The copies stand beside the part (a group) that holds their source: when that is moved they go along."""

    def slotChangedObject(self, obj, prop):
        if prop not in ("Placement", "Group") or not hasattr(obj, "Group") or obj.TypeId == "PartDesign::Body":
            return
        doc = obj.Document
        if doc is not None and not doc.Restoring and self._touch(doc) and doc.Transacting:
            QtCore.QTimer.singleShot(0, lambda name=doc.Name: self._again(name))

    @staticmethod
    def _touch(doc):
        found = [o for o in doc.Objects if o.isDerivedFrom("Part::FeaturePython") and getattr(o, DATA, "")]
        for o in found:
            o.touch()
        return bool(found) and App.GuiUp

    @staticmethod
    def _again(name):
        """After Undo and Redo of such a move."""
        doc = App.listDocuments().get(name)
        if doc is not None and not doc.HasPendingTransaction and doc.isTouched():
            doc.recompute()


_WATCH = []


def watch():
    if not _WATCH:
        _WATCH.append(_Watch())
        App.addDocumentObserver(_WATCH[0])


class ViewProviderCopy:
    """Edit Feature and a double click open the page of the whole pattern."""

    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def setEdit(self, vobj, mode=0):
        if mode != 0 or data_of(vobj.Object) is None:
            return None
        return edit(vobj.Object)

    def unsetEdit(self, vobj, mode=0):
        return False

    def doubleClicked(self, vobj):
        Gui.ActiveDocument.setEdit(vobj.Object.Name, 0)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def moves(kind, ref, count, value, equal=False, reverse=False):
    """The placements of instances 2..count. Linear: value = spacing; circular: value = angle (total when
    equal spacing, else between instances)."""
    data = new_data(kind, max(1, int(count)), value, equal, reverse)
    return [move_at(data, at, ref) for at in places(data)]


def _copy(doc, kind, source, move):
    o = doc.addObject("Part::FeaturePython", "BodyPattern")
    PatternCopy(o)
    o.WeldPatternSource = source
    o.Move = move
    o.Label = "%s-%s" % ("LPattern" if kind == "linear" else "CirPattern", source.Label)
    if App.GuiUp:
        try:
            ViewProviderCopy(o.ViewObject)
            o.ViewObject.ShapeColor = source.ViewObject.ShapeColor
        except Exception as _fw_err:
            _fw_log("wepattern.py:116", _fw_err)
    return o


def _write(copy, data, at, links):
    """The pattern on one of its copies."""
    if DATA not in copy.PropertiesList:
        copy.addProperty("App::PropertyString", DATA, GROUP, "The pattern this copy belongs to")
        watch()
        copy.setEditorMode(DATA, 2)
        for prop in LINKS:
            copy.addProperty("App::PropertyLinkSub", prop, GROUP, "What gives the pattern its direction")
            copy.setEditorMode(prop, 2)
    text = json.dumps(dict(data, at=list(at)))
    if getattr(copy, DATA) != text:
        setattr(copy, DATA, text)
    for prop, link in zip(LINKS, links):
        now = getattr(copy, prop)
        if (None if now is None else (now[0], list(now[1]))) != (None if link is None else (link[0], list(link[1]))):
            setattr(copy, prop, link)


def _finish(doc):
    doc.recompute()
    try:
        from . import wecopies, wecutlist
        wecopies.remember(doc)
        wecutlist.update(doc)
    except Exception as _fw_err:
        _fw_log("wepattern.py:123", _fw_err)


def pattern_bodies(doc, kind, ref, bodies, count, value, equal=False, reverse=False):
    made = [_copy(doc, kind, b, m) for m in moves(kind, ref, count, value, equal, reverse) for b in bodies]
    _finish(doc)
    return made


class InUse(RuntimeError):
    pass


def apply(doc, data, picks, bodies, group=()):
    """Makes the pattern, or changes the copies of group into it: a copy that stays is the same object, with all that was
    made on it. picks: the two directions, (obj, sub), an item kept before, or None."""
    data, links = dict(data), []
    for key, pick in zip(("dir1", "dir2"), picks):
        link = None
        if pick is None:
            data.pop(key, None)
        elif isinstance(pick, dict):
            data[key] = pick
        else:
            ref = direction_of(*pick, data["kind"] == "linear")
            data[key], member = _pick(*pick, ref)
            link = None if member else (pick[0], [pick[1]])
        links.append(link)
    refs = [None if data.get(k) is None else _ref_of(data[k], l, doc, data["kind"] == "linear")
            for k, l in zip(("dir1", "dir2"), links)]
    skip = [list(at) for at in data["skip"]]
    all_places = places(data)
    data["skip"] = [at for at in skip if at in all_places]
    wanted = [at for at in all_places if at not in data["skip"]]
    old = {(tuple(data_of(o)["at"]), getattr(o, PATTERN).Name): o for o in group}
    keep = {(tuple(at), b): old.get((tuple(at), b.Name)) for at in wanted for b in bodies}
    gone = [o for o in group if o not in keep.values()]
    born = {}               # of each body's first copy here: all its copies are that old (wecopies.order), a body that an
    for o in group:         # edit adds is copied as it is then, with the trims it has
        name = getattr(o, PATTERN).Name
        born[name] = min(born.get(name, o.ID), (data_of(o) or {}).get("born") or o.ID)
    _take_away(doc, gone)
    out = []
    for (at, b), o in keep.items():
        move = move_at(data, at, *refs)
        if o is None:
            o = _copy(doc, data["kind"], b, move)
        _write(o, dict(data, born=born.setdefault(b.Name, o.ID)), at, links)
        if not o.Move.isSame(move, 1e-12):
            o.Move = move
        out.append(o)
    _finish(doc)
    return out


def _take_away(doc, gone):
    """Copies that the pattern no longer has. One that something else was made on stays, and OK says why."""
    from . import confirmdelete, wecopies, wecutlist, wemember
    if not gone:
        return
    names = {o.Name for o in gone}
    for o in gone:
        used = [u for u, _by in confirmdelete.children(o) if u.Name not in names]
        if used:
            raise InUse("%s is used by %s. Delete that first, or keep this instance." % (o.Label, used[0].Label))
    weld = bool(wemember.structural_members(doc))
    for name in names:
        doc.removeObject(name)
    if weld:
        wecopies.flag(doc)
        wecutlist.update(doc)


# ---------------------------------------------------------------- the page
MOST_SHOWN = 400        # more copies than this are shown by their dots only


class _Preview:
    """The copies as they will be, see-through, and nothing to click on."""

    def __init__(self, doc):
        self.doc, self.root, self.scene, self.bodies = doc, None, None, {}
        try:
            from pivy import coin
            self.scene = Gui.getDocument(doc.Name).ActiveView.getSceneGraph()
            self.root = coin.SoSeparator()
            style = coin.SoPickStyle()
            style.style = coin.SoPickStyle.UNPICKABLE
            self.root.addChild(style)
            look = coin.SoMaterial()
            look.diffuseColor = (1.0, 0.85, 0.1)
            look.emissiveColor = (0.25, 0.2, 0.0)
            look.transparency = 0.5
            look.setOverride(True)
            self.root.addChild(look)
            self.copies, self.held = coin.SoSeparator(), coin.SoSwitch()
            self.root.addChild(self.copies)
            self.root.addChild(self.held)           # shows nothing: keeps the drawn bodies alive between two show()
            self.scene.addChild(self.root)
        except Exception as _fw_err:
            _fw_log("wepattern.py:preview", _fw_err)
            self.root = None

    def _drawn(self, body):
        if body.Name not in self.bodies:
            from pivy import coin
            data = coin.SoInput()
            data.setBuffer(weplace.solid_of(body).writeInventor())
            drawn = self.bodies[body.Name] = coin.SoDB.readAll(data)
            if drawn is not None:
                self.held.addChild(drawn)
        return self.bodies[body.Name]

    def show(self, bodies, moves):
        if self.root is None:
            return
        from pivy import coin
        self.copies.removeAllChildren()
        if len(bodies) * len(moves) > MOST_SHOWN:
            return
        try:
            for m in moves:
                for b in bodies:
                    drawn = self._drawn(b)
                    if drawn is None:
                        continue
                    one, go = coin.SoSeparator(), coin.SoTransform()
                    go.translation = tuple(m.Base)
                    go.rotation = coin.SbRotation(*m.Rotation.Q)
                    one.addChild(go)
                    one.addChild(drawn)
                    self.copies.addChild(one)
        except Exception as _fw_err:
            _fw_log("wepattern.py:preview show", _fw_err)

    def remove(self):
        if self.root is not None:
            try:
                from . import scenedetach
                scenedetach.detach_later(self.scene, self.root)
            except Exception as _fw_err:
                _fw_log("wepattern.py:preview remove", _fw_err)
            self.root = None


class _Boxes(_Object):
    """A click into a box makes it the one that takes the picks."""

    def __init__(self, page):
        super().__init__(page.form[0])
        self.page = page
        for box in page.boxes.values():
            box.viewport().installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.MouseButtonPress:
            for name, box in self.page.boxes.items():
                if box.viewport() is watched:
                    self.page.activate(name)
        return False


class BodiesPatternPanel:
    TITLES = {"linear": "Linear Pattern", "circular": "Circular Pattern"}

    def __init__(self, doc, kind, picks=(), group=()):
        """group: the copies of the pattern that is edited; its page is opened in a step of its own."""
        self.doc, self.kind, self.group = doc, kind, list(group)
        linear = kind == "linear"
        first = data_of(self.group[0]) if self.group else None
        self.data = first or new_data(kind, 2 if linear else 4, 10.0 if linear else 360.0, not linear)
        self.dirs = [None, None]        # each (obj, sub), or what was kept of a pick
        self.bodies, self.busy, self.closed = [], True, False
        from .weendcap import _spin
        title = self.TITLES[kind]
        self.form, self.boxes = [], {}

        def part(text):
            w = QtWidgets.QWidget()
            w.setWindowTitle(text)
            w.setSizePolicy(QtWidgets.QSizePolicy.Preferred, QtWidgets.QSizePolicy.Maximum)
            self.form.append(w)
            return QtWidgets.QVBoxLayout(w)

        def box(lay, key, name, tip, height):
            b = QtWidgets.QListWidget()
            b.setObjectName(name)
            b.setMaximumHeight(height)
            b.setToolTip(tip)
            from . import pmboxes
            pmboxes.bind(b, lambda row, k=key: self.take_out(k, row), lambda k=key: self.take_out(k, None))
            lay.addWidget(b)
            self.boxes[key] = b
            return b

        def tick(lay, name, text, on, tip=""):
            c = QtWidgets.QCheckBox(text)
            c.setObjectName(name)
            c.setChecked(on)
            c.setToolTip(tip)
            c.toggled.connect(self._changed)
            lay.addWidget(c)
            return c

        def way(lay, n, values):
            """The values of Direction n: {name: widget}."""
            end = "" if n == 1 else "2"
            out = {"reverse": tick(lay, "SWBodyPatternReverse" + end, "Reverse direction", values["reverse"])}
            if not linear:
                out["equal"] = tick(lay, "SWBodyPatternEqual" + end, "Equal spacing", values["equal"],
                                    "The angle is that of the whole pattern, not between two instances")
            out["value"] = _spin("SWBodyPattern%s%s" % ("Spacing" if linear else "Angle", end), values["value"], 0.001,
                                 1e6 if linear else 360.0, " mm" if linear else " °")
            out["value"].setToolTip("Spacing" if linear else "Angle")
            lay.addWidget(out["value"])
            out["count"] = QtWidgets.QSpinBox()
            out["count"].setObjectName("SWBodyPatternInstances" + end)
            out["count"].setRange(1, 10000)
            out["count"].setValue(values["count"])
            out["count"].setToolTip("Number of Instances")
            lay.addWidget(out["count"])
            for w in (out["value"], out["count"]):
                w.setKeyboardTracking(False)
                w.valueChanged.connect(self._changed)
            return out

        lay = part("Direction 1")
        self.message = QtWidgets.QLabel("")
        self.message.setObjectName("SWBodyPatternMessage")
        self.message.setWordWrap(True)
        self.message.hide()
        lay.addWidget(self.message)
        self.ref_list = box(lay, "dir1", "SWBodyPatternDirection", "Pattern Direction" if linear else "Pattern Axis", 28)
        self.one = way(lay, 1, self.data["one"])
        self.reverse, self.value, self.count = self.one["reverse"], self.one["value"], self.one["count"]
        self.equal = self.one.get("equal")

        lay = part("Direction 2")
        self.on2 = None if linear else tick(lay, "SWBodyPatternOn2", "Direction 2", self.data["two"]["on"],
                                            "Instances the other way round the axis too")
        self.symmetric = tick(lay, "SWBodyPatternSymmetric", "Symmetric", self.data["two"]["symmetric"],
                              "The instances of Direction 1 the other way too")
        if linear:
            box(lay, "dir2", "SWBodyPatternDirection2", "Pattern Direction", 28)
        self.two = way(lay, 2, self.data["two"])
        if not linear:
            self.two["reverse"].hide()          # it goes the other way than Direction 1
        self.seed_only = tick(lay, "SWBodyPatternSeedOnly", "Pattern seed only", self.data["seed_only"],
                              "Direction 2 repeats the picked bodies, not the instances of Direction 1") if linear else None

        lay = part("Bodies to Pattern")
        self.body_list = box(lay, "bodies", "SWBodyPatternBodies", "Solid/Surface Bodies to Pattern", 90)
        lay = part("Instances to Skip")
        box(lay, "skip", "SWBodyPatternSkip", "Click the dots in the view: the copies there are left out", 70)
        self.form[0].setProperty("swstyle_pm_title", title)
        self.form[0].setProperty("swstyle_pm_icon", "FEATURES_LINEAR_PATTERN" if linear else "FEATURES_CIRCULAR_PATTERN")

        self.shown = {o.Name: o.ViewObject.Visibility for o in self.group}      # one that was cut or trimmed later is hidden
        if self.group:
            for k, (key, prop) in enumerate(zip(("dir1", "dir2"), LINKS)):
                link = getattr(self.group[0], prop, None)
                self.dirs[k] = (link[0], (link[1] or [""])[0]) if link else self.data.get(key)
            for o in self.group:
                source = getattr(o, PATTERN)
                if source is not None and source not in self.bodies:
                    self.bodies.append(source)
                o.ViewObject.Visibility = False         # the page shows them as they will be
        self.active = "dir1"
        self._filter = _Boxes(self)
        self.preview = _Preview(doc)
        from . import patternpm
        self.dots = patternpm.SkipDots(self._sites, self._toggle)
        for p in picks:
            obj, sub = (p[0], p[1]) if isinstance(p, (tuple, list)) else (p, "")
            self._take(obj, sub)
        self._show()
        self.busy = False
        self.activate("bodies" if self.dirs[0] is not None else "dir1")
        Gui.Selection.addObserver(self)
        for ms in (300, 900, 1500, 2100):      # the Bodies group starts folded on feature pages
            QtCore.QTimer.singleShot(ms, self._unfold)

    def _unfold(self):
        """The groups that need a pick stand open; Direction 2 and Instances to Skip when they are used."""
        if self.closed:
            return
        two = self.data["two"]
        wanted = [self.boxes["bodies"]]
        wanted += [self.symmetric] if self.dirs[1] is not None or two["on"] or two["symmetric"] else []
        wanted += [self.boxes["skip"]] if self.data["skip"] else []
        try:
            from . import pmlayout
            for w in wanted:
                while w is not None and not w.inherits("QSint::ActionGroup"):
                    w = w.parentWidget()
                if w is not None and not pmlayout._group_open(w):
                    pmlayout._show_hide(w)
        except Exception as _fw_err:
            _fw_log("wepattern.py:191", _fw_err)

    # ------------------------------------------------------------ what the page holds
    def activate(self, name):
        from . import pmboxes
        self.active = name
        for key, box in self.boxes.items():
            pmboxes.mark(box, key == name)
        self.dots.show(name == "skip")

    def _changed(self, *_args):
        if self.busy or self.closed:
            return
        for key, widgets in (("one", self.one), ("two", self.two)):
            for name, w in widgets.items():
                self.data[key][name] = w.isChecked() if isinstance(w, QtWidgets.QCheckBox) else w.value()
        self.data["two"]["on"] = self.on2 is not None and self.on2.isChecked()
        self.data["two"]["symmetric"] = self.symmetric.isChecked()
        self.data["seed_only"] = self.seed_only is not None and self.seed_only.isChecked()
        self._show()

    def _refs(self):
        out = []
        for d in self.dirs:
            try:
                out.append(None if d is None else _ref_of(d, None, self.doc, True) if isinstance(d, dict) else
                           direction_of(*d, self.kind == "linear"))
            except Exception as _fw_err:
                _fw_log("wepattern.py:refs", _fw_err)
                out.append(None)
        return out

    def _moves(self):
        """[(place, its placement)] of all instances, the skipped ones too; empty until the directions are picked."""
        refs = self._refs()
        if refs[0] is None or needs_second(self.data) and refs[1] is None:
            return []
        return [(at, move_at(self.data, at, *refs)) for at in places(self.data)]

    def _show(self):
        busy, self.busy = self.busy, True
        two, linear = self.data["two"], self.kind == "linear"
        for key, d in zip(("dir1", "dir2"), self.dirs):
            if key in self.boxes:
                self.boxes[key].clear()
                if d is not None:
                    self.boxes[key].addItem(d["label"] if isinstance(d, dict) else
                                            "%s%s" % (d[0].Label, ("@" + d[1]) if d[1] else ""))
        self.body_list.clear()
        self.body_list.addItems([b.Label for b in self.bodies])
        self.boxes["skip"].clear()
        self.boxes["skip"].addItems(["(%d,%d)" % (i + 1, j + 1) if linear else "(%d)" % (j and -j or i) for i, j in self.data["skip"]])
        # what does not apply is not there
        used = linear or two["on"]
        self.symmetric.setVisible(used)
        own = used and not two["symmetric"]
        for name, w in self.two.items():
            w.setVisible(own and (linear or name != "reverse"))
        if linear:
            self.boxes["dir2"].setVisible(own)
            self.seed_only.setVisible(own)
        if self.message.property("fwSaid") and self.missing() != self.message.property("fwSaid"):
            self.message.hide()
            self.message.setProperty("fwSaid", None)
        self.busy = busy
        self.preview.show(self.bodies, [m for at, m in self._moves() if at not in self.data["skip"]])
        self.dots.show(self.active == "skip")

    def _sites(self):
        """The dots of Instances to Skip: (place, where, left out)."""
        if not self.bodies:
            return []
        box = weplace.solid_of(self.bodies[0]).BoundBox
        return [(tuple(at), m.multVec(box.Center), at in self.data["skip"]) for at, m in self._moves()]

    def _toggle(self, at):
        at, skip = list(at), self.data["skip"]
        skip.remove(at) if at in skip else skip.append(at)
        self._show()

    def take_out(self, name, row):
        """Delete (row) or Clear Selections (None) in a box."""
        if name.startswith("dir"):
            self.dirs[int(name[-1]) - 1] = None
        else:
            held = self.bodies if name == "bodies" else self.data["skip"]
            if row is None:
                del held[:]
            elif 0 <= row < len(held):
                del held[row]
        self.activate(name)
        self._show()

    # ------------------------------------------------------------ picks
    def _take(self, obj, sub):
        if obj is None or obj in self.group:
            return
        from . import mirrorpm, refplane
        obj, sub = refplane.resolve(obj, sub or "")
        whole = not sub and bool(getattr(getattr(obj, "Shape", None), "Solids", None))
        if self.active.startswith("dir") and not whole:
            k = int(self.active[-1]) - 1
            if direction_of(obj, sub, self.kind == "linear") is None:
                return
            self.dirs[k] = (obj, sub)
            if k == 0 and not self.bodies:
                self.activate("bodies")
        elif self.active != "skip" and mirrorpm.free_body(obj, None):
            if obj in self.bodies:
                if self.active != "bodies":
                    return
                self.bodies.remove(obj)
            else:
                self.bodies.append(obj)
        else:
            return
        self._show()

    def addSelection(self, doc, name, sub, _pos):
        if doc == self.doc.Name and not self.closed:
            from . import safe_later
            safe_later.later(0, lambda: self._picked(name, sub), self, "message")

    def _picked(self, name, sub):
        if self.closed:
            return
        Gui.Selection.clearSelection()          # the same body can be clicked again, which takes it out
        self._take(self.doc.getObject(name), sub)

    # ------------------------------------------------------------ OK and Cancel
    def missing(self):
        """What keeps OK from making the pattern."""
        if self.dirs[0] is None:
            return "Select an edge, an axis, a plane or a flat face for Direction 1." if self.kind == "linear" else \
                "Select an edge, an axis or a round face for the pattern axis."
        if not self.bodies:
            return "Select the bodies to pattern."
        if needs_second(self.data) and self.dirs[1] is None:
            return "Select an edge, an axis, a plane or a flat face for Direction 2."
        if not [at for at in places(self.data) if at not in self.data["skip"]]:
            return "The pattern has no instance but the seed. Enter more instances."
        return ""

    def _done(self):
        if self.closed:
            return
        self.closed = True
        for close in (lambda: Gui.Selection.removeObserver(self), self.preview.remove, self.dots.remove):
            try:
                close()
            except Exception as _fw_err:
                _fw_log("wepattern.py:213", _fw_err)

    def _leave(self):
        Gui.Control.closeDialog()
        try:
            if Gui.ActiveDocument.getInEdit() is not None:
                Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("wepattern.py:leave", _fw_err)

    def accept(self):
        from . import mirrorpm
        self._changed()
        missing = self.missing()
        if missing:
            mirrorpm.say(self.message, missing)
            return False
        if not self.group:
            self.doc.openTransaction(self.TITLES[self.kind])
        try:
            for o in self.group:
                o.ViewObject.Visibility = self.shown[o.Name]
            for o in apply(self.doc, self.data, self.dirs, self.bodies, self.group):
                if o.Name not in self.shown and not o.ViewObject.Visibility:
                    o.ViewObject.Visibility = True
        except InUse as found:
            mirrorpm.say(self.message, str(found))      # nothing was changed yet
            return False
        except BaseException:
            self._done()
            try:
                self.doc.abortTransaction()
            except Exception:
                pass
            raise
        self._done()
        self.doc.commitTransaction()
        self._leave()
        return True

    def reject(self):
        self._done()
        if self.group:
            self.doc.abortTransaction()
        self._leave()
        return True


def open_panel(doc, kind, picks=()):
    QtCore.QTimer.singleShot(0, lambda: Gui.Control.showDialog(BodiesPatternPanel(doc, kind, picks)))


def edit(copy):
    """The page of the pattern that copy belongs to. True when it opened."""
    from . import wesuppress
    doc, group = copy.Document, group_of(copy)
    if Gui.Control.activeDialog():
        return False
    if any(wesuppress.off(o) for o in group):
        from . import notready
        notready.show("body_pattern", "Unsuppress the instances of this pattern before you edit it.",
                      BodiesPatternPanel.TITLES[data_of(copy)["kind"]])
        return False
    kind = data_of(copy)["kind"]
    doc.openTransaction("Edit " + BodiesPatternPanel.TITLES[kind])
    try:
        Gui.Control.showDialog(BodiesPatternPanel(doc, kind, (), group))
    except BaseException:
        doc.abortTransaction()
        raise
    return True
