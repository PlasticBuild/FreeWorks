# SPDX-License-Identifier: LGPL-2.1-or-later
"""Indent: the wall follows the tool body on one side of the target body.

The Indent made before cut the tool out of the target and put a wall round the place where they overlap, no
further than the thickness: a tool that goes right through a thin plate left a hole with a low collar on both sides.
Now the tool, grown by the clearance and the thickness, is divided by the target body into the parts on its sides.
The parts on the chosen side become the wall, and the tool grown by the clearance is taken out of both.

The chosen side: Keep Selections is the side on which the tool body was clicked, Remove Selections the other one. A
side face of the tool can stand on both sides, so the place of the click is kept with the pick (RegionPoints, as a
place on that face: it goes along when the tool is moved). A tool picked as a whole (in the tree) goes in from
the side where most of it is, and the wall is on the other. The side is found out once and kept (RegionSides): a later
change of size or place does not take the wall to the other side.

An Indent saved before (without SideRule) keeps its shape until its page is opened.

Switches (Mod/FreeWorks, default on): IndentFollowsTool, IndentSharpCorners.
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
import Part

from . import bodynames, bodyrefs, bodyspeed, offsetjoin, ownframe
from . import simplefeature as sf

ANY = App.Vector(0, 0, -1)          # a pick without a place: the whole face, in RegionPoints
APART = "The tool body does not touch the target body. Move it closer or give a larger clearance."
PAST = ("The tool body reaches past the edge of the target body or into a hole in it, so its two sides hang together "
        "there. Make the target body larger, or use Cut.")
TURNED = "The target body or the tool has turned too far to tell which side the wall is on. Pick the tool body region again."
APARTED = "The bodies of this tool go in from different sides. Pick the tool body regions one by one."
ODD = "The tool body cannot be made larger by this thickness and clearance. Try smaller values, or use Cut without a clearance."
WHICH = "The tool body touches more than one body. Pick the one to indent in Target body."
LOST = "A tool body picked for this feature is gone. Edit the feature and pick the tool body again."


def on():
    return bodyrefs.on("IndentFollowsTool")


# --------------------------------------------------------------------------- the shape
def grown(solid, distance, sharp=True):
    """The solid made larger (or smaller) by distance; its corners stay corners."""
    if abs(distance) < 1e-9:
        return solid
    out = _offset(_without_small(solid, distance), distance, sharp)
    if out is None or not _far_enough(out, solid, distance):
        raise RuntimeError(ODD)
    return out


SPOTS = ((.5, .5), (.3, .3), (.7, .7), (.3, .7), (.7, .3), (.1, .5), (.9, .5), (.5, .1), (.5, .9))


def _samples(face):
    """[(a point in the face, the way out of the solid there)]"""
    from . import directfeatures
    u0, u1, v0, v1 = face.ParameterRange
    out = []
    for a, b in SPOTS:
        u, v = u0 + a * (u1 - u0), v0 + b * (v1 - v0)
        if face.isPartOfDomain(u, v):
            point = face.valueAt(u, v)
            out.append((point, directfeatures._normal(face, point)))
    return out


def _far_enough(out, solid, distance):
    """No part of the larger (or smaller) solid's surface is nearer to the solid's than distance: OCC turns a round that is
    smaller than the distance inside out, and still calls the solid valid."""
    near = abs(distance) * 0.99 - 1e-3
    own = solid if distance > 0 else Part.makeCompound(solid.Shells)
    return all(own.distToShape(Part.Vertex(p))[0] > near for f in out.Faces for p, _away in _samples(f))


def _without_small(solid, distance):
    """The solid without the bores and inside fillets (made smaller: the rounds) that are gone at this distance."""
    small = []
    for f in solid.Faces:
        round_, kind = f.Surface, type(f.Surface).__name__
        if kind not in ("Cylinder", "Sphere", "Toroid"):
            continue
        spots = _samples(f)
        if not spots or (round_.MinorRadius if kind == "Toroid" else round_.Radius) > abs(distance) + 1e-6:
            continue
        point, away = spots[0]
        centre = round_.Center
        if kind != "Sphere":
            foot = centre + round_.Axis * (point - centre).dot(round_.Axis)
            centre = foot if kind == "Cylinder" else centre + (point - foot).normalize() * round_.MajorRadius
        if ((centre - point).dot(away) > 0) == (distance > 0):
            small.append(f)
    if not small:
        return solid
    rims = [e for f in small if type(f.Surface).__name__ == "Cylinder" for e in f.Edges if e.Closed] if distance > 0 else []
    small += [f for f in solid.Faces if type(f.Surface).__name__ == "Plane" and len(f.Edges) == 1
              and any(f.Edges[0].isSame(e) for e in rims)]          # the bottom of a bore
    try:
        out = solid.defeaturing(small)
        return out.Solids[0] if out.isValid() and len(out.Solids) == 1 else solid
    except Exception as _fw_err:
        _fw_log("indentpress.py:without small", _fw_err)
        return solid


def _offset(solid, distance, sharp):
    plain, place = _unplaced(solid)
    shapes = [(solid, None)] if place is None else [(solid, None), (plain, place)]
    error = "no solid"
    for join in (2, 0) if sharp else (0,):
        for shape, back in shapes:
            try:
                out = offsetjoin.tried(shape, distance, 1e-6, False, False, 0, join, False)
                out = out if out.Solids else Part.Solid(out.Shells[0])
                if out.isValid() and len(out.Solids) == 1 and (out.Volume > solid.Volume) == (distance > 0):
                    out = out.Solids[0]
                    if back is not None:
                        out.Placement = back.multiply(out.Placement)
                    return out
            except Exception as _fw_err:
                error = _fw_err
    _fw_log("indentpress.py:grown", error)
    return None


def _unplaced(solid):
    """(the solid where it was made, its placement): OCC does not offset a round face that was moved by a placement."""
    place = solid.Shells[0].Placement
    shells = [shell.copy() for shell in solid.Shells]
    if place.isIdentity() or any(not s.Placement.isSame(place, 1e-12) for s in shells):
        return solid, None
    for shell in shells:
        shell.Placement = App.Placement()
    return Part.Solid(shells[0] if len(shells) == 1 else Part.makeCompound(shells)), place


def _near(pieces, point):
    """The piece of the tool a click was on."""
    spot = Part.Vertex(point)
    return min(range(len(pieces)), key=lambda i: pieces[i].distToShape(spot)[0])


def _way(piece, target):
    """The way out of the target where the piece lies against it: the mean of all places (nearly zero inside a tube)."""
    total, area = App.Vector(), 0.0
    for f in piece.Faces:
        spots = _samples(f)
        for point, away in spots:
            if target.isInside(point + away * 1e-3, 1e-6, True):
                total -= away * (f.Area / len(spots))
                area += f.Area / len(spots)
    return total * (1.0 / area) if area else total


def _chosen(pieces, ways, point, side):
    """The number of the piece of the tool a pick stands for: the clicked one (no point: the largest), on the side it had
    when it was picked. None: the tool does not come out on that side any more."""
    near = _near(pieces, point) if point is not None else max(range(len(pieces)), key=lambda i: pieces[i].Volume)
    if side is None:
        return near
    off = [(w - side).Length for w in ways]
    if min(off) > 1.7:
        return None
    there = [i for i, o in enumerate(off) if o <= min(off) + 0.15]
    if near in there:
        return near
    if min(off) > 0.8:
        raise RuntimeError(TURNED)
    if point is None:
        return max(there, key=lambda i: pieces[i].Volume)
    return there[_near([pieces[i] for i in there], point)]


def _walls(solid, outer, target, points, keep, sides=None):
    """The parts of outer (the tool grown by clearance and thickness) that become the wall. sides: [the side] of each point
    (of the whole tool), None in it when the pick is new: it is filled in."""
    rest = outer.cut(target).Solids
    pieces = solid.cut(target).Solids
    if not pieces:                      # the tool is wholly inside: a wall wherever it would come out
        return rest
    touch = [{i for i, p in enumerate(pieces) if r.common(p).Volume > 1e-9 * max(1.0, p.Volume)} for r in rest]
    ways = [_way(p, target) for p in pieces]
    if not points:
        points, keep = [None], False
    chosen, gone = set(), []
    for point, side in zip(points, sides or [[None] for _p in points]):
        i = _chosen(pieces, ways, point, side[0])
        if i is None:
            gone.append(side[0])
            continue
        chosen.add(i)
        side[0] = ways[i] if side[0] is None else side[0]
    if any(t & chosen and t - chosen for t in touch):
        raise RuntimeError(PAST)

    def picked(r, t):
        """This part of outer is on a picked side (t: the pieces of the tool in it)."""
        return bool(t & chosen) or not t and any((_way(r, target) - g).Length < 0.8 for g in gone)
    walls = [r for r, t in zip(rest, touch) if picked(r, t) == keep]
    if (len(rest) == 1 or rest and not walls) and _both_sides(outer.common(target), target):
        raise RuntimeError(PAST)
    return walls


def _both_sides(zone, target):
    """The part of the target the wall reaches has surface of the target on two sides that face away from each other.
    With one part of the wall for both, it hangs together round the target's edge."""
    seen = []
    for f in zone.Faces:
        for point, away in _samples(f)[:1]:
            if not target.isInside(point + away * 1e-3, 1e-6, True):
                seen.append((point, away))
    return any(n.dot(m) < -0.5 and (q - p).dot(n) < 0 and (p - q).dot(m) < 0
               for i, (p, n) in enumerate(seen) for q, m in seen[:i])


