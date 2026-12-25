# SPDX-License-Identifier: LGPL-2.1-or-later
"""End conditions and draft of a weldment's Extruded Cut (wecut), one set for each direction.

Blind, Through All, Through All - Both and Mid Plane are measured from where the cut starts. Up To Next ends where
the whole profile comes out of the first material it meets. Up To Vertex, Up To Surface, Offset From Surface and
Up To Body end at what was picked. All depths are square to the sketch, also with a Direction of Extrusion. A pick on a member is kept by the
member and the place on it, because the shapes the weldment features make are replaced at each rebuild;
any other pick is a link.
"""
import json
import math

import FreeCAD as App
import Part
from PySide import QtCore, QtWidgets

from . import outline2d, smlive, wepick, weplace

V = App.Vector
TOL = 1e-6
PICKED = {"Up To Vertex": "Vertex", "Up To Surface": "Face", "Offset From Surface": "Face", "Up To Body": "Body"}
NEXT = "Up To Next"
ENDS = ("Blind", "Through All", "Through All - Both", NEXT, "Up To Vertex", "Up To Surface", "Offset From Surface",
        "Up To Body", "Mid Plane")
ENDS2 = ("Blind", "Through All", NEXT, "Up To Vertex", "Up To Surface", "Offset From Surface", "Up To Body")
# where a pick is kept: the link, and the same on a structural member (JSON)
KEPT = {"": ("UpTo", "UpToMember"), "2": ("UpTo2", "UpToMember2"), "From": ("FromRef", "FromMember"),
        "Direction": ("DirectionRef", "DirectionMember")}
ONE_WAY = ("Through All - Both", "Mid Plane")       # these take both sides: no Direction 2
WANTED = {"Vertex": "Select a vertex for the end of the cut.", "Face": "Select a face or a plane for the end of the cut.",
          "Body": "Select a body for the end of the cut.", "Edge": "Select a line, an edge or a face for the direction.",
          "StartFace": "Select a face or a plane for the start of the cut.",
          "StartVertex": "Select a vertex for the start of the cut."}


def _fw_log(site, err):
    try:
        __import__("FreeCAD").Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def add_props(obj, group):
    """The properties of both directions (cuts saved before them get them when edited)."""
    if "DraftAngle2" in obj.PropertiesList:
        return
    add = obj.addProperty
    for s, d in (("", "Direction 1"), ("2", "Direction 2")):
        add("App::PropertyLinkSub", "UpTo" + s, group, d + ": the vertex, face, plane or body the cut goes up to")
        add("App::PropertyString", "UpToMember" + s, group, d + ": the same on a structural member (JSON)")
        add("App::PropertyLength", "SurfaceOffset" + s, group, d + ": Offset From Surface distance")
        add("App::PropertyBool", "ReverseOffset" + s, group, d + ": offset past the face instead of short of it")
        add("App::PropertyBool", "TranslateSurface" + s, group, d + ": move the face along the cut's direction")
        add("App::PropertyBool", "Draft" + s, group, d + ": draft on")
        add("App::PropertyBool", "DraftOutward" + s, group, d + ": the cut gets wider away from the sketch")
        add("App::PropertyAngle", "DraftAngle" + s, group, d + ": draft angle")
        obj.setEditorMode("UpToMember" + s, 2)
        setattr(obj, "SurfaceOffset" + s, 10.0)
        setattr(obj, "DraftAngle" + s, 1.0)


# ---------------------------------------------------------------- what was picked
def set_reference(wc, s, obj, sub, at=None):
    """Keeps the picked element of obj."""
    from . import weplates
    ref = weplates.tip_ref(obj)
    link, member = KEPT[s]
    if ref is None:
        setattr(wc, member, "")
        setattr(wc, link, (obj, [sub or ""]))
        return
    item = {"ref": ref}
    if sub:
        e = obj.Shape.getElement(sub)
        p = e.Point if e.ShapeType == "Vertex" else e.CenterOfMass
        item.update(kind=e.ShapeType, point=[p.x, p.y, p.z])
        if e.ShapeType == "Face":
            item["surface"] = e.Surface.TypeId
            if e.Surface.TypeId == "Part::GeomPlane":
                n = e.normalAt(0, 0)
                item["normal"] = [n.x, n.y, n.z]
        elif e.ShapeType == "Edge":
            n = e.tangentAt(e.FirstParameter)
            item["normal"] = [n.x, n.y, n.z]
    setattr(wc, link, None)
    setattr(wc, member, json.dumps(wepick.keep(item, obj) if sub else item))


