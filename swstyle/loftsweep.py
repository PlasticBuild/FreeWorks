# SPDX-License-Identifier: LGPL-2.1-or-later
"""Solid Loft and Sweep with the SolidWorks controls FreeCAD's Loft and Pipe do not have.

FreeCAD's PartDesign Loft takes profiles, Ruled and Closed; its Pipe takes a profile, a path, the
orientation modes and one guide. SolidWorks' Loft also has Start/End Constraints (Direction
Vector, Normal To Profile, Tangency To Face, Curvature To Face, with draft angle and tangent
length), Guide Curves, Centerline Parameters and Thin Feature; its Sweep has Circular Profile,
Specify Twist Value, Tangent to Adjacent Faces, Start/End tangency and Thin Feature, and the cut
versions have Feature Scope.

These are FreeWorks body features (simplefeature) built with the surface Loft/Sweep maths of
surfacepms, closed into solids (or thickened for Thin Feature) and added to or cut from the part.
FreeCAD's own Loft and Sweep pages keep working as before: choosing one of these controls on them
moves the feature over to this one, with its profiles, path and options carried across (one Undo
puts the FreeCAD feature back).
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

import math

import FreeCAD as App
import Part

from . import bodynames
from . import guidegrid
from . import guideloft
from . import loftends
from . import loftjoin
from . import offsetjoin
from . import ownframe
from . import simplefeature as sf
from . import skinnames
from . import surfacepms as sp
from . import sweepwall
from .simplefeature import Field
from .facemerge import tidy

try:
    import FreeCADGui as Gui
    from PySide import QtCore, QtWidgets
except ImportError:
    Gui = QtCore = QtWidgets = None

V = App.Vector
CONSTRAINTS = ("None", "Direction Vector", "Normal To Profile", "Tangency To Face", "Curvature To Face")
LOFT_ENDS = ("Default",) + CONSTRAINTS       # Default: three or more profiles
THIN_TYPES = ("One-Direction", "Mid-Plane", "Two-Direction")
SCOPES = ("All bodies", "Selected bodies")
# with Follow Path and 1st Guide Curve / Follow 1st and 2nd Guide Curves; Minimum Twist: a 3D path's None
SWEEP_TWISTS = sp.SWEEP_TWISTS[:1] + ("Minimum Twist",) + sp.SWEEP_TWISTS[1:]
SWEEP_DIRECTIONS = ("Direction 1", "Bidirectional", "Direction 2")
TANGENCY = ("None", "Path Tangent")
SECTION_COUNT = 21          # Show sections: sections evenly along the path, 1 at its start
CUT_PROFILES = tuple(sp.SWEEP_PROFILES) + ("Solid Profile",)     # Swept Cut's tool body (SolidWorks 2016+)


# --------------------------------------------------------------------------- picks
GROUP_PROP = "%sGroupEdges"


def kept_edges(obj, name):
    """The sketch edges a pick field keeps as they are ("Sketch.Edge1"): a SelectionManager group, or
    the edges of a FreeCAD path moved over to this feature."""
    return list(getattr(obj, GROUP_PROP % name, None) or [])


def keep_edges(obj, name, source, subs):
    """Marks (source, subs) of a pick field as a chosen group of the sketch's edges, not the whole
    sketch (features-465)."""
    prop = GROUP_PROP % name
    if prop not in obj.PropertiesList:
        obj.addProperty("App::PropertyStringList", prop, "Sweep",
                        "Edges of the sketch picked as a group for %s (SelectionManager): only these are used" % name)
        try:
            obj.setEditorMode(prop, 2)
        except Exception as _fw_err:
            _fw_log("loftsweep.py:keep_edges", _fw_err)
    setattr(obj, prop, ["%s.%s" % (source.Name, s) for s in subs if s])


def _sketch_part(source, subs):
    """True when subs name some, not all, of a sketch's edges."""
    try:
        edges = len(source.Shape.Edges)
    except Exception:
        return False
    names = {s for s in subs if s and s.startswith("Edge")}
    return bool(names) and len(names) < edges and len(names) == len([s for s in subs if s])


def _links(obj, name):
    """A pick field as a surfacepms link list, a pick on a sketch's edge standing for the whole sketch
    (SolidWorks takes the sketch as the profile, whichever of its lines is clicked). Edges kept as a
    group (SelectionManager, or a FreeCAD path's edges) stay as picked: before, a path of one line of
    a line-and-arc sketch swept along the arc as well (features-465)."""
    out, seen = [], set()
    kept = set(kept_edges(obj, name))
    items = getattr(obj, name, None) or []
    picked = {"%s.%s" % (source.Name, s) for source, subs in items
              for s in (subs if isinstance(subs, (list, tuple)) else [subs])}
    kept = kept if kept and picked == kept else set()      # a new click replaced the group: whole sketch again
    for source, subs in items:
        subs = subs if isinstance(subs, (list, tuple)) else [subs]
        if kept and subs and all(s and "%s.%s" % (source.Name, s) in kept for s in subs):
            for sub in subs:
                out.append((source, [sub]))
            continue
        if source.isDerivedFrom("Sketcher::SketchObject") or source.TypeId.startswith("Part::Part2D"):
            if source.Name not in seen:
                seen.add(source.Name)
                out.append((source, [""]))
            continue
        for sub in subs or [""]:
            out.append((source, [sub]))
    return out


class _Held:
    """A shape standing in for a picked object (a profile turned square to the path)."""
    TypeId = ""

    def __init__(self, shape):
        self.Shape = shape

    def isDerivedFrom(self, _kind):
        return False


SURFACE_DEFAULTS = {"MicroTolerance": False, "MergeSmooth": True, "GuideInfluence": "Global"}


class _Settings:
    """surfacepms' Loft/Sweep maths read their settings off a feature; this hands them ours, under
    the names they use, and catches the Shape they set."""

    def __init__(self, obj, **names):
        self.__dict__["_obj"], self.__dict__["_names"], self.__dict__["Shape"] = obj, names, None

    def __getattr__(self, name):
        if name in self._names:
            value = self._names[name]
            return value(self._obj) if callable(value) else value
        try:
            return getattr(self._obj, name)
        except AttributeError:
            # a setting surfacepms' surface has and this solid feature does not (MicroTolerance,
            # added to the Lofted Surface later): its default, off
            if name.startswith("_") or name in ("Proxy", "ViewObject"):
                raise
            return SURFACE_DEFAULTS.get(name)

    def __setattr__(self, name, value):
        self.__dict__[name] = value


# --------------------------------------------------------------------------- solid and thin
def _cap(wire):
    if isinstance(wire, Part.Vertex) or not wire.isClosed():
        return []
    try:
        return [Part.Face(wire)]
    except Exception:
        try:
            return Part.makeFilledFace(wire.Edges).Faces
        except Exception:
            return []


def _open_edges(skin):
    """The skin's open boundary (a seam of a round face is not open)."""
    shells = skin.Shells or [Part.makeShell(skin.Faces)]
    return [e for sh in shells for e in sh.getFreeEdges().Edges]


def _skin_ends(skin, ends):
    """The end profiles to cap the skin on. Where the skin's own open boundary runs round an end
    profile (a held loft's skin is built through points on it, within a micron or so), that boundary
    is used, so the caps share the skin's edges and the shell closes without sewing."""
    try:
        loops = [Part.Wire(es) for es in Part.sortEdges(_open_edges(skin))]
    except Exception:
        loops = []
    out = []
    for w in ends:
        pick = w
        if not isinstance(w, Part.Vertex) and w.isClosed():
            size = max(w.BoundBox.DiagonalLength, 1e-6)
            for lp in loops:
                # the length and the centre of a spline are rough, so they only sort out what is clearly another loop
                if (lp.isClosed() and abs(lp.Length - w.Length) < 1e-2 * size
                        and lp.CenterOfMass.distanceToPoint(w.CenterOfMass) < 1e-2 * size):
                    far = max(Part.Vertex(q).distToShape(w)[0] for e in lp.Edges for q in e.discretize(5))
                    if far < 1e-3 * size:
                        pick = lp
                        break
        out.append(pick)
    return out


def _solid(skin, ends):
    """The loft or sweep skin closed by flat faces on its end profiles."""
    if skin.Solids:
        return skin
    faces = list(skin.Faces)
    for w in _skin_ends(skin, ends):
        faces.extend(_cap(w))
    shell = Part.makeShell(faces)
    if shell.isClosed():
        solid = Part.Solid(shell)
        if solid.Volume < 0:
            solid.reverse()
        if not solid.isValid():
            solid.fix(1e-6, 1e-6, 1e-6)
        return solid
    try:
        from . import sewtol
        shell = sewtol.sew(shell)
    except Exception as _fw_err:
        _fw_log("loftsweep.py:170", _fw_err)
    shell = shell.Shells[0] if shell.Shells else shell
    if not shell.isClosed():
        try:                    # a loft through connectors: its strips meet within a micron or so
            from . import sewtol
            shell = sewtol.sewn(faces, 1e-3)
            shell = shell.Shells[0] if shell.Shells else shell
        except Exception as _fw_err:
            _fw_log("loftsweep.py:178", _fw_err)
    from . import safesolid
    solid = safesolid.solid(shell)
    if solid.Volume < 0:
        solid.reverse()
    if not solid.isValid():
        solid.fix(1e-6, 1e-6, 1e-6)
    return solid


def _sides(obj):
    """Thin Feature: how far the wall goes out from the profile, and how far in."""
    t1, t2 = float(obj.Thickness), float(getattr(obj, "Thickness2", 0.0))
    kind = obj.ThinType
    if kind == "Mid-Plane":
        out, back = t1 / 2.0, t1 / 2.0
    elif kind == "Two-Direction":
        out, back = t1, t2
    else:
        out, back = (0.0, t1) if obj.ThinReverse else (t1, 0.0)
    if out + back <= 0:
        raise RuntimeError("The thin feature thickness must be more than 0")
    return out, back


def _normals(links):
    """The normal of the sketch for each picked profile, None for one that is no sketch."""
    out = []
    for source, _sub in sp.items(links):
        sketch = source.isDerivedFrom("Sketcher::SketchObject")
        out.append(ownframe.placement(source).Rotation.multVec(V(0, 0, 1)) if sketch else None)
    return out


def _offset(wire, d):
    """A profile grown (d > 0) or shrunk in its own plane, corners kept sharp. d can be the Wall of an open one."""
    if abs(d) < 1e-12 or isinstance(wire, Part.Vertex):
        return wire
    if isinstance(d, sweepwall.Wall):
        return d.around(wire)
    if not _OLD_WALLS and wire.isClosed():
        return sweepwall.grown(wire, d)
    grown = wire.makeOffset2D(d, 2, False, False, False)
    return grown.Wires[0] if grown.Wires else grown


def _thin(obj, build, skin, ends):
    """Thin Feature: a wall of the set thickness, its ends left open. Closed profiles: the loft or
    sweep of the profiles grown, less the one of the profiles shrunk; open ones: the skin thickened."""
    out, back = _sides(obj)
    places = [] if _OLD_WALLS else sweepwall.planes(build)
    if places:
        wall = sweepwall.Wall(out, back, skin, places)
        made = build(wall)
        return skinnames.put_wall(obj, _solid(*made), _sources, made[1], wall.rows, ends)
    try:
        outer, inner = (skinnames.put(obj, _solid(*made), _sources, made[1], d, mark)
                        for mark, d, made in (("o", out, build(out)), ("i", -back, build(-back))))
        wall = outer.cut(inner)
        if wall.Solids and wall.isValid():
            return wall
    except sweepwall.WallError:
        raise
    except Exception as error:
        App.Console.PrintLog("FreeCAD: thin from offset profiles: %s\n" % error)
    skin = Part.makeShell(skin.Faces) if not isinstance(skin, Part.Shell) else skin
    start = offsetjoin.tried(skin, -back, 1e-6, False, False, 0, 0, False) if back > 0 else skin
    start = start.Shells[0] if start.Shells else start
    return offsetjoin.tried(start, out + back, 1e-6, False, False, 0, 0, True)


def _tool(obj, build):
    """The skin closed or thickened, and its end profiles."""
    # an open profile swept both ways gives no solid of its own: its wall is made from the skin of one way
    skin, ends = getattr(build, "one_way", build)(0.0)
    if skin is None or skin.isNull() or not skin.Faces:
        raise RuntimeError("The profiles give no shape")
    tool = _thin(obj, build, skin, ends) if getattr(obj, "Thin", False) else _solid(skin, ends)
    if not tool.Solids:
        raise RuntimeError("The profiles do not close into a solid: use Thin Feature or closed profiles")
    return tool, ends


def _tool_of_loops(obj, builds, loops):
    """_tool for a profile of several loops, builds[i] for loops[i]. A loop inside another is a hole in it, and one
    inside that hole is a boss again; with Thin Feature each loop has a wall of its own. Extrude does the same."""
    made = [_tool(obj, build) for build in builds]
    if getattr(obj, "Thin", False):
        return made[0][0].fuse([tool for tool, _ends in made[1:]]), []
    pieces, ends = [], []
    for i, holes in _nested(loops):
        piece = made[i][0]
        if holes:
            piece = piece.cut([made[k][0] for k in holes])
            if not piece.Solids or not piece.isValid():
                raise RuntimeError("The loops of the profile run into each other along the path")
        pieces.append(piece)
        ends += [Part.makeFace(list(wires), "Part::FaceMakerBullseye") for wires in zip(*(made[k][1] for k in [i] + holes))]
    return (pieces[0].fuse(pieces[1:]) if len(pieces) > 1 else pieces[0]), ends