MANY = 60       # faces of a target body from which on only the part of it round the tools is looked at


def _round(target, outers):
    """The part of a big target body round the tools: which side is which is found out much sooner on it."""
    if len(target.Faces) < MANY:
        return target
    box = App.BoundBox()
    for outer in outers:
        box.add(outer.BoundBox)
    box.enlarge(1.0 + 0.0137 * box.DiagonalLength)
    part = target.common(Part.makeBox(box.XLength, box.YLength, box.ZLength, App.Vector(box.XMin, box.YMin, box.ZMin)))
    return part if part.Solids and part.isValid() else target


def press(target, tools, keep=True, thickness=1.0, clearance=0.0, cut=False, sharp=True, sides=None):
    """(the target body with the tools pressed into it, what was taken out). tools: [(solid, points)], the points where
    the solid was clicked, [] for the whole solid. clearance: negative inside the tool. sides: for _walls, one list a tool."""
    holes = [grown(solid, clearance, sharp) for solid, _points in tools]
    walled = not cut and thickness > 0
    outers = [grown(solid, clearance + thickness, sharp) for solid, _points in tools] if walled else holes
    here = _round(target, outers)
    if not all(here.common(h).Volume > 1e-9 for h in holes):
        raise RuntimeError(APART)
    hole = holes[0] if len(holes) == 1 else holes[0].fuse(holes[1:])
    if not walled:
        return target.cut(hole), hole
    walls = []
    for (solid, points), outer, side in zip(tools, outers, sides or [None] * len(tools)):
        walls += _walls(solid, outer, here, points, keep, side)
    out = target.fuse(walls) if walls else target
    return out.cut(hole), hole


