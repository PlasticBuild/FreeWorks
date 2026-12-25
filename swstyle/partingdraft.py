# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Draft types Parting Line and Step Draft (FreeCAD's Draft has the Neutral Plane
type only).

You pick a Direction of Pull (a plane or a flat face) and the Parting Lines (edges). For each
parting edge the face next to it on the pull side is drafted (Other Face: the face on its other
side), tapering in the direction of pull by the draft angle:

- Round walls along the pull (a hole, a boss, the rounded corner between two walls) become cones.
- Parting Line: each face turns about its own parting edge, so the parting line stays where it
  is (faces whose edges sit at different heights each turn about their own height).
- Step Draft: every face turns about the Direction of Pull plane itself, which leaves steps where
  the parting line is not flat.

Face propagation Along Tangent takes the faces joined tangentially too. The drafting itself is
FreeCAD's PartDesign Draft, run per height in a hidden scratch document (multiradius'), so the
result is the one FreeCAD's own Draft makes. Parting edges must lie square to the direction of
pull (each edge at one height) for now.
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

import itertools
import math
import re
import FreeCAD as App

from . import bodynames
from .facemerge import tidy

TYPE = "PartDesign::FeaturePython"
MODES = ("Parting Line", "Step Draft")


def is_parting_draft(obj):
    try:
        return obj.TypeId == TYPE and isinstance(obj.Proxy, PartingDraftFeature)
    except Exception:
        return False


def _is_axis(obj, sub):
    """An origin axis or a datum line picked whole."""
    try:
        return not sub and (obj.isDerivedFrom("App::Line") or obj.TypeId == "PartDesign::Line")
    except Exception:
        return False


