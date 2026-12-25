# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: a view of a part with several solid bodies can show some of them only, as SolidWorks.

- Drawing View page > Reference Configuration > Select Bodies...: the part's window opens, the bodies are picked there
  (in the model or in its Solid Bodies folder), OK goes back to the sheet. The view shows those bodies and no others.
- Drawing View Properties > Hide/Show Bodies: the ticked bodies are left out of the view; a body made later is shown.
- Right-click on a line of a body > Show/Hide > Hide Body, Show All Bodies.
Projected views made afterwards show the same bodies. The ones already there keep theirs (SolidWorks); section and
detail views are cut from their view, so they follow it.

A part's bodies are the solids of its PartDesign Body (multibody) or objects of their own (a weldment's members, several
Bodies). An object that is shown whole stays the view's source as it was. For some solids of one Body the drawing holds a
hidden shape (ViewBodies) with those solids, linked to the Body. It is one of drawviews' model parts, so it is updated,
exported and cleaned up as those are. The drawing code that asks a view for its model gets the Body, with the shape the
view shows (Shown).

What stays is not moved (SolidWorks): FreeCAD centres a view on the box of what it draws, so the hidden shape also has
the corners of the whole box (_corners; a view draws none of them). A hidden body's center marks, centerlines and
cosmetic threads go with it; the marks and centerlines wait in the view (SWHiddenLines) until it is shown again.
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
import FreeCADGui as Gui
from PySide import QtCore, QtGui, QtWidgets

from . import drawings as D
from . import drawviews as DV

VIEW_BODIES = True          # False: no controls; views that show some bodies keep doing so
LAST = "A view has to show at least one body."
AWAY = "SWHiddenLines"      # a view's center marks and centerlines of its hidden bodies


# --------------------------------------------------------------------------- the solids a view shows of one Body
def _pieces(model):
    """The solids of model (a Body) in the part, always in the same order."""
    tip = getattr(model, "Tip", None)
    return list((tip if tip is not None and hasattr(tip, "Shape") else model).Shape.Solids)


def _rest(shape):
    """What shape holds beside solids (surface bodies)."""
    if shape.ShapeType in ("Solid", "CompSolid"):
        return []
    if shape.ShapeType != "Compound":
        return [shape]
    return [x for s in shape.childShapes() for x in _rest(s)]


SPECK = 3e-7                # mm. TechDraw draws nothing shorter than 1e-5 mm on the sheet


def _corners(shape, scale):
    """The corners of shape's box, as cubes too small to be drawn at scale. Points would do for the box, but a section that
    finds nothing to cut (its bodies are hidden) stays empty in FreeCAD 26.3 until the drawing is opened again."""
    import Part
    b = shape.optimalBoundingBox(False, False)
    at = [(x, y, z) for x in (b.XMin, b.XMax - SPECK) for y in (b.YMin, b.YMax - SPECK) for z in (b.ZMin, b.ZMax - SPECK)]
    if SPECK * scale > 9e-6:
        return [Part.Vertex(App.Vector(*p)) for p in at]
    return [Part.makeBox(SPECK, SPECK, SPECK, App.Vector(*p)) for p in at]


def points(sources, *shapes, placed):
    """The corners of shapes, made from sources, what a view draws. With hidden bodies: of what is shown of the sources,
    without _corners, so that a Broken-out Section's depth starts at the front of what is seen. placed: with the places of
    the groups the sources stand in (DrawingShape's Placed)."""
    if any(is_bodies(o) for o in sources):
        of = DV.placed_shape if placed else (lambda o: o.Shape)
        shapes = [s for o, seen in zip(sources, as_shown(sources))
                  for s in (of(seen).childShapes()[:-8] if is_bodies(o) else [of(o)])]
    return [p for s in shapes for p in s.Vertexes]