# --------------------------------------------------------------------------- the picks
def picks(obj):
    """[(source, sub, place, side)] of Tool body region. side: the way out of the target body on that side, None: not known yet."""
    out = [(source, sub) for source, sub in bodyrefs.flat(obj.ToolRegions)]
    if not out and obj.ToolBody is not None and not _inside(obj, obj.ToolBody):
        out = [(obj.ToolBody, "")]                  # made by a script, with the property of older versions
    places, sides = (list(getattr(obj, name, None) or []) for name in ("RegionPoints", "RegionSides"))
    places = places if len(places) == len(out) else [ANY] * len(out)
    sides = [None if s.Length > 2 else s for s in sides] if len(sides) == len(out) else [None] * len(out)
    return [(s, e, place, side) for (s, e), place, side in zip(out, places, sides)]


def _keep(obj, now):
    """Keeps the places and sides of the picks (as picks() gives them)."""
    for name, tip in (("RegionPoints", "Where the tool bodies were clicked"), ("RegionSides", "The side each click was on")):
        if name not in obj.PropertiesList:
            obj.addProperty("App::PropertyVectorList", name, "Indent", tip)
            obj.setEditorMode(name, 2)
    obj.RegionPoints = [p[2] for p in now]
    obj.RegionSides = [App.Vector(0, 0, 9) if p[3] is None else p[3] for p in now]