def clear_reference(wc, s):
    link, member = KEPT[s]
    setattr(wc, link, None)
    setattr(wc, member, "")


def _item(wc, s):
    try:
        return json.loads(getattr(wc, KEPT[s][1], "") or "null")
    except Exception:
        return None


def has_reference(wc, s):
    link = getattr(wc, KEPT[s][0], None)
    return bool(_item(wc, s)) or bool(link and link[0] is not None)


def reference_text(wc, s):
    from . import wetrim
    item = _item(wc, s)
    if item:
        name = wetrim.label_of(wc.Document, item["ref"])
        return name if not item.get("kind") else "%s<%s>" % (item["kind"], name)
    link = getattr(wc, KEPT[s][0], None)
    if not link or link[0] is None:
        return ""
    sub = next((x for x in link[1] or [] if x), "")
    return "%s<%s>" % (sub.rstrip("0123456789"), link[0].Label) if sub else link[0].Label


def _element(shape, item):
    """The vertex or face of the member's shape the item stands for: the nearest one of its kind."""
    p = V(*item["point"])
    if item["kind"] == "Vertex":
        return min(shape.Vertexes, key=lambda v: (v.Point - p).Length)
    n = V(*item["normal"]) if item.get("normal") else None
    if item["kind"] == "Edge":
        edges = [e for e in shape.Edges if not e.Degenerated and e.Curve.TypeId == "Part::GeomLine"
                 and e.tangentAt(e.FirstParameter).cross(n).Length < 1e-6]
        if not edges:
            raise RuntimeError("The edge of the cut's direction is gone. Select another one.")
        return min(edges, key=lambda e: (e.CenterOfMass - p).Length)

    def far(f):
        off = (f.CenterOfMass - p).Length
        return off + 1000 * abs((f.CenterOfMass - p).dot(n)) if n is not None else off
    faces = [f for f in (shape.Faces if n is None else wepick.facing(shape.Faces, n))
             if f.Surface.TypeId == item.get("surface")]
    if not faces:
        raise RuntimeError("The face the cut goes up to is gone. Select another one.")
    return min(faces, key=far)


def needed(wc):
    """The picks on members that the cut uses for its start, its ends and its direction (JSON)."""
    kinds = {"": wc.EndCondition, "2": wc.EndCondition2 if getattr(wc, "Direction2", False) else ""}
    used = [s for s, end in kinds.items() if end in PICKED]
    used += ["From"] if getattr(wc, "From", "") in ("Surface/Face/Plane", "Vertex") else []
    return [getattr(wc, KEPT[s][1], "") for s in used + ["Direction"]]


def reference(wc, s, kind):
    """The picked vertex, face or body as a shape in the document's coordinates."""
    from . import smedgegeom, wetrim
    item = _item(wc, s)
    if item:
        tip = wetrim.current_tip(wc.Document, item["ref"], wc)
        if tip is None or tip.Shape.isNull():
            raise RuntimeError("The member the cut goes up to is gone. Select another one.")
        return tip.Shape if not item.get("kind") else _element(tip.Shape, wepick.now(item, tip))
    link = getattr(wc, KEPT[s][0], None)
    if not link or link[0] is None:
        raise RuntimeError(WANTED[kind])
    return weplace.placed(smedgegeom.reference(wc.Profile, link), weplace.source_place(wc.Profile))