class ViewBodies:
    """SWModel's solids named in Bodies (Keep), or all but those."""

    def __init__(self, obj):
        obj.Proxy = self

    def execute(self, obj):
        import Part
        from . import bodyrefs
        if obj.SWModel is None or obj.SWModel.Shape.isNull():
            obj.Placement, obj.Shape = App.Placement(), Part.Shape()
            return
        pieces = _pieces(obj.SWModel)
        bodyrefs.learn(obj, pieces)
        now = _shape_of(obj, pieces)
        bodyrefs.keep_up(obj, pieces)
        obj.Placement, obj.Shape = now.Placement, now       # in a rebuild FreeCAD puts the shape at Placement

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _shape_of(holder, pieces):
    """What holder has to show of its Body, whose solids are pieces, where the Body is in the part: TechDraw draws a Body in
    a moved group there, and holder stands in no group."""
    import Part
    from . import bodyrefs, drawannot
    shape = holder.SWModel.Shape
    picked = set(bodyrefs.indices(holder, list(holder.Bodies), pieces))
    shown = [s for i, s in enumerate(shape.Solids) if (i in picked) == holder.Keep]
    if not holder.Keep:
        shown += _rest(shape)
    for part in shown:                      # the names belong to the part's own table; the Body keeps them
        part.ElementMap, part.Hasher = {}, None
    views = [o for o in holder.InList if o.isDerivedFrom("TechDraw::DrawViewPart")]
    out = Part.Compound(shown + _corners(shape, max([DV.view_scale(v) for v in views] or [1.0])))
    out.Placement = drawannot._above(holder.SWModel)
    return out


def out_of_date(holder):
    """The Body has changed since holder took its solids from it."""
    from . import drawmaint
    model = holder.SWModel
    if model is None or model.Shape.isNull():
        return False
    now = _shape_of(holder, _pieces(model))
    return not (holder.Placement.isSame(now.Placement, 1e-7) and drawmaint.same_shape_text(holder.Shape, now))


def is_bodies(o):
    return DV.is_model_part(o) and "Known" in o.PropertiesList


def _holder(doc, model, want, keep):
    """doc's ViewBodies with these solids (bodyrefs' texts) of model. None: a body that is not shown keeps its place."""
    for o in doc.Objects:
        if is_bodies(o) and o.SWModel is model and o.Keep == keep and list(o.Bodies) == want:
            return o
    o = doc.addObject("Part::FeaturePython", "ViewBodies")
    ViewBodies(o)
    for kind, name, tip in (("String", "SWKind", "a part of a drawing view's model"),
                            ("XLink", "SWModel", "the Body"),
                            ("StringList", "Bodies", "the bodies picked (index:volume:x:y:z)"),
                            ("StringList", "Known", "all bodies there were when they were picked"),
                            ("Bool", "Keep", "show the picked bodies (off: show all others)")):
        o.addProperty("App::Property" + kind, name, "FreeCAD", tip)
        o.setEditorMode(name, 1)
    o.SWKind, o.SWModel, o.Bodies, o.Keep = DV.MODEL_PART, model, want, keep
    o.Label = "%s bodies" % model.Label
    try:
        o.ViewObject.Proxy = 0
        o.ViewObject.Visibility = False
        o.ViewObject.ShowInTree = False
    except Exception as _fw_err:
        _fw_log("drawviewbodies.py:holder", _fw_err)
    DV.watch_parts()
    o.recompute()
    return o


def read_again(v):
    """The shown bodies of a view that is not drawn again by itself, as the part has them now (its lines stay)."""
    for o in getattr(v, "XSource", []) or []:
        if is_bodies(o):
            o.recompute()
            o.purgeTouched()


_SHOWN = {}         # (document, holder) -> its Shown: always the same one, some tables go by id()


def as_shown(sources):
    """A view's XSource, a ViewBodies as the Body it is a part of (Shown)."""
    out = []
    for o in sources or []:
        if is_bodies(o) and o.SWModel is not None:
            key = o.Document.Name, o.Name
            if key not in _SHOWN or _SHOWN[key].drawn_by is not o or _SHOWN[key]._body is not o.SWModel:
                _SHOWN[key] = Shown(o)
            o = _SHOWN[key]
        out.append(o)
    return out


def holders(v):
    """The names of the ViewBodies that v shows: two views with the same ones show the same solids."""
    return tuple(o.Name for o in getattr(v, "XSource", []) or [] if is_bodies(o))


def sources_in(doc, sources):
    """A view's Source or XSource for a copy of it in doc, another drawing: the models, the same bodies of them."""
    out = []
    for o in sources:
        if is_bodies(o) and o.SWModel is not None:
            out.append(o if o.Document is doc else _holder(doc, o.SWModel, list(o.Bodies), o.Keep))
        else:
            out += [m for m in DV.unsplit([o]) if m not in out]
    return out