def true_pull_on():
    """The pull arrow and the draft colours show the pull the geometry uses (switch DraftPullTrue)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DraftPullTrue", True)
    except Exception:
        return True


def neutral_pull(obj, sub):
    """The way a Neutral Plane draft narrows before Reverse: FreeCAD takes a flat face's own surface axis
    (a pad's bottom face: up, into the part), not the way the face looks out; a plane: its Z axis."""
    try:
        shape = obj.Shape.getElement(sub) if sub else None
        if shape is not None and type(shape.Surface).__name__ == "Plane":
            n = App.Vector(shape.Surface.Axis)
            n.normalize()
            return n
    except Exception:
        pass
    return pull_of(obj, sub)[1]


def turned(obj, sub):
    """A new draft narrows the way the neutral face looks out, as in SOLIDWORKS: walls drafted from a part's
    bottom face get wider going up (measured: a 40 x 30 x 10 block, 5 degrees, 12622.6 mm3). True when FreeCAD's
    own direction is the opposite one, so that Reverse Direction on the page means the same for every face.
    Switch DraftPullOutward."""
    try:
        if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DraftPullOutward", True):
            return False
        face = obj.Shape.getElement(sub) if sub else None
        if face is None or type(face.Surface).__name__ != "Plane":
            return False
        u0, u1, v0, v1 = face.ParameterRange
        return face.normalAt((u0 + u1) / 2.0, (v0 + v1) / 2.0).dot(neutral_pull(obj, sub)) < 0
    except Exception as _fw_err:
        _fw_log("partingdraft.py:turned", _fw_err)
        return False


def edge_as_pull(obj, sub):
    """A straight edge or an axis can be the Direction of Pull of a Parting Line draft."""
    try:
        if _is_axis(obj, sub):
            return True
        return sub.split(".")[-1].startswith("Edge") and _edge_line(obj.Shape.getElement(sub)) is not None
    except Exception:
        return False


def _place(obj):
    """A plane's or an axis's place in the body it belongs to: a body can stand moved or turned, and the draft
    works in the body's own coordinates. Switch DraftPullInBody."""
    try:
        if App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DraftPullInBody", True):
            body = obj.getParentGeoFeatureGroup()
            while body is not None and not body.isDerivedFrom("PartDesign::Body"):
                body = body.getParentGeoFeatureGroup()      # an origin's axes and planes
            if body is not None:
                return body.getGlobalPlacement().inverse() * obj.getGlobalPlacement()
    except Exception as _fw_err:
        _fw_log("partingdraft.py:place", _fw_err)
    return obj.getGlobalPlacement() if hasattr(obj, "getGlobalPlacement") else obj.Placement


def _edge_pull(obj, sub):
    """(point, unit direction) along a straight edge or an axis, always the same way for the same line (a
    rebuild can turn an edge round): towards +Z, or +Y, or +X when it is square to those."""
    if _is_axis(obj, sub):
        place = _place(obj)
        point = place.Base
        d = place.Rotation.multVec(App.Vector(1, 0, 0) if obj.isDerivedFrom("App::Line") else App.Vector(0, 0, 1))
    else:
        try:
            line = _edge_line(obj.Shape.getElement(sub))
        except Exception:
            line = None
        if line is None:
            raise RuntimeError("The direction of pull must be a straight edge, a plane or a flat face.")
        point, d = line
    d = App.Vector(d)
    d.normalize()
    lead = next((c for c in (d.z, d.y, d.x) if abs(c) > 1e-9), 1.0)
    return point, (d if lead > 0 else d * -1)


def pull_of(obj, sub):
    """(point, unit normal) of the Direction of Pull: a flat face or a datum / origin plane (Parting
    Line: a straight edge or an axis too, the direction it runs)."""
    if sub and sub.split(".")[-1].startswith("Edge") or _is_axis(obj, sub):
        return _edge_pull(obj, sub)
    try:
        shape = obj.Shape.getElement(sub) if sub else obj.Shape
        face = shape.Faces[0]
        if face.Surface.__class__.__name__ != "Plane":
            raise RuntimeError("The direction of pull must be a plane or a flat face.")
        n = face.normalAt(0, 0)
        p = face.CenterOfMass
    except RuntimeError:
        raise
    except Exception:
        pl = _place(obj)
        n = pl.Rotation.multVec(App.Vector(0, 0, 1))
        p = pl.Base
    n.normalize()
    return p, n


def _same_edge(a, b):
    try:
        return a.Length > 0 and abs(a.Length - b.Length) < 1e-6 and (a.CenterOfMass - b.CenterOfMass).Length < 1e-6
    except Exception:
        return False


def _is_face(a, b):
    """The same face by its place: coplanar, same normal, and the centre of the picked face
    lies on the live one (so a coplanar neighbour across the parting line does not match, and
    a face trimmed by an earlier wall still does)."""
    try:
        if a.normalAt(0, 0).getAngle(b.normalAt(0, 0)) > 1e-6:
            return False
        c = a.CenterOfMass
        if abs((c - b.CenterOfMass).dot(b.normalAt(0, 0))) > 1e-6:
            return False
        return b.isInside(c, 1e-6, True)
    except Exception:
        return False


def _same_face(a, b):
    try:
        if a.Surface.__class__.__name__ != b.Surface.__class__.__name__:
            return False
        return b.distToShape(a)[0] < 1e-6 and abs(a.normalAt(0, 0).getAngle(b.normalAt(0, 0))) < 1e-6 \
            if a.Surface.__class__.__name__ == "Plane" else \
            (abs(a.Area - b.Area) < 1e-6 and (a.CenterOfMass - b.CenterOfMass).Length < 1e-6)
    except Exception:
        return False


def _tops_stay():
    """A sloped top or bottom is not taken for the wall. An older draft keeps the shape it was saved with."""
    if AS_SAVED[0]:
        return False
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PartingTopsStay", True)
    except Exception:
        return True


def _is_top(edge, n, d):
    """A face with this normal n at the edge is a top or a bottom, no wall: across the parting line it is
    less than some 45 degrees from square to the pull d. Along its steepest slope it is level across the line,
    and there is no side to lean it to."""
    across = edge.tangentAt((edge.FirstParameter + edge.LastParameter) / 2.0).cross(d)
    if across.Length < 1e-3:
        return False            # the line runs along the pull
    return abs(n.dot(across.normalize())) < 0.7


def drafted_face(shape, edge, d, other=False):
    """The face next to the parting edge that is drafted: the one on the pull side (other: the
    other one). Faces square to the pull (a top or a bottom) are never drafted, a sloped top neither."""
    import Part
    faces = shape.ancestorsOfType(edge, Part.Face)
    m = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
    walls = []
    tops = _tops_stay()
    for f in faces:
        try:
            u, v = f.Surface.parameter(m)
            n = f.normalAt(u, v)
            if abs(n.dot(d)) > 0.999 or (tops and _is_top(edge, n, d)):
                continue
        except Exception as _fw_err:
            _fw_log("partingdraft.py:110", _fw_err)
        walls.append(f)
    if not walls:
        return None
    walls.sort(key=lambda f: -(f.CenterOfMass - m).dot(d))       # pull side first
    if other:
        return walls[1] if len(walls) > 1 else None
    return walls[0]


def _height(edge, d):
    hs = [v.Point.dot(d) for v in edge.Vertexes] + [edge.valueAt(edge.FirstParameter + (edge.LastParameter - edge.FirstParameter) * t).dot(d)
                                                     for t in (0.25, 0.5, 0.75)]
    if max(hs) - min(hs) > 1e-6:
        raise RuntimeError("Parting lines must lie square to the direction of pull for now.")
    return hs[0]


def _wall(face, d):
    """A face the draft can lean: flat and not square to the pull, or a cylinder along it."""
    surface = face.Surface
    if surface.__class__.__name__ == "Plane":
        return abs(face.normalAt(0, 0).dot(d)) <= 0.999
    return surface.__class__.__name__ == "Cylinder" and abs(abs(surface.Axis.dot(d)) - 1.0) < 1e-9


def _below(edge, face, other, d):
    """Going over edge from face to other means going down against the pull d: to the part of the wall on
    the other side of a parting line."""
    try:
        at = 0.5 * (edge.FirstParameter + edge.LastParameter)
        m, along = edge.valueAt(at), edge.tangentAt(at)
        n = other.normalAt(*other.Surface.parameter(m))
        into = n.cross(along)
        u, v = other.Surface.parameter(m + into * 1e-4)
        if not other.isPartOfDomain(u, v):
            into = into * -1
        return into.dot(d) < -1e-6
    except Exception:
        return False


def _tangent_grow(shape, faces, d=None):
    """faces and every face joined to them tangentially (d: only walls along the pull, and never down over a
    parting line to the wall's other half)."""
    out = list(faces)
    todo = list(faces)
    while todo:
        f = todo.pop()
        for e in f.Edges:
            for g in shape.Faces:
                if any(x.isSame(g) for x in out) or not any(e.isSame(x) for x in g.Edges):
                    continue
                try:
                    m = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
                    n1 = f.normalAt(*f.Surface.parameter(m))
                    n2 = g.normalAt(*g.Surface.parameter(m))
                    if n1.getAngle(n2) < 1e-3 and (d is None or (_wall(g, d) and not _below(e, f, g, d))):
                        out.append(g)
                        todo.append(g)
                except Exception:
                    continue
    return out


def _draft_members(doc, body, *created):
    """The native Body can create an origin, axes and a feature for the external base."""
    from . import multiradius
    multiradius._require_preview(doc, complete=False)
    if doc.getObject("DraftBody") is not body:
        raise RuntimeError("The preview body changed.")
    children = [o for o in body.Group if o.TypeId == "PartDesign::FeatureBase"]
    if len(children) > 1:
        raise RuntimeError("The preview body has more than one external base.")
    origin = body.Origin
    if origin is not None:
        children.extend((origin, *origin.OriginFeatures))
    multiradius._remember_preview(doc, *created, *children)


def _scratch_body():
    from . import multiradius
    doc = multiradius._scratch_doc()
    body = doc.getObject("DraftBody")
    if body is None:
        base = doc.addObject("Part::Feature", "DraftBase")
        multiradius._require_preview(doc, complete=False)
        body = doc.addObject("PartDesign::Body", "DraftBody")
        multiradius._require_preview(doc, complete=False)
        body.BaseFeature = base
        multiradius._require_preview(doc, complete=False)
        doc.recompute()
        _draft_members(doc, body, base, body)
        plane = body.newObject("PartDesign::Plane", "DraftPlane")
        multiradius._require_preview(doc, complete=False)
        plane.MapMode = "Deactivated"
        multiradius._require_preview(doc, complete=False)
        draft = body.newObject("PartDesign::Draft", "Draft")
        _draft_members(doc, body, plane, draft)
    return doc, body


TAGS = 0x7d000001, 0x7d000002       # no feature of a part has these numbers


def _steady_names(shape, *numbers):
    """The preview writes the numbers of its own two features into the names of the faces and edges. They are others whenever the
    preview is made anew, at the latest after FreeCAD was started again: all that is picked behind the draft was lost then. Switch DraftKeepsNames."""
    if not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("DraftKeepsNames", True):
        return
    try:
        news = {"%x" % number: "%x" % tag for number, tag in zip(numbers, TAGS)}
        ways = re.compile(":H(%s)(?![0-9a-f])" % "|".join(news))
        table = [(ways.sub(lambda found: ":H" + news[found[1]], name), element) for name, element in shape.ElementMap.items()]
        shape.ElementMap = {}
        shape.Tag = TAGS[1]                 # (FreeCAD writes this one when the feature takes the shape)
        shape.ElementMap = dict(table)
        done = set()
        for name, element in table:
            if "#" in name and shape.ElementMapSize:        # without the texts behind # the names would be gone in the saved file
                shape.setElementName(element=element, name=name, overwrite=element not in done,
                                     sid=[shape.Hasher.getID(int(i, 16)) for i in re.findall("#([0-9a-f]+)", name)])
                done.add(element)
    except Exception as _fw_err:
        _fw_log("partingdraft.py:names", _fw_err)


def _draft(shape, faces, point, d, angle, own=False):
    """Draft the selected faces in the owned preview and release its input shape. own: the faces are shape's own, so they
    go by their numbers, and the next input shape takes the place of this one: an empty one writes two error lines."""
    faces = [next(i for i, g in enumerate(shape.Faces, 1) if f.isSame(g)) for f in faces] if own else faces
    if own and not shape.Placement.isIdentity():
        moved = shape.Placement.toMatrix()          # the preview would drop the Placement of a part that has one
        shape = shape.copy()
        shape.Placement = App.Placement()
        shape.transformShape(moved, True)
    from . import multiradius
    doc, body = _scratch_body()
    base = doc.getObject("DraftBase")
    try:
        base.Shape = shape
        multiradius._require_preview(doc, complete=False)
        doc.recompute()
        _draft_members(doc, body)
        fb = next(o for o in body.Group if o.TypeId == "PartDesign::FeatureBase")
        plane = doc.getObject("DraftPlane")
        plane.Placement = App.Placement(point, App.Rotation(App.Vector(0, 0, 1), d))
        names = []
        available = fb.Shape.Faces
        if own and len(available) != len(shape.Faces):
            raise RuntimeError("The draft could not be made.")
        for f in faces:
            i = f if own else next((i for i, g in enumerate(available, 1) if _same_face(f, g)), None)
            if i is not None:
                names.append("Face%d" % i)
        if not names:
            return shape
        multiradius._require_preview(doc)
        draft = doc.getObject("Draft")
        draft.Base = (fb, names)
        draft.NeutralPlane = (plane, [""])
        draft.PullDirection = None
        draft.Angle = angle
        draft.Reversed = False
        multiradius._require_preview(doc)
        doc.recompute()
        multiradius._require_preview(doc)
        out = draft.Shape.copy()
        if not draft.isValid() or out.isNull() or not out.isValid():
            raise RuntimeError("The draft could not be made: %s" % draft.getStatusString())
        from . import wildface
        if wildface.fault(draft):                   # it may stand for the part without the draft now, and that is no result
            raise RuntimeError("The draft could not be made: one of its round faces overlaps itself.")
        _steady_names(out, fb.ID, draft.ID)
        return out
    finally:
        if not own:
            multiradius._require_preview(doc)
            base.Shape = multiradius.Part_empty()
            multiradius._require_preview(doc)
            doc.recompute()
        multiradius._not_modified(doc)


STEPS = ("Tapered steps", "Perpendicular steps")


def _edge_line(edge):
    """(point, unit direction) of a straight parting edge, else None."""
    try:
        a, b = edge.Vertexes[0].Point, edge.Vertexes[-1].Point
        v = b - a
        if v.Length < 1e-9 or edge.Curve.__class__.__name__ not in ("Line", "LineSegment"):
            return None
        return a, v.normalize()
    except Exception:
        return None


def _hinge(n, d, line, angle, outward=False):
    """A parting edge that is not level (it climbs along the pull): SolidWorks turns the face about
    the edge itself, so the parting line stays where it is, by as much as it takes for the face to
    lean the draft angle off the pull. (axis, turn angle in degrees), or None for a level edge."""
    import math
    if line is None:
        return None
    t = App.Vector(line[1])
    t.normalize()
    if abs(t.dot(d)) < 1e-9:
        return None             # level: the plain turn about the line square to d does it
    lean = t.cross(n).dot(d)
    if lean < 0:
        t, lean = t * -1, -lean
    want = math.sin(math.radians(angle)) * (-1.0 if outward else 1.0)
    have = n.dot(d)
    # n turned by phi about t: n.d cos(phi) + lean sin(phi) = want
    r = math.hypot(have, lean)
    if r < 1e-9 or abs(want) > r:
        raise RuntimeError("The parting line runs too close to the direction of pull for this draft angle.")
    phi = math.asin(want / r) - math.atan2(have, lean)
    return t, math.degrees(phi)


def _turned(solid, face, pivot_point, d, angle, outward=False, steps="Perpendicular steps", seam=(), refine=True,
            line=None):
    """solid with one flat face turned by angle about the line where the plane through
    pivot_point square to d meets the face's plane, so the part narrows towards d (outward:
    widens). Material outside the turned plane is cut off, material inside it is added, each
    bounded by the face's own outline pushed straight through the face (Perpendicular steps) or
    along the turned normal (Tapered steps): where the parting line steps, the steps come out
    that way."""
    import Part
    n = App.Vector(face.normalAt(0, 0))
    n.normalize()
    if abs(n.dot(d)) > 0.999:
        return solid
    axis = n.cross(d)
    axis.normalize()
    centre = face.CenterOfMass
    pivot = centre + d * ((pivot_point - centre).dot(d))
    reach = solid.BoundBox.DiagonalLength * 2 + 10.0
    # +angle about n x d tilts the pull direction towards -n: the part narrows towards d
    turn = App.Rotation(axis, (-angle if outward else angle))
    hinge = _hinge(n, d, line, angle, outward)
    if hinge is not None:
        # a climbing parting edge: the face turns about the edge, which stays on the part
        turn = App.Rotation(hinge[0], hinge[1])
        pivot = App.Vector(line[0])
    n2 = turn.multVec(n)
    big = Part.makePlane(reach * 2, reach * 2)
    big.Placement = App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), n2))
    big.translate(pivot - big.CenterOfMass)
    outside = big.extrude(n2 * reach * 2)          # the half space outside the turned plane
    column_in = face.extrude(n * -reach)
    column_out = face.extrude(n * reach)
    if steps == "Tapered steps":
        # the outline is pushed square to the face, except along the parting edges, where the
        # step walls lean with the turned normal: widen the columns by the leaning push and
        # trim them back to the leaning wall through each parting edge on this face
        column_in = column_in.fuse(face.extrude(n2 * -reach))
        column_out = column_out.fuse(face.extrude(n2 * reach))
        for e in face.Edges:
            if not any(_same_edge(e, g) for g in seam):
                continue
            try:
                t = e.tangentAt(e.FirstParameter)
                if abs(t.dot(d)) > 0.999:
                    continue            # a step along the pull: its wall is the same either way
                mid = e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)
                m0 = t.cross(n)         # in the face, square to the edge, towards the face
                m0.normalize()
                if not face.isInside(mid + m0 * 0.01, 1e-6, True):
                    m0 = m0 * -1
                m = t.cross(n2)         # square to the leaning wall, towards the face
                m.normalize()
                if m.dot(m0) < 0:
                    m = m * -1
                patch = e.copy()
                patch.translate(n2 * -reach)
                patch = patch.extrude(n2 * reach * 2)       # the leaning wall through this edge
                beyond = patch.extrude(m * -reach)          # the part of the column past that wall
                column_in = column_in.cut(beyond)
                column_out = column_out.cut(beyond)
            except Exception as _fw_err:
                _fw_log("partingdraft.py:270", _fw_err)
    result = solid
    cut = column_in.common(outside)
    if cut.Volume > 1e-6:
        result = result.cut(cut)
    add = column_out.cut(outside)
    if add.Volume > 1e-6:
        result = result.fuse(add)
    if refine:
        try:
            result = tidy(result)
        except Exception as _fw_err:
            _fw_log("partingdraft.py:282", _fw_err)
    if result.isNull() or not result.isValid() or not result.Solids:
        raise RuntimeError("The draft could not be made.")
    return result


