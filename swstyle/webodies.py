# SPDX-License-Identifier: LGPL-2.1-or-later
"""Combine, Move/Copy Body and Delete/Keep Body for the bodies of a weldment: structural members, end caps, gussets,
connection elements, and mirrored or patterned ones (weplates).

The members of a weldment are bodies of their own beside the part's Body, so the body tools of multibody.py, which are
steps of a Body, can't reach them. Here each is a weldment feature like Trim/Extend: Outputs names the newest shape of
each body it changed, "" for a body that is gone. A copy, or a second piece, is a further piece of its member
("StructuralMember:0/WeldmentMove.1"). The page is multibody's own, with the few parts that differ replaced.

A moved member keeps its path: later trims, end caps and picks find it where it stands (wetrim.line_at, wepick). The
numbers of a move are in the coordinates of the part the members were made on, so they stay right when the part moves.
"""
import json

import FreeCAD as App
import FreeCADGui as Gui
import Part
from PySide import QtCore

from . import bodyrefs, multibody, naming, wecut, wepick, weplace, weplates, werebuild, wetrim
from .facemerge import tidy

GROUP = "Bodies"
TOL = 1e-6
GONE = "A body picked for this feature is gone. Edit the feature and pick the bodies again."
PICK_GONE = "An edge, vertex or face picked for this feature is gone. Edit the feature and pick it again."


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


# ---------------------------------------------------------------- the shapes made
def _made(op, cls, body):
    obj = op.Document.addObject("Part::FeaturePython", cls.NAME)
    obj.addProperty("App::PropertyLink", "TrimmedBody", GROUP, "The member before this")
    cls(obj)
    obj.TrimmedBody = body
    if App.GuiUp:
        wecut.ViewProviderCutBody(obj.ViewObject)
    return obj


def _own(shape):
    """The shape to give a feature: it puts its own Placement in the place of the shape's."""
    return shape if shape.Placement.isIdentity() else Part.makeCompound([shape])


class _Shape:
    def dumps(self):
        return None

    def loads(self, state):
        return None


class MovedMember(_Shape):
    """A member where Move/Copy Body took it, or a copy of it."""
    NAME = "MemberMove"

    def __init__(self, obj):
        obj.addProperty("App::PropertyLinkHidden", "MovedBy", GROUP, "The Move/Copy Body")
        obj.addProperty("App::PropertyInteger", "Times", GROUP, "How many times it was moved (the number of the copy)")
        obj.addProperty("App::PropertyPlacement", "Step", GROUP, "The whole move, in the document's coordinates")
        obj.setEditorMode("Step", 2)
        obj.Proxy = self

    def execute(self, obj):
        if obj.TrimmedBody is None or obj.MovedBy is None:
            return
        step = place = obj.MovedBy.Proxy.place(obj.MovedBy)
        for _k in range(obj.Times - 1):
            place = step.multiply(place)
        obj.Step = place
        obj.Shape = _own(weplace.placed(obj.TrimmedBody.Shape, place))

    def step(self, obj):
        return obj.Step


class CombinedMember(_Shape):
    """One of the bodies that Combine left."""
    NAME = "MemberCombine"

    def __init__(self, obj):
        obj.addProperty("App::PropertyLinkHidden", "CombinedBy", GROUP, "The Combine")
        obj.addProperty("App::PropertyLinkList", "Inputs", GROUP, "The bodies combined, the main one first")
        obj.addProperty("App::PropertyInteger", "Number", GROUP, "Which of the bodies that were left")
        obj.Proxy = self

    def execute(self, obj):
        if obj.CombinedBy is None or not obj.Inputs:
            return
        solids = obj.CombinedBy.Proxy.solids(obj.CombinedBy, obj.Inputs)
        if obj.Number >= len(solids):
            raise RuntimeError("This body is no longer made by the Combine.")
        obj.Shape = solids[obj.Number]