class Shown:
    """A Body as a view shows it: everything is the Body's own, but its Shape has the shown solids only. drawn_by is what
    the view draws (drawviews.drawn)."""

    def __init__(self, holder):
        self.drawn_by, self._body = holder, holder.SWModel

    def __getattr__(self, name):
        return getattr(self._body, name)

    @property
    def Shape(self):
        shape, at = self.drawn_by.Shape, self.drawn_by.Placement
        if at.isIdentity():
            return shape
        return shape.transformed(at.inverse().toMatrix())       # as the Body's own: in the group the Body stands in

    def __eq__(self, other):
        return self._body is getattr(other, "_body", other)

    def __hash__(self):
        return hash(self._body)


def whole(source):
    """The document object of one of a view's source_shapes (FreeCAD's own functions want that)."""
    return source._body if isinstance(source, Shown) else source


# --------------------------------------------------------------------------- the bodies of a view
def _raw(v):
    return list(getattr(v, "XSource", []) or []) + list(getattr(v, "Source", []) or [])


def _part(v):
    """The part document v shows, or None (an assembly, a flat pattern, a shape of the drawing's own)."""
    try:
        from . import asmdrawing, drawpartcfg
        if asmdrawing.assembly_of_view(v) is not None:
            return None
        docs = {o.Document for o in DV.unsplit(_raw(v)) if not drawpartcfg.is_config_shape(o)}
        docs.discard(None)
        doc = docs.pop() if len(docs) == 1 else None
        return doc if doc is not v.Document or any(o.TypeId == "PartDesign::Body" for o in DV.unsplit(_raw(v))) else None
    except Exception as _fw_err:
        _fw_log("drawviewbodies.py:part", _fw_err)
        return None


def bodies(v):
    """[(object, solid's index or None, name)]: all bodies of the part v shows, in the order of its Solid Bodies folder;
    index None: the object is one body. [] unless there are several."""
    from . import multibody
    doc = _part(v)
    if doc is None:
        return []
    raw = DV.unsplit(_raw(v))
    objs = [o for o in doc.Objects if o.TypeId == "PartDesign::Body"]
    objs += [o for o in D.model_shapes(doc) if o not in objs and hasattr(o, "Shape")]
    if any(o not in objs for o in raw):                 # a flat pattern, one item of a cut list...
        return []
    out = []
    for o in objs:
        named = multibody.solids(o) if o.TypeId == "PartDesign::Body" else []
        if len(named) > 1 and len(named) == len(_pieces(o)):
            out += [(o, i, name) for i, (name, _solid) in enumerate(named)]
        elif not o.Shape.isNull() and (named or o.TypeId != "PartDesign::Body"):
            out.append((o, None, named[0][0] if named and len(objs) == 1 else o.Label))
    return out if len(out) > 1 else []


def shown(v, every=None):
    """The rows of bodies(v) that v shows, as numbers."""
    from . import bodyrefs
    every = bodies(v) if every is None else every
    whole, some = set(), {}
    for o in _raw(v):
        if is_bodies(o):
            pieces = _pieces(o.SWModel)
            picked = set(bodyrefs.indices(o, list(o.Bodies), pieces))
            some[o.SWModel] = {i for i in range(len(pieces)) if (i in picked) == o.Keep}
        else:
            whole.add(o)
    return [n for n, (o, i, _name) in enumerate(every) if o in whole or i in some.get(o, ())]


def _followers(v):
    """The section and detail views cut from v, and from those."""
    out = []
    for w in v.Document.Objects:
        if w is not v and w.isDerivedFrom("TechDraw::DrawViewPart") and getattr(w, "BaseView", None) is v:
            out += [w] + _followers(w)
    return out