ROUND_TIP = "Round walls along the parting lines are drafted too. Off: saved before they were, and not edited since"
AS_SAVED = [False]      # a draft without that mark is being rebuilt: it keeps the shape it was saved with


CARRY_TIP = ("The faces beside the drafted walls go on to them, also where one of them ends on the way. "
             "Off: saved before they did, and not edited since")
AS_BEFORE = [False]     # the same for a draft without this second mark


def walls_carry_on():
    """Where FreeCAD's own Draft gives up, the walls are made by what the part gains or loses there (movedwalls.py)."""
    if AS_BEFORE[0]:
        return False
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PartingWallsCarryOn", True)
    except Exception:
        return True


def _corners_move():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PartingCornersMove", True)
    except Exception:
        return True


def _mark(obj, name, tip):
    if name not in obj.PropertiesList:
        obj.addProperty("App::PropertyBool", name, "Draft", tip)
    if not getattr(obj, name):
        setattr(obj, name, True)


def mark_round(obj):
    """This draft was made or edited on the page as it is now: its round walls are drafted, and all walls the way they are now."""
    if walls_carry_on():
        _mark(obj, "WallsCarryOn", CARRY_TIP)
    if round_walls_on():
        _mark(obj, "RoundWalls", ROUND_TIP)


def round_walls_on():
    """Round walls (a hole, a boss, a rounded corner) are drafted too; off: only flat faces are, as before."""
    if AS_SAVED[0]:
        return False
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PartingRoundDraft", True)
    except Exception:
        return True


def _is_plane(face):
    return face.Surface.__class__.__name__ == "Plane"


def _turned_round(solid, source, face, edges, pivot_point, d, angle, steps="Perpendicular steps"):
    """solid with one round wall (a cylinder along the pull, a face of source) leaning in by angle: it
    becomes a cone that has the wall's own radius at the height of pivot_point, bounded by the face's own
    outline pushed straight through the wall. edges: the face's parting edges (Tapered steps lean there)."""
    import Part
    surface = face.Surface
    axis = App.Vector(surface.Axis)
    axis.normalize()
    if surface.__class__.__name__ != "Cylinder" or abs(abs(axis.dot(d)) - 1.0) > 1e-9:
        raise RuntimeError("A round face along the parting lines does not run along the direction of pull: "
                           "it cannot be drafted.")
    heights = [_height(e, d) for e in edges]
    if heights and max(heights) - min(heights) > 1e-6:
        raise RuntimeError("The parting lines on a round face must be at one height.")
    t = math.tan(math.radians(angle))
    radius = surface.Radius
    centre = App.Vector(surface.Center)
    zero = pivot_point.dot(d)                       # here the wall keeps its radius
    u0, u1, _v0, _v1 = face.ParameterRange
    ends = [v.Point.dot(d) for v in face.Vertexes] + [e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter)
                                                                * k / 8.0).dot(d) for e in face.Edges for k in range(9)]
    low, high = min(ends), max(ends)
    um = 0.5 * (u0 + u1)
    out_n = App.Vector(face.normalAt(um, 0.5 * (_v0 + _v1)))
    start = surface.value(u0, 0.0) - centre
    start = start - axis * start.dot(axis)
    start.normalize()                               # radial, where the face begins
    middle = surface.value(um, 0.0) - centre
    middle = middle - axis * middle.dot(axis)
    side = 1.0 if out_n.dot(middle) > 0 else -1.0   # a boss (1) or a hole (-1)
    if App.Rotation(axis, math.degrees(um - u0)).multVec(start).getAngle(middle) > 1e-6:
        axis = axis * -1                            # a mirrored surface: it runs the other way round

    def lean(h):
        return radius - side * (h - zero) * t       # the drafted wall's radius at height h

    def corner(h):
        """(radius, height) of the drafted wall's end at height h. At the parting line a Tapered step runs from
        the old wall square to the drafted one, otherwise it is flat."""
        if steps == "Tapered steps" and heights and abs(heights[0] - h) < 1e-6:
            s, a = (h - zero) * math.sin(math.radians(angle)), math.radians(angle)
            return radius - side * s * math.cos(a), h - s * math.sin(a)
        return lean(h), h

    if min(lean(low), lean(high)) <= 1e-6:
        raise RuntimeError("The draft angle is too large for a round face of %.2f mm radius." % radius)

    def ring(points):
        """The solid the outline (radius, height) sweeps round the axis over the face's own angle."""
        base = centre - d * centre.dot(d)
        pts = [base + start * r + d * h for r, h in points]
        flat = Part.Face(Part.makePolygon(pts + pts[:1]))
        turn = math.degrees(u1 - u0)
        return flat.revolve(base, axis, 360.0 if turn > 360.0 - 1e-6 else turn)

    def solid_of(shape):
        shape = shape.Solids[0] if shape.Solids else Part.Solid(shape.Shells[0])
        if shape.Volume < 0:
            shape.reverse()
        return shape

    column = None
    level = all(min(abs(h - low), abs(h - high)) < 1e-6 for h in ends)
    if not level:                                   # an outline that is not two level circles
        reach = max(abs(lean(low) - radius), abs(lean(high) - radius)) * 1.01 + 1e-3
        column = [solid_of(face.makeOffsetShape(s * reach, 1e-6, fill=True)) for s in (-1.0, 1.0)]
    out = solid
    cuts, adds = [], []
    top, bottom = high, low
    if top > zero + 1e-9:                           # past the pivot the wall is pulled in
        a = max(bottom, zero)
        cuts.append([(radius, a), (radius, top), corner(top)] + ([corner(a)] if a > zero + 1e-9 else []))
    if bottom < zero - 1e-9:                        # before it, pushed out
        b = min(top, zero)
        adds.append([(radius, b), (radius, bottom), corner(bottom)] + ([corner(b)] if b < zero - 1e-9 else []))
    for shapes, cutting in ((cuts, True), (adds, False)):
        for points in shapes:
            tool = solid_of(ring(points))
            if column is not None and steps != "Tapered steps":
                kept = tool.common(column[0].fuse(column[1]))
                if abs(kept.Volume - tool.Volume) > 1e-9 * tool.Volume:     # (cut to itself, a thin ring could cut wrong, slowly)
                    tool = kept
            out = out.cut(tool) if cutting else out.fuse(tool)
    if out.isNull() or not out.isValid() or not out.Solids:
        raise RuntimeError("The draft could not be made.")
    return out