# ---------------------------------------------------------------- the solid of one direction
def height(at, d, shape, exact=False):
    """How far shape reaches from the start of the cut on d's side, square to the sketch. at is the sketch's
    placement in the document, moved to where the cut starts."""
    s = shape.copy()
    s.Placement = at.inverse() * s.Placement
    up = at.Rotation.multVec(V(0, 0, 1)).dot(d) > 0
    box = s.optimalBoundingBox(False, False) if exact else s.BoundBox
    return box.ZMax if up else -box.ZMin


def _leaning(wire, out, length, slope):
    """The solid between a wire and the same wire further on, moved out by slope for each unit of length."""
    if abs(slope) < 1e-12:
        return Part.Face(wire).extrude(out * length)

    def end(x):
        try:
            w = outline2d.moved(wire, slope * x)
            return w if len(w.Edges) == len(wire.Edges) else None
        except Exception:
            return None
    far = end(length)
    if far is None:
        # the walls meet before the end: the cut stops where they do
        low, high = 0.0, length
        for _k in range(40):
            mid = (low + high) / 2
            low, high = (mid, high) if end(mid) is not None else (low, mid)
        length = low * (1 - 1e-5)
        far = end(length)
        if far is None or Part.Face(far).Area > 1e-3 * Part.Face(wire).Area:
            raise RuntimeError("The draft angle is too large for this profile and depth.")
    far.translate(out * length)
    solid = Part.makeLoft([wire, far], True, True)
    if all(e.Curve.TypeId == "Part::GeomLine" for e in wire.Edges):
        # a loft between straight edges has spline sides: gussets, end caps and trims need planes there
        sides = [[v.Point for v in f.OuterWire.OrderedVertexes] for f in solid.Faces]
        shell = Part.makeShell([Part.Face(Part.makePolygon(p + p[:1])) for p in sides])
        shell.sewShape()
        from . import safesolid
        solid = safesolid.solid(shell)
        solid.fix(1e-7, 1e-7, 1e-7)
    if not solid.isValid():
        raise RuntimeError("The draft angle is too large for this profile and depth.")
    return solid if solid.Volume > 0 else solid.reversed()


def prism(face, d, length, angle=0.0):
    """The profile taken length along d, its walls leaning by angle: out for a positive one."""
    if abs(angle) < 1e-9:
        return face.extrude(d * length)
    if any(f.Surface.TypeId != "Part::GeomPlane" for f in face.Faces):
        raise RuntimeError("A cut that starts on a round face cannot have a draft.")
    slope = math.tan(math.radians(angle))       # outward, for each unit of length
    whole = None
    for f in face.Faces:
        solid = _leaning(f.OuterWire, d, length, slope)
        for w in f.Wires:
            if not w.isSame(f.OuterWire):
                solid = solid.cut(_leaning(w, d, length, -slope))
        whole = solid if whole is None else whole.fuse(solid)
    return whole


def _near(pieces, face):
    """The part of the pieces that starts at the profile."""
    touching = [s for s in pieces if s.distToShape(face)[0] < 1e-6]
    if not touching:
        return None
    return touching[0] if len(touching) == 1 else Part.makeCompound(touching)


def _whole_surface(face, size):
    """A round face carried on all round and along, so that the profile need not lie within it."""
    surf = face.Surface
    try:
        if surf.TypeId == "Part::GeomCylinder":
            return Part.makeCylinder(surf.Radius, 2 * size, surf.Center - surf.Axis * size, surf.Axis).Faces[0]
        if surf.TypeId == "Part::GeomSphere":
            return Part.makeSphere(surf.Radius, surf.Center).Faces[0]
    except Exception as _fw_err:
        _fw_log("wecutends.py:whole surface", _fw_err)
    return face