def show(v, rows, keep=True):
    """v shows these rows of bodies(v) only. keep: those and no others, also when the part gets more bodies (Select
    Bodies); off: all but the ones left out now (Hide/Show Bodies). Inside the caller's Undo step. False: no change."""
    from . import bodyrefs, drawviewcmds
    every = bodies(v)
    rows = sorted(set(rows))
    if not every or not rows or rows == shown(v, every):
        return False
    sources = []
    for o in dict.fromkeys(o for o, _i, _name in every):
        mine = [(n, i) for n, (p, i, _name) in enumerate(every) if p is o]
        on = [i for n, i in mine if n in rows]
        if len(on) == len(mine):
            sources.append(o)
        elif not on:
            sources.append(_holder(v.Document, o, [], True))
        else:
            texts = bodyrefs.texts(_pieces(o))
            sources.append(_holder(v.Document, o, [texts[i] for _n, i in mine if (i in on) == keep], keep))
    views = [v] + _followers(v)
    before = [drawviewcmds.model_centre_on_sheet(w) for w in views]
    for w in views:
        w.Source = []
        w.XSource = sources
        DV.note_members(w)
    DV.drop_unused_parts(v.Document)
    v.Document.recompute()
    for w, (x, y) in zip(views, before):
        put_lines_away(w)
        if w.TypeId != "TechDraw::DrawViewDetail":      # seen at an angle, a round body's box has other corners
            to = drawviewcmds.model_centre_on_sheet(w)
            if abs(x - to[0]) > 1e-6 or abs(y - to[1]) > 1e-6:
                w.X, w.Y = float(w.X) + x - to[0], float(w.Y) + y - to[1]
    v.Document.recompute()
    return True


# --------------------------------------------------------------------------- the lines on the bodies
def partial(v):
    """v leaves out some bodies: its lines are not centred on its place on the sheet. Also a mirrored or broken-out view,
    whose Source is a shape made from them."""
    todo = _raw(v)
    while todo:
        o = todo.pop()
        if is_bodies(o):
            return True
        if o.Document is v.Document:
            todo += getattr(o, "Base", None) or []
    return False


def _solid(o, i):
    """The body (o, i) of bodies(v) where the view shows it, in the document."""
    from . import drawannot as DA
    shape = DA.shown_shape(o)
    return shape if i is None else shape.Solids[i]


def _rings(v, solids):
    """[(centre, radius)] of the solids' circles that v sees end on, as its cosmetic lines are kept (flat)."""
    from . import cosmeticsafe, drawannot as DA
    toward, middle = D._unit(D.view_frame(v)[0]), DA._shown_centre(v)
    out = []
    for solid in solids:
        for e in solid.Edges:
            c = None if e.Degenerated else e.Curve
            if c is not None and c.TypeId == "Part::GeomCircle" and abs(abs(c.Axis.dot(toward)) - 1) < 1e-6:
                out.append((cosmeticsafe.flat(v, DA.shown_point(v, c.Center, middle)), c.Radius))
    return out


def _areas(v, solids):
    """The solids' boxes in v (flat): [(xmin, ymin, xmax, ymax)]."""
    from . import cosmeticsafe, drawannot as DA
    d, x, y = D.view_frame(v)
    out = []
    zero = cosmeticsafe.flat(v, DA.shown_point(v, App.Vector()))
    to_view = App.Matrix(x.x, x.y, x.z, zero.x, y.x, y.y, y.z, zero.y, d.x, d.y, d.z, 0, 0, 0, 0, 1)
    for solid in solids:
        s = solid.copy()
        s.transformShape(to_view)
        b = s.optimalBoundingBox(False, False)
        out.append((b.XMin, b.YMin, b.XMax, b.YMax))
    return out