class LongerMember(_Shape):
    """A member that shares its profile with a copy, made longer at one end for a trim: the profile itself can't grow, the
    copy would grow with it."""
    NAME = "MemberLonger"

    def __init__(self, obj):
        obj.addProperty("App::PropertyInteger", "End", GROUP, "0 start, 1 end of the path")
        obj.addProperty("App::PropertyDistance", "Length", GROUP, "How far past the path it goes at least")
        obj.Proxy = self

    def execute(self, obj):
        body = obj.TrimmedBody
        shape = body.Shape
        face, along = wetrim.end_face(body, obj.End)
        if face is not None:
            end = wetrim.line_at(body)[obj.End]
            by = float(obj.Length) - min((v.Point - end).dot(along) for v in face.Vertexes)
            if by > TOL:
                shape = tidy(shape.fuse(face.extrude(along * by)))
        obj.Shape = _own(shape)


def shared(base):
    """True when a copy of the member stands on the same profile."""
    return any(type(o.Proxy).__name__ == "WeldmentMove" and o.Copy and any(wetrim.base_of(m) is base for m in o.Created)
               for o in wetrim.chain(base.Document))


def lengthen(body, end, length):
    obj = _made(body, LongerMember, body)
    obj.End, obj.Length = end, length
    werebuild.recompute(body.Document, [obj])
    return obj


# ---------------------------------------------------------------- the features
def _copy_ref(ref, op, n):
    return "%s%s%s.%d" % (ref, "." if "/" in ref else "/", op.Name, n)


class _Member:
    """What the three have in common; the other half is the body tool of multibody.py with its settings and numbers."""

    def setup(self, obj):
        def add(kind, name, tip):
            if name not in obj.PropertiesList:
                obj.addProperty(kind, name, GROUP, tip)
                obj.setEditorMode(name, 2)
        add("App::PropertyLinkList", "Created", "Objects made by this feature")
        add("App::PropertyString", "Outputs", "Newest shape of each changed body (JSON)")
        add("App::PropertyString", "Failed", "Why this could not be made")
        for name in ("TranslateLinks", "RotateLinks", "MateLinks") if self.PAGE == "SWStyle::MoveCopy" else ():
            add("App::PropertyStringList", name, "What was picked (JSON)")
        super().setup(obj)

    def onDocumentRestored(self, obj):
        self.setup(obj)

    def execute(self, obj):
        from . import wemember
        if not wemember.refreshing() and obj.Failed:
            raise RuntimeError(obj.Failed)

    def found(self, obj, texts=None, lost=True):
        """[(ref, its shape before this feature)] of the picked bodies."""
        out = []
        for ref in obj.Bodies if texts is None else texts:
            tip = weplates.tip(obj.Document, ref, obj)
            if tip is not None:
                out.append((ref, tip))
            elif lost:
                raise RuntimeError(GONE)
        return out

    def taken(self, obj, texts=None):
        """found(), as objects to build on (while build() makes this feature)."""
        return [(ref, weplates.body(tip, self.created)) for ref, tip in self.found(obj, texts)]

    def needs(self, obj):
        """The bodies it can't do without. A body to delete that is gone already is no fault."""
        refs = [] if self.PAGE == "SWStyle::DeleteKeep" and not obj.Keep else list(obj.Bodies)
        if self.PAGE == "SWStyle::Combine" and obj.Operation == "Subtract" and obj.MainBody:
            refs.append(obj.MainBody)
        for name in ("TranslateLinks", "RotateLinks", "MateLinks"):
            refs += [item["ref"] for item in map(json.loads, getattr(obj, name, [])) if "ref" in item]
        return refs

    def outside(self, obj):
        """The points and directions this was given on something else than a member (werebuild: what it is built on)."""
        return []


class WeldmentDelete(_Member, multibody.DeleteKeep):
    Type, PAGE = "SWStyle::WeldmentDelete", "SWStyle::DeleteKeep"

    def make(self, obj, add, outputs):
        picked = [ref for ref, _tip in self.found(obj, lost=obj.Keep)]      # a body to delete that is gone is no fault
        if obj.Keep and picked:
            picked = [ref for ref, _tip in before(obj) if ref not in picked]
        outputs.update((ref, "") for ref in picked)