def walls_meet_on():
    """The walls along level parting lines are drafted together, and the faces beside them go on to them."""
    if AS_SAVED[0]:
        return False
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("PartingWallsMeet", True)
    except Exception:
        return True


def _on_one(face, faces):
    """face lies on the surface of one of faces."""
    kind = type(face.Surface).__name__
    points = [vertex.Point for vertex in face.Vertexes]
    u0, u1, v0, v1 = face.ParameterRange
    points += [face.valueAt(u0 + (u1 - u0) * a, v0 + (v1 - v0) * b) for a, b in ((0.3, 0.4), (0.7, 0.6))]
    for other in faces:
        surface = other.Surface
        if type(surface).__name__ != kind:
            continue
        try:
            if all(surface.value(*surface.parameter(point)).distanceToPoint(point) < 1e-5 for point in points):
                return True
        except Exception:
            continue
    return False


def _still(face, shape):
    """The face of shape that face has become, perhaps trimmed by the walls drafted before it; None when it is gone."""
    faces = shape.Faces
    same = next((g for g in faces if face.isSame(g)), None)
    if same is not None:
        return same
    u0, u1, v0, v1 = face.ParameterRange
    point = face.CenterOfMass if _is_plane(face) else face.valueAt((u0 + u1) / 2.0, (v0 + v1) / 2.0)
    return next((g for g in faces if g.distToShape(face)[0] < 1e-6 and _on_one(g, [face]) and g.isInside(point, 1e-6, True)), None)


def _flat_walls(solid, faces, height, d, angle, line=None):
    """solid with flat walls leaning from the level height on, where nothing but flat faces round outer corners stands beside
    them: a wall that leans in loses all that stands outside its new plane, one that leans out grows up to the planes beside
    it. FreeCAD's own Draft gives up where one of these faces ends on the way. None for any other wall.
    line: (point, direction) of a parting line that climbs. The one wall of faces then turns about it, and what is above or
    below is seen square to it."""
    import Part
    along = d
    if line is not None:
        n = App.Vector(faces[0].normalAt(0, 0))
        turning = _hinge(n, d, line, angle)
        if turning is None or abs(line[1].dot(n)) > 1e-7:
            return None
        along = App.Vector(line[1]).cross(n).normalize()
        if along.dot(d) < 0:
            along = along * -1
        height = line[0].dot(along)
    reach = solid.BoundBox.DiagonalLength * 2 + 10.0

    def half(point, normal, depth, wide=2.0):
        """The space in front of a plane."""
        sheet = Part.makePlane(reach * wide, reach * wide)
        sheet.Placement = App.Placement(App.Vector(), App.Rotation(App.Vector(0, 0, 1), normal))
        sheet.translate(point - sheet.CenterOfMass)
        return sheet.extrude(normal * depth)

    def plane(face):
        """(a point of the wall's new plane, its normal); of a face that isn't drafted, as it is."""
        n = App.Vector(face.normalAt(0, 0))
        if not any(face.isSame(g) for g in faces):
            return face.CenterOfMass, n
        point = face.CenterOfMass
        turn = App.Rotation(n.cross(d), angle) if line is None else App.Rotation(*turning)
        return point + along * (height - point.dot(along)), turn.multVec(n)

    cuts, adds = [], []
    for face in faces:
        if not _is_plane(face) or abs(face.normalAt(0, 0).dot(d)) > 1e-7:
            return None
        n = App.Vector(face.normalAt(0, 0))
        levels = [vertex.Point.dot(along) for vertex in face.Vertexes]
        inwards = min(levels) > height - 1e-6
        if not inwards and max(levels) > height + 1e-6:
            return None
        beside = []
        for edge in face.Edges:
            middle = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
            if abs(middle.dot(along) - height) < 1e-6:
                continue                        # the parting line
            other = next((g for g in solid.ancestorsOfType(edge, Part.Face) if not g.isSame(face)), None)
            if other is None or not _is_plane(other):
                return None
            into = App.Vector(edge.tangentAt(edge.FirstParameter)).cross(n).normalize()
            if not face.isInside(middle + into * 1e-3, 1e-6, True):
                into = into * -1
            if other.normalAt(0, 0).dot(into) > -1e-6:
                return None                     # an inner corner
            beside.append(other)
        point, leaning = plane(face)
        if inwards:
            skins = [face.extrude(n * -deep) for deep in ((1e-4,) if line is None else (1e-4, 1e-3, 1e-2))]
            for wide in (2.0, 1.43, 2.71):      # OpenCascade now and then finds nothing: once more with another room
                room = half(point, leaning, reach, wide).common(half(point, along, reach, wide))
                for other in beside:            # not what stands on a ledge at the wall's end
                    at, out_of = other.CenterOfMass, App.Vector(other.normalAt(0, 0))
                    if all((vertex.Point - at).dot(out_of) < 1e-6 for vertex in face.Vertexes):
                        room = room.common(half(at, out_of, -reach, wide))
                pieces = [piece for piece in solid.common(room).Solids if any(piece.common(skin).Volume > 1e-4 * skin.Volume for skin in skins)]
                if pieces:
                    break
            else:
                return None
            cuts += pieces
        else:
            room = half(point, leaning, -reach).common(half(point, n, reach)).common(half(point, along, -reach))
            for other in beside:
                room = room.common(half(*plane(other), -reach))
                turn = n.cross(other.normalAt(0, 0)).dot(d)
                if abs(turn) < 1e-6:
                    continue
                for next_one in solid.Faces:    # where the face between them ends, the wall meets the next one
                    if not _is_plane(next_one) or next_one.isSame(face) or next_one.isSame(other):
                        continue
                    on = next_one.normalAt(0, 0)
                    if n.cross(on).dot(d) * turn > 1e-6 and other.normalAt(0, 0).cross(on).dot(d) * turn > 1e-6 \
                            and any(x.isSame(y) for x in next_one.Edges for y in other.Edges):
                        room = room.common(half(*plane(next_one), -reach))
            adds += room.Solids
    out = solid.fuse(adds) if adds else solid
    return tidy(out.cut(cuts) if cuts else out)