def _cutters(face, d, offset, translate, size):
    """What ends the prism: a list of shapes, the one that ends it shortest being Offset's short side."""
    if face.Surface.TypeId == "Part::GeomPlane":
        n = face.normalAt(0, 0)
        c = n.dot(d)
        if abs(c) < 1e-6:
            raise RuntimeError("The face runs along the cut's direction, so the cut cannot end there.")
        n = n if c > 0 else -n
        p = face.Surface.Position - (V(d).normalize() if translate else n) * offset
        x = n.cross(V(1, 0, 0) if abs(n.x) < 0.9 else V(0, 1, 0)).normalize()
        y = n.cross(x)
        a = p - (x + y) * size
        square = Part.Face(Part.makePolygon([a, a + x * 2 * size, a + (x + y) * 2 * size, a + y * 2 * size, a]))
        return [square.extrude(n * 2 * size)]
    whole = _whole_surface(face, size)
    if abs(offset) < 1e-9:
        return [whole]
    if translate:
        return [whole.translated(V(d).normalize() * -offset)]
    return [whole.makeOffsetShape(k * abs(offset), 1e-4) for k in (1, -1)]


def _split(solid, cutter, face, reach):
    """The part of solid between the profile and the cutter; None when the cutter does not end all of it.
    reach(shape) is how far a shape goes from the sketch."""
    if cutter.Solids:
        parts = solid.cut(cutter).Solids
    else:
        from BOPTools import SplitAPI
        parts = SplitAPI.slice(solid, [cutter], "Split").Solids
    near = _near(parts, face)
    return near if near is not None and reach(near) < reach(solid) - TOL else None


def next_depth(at, d, face, angle, solids, size):
    """Up To Next: how far on the whole profile is out of the first material it meets."""
    path = prism(face, d, size, angle)
    spans = []
    for shape in solids:
        if not path.BoundBox.intersect(shape.BoundBox):
            continue
        for piece in path.common(shape).Solids:
            if piece.Volume > TOL:
                spans.append((-height(at, -d, piece, True), height(at, d, piece, True)))
    end = None
    for low, high in sorted(spans):
        if end is not None and low > end - TOL:
            break
        end = high if end is None else max(end, high)
    if end is None or end < TOL:
        raise RuntimeError("The cut does not reach any body.")
    return end


def _up_to(wc, s, face, d, end, angle, size, at):
    ref = reference(wc, s, PICKED[end])
    if end == "Up To Vertex":
        n = at.Rotation.multVec(V(0, 0, 1))
        length = (ref.Point - at.Base).dot(n if n.dot(d) > 0 else -n)
        if length < TOL:
            raise RuntimeError("The vertex is behind the sketch. Reverse the direction or select another one.")
        return prism(face, d, length, angle)
    beyond = False
    if end == "Up To Body":
        if not ref.Solids:
            raise RuntimeError(WANTED["Body"])
        cutters = [ref]
    else:
        if not ref.Faces:
            raise RuntimeError(WANTED["Face"])
        offset = float(getattr(wc, "SurfaceOffset" + s)) if end == "Offset From Surface" else 0.0
        beyond = bool(getattr(wc, "ReverseOffset" + s))
        cutters = _cutters(ref.Faces[0], d, -offset if beyond else offset,
                           bool(getattr(wc, "TranslateSurface" + s)), size)
    missed = "The cut does not meet the %s. Reverse the direction or select another one." % (
        "body" if end == "Up To Body" else "face")

    def reach(shape):
        return height(at, d, shape, True)
    straight = face.extrude(d * size)
    found = [(near, cutter) for cutter in cutters for near in [_split(straight, cutter, face, reach)]
             if near is not None and near.Volume > TOL]
    if not found:
        raise RuntimeError(missed)
    near, cutter = (max if beyond else min)(found, key=lambda f: f[0].Volume)
    if abs(angle) < 1e-9:
        return near
    near = _split(prism(face, d, reach(near) * 1.5 + 1.0, angle), cutter, face, reach)
    if near is None:
        raise RuntimeError(missed)
    return near


def lean(wc, s):
    """The draft of one direction in degrees, outward for a positive one."""
    if not getattr(wc, "Draft" + s, False):
        return 0.0
    return float(getattr(wc, "DraftAngle" + s)) * (1 if getattr(wc, "DraftOutward" + s) else -1)