class WeldmentMove(_Member, multibody.MoveCopy):
    Type, PAGE = "SWStyle::WeldmentMove", "SWStyle::MoveCopy"

    def place(self, obj):
        """The move, in the document's coordinates."""
        home = _home(obj)
        return home.multiply(self.transform(obj)).multiply(home.inverse())

    def make(self, obj, add, outputs):
        picked = self.taken(obj)
        if picked:
            self.place(obj)         # says why there is none
        for ref, tip in picked:
            for n in range(1, max(1, obj.Copies) + 1 if obj.Copy else 2):
                moved = _made(obj, MovedMember, tip)
                moved.MovedBy, moved.Times = obj, n
                add(_copy_ref(ref, obj, n) if obj.Copy else ref, moved)

    def outside(self, obj):
        out = []
        for name in ("TranslateLinks", "RotateLinks", "MateLinks"):
            for text in getattr(obj, name):
                if "ref" not in json.loads(text):
                    out.append([x for x in bodyrefs.geometry(obj, text, "")[1:] if isinstance(x, App.Vector)])
        return out


class WeldmentCombine(_Member, multibody.Combine):
    Type, PAGE = "SWStyle::WeldmentCombine", "SWStyle::Combine"
    _last = None

    def solids(self, obj, inputs):
        """The bodies left, in order along the main member. Each of them asks: worked out once."""
        shapes = [o.Shape for o in inputs]
        if self._last is not None and self._last[0] == obj.Operation and len(self._last[1]) == len(shapes) and \
                all(a.isSame(b) for a, b in zip(self._last[1], shapes)):
            return self._last[2]
        solids = self.result(obj.Operation, shapes[0], shapes[1:])
        if wetrim.base_of(inputs[0]) is not None:
            start, end = wetrim.line_at(inputs[0])
            solids = sorted(solids, key=lambda s: round((s.CenterOfMass - start).dot(end - start), 6))
        self._last = obj.Operation, shapes, solids
        return solids

    def make(self, obj, add, outputs):
        self.made, self.note = 0, ""
        picked = self.taken(obj)
        if obj.Operation == "Subtract":
            main = self.taken(obj, [obj.MainBody] if obj.MainBody else [])
            picked = main + [p for p in picked if p[0] != obj.MainBody] if main else []
        if len(picked) < 2:
            return
        inputs = [tip for _ref, tip in picked]
        solids = self.solids(obj, inputs)
        outputs.update((ref, "") for ref, _tip in picked)
        for k, solid in enumerate(solids):
            # a body that was added keeps the name of the first member in it; else all are pieces of the main one
            ref = next((r for r, tip in picked if obj.Operation == "Add" and not outputs[r] and
                        solid.isInside(tip.Shape.Vertexes[0].Point, 1e-4, True)), picked[0][0])
            one = _made(obj, CombinedMember, dict(picked)[ref])
            one.CombinedBy, one.Inputs, one.Number = obj, inputs, k
            add(_copy_ref(ref, obj, k) if outputs[ref] else ref, one)


KINDS = {"DeleteKeep": WeldmentDelete, "MoveCopy": WeldmentMove, "Combine": WeldmentCombine}
BODY_TOOLS = tuple(KINDS.values())


def before(op):
    """[(ref, shape)] of all bodies of the weldment there are before the feature."""
    doc = op.Document
    found = ((ref, weplates.tip(doc, ref, op)) for ref in weplates.all_refs(doc, op))
    return [(ref, tip) for ref, tip in found if tip is not None]


def build(op):
    """Makes op's bodies from the members' shapes as the features before it left them."""
    doc = op.Document
    created, outputs, failed = [], {}, ""

    def add(ref, obj):
        created.append(obj)
        outputs[ref] = obj.Name
    op.Proxy.created = created
    try:
        op.Proxy.make(op, add, outputs)
        weplates.rest(op, created, outputs)
    except Exception as error:
        for o in reversed(created):
            doc.removeObject(o.Name)
        created, outputs, failed = [], {}, str(error)
    op.Created, op.Outputs = created, json.dumps(outputs)
    if op.Failed != failed:
        op.Failed = failed
    if App.GuiUp:
        for o in created:
            o.ViewObject.Visibility = False
    op.touch()


def name_of(doc, ref):
    """The body's name (Structural Member1[2]), also for one that a later feature took away."""
    name = weplates.name_of(doc, ref)
    if name is not None:
        return name
    member, k = wetrim.member_of(ref)
    sm = doc.getObject(member)
    if sm is None:
        return wetrim.MISSING
    pieces = [r for r in wetrim.refs_of(sm) if wetrim.member_of(r)[1] == k]
    n = pieces.index(ref) if ref in pieces else 0
    return "%s[%d]" % (sm.Label, k + 1) + ("[%d]" % (n + 1) if n else "")