def put_lines_away(v):
    """The center marks and centerlines of v's hidden bodies taken off the view, those of its shown bodies put back."""
    from . import cosmeticsafe
    away = list(getattr(v, AWAY, []) or [])
    mine = set(getattr(v, "SWCenterMarks", []) or []) | set(getattr(v, "SWCenterlines", []) or [])
    if not mine or not (away or partial(v)):
        return
    every = bodies(v)
    if not every and partial(v):                # mirrored, broken out: its lines stay as they are
        return
    on = shown(v, every)
    solids = [_solid(o, i) for o, i, _name in every]
    seen, hidden = [s for n, s in enumerate(solids) if n in on], [s for n, s in enumerate(solids) if n not in on]
    seen_rings, hidden_rings = _rings(v, seen), _rings(v, hidden)
    seen_areas, hidden_areas = _areas(v, seen), _areas(v, hidden)
    ring_of = {}                                # a mark's line -> its circle's radius
    for row in getattr(v, "SWCenterMarkAnchors", []) or []:
        tags, _p, radius = row.split("|")[:3]
        ring_of.update({t: float(radius) for t in tags.split(",") if t})

    def gone(tag, line):
        try:
            at = (line.Start + line.End) * 0.5
        except Exception:                       # a circle
            at = line.Center
        radius = ring_of.get(tag, 0.0)
        if radius > 0:
            at = centre_of.get(tag, at)
            in_ring = lambda rings: any(abs(r - radius) < 1e-3 and (c - at).Length < 1e-3 for c, r in rings)
            if in_ring(seen_rings) or in_ring(hidden_rings):
                return not in_ring(seen_rings)
        inside = lambda areas: any(a - 1e-3 <= at.x <= c + 1e-3 and b - 1e-3 <= at.y <= d + 1e-3 for a, b, c, d in areas)
        return inside(hidden_areas) and not inside(seen_areas)

    lines = list(v.CosmeticEdges)
    every_line = {ce.Tag: ce for ce in lines + away}
    centre_of = {}                              # the lines past the circle lie beside its centre
    for row in getattr(v, "SWCenterMarkAnchors", []) or []:
        tags = [t for t in row.split("|")[0].split(",") if t in every_line]
        if tags:
            first = every_line[tags[0]]
            centre_of.update({t: (first.Start + first.End) * 0.5 for t in tags})
    off = {tag for tag, ce in every_line.items() if tag in mine and gone(tag, ce)}
    if off == {ce.Tag for ce in away}:
        return
    if AWAY not in v.PropertiesList:
        v.addProperty("TechDraw::PropertyCosmeticEdgeList", AWAY, "FreeCAD", "center marks and centerlines of hidden bodies")
        v.setPropertyStatus(AWAY, "Hidden")
    measured = cosmeticsafe._measured(v)
    setattr(v, AWAY, [ce for tag, ce in every_line.items() if tag in off])
    v.CosmeticEdges = [ce for tag, ce in every_line.items() if tag not in off]
    cosmeticsafe.refresh(v)
    cosmeticsafe._renumber(v, measured)


def shows_thread(source, thread, places):
    """A view shows the hole or shaft of a Body's cosmetic thread. source: the Body, or its Shown; places: where it is."""
    if not isinstance(source, Shown):
        return True
    import json
    from . import drawannot as DA
    info = json.loads(thread.ThreadInfo)
    at = places[0].multVec(App.Vector(*info["centre"]))
    along = D._unit(places[0].Rotation.multVec(App.Vector(*info["direction"])))
    radius = float(info["radius"])
    for e in DA.shown_shape(source).Edges:
        c = None if e.Degenerated else e.Curve
        if c is not None and c.TypeId == "Part::GeomCircle" and abs(c.Radius - radius) < 1e-3 and \
                (c.Center - at).cross(along).Length < 1e-3:
            return True
    return False


def _walls(shape, at=None):
    """[(face, kind, a point of its axis, the axis, radius or None, its two ends along the axis)] of shape's round walls,
    in the coordinates that at (a placement) turns into shape's."""
    out = []
    back = at.inverse() if at is not None else App.Placement()
    for f in shape.Faces:
        s = f.Surface
        kind = type(s).__name__
        if kind not in ("Cylinder", "Cone"):
            continue
        u, _u, v0, v1 = f.ParameterRange
        along = D._unit(back.Rotation.multVec(s.Axis))
        ends = sorted(back.multVec(f.valueAt(u, v)).dot(along) for v in (v0, v1))
        out.append((f, kind, back.multVec(s.Center if kind == "Cylinder" else s.Apex), along,
                    s.Radius if kind == "Cylinder" else None, ends))
    return out


def cut_in(source, tool):
    """The round walls of tool, what a hole cuts in its Body's coordinates, that are in the bodies the view shows: a hidden
    body can have a hole of the same size on the same axis. source: the Body (all of tool), or its Shown."""
    if not isinstance(source, Shown):
        return tool
    import Part
    seen = _walls(source.Shape, source.Placement)
    on = []
    for f, kind, at, along, radius, (lo, hi) in _walls(tool):
        for _f, kind2, at2, along2, radius2, ends in seen:
            way = along2.dot(along)
            if kind2 != kind or abs(abs(way) - 1) > 1e-6 or (at2 - at).cross(along).Length > 1e-4 or \
                    radius is not None and abs(radius - radius2) > 1e-4:
                continue
            lo2, hi2 = ends if way > 0 else (-ends[1], -ends[0])
            if min(hi, hi2) - max(lo, lo2) > 1e-6:
                on.append(f)
                break
    return Part.Compound(on)