def _nested(loops):
    """[(i, [the loops that are holes in loop i])] of closed loops in one plane, for the ones that hold material."""
    faces = [Part.Face(w) for w in loops]
    around = [{k for k, face in enumerate(faces) if k != i and face.isInside(w.Vertexes[0].Point, 1e-7, True)}
              for i, w in enumerate(loops)]
    return [(i, [k for k, more in enumerate(around) if i in more and len(more) == len(around[i]) + 1])
            for i in range(len(loops)) if len(around[i]) % 2 == 0]


def _sources(obj):
    """[(name, shape)] of what the feature is made from, for the names of its faces and edges."""
    return [(source.Name, ownframe.shape(source)) for source in dict.fromkeys(
        source for field in ("Profiles", "Profile", "Path", "Guides", "Centerline") for source, _subs in _links(obj, field))]


# not empty: the walls of Thin Features are made as the builds up to 0.6.0 made them
_OLD_WALLS = []
_WALL_READ = {}         # (document, feature) -> its wall's settings in the file it was read from


def _wall_settings(obj):
    return float(obj.Thickness), float(getattr(obj, "Thickness2", 0.0)), str(obj.ThinType), bool(obj.ThinReverse)


def _wall_read(obj):
    """The file is open. A wall as older builds made it stays only as long as its settings do: such a one could be the same for
    every thickness, and then its shape doesn't tell that the thickness was changed, by an equation or in a configuration."""
    key = obj.Document.Name, obj.Name
    if getattr(obj, "Thin", False):
        _WALL_READ[key] = _wall_settings(obj)
    else:
        _WALL_READ.pop(key, None)


def _keeps_old_walls(finish):
    """finish(), and for a Thin Feature that was saved with a wall as older builds made it, that one."""
    def finished(obj, *args, **more):
        if _OLD_WALLS or not getattr(obj, "Thin", False) or \
                _WALL_READ.get((obj.Document.Name, obj.Name)) != _wall_settings(obj):
            return finish(obj, *args, **more)

        def older():
            _OLD_WALLS.append(True)
            try:
                return finish(obj, *args, **more)
            finally:
                _OLD_WALLS.pop()
        return _unless_saved(obj, lambda: finish(obj, *args, **more), older)
    return finished


@_keeps_old_walls
def _finish(obj, base, build, loops=None):
    """Close or thicken the skin and add it to, or cut it from, the part. build(d) gives the skin
    and its end profiles for the profiles grown by d. loops: a sweep's profile has these; build is a list then."""
    tool, ends = _tool(obj, build) if loops is None else _tool_of_loops(obj, build, loops)
    tool = skinnames.put(obj, tool, _sources, ends)
    sp.check_corners(obj, tool)
    if base is None or base.isNull():
        return tool, tool
    if getattr(obj, "AlignEndFaces", False) and not getattr(obj, "Thin", False):
        tool = _align_ends(tool, ends, base, obj.SWStyleKind.startswith("Cut"))
    if obj.SWStyleKind.startswith("Cut"):
        return _scoped_cut(obj, base, tool), tool
    if not getattr(obj, "Merge", True):
        return bodynames.compound(list(base.Solids) + list(tool.Solids)), tool
    return _scoped_boss(obj, base, tool), tool


def _align_ends(tool, ends, base, cut):
    """SolidWorks' Align with end faces: each flat end of the sweep is carried on along its normal to
    the part's face it ends at: a boss fills the gap up to the face, a cut takes the sliver left
    before it. Only the piece touching the end is kept, so nothing past that face changes."""
    reach = base.BoundBox.DiagonalLength + tool.BoundBox.DiagonalLength
    extra = []
    for w in ends:
        try:
            face = w if isinstance(w, Part.Face) else Part.Face(w)
            c = face.CenterOfMass
            n = face.normalAt(0, 0)
            step = max(1e-3, w.BoundBox.DiagonalLength * 1e-3)
            if tool.isInside(c + n * step, 1e-7, False):
                n = n * -1
            grow = face.extrude(n * reach)
            pieces = grow.common(base) if cut else grow.cut(base)
            size = w.BoundBox.DiagonalLength
            for p in pieces.Solids:
                depth = max((v.Point - c).dot(n) for v in p.Vertexes)
                # the gap (or sliver) right at the end, meeting a face of the part: not a run out into space
                if p.distToShape(face)[0] < 1e-6 and depth <= size and (cut or p.distToShape(base)[0] < 1e-6):
                    extra.append(p)
        except Exception as error:
            App.Console.PrintLog("FreeCAD: align with end faces: %s\n" % error)
    if not extra:
        return tool
    try:
        joined = tidy(tool.fuse(extra))
        return joined if joined.Solids else tool
    except Exception:
        return tool


def _picked_only(obj, solids):
    """Feature Scope takes some of the part's bodies: the ones picked, Auto-select off."""
    return len(solids) > 1 and getattr(obj, "Scope", "All bodies") == "Selected bodies" and not getattr(obj, "AutoSelect", False)


def _scoped_boss(obj, base, tool):
    """Feature Scope of a boss: it joins the bodies it touches, or only the ones picked; the others stay bodies
    of their own."""
    solids = list(base.Solids)
    if not _picked_only(obj, solids):
        return base.fuse(tool)
    picked = [s for _o, s in sf.elements(obj, "Bodies")]
    joined = [s for s in solids if any(body_holds(s, p) for p in picked)]
    apart = [s for s in solids if not any(s.isSame(j) for j in joined)]
    boss = joined[0].fuse(joined[1:] + list(tool.Solids)) if joined else tool
    return bodynames.compound(apart + list(boss.Solids))


def _scoped_cut(obj, base, tool):
    """Feature Scope: the cut takes all the part's bodies, or only the ones picked."""
    solids = list(base.Solids)
    if len(solids) < 2 or getattr(obj, "Scope", "All bodies") == "All bodies" or getattr(obj, "AutoSelect", False):
        return base.cut(tool)      # Auto-select: every body the cut reaches, as All bodies does
    picked = [s for _o, s in sf.elements(obj, "Bodies")]
    keep = []
    for s in solids:
        hit = any(body_holds(s, p) for p in picked)
        keep.extend(s.cut(tool).Solids if hit else [s])
    return bodynames.compound(keep)


def body_holds(solid, picked):
    """The picked item (a face, edge or vertex clicked on a body, or a solid) is on this body."""
    if picked is None or picked.isNull():
        return False
    if picked.Solids:
        return any(solid.isSame(p) or (abs(solid.Volume - p.Volume) < 1e-6 and solid.distToShape(p)[0] < 1e-6)
                   for p in picked.Solids)
    if any(picked.isSame(f) for f in solid.Faces) or any(picked.isSame(e) for e in solid.Edges):
        return True
    try:
        return solid.distToShape(picked)[0] < 1e-7 and solid.isInside(picked.CenterOfMass, 1e-6, True)
    except Exception as _fw_err:
        _fw_log("loftsweep.py:307", _fw_err)
        return False


# --------------------------------------------------------------------------- Loft
def _show_loft(panel):
    _show_width(panel)
    from . import joinhandles
    joinhandles.shown(panel)


def _close_loft(panel):
    sp.watch_width(panel.obj)       # after Cancel it may not be so wide
    from . import joinhandles
    joinhandles.closed(panel)


def _pick_removed(obj, name, row):
    if name == "Connectors":
        loftjoin.removed(obj, row)


def _show_width(panel):
    """The Loft page tells, at its top, when the loft came out much wider than its profiles and guides."""
    warning = sp.width_warning(panel.obj) if not panel.error.text() else ""
    label = getattr(panel, "_fw_width", None)
    if label is None:
        if not warning:
            return
        label = panel._fw_width = sf.QtWidgets.QLabel("")
        label.setObjectName("SWStyle_WidthWarning")
        label.setWordWrap(True)
        label.setStyleSheet(sf._error_css())
        panel._fw_groups["Profiles"][0].layout().insertRow(0, label)
    label.setText(warning)
    label.setVisible(bool(warning))


def _loft(obj, base):
    build, ps0 = loft_builder(obj)
    if build is None:
        return None, None
    olders = []
    if _links(obj, "Guides") and any(getattr(obj, "Guide%dTangency" % k, "None") != "None" for k in range(1, GUIDE_SLOTS + 1)):
        olders.append(lambda: sp._chosen_by_chance(lambda: _finish(obj, base, build)))
    if getattr(obj, "Thin", False) and _links(obj, "Guides") and not all(isinstance(p, Part.Vertex) or p.isClosed() for p in ps0):
        # open profiles held to guides: builds up to 0.5.4 bent them another way
        olders.append(lambda: sp._chosen_by_chance(lambda: _finish(obj, base, lambda d: build(d, True))))
    return _unless_saved(obj, lambda: _finish(obj, base, build), *olders) if olders else _finish(obj, base, build)


def loft_builder(obj):
    """(build, the profiles): build(d) gives the loft's skin and its end profiles, for the profiles grown by d. (None, None)
    without two profiles."""
    sp.watch_width(obj)
    links = _links(obj, "Profiles")
    if len(links) < 2:
        return None, None
    if obj.Close and _links(obj, "Centerline") and not getattr(obj, "FwGuideRule", False):
        # in older versions the loft along the centerline was open: a solid of it without its ends crashed FreeCAD
        raise RuntimeError("Close loft does not go with a centerline. Turn off Close loft, or take the centerline out")
    ps0, joined = sp.profiles(links), []
    if getattr(obj, "FwGuideRule", False) and getattr(obj, "Connectors", None) and (
            _links(obj, "Centerline") or not _links(obj, "Guides")):
        joined = loftjoin.chains(obj, ps0)
    else:
        ps0 = sp.connect(ps0, getattr(obj, "Connectors", None))

    def build(d, old=False):
        ps = [_offset(p, d) for p in ps0]
        held = [(_Held(p), [""]) for p in ps]
        names = dict(Profiles=held, ProfileNames=[source.Label for source, _subs in links], Guides=lambda o: _links(o, "Guides"), Centerline=lambda o: _links(o, "Centerline"),
                     StartVector=lambda o: _links(o, "StartVector"), EndVector=lambda o: _links(o, "EndVector"),
                     MergeTangent=lambda o: bool(o.MergeTangent), Close=lambda o: bool(o.Close),
                     Joined=loftjoin.moved(joined, ps0, ps), Grown=d)
        names.update(loft_lengths(obj))
        if getattr(d, "split", False):
            names["MergeTangent"] = lambda o: False
        if any(getattr(obj, e + "Constraint") in ("Tangency To Face", "Curvature To Face") for e in ("Start", "End")):
            names["Profiles"] = links if abs(d) < 1e-12 else held     # the face beside the picked edge
        s = _Settings(obj, **names)
        guides = sp.wires(_links(obj, "Guides"))
        maker = object.__new__(sp.SurfaceLoft)
        if guides and not _links(obj, "Centerline"):
            rules = guide_rules(obj, guides)
            skin = guideloft.skin(obj, ps, guides, rules, lambda steady: sp.guided_loft(
                ps, guides, bool(obj.Close), per=max(2, int(obj.Sections)), influence=getattr(obj, "GuideInfluence", None) or "Global",
                tangency=rules, hold=loftends.hold(maker, s, ps), old=old, steady=steady),
                held=None if abs(d) < 1e-12 else ps0, smooth=lambda: guidegrid.skin(
                    maker, s, ps, guides, getattr(obj, "GuideInfluence", None), rules, bool(obj.MergeTangent),
                    None if abs(d) < 1e-12 else ps0, capped=not getattr(obj, "Thin", False)))
            if abs(d) < 1e-12:
                sp.watch_width(obj, ps, guides, skin, bool(obj.Close))
            if obj.MergeTangent:
                try:
                    skin = skin.removeSplitter()
                except Exception as _fw_err:
                    _fw_log("loftsweep.py:333", _fw_err)
        else:
            sp.SurfaceLoft.execute(maker, s)
            skin = s.Shape
        return skin, ([] if obj.Close else [ps[0], ps[-1]])
    if not _links(obj, "Guides") and not joined:
        build.profiles, build.normals = ps0, _normals(links)
    return build, ps0


def param_on(name):
    """Mod/FreeWorks switches for the PM rows added in pmgaps050 (the sweep's own section rows are off: the
    pages have showsections' rows)."""
    default = name != "PMSweepSections"
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool(name, default)
    except Exception:
        return default


def typed_lengths(obj, end):
    """Apply to all off: the tangent lengths typed per segment in the PM ("1, 0.5, 1"), as the list of
    numbers surfacepms reads (<end>Lengths, one per profile segment in order). A blank or bad entry
    takes the end's one tangent length; trailing blanks are dropped."""
    whole = float(getattr(obj, end + "Length", 1.0) or 0.0)
    out = []
    for part in str(getattr(obj, end + "Lengths", "") or "").replace(";", ",").replace("\n", ",").split(","):
        part = part.strip()
        try:
            out.append(float(part) if part else None)
        except ValueError:
            out.append(None)
    while out and out[-1] is None:
        out.pop()
    return [whole if v is None else v for v in out]