def _runs_on(solid, faces):
    """The edges where a wall runs on smoothly into a face that isn't drafted (the other half of a wall that is parted in
    the middle): FreeCAD's own Draft would take that one along."""
    import Part
    found = []
    for face in faces:
        for edge in face.Edges:
            middle = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
            for other in solid.ancestorsOfType(edge, Part.Face):
                if any(other.isSame(g) for g in faces):
                    continue
                try:
                    if other.normalAt(*other.Surface.parameter(middle)).dot(face.normalAt(*face.Surface.parameter(middle))) > 1 - 1e-6:
                        found.append(edge)
                except Exception:
                    found.append(edge)
    return found


def _walls_meet(solid, edges, jobs, tangent):
    """solid with the walls of all jobs drafted by FreeCAD's own Draft, those of one height and angle at once: a rib,
    a rounding or the next wall then ends on the leaning wall itself. None where that can't be done: the old way then goes wall
    by wall, and only there Allow reduced angle takes a smaller one."""
    import Part
    groups = []         # [height, pull, angle, faces]
    for f, point, d, a, _line in jobs:
        for face in (_tangent_grow(solid, [f], d) if tangent else [f]):
            surface = face.Surface
            if abs(face.normalAt(0, 0).dot(d)) > 1e-7 if _is_plane(face) else (
                    type(surface).__name__ != "Cylinder" or abs(abs(surface.Axis.dot(d)) - 1.0) > 1e-9):
                return None                     # it leans already: the old way turns it further by the angle
            height = point.dot(d)
            own = [e for e in edges if any(e.isSame(x) for x in face.Edges)]
            if any(abs(e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k / 8.0).dot(d) - height) > 1e-6
                   for e in own for k in range(9)):
                return None                     # a line that climbs or steps: the wall turns about it, not about a level
            group = next((g for g in groups if abs(g[0] - height) < 1e-6 and g[1] == d and abs(g[2] - a) < 1e-12), None)
            if group is None:
                group = [height, d, a, []]
                groups.append(group)
            if not any(face.isSame(g) for g in group[3]):
                group[3].append(face)
    out = solid
    try:
        for height, d, a, faces in groups:
            live = [_still(face, out) for face in faces]
            if None in live:
                return None
            try:
                if _runs_on(out, live):
                    raise RuntimeError("The draft could not be made.")
                leaning = _draft(out, live, d * height, d, a, own=True)
            except Exception:                   # a face beside a wall ends on the way, or runs on into it
                if walls_carry_on():
                    from . import movedwalls
                    out = movedwalls.draft(out, live, height, d, a)
                    continue
                flat = [face for face in live if _is_plane(face)]
                bent = [face for face in live if not _is_plane(face)]
                if not flat or any(x.isSame(y) for f in flat for x in f.Edges for g in bent for y in g.Edges):
                    raise
                if bent and _runs_on(out, bent):
                    raise
                leaning = _draft(out, bent, d * height, d, a, own=True) if bent else out
                flat = [_still(face, leaning) for face in flat]
                leaning = _flat_walls(leaning, flat, height, d, a) if None not in flat else None
                if leaning is None:
                    raise
            out = leaning
    except Exception:
        return None
    if len(out.Solids) == len(solid.Solids) and all(
            out.distToShape(Part.Vertex(e.valueAt((e.FirstParameter + e.LastParameter) / 2.0)))[0] < 1e-5 for e in edges):
        return out
    return None


def _about(solid, face, d, angle, line):
    """solid with one flat wall turned about its line that climbs. Seen along the wall and square to that line it is a level
    draft, also of a wall that leans already. None where that can't be done."""
    if not walls_carry_on():
        return None
    from . import movedwalls
    try:
        n = App.Vector(face.normalAt(0, 0))
        axis, turn = _hinge(n, d, line, angle)
        along = axis.cross(n) * (1.0 if turn > 0 else -1.0)
        if abs(turn) < 1e-7:
            return solid.copy()
        return movedwalls.draft(solid, [face], line[0].dot(along.normalize()), along, abs(turn), strict=True)
    except Exception as _fw_err:
        _fw_log("partingdraft.py:about", _fw_err)
        return None


def _drawn_again(solid, edge):
    """(solid, its edge) with a straight parting line back on the flat wall whose two halves were joined after the draft
    of the wall beside it. As long as the wall is wide by now. (solid, None) where that can't be done."""
    import Part
    line = _edge_line(edge)
    if line is None:
        return solid, None
    try:
        middle, reach = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0), solid.BoundBox.DiagonalLength + 10.0
        for face in solid.Faces:
            if _is_plane(face) and face.isInside(middle, 1e-6, False) and abs(line[1].dot(face.normalAt(0, 0))) < 1e-7:
                piece = next(g for g in face.common(Part.makeLine(middle - line[1] * reach, middle + line[1] * reach)).Edges
                             if g.distToShape(Part.Vertex(middle))[0] < 1e-6)
                parts = [g for g in solid.generalFuse([piece])[0].Solids]
                if len(parts) == 1 and parts[0].isValid() and abs(parts[0].Volume - solid.Volume) < 1e-6 * solid.Volume:
                    return parts[0], next(g for g in parts[0].Edges if g.distToShape(Part.Vertex(middle))[0] < 1e-6
                                          and abs(g.tangentAt(g.FirstParameter).dot(line[1])) > 1 - 1e-9)
    except Exception as _fw_err:
        _fw_log("partingdraft.py:drawn again", _fw_err)
    return solid, None


def _leans_out(edge, jobs):
    """How much the wall of this parting line grows: walls that lose go first, the others then end on them."""
    most = 0.0
    for face, _point, d, angle, line in jobs:
        if line is None or not _is_plane(face) or not any(edge.isSame(x) for x in face.Edges):
            continue
        try:
            n, middle = App.Vector(face.normalAt(0, 0)), edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
            turning = _hinge(n, d, line, angle)
            along, turn = (n.cross(d).cross(n) * -1.0, angle) if turning is None else (turning[0].cross(n), turning[1])
            most = max(most, (middle - face.CenterOfMass).dot(along) * turn)
        except Exception as _fw_err:
            _fw_log("partingdraft.py:leans out", _fw_err)
    return most


def _turned_walls(solid, edge, line, ways, d, tangent, last):
    """solid with the walls on one or both sides of a line that climbs turned about it; ways: (pull, angle, other side).
    last: also the way that only knows outer corners. None where that can't be done."""
    out = None
    for pull, angle, other in ways:
        now = out or solid
        if out is not None:
            edge = next((g for g in now.Edges if _same_edge(edge, g)), None)
            if angle and edge is None:
                return None
        face = drafted_face(now, edge, d, other) if angle else None
        if face is None:
            continue
        if not _is_plane(face) or tangent and len(_tangent_grow(now, [face], pull)) > 1:
            return None
        out = _about(now, face, pull, angle, line)
        if out is None and last and not (walls_carry_on() and _inner_corner(now, face, [edge])):
            out = _flat_walls(now, [face], None, pull, angle, line)
        if out is None:
            return None
    return out


def _inner_corner(solid, face, lines):
    """True when flat walls meet this one in an inner corner."""
    import Part
    n = App.Vector(face.normalAt(0, 0))
    for edge in face.Edges:
        if any(edge.isSame(line) for line in lines):
            continue
        other = next((g for g in solid.ancestorsOfType(edge, Part.Face) if not g.isSame(face)), None)
        if other is None or not _is_plane(other):
            continue
        middle = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2.0)
        into = App.Vector(edge.tangentAt(edge.FirstParameter)).cross(n).normalize()
        if not face.isInside(middle + into * 1e-3, 1e-6, True):
            into = into * -1
        if other.normalAt(0, 0).dot(into) > 1e-6:
            return True
    return False


def _at_inner_corner(solid, edge, edges, jobs):
    return any(_is_plane(f) and any(edge.isSame(x) for x in f.Edges) and _inner_corner(solid, f, edges) for f, _p, _d, _a, _line in jobs)


