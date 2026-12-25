# SPDX-License-Identifier: LGPL-2.1-or-later
"""A cut of the part's own solid body goes through the weldment's bodies too, as in SOLIDWORKS: one cut, every body it
reaches, or the ones picked in its Feature Scope.

FreeCAD's Pocket, Hole, Groove... change the solid of their own Body and nothing else, so members, end caps and gussets in
the way stayed whole, without a message. Each such cut that was made after a member now has a hidden follower among the
weldment's features (WeldmentBodyCut), which takes the same tool from the weldment's bodies. It stands at its cut's place in
the order: a member that was made after the cut is not cut.

A cut in an older file goes on without, until it is edited.
"""
import json

import FreeCAD as App
import Part

from . import ownframe, weplace, weplates, werebuild, wetrim

KIND = "WeldmentBodyCut"
GROUP = "Cut"
_NEW = {}       # document name -> the names of the cuts made since it was opened


def _fw_log(site, err):
    try:
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        pass


def is_follower(obj):
    return type(getattr(obj, "Proxy", None)).__name__ == KIND


def follower(feature):
    """The weldment's part of a cut, or None."""
    if feature is None:
        return None
    return next((o for o in feature.Document.Objects if is_follower(o) and o.CutFeature is feature), None)


# ---------------------------------------------------------------- what the cut takes away
def _through(feature, tool, far):
    """FreeCAD's Through All ends behind the solid of its own Body: from there the tool goes on, as wide as it ends."""
    if isinstance(feature, Varied):
        from . import smcopies
        back = smcopies.put(tool, feature.place.inverse().toMatrix())
        return smcopies.put(_through(feature.cut, back, far), feature.place.toMatrix())
    if feature.TypeId == "PartDesign::Pocket":
        side = getattr(feature, "SideType", "One side")
        first = feature.Type == "ThroughAll"
        second = first and (side == "Symmetric" or getattr(feature, "Midplane", False))
        if side == "Two sides":
            second = getattr(feature, "Type2", "") == "ThroughAll"
    elif feature.TypeId == "PartDesign::Hole":
        first, second = feature.DepthType == "ThroughAll", False
    elif getattr(feature, "SWStyleKind", "") in ("LegacyHole", "SlotHole"):
        first, second = feature.ThroughAll, False
    else:
        return tool
    if not first and not second:
        return tool
    way = _normal(feature)
    start = way.dot(_start(feature))
    heights = [way.dot(v.Point) - start for v in tool.Vertexes]
    ways = [way, -way]
    if not (first and second):          # the end that is through is the far one, whichever way the cut is reversed
        ways = [way if max(heights) > -min(heights) else -way]
    more = []
    for w in ways:
        top = max(w.dot(v.Point) for v in tool.Vertexes)
        for face in tool.Faces:
            if face.Surface.TypeId == "Part::GeomPlane" and abs(w.dot(face.CenterOfMass) - top) < 1e-5 and \
                    face.normalAt(*face.Surface.parameter(face.CenterOfMass)).dot(w) > 0.0:
                more.append(face.extrude(w * far))
    return tool.fuse(more) if more else tool


def _sketch(feature):
    profile = getattr(feature, "Profile", None) or getattr(feature, "Positions", None)
    return profile[0] if isinstance(profile, tuple) else profile


def _start(feature):
    sketch = _sketch(feature)
    return sketch.Placement.Base if sketch is not None else App.Vector()


def _normal(feature):
    """The direction a Pocket or a Hole runs along, in its Body's coordinates."""
    way = getattr(feature, "Direction", None)
    if feature.TypeId == "PartDesign::Pocket" and way is not None and way.Length > 1e-9:
        return App.Vector(way).normalize()
    sketch = _sketch(feature)
    return sketch.Placement.Rotation.multVec(App.Vector(0, 0, 1)) if sketch is not None else App.Vector(0, 0, 1)