# ---------------------------------------------------------------- what a move is given by
def _home(op):
    """Where the part that the first picked member was made on stands: a move is kept in its coordinates. For a gusset
    alone it is the weldment's first member."""
    from . import wemember
    picked = [tip for _ref, tip in op.Proxy.found(op, lost=False)]
    for tip in picked + [b for sm in wemember.structural_members(op.Document) for b in sm.Bodies if b is not None]:
        legs = wepick._legs(tip)
        if legs:
            return weplace.path_place(legs[0][0])
    return App.Placement()


def element(op, text):
    """The picked face, edge or vertex (JSON) as it is before op, in the coordinates of the members' part."""
    from . import weweld
    item, doc = json.loads(text), op.Document
    found = None
    if "ref" in item:
        body = wetrim.current_tip(doc, item["ref"], op)
        if body is None:
            raise RuntimeError(PICK_GONE)
        if item.get("vertex"):
            at = App.Vector(*wepick.now(item, body)["point"])
            found = min(body.Shape.Vertexes, key=lambda v: (v.Point - at).Length, default=None)
        elif item.get("edge"):
            found = weweld.resolve_edge(doc, item, [body])[2]
        else:
            found = weweld.resolve(doc, item, [body])[1]
    else:
        source = doc.getObject(item["obj"])
        if source is not None and bodyrefs.datum(source):
            found = _datum(source)
        elif source is not None:
            found = weplace.shape_of(source, item["sub"])
    if found is None or found.isNull():
        raise RuntimeError(PICK_GONE)
    return weplace.placed(found, _home(op).inverse())


def _datum(source):
    """A reference line, plane or point as a shape."""
    place = source.getGlobalPlacement()
    if bodyrefs._derived(source, bodyrefs.POINTS):
        return Part.Vertex(place.Base)
    if bodyrefs._derived(source, bodyrefs.LINES):
        way = App.Vector(1, 0, 0) if source.isDerivedFrom("App::Line") else App.Vector(0, 0, 1)
        return Part.makeLine(place.Base, place.multVec(way))
    face = Part.makePlane(2, 2, App.Vector(-1, -1, 0))
    face.Placement = place
    return face


def pick(op, holder, sub):
    """(what is stored for a pick (JSON), the member it is on or None). A click on a member as op or a later feature has
    it is the same place on the member before op."""
    from . import weweld
    doc, body = op.Document, holder
    ref = weplates.tip_ref(body)
    while ref is not None and wetrim.current_tip(doc, ref, op) is None:     # a copy that op made: its member
        body = getattr(body, "TrimmedBody", None)
        ref = weplates.tip_ref(body)
    if ref is None:
        return json.dumps({"obj": holder.Name, "sub": sub}), weplates.ref_of(holder, sub)
    tip = wetrim.current_tip(doc, ref, op)
    back = wetrim.moved(tip).multiply(wetrim.moved(holder).inverse())
    shape = weplace.placed(holder.Shape.getElement(sub), back)
    if shape.ShapeType == "Vertex":
        item = {"point": list(shape.Point), "vertex": True}
    elif shape.ShapeType == "Edge":
        item = weweld.on_edge(shape)
    else:
        item = weweld.on_face(shape)
    return json.dumps(wepick.keep(dict(item, kind="body", ref=ref), tip)), ref


# ---------------------------------------------------------------- the tree
class View(wecut.ViewProviderWeldmentCut):
    def getIcon(self):
        kind = getattr(getattr(getattr(self, "Object", None), "Proxy", None), "PAGE", "")
        return multibody._icon({"SWStyle::DeleteKeep": "delete", "SWStyle::MoveCopy": "move"}.get(kind, "combine"))

    def claimChildren(self):
        return []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        Gui.Control.showDialog(Page(vobj.Object, False))
        return True