def _one_by_one(solid, edges, jobs, pull_point, d, angle, mode, others, tangent, steps, angle2, reduced, corners_last=False):
    """solid with walls along lines that climb drafted one after the other, each as wide as the walls before have made it,
    so that two of them meet at their corner. None where that can't be done: every wall has to have one line of its own,
    and that line has to be there still when its turn comes. corners_last: the walls of an inner corner after all the others."""
    climbs = lambda line: line is not None and abs(line[1].dot(d)) > 1e-9
    if not _tops_stay() or not any(climbs(line) for _f, _p, _d, _a, line in jobs):
        return None
    if any(sum(any(e.isSame(x) for x in f.Edges) for e in edges) != 1 for f, _p, _d, _a, _line in jobs):
        return None
    import Part
    from . import movedwalls
    carry = walls_carry_on()
    # once one wall of an inner corner leans in, a step stands between the two, and the corner looks like an outer one, where
    # all that is outside of the new plane goes, also from the other leg of the part
    if not carry and any((f.CenterOfMass - p).dot(dd) > 0 and _is_plane(f) and _inner_corner(solid, f, edges) for f, p, dd, _a, _line in jobs):
        return None
    out, waiting, tried = solid, sorted(edges, key=lambda e: _leans_out(e, jobs)) if carry else list(edges), 0
    if corners_last:
        waiting.sort(key=lambda e: _at_inner_corner(solid, e, edges, jobs))
    while waiting:
        e = waiting.pop(0)
        live = next((g for g in out.Edges if _same_edge(e, g)), None)
        if live is None and carry:
            out, live = _drawn_again(out, e)
        if live is None:
            return None
        movedwalls.WALL[0] = movedwalls.mark(solid, e)
        theirs = [live] if any(e.isSame(o) for o in others) else []
        try:
            made, line = None, _edge_line(live)
            both = bool(angle2) and all(drafted_face(out, live, d, k) for k in (False, True))
            if climbs(line) and (carry or not both):
                made = _turned_walls(out, live, line, ((d, angle, bool(theirs)), (d * -1, angle2, not theirs)), d, tangent, not carry or tried >= len(waiting))
                if made is None and carry and tried < len(waiting):
                    waiting.append(e)               # once more when the walls beside it are done
                    tried += 1
                    continue
                if made is not None and not (made.isValid() and len(made.Solids) == len(solid.Solids) and made.distToShape(
                        Part.Vertex(live.valueAt((live.FirstParameter + live.LastParameter) / 2.0)))[0] < 1e-5):
                    made = None
            if made is None:
                if len(edges) == 1:
                    return None
                made = parting_draft(out, [live], pull_point, d, angle, mode, theirs, tangent, steps, angle2, reduced)
            out, tried = made, 0
        except Exception as _fw_err:
            _fw_log("partingdraft.py:one by one", _fw_err)
            return None
        finally:
            movedwalls.WALL[0] = ""
    return out


def _all_at_once(solid, jobs, tangent):
    try:
        if not _corners_move() or tangent and any(len(_tangent_grow(solid, [face], d)) > 1 for face, _p, d, _a, _line in jobs):
            return None
        return _corners_moved(solid, jobs)
    except Exception as _fw_err:
        _fw_log("partingdraft.py:all at once", _fw_err)
        return None


def _corners_moved(solid, jobs):
    """solid with all these flat walls turned at once: every corner goes to where the planes of its faces meet now. Where an edge would
    turn round on the way, because a wall gets no wider than a point there, the two faces at its ends meet instead. None where a
    corner of more than three faces comes apart, a face is used up, or a face that isn't flat would change."""
    import Part
    from . import movedwalls
    faces = solid.Faces
    planes, moved = [(face.CenterOfMass, App.Vector(face.normalAt(0, 0))) if _is_plane(face) else None for face in faces], set()
    for face, _point, d, angle, line in jobs:
        number = next((i for i, g in enumerate(faces) if g.isSame(face)), None)
        if number is None or number in moved or line is None or planes[number] is None:
            return None
        n = planes[number][1]
        turning = _hinge(n, d, line, angle)
        planes[number] = line[0], (App.Rotation(n.cross(d), angle) if turning is None else App.Rotation(*turning)).multVec(n)
        moved.add(number)

    class Table:                                    # the parts of a solid by what they are, not by their direction
        def __init__(self, shapes):
            self.rows = {}
            for i, shape in enumerate(shapes):
                self.rows.setdefault(shape.hashCode(), []).append((i, shape))

        def __getitem__(self, shape):
            return next(i for i, other in self.rows[shape.hashCode()] if other.isSame(shape))
    corners, lines = solid.Vertexes, solid.Edges
    corner_of, line_of, around = Table(corners), Table(lines), [set() for _ in corners]
    for i, face in enumerate(faces):
        for vertex in face.Vertexes:
            around[corner_of[vertex]].add(i)
    points = [vertex.Point for vertex in corners]

    def meeting(its, base):
        """Where the planes of these faces meet, or None. base: near there, so that nothing gets lost far from the origin."""
        if any(planes[i] is None for i in its):
            return None
        best = max(itertools.combinations(sorted(its), 3), default=None,
                   key=lambda t: abs(planes[t[0]][1].cross(planes[t[1]][1]).dot(planes[t[2]][1])))
        if best is None:
            return None
        (p, a), (q, b), (r, c) = (planes[i] for i in best)
        whole = a.cross(b).dot(c)
        if abs(whole) < 1e-7:
            return None
        at = base + (b.cross(c) * (p - base).dot(a) + c.cross(a) * (q - base).dot(b) + a.cross(b) * (r - base).dot(c)) / whole
        return at if all(abs((at - planes[i][0]).dot(planes[i][1])) < 1e-6 for i in its) else None
    gone = [False] * len(corners)
    for k, its in enumerate(around):
        if its & moved:
            at = meeting(its, points[k])
            if at is None:
                return None
            gone[k], points[k] = (at - points[k]).Length > 1e-9, at
    # the borders of the faces that change, each a ring of corners with the face on its left (a hole in it on its right)
    rings, edge_at = [], {}
    for number, line in enumerate(lines):
        ends = [corner_of[vertex] for vertex in line.Vertexes]
        if len(ends) == 2 and movedwalls._straight(line):
            if frozenset(ends) in edge_at:
                return None
            edge_at[frozenset(ends)] = number
        elif any(gone[k] for k in ends):
            return None

    def area(ring, normal, at):
        return sum(((at(a) - at(ring[0])).cross(at(b) - at(ring[0])).dot(normal) for a, b in zip(ring, ring[1:])), 0.0)
    for i, face in enumerate(faces):
        if i not in moved and not any(gone[corner_of[vertex]] for vertex in face.Vertexes):
            continue
        for wire in face.Wires:
            if not any(gone[corner_of[vertex]] for vertex in wire.Vertexes):
                rings.append((i, wire, None))
                continue
            ring = [corner_of[vertex] for vertex in wire.OrderedVertexes]
            if len(ring) != len(wire.Edges) or len(set(ring)) != len(ring):
                return None
            outer = wire.isSame(face.OuterWire)
            if (area(ring, App.Vector(face.normalAt(0, 0)), lambda k: corners[k].Point) > 0) != outer:
                ring.reverse()
            rings.append((i, outer, ring))
    pairs = lambda ring: zip(ring, ring[1:] + ring[:1])
    for _again in range(len(lines)):
        turned = next(((a, b) for _i, _outer, ring in rings if ring for a, b in pairs(ring) if a < len(corners) and b < len(corners) and (
            points[b] - points[a]).dot(corners[b].Point - corners[a].Point) <= 0), None)
        if turned is None:
            break
        a, b = turned
        both, one, other = around[a] & around[b], around[a] - around[b], around[b] - around[a]
        if len(both) != 2 or len(one) != 1 or len(other) != 1:
            return None
        news = {}
        for i in both:                              # (each of the two faces keeps one corner there)
            at = meeting({i} | one | other, points[a])
            if at is None:
                return None
            news[i] = len(points)
            points.append(at)
            around.append({i} | one | other)
        for number, (i, _outer, ring) in enumerate(rings):
            if not ring or not {a, b} & set(ring):
                continue
            if i in both:
                ring[ring.index(a)] = news[i]
                ring.remove(b)
            else:
                k = ring.index(a if a in ring else b)
                before = around[ring[k - 1]]
                order = sorted(both, key=lambda x: x not in before)     # first the corner with the face that the ring comes along
                ring[k:k + 1] = [news[x] for x in order]
            if len(ring) < 3:
                return None
    else:
        return None
    new_corner = [vertex if not gone[k] else Part.Vertex(points[k]) for k, vertex in enumerate(corners)] + [
        Part.Vertex(at) for at in points[len(corners):]]
    new_line = {}

    def line_between(a, b):
        key = frozenset((a, b))
        if key not in new_line:
            old = edge_at.get(key)
            new_line[key] = lines[old] if old is not None and not gone[a] and not gone[b] else Part.Edge(new_corner[a], new_corner[b])
        return new_line[key]
    made = []
    for i, face in enumerate(faces):
        own = [(outer, ring) for number, outer, ring in rings if number == i]
        if not own:
            made.append(face)
            continue
        normal, wires = planes[i][1], []
        for outer, ring in own:
            if ring is None:
                wires.append(outer)
                continue
            if min((points[a] - points[b]).Length for a, b in pairs(ring)) < 1e-5 or (area(ring, normal, lambda k: points[k]) > 0) != outer:
                return None
            wires.append(Part.Wire([line_between(a, b) for a, b in pairs(ring)]))
        flat = Part.Face(Part.Plane(planes[i][0], normal), wires[0]) if len(wires) == 1 else Part.makeFace(wires, "Part::FaceMakerBullseye")
        if not flat.isValid() or len(flat.Faces) != 1:
            return None
        flat = flat.Faces[0]
        if flat.normalAt(0, 0).dot(normal) < 0:
            flat.reverse()
        made.append(flat)
    out = Part.Solid(Part.Shell(made))
    if out.Volume < 0:
        out.reverse()
    if not out.isValid() or not out.isClosed() or len(out.Faces) != len(faces):
        return None
    try:
        out.check(True)                             # a wall that comes through another one, far from its own edges
    except ValueError:
        return None
    # the names of the old faces, edges and corners go on to the new ones: what comes after the draft keeps its edges. The ones that
    # stay have to be told too (a hole): mapShapes takes the names of all that it isn't told
    same = list(zip(faces, made))
    same += [(line, line) for line in lines if not any(gone[corner_of[vertex]] for vertex in line.Vertexes)]
    same += [(lines[edge_at[key]], new) for key, new in new_line.items() if key in edge_at and not new.isSame(lines[edge_at[key]])]
    same += [(corner, corner) for k, corner in enumerate(corners) if not gone[k]]
    same += [(corners[k], new_corner[k]) for k in range(len(corners)) if gone[k] and any(k in ring for _i, _outer, ring in rings if ring)]
    out.mapShapes([], same, "DFT")
    return out