def _spot(face, place):
    """Where on the face it was clicked, in the feature's own coordinates."""
    if place.z < 0:
        return None
    point = face.Surface.value(place.x, place.y)
    return face.distToShape(Part.Vertex(point))[1][0][0]


def _inside(obj, source):
    """The pick is in the part this feature is in."""
    own = obj.getParentGeoFeatureGroup()
    return own is not None and (source is own or source.TypeId != "PartDesign::Body"
                                and source.getParentGeoFeatureGroup() is own)


def _tools(obj, solids):
    """([(solid, points)], the numbers of the tool bodies that are bodies of this part, [[the pick] of each point or of
    the whole tool])."""
    mine, used, tools, owners = [p for p in picks(obj) if _inside(obj, p[0])], [], [], []

    def add(solid, points, k):
        for t, own in zip(tools, owners):
            if t[0].isSame(solid):
                if points:
                    own[:] = (own if t[1] else []) + [k] * len(points)
                    t[1].extend(points)
                return
        tools.append((solid, list(points)))
        owners.append([k] * max(1, len(points)))
    if mine:
        used = bodyrefs.held(obj, "ToolRegions", solids) if len(mine) == len(picks(obj)) else []
    for k, (source, sub, place, _side) in enumerate(picks(obj)):
        shape = ownframe.shape(source, obj)
        if not shape.Solids:
            raise RuntimeError("The tool body has no solid")
        element = sf._element(source, shape, sub) if sub else None
        inside = _inside(obj, source)
        bodies = solids if inside else shape.Solids
        if element is None or element.Solids:
            here = [s for s in bodies if element is None or s.isSame(element)] or shape.Solids
            points = []
        else:
            from .loftsweep import body_holds
            here = [s for i, s in enumerate(bodies) if (i in used if inside and len(used) == 1 else body_holds(s, element))][:1]
            spot = _spot(element, place)
            points = [spot] if spot is not None else _on_face(element)
        if not here:
            raise RuntimeError(LOST)
        for s in here:
            add(s, points, k)
            if inside:
                used = sorted(set(used) | {i for i, o in enumerate(solids) if o.isSame(s)})
    return tools, used, owners


def _on_face(face):
    """A pick without a place (a box selection, a script): a flat face stands for its side, any other for the whole tool."""
    return [face.CenterOfMass] if type(face.Surface).__name__ == "Plane" else []


def _target(obj, solids, tools, used, clearance):
    """The number of the body to indent."""
    free = [i for i in range(len(solids)) if i not in used]
    if getattr(obj, "Target", None):
        i = bodyrefs.held(obj, "Target", solids)[0]
        if i not in free:
            raise RuntimeError("The same body is picked as target body and as tool body.")
        return i
    if len(free) > 1:
        free = [i for i in free if any(solids[i].common(grown(t, clearance)).Volume > 1e-9 for t, _p in tools)] or free[:1]
    if len(free) > 1:
        raise RuntimeError(WHICH)
    if not free:
        raise RuntimeError("Indent needs a second solid body as the tool")
    return free[0]