# ---------------------------------------------------------------- the page
class Page(multibody.BodyOpPanel):
    """The page of the body tools, for members. The members are shown as the feature leaves them while it is open."""

    def __init__(self, obj, new):
        self.quick = False              # the shapes follow the numbers; what comes after them waits for OK
        super().__init__(obj, new)
        if not new and self.kind == "SWStyle::DeleteKeep":
            self._say_error(self._why_not())

    def _opened(self, obj):
        self.doc.openTransaction("Edit " + obj.Label)

    def _pieces(self):
        obj = self.obj()
        found = before(obj) if obj is not None else []
        self.refs = [ref for ref, _tip in found]
        return [tip.Shape for _ref, tip in found]

    def _names(self):
        return [name_of(self.doc, ref) for ref in self.refs]

    def _indices(self, texts, pieces):
        return [self.refs.index(t) if t in self.refs else None for t in texts]

    def _text(self, index, pieces):
        return self.refs[index]

    def _why_not(self):
        return getattr(self.obj(), "Failed", "")

    def _links(self, prop, picks):
        setattr(self.obj(), prop, [text for text, _sub in picks])

    def _link_name(self, link):
        return "pick" if link else ""

    def _foreign(self, picked, sub):
        holder = self._holder(picked, sub)
        if weplates.ref_of(holder, sub) is not None or not sub and not getattr(getattr(holder, "Shape", None), "Solids", None):
            return ""
        title = multibody.OPS[self.kind.split("::")[1]].TITLE
        if multibody.body_of(holder) is not None:
            from . import wemix
            if wemix.switch(self, picked, sub):
                return "One moment..."
            return "%s is a solid body of the part. %s takes either structural members or solid bodies, not both." % (
                holder.Label, title)
        return "%s is not a body of the weldment." % holder.Label

    def _holder(self, picked, sub):
        for part in sub.split(".")[:-1]:
            picked = self.doc.getObject(part) or picked
        return picked

    def _index_of(self, picked, sub, pieces, pos):
        obj, holder = self.obj(), self._holder(picked, sub)
        ref = weplates.ref_of(holder, sub)
        if ref is None:
            return None
        if hasattr(holder, "Inputs") and holder in obj.Created and pos is not None:
            # a click on the combined body: the member that was clicked
            at = Part.Vertex(App.Vector(*pos))
            near = min(holder.Inputs, key=lambda o: o.Shape.distToShape(at)[0])
            ref = next(r for r, tip in obj.Proxy.found(obj, lost=False) if tip is near)
        while ref not in self.refs:                     # a copy that this feature made
            holder = getattr(holder, "TrimmedBody", None)
            ref = weplates.tip_ref(holder)
            if ref is None:
                return None
        return self.refs.index(ref)

    def _read_pick(self, holder, name):
        obj = self.obj()
        words = "%s@%s" % (name, holder.Label) if name and not bodyrefs.datum(holder) else holder.Label
        text, ref = pick(obj, holder, "" if bodyrefs.datum(holder) else name)
        geo = bodyrefs.geometry(obj, text, "")
        body = self.refs.index(ref) if ref in obj.Bodies else None
        return (geo, geo[0] == "axis" and geo[3] == 0, words, [(text, "")]), body

    def centres(self):
        """The middles of the picked members before the move (the triad)."""
        obj = self.obj()
        home = _home(obj).inverse()
        return [home.multVec(tip.Shape.CenterOfMass) for _ref, tip in obj.Proxy.found(obj, lost=False)
                if not tip.Shape.isNull()]          # (the triad can ask while the members are being made)

    # -- changes --
    def _set(self, prop, value):
        obj = self.obj()
        if obj is not None:
            setattr(obj, prop, value)
            self._rebuild(numbers=prop not in ("Bodies", "MainBody", "Copy", "Copies", "Keep", "Operation"))

    def _rebuild(self, numbers=False):
        from . import wemember
        self._clear_preview()
        obj = self.obj()
        if obj is None:
            return
        if numbers and obj.Created and wetrim.chain(self.doc)[-1] is obj and self._moves(obj):
            self.quick = True
            for moved in obj.Created:
                moved.touch()
            werebuild.recompute(self.doc, list(obj.Created))
        else:
            self._finish()
        self._fill()

    def _moves(self, obj):
        try:
            obj.Proxy.place(obj)
            return True
        except Exception as _fw_err:
            _fw_log("webodies.py:moves", _fw_err)
            return False

    def _finish(self):
        from . import wemember
        self.quick = False
        wemember.refresh(self.doc)
        if self.kind == "SWStyle::Combine" and self.see_through.isChecked():
            self._set_see_through(True)         # the members were made again

    def _result(self):
        return Part.makeCompound([o.Shape for o in self.obj().Created])

    def accept(self):
        if self._nothing_picked() or not self._ready():
            return False
        if self.quick:
            self._finish()
        why = self._why_not()
        if why:
            self._say_error(why)
            return False
        self.doc.commitTransaction()
        self._leave()
        return True

    def reject(self):
        from . import asmincontext, wemember
        self._clear_preview()
        self._done()
        asmincontext.cancel(self.doc)
        wemember.after_cancel(self.doc)
        self._leave()
        return True

    def _leave(self):
        self._clear_preview()
        self._done()
        Gui.Control.closeDialog()
        try:
            Gui.ActiveDocument.resetEdit()
        except Exception as _fw_err:
            _fw_log("webodies.py:leave", _fw_err)