def _runs_over(one, other, edge):
    """Two faces go smoothly on into each other at their edge."""
    at = edge.valueAt((edge.FirstParameter + edge.LastParameter) / 2)
    a, b = (face.normalAt(*face.Surface.parameter(at)) for face in (one, other))
    return abs(a.dot(b)) > 0.999


def _looked_at(solid, edges, jobs):
    """True for a draft that _no_rest can tell from a wrong one."""
    if not walls_carry_on() or not any(line is not None and abs(line[1].dot(d)) > 1e-9 for _f, _p, d, _a, line in jobs):
        return False
    if any(line is None or not _is_plane(f) or sum(any(e.isSame(x) for x in f.Edges) for e in edges) != 1 for f, _p, _d, _a, line in jobs):
        return False
    # a wall that gets wider past a rounding beside it leaves a ledge there, and that is right; a hole leaves none
    bent = [face for face in solid.Faces if not _is_plane(face)]
    return not any(x.isSame(y) and _runs_over(f, face, x) for f, _p, _d, _a, _line in jobs for x in f.Edges for face in bent for y in face.Edges)


def _no_rest(out, solid, edges, jobs, reduced):
    """After walls turned about lines that climb, every flat face lies on one of the old part or on a drafted plane, there with
    the part behind it. Anything else is a rest that a wall left behind. (See _looked_at for the parts it can tell of.)"""
    if not _looked_at(solid, edges, jobs):
        return True                             # a line that steps leaves steps in its wall, and they are right
    old = [(face.CenterOfMass, App.Vector(face.normalAt(0, 0))) for face in solid.Faces
           if _is_plane(face) and not any(face.isSame(wall) for wall, _p, _d, _a, _line in jobs)]
    planes = []
    for face, _point, d, angle, line in jobs:
        n = App.Vector(face.normalAt(0, 0))
        for part in (1.0, 0.5, 0.25, 0.125) if reduced else (1.0,):
            try:
                turning = _hinge(n, d, line, angle * part)
            except RuntimeError:                # too steep a line for this angle, not for a smaller one
                continue
            planes.append((line[0], (App.Rotation(n.cross(d), angle * part) if turning is None else App.Rotation(*turning)).multVec(n)))

    def on(face, at, normal):
        return all(abs((vertex.Point - at).dot(normal)) < 1e-4 for vertex in face.Vertexes)
    return all(any(on(face, *plane) for plane in old) or any(
        App.Vector(face.normalAt(0, 0)).dot(normal) > 0 and on(face, at, normal) for at, normal in planes)
        for face in out.Faces if _is_plane(face)) and all(_is_plane(face) or _on_one(face, solid.Faces) for face in out.Faces)


def parting_draft(solid, edges, pull_point, d, angle, mode, others=(), tangent=False,
                  steps="Tapered steps", angle2=None, reduced=False):
    """solid drafted along its parting edges (edges of solid); others: the edges whose other
    face is drafted; angle2: Direction 2, the faces on the other side of the parting lines
    drafted the other way; reduced: Allow reduced angle (a smaller angle when it cannot be
    made at the full one)."""
    import math
    import Part
    jobs = []           # [face, pivot point, direction, angle]
    for e in edges:
        other = any(e.isSame(o) for o in others)
        for which, (dd, a) in enumerate(((d, angle), (d * -1, angle2))):
            if a is None:
                continue
            f = drafted_face(solid, e, d, other != (which == 1))
            if f is None:
                continue
            line = None
            if mode == "Step Draft":
                point = pull_point
            else:
                line = _edge_line(e)
                point = line[0] if line else e.CenterOfMass
                if line is None:
                    hs = [e.valueAt(e.FirstParameter + (e.LastParameter - e.FirstParameter) * k / 4.0).dot(dd)
                          for k in range(5)]
                    if max(hs) - min(hs) > 1e-6:
                        raise RuntimeError("A curved parting line has to be level (square to the direction "
                                           "of pull); a straight one may climb.")
            job = next((j for j in jobs if j[0].isSame(f) and j[2] == dd), None)
            if job is None:
                jobs.append([f, point, dd, a, line])
            elif mode != "Step Draft" and point.dot(dd) > job[1].dot(dd):
                job[1] = point          # a stepped parting line: the face turns about its edge nearest the pull
    if not jobs:
        if edges:
            raise RuntimeError("The faces along the parting lines are square, or nearly square, to the Direction of Pull. "
                               "Pick a direction across them (a side face or a plane through the part), or switch Other Face.")
        raise RuntimeError("Select parting lines.")
    if mode != "Step Draft" and walls_meet_on():
        out = _walls_meet(solid, edges, jobs, tangent)
        if out is not None:
            return out
        for corners_last in (False, True) if _looked_at(solid, edges, jobs) and any(
                _at_inner_corner(solid, e, edges, jobs) for e in edges) else (False,):
            out = _one_by_one(solid, edges, jobs, pull_point, d, angle, mode, others, tangent, steps, angle2, reduced, corners_last)
            if out is not None and _no_rest(out, solid, edges, jobs, reduced):
                return out
            if corners_last:
                out = _all_at_once(solid, jobs, tangent)
                if out is not None:
                    return out
    out = solid
    rounds = round_walls_on()
    bent = []
    done = []           # Along Tangent: a wall two parting lines lead to is drafted once
    for f, point, dd, a, line in jobs:
        faces = _tangent_grow(solid, [f], dd if rounds else None) if tangent else [f]
        for face in faces:
            if rounds and tangent:
                if any(face.isSame(g) and dd == e for g, e in done):
                    continue
                done.append((face, dd))
            if rounds and not _is_plane(face):
                tries = [a] + ([a / 2.0, a / 4.0, a / 8.0] if reduced else [])
                own = [e for e in edges if any(e.isSame(x) for x in face.Edges)]
                for k, value in enumerate(tries):
                    try:
                        out = _turned_round(out, solid, face, own, point, dd, value,
                                            steps if mode == "Step Draft" else "Perpendicular steps")
                        bent.append(face)
                        break
                    except Exception:
                        if k == len(tries) - 1:
                            raise
                continue
            live = next((g for g in out.Faces if _is_face(face, g)), None)
            if live is None:
                if rounds:
                    raise RuntimeError("One of the faces along the parting lines could not be drafted.")
                continue
            tries = [a] + ([a / 2.0, a / 4.0, a / 8.0] if reduced else [])
            last = None
            for value in tries:
                try:
                    out = _turned(out, live, point, dd, value, outward=False,
                                  steps=steps if mode == "Step Draft" else "Perpendicular steps",
                                  seam=edges, refine=False, line=line)
                    # no refine between faces: it would join the wall halves on either side of
                    # a parting line still to be drafted (the next face would be the whole wall)
                    last = None
                    break
                except Exception as error:
                    last = error
            if last is not None:
                # FreeCAD's own Draft as the fallback
                out = _draft(out, [live], point, dd, a, own=walls_meet_on())
    try:
        out = tidy(out)
    except Exception as _fw_err:
        _fw_log("partingdraft.py:345", _fw_err)
    if bent and mode != "Step Draft" and walls_meet_on():
        steps_at = _runs_on(solid, bent)        # beside a smooth neighbour that stays, a step is all there can be
        rounds_now = [g for g in out.Faces if not _is_plane(g) and not _on_one(g, solid.Faces)]
        # only what stands at a round wall: a stepped line leaves a step in a flat wall, and that one is right
        notches = [g for g in out.Faces if _is_plane(g) and abs(g.normalAt(0, 0).dot(d)) < 1e-6
                   and any(x.isSame(y) for x in g.Edges for r in rounds_now for y in r.Edges)
                   and not any(g.distToShape(e)[0] < 1e-6 for e in steps_at) and not _on_one(g, solid.Faces)]
        if notches:
            raise RuntimeError("The faces beside a round wall can't go on to it at this draft angle.")
    solids = [s for s in out.Solids if s.Volume > 1e-6 * out.Volume]   # E13-24: tapered steps can leave
    if len(solids) == 1:                                       # zero-volume slivers behind
        out = solids[0]
    elif len(solids) > 1 and len(solids) < len(out.Solids):
        out = bodynames.compound(solids)
    if mode != "Step Draft" and walls_meet_on() and not tangent and not _no_rest(out, solid, edges, jobs, reduced):
        moved = _all_at_once(solid, jobs, tangent)
        if moved is not None:
            return moved
        raise RuntimeError("The walls along these parting lines can't end on each other at this draft angle.")
    return out