def loft_lengths(obj):
    """The Apply to all settings of a solid Loft under the names surfacepms' held loft reads:
    <end>ApplyAll (on when the feature has no such setting) and <end>Lengths as numbers."""
    names = {}
    for end in ("Start", "End"):
        names[end + "ApplyAll"] = bool(getattr(obj, end + "ApplyAll", True))
        names[end + "Lengths"] = typed_lengths(obj, end)
    return names


def _segment_count(obj, end):
    """How many segments the first or last profile has."""
    try:
        links = _links(obj, "Profiles")
        wire = sp.profiles(links[:1] if end == "Start" else links[-1:])[0]
        return 0 if isinstance(wire, Part.Vertex) else len(wire.Edges)
    except Exception:
        return 0


def _old_ends(obj):
    """A loft from before Default ends: its None was the plain loft through the profiles, now called Default
    (three or more profiles); None leaves the end profile with no curvature, as SolidWorks'."""
    if len(_links(obj, "Profiles")) > 2:
        for end in ("Start", "End"):
            if getattr(obj, end + "Constraint", "") == "None":
                setattr(obj, end + "Constraint", "Default")
    return True


def _end_fields(end):
    on = lambda kinds: (lambda o: getattr(o, end + "Constraint", "None") in kinds)
    segments = lambda o: param_on("PMLoftApplyAll") and on(CONSTRAINTS[1:])(o) and _segment_count(o, end) > 1
    per_segment = lambda o: not getattr(o, end + "ApplyAll", True) and segments(o)
    return [
        Field(end + "Constraint", "enum", "%s constraint" % end, "None", values=list(LOFT_ENDS), box="Start/End Constraints"),
        Field(end + "Vector", "pick", "%s direction vector" % end, what=("Edge", "Face"), optional=True,
              shown=on(("Direction Vector",)), box="Start/End Constraints"),
        Field(end + "Reverse", "bool", "Reverse direction (%s)" % end.lower(), False,
              shown=on(CONSTRAINTS[1:]), box="Start/End Constraints"),
        Field(end + "Draft", "angle", "%s draft angle" % end, 0.0, low=0.0, high=89.0,
              shown=on(("Direction Vector", "Normal To Profile")), box="Start/End Constraints"),
        Field(end + "DraftReverse", "bool", "Reverse draft (%s)" % end.lower(), False,
              shown=on(("Direction Vector", "Normal To Profile")), box="Start/End Constraints"),
        Field(end + "Length", "float", "%s tangent length" % end, 1.0, low=0.0, high=10.0,
              shown=on(CONSTRAINTS[1:]), box="Start/End Constraints"),
        Field(end + "ApplyAll", "bool", "Apply to all (%s)" % end.lower(), True,
              shown=segments, box="Start/End Constraints",
              tip="One tangent length for the whole profile; off: a tangent length for each segment"),
        Field(end + "Lengths", "text", "%s tangent length per segment" % end, "", shown=per_segment,
              box="Start/End Constraints",
              tip="One number per segment of the %s profile, in order, as 1, 0.5, 1 ...; a segment with no "
                  "number takes the tangent length above" % end.lower()),
    ]


def _thin_fields():
    on = lambda o: getattr(o, "Thin", False)
    return [
        Field("Thin", "bool", "Thin Feature", False, box="Thin Feature"),
        Field("ThinType", "enum", "Type", "One-Direction", values=list(THIN_TYPES), shown=on, box="Thin Feature"),
        Field("Thickness", "length", "Thickness", 1.0, shown=on, box="Thin Feature"),
        Field("ThinReverse", "bool", "Reverse direction", False,
              shown=lambda o: on(o) and getattr(o, "ThinType", "") == "One-Direction", box="Thin Feature"),
        Field("Thickness2", "length", "Direction 2 thickness", 1.0,
              shown=lambda o: on(o) and getattr(o, "ThinType", "") == "Two-Direction", box="Thin Feature"),
    ]


def _bodies_before(obj):
    """How many bodies the part has before this feature."""
    try:
        return len(obj.BaseFeature.Shape.Solids)
    except Exception:
        return 0


def _scope_fields(cut):
    """Feature Scope: a part with one body has none (SolidWorks), nor has a boss that keeps to itself."""
    on = lambda o: _bodies_before(o) > 1 and (cut or getattr(o, "Merge", True))
    picked = lambda o: on(o) and getattr(o, "Scope", "") == "Selected bodies"
    return [Field("Scope", "radio", "Feature Scope", "All bodies", values=list(SCOPES), shown=on, box="Feature Scope"),
            Field("AutoSelect", "bool", "Auto-select", False, shown=picked, box="Feature Scope",
                  tip="%s every body the feature reaches; off: pick the bodies" % ("Cut" if cut else "Join")),
            Field("Bodies", "pick", "Solid bodies to affect", what=("Face", "Edge", "Vertex"), many=True, optional=True,
                  shown=lambda o: picked(o) and not getattr(o, "AutoSelect", False), box="Feature Scope",
                  tip="Click a face of each body to %s" % ("cut" if cut else "join"))]


GUIDE_SLOTS = 4      # Guide 1..4 tangency type (SolidWorks sets it per guide curve)


def _guide_count(obj):
    try:
        return len(sp.wires(_links(obj, "Guides")))
    except Exception:
        return 0


def _can_close(obj):
    """Close loft: from three profiles on, or two that stand on a closed centerline; an open one has no way back."""
    try:
        centre = sp.wires(_links(obj, "Centerline"))
        return len(_links(obj, "Profiles")) > (1 if centre else 2) and (not centre or centre[0].isClosed())
    except Exception:
        return False


def _guide_tangency_shown(k):
    return lambda o: sp.guide_tangency_on() and _guide_count(o) >= k and not _links(o, "Centerline")


def _guide_vector_shown(o):
    return any(getattr(o, "Guide%dTangency" % k, "None") == "Direction Vector" and _guide_tangency_shown(k)(o)
               for k in range(1, GUIDE_SLOTS + 1))


def guide_rules(obj, guides):
    """[rule or None per guide] for surfacepms.guided_loft from the Guide k tangency type fields; None
    when the option is off or no guide asks for one."""
    if not sp.guide_tangency_on():
        return None
    rules = []
    vector = None
    for k, g in enumerate(guides, 1):
        kind = getattr(obj, "Guide%dTangency" % k, "None") if k <= GUIDE_SLOTS else "None"
        if kind == "Normal To Profile":
            n = sp.guide_plane_normal(g)
            if n is None:
                raise ValueError("Guide %d is not flat: Normal To Profile needs a guide curve in a plane." % k)
            rules.append(("vector", n))
        elif kind == "Direction Vector":
            if vector is None:
                shapes = [s for _o, s in sf.elements(obj, "GuideVector")] if "GuideVector" in obj.PropertiesList else []
                if shapes and shapes[0].Faces:
                    f = shapes[0].Faces[0]
                    vector = V(f.normalAt(*f.Surface.parameter(f.CenterOfMass)))
                elif shapes and shapes[0].Edges:
                    e = shapes[0].Edges[0]
                    vector = V(e.tangentAt(e.FirstParameter))
                else:
                    raise ValueError("Pick the direction vector for the guide tangency (an edge or a flat face).")
            rules.append(("vector", vector))
        elif kind == "Tangency To Face":
            faces = sp.guide_faces(g, obj.Guides)
            if not faces:
                raise ValueError("Guide %d is not an edge of a face: Tangency To Face needs a model edge as the guide." % k)
            rules.append(("faces", faces))
        else:
            rules.append(None)
    return rules if any(r is not None for r in rules) else None


def _loft_fields(cut):
    fields = [Field("Profiles", "pick", "Profiles", what=("Edge", "Face", "Vertex"), many=True, box="Profiles"),
              Field("Connectors", "pick", "Connectors", what=("Vertex",), many=True, optional=True, box="Profiles",
                    tip="A corner on each profile: the loft joins them with one edge. The green dots in the view can be dragged too")]
    fields += _end_fields("Start") + _end_fields("End")
    fields += [Field("NaturalEnds", "bool", "None: no curvature at the end profiles", True, shown=lambda o: False,
                     legacy=_old_ends, box="Start/End Constraints"),
               Field("Guides", "pick", "Guide curves", what=("Edge",), many=True, optional=True, box="Guide Curves",
                     group=True),
               Field("GuideInfluence", "enum", "Guide curves influence", "To Next Guide", values=list(sp.GUIDE_INFLUENCE),
                     shown=lambda o: _guide_count(o) > 0, box="Guide Curves", tip="How far along the profile each guide curve pulls it"),
               *[Field("Guide%dTangency" % k, "enum", "Guide %d tangency type" % k, "None",
                       values=list(sp.GUIDE_TANGENCY), shown=_guide_tangency_shown(k), box="Guide Curves",
                       tip="How the loft leaves guide curve %d: square to the guide's plane, along a direction "
                           "vector, or tangent to the face the guide is an edge of" % k)
                 for k in range(1, GUIDE_SLOTS + 1)],
               Field("GuideVector", "pick", "Guide direction vector", what=("Edge", "Face"), optional=True,
                     shown=_guide_vector_shown, box="Guide Curves"),
               Field("Centerline", "pick", "Centerline", what=("Edge", ""), optional=True, box="Centerline Parameters"),  # a sketch from the tree too (SW)
               Field("Sections", "int", "Number of sections", 12, low=2, high=100, box="Centerline Parameters",
                     shown=lambda o: bool(_links(o, "Centerline")) or _guide_count(o) > 0),
               Field("MergeTangent", "bool", "Merge tangent faces", True, box="Options"),
               Field("Close", "bool", "Close loft", False, box="Options",
                     shown=lambda o: getattr(o, "Close", False) or _can_close(o)),
               Field("MicroTolerance", "bool", "Micro tolerance", False, box="Options",
                     tip="A finer tolerance for lofts of very small geometry")]
    if not cut:
        fields.append(Field("Merge", "bool", "Merge result", True, box="Options"))
    fields.append(Field("ShowPreview", "bool", "Show preview", True, box="Options"))
    fields += _thin_fields()
    fields += _scope_fields(cut)
    return fields


LOFT = sf.Spec("SWStyle_SolidLoft", "Loft", "Loft",
               "Lofted Boss/Base with start/end constraints, guide curves, centerline and thin feature.",
               "FEATURES_LOFTED_BOSS", "PartDesign_AdditiveLoft", _loft_fields(False), _loft, needs_body=False)
CUT_LOFT = sf.Spec("SWStyle_SolidCutLoft", "Cut-Loft", "Cut-Loft",
                   "Lofted Cut with start/end constraints, guide curves, centerline, thin feature and feature scope.",
                   "FEATURES_LOFTED_CUT", "PartDesign_SubtractiveLoft", _loft_fields(True), _loft, subtractive=True)


# --------------------------------------------------------------------------- Sweep
def _loops(obj, links=None):
    """The loops of a sweep's profile, the first one first: all closed ones, or with Thin Feature also the open ones. A
    face gives its holes too. The builds up to 0.5.4 took the first loop only."""
    links = _links(obj, "Profile") if links is None else links
    if _AS_OLDER and _AS_OLDER[-1][0]:
        return sp.wires(links)[:1]
    faces = [sp._shape(source, sub) for source, sub in sp.items(links) if sp._kind(sub) == "Face"]
    wires = sp.wires(links) + [w for face in faces for w in face.Wires if not w.isSame(face.OuterWire)]
    if len(wires) < 2:
        return wires
    if not getattr(obj, "Thin", False):
        wires = [w for w in wires if w.isClosed()] or wires[:1]
    if len(wires) > 1:
        if not sp.in_one_plane(wires):
            raise RuntimeError("The loops of the profile must lie in one plane")
        if any(a.BoundBox.intersect(b.BoundBox) and a.distToShape(b)[0] < 1e-7
               for i, a in enumerate(wires) for b in wires[:i]):
            raise RuntimeError("The loops of the profile must not touch or cross each other")
    return wires


def _turned_square(profile, path, about=None):
    """Start tangency Path Tangent: the profile turned about its centre (about: the centre of this, of which the
    profile is one loop) to stand square to the path."""
    if isinstance(profile, Part.Vertex):
        return profile
    plane = profile.findPlane()
    if plane is None:
        return profile
    first = path.OrderedVertexes[0].Point
    e = path.OrderedEdges[0]
    t = e.tangentAt(e.FirstParameter if (e.valueAt(e.FirstParameter) - first).Length < 1e-6 else e.LastParameter)
    n = V(plane.Axis)
    if n.dot(t) < 0:
        n = -n
    from . import leastturn
    rot = leastturn.onto(n, t)
    c = sp._centre(profile if about is None else about)
    turned = profile.copy()
    turned.rotate(c, rot.Axis, math.degrees(rot.Angle))
    return turned


def _start_tangent(path):
    first = path.OrderedVertexes[0].Point
    e = path.OrderedEdges[0]
    t = e.tangentAt(e.FirstParameter if (e.valueAt(e.FirstParameter) - first).Length < 1e-6 else e.LastParameter)
    return first, V(t).normalize()