def _step(v, name, work):
    doc = v.Document
    doc.openTransaction(name)
    try:
        work()
    except BaseException:
        doc.abortTransaction()
        raise
    doc.commitTransaction()


def body_at(v, edge):
    """The row of bodies(v) whose line the view's edge (an index) is: of several, the one nearest to the viewer."""
    every = bodies(v)
    if not every:
        return None
    from . import drawannot as DA
    e = v.getEdgeByIndex(edge)
    at = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
    g = App.Vector(at.x, at.y, 0)
    toward, middle = D._unit(D.view_frame(v)[0]), DA._shown_centre(v)
    best = None
    for n in shown(v, every):
        for m in _solid(*every[n][:2]).Edges:
            if m.Degenerated:                   # the point of a drilled hole
                continue
            pts = m.discretize(Number=2 if m.Curve.TypeId == "Part::GeomLine" else 40)
            flat = [DA.shown_point(v, p, middle) for p in pts]
            for (a, b), p in zip(zip(flat, flat[1:]), pts):
                off = DA._seg_dist(g, a, b)
                key = (round(off, 2), -p.dot(toward))
                if best is None or key < best[0]:
                    best = (key, n)
    return best[1] if best is not None and best[0][0] <= 0.05 / max(DV.view_scale(v), 1e-9) else None


# --------------------------------------------------------------------------- Select Bodies
class SelectBodiesPanel(D._Panel):
    """Drawing View Bodies: the bodies picked in the part's window are the ones the view shows."""
    TITLE = "Drawing View Bodies"
    PIXMAP = "TechDraw_View"

    def __init__(self, page, view):
        self.view = view
        self.every = bodies(view)
        self.rows = [] if len(shown(view, self.every)) == len(self.every) else shown(view, self.every)
        super().__init__(page)

    def build(self):
        self.say("Select the bodies to show in the drawing view, then OK. Select a body again to take it out.")
        box, lay = D._group("Bodies", self.form)
        self.list = QtWidgets.QListWidget(box)
        self.list.setObjectName("SWViewBodiesList")
        self.list.setProperty("swpickbox", True)
        self.list.setMaximumHeight(110)
        self.list.setContextMenuPolicy(QtCore.Qt.ActionsContextMenu)
        for name, fn in (("Delete", self.drop), ("Clear Selections", self.clear)):
            act = QtGui.QAction(name, self.list)
            act.setObjectName("SWViewBodies" + name.replace(" ", ""))
            act.triggered.connect(lambda *_, fn=fn: fn())
            if name == "Delete":
                act.setShortcut("Del")
                act.setShortcutContext(QtCore.Qt.WidgetShortcut)
            self.list.addAction(act)
        lay.addWidget(self.list)
        self.lay.addWidget(box)
        self.fill()
        Gui.Selection.addObserver(self)

    def fill(self):
        self.list.clear()
        self.list.addItems([self.every[n][2] for n in self.rows])

    def drop(self):
        n = self.list.currentRow()
        if 0 <= n < len(self.rows):
            del self.rows[n]
            self.fill()

    def clear(self):
        self.rows = []
        self.fill()

    def row_of(self, doc, obj, sub):
        """The body picked in the part: on the model, or its row in the Solid Bodies folder."""
        from . import multibody
        o = App.getDocument(doc).getObject(obj)
        if o is None:
            return None
        if getattr(getattr(o, "Proxy", None), "Type", None) == multibody.ROW_TYPE:
            body, i = o.Document.getObject(o.Body), o.Index
        else:
            name = sub.split(".")[-1] if sub else ""
            for part in (sub or "").split(".")[:-1]:            # Body.Pad.Face3
                o = o.Document.getObject(part) or o
            body, i = multibody.solid_index_of(o, name)
            body = body or o
        return next((n for n, (p, k, _name) in enumerate(self.every) if p is body and k in (None, i)), None)

    def addSelection(self, doc, obj, sub, pos):
        if not D.page_is_open(self):                # the part's window was closed
            Gui.Selection.removeObserver(self)
            return
        try:
            n = self.row_of(doc, obj, sub)
        except Exception as _fw_err:
            _fw_log("drawviewbodies.py:pick", _fw_err)
            return
        if n is None:
            return
        if n in self.rows:
            self.rows.remove(n)
        else:
            self.rows.append(n)
        self.fill()

    def _stop(self):
        Gui.Selection.removeObserver(self)
        Gui.Selection.clearSelection(getattr(self, "pane", ""))     # its picks

    def _back(self):
        from . import drawsheet
        drawsheet.show_page(self.page)
        return True

    def accept(self):
        if not self.rows:
            self.say(LAST)
            return False
        self._stop()
        return super().accept() and self._back()

    def finish(self):
        show(self.view, self.rows)

    def reject(self):
        self._stop()
        return super().reject() and self._back()