def solid(wc, s, face, d, size, reach, at):
    """What one direction takes away. d is the cut's direction, as long as it takes to rise by 1 mm from the sketch.
    reach(d) is how far the members go from the start of the cut on d's side."""
    end = getattr(wc, "EndCondition" + s)
    depth = max(float(getattr(wc, "Depth" + s)), TOL)
    angle = lean(wc, s)
    if end == "Blind":
        return prism(face, d, depth, angle)
    if end == NEXT:
        depth = float(getattr(wc, "NextDepth" + s))     # worked out when the members were rebuilt (wecut.build)
        if depth < TOL:
            raise RuntimeError("The cut does not reach any body.")
        return prism(face, d, depth, angle)
    if end in PICKED:
        return _up_to(wc, s, face, d, end, angle, size, at)
    ways = [d] if end == "Through All" else [d, -d]
    if end == "Mid Plane":
        parts = [prism(face, w, depth / 2, angle) for w in ways]
    elif abs(angle) < 1e-9:
        parts = [face.extrude(w * size) for w in ways]
    else:
        # a side without members takes nothing there, and the other direction still cuts
        parts = [prism(face, w, max(reach(w), 0.0) + 1.0, angle) for w in ways]
    return parts[0] if len(parts) == 1 else parts[0].fuse(parts[1])