def _split_path(path, point):
    """The path cut where the profile sits: (from there to the path's end, from there back to its
    start), each starting at the cut. None when the profile is at an end of the path."""
    edges = list(path.OrderedEdges)
    best = min(range(len(edges)), key=lambda k: edges[k].distToShape(Part.Vertex(point))[0])
    e = edges[best]
    hit = e.distToShape(Part.Vertex(point))[1][0][0]
    a, b = e.FirstParameter, e.LastParameter
    u = e.Curve.parameter(hit)
    if e.Curve.isPeriodic():            # an arc that runs through its circle's start counts on past the full turn
        turn = e.Curve.LastParameter - e.Curve.FirstParameter
        while u < a - 1e-9:
            u += turn
    start = path.OrderedVertexes[0].Point
    end = start if path.isClosed() else path.OrderedVertexes[-1].Point      # of a closed path it is the last corner
    if (hit - start).Length < 1e-6 or (hit - end).Length < 1e-6:
        return None
    first_part, second_part = (Part.Edge(e.Curve, p, q) if q - p > 1e-9 and e.Curve.length(p, q) > 1e-6 else None
                               for p, q in ((a, u), (u, b)))
    # the ordered path may run through this edge backwards
    if (e.valueAt(a) - path.OrderedVertexes[best].Point).Length > 1e-6:
        first_part, second_part = second_part, first_part
    before = edges[:best] + ([first_part] if first_part is not None else [])
    after = ([second_part] if second_part is not None else []) + edges[best + 1:]
    ahead = Part.Wire(Part.__sortEdges__(after)) if after else None
    behind = Part.Wire(Part.__sortEdges__(before)) if before else None
    if ahead is not None and (ahead.OrderedVertexes[0].Point - hit).Length > 1e-6:
        ahead = Part.Wire([x.reversed() for x in reversed(ahead.OrderedEdges)])
    if behind is not None and (behind.OrderedVertexes[0].Point - hit).Length > 1e-6:
        behind = Part.Wire([x.reversed() for x in reversed(behind.OrderedEdges)])
    return ahead, behind


def _from_there(path, point, normal):
    """A closed path that starts and ends where the profile sits (at point), taken the same way round; at a corner, the
    way that leaves the profile's plane (normal)."""
    edges = path.OrderedEdges
    if len(edges) == 1 and isinstance(edges[0].Curve, Part.Circle):         # it stays one edge, and its sweep one face
        circle = edges[0].Curve
        turn = circle.parameter(edges[0].distToShape(Part.Vertex(point))[1][0][0])
        edge = edges[0].copy()
        edge.rotate(circle.Center, circle.Axis, math.degrees(turn - edges[0].FirstParameter))
        return Part.Wire(edge)
    ahead, behind = _split_path(path, point)
    whole = Part.Wire((ahead.OrderedEdges if ahead is not None else [])
                      + ([e.reversed() for e in reversed(behind.OrderedEdges)] if behind is not None else []))
    other = Part.Wire([e.reversed() for e in reversed(whole.OrderedEdges)])
    square = [abs(_start_tangent(w)[1].dot(normal)) for w in (whole, other)]
    return other if square[1] > square[0] + 1e-3 else whole


def _off_the_corner(path, loops):
    """(path, loops) moved on to the middle of the path's first side, for a closed path that starts at a corner: the
    sweep is the same, and FreeCAD does not mix up the two sides that meet there. None where it does not start so."""
    edges = path.OrderedEdges
    if len(edges) < 2:
        return None
    start = path.OrderedVertexes[0].Point
    if loops:
        profile = loops[0] if len(loops) == 1 else Part.Compound(loops)
        plane, centre = profile.findPlane(), sp._centre(profile)
        if plane is None or abs((start - centre).dot(V(plane.Axis))) > 1e-6 \
                or (start - centre).Length > profile.BoundBox.DiagonalLength:
            return None                 # the profile sits somewhere else
    first, last = edges[0], edges[-1]
    forward = (first.valueAt(first.FirstParameter) - start).Length < 1e-6
    back = last.tangentAt(last.FirstParameter if (last.valueAt(last.FirstParameter) - start).Length < 1e-6 else last.LastParameter)
    if _start_tangent(path)[1].cross(V(back).normalize()).Length < 1e-6:
        return None
    half = (first.LastParameter - first.FirstParameter) / 2
    middle = first.valueAt(first.FirstParameter + half)
    moved = [w.copy() for w in loops]
    if isinstance(first.Curve, Part.Circle):
        for w in moved:
            w.rotate(first.Curve.Center, first.Curve.Axis, math.degrees(half if forward else -half))
    elif not isinstance(first.Curve, (Part.Line, Part.LineSegment)):
        return None
    else:
        for w in moved:
            w.translate(middle - start)
    ahead, behind = _split_path(path, middle)
    return Part.Wire(ahead.OrderedEdges + [e.reversed() for e in reversed(behind.OrderedEdges)]), moved


# --------------------------------------------------------------------------- Swept Cut, Solid Profile
def _tool_solid(obj, base):
    """The tool body picked for a Solid Profile sweep: the part's body the pick is on, else the
    picked object's own solid."""
    picks = sf.elements(obj, "ToolBody")
    if not picks:
        return None
    source, shape = picks[0]
    solids = list(base.Solids) if base is not None and not base.isNull() else []
    for s in solids:            # a face, edge or vertex of one of the part's bodies, or the body itself
        if (shape.Solids and body_holds(s, shape)) or any(shape.isSame(x) for x in s.Faces + s.Edges + s.Vertexes):
            return s
    own = shape.Solids[0] if shape.Solids else None
    if own is None:
        whole = ownframe.shape(source, obj)
        own = whole.Solids[0] if whole.Solids else None
    try:
        here = obj.getParentGeoFeatureGroup()
        outside = source is not here and source.getParentGeoFeatureGroup() is not here
    except Exception:
        outside = False
    if outside and own is not None:
        # a solid of another object (a ball touching the part): its own solid, not the part it touches
        return own
    for s in solids:
        if body_holds(s, shape):
            return s
    return own


def _revolve_axis(solid):
    """(point, unit direction) of the axis a tool body is turned about, or None when it is not a
    body of revolution (its round faces share no axis, or a flat face is not square to it)."""
    axis, spheres = None, []
    for f in solid.Faces:
        s = f.Surface
        kind = type(s).__name__
        if kind in ("Cylinder", "Cone"):
            here = (V(s.Center) if kind == "Cylinder" else V(s.Apex), V(s.Axis).normalize())
        elif kind == "SurfaceOfRevolution":
            here = (V(s.Location), V(s.Direction).normalize())
        elif kind == "Sphere":
            spheres.append(V(s.Center))
            continue
        elif kind == "Plane":
            continue
        else:
            return None
        if axis is None:
            axis = here
        elif abs(abs(axis[1].dot(here[1])) - 1) > 1e-6 or (here[0] - axis[0]).cross(axis[1]).Length > 1e-5:
            return None
    if axis is None:
        return None if not spheres else (spheres[0], None)
    for c in spheres:
        if (c - axis[0]).cross(axis[1]).Length > 1e-5:
            return None
    for f in solid.Faces:
        if type(f.Surface).__name__ == "Plane" and abs(abs(V(f.Surface.Axis).dot(axis[1])) - 1) > 1e-6:
            return None
    return axis


def _path_tangents(path, n=16):
    out = []
    for e in path.Edges:
        a, b = e.FirstParameter, e.LastParameter
        for k in range(n + 1):
            out.append(V(e.tangentAt(a + (b - a) * k / n)).normalize())
    return out


def _solid_envelope(tool, path):
    """The space a tool body takes moving along the path (SolidWorks' Solid Profile sweep). A body of
    revolution whose axis stays square to the path: its section through the axis swept along the
    path with the axis kept as the binormal, and the body itself at each corner and end; anything
    else: the body at many places along the path."""
    first, t0 = _start_tangent(path)
    axis = _revolve_axis(tool)
    if axis is not None and axis[1] is None:
        # a sphere: any axis square to the path's plane
        plane = path.findPlane() if len(path.Edges) else None
        d = V(plane.Axis) if plane is not None else t0.cross(V(0, 0, 1) if abs(t0.z) < 0.9 else V(1, 0, 0))
        axis = (axis[0], d.normalize())
    exact = axis is not None and all(abs(t.dot(axis[1])) < 1e-6 for t in _path_tangents(path))
    if axis is not None:
        c, a = axis
        foot = c + a * ((first - c).dot(a))
    else:
        foot = tool.BoundBox.Center
    shift = foot - first
    moved = path.copy()
    moved.translate(shift)
    corners = [v.Point for v in moved.OrderedVertexes]
    pieces = []
    if exact:
        # edge by edge (a sharp corner is filled by the body placed there), each from its own start
        for e in moved.Edges:
            e = e.Curve.toShape(e.FirstParameter, e.LastParameter)     # its own direction: starts at FirstParameter
            p0 = e.valueAt(e.FirstParameter)
            t = V(e.tangentAt(e.FirstParameter)).normalize()
            here = tool.translated(p0 - foot)
            wires = here.slice(t, p0.dot(t))
            if not wires:
                raise RuntimeError("The tool body does not cross the path")
            ps = Part.BRepOffsetAPI.MakePipeShell(Part.Wire([e]))
            ps.setBiNormalMode(a)
            ps.add(wires[0], False, False)
            ps.build()
            ps.makeSolid()
            swept = ps.shape()
            if not swept.Solids:
                raise RuntimeError("The tool body's section does not sweep into a solid")
            pieces.append(swept)
    else:
        length = moved.Length
        size = max(tool.BoundBox.DiagonalLength, 1e-6)
        n = int(min(400, max(32, 6 * length / size)))
        for k in range(1, n):
            d = moved.discretize(Number=n + 1)[k]
            pieces.append(tool.translated(d - foot))
    for p in corners:
        pieces.append(tool.translated(p - foot))
    env = pieces[0].fuse(pieces[1:]) if len(pieces) > 1 else pieces[0]
    try:
        env = env.removeSplitter()
    except Exception as _fw_err:
        _fw_log("loftsweep.py:584", _fw_err)
    return env


def _solid_sweep(obj, base):
    paths = _links(obj, "Path")
    tool = _tool_solid(obj, base)
    if not paths or tool is None:
        return None, None
    path = sp.path_wires(paths)[0]
    env = _solid_envelope(tool, path)
    if base is None or base.isNull():
        raise RuntimeError("A Solid Profile sweep cuts the part: there is nothing to cut")
    keep = [s for s in base.Solids if not s.isSame(tool) and not (abs(s.Volume - tool.Volume) < 1e-6 and s.distToShape(tool)[0] < 1e-9 and s.isInside(tool.CenterOfMass, 1e-6, True))]
    others = bodynames.compound(keep) if len(keep) != 1 else keep[0]
    cut = _scoped_cut(obj, others, env) if keep else Part.Shape()
    solids = list(cut.Solids) if not cut.isNull() else []
    if len(keep) < len(base.Solids):
        solids.append(tool)            # the tool body stays in the part (Solid Bodies)
    return bodynames.compound(solids) if len(solids) != 1 else solids[0], env


def _profile_halves(obj, path=None, profile_links=None, older=False):
    """(ahead, behind): the path split at a sketch profile it runs through part way along, or None. A closed path has
    no end to stop at: SolidWorks sweeps all the way round, (the path from the profile round to it, None)."""
    try:
        if path is None:
            path = sp.path_wires(_links(obj, "Path"))[0]
        loops = _loops(obj, profile_links)
        prof = loops[0] if len(loops) == 1 else Part.Compound(loops)
        plane = prof.findPlane()
        centre = sp._centre(prof)
        gap, pairs, _i = path.distToShape(Part.Vertex(centre))
        on_plane = plane is not None and abs((pairs[0][0] - centre).dot(V(plane.Axis))) < 1e-6
        # only a profile the path runs through, part way along it
        if on_plane and gap < prof.BoundBox.DiagonalLength:
            halves = _split_path(path, centre)
            if halves is None or older or not path.isClosed():
                return halves
            return _from_there(path, centre, V(plane.Axis)), None
    except Exception as error:
        App.Console.PrintLog("FreeCAD: sweep direction: %s\n" % error)
    return None


def _both_ways(obj):
    """SolidWorks shows Direction 1 / Bidirectional / Direction 2 only when the path runs both ways
    from the profile (look audit Z6)."""
    if not _links(obj, "Path") or not _links(obj, "Profile"):
        return False
    halves = _profile_halves(obj)
    return halves is not None and all(w is not None for w in halves)


def _native_both_ways(native):
    """_both_ways for FreeCAD's own Pipe (Profile, Spine)."""
    try:
        prof, spine = getattr(native, "Profile", None), getattr(native, "Spine", None)
        if not prof or not spine or prof[0] is None or spine[0] is None:
            return False

        def links(link):
            o, subs = link[0], link[1] if len(link) > 1 else []
            if o.isDerivedFrom("Sketcher::SketchObject") or not subs:
                return [(o, [""])]
            return [(o, [x]) for x in subs]
        path = sp.wires(links(spine))[0]
        halves = _profile_halves(native, path, links(prof))
        return halves is not None and all(w is not None for w in halves)
    except Exception as error:
        App.Console.PrintLog("FreeCAD: sweep direction (page): %s\n" % error)
        return False