def _own(feature):
    """(the solid a cut takes away, as FreeCAD made it, in its Body's coordinates), None while it is suppressed, rolled
    back or fails."""
    if isinstance(feature, Varied):
        return feature.solid
    from . import multibody
    body = multibody.body_of(feature)
    if body is None or "Invalid" in feature.State or feature not in multibody._chain(body):
        return None
    shape = multibody._placed_tool(feature)
    if shape.isNull() or not shape.Solids:
        return None
    return shape if getattr(feature, "SWStyleKind", "") not in CLIPPED else _whole(feature)


def _whole(feature):
    """The whole solid that a Cavity or a Snap Hook Groove cuts with. They keep only what it took from the part's solid."""
    from . import fastening, insertfeatures
    key, kept = (feature.Document.Name, feature.Name), feature.AddSubShape
    if key not in _WHOLE or not _WHOLE[key][0].isSame(kept):        # (a new one each time the feature is built)
        with ownframe.reading(feature):
            _WHOLE[key] = kept, (insertfeatures.cavity_tool if feature.SWStyleKind == "Cavity"
                                 else fastening.groove_tool)(feature)
    return _WHOLE[key][1]


# FreeWorks' own cuts (SWStyleKind) that keep what they take away, as FreeCAD's do
OWN_CUTS = ("BoundaryCut", "Cut-Sweep", "Cut-Loft", "ThickenedCut", "LegacyHole", "SlotHole", "AdvancedHole", "HoleOptions",
            "Cavity", "SnapHookGroove", "CutwithSurface")
CLIPPED = ("Cavity", "SnapHookGroove")      # (_whole)
SURFACE = "CutwithSurface"                  # no solid of its own: what it takes away depends on the body (_beyond)
_WHOLE = {}         # (document, feature) -> (its AddSubShape, the whole solid)
_VARIED = {}        # (document, pattern) -> (its Shape, [Varied])


class Varied:
    """One copy of a cut in a pattern with Instances to Vary, with its own size and depth."""

    def __init__(self, pattern, number, cut, place, solid):
        self.Name = "%s:%d" % (pattern.Name, number)
        self.cut, self.place, self.solid = cut, place, solid


def _varied(pattern):
    """The copies of the cuts in a pattern with Instances to Vary. None when only the spacing varies: plain copies."""
    from . import patterns
    if not getattr(pattern, "VaryInstances", False):
        return None
    key, shape = (pattern.Document.Name, pattern.Name), pattern.Shape
    if key not in _VARIED or not _VARIED[key][0].isSame(shape):
        found = patterns.varied_cuts(pattern)
        _VARIED[key] = shape, found and [Varied(pattern, n, *copy) for n, copy in enumerate(found)]
    return _VARIED[key][1]


def _is_cut(feature):
    from . import multibody, wemix
    return feature.TypeId in multibody.CUT_TYPES or wemix.takes(feature) or getattr(feature, "SWStyleKind", "") in OWN_CUTS and \
        not _of_member(feature)


def _of_member(feature):
    """True for a Cavity whose Design Component is a body of the weldment. It cuts the part's solid only: cutting the other
    members makes every member anew, and the Cavity's pick would be lost."""
    return getattr(feature, "SWStyleKind", "") == "Cavity" and any(
        weplates.ref_of(o) is not None or weplates.is_holder(o) for o in feature.Tools or [])


def _seeds(copier):
    """{cut: [where it stands, as moves from its own place]} of the cuts that a pattern or a mirror of features copies."""
    from . import patterns, threadcopies
    if threadcopies._whole(copier) or getattr(copier, "Bodies", None):
        return {}
    out = {}
    for obj in list(getattr(copier, "Originals", None) or []) + list(getattr(copier, "Features", None) or []):
        if patterns.is_copier(obj):
            for cut, ways in _seeds(obj).items():
                out.setdefault(cut, []).extend(ways)
            for cut, way in _copied(obj):
                out.setdefault(cut, []).append(way)
        elif _is_cut(obj) and getattr(obj, "SWStyleKind", "") != SURFACE:
            out.setdefault(obj, []).append(App.Matrix())
    return out


def _ways(copier):
    from . import threadcopies
    return [m for _key, m in threadcopies._matrices(copier)]


def _copied(copier):
    """[(cut, its move)] of the copies that a pattern or a mirror makes."""
    varied = _varied(copier)
    if varied is not None:
        return [(copy, App.Matrix()) for copy in varied]
    return [(cut, m.multiply(way)) for cut, ways in _seeds(copier).items() for m in _ways(copier) for way in ways]