# ---------------------------------------------------------------- start
def _picked(doc):
    """(refs of the members selected in the view or the tree, whether something else with a solid is selected)."""
    refs, other = [], False
    for sel in Gui.Selection.getSelectionEx("*"):
        if sel.Object.Document is not doc:
            continue
        for sub in sel.SubElementNames or [""]:
            holder = sel.Object
            for part in sub.split(".")[:-1]:
                holder = doc.getObject(part) or holder
            ref = weplates.ref_of(holder, sub)
            if ref is None:
                other = other or bool(getattr(getattr(holder, "Shape", None), "Solids", None))
            elif ref not in refs and weplates.tip(doc, ref) is not None:
                refs.append(ref)
    return refs, other


def _surface_picked(doc):
    from . import surfdelkeep
    if not surfdelkeep.applies(doc):
        return False
    bodies = surfdelkeep.surface_bodies(doc)
    return any(sel.Object in bodies and weplates.ref_of(sel.Object) is None for sel in Gui.Selection.getSelectionEx("*"))


def takes(kind, doc):
    """True when the tool is meant for structural members: some are selected, or the part has no other bodies."""
    if doc is None or kind not in KINDS or not wecut.all_refs(doc):
        return False
    refs, other = _picked(doc)
    if kind == "Combine" and refs and other:
        return False                    # both kinds: the part's own Combine takes them (wemix)
    if kind == "DeleteKeep" and not refs and _surface_picked(doc):
        return False                    # its own page takes surface bodies (surfdelkeep)
    return bool(refs) or not other and not any(solid for body in multibody.bodies(doc) for solid in body.Shape.Solids)


def start(kind, doc):
    refs, other = _picked(doc)
    if Gui.Control.activeDialog():
        Gui.Control.closeDialog()
    Gui.Selection.clearSelection()
    cls = KINDS[kind]
    doc.openTransaction(cls.TITLE)
    try:
        obj = doc.addObject("App::FeaturePython", cls.__name__)
        cls(obj)
        View(obj.ViewObject)
        obj.Label = naming.next_label(doc, cls.TITLE)
        obj.Bodies = refs
        page = Page(obj, True)
        if refs:
            page._rebuild()
        if other:
            page._say_error("%s takes either structural members or solid bodies of the part, not both." % cls.TITLE)
        Gui.Control.showDialog(page)
    except BaseException:
        try:
            doc.abortTransaction()
        except Exception:
            pass
        raise
    return obj


def switch(panel, picked, sub):
    """A click on a member while the page of a solid body has nothing picked yet: the page for members takes its place."""
    if not panel.new or panel.obj().Bodies or panel.kind.split("::")[1] not in KINDS:
        return False
    for part in sub.split(".")[:-1]:
        picked = panel.doc.getObject(part) or picked
    if weplates.ref_of(picked, sub) is None:
        return False
    kind, doc, name = panel.kind.split("::")[1], panel.doc, picked.Name

    def again():
        Gui.Selection.clearSelection()
        Gui.Selection.addSelection(doc.Name, name, sub.split(".")[-1])
        start(kind, doc)
    panel.reject()
    QtCore.QTimer.singleShot(0, again)
    return True