BACK_MESSAGE = ("With Keep Normal Constant the path must not turn back: the sweep would run through itself. "
                "Pick Follow Path, or change the path.")


def _goes_back(obj, path):
    """A closed profile that keeps its direction is taken along path to one side of its own plane, and then back to
    the other. A path that only runs along that plane for a while is all right."""
    if getattr(obj, "Orientation", "") != "Keep Normal Constant":
        return False
    first, normal = _start_tangent(path)
    if obj.ProfileType != "Circular Profile":
        links = _links(obj, "Profile")
        profiles = sp.wires(links)
        if not profiles or not profiles[0].isClosed():
            return False
        if "Path Tangent" not in (obj.StartTangency, obj.EndTangency):      # else it is turned square to the path
            normal = sp.normal_of(links, profiles) or normal
    at, there, back = first, 0.0, 0.0
    for edge in path.OrderedEdges:
        forward = ((edge.valueAt(edge.FirstParameter) - at).Length <= (edge.valueAt(edge.LastParameter) - at).Length)
        for u in sp._turn_places(edge, forward):
            point = edge.valueAt(u)
            step = (point - at).dot(normal)
            there, back, at = there + max(step, 0.0), back + max(-step, 0.0), point
    return min(there, back) > max(1e-5, 1e-4 * max(there, back))


def _one_way(obj, paths, make):
    """make(), refused when a path goes back (_goes_back): FreeCAD's solid is valid then, and holds only the difference
    of the way there and the way back. A sweep saved like that by an older build keeps its shape until it changes."""
    if not any(_goes_back(obj, path) for path in paths):
        return make()
    try:
        shape, tool = make()
        if _as_saved(obj, tool):
            return shape, tool
    except Exception as _fw_err:
        _fw_log("loftsweep.py:one_way", _fw_err)
    raise RuntimeError(BACK_MESSAGE)


def _as_saved(obj, tool, near=1e-7):
    """Whether tool is what the feature added or cut before this rebuild."""
    before = getattr(obj, "AddSubShape", None)
    if before is None or not before.Solids or not hasattr(tool, "Volume"):
        return False
    # the way there and the way back can be the same: a volume of 0, so it is measured against the skin's size
    return abs(tool.Area - before.Area) <= near * before.Area and \
        abs(tool.Volume - before.Volume) <= near * before.Area * before.BoundBox.DiagonalLength


# not empty: the sweep is made as an older build made it: (only the first loop of the profile; twisted and guided sweeps,
# and corners beside an arc, as the builds up to 0.5.4 made them)
_AS_OLDER = []


def _unless_saved(obj, make, *olders):
    """make(). olders: what older builds made of the same settings, one function each: a feature that was saved like that
    keeps its shape until it is edited."""
    from . import pickwait
    before = getattr(obj, "AddSubShape", None)
    if before is None or before.isNull() or not before.Solids:
        return make()
    failed = result = None
    try:
        result = make()
        if _as_saved(obj, result[1]):
            return result
    except Exception as error:
        failed = error
    if not (pickwait._in_pm(obj) and obj.Document.HasPendingTransaction):
        for older in olders:
            try:
                kept = older()
                # a wrong wall of a Thin Feature does not come out alike to the last digit each time
                if _as_saved(obj, kept[1], 1e-5 if getattr(obj, "Thin", False) else 1e-7):
                    return kept
            except Exception as _fw_err:
                _fw_log("loftsweep.py:unless_saved", _fw_err)
    if failed is not None:
        raise failed
    return result


def _all_round(obj, base, path, whole):
    """A closed path swept from the profile all the way round to it. Older builds swept it as FreeCAD does, or stopped
    where the path itself begins."""
    def stopped():
        halves = _profile_halves(obj, path, older=True) if obj.ProfileType == "Sketch Profile" else None
        return _part_ways(obj, base, halves) if halves is not None else (None, None)
    return _unless_saved(obj, lambda: _sweep_round(obj, base, whole), lambda: _sweep_along(obj, base, path), stopped)


def _sweep(obj, base):
    if getattr(obj, "ProfileType", "") == "Solid Profile":
        return _solid_sweep(obj, base)
    if not _links(obj, "Path") or (obj.ProfileType == "Sketch Profile" and not _links(obj, "Profile")):
        return None, None
    path = sp.path_wires(_links(obj, "Path"))[0]
    sketch = obj.ProfileType == "Sketch Profile"

    def make():
        halves = _profile_halves(obj, path) if sketch else None
        if path.isClosed():
            return _all_round(obj, base, path, halves[0] if halves is not None else path)
        return _sweep_along(obj, base, path) if halves is None else _part_ways(obj, base, halves)

    def older(*how):
        def way():
            _AS_OLDER.append(how)
            try:
                return make()
            finally:
                _AS_OLDER.pop()
        return way
    changed = _links(obj, "Guides") or obj.Twist == "Specify Twist Value" or sp.bent_corner(path)
    ways = [older(False, True)] if changed else []
    if sketch and _more_loops(obj):
        ways = [older(True, False)] + [older(True, True) for _way in ways]
    return _unless_saved(obj, make, *ways) if ways else make()


def _more_loops(obj):
    """Whether the profile has more than the first loop, which is all that the builds up to 0.5.4 swept."""
    try:
        return len(_loops(obj)) > 1
    except RuntimeError:            # loops that cannot be swept together
        return True


def _part_ways(obj, base, halves):
    """The profile sits part way along the path (SolidWorks' Direction 1 / Bidirectional / Direction 2): swept from it
    each way asked for."""
    ahead, behind = halves
    chosen = {"Direction 1": [ahead], "Direction 2": [behind], "Bidirectional": [ahead, behind]}[
        getattr(obj, "SweepDirection", "Direction 1")]
    chosen = [w for w in chosen if w is not None]
    if not chosen:
        return None, None
    if len(chosen) == 1:
        return _sweep_along(obj, base, chosen[0], held_path=True)
    second = dict(TwistValue=getattr(obj, "TwistValue2", obj.TwistValue),
                  TwistReverse=getattr(obj, "TwistReverse2", obj.TwistReverse))

    def builder(loop=None, whole=None):
        def both(d):
            made = [_sweep_builder(obj, w, True, twist, loop, whole)(d) for w, twist in zip(chosen, (None, second))]
            solids = [skinnames.put(obj, _solid(*half), _sources, half[1], d, mark)
                      for mark, half in zip("ab", made)]
            return solids[0].fuse(solids[1:]).removeSplitter(), []
        one = _sweep_builder(obj, chosen[0], True, None, loop, whole)
        both.profiles = one.profiles
        if sweepwall.planes(one):
            both.one_way = one
        return both
    return _one_way(obj, chosen, lambda: _finish_loops(obj, base, builder))


def _sweep_along(obj, base, path, held_path=False, loops=None):
    return _one_way(obj, [path], lambda: _finish_loops(
        obj, base, lambda loop=None, whole=None: _sweep_builder(obj, path, held_path, None, loop, whole), loops))


def _finish_loops(obj, base, builder, moved=None):
    """_finish for each loop of the profile. builder(loop, whole) gives its build(d); without them it takes the picked
    profile. moved: the loops in place of the picked ones."""
    loops = moved or ([] if obj.ProfileType == "Circular Profile" else _loops(obj))
    if len(loops) < 2:
        # as picked, or the one closed loop after an open one
        other = moved or (loops if loops and loops[0].isClosed() != sp.wires(_links(obj, "Profile"))[0].isClosed() else [])
        return _finish(obj, base, builder(*other))
    whole = Part.Compound(loops)
    return _finish(obj, base, [builder(w, whole) for w in loops], loops)


def _sweep_round(obj, base, whole):
    """A closed path swept from where it starts. At a corner FreeCAD can mix up the two sides that meet there: it fails,
    or leaves out most of the ring without an error. The same ring from the middle of a side shows it, and is taken."""
    direct = failed = None
    try:
        direct = _sweep_along(obj, base, whole, held_path=True)
    except Exception as error:
        failed = error
    if not _links(obj, "Guides") and obj.Twist != "Specify Twist Value":        # those two begin where the path does
        try:
            other = _off_the_corner(whole, [] if obj.ProfileType == "Circular Profile" else _loops(obj))
            if other is not None:
                other = _sweep_along(obj, base, other[0], held_path=True, loops=other[1])
                if direct is None or abs(direct[1].Volume - other[1].Volume) > 1e-6 * other[1].Volume:
                    return other
        except Exception as _fw_err:
            _fw_log("loftsweep.py:sweep_round", _fw_err)
    if direct is None:
        raise failed
    return direct


def _sweep_builder(obj, path, held_path=False, twist=None, profile=None, whole=None):
    """build(d) of a sweep along path; twist: settings of its own (Bidirectional's Direction 2); profile: in place of
    the picked one; whole: all loops, where profile is one of several."""
    first, tangent = _start_tangent(path)
    circular = obj.ProfileType == "Circular Profile"
    square = "Path Tangent" in (obj.StartTangency, obj.EndTangency)
    sketch = None if circular else profile or sp.wires(_links(obj, "Profile"))[0]
    if sketch is not None and square:
        # Path Tangent: the profile stands square to the path, so the sweep leaves the start and
        # meets the end along the path's own direction
        sketch, whole = _turned_square(sketch, path, whole), None if whole is None else _turned_square(whole, path)

    def build(d):
        names = dict(Path=(lambda o: [(_Held(path), [""])]) if held_path else (lambda o: _links(o, "Path")),
                     Guides=lambda o: _links(o, "Guides"),
                     DirectionVector=lambda o: _links(o, "DirectionVector"), Twist=obj.Twist,
                     TwistUnit=obj.TwistUnit, MergeTangent=lambda o: bool(o.MergeTangent), **(twist or {}))
        if circular:
            dia = float(obj.Diameter) + 2 * d
            if dia <= 0:
                raise RuntimeError("The thin feature is thicker than the circular profile")
            names["Diameter"] = App.Units.Quantity(dia, App.Units.Length)
            start = Part.Wire(Part.makeCircle(dia / 2, first, tangent))
        else:
            start = _offset(sketch, d)
            names["Profile"] = [(_Held(start), [""])] if (square or profile or abs(d) > 1e-12) else (lambda o: _links(o, "Profile"))
        s = _Settings(obj, AsOlder=bool(_AS_OLDER and _AS_OLDER[-1][1]), WholeProfile=whole, **names)
        sp.SurfaceSweep.execute(object.__new__(sp.SurfaceSweep), s)
        skin = s.Shape
        ends = [start]
        if skin is not None and not skin.Solids:
            if path.isClosed():
                ends = []
            else:
                # the far end: the free closed loop that is not the start profile
                c = sp._centre(start)
                loops = [Part.Wire(es) for es in Part.sortEdges(_open_edges(skin))]
                others = [w for w in loops if w.isClosed() and (sp._centre(w) - c).Length > 1e-4]
                if len(others) > 1:     # the faces do not join at a corner: no two of these loops close the sweep
                    raise RuntimeError("A side of the path is too short for a profile of this size.")
                ends += others
        return skin, ends

    build.profiles = [] if circular or _links(obj, "Guides") else [sketch]
    return build