# ---------------------------------------------------------------- the rows of one direction
class Rows:
    """End condition, what it goes up to, distances and draft of one direction, in form."""

    def __init__(self, panel, form, box, s, ends):
        self.panel, self.obj, self.s = panel, panel.obj, s
        self.form = form
        self.end = QtWidgets.QComboBox(box)
        self.end.addItems(ends)
        self.end.setCurrentText(getattr(self.obj, "EndCondition" + s))
        self.end.setToolTip("End Condition")
        self.ref = QtWidgets.QListWidget(box)
        self.ref.setMaximumHeight(28)
        self.keys = ListKeys(self.ref, self._focus, self._delete)
        self.depth = self._spin(box, getattr(self.obj, "Depth" + s), 0.001, " mm")
        self.offset = self._spin(box, getattr(self.obj, "SurfaceOffset" + s), 0.0, " mm")
        self.reverse_offset = self._check(box, "Reverse offset", "ReverseOffset",
                                          "Offset past the face instead of short of it")
        self.translate = self._check(box, "Translate surface", "TranslateSurface",
                                     "The end is the face moved along the cut's direction (off: the face offset "
                                     "along its own normal)")
        self.draft = self._check(box, "Draft", "Draft", "Draft On/Off")
        self.angle = self._spin(box, getattr(self.obj, "DraftAngle" + s), 0.01, "°", 89.0)
        self.outward = self._check(box, "Draft outward", "DraftOutward", "The cut gets wider away from the sketch")
        for w, name in ((self.end, "End"), (self.ref, "Reference"), (self.depth, "Depth"), (self.offset, "Offset"),
                        (self.reverse_offset, "ReverseOffset"), (self.translate, "Translate"), (self.draft, "Draft"),
                        (self.angle, "DraftAngle"), (self.outward, "DraftOutward")):
            w.setObjectName("SWWECut" + name + s)
        self._fill()

    def _spin(self, box, value, low, suffix, high=1e6):
        w = QtWidgets.QDoubleSpinBox(box)
        w.setRange(low, high)
        w.setDecimals(10)       # the value keeps its own digits (3.175 mm); the page shows the part's decimals (pmlength)
        w.setSuffix(suffix)
        w.setValue(float(value))
        return w

    def _check(self, box, text, prop, tip):
        w = QtWidgets.QCheckBox(text, box)
        w.setChecked(bool(getattr(self.obj, prop + self.s)))
        w.setToolTip(tip)
        return w

    def add_rows(self):
        """The rows below the end condition (Reverse Direction may come between them)."""
        for row in ((self.ref,), ("Depth:", self.depth), ("Offset:", self.offset), (self.reverse_offset,),
                    (self.translate,)):
            self.form.addRow(*row)

    def add_draft(self):
        for row in ((self.draft,), ("Angle:", self.angle), (self.outward,)):
            self.form.addRow(*row)

    def connect(self):
        self.end.currentIndexChanged.connect(self._end_changed)
        for w in (self.depth, self.offset, self.angle):
            w.valueChanged.connect(self.panel._changed)
        for w in (self.reverse_offset, self.translate, self.draft, self.outward):
            w.toggled.connect(self.panel._changed)

    def wants(self):
        """Vertex, Face or Body when this end condition needs a pick, else None."""
        return PICKED.get(self.end.currentText())

    def _fill(self):
        self.ref.clear()
        text = reference_text(self.obj, self.s)
        if text:
            self.ref.addItem(text)

    def _kind(self):
        item = _item(self.obj, self.s)
        if item:
            return item.get("kind") or "Body"
        link = getattr(self.obj, KEPT[self.s][0])
        if not link or link[0] is None:
            return None
        sub = next((x for x in link[1] or [] if x), "")
        return sub.rstrip("0123456789") if sub else "Face" if _is_plane(link[0]) else "Body"

    def _end_changed(self, *args):
        """A reference of another kind goes (a face when the cut now ends at a vertex)."""
        if not self.panel.busy and self.wants() and self._kind() not in (None, self.wants()):
            clear_reference(self.obj, self.s)
            self._fill()
        self.panel.active = self if self.wants() else None
        self.panel._changed()

    def show(self, on=True):
        end = self.end.currentText()
        pick = self.wants() is not None
        self.ref.setToolTip({"Vertex": "Vertex", "Face": "Face/Plane", "Body": "Solid/Surface Body"}
                            .get(self.wants(), "") + ". Pick it in the view; Delete removes it.")
        for w, want in ((self.end, True), (self.ref, pick), (self.depth, end in ("Blind", "Mid Plane")),
                        (self.offset, end == "Offset From Surface"), (self.reverse_offset, end == "Offset From Surface"),
                        (self.translate, end == "Offset From Surface"), (self.draft, True),
                        (self.angle, self.draft.isChecked()), (self.outward, self.draft.isChecked())):
            smlive.row(w, on and want)

    def write(self):
        obj, s = self.obj, self.s
        for prop, value in (("EndCondition", self.end.currentText()), ("Depth", self.depth.value()),
                            ("SurfaceOffset", self.offset.value()), ("ReverseOffset", self.reverse_offset.isChecked()),
                            ("TranslateSurface", self.translate.isChecked()), ("Draft", self.draft.isChecked()),
                            ("DraftAngle", self.angle.value()), ("DraftOutward", self.outward.isChecked())):
            setattr(obj, prop + s, value)

    def take(self, picked, sub):
        """A pick in the view: True when it is the end of this direction."""
        want = self.wants()
        if want is None:
            return False
        if want == "Body":
            shape = getattr(picked, "Shape", None)
            if shape is None or not shape.Solids:
                return False
            sub = ""
        elif not (sub.startswith(want) or want == "Face" and not sub and _is_plane(picked)):
            return False
        set_reference(self.obj, self.s, picked, sub)
        self._fill()
        return True

    def _focus(self):
        self.panel.active = self

    def _delete(self):
        clear_reference(self.obj, self.s)
        self._fill()
        self.panel._changed()


class ListKeys(QtCore.QObject):
    """A selection box: focus() when it is clicked, delete() for Delete or Backspace in it."""

    def __init__(self, box, focus, delete):
        super().__init__(box)
        self.focus, self.delete = focus, delete
        box.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QtCore.QEvent.FocusIn:
            self.focus()
        elif event.type() == QtCore.QEvent.KeyPress and event.key() in (QtCore.Qt.Key_Delete, QtCore.Qt.Key_Backspace):
            self.delete()
            return True
        return False


def _is_plane(obj):
    return obj.TypeId in ("App::Plane", "PartDesign::Plane")