def compute(obj, base):
    from . import directfeatures
    if not on() or not getattr(obj, "SideRule", False):
        return directfeatures._indent(obj, base)
    if not picks(obj):
        return None, None
    own = obj.getParentGeoFeatureGroup()
    if own is not None and obj.TargetBody != "Target body: " + own.Label:
        obj.TargetBody = "Target body: " + own.Label
    solids = list(base.Solids)
    tools, used, owners = _tools(obj, solids)
    clearance = -float(obj.Clearance) if obj.ReverseClearance else float(obj.Clearance)
    at = _target(obj, solids, tools, used, clearance)
    now = picks(obj)
    sides = [[p[3]] for p in now]
    # a pick of a whole tool with several bodies: each finds its side first, and they have to agree
    own = [[sides[k] if sides[k][0] is not None else [None] for k in ks] for ks in owners]
    out, hole = press(solids[at], tools, obj.Selections != "Remove Selections", float(obj.Thickness), clearance,
                      bool(obj.Remove), bool(obj.SharpCorners), own)
    for k, side in ((k, side[0]) for ks, found in zip(owners, own) for k, side in zip(ks, found)):
        if side is not None and sides[k][0] is None:
            sides[k][0] = side
        elif side is not None and (side - sides[k][0]).Length > 0.8:
            raise RuntimeError(APARTED)
    if any(p[3] is None and side[0] is not None for p, side in zip(now, sides)):
        _keep(obj, [p[:3] + tuple(side) for p, side in zip(now, sides)])
    if not out.Solids:
        raise RuntimeError("The tool body takes the whole target body away.")
    if len(solids) == 1:
        return out, hole
    done = []
    for i, s in enumerate(solids):
        done += out.Solids if i == at else [s]
    return bodynames.compound(done), hole


# --------------------------------------------------------------------------- the page
def _several(obj):
    try:
        return bool(obj.Target) or obj.BaseFeature is not None and obj.BaseFeature.Shape.countElement("Solid") > 1
    except Exception as _fw_err:
        _fw_log("indentpress.py:several", _fw_err)
        return False


def upgrade(obj):
    """The page of an Indent saved before opens: its tool goes into Tool body region, and the wall follows it from now on."""
    if not on() or getattr(obj, "SideRule", True):
        return
    from . import directfeatures
    tool = obj.ToolBody
    if tool is not None:
        base, same = obj.BaseFeature, _inside(obj, tool)
        source = base if same else tool
        with ownframe.reading(obj):
            solids = list(ownframe.shape(source, obj).Solids)
            used = directfeatures.indent_regions(obj, solids)
        if same and len(used) == len(solids):
            used = solids[-1:]
        if same or len(used) < len(solids):
            obj.ToolRegions = [(source, ["Solid%d" % (i + 1)]) for i, s in enumerate(solids) if any(s.isSame(u) for u in used)]
        else:
            obj.ToolRegions = [(source, [""])]
        obj.ToolBody = None
    obj.Selections = "Keep Selections"
    _keep(obj, [])
    obj.SideRule = True