def _sweep_fields(cut):
    circ = lambda o: getattr(o, "ProfileType", "") == "Circular Profile"
    solid = lambda o: getattr(o, "ProfileType", "") == "Solid Profile"
    sketch = lambda o: not circ(o) and not solid(o)
    other = lambda o: not solid(o)
    twist = lambda o: getattr(o, "Twist", "") == "Specify Twist Value"
    both = lambda o: sketch(o) and getattr(o, "SweepDirection", "") == "Bidirectional" and _both_ways(o)
    fields = [
        Field("ProfileType", "radio", "Profile and Path", "Sketch Profile",
              values=list(CUT_PROFILES if cut else sp.SWEEP_PROFILES), box="Profile and Path"),
        # a sketch picked in the tree is taken whole (""), as SolidWorks takes it (PM thread, 16-minute video)
        Field("Profile", "pick", "Profile", what=("Edge", "Face", ""), many=True, optional=True, shown=sketch,
              box="Profile and Path"),
        Field("Path", "pick", "Path", what=("Edge", ""), many=True, box="Profile and Path", group=True),
        Field("SweepDirection", "radio", "Direction", "Direction 1", values=list(SWEEP_DIRECTIONS),
              shown=lambda o: sketch(o) and _both_ways(o),
              box="Profile and Path", tip="With the profile part way along the path: sweep one way, the other, or both"),
        Field("Diameter", "length", "Diameter", 10.0, shown=circ, box="Profile and Path"),
        Field("Orientation", "enum", "Profile orientation", "Follow Path", values=list(sp.SWEEP_ORIENTATIONS),
              box="Options"),
        Field("Twist", "enum", "Profile twist", "None", values=list(SWEEP_TWISTS), box="Options"),
        Field("TwistUnit", "enum", "Twist control", "Degrees", values=list(sp.TWIST_UNITS), shown=twist, box="Options"),
        Field("TwistValue", "float", "Twist value", 0.0, low=-36000.0, high=36000.0, shown=twist, box="Options"),
        Field("TwistReverse", "bool", "Reverse twist", False, shown=twist, box="Options"),
        # Bidirectional: each direction has its own twist (one from before that: the same both ways)
        Field("TwistValue2", "float", "Direction 2 twist value", 0.0, low=-36000.0, high=36000.0,
              shown=lambda o: twist(o) and both(o), legacy=lambda o: float(getattr(o, "TwistValue", 0.0)), box="Options"),
        Field("TwistReverse2", "bool", "Reverse twist (direction 2)", False, shown=lambda o: twist(o) and both(o),
              legacy=lambda o: bool(getattr(o, "TwistReverse", False)), box="Options"),
        Field("DirectionVector", "pick", "Direction vector", what=("Edge", "Face"), optional=True,
              shown=lambda o: getattr(o, "Twist", "") == "Specify Direction Vector", box="Options"),
        Field("MergeTangent", "bool", "Merge tangent faces", True, box="Options"),
    ]
    if not cut:
        fields.append(Field("Merge", "bool", "Merge result", True, box="Options"))
    fields += [Field("ShowPreview", "bool", "Show preview", True, box="Options"),
               Field("AlignEndFaces", "bool", "Align with end faces", False, box="Options",
                     tip="Carries the sweep on to the faces the path ends on, so its ends meet them"),
               # Bidirectional goes without guide curves and end tangency
               Field("Guides", "pick", "Guide curves", what=("Edge",), many=True, optional=True, box="Guide Curves",
                     group=True, shown=lambda o: not both(o) or bool(_links(o, "Guides"))),
               Field("MergeSmooth", "bool", "Merge smooth faces", True, box="Guide Curves",
                     shown=lambda o: bool(_links(o, "Guides")),
                     tip="Off: the sweep is split into faces where the path or a guide curve has a corner or joint"),
               Field("ShowSections", "bool", "Show sections", False, box="Guide Curves",
                     shown=lambda o: param_on("PMSweepSections"),
                     tip="Shows one section of the sweep in the graphics area; the number picks which"),
               Field("Section", "int", "Section", 1, low=1, high=SECTION_COUNT, box="Guide Curves",
                     shown=lambda o: param_on("PMSweepSections") and getattr(o, "ShowSections", False),
                     tip="Section number along the path (1: the start, %d: the end)" % SECTION_COUNT),
               *[Field(end + "Tangency", "enum", "%s tangency type" % end, "None", values=list(TANGENCY),
                       shown=lambda o, end=end: not both(o) or getattr(o, end + "Tangency", "None") != "None",
                       box="Start/End Tangency") for end in ("Start", "End")]]
    fields += _thin_fields()
    fields += _scope_fields(cut)
    if cut:
        # Solid Profile: a tool body moved along the path; the profile's own options do not apply
        at = next(i for i, f in enumerate(fields) if f.name == "Path")
        fields.insert(at, Field("ToolBody", "pick", "Tool body", what=("Face", "Edge", "Vertex"), optional=True,
                                shown=solid, box="Profile and Path",
                                tip="A body of revolution in the part (or another solid) that cuts as it moves along the path"))
        for f in fields:
            if f.box in ("Options", "Guide Curves", "Start/End Tangency", "Thin Feature") and f.name not in ("ShowPreview",):
                own = f.shown
                f.shown = (lambda o, own=own: other(o) and (own is None or own(o)))
    return fields


SWEEP = sf.Spec("SWStyle_SolidSweep", "Sweep", "Sweep",
                "Swept Boss/Base with circular profile, twist value, tangent to adjacent faces and thin feature.",
                "FEATURES_SWEPT_BOSS", "PartDesign_AdditivePipe", _sweep_fields(False), _sweep, needs_body=False)
SECTION_MARKER = "SWStyle_SweepSections"


def sweep_sections(obj, n=None):
    """The sweep's section at the Section number: its wires cut square to the path there
    (the sweep's own coordinates), [] when there is none. Sections are evenly along the path, 1 at its start."""
    n = int(getattr(obj, "Section", 1) if n is None else n)
    n = min(max(n, 1), SECTION_COUNT)
    tool = getattr(obj, "AddSubShape", None)
    if tool is None or tool.isNull():
        return []
    tool = tool.copy()
    try:
        tool.transformShape(obj.Placement.toMatrix())
    except Exception as _fw_err:
        _fw_log("loftsweep.py:sections place", _fw_err)
    with ownframe.reading(obj):
        paths = sp.path_wires(_links(obj, "Path")) if _links(obj, "Path") else []
    if not paths:
        return []
    point, tangent = sp._path_samples(paths[0], SECTION_COUNT - 1)[n - 1]
    size = max(tool.BoundBox.DiagonalLength, 1.0)
    try:
        cut = tool.slice(tangent, tangent.dot(point))
    except Exception:
        cut = []
    if not cut:
        # an end: the cap sits on the plane, so a hair inside
        for step in (1e-4, -1e-4):
            try:
                cut = tool.slice(tangent, tangent.dot(point) + step * size)
            except Exception:
                cut = []
            if cut:
                break
    if not cut:
        return []
    near = min(w.BoundBox.Center.distanceToPoint(point) for w in cut) if cut else 0.0
    reach = max(near * 1.5, min(w.BoundBox.DiagonalLength for w in cut))
    # the plane can cut the sweep again further along a bent path: the piece at this point only
    return [w for w in cut if w.distToShape(Part.Vertex(point))[0] <= reach + 1e-6]


_SECTION_NODES = {}


def _drop_sections(panel):
    key = id(panel)
    node, graph = _SECTION_NODES.pop(key, (None, None))
    if node is not None and graph is not None:
        try:
            graph.removeChild(node)
        except Exception as _fw_err:
            _fw_log("loftsweep.py:sections drop", _fw_err)


def show_sections(panel):
    """Show sections (PMSweepSections): the chosen section drawn over the part while the PM is open."""
    _drop_sections(panel)
    obj = panel.obj
    if not param_on("PMSweepSections") or not getattr(obj, "ShowSections", False) or Gui is None:
        return
    wires = sweep_sections(obj)
    if not wires:
        return
    from pivy import coin
    view = Gui.ActiveDocument.ActiveView
    graph = view.getSceneGraph()
    node = coin.SoSeparator()
    node.setName(SECTION_MARKER)
    pick = coin.SoPickStyle()
    pick.style = coin.SoPickStyle.UNPICKABLE
    style = coin.SoDrawStyle()
    style.lineWidth = 3
    colour = coin.SoBaseColor()
    colour.rgb = (1.0, 0.45, 0.0)
    light = coin.SoLightModel()
    light.model = coin.SoLightModel.BASE_COLOR
    for n in (pick, style, colour, light):
        node.addChild(n)
    where = ownframe.own(obj)        # the sections are in the sweep's own coordinates, the view shows the document's
    for w in wires:
        for e in ownframe.moved(w, where).Edges:
            pts = e.discretize(Deflection=max(e.Length * 1e-3, 1e-4)) if e.Length > 0 else []
            if len(pts) < 2:
                continue
            coords = coin.SoCoordinate3()
            coords.point.setValues(0, len(pts), [(p.x, p.y, p.z) for p in pts])
            line = coin.SoLineSet()
            line.numVertices.setValue(len(pts))
            node.addChild(coords)
            node.addChild(line)
    graph.addChild(node)
    _SECTION_NODES[id(panel)] = (node, graph)


CUT_SWEEP = sf.Spec("SWStyle_SolidCutSweep", "Cut-Sweep", "Cut-Sweep",
                    "Swept Cut with circular profile, twist value, thin feature and feature scope.",
                    "FEATURES_SWEPT_CUT", "PartDesign_SubtractivePipe", _sweep_fields(True), _sweep, subtractive=True)

ALL = [LOFT, CUT_LOFT, SWEEP, CUT_SWEEP]
for _spec in ALL:
    _spec.restored = _wall_read
LOFT.renew = CUT_LOFT.renew = guideloft.renew
LOFT.absorbs = CUT_LOFT.absorbs = ("Profiles", "Guides", "Centerline")      # under the feature in the tree
SWEEP.absorbs = CUT_SWEEP.absorbs = ("Profile", "Path", "Guides")
LOFT.no_datums = CUT_LOFT.no_datums = LOFT.absorbs          # a click on a plane or an axis does nothing there
SWEEP.no_datums = CUT_SWEEP.no_datums = SWEEP.absorbs


def _take_curve(names):
    """Spec.take of the profile, path and guide boxes: a click on one turn of a helix takes the whole helix, as a
    click on any edge of a projected or composite curve takes the curve (SolidWorks). A click on a line of a sketch of
    one outline takes the sketch, and says so in the box: it always was the whole sketch that was swept or lofted
    (_links). In a sketch of several (two guide curves, an outline with a hole) each click keeps its own row: a click
    on the second would take the first one out otherwise."""
    def take(obj, name, holder, element):
        from . import refgeom2
        if name not in names or not element.startswith("Edge"):
            return element, False
        if holder.isDerivedFrom("Part::Part2DObject") and len(Part.sortEdges(holder.Shape.Edges)) == 1:
            there = [sub for source, sub in sp.items(getattr(obj, name, None)) if source is holder] if obj is not None else []
            # in the box already: the click takes it out again; a chosen group of its lines gives way as before
            return (there[0] if len(there) == 1 else element if there else ""), False
        return ("" if refgeom2.one_curve(holder) else element), False
    return take


for _spec in ALL:
    _spec.take = _take_curve(_spec.absorbs)
for _spec in (LOFT, CUT_LOFT):
    _spec.after_show, _spec.after_close, _spec.removed = _show_loft, _close_loft, _pick_removed
for _spec in (SWEEP, CUT_SWEEP):
    _spec.after_show, _spec.after_close = show_sections, _drop_sections


_ends_given = [False]        # the loft being made comes with its end constraints chosen (convert)


def _path_kind(obj):
    """(a 3D path, made of edges of a body's faces) for the sweep's path; None without one."""
    try:
        links = _links(obj, "Path")
        path = sp.wires(links)[0]
        flat = path.findPlane() is not None or all(isinstance(e.Curve, (Part.Line, Part.LineSegment)) for e in path.Edges) \
            and len(set(tuple(round(abs(x), 6) for x in e.tangentAt(e.FirstParameter)) for e in path.Edges)) == 1
        return not flat, object.__new__(sp.SurfaceSweep)._path_faces(_Settings(obj, Path=links)) is not None
    except Exception:
        return None


def twists(obj):
    """The profile twists that do something with this sweep's path, guide curves and orientation."""
    kind, guides = _path_kind(obj), len(sp.wires(_links(obj, "Guides"))) if _links(obj, "Guides") else 0
    if kind is None:
        return list(SWEEP_TWISTS)
    spatial, on_faces = kind
    out = ["Minimum Twist" if spatial else "None", "Specify Twist Value"]
    if obj.Orientation == "Keep Normal Constant":
        return ["None", "Specify Twist Value"]
    if guides:
        return out + ["Follow Path and 1st Guide Curve"] + (["Follow 1st and 2nd Guide Curves"] if guides > 1 else [])
    out.append("Specify Direction Vector")
    if on_faces:
        out.append("Tangent to Adjacent Faces")
    return out + (["Natural"] if spatial else [])


def _sweep_offered(panel, offer):
    """The twist list offers what applies; a new sweep's None is called Minimum Twist along a 3D path."""
    obj, combo = panel.obj, panel.widgets["Twist"]
    values = twists(obj)
    if obj.Twist in ("None", "Minimum Twist") and obj.Twist not in values and (obj.Document.Name, obj.Name) in sf._made:
        obj.Twist = values[0]
    if combo.currentText() != obj.Twist:
        was = combo.blockSignals(True)
        if combo.findText(obj.Twist) < 0:
            combo.addItem(obj.Twist)
        combo.setCurrentText(obj.Twist)
        combo.blockSignals(was)
    offer(combo, values)


def offered(panel, offer):
    """The page's lists offer what goes with its picks: Default ends with three profiles or more (SolidWorks'
    own choice there), None before that. offer(list, values) sets a list."""
    obj = panel.obj
    if obj.SWStyleKind in ("Sweep", "Cut-Sweep"):
        return _sweep_offered(panel, offer)
    if obj.SWStyleKind not in ("Loft", "Cut-Loft"):
        return
    seen, count = panel._profiles_seen, len(_links(obj, "Profiles"))
    panel._profiles_seen = count
    if seen is None:
        fresh = (obj.Document.Name, obj.Name) in sf._made and not _ends_given[0]
        _ends_given[0] = False
        seen = 0 if fresh else count
    before, now = ("None", "Default") if count > 2 else ("Default", "None")
    if (seen > 2) != (count > 2) and any(getattr(obj, end + "Constraint") == before for end in ("Start", "End")):
        for end in ("Start", "End"):
            if getattr(obj, end + "Constraint") == before:
                setattr(obj, end + "Constraint", now)
        obj.Document.recompute()
    for end in ("Start", "End"):
        combo = panel.widgets[end + "Constraint"]
        kind = getattr(obj, end + "Constraint")
        if combo.currentText() != kind:
            was = combo.blockSignals(True)
            if combo.findText(kind) < 0:        # the list was for two profiles
                combo.addItem(kind)
            combo.setCurrentText(kind)
            combo.blockSignals(was)
        offer(combo, LOFT_ENDS if count > 2 else CONSTRAINTS)