def select_bodies(v):
    """The Select Bodies... button and command."""
    from . import drawmaint
    page = drawmaint._page_of(v) or D.active_page()
    return D.show_in_model(SelectBodiesPanel(page, v), DV.source_shapes(v)[0].Document)


# --------------------------------------------------------------------------- where it is reached
def _several(v):
    return bodies(v) if VIEW_BODIES and v.TypeId == "TechDraw::DrawViewPart" else []


def add_button(panel, lay):
    """Drawing View page, Reference Configuration: Select Bodies... for a part with several bodies."""
    if not _several(panel.view):
        return
    panel.select_bodies = b = QtWidgets.QPushButton("Select Bodies...", panel.form)
    b.setObjectName("SWViewPMSelectBodies")
    b.setToolTip("The view shows only the bodies you pick in the part")
    b.clicked.connect(lambda *_, v=panel.view: QtCore.QTimer.singleShot(0, lambda: select_bodies(v)))
    lay.addWidget(b)


def add_tab(dialog, tabs):
    """Drawing View Properties > Hide/Show Bodies. The list, or None for a view without several bodies."""
    v, every = dialog.view, _several(dialog.view)
    if not every:
        return None
    page = QtWidgets.QWidget()
    tabs.addTab(page, "Hide/Show Bodies")
    lay = QtWidgets.QVBoxLayout(page)
    lay.addWidget(QtWidgets.QLabel("Hide these bodies in this view:", page))
    lst = QtWidgets.QListWidget(page)
    lst.setObjectName("SWViewHideShowBodies")
    on = shown(v, every)
    for n, (_o, _i, name) in enumerate(every):
        it = QtWidgets.QListWidgetItem(name)
        it.setFlags(it.flags() | QtCore.Qt.ItemIsUserCheckable)
        it.setCheckState(QtCore.Qt.Unchecked if n in on else QtCore.Qt.Checked)
        lst.addItem(it)
    lay.addWidget(lst)
    return lst


def ticked_off(lst):
    """The rows of the tab's list that stay in the view."""
    return [n for n in range(lst.count()) if lst.item(n).checkState() != QtCore.Qt.Checked]


# Right-click on a view: Show/Hide > Hide Body, Show All Bodies (drawextras' component functions ask here first)
PICKED = {}         # view name -> the row of the body under the last right-click


def pick(v, edge):
    PICKED.clear()
    if edge is not None and _several(v):
        try:
            PICKED[v.Name] = body_at(v, edge)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: body under the pointer: %s\n" % error)


def menu_names(v):
    """(the body under the pointer or None, the names of the hidden ones), or None for a view without several bodies."""
    every = _several(v)
    if not every:
        return None
    n, on = PICKED.get(v.Name), shown(v, every)
    return every[n][2] if n is not None else None, [name for k, (_o, _i, name) in enumerate(every) if k not in on]


def hide_picked(v):
    rows = [n for n in shown(v) if n != PICKED.get(v.Name)]
    if not rows:
        Gui.getMainWindow().statusBar().showMessage(LAST, 6000)
        return False
    _step(v, "Hide Body", lambda: show(v, rows, keep=False))
    return True


def show_all(v):
    _step(v, "Show All Bodies", lambda: show(v, range(len(bodies(v))), keep=False))
    return True