class Page(bodyspeed.QuickPanel):
    """The Indent page: a click on a tool body keeps where it was."""

    def __init__(self, obj):
        doc = obj.Document
        if (doc.Name, obj.Name) not in sf._made and not doc.HasPendingTransaction:
            doc.openTransaction("Edit %s" % obj.Label)      # what upgrade() changes goes back with Cancel
        old = on() and not getattr(obj, "SideRule", True)
        upgrade(obj)
        self._point = None
        self._target = bodyrefs.flat(getattr(obj, "Target", None))
        super().__init__(obj)
        if old:
            self._changed()

    @staticmethod
    def first_build(obj):
        """What was selected before the command: the first body is the target when the part has several, the others are tools."""
        if on() and obj.SideRule:
            try:
                _before_the_command(obj)
            except Exception as _fw_err:
                _fw_log("indentpress.py:selected before", _fw_err)
        bodyspeed.QuickPanel.first_build(obj)

    def addSelection(self, doc, name, sub, point):
        self._point = App.Vector(*point) if point is not None else None
        super().addSelection(doc, name, sub, point)

    def _picked(self, doc_name, name, sub):
        point, self._point = self._point, None
        if self.active != "ToolRegions" or not getattr(self.obj, "SideRule", False):
            return super()._picked(doc_name, name, sub)
        found = _source(self.obj, name, sub, self._later_or_self())
        if found is None:
            return
        import FreeCADGui as Gui
        Gui.Selection.clearSelection()
        add(self.obj, *found, point)
        self._changed()

    def _changed(self, *args):
        target = bodyrefs.flat(getattr(self.obj, "Target", None))
        if target != self._target:                  # the sides were those of the other target body
            self._target = target
            _keep(self.obj, [p[:3] + (None,) for p in picks(self.obj)])
        super()._changed(*args)

    def remove_item(self, name, row):
        now = picks(self.obj) if name == "ToolRegions" else []
        if row < len(now):
            del now[row]
            _keep(self.obj, now)
        super().remove_item(name, row)

    def clear_items(self, name):
        if name == "ToolRegions":
            _keep(self.obj, [])
        super().clear_items(name)


def _source(obj, name, sub, later):
    """(source, element) a click in the view or the tree stands for as a tool, or None. later: this feature and the ones after it."""
    doc = obj.Document
    source, path = doc.getObject(name), sub.split(".")
    for part in path[:-1]:
        source = doc.getObject(part) or source
    element = path[-1]
    if source is None or element and not element.startswith("Face"):
        return None
    if source is obj:
        element = sf.base_element(obj, element)
        if element is None:                         # a face of the target body, or of the wall
            return None
        source = obj.BaseFeature
    elif _inside(obj, source):
        if source.TypeId == "PartDesign::Body" and not element:
            return None                             # this part itself is no tool
        if source in later and element:             # a later feature numbers the faces its own way
            base = obj.BaseFeature
            element = sf.base_element(source, element, base) or sf._grown_element(source, element, base)
            if element is None:
                return None
        if source.TypeId == "PartDesign::Body" or source in later:
            source = obj.BaseFeature
    else:
        source, element = _whole(source, element)
    return (source, element) if sf.Part.getShape(source).Solids else None


def add(obj, source, element, point):
    """A click adds the side of the tool it was on; the same face on the same side again takes it out."""
    place = ANY
    face = None
    if element:
        with ownframe.reading(obj):
            face = sf._element(source, ownframe.shape(source, obj), element)
        if point is not None:
            own = ownframe.from_document(obj, point)
            if face.distToShape(Part.Vertex(own))[0] < 1e-2:
                place = App.Vector(*face.Surface.parameter(own), 0)
    now = picks(obj)
    same = [i for i, p in enumerate(now) if p[0] is source and p[1] == element and _one_side(obj, face, p[2], place, p[3])]
    now = [p for i, p in enumerate(now) if i not in same] if same else now + [(source, element, place, None)]
    obj.ToolRegions = [(p[0], [p[1]]) for p in now]
    _keep(obj, now)