def register():
    for spec in ALL:
        sf.register(spec)
    if App.GuiUp:
        from . import loftsweeppage
        loftsweeppage.install(ALL)


# --------------------------------------------------------------------------- from FreeCAD's pages
def _pairs(link):
    """[(obj, [sub])] of a FreeCAD LinkSub / LinkSubList value."""
    if not link:
        return []
    if isinstance(link, tuple) and len(link) == 2 and isinstance(link[0], App.DocumentObject):
        link = [link]
    out = []
    for item in link:
        if isinstance(item, App.DocumentObject):
            out.append((item, [""]))
        else:
            o, subs = item
            subs = list(subs) if isinstance(subs, (list, tuple)) else [subs]
            out.append((o, subs or [""]))
    return out


def picks_of(native):
    """What the FreeCAD Loft or Pipe being edited holds, as this feature's picks and values."""
    picks, values = {}, {}
    if "Loft" in native.TypeId:
        profiles = _pairs(native.Profile) + _pairs(native.Sections)
        picks["Profiles"] = [(o, s) for o, subs in profiles for s in subs]
        values["Close"] = bool(native.Closed)
        if len(profiles) > 2:           # FreeCAD's loft is SolidWorks' Default ends
            values["StartConstraint"] = values["EndConstraint"] = "Default"
    else:
        picks["Profile"] = [(o, s) for o, subs in _pairs(native.Profile) for s in subs]
        picks["Path"] = [(o, s) for o, subs in _pairs(native.Spine) for s in subs]
        aux = _pairs(getattr(native, "AuxiliarySpine", None))
        if aux:
            picks["Guides"] = [(o, s) for o, subs in aux for s in subs]
    return picks, values


def convert(native, **values):
    """Moves the FreeCAD Loft or Pipe open in its page over to this feature, with the setting chosen
    (values), and opens this feature's page. What's Wrong waits meanwhile: between the two pages it opened with an
    error of the feature that is on its way out."""
    from . import whatswrong
    whatswrong.CHANGING[0] += 1
    try:
        return _convert(native, **values)
    finally:
        whatswrong.CHANGING[0] -= 1


def _convert(native, **values):
    doc = native.Document
    spec = {"PartDesign::AdditiveLoft": LOFT, "PartDesign::SubtractiveLoft": CUT_LOFT,
            "PartDesign::AdditivePipe": SWEEP, "PartDesign::SubtractivePipe": CUT_SWEEP}[native.TypeId]
    picks, carried = picks_of(native)
    carried.update(values)
    _ends_given[0] = "StartConstraint" in carried
    # FreeCAD's path may be some of a sketch's edges: the new feature keeps those edges, not the sketch
    groups = {}
    for field in ("Path", "Guides"):
        by_source = {}
        for o, s in picks.get(field, []):
            by_source.setdefault(o, []).append(s)
        for o, subs in by_source.items():
            if (o.isDerivedFrom("Sketcher::SketchObject") or o.TypeId.startswith("Part::Part2D")) and _sketch_part(o, subs):
                groups.setdefault(field, []).append((o, subs))
    if values.get("ProfileType") == "Circular Profile" and picks.get("Profile") and not picks.get("Path"):
        # SolidWorks' Circular Profile has only the Path box: the sketch picked before Sweep (taken as
        # the profile on FreeCAD's page) is the path the circle runs along
        picks["Path"] = picks.pop("Profile")
    name = native.Name
    # FreeCAD's page was making a new feature (its "Make AdditivePipe" step is the last one): this
    # feature is new too, so its Cancel leaves nothing (SolidWorks), not FreeCAD's sweep put back
    made = "Make " + native.TypeId.split("::")[-1]
    try:
        tx = App.getActiveTransaction()
    except Exception:
        tx = None
    top = doc.UndoNames[0] if doc.UndoNames else None
    # FreeCAD 1.1 names the new feature's step after it ("Loft") and keeps it open while its page is:
    # an open step that is the top one is this page's new feature (an edit has no open step)
    new = top is not None and (top == made or (tx is not None and tx[0] == top))
    _cancel_page()
    old = doc.getObject(name)
    if new and old is not None:
        try:
            if doc.UndoNames and doc.UndoNames[0] == top:
                # features-479 (Reviewer): abort only this page's own open step; with another step open
                # nothing is undone here (the removal below still takes the feature away)
                cur = App.getActiveTransaction()
                if cur is not None and tx is not None and cur[0] == top:
                    doc.abortTransaction()
                elif cur is None:
                    doc.undo()
            if doc.getObject(name) is not None:
                body0 = old.getParentGeoFeatureGroup()
                if body0 is not None:
                    body0.removeObject(old)
                doc.removeObject(name)
            doc.recompute()
        except Exception as error:
            App.Console.PrintLog("FreeCAD: drop FreeCAD's new %s: %s\n" % (name, error))
        old = doc.getObject(name)
        if old is None:
            return _keep_groups(sf.make(spec, picks=picks, **carried), groups, True)
    body = sf.body_of(doc)
    if old is not None and body is not None:
        # an existing feature: the new one takes its place in the tree
        doc.openTransaction(spec.title)
        tip = body.Tip
        body.Tip = old
        obj = body.newObject(spec.type, spec.internal)
        sf.Feature(obj, spec)
        sf.View(obj.ViewObject)
        label = old.Label
        for field, value in picks.items():
            setattr(obj, field, [(o, [e]) for o, e in value])
        for field, value in carried.items():
            setattr(obj, field, value)
        from . import swaplinks
        built = swaplinks.built_on(old)
        after = [o for o in old.InList if getattr(o, "BaseFeature", None) == old and o != obj]
        for o in after:
            o.BaseFeature = obj
        body.removeObject(old)
        swaplinks.hand_over(old, obj, built, changed=True)      # later sketches, fillets ... stay on its faces
        body.Tip = obj if tip in (old, None) else tip           # they stay in the part too
        doc.removeObject(old.Name)
        obj.Label = label           # after the old one is gone, or FreeCAD numbers it (Loft002)
        _keep_groups(obj, groups)
        doc.recompute()
        Gui.Selection.clearSelection()
        Gui.ActiveDocument.setEdit(obj.Name)
        return obj
    return _keep_groups(sf.make(spec, picks=picks, **carried), groups, True)


def _keep_groups(obj, groups, recompute=False):
    if obj is None or not groups:
        return obj
    try:
        for field, pairs in groups.items():
            for o, subs in pairs[:1]:
                keep_edges(obj, field, o, subs)
        if recompute:
            obj.Document.recompute()
    except Exception as _fw_err:
        _fw_log("loftsweep.py:keep_groups", _fw_err)
    return obj


def _cancel_page():
    """Cancel on FreeCAD's page: a new feature goes, an edited one goes back as it was."""
    for box in QtWidgets.QApplication.allWidgets():
        if isinstance(box, QtWidgets.QDialogButtonBox) and box.isVisible():
            button = box.button(QtWidgets.QDialogButtonBox.Cancel)
            if button is not None and button.isVisible():
                button.click()
                break
    else:
        Gui.Control.closeDialog()
    for _i in range(5):
        QtWidgets.QApplication.processEvents()


# --------------------------------------------------------------------------- the boxes on FreeCAD's pages
def _later(native, **values):
    QtCore.QTimer.singleShot(0, lambda: convert(native, **values))


def _activate_soon(name):
    """After the page conversion queued by the same click (_later runs first: connected first)."""
    QtCore.QTimer.singleShot(0, lambda: _activate_box(name, 8))


def _in_task_panel(w):
    """features-479 (Reviewer): only a box of the open task panel in the main window, not a same-named box of
    another window."""
    try:
        if w.window() is not Gui.getMainWindow():
            return False
        p = w.parentWidget()
        while p is not None:
            if p.inherits("Gui::TaskView::TaskView") or "TaskView" in type(p).__name__ or p.objectName() == "TaskView":
                return True
            p = p.parentWidget()
    except Exception:
        return True
    return False


def _activate_box(name, tries):
    """SolidWorks: after Guide curves... (or Centerline...) its group is open and its box takes the next
    pick. The new page opens from the event loop and puts the focus in its first box: wait for it."""
    try:
        from . import pmlayout
        for w in QtWidgets.QApplication.allWidgets():
            if isinstance(w, QtWidgets.QListWidget) and w.objectName() == "SWStyle_" + name and w.window().isVisible() \
                    and _in_task_panel(w):
                g = w
                while g is not None and not g.inherits("QSint::ActionGroup"):
                    g = g.parentWidget()
                if g is not None and not pmlayout._group_open(g):
                    pmlayout._show_hide(g)
                if w.isVisible():
                    w.setFocus(QtCore.Qt.OtherFocusReason)
                    if QtWidgets.QApplication.focusWidget() is w and tries <= 4:
                        return
                break
    except Exception as _fw_err:
        _fw_log("loftsweep.py:activate_box", _fw_err)
        return
    if tries > 0:
        QtCore.QTimer.singleShot(250, lambda: _activate_box(name, tries - 1))


def _group(panel, title):
    box = QtWidgets.QGroupBox(title, panel)
    box.setObjectName("SWStyle_" + "".join(title.split()).replace("/", ""))
    box.setLayout(QtWidgets.QVBoxLayout())
    box.setCheckable(False)
    return box


def _row(box, label, widget):
    row = QtWidgets.QHBoxLayout()
    row.addWidget(QtWidgets.QLabel(label, box))
    row.addWidget(widget, 1)
    box.layout().addLayout(row)
    return widget


def _option_checks(panel, native, prefix, items):
    """SolidWorks' Options checks FreeCAD's page lacks (Merge tangent faces, Show preview, Align with
    end faces). Changing one from its default makes the FreeWorks feature, which has them."""
    lay = panel.layout()
    for name, text, default, tip in items:
        cb = QtWidgets.QCheckBox(text, panel)
        cb.setObjectName("SWStyle_%s%s" % (prefix, name))
        cb.setChecked(default)
        cb.setToolTip(tip)
        cb.toggled.connect(lambda on, n=name, d=default: on != d and _later(native, **{n: on}))
        lay.addWidget(cb)


def _default_ends(box, native):
    """FreeCAD's loft through three or more profiles is SolidWorks' Default at both ends: the lists say so
    (and offer None) once the third profile is picked."""
    from .loftsweeppage import offer

    def look():
        try:
            many = len(_pairs(native.Profile)) + len(_pairs(native.Sections)) > 2
            for combo in box._fw_ends:
                if (combo.findText("Default") >= 0) == many:
                    continue
                was = combo.blockSignals(True)
                combo.clear()
                combo.blockSignals(was)
                offer(combo, LOFT_ENDS if many else CONSTRAINTS)
        except Exception as _fw_err:         # the feature or the page is gone
            _fw_log("loftsweep.py:default_ends", _fw_err)
            timer.stop()
    timer = QtCore.QTimer(box)
    timer.timeout.connect(look)
    timer.start(400)
    look()


def add_loft_boxes(panel, native):
    """Start/End Constraints, Guide Curves, Centerline Parameters and Thin Feature on FreeCAD's Loft page."""
    if panel.findChild(QtWidgets.QGroupBox, "SWStyle_StartEndConstraints") is not None:
        return
    lay = panel.layout()
    ends = _group(panel, "Start/End Constraints")
    for end in ("Start", "End"):
        combo = QtWidgets.QComboBox(ends)
        combo.setObjectName("SWStyle_Loft%sConstraint" % end)
        combo.addItems(list(CONSTRAINTS))
        combo.setToolTip("%s constraint: how the loft leaves the %s profile" % (end, "first" if end == "Start" else "last"))
        _row(ends, "%s constraint:" % end, combo)
        combo.activated.connect(lambda i, e=end, c=combo: i and _later(native, **{e + "Constraint": c.itemText(i)}))
        ends.__dict__.setdefault("_fw_ends", []).append(combo)
    _default_ends(ends, native)
    guides = _group(panel, "Guide Curves")
    g = QtWidgets.QPushButton("Guide curves...", guides)
    g.setObjectName("SWStyle_LoftGuides")
    g.setToolTip("Pick the guide curves the loft follows between the profiles")
    guides.layout().addWidget(g)
    g.clicked.connect(lambda: (sf.focus_next("Guides"), _later(native)))     # the next pick is a guide curve
    centre = _group(panel, "Centerline Parameters")
    c = QtWidgets.QPushButton("Centerline...", centre)
    c.setObjectName("SWStyle_LoftCenterline")
    c.setToolTip("Pick a centerline: the loft's sections stay square to it")
    centre.layout().addWidget(c)
    c.clicked.connect(lambda: (sf.focus_next("Centerline"), _later(native)))     # the next pick is the centerline
    micro = QtWidgets.QCheckBox("Micro tolerance", panel)
    micro.setObjectName("SWStyle_LoftMicroTolerance")
    micro.setToolTip("A finer tolerance for lofts of very small geometry")
    # SolidWorks: the group's box takes the next pick once the page is up (after the conversion)
    g.clicked.connect(lambda: _activate_soon("Guides"))
    c.clicked.connect(lambda: _activate_soon("Centerline"))
    micro.toggled.connect(lambda on: on and _later(native, MicroTolerance=True))
    lay.addWidget(micro)
    _option_checks(panel, native, "Loft", (("MergeTangent", "Merge tangent faces", True, "Faces that meet tangent become one face"),
                                           ("ShowPreview", "Show preview", True, "Show the loft while you edit it")))
    thin = _group(panel, "Thin Feature")
    t = QtWidgets.QCheckBox("Thin Feature", thin)
    t.setObjectName("SWStyle_LoftThin")
    thin.layout().addWidget(t)
    t.toggled.connect(lambda on: on and _later(native, Thin=True))
    # SolidWorks' order: ... Centerline Parameters, Sketch Tools, Options, Thin Feature, Feature
    # Scope, Curvature Display (pmlayout puts Options in its place)
    boxes = [ends, guides, centre, _sketch_tools_box(panel, native), thin]
    if native.TypeId.startswith("PartDesign::Subtractive"):
        boxes.append(_scope_box(panel, native))
    boxes.append(_curvature_box(panel, native))
    for b in boxes:
        lay.addWidget(b)