class PartingDraftFeature:
    def __init__(self, obj):
        self.setup(obj)
        obj.Proxy = self

    def setup(self, obj):
        props = obj.PropertiesList
        if "Base" not in props:
            obj.addProperty("App::PropertyLinkSub", "Base", "Draft", "Parting lines")
        if "PullPlane" not in props:
            obj.addProperty("App::PropertyLinkSub", "PullPlane", "Draft", "Direction of pull")
        if "Angle" not in props:
            obj.addProperty("App::PropertyAngle", "Angle", "Draft", "Draft angle")
            obj.Angle = 1.0
        if "Reversed" not in props:
            obj.addProperty("App::PropertyBool", "Reversed", "Draft", "Reverse the direction of pull")
        if "Mode" not in props:
            obj.addProperty("App::PropertyEnumeration", "Mode", "Draft", "Type of draft")
            obj.Mode = list(MODES)
        if "OtherFaces" not in props:
            obj.addProperty("App::PropertyStringList", "OtherFaces", "Draft",
                            "Parting edges whose other face is drafted")
        if "AlongTangent" not in props:
            obj.addProperty("App::PropertyBool", "AlongTangent", "Draft", "Face propagation Along Tangent")
        if "Steps" not in props:
            obj.addProperty("App::PropertyEnumeration", "Steps", "Draft", "Step Draft: Tapered or Perpendicular steps")
            obj.Steps = list(STEPS)
        if "Direction2" not in props:
            obj.addProperty("App::PropertyBool", "Direction2", "Draft", "Draft the other side of the parting lines too")
        if "Angle2" not in props:
            obj.addProperty("App::PropertyAngle", "Angle2", "Draft", "Direction 2 draft angle")
            obj.Angle2 = 1.0
        if "Symmetric" not in props:
            obj.addProperty("App::PropertyBool", "Symmetric", "Draft", "Symmetrical Draft: Direction 2 uses the same angle")
        if "ReducedAngle" not in props:
            obj.addProperty("App::PropertyBool", "ReducedAngle", "Draft", "Allow reduced angle where the full one cannot be made")

    def execute(self, obj):
        base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
        if base is None or base.isNull():
            raise RuntimeError("Draft needs a part")
        if not obj.PullPlane:
            raise RuntimeError("Select a direction of pull.")
        from . import multiradius
        pobj, psubs = obj.PullPlane
        point, d = pull_of(pobj, psubs[0] if psubs else "")
        if obj.Reversed:
            d = d * -1
        _follow_names(obj)
        if any("?" in n for n in obj.OtherFaces):
            raise RuntimeError("A parting line with Other Face is gone or cut in two. Edit the draft and select it again.")
        from . import elementrefs
        source = obj.Base[0].Shape if obj.Base else base
        edges, others = [], []
        for sub in (obj.Base[1] if obj.Base else []):
            name = sub.split(".")[-1].lstrip("?")
            try:
                g = elementrefs.element(source, sub, (obj, "Base", obj.Base[0]))     # (lost: its number may be any edge now)
            except Exception as err:
                raise RuntimeError("Select %s again. Its reference has changed." % sub) from err
            if base.findSubShape(g)[0] == "Edge":
                b = g
            else:
                matches = (e for e in base.Edges if multiradius._same_edge(e, g))
                b = next(matches, None)
                if next(matches, None) is not None:
                    raise RuntimeError("More than one edge matches. Select the parting line on the current body.")
            if b is None:
                continue
            edges.append(b)
            if sub in obj.OtherFaces or name in obj.OtherFaces:
                others.append(b)
        angle2 = None
        if obj.Direction2:
            angle2 = obj.Angle.Value if obj.Symmetric else obj.Angle2.Value
        # older drafts passed over round walls without a word: such a file keeps its shape until it is edited
        AS_SAVED[0] = not getattr(obj, "RoundWalls", False)
        AS_BEFORE[0] = not getattr(obj, "WallsCarryOn", False)
        try:
            obj.Shape = parting_draft(base, edges, point, d, obj.Angle.Value, obj.Mode, others, obj.AlongTangent,
                                      str(obj.Steps), angle2, obj.ReducedAngle)
        finally:
            AS_SAVED[0] = AS_BEFORE[0] = False

    def onDocumentRestored(self, obj):
        self.setup(obj)
        obj.Proxy = self
        try:        # an older file: link the names while they still name the saved part
            _follow_names(obj)
        except Exception as _fw_err:
            _fw_log("partingdraft.py:restore", _fw_err)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class PartingDraftView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            icon = icons.family("FEATURES_DRAFT")
            if not icon.isNull():
                return icon
        except Exception as _fw_err:
            _fw_log("partingdraft.py:447", _fw_err)
        return ""

    def claimChildren(self):
        return []

    def setEdit(self, vobj, mode=0):
        if mode != 0:
            return None
        import FreeCADGui as Gui
        from . import filletpm
        if Gui.Control.activeDialog():
            return False
        return bool(filletpm.open_page(vobj.Object))

    def unsetEdit(self, vobj, mode=0):
        return True

    def doubleClicked(self, vobj):
        import FreeCADGui as Gui
        from . import filletpm
        if not Gui.Control.activeDialog():
            filletpm.open_page(vobj.Object)
        return True

    def dumps(self):
        return None

    def loads(self, state):
        return None


def setup_new(obj):
    PartingDraftFeature(obj)
    mark_round(obj)
    if App.GuiUp:
        PartingDraftView(obj.ViewObject)
    return obj


def _follow_names(obj):
    """OtherFaces names parting edges as text: they follow an edit before the draft (elementrefs)."""
    from . import elementrefs
    if not obj.Base:
        return
    source = obj.Base[0]

    def apply(moved):
        names = [moved.get((source.Name, n.split(".")[-1]), n) for n in obj.OtherFaces]
        if names != list(obj.OtherFaces):
            obj.OtherFaces = names
    elementrefs.follow(obj, lambda: [(source, n.split(".")[-1]) for n in obj.OtherFaces], apply)


def new(body, name="Draft"):
    label = None
    try:
        from . import naming
        label = naming.next_label(body.Document, "Draft")     # counted before it exists
    except Exception as _fw_err:
        _fw_log("partingdraft.py:492", _fw_err)
    obj = body.newObject(TYPE, name)
    setup_new(obj)
    if label:
        obj.Label = label
    return obj