def _one_side(obj, face, one, other, side=None):
    """Two clicks on one face are on the same part of the tool. side: the side the first one had then."""
    if face is None or one.z < 0 or other.z < 0:
        return True
    a, b = _spot(face, one), _spot(face, other)
    try:
        solids = obj.BaseFeature.Shape.Solids
        tools, used, _owners = _tools(obj, solids)
        target = solids[_target(obj, solids, tools, used, 0.0)]
        tool = min((t for t, _p in tools), key=lambda t: t.distToShape(Part.Vertex(a))[0])
        pieces = tool.cut(target).Solids
        return len(pieces) < 2 or _chosen(pieces, [_way(p, target) for p in pieces], a, side) == _near(pieces, b)
    except Exception as _fw_err:
        _fw_log("indentpress.py:one side", _fw_err)
        return True


def _before_the_command(obj):
    """Puts what was selected before the command in the boxes."""
    if obj.ToolRegions or obj.ToolBody is not None:
        return
    import FreeCADGui as Gui
    clicks = []
    for sel in Gui.Selection.getSelectionEx("", 0):
        subs = list(sel.SubElementNames) or [""]
        points = list(sel.PickedPoints)
        for i, sub in enumerate(subs):
            found = _source(obj, sel.ObjectName, sub, [obj]) if sel.Object.Document is obj.Document else None
            if found is not None:
                clicks.append(found + (points[i] if len(points) == len(subs) else None,))
    if not clicks:
        return
    obj.Target = []
    if _several(obj) and _inside(obj, clicks[0][0]):
        source, element, _point = clicks.pop(0)
        obj.Target = [(source, [element])]
    for click in clicks:
        if _several(obj) or not _inside(obj, click[0]):     # the only body of this part is the target, not a tool
            add(obj, *click)


def _whole(source, element):
    """(the body the picked feature belongs to, the picked face as a face of that body)."""
    body = source if source.TypeId == "PartDesign::Body" else source.getParentGeoFeatureGroup()
    if body is None or body.TypeId != "PartDesign::Body" or body is source:
        return source, element
    if not element:
        return body, ""
    face = source.Shape.getElement(element)
    for i, f in enumerate(body.Shape.Faces, 1):
        if f.isPartner(face) or (abs(f.Area - face.Area) < 1e-7 * max(1.0, f.Area)
                                 and f.CenterOfMass.distanceToPoint(body.Placement.multVec(face.CenterOfMass)) < 1e-6):
            return body, "Face%d" % i
    return source, element


def install(spec):
    """Puts the page and the shape above in the place of the old ones."""
    F = sf.Field
    new = lambda o: getattr(o, "SideRule", False)
    old = {f.name: f for f in spec.fields}
    old["TargetBody"].shown = lambda o: not (new(o) and _several(o))
    old["ToolBody"].shown = lambda o: not new(o)
    old["ToolRegions"].what = ("Face", "Solid", "")
    old["ToolRegions"].tip = ("The tool bodies. Click the part of a tool body on one side of the target body: Keep Selections "
                              "puts the wall round it, Remove Selections on the other side")
    old["Thickness"].shown = lambda o: not (new(o) and o.Remove)
    old["Remove"].box = "Selections"
    old["Remove"].tip = "Removes the overlap only, with the clearance and without a wall"
    old["ReverseClearance"].flip = True
    old["ReverseClearance"].tip = "Reverse Direction: the clearance goes inside the tool"
    spec.fields = [
        F("Target", "pick", "Target body", tip="The body to indent", what=("Face",), optional=True,
          shown=lambda o: new(o) and _several(o), box="Selections"),
        old["TargetBody"], old["Selections"], old["ToolBody"], old["ToolRegions"], old["Remove"],
        old["Thickness"], old["Clearance"], old["ReverseClearance"],
        F("SideRule", "bool", "Wall follows the tool", on(), legacy=False, shown=lambda o: False, box="Parameters"),
        F("SharpCorners", "bool", "Sharp corners", bodyrefs.on("IndentSharpCorners"), shown=lambda o: False, box="Parameters")]
    spec.compute = compute
    spec.panel = Page
    route = spec.route
    spec.route = lambda obj, name, holder, element: name if new(obj) else route(obj, name, holder, element)