def _curvature_box(panel, native):
    """SolidWorks' Curvature Display group (Mesh preview, Zebra stripes, Curvature combs) drawn on
    the loft's or sweep's own faces while the page is open."""
    from . import curvdisplay
    box = _group(panel, "Curvature Display")
    name = (native.Document.Name, native.Name)

    def shape():
        obj = App.getDocument(name[0]).getObject(name[1])
        return curvdisplay.shown(obj) if obj is not None else None
    curv = curvdisplay.CurvatureDisplay(shape, box)
    curv.setTitle("")
    curv.setFlat(True)
    box.layout().addWidget(curv)
    overlays = (curv.mesh_overlay, curv.comb_overlay)
    box.destroyed.connect(lambda *a: [o.clear() for o in overlays])
    return box


class _DragSketch(QtCore.QObject):
    """SolidWorks' Sketch Tools on Loft: Drag Sketch, then click one of the loft's profile sketches
    and move it along its plane's normal (the loft follows); Undo sketch drag puts the last one back."""

    def __init__(self, box, native):
        super().__init__(box)
        self.doc, self.name = native.Document.Name, native.Name
        self.undo_stack = []      # (sketch name, where it was: see _place)
        self.sketch = None
        lay = box.layout()
        row = QtWidgets.QHBoxLayout()
        self.drag = QtWidgets.QToolButton(box)
        self.drag.setObjectName("SWStyle_LoftDragSketch")
        self.drag.setText("Drag Sketch")
        self.drag.setCheckable(True)
        self.drag.setToolTip("Pick a profile sketch, then move it: the loft follows")
        self.undo = QtWidgets.QToolButton(box)
        self.undo.setObjectName("SWStyle_LoftUndoDrag")
        self.undo.setText("Undo sketch drag")
        self.undo.setEnabled(False)
        row.addWidget(self.drag)
        row.addWidget(self.undo)
        row.addStretch(1)
        lay.addLayout(row)
        self.which = QtWidgets.QLabel("", box)
        self.which.setObjectName("SWStyle_LoftDragWhich")
        lay.addWidget(self.which)
        self.move = QtWidgets.QDoubleSpinBox(box)
        self.move.setObjectName("SWStyle_LoftDragDistance")
        self.move.setRange(-1e5, 1e5)
        self.move.setDecimals(2)
        self.move.setSuffix(" mm")
        self.move.setSingleStep(1.0)
        self.move.setToolTip("How far the picked sketch moves along its normal")
        self.move.setVisible(False)
        lay.addWidget(self.move)
        self.base = None
        self.drag.toggled.connect(self._toggled)
        self.undo.clicked.connect(self.undo_drag)
        self.move.valueChanged.connect(self._moved)
        self._listening = False
        box.destroyed.connect(self._stop)

    def feature(self):
        try:
            return App.getDocument(self.doc).getObject(self.name)
        except Exception:
            return None

    def profiles(self):
        f = self.feature()
        if f is None:
            return []
        out = []
        prof = getattr(f, "Profile", None)
        prof = prof[0] if isinstance(prof, tuple) else prof
        if prof is not None:
            out.append(prof)
        for item in getattr(f, "Sections", []) or []:
            o = item[0] if isinstance(item, tuple) else item
            if o is not None and o not in out:
                out.append(o)
        return [o for o in out if o.TypeId == "Sketcher::SketchObject"]

    def _toggled(self, on):
        """Drag Sketch on: a click on a profile sketch in the view picks it (the click is kept from
        FreeCAD's page, which would take the sketch out of the loft), or pick it in the list."""
        if on:
            self._listen()
            self.which.setText("Pick a profile sketch" if self.sketch is None else self.which.text())
        else:
            self._stop()

    def _listen(self):
        if self._listening:
            return
        try:
            from pivy import coin
            self.view = Gui.ActiveDocument.ActiveView
            self.callback = self.view.addEventCallbackPivy(coin.SoMouseButtonEvent.getClassTypeId(), self._clicked)
            self._listening = True
        except Exception:
            self._listening = False

    def _stop(self, *args):
        if self._listening:
            try:
                from pivy import coin
                self.view.removeEventCallbackPivy(coin.SoMouseButtonEvent.getClassTypeId(), self.callback)
            except Exception as _fw_err:
                _fw_log("loftsweep.py:1062", _fw_err)
            self._listening = False

    def _clicked(self, cb):
        from pivy import coin
        event = cb.getEvent()
        if not coin.SoMouseButtonEvent.isButtonPressEvent(event, coin.SoMouseButtonEvent.BUTTON1):
            return
        pos = event.getPosition().getValue()
        info = self.view.getObjectInfo((int(pos[0]), int(pos[1])))
        name = self.sketch_at(info)
        if name:
            cb.setHandled()
            from . import safe_later as _sl; _sl.later(0, lambda n=name: self.pick(n), self, "move")

    def sketch_at(self, info):
        if not info:
            return None
        names = [p.Name for p in self.profiles()]
        for key in ("Object", "SubName"):
            text = str(info.get(key, "") or "")
            for part in text.split("."):
                if part in names:
                    return part
        return None

    def pick(self, name):
        doc = App.getDocument(self.doc)
        sk = doc.getObject(name)
        if sk is None:
            return False
        self.sketch = name
        self.base = App.Placement(getattr(sk, self._place(sk)))
        self.undo_stack.append((name, App.Placement(self.base)))
        self.undo.setEnabled(True)
        self.which.setText("Dragging %s" % sk.Label)
        self.move.blockSignals(True)
        self.move.setValue(0.0)
        self.move.blockSignals(False)
        self.move.setVisible(True)
        return True

    @staticmethod
    def _place(sk):
        """The property that says where a sketch is: its offset from what it is attached to, or its own place."""
        return "Placement" if getattr(sk, "MapMode", "Deactivated") == "Deactivated" else "AttachmentOffset"

    def _moved(self, value):
        doc = App.getDocument(self.doc)
        sk = doc.getObject(self.sketch) if self.sketch else None
        if sk is None or self.base is None:
            return
        offset = App.Placement(self.base)
        offset.Base = offset.Base + offset.Rotation.multVec(App.Vector(0, 0, 1)) * float(value)
        setattr(sk, self._place(sk), offset)
        doc.recompute()

    def undo_drag(self):
        if not self.undo_stack:
            return False
        name, before = self.undo_stack.pop()
        doc = App.getDocument(self.doc)
        sk = doc.getObject(name)
        if sk is not None:
            setattr(sk, self._place(sk), before)
            doc.recompute()
        if name == self.sketch:
            self.base = App.Placement(before)
            self.move.blockSignals(True)
            self.move.setValue(0.0)
            self.move.blockSignals(False)
        self.undo.setEnabled(bool(self.undo_stack))
        return True


def _sketch_tools_box(panel, native):
    box = _group(panel, "Sketch Tools")
    box._drag = _DragSketch(box, native)
    return box


def _scope_box(panel, native):
    scope = _group(panel, "Feature Scope")
    a = QtWidgets.QRadioButton("All bodies", scope)
    s = QtWidgets.QRadioButton("Selected bodies", scope)
    a.setChecked(True)
    scope.layout().addWidget(a)
    scope.layout().addWidget(s)
    s.setObjectName("SWStyle_ScopeSelected")
    s.toggled.connect(lambda on: on and _later(native, Scope="Selected bodies"))
    return scope


def add_sweep_boxes(panel, native):
    """Circular Profile, the other Profile twist values, Start/End Tangency and Thin Feature on
    FreeCAD's Pipe page."""
    if panel.findChild(QtWidgets.QGroupBox, "SWStyle_StartEndTangency") is not None:
        return
    lay = panel.layout()
    kind = QtWidgets.QRadioButton("Circular Profile", panel)
    kind.setObjectName("SWStyle_SweepCircular")
    kind.setToolTip("Sweep a circle of a set diameter along the path, with no profile sketch")
    sketch = QtWidgets.QRadioButton("Sketch Profile", panel)
    sketch.setChecked(True)
    lay.insertWidget(0, sketch)
    lay.insertWidget(1, kind)
    kind.toggled.connect(lambda on: on and _later(native, ProfileType="Circular Profile"))
    if native.TypeId == "PartDesign::SubtractivePipe":
        # SolidWorks' Swept Cut has a third choice: a tool body moved along the path
        solid = QtWidgets.QRadioButton("Solid Profile", panel)
        solid.setObjectName("SWStyle_SweepSolid")
        solid.setToolTip("Cut with a tool body (a body of revolution) moved along the path")
        lay.insertWidget(2, solid)
        solid.toggled.connect(lambda on: on and _later(native, ProfileType="Solid Profile"))
    twist = panel.window().findChild(QtWidgets.QComboBox, "SWStyle_ProfileTwist")
    OWN_TWISTS = ("Specify Twist Value", "Tangent to Adjacent Faces", "Follow Path and 1st Guide Curve",
                  "Follow 1st and 2nd Guide Curves")
    if twist is not None and twist.findText("Specify Twist Value") < 0:
        for text in OWN_TWISTS:
            if twist.findText(text) < 0:
                twist.addItem(text)
        twist.activated.connect(lambda i, c=twist: c.itemText(i) in OWN_TWISTS and _later(native, Twist=c.itemText(i)))
    # Direction: with the profile part way along the path, sweep one way, the other, or both
    way = QtWidgets.QWidget(panel)
    way.setObjectName("SWStyle_SweepDirection")
    # two columns, so the three choices keep the pane at SolidWorks' 300 px (one row was 328)
    wl = QtWidgets.QGridLayout(way)
    wl.setContentsMargins(0, 0, 0, 0)
    wl.setHorizontalSpacing(6)
    wl.setVerticalSpacing(2)
    for i, text in enumerate(SWEEP_DIRECTIONS):
        b = QtWidgets.QRadioButton(text, way)
        b.setObjectName("SWStyle_Sweep" + text.replace(" ", ""))
        b.setChecked(i == 0)
        if i:
            b.toggled.connect(lambda on, t=text: on and _later(native, SweepDirection=t))
        wl.addWidget(b, i // 2, i % 2)
    lay.insertWidget(3 if native.TypeId == "PartDesign::SubtractivePipe" else 2, way)
    # SolidWorks shows the three choices only when the path runs both ways from the profile (look audit Z6)
    state = {"key": None}

    def _way_shown():
        try:
            key = (str(getattr(native, "Profile", None)), str(getattr(native, "Spine", None)))
            if key == state["key"]:
                return
            state["key"] = key
            on = _native_both_ways(native)
            if way.isHidden() == on:
                way.setVisible(on)
        except RuntimeError:
            timer.stop()
    timer = QtCore.QTimer(way)
    timer.timeout.connect(_way_shown)
    timer.start(400)
    way.hide()
    QtCore.QTimer.singleShot(0, _way_shown)
    _option_checks(panel, native, "Sweep", (("MergeTangent", "Merge tangent faces", True, "Faces that meet tangent become one face"),
                                            ("ShowPreview", "Show preview", True, "Show the sweep while you edit it"),
                                            ("AlignEndFaces", "Align with end faces", False, "Carry the sweep on to the faces its ends meet")))
    _align = panel.findChild(QtWidgets.QCheckBox, "SWStyle_SweepAlignEndFaces")
    if _align is not None:
        _align.setObjectName("SWStyle_SweepAlignEnds")     # the name the PC copy gave it
    ends = _group(panel, "Start/End Tangency")
    for end in ("Start", "End"):
        combo = QtWidgets.QComboBox(ends)
        combo.setObjectName("SWStyle_Sweep%sTangency" % end)
        combo.addItems(list(TANGENCY))
        _row(ends, "%s tangency type:" % end, combo)
        combo.activated.connect(lambda i, e=end: i and _later(native, **{e + "Tangency": "Path Tangent"}))
    thin = _group(panel, "Thin Feature")
    t = QtWidgets.QCheckBox("Thin Feature", thin)
    t.setObjectName("SWStyle_SweepThin")
    thin.layout().addWidget(t)
    t.toggled.connect(lambda on: on and _later(native, Thin=True))
    boxes = [ends, thin]
    if native.TypeId.startswith("PartDesign::Subtractive"):
        boxes.append(_scope_box(panel, native))
    boxes.append(_curvature_box(panel, native))
    for b in boxes:
        lay.addWidget(b)