def _parts(feature):
    """[(cut, its move)] whose solids a cut, or a pattern or mirror of cuts, takes away."""
    from . import multibody, patterns
    if not patterns.is_copier(feature):
        return [(feature, App.Matrix())]
    body = multibody.body_of(feature)
    if body is None or "Invalid" in feature.State or feature not in multibody._chain(body):
        return []
    return _copied(feature)


def own_tool(feature, far):
    """What a cut takes away, in its Body's coordinates, or None. far: how much further than FreeCAD's a Through All goes."""
    from . import smcopies
    kept, out = {}, []
    for cut, way in _parts(feature):
        if cut.Name not in kept:
            shape = _own(cut)
            kept[cut.Name] = None if shape is None else _through(cut, shape, far)
        if kept[cut.Name] is not None:
            out.append(smcopies.put(kept[cut.Name], way))
    if len(out) < 2:
        return out[0] if out else None
    boxes = [s.BoundBox for s in out]
    apart = not any(boxes[i].intersect(boxes[j]) for i in range(len(out)) for j in range(i))
    return Part.makeCompound(out) if apart else out[0].fuse(out[1:])


def _looks(feature):
    """Points and numbers (vectors) that change when what the cut takes away changes."""
    from . import wemix
    if wemix.takes(feature):
        return wemix.looks(feature)
    if getattr(feature, "SWStyleKind", "") == SURFACE:
        return [] if _own(feature) is None else [_knife_looks(feature)]
    kept, out = {}, []
    for cut, way in _parts(feature):
        if cut.Name not in kept:
            shape = _own(cut)
            made = cut.cut if isinstance(cut, Varied) else cut
            ends = [ENDS.index(getattr(made, name, "")) if getattr(made, name, "") in ENDS else -1
                    for name in ("Type", "Type2", "DepthType")]
            kept[cut.Name] = None if shape is None else (
                [App.Vector(shape.Volume, shape.Area, len(shape.Faces)), App.Vector(*ends), App.Vector(
                    getattr(made, "ThroughAll", False), 0, 0)], [v.Point for v in shape.Vertexes])
        if kept[cut.Name] is not None:
            out.append((kept[cut.Name][0], [way.multVec(p) for p in kept[cut.Name][1]]))
    return out


def _knife_looks(feature):
    from . import directfeatures
    with ownframe.reading(feature):
        sheet, faces = directfeatures.knife_of(feature, feature.BaseFeature.Shape)
    surface = faces[0].Surface
    if len(faces) == 1 and isinstance(surface, Part.Plane):     # a plane has no end
        way = surface.Axis if faces[0].normalAt(0, 0).dot(surface.Axis) > 0 else surface.Axis * -1
        return [way, App.Vector(way.dot(surface.Position), feature.Flip, 0)], []
    return [App.Vector(sheet.Area, len(faces), feature.Flip), faces[0].normalAt(0, 0)], [v.Point for v in sheet.Vertexes]


def _beyond(op, shape):
    """What a Cut with Surface takes from a body, or None where the surface doesn't run right through it."""
    from . import directfeatures
    cut = op.CutFeature
    if cut is None or _own(cut) is None:
        return None
    place = weplace.place_of(cut)
    here = weplace.placed(shape, place.inverse())
    with ownframe.reading(cut):
        kept, removed = directfeatures.divided(cut, here)
    return weplace.placed(Part.makeCompound(removed), place) if kept and removed else None


ENDS = ("ThroughAll", "Dimension", "Length")
_TOOLS = {}         # (document, follower) -> (what it was made of, the tool)


def tool(op):
    """own_tool, in the document's coordinates."""
    from . import wecut
    if op.CutFeature is None:
        return None
    far, place = wecut._size(op), weplace.place_of(op.CutFeature)
    key, now = (op.Document.Name, op.Name), repr((round(far, 6), place.toMatrix().A, _looks(op.CutFeature)))
    kept = _TOOLS.get(key)
    if kept is None or kept[0] != now:
        shape = own_tool(op.CutFeature, far)
        kept = _TOOLS[key] = now, None if shape is None else weplace.placed(shape, place)
    return kept[1]


# ---------------------------------------------------------------- the weldment's feature
class WeldmentBodyCut:
    def __init__(self, obj):
        add = obj.addProperty
        add("App::PropertyLinkHidden", "CutFeature", GROUP, "The cut of the part's own body")
        add("App::PropertyBool", "ScopeAll", "Feature Scope", "All bodies")
        add("App::PropertyBool", "AutoSelect", "Feature Scope", "Auto-select: every body the cut reaches")
        add("App::PropertyString", "Scope", "Feature Scope", "The bodies picked (JSON)")
        add("App::PropertyBool", "Pieces", "Feature Scope", "Each piece that the cut leaves of a body is a body")
        add("App::PropertyString", "Numbers", GROUP, "Where along its member each piece was (JSON)")
        add("App::PropertyLinkList", "Created", GROUP, "Objects made by this feature")
        add("App::PropertyString", "Outputs", GROUP, "Newest shape of each cut body (JSON)")
        for name in obj.PropertiesList:
            if obj.getGroupOfProperty(name) in (GROUP, "Feature Scope"):
                obj.setEditorMode(name, 2)
        obj.ScopeAll = obj.AutoSelect = obj.Pieces = True
        obj.Scope, obj.Outputs = "[]", "{}"
        obj.Proxy = self

    def tool(self, obj, shape):
        """The solid that is taken from shape."""
        return _beyond(obj, shape) if getattr(obj.CutFeature, "SWStyleKind", "") == SURFACE else tool(obj)

    def needs(self, obj):
        """The bodies picked for it."""
        return [] if obj.ScopeAll or obj.AutoSelect else json.loads(obj.Scope or "[]")

    def outside(self, obj):
        """What the cut looks like (werebuild: the weldment is built again when it changes)."""
        if obj.CutFeature is None:
            return []
        move = werebuild._still(obj.Document).multiply(weplace.place_of(obj.CutFeature))
        if _picked_elsewhere(obj.CutFeature):
            return []
        return [numbers + [move.multVec(p) for p in points] for numbers, points in _looks(obj.CutFeature)]

    def execute(self, obj):
        pass

    def dumps(self):
        return None

    def loads(self, state):
        return None


class ViewProviderBodyCut:
    """Not in the tree: the row is the cut's own."""
    def __init__(self, vobj):
        vobj.Proxy = self
        vobj.ShowInTree = False

    def attach(self, vobj):
        self.Object = vobj.Object

    def dumps(self):
        return None

    def loads(self, state):
        return None


def _picked_elsewhere(cut):
    """True for a swept or lofted cut, a pattern or a mirror with solid bodies picked in the Feature Scope of its own page,
    which doesn't list the weldment's."""
    from . import multibody, patterns
    if getattr(cut, "Scope", "") == "Selected bodies":
        return not cut.AutoSelect
    if not patterns.is_copier(cut):
        return False
    everything, auto, _picked = multibody.scope_of(cut)
    return not everything and not auto


def refs(op):
    """The weldment's bodies made before the cut."""
    if op.CutFeature is None or _picked_elsewhere(op.CutFeature) or _of_member(op.CutFeature):
        return []
    doc, before = op.Document, op.CutFeature.ID
    return [r for r in weplates.all_refs(doc, op) if doc.getObject(wetrim.member_of(r)[0]).ID < before]


def build(op):
    from . import wecut, wemix
    if op.CutFeature is not None and wemix.takes(op.CutFeature):
        there = refs(op)                # a Combine uses its members up
        op.Created, op.Outputs = [], json.dumps({r: "" for r in wemix.used(op.CutFeature) if r in there})
        op.touch()
        return
    picked = json.loads(op.Scope or "[]")
    found = refs(op)
    if not op.ScopeAll and not op.AutoSelect:
        found = [r for r in picked if r in found]
    try:
        cutter = (lambda shape: _beyond(op, shape)) if getattr(op.CutFeature, "SWStyleKind", "") == SURFACE else tool(op)
    except Exception as error:
        _fw_log("webodycut.py:build", error)
        cutter = None
    wecut.cut_bodies(op, cutter, found)


# ---------------------------------------------------------------- which cuts have one
def made(obj):
    """An object was made (weplace's observer), not read from a file."""
    if not obj.Document.Restoring:
        _NEW.setdefault(obj.Document.Name, set()).add(obj.Name)


def closed(name):
    _NEW.pop(name, None)
    for cache in (_TOOLS, _WHOLE, _VARIED):
        for key in [k for k in cache if k[0] == name]:
            del cache[key]


def _cuts(doc):
    from . import multibody
    return [f for body in multibody.bodies(doc) for f in body.Group if _is_cut(f) or _copies(f)]


def _copies(feature):
    """True for a pattern or a mirror of cuts that go through the weldment themselves."""
    from . import patterns
    return patterns.is_copier(feature) and any(
        follower(cut.cut if isinstance(cut, Varied) else cut) is not None for cut in _seeds(feature))


def _editing(doc):
    """The feature whose page is open. None once Cancel has taken the page's changes back: a cut in an older file then goes
    on without, as before."""
    if not App.GuiUp or not doc.HasPendingTransaction:
        return None
    import FreeCADGui as Gui
    from . import editobj
    gui = Gui.getDocument(doc.Name)
    edit = gui.getInEdit() if gui is not None else None
    return editobj.of(edit) if edit is not None else None


def missing(doc):
    """The cuts that need a follower, and the followers whose cut is gone."""
    from . import wemember
    members = wemember.structural_members(doc)
    gone = [o for o in doc.Objects if is_follower(o) and o.CutFeature is None]
    if not members:
        return [], gone
    first, new, now = min(o.ID for o in members), _NEW.get(doc.Name, ()), _editing(doc)
    have = {o.CutFeature.Name for o in doc.Objects if is_follower(o) and o.CutFeature is not None}
    return [f for f in _cuts(doc) if f.ID > first and f.Name not in have and (f.Name in new or f is now)], gone


def follow(doc, cuts, gone):
    for op in gone:
        made = list(op.Created)
        doc.removeObject(op.Name)
        for o in reversed(made):
            if doc.getObject(o.Name) is not None:
                doc.removeObject(o.Name)
    for feature in cuts:
        op = doc.addObject("App::FeaturePython", KIND)
        WeldmentBodyCut(op)
        if App.GuiUp:
            ViewProviderBodyCut(op.ViewObject)
        op.CutFeature = feature
        op.Label = feature.Label + " (weldment)"


# ---------------------------------------------------------------- Feature Scope on the cut's page
def choices(feature):
    """[(reference, name, picked)] of the weldment's bodies that a cut may reach."""
    from . import webodies
    from . import wemix
    op = follower(feature)
    if op is None or wemix.takes(feature):
        return []
    doc, picked = feature.Document, json.loads(op.Scope or "[]")
    there = [r for r in refs(op) if weplates.tip(doc, r, op) is not None]
    return [(r, webodies.name_of(doc, r), r in picked) for r in there] + [
        (r, wetrim.MISSING, True) for r in picked if r not in there]


def rows(doc, feature=None):
    """choices, also for a cut that is not made yet: every body of the weldment, none picked."""
    from . import webodies, wemember
    if feature is not None:
        return choices(feature)
    if not wemember.structural_members(doc):
        return []
    return [(r, webodies.name_of(doc, r), False) for r in weplates.all_refs(doc) if weplates.tip(doc, r) is not None]


def set_scope(feature, everything, auto, picked):
    from . import wemember
    op = follower(feature)
    if op is None:
        return
    text = json.dumps(picked)
    if (op.ScopeAll, op.AutoSelect, op.Scope) != (everything, auto, text):
        op.ScopeAll, op.AutoSelect, op.Scope = everything, auto, text
        wemember.refresh(feature.Document)


def clicked(feature, doc, obj, sub):
    """The reference of the weldment's body that was clicked while the page of a cut is open, or None."""
    body = App.getDocument(doc).getObject(obj)
    ref = weplates.ref_of(body, sub) if follower(feature) is not None else None
    return ref if ref in [row[0] for row in choices(feature)] else None
