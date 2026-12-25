# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks' Shell with Multi-thickness Settings: some walls get a thickness of their own.

FreeCAD's PartDesign::Thickness has one wall thickness, so a shell with multi-thickness faces is
a PartDesign::FeaturePython of its own (same tree place, icon and page as Shell1):

- the solid is hollowed at the thinnest of all the thicknesses (FreeCAD's makeThickness),
- every wall that should be thicker gets the slab between its face and that face moved inward
  by its thickness, kept inside the original solid, fused on. With SharpCorners the thin wall's own
  moved face is grown instead, the faces round it carrying on, so the walls meet in sharp corners.

Sharp corners (ShellSharpCorners): where two walls turn away from each other (an inside corner of the
part, or an outside corner of a Shell outward) SolidWorks carries both walls on until they meet;
FreeCAD's own default rolls a round there. Shells saved without the SharpCorners property keep the
round corners they were made with.

The Shell page (filletpm.ShellPanel) makes this feature when its Multi-thickness Faces box has
faces, and FreeCAD's own Thickness when it has none.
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
import time

import FreeCAD as App
from . import manyinside, soundshape
from .facemerge import tidy

TYPE = "PartDesign::FeaturePython"
ICON = "FEATURES_SHELL"
TOL = 1e-3
SHARP_TIP = "The walls carry on until they meet at corners (off: the corners are rounded)"


class _Stop(BaseException):
    """Ends the Shell now being made. Not an Exception: the ways below go on with the next one after any of those."""


# A Shell takes a second on most parts, but on one that FreeCAD's own Shell can't do, the ways below can take minutes, mostly for
# nothing. On the Shell page (ON_PAGE) the whole Shell is then tried in a FreeCAD of its own first, see shelltrial: ASKED tells
# the page. Everywhere else (a rebuild, an opened file) it stops after ANYWHERE seconds, between two steps.
ANYWHERE = 600
HERE = 5                # seconds in this process before the page asks
PREVIEW = 10            # a preview that takes longer is left for OK
ON_PAGE = [None]        # "preview" or "ok": the Shell page asks, see ahead
ASKED = [None]          # the job the page has to have tried, or why there is no preview
READY = [None]          # (job, shell or error, whether some corners are rounded): made for the page, taken by the rebuild
ASK = "ask"
WORKING = "Working out this shell. The preview appears when it is ready."
TAKES = "This shell takes about %d seconds to make, so there is no preview. Click OK to make it."
_END = [None]           # time.monotonic() at which it stops
_TOLD = [None]          # ASK, or the steps of the trial: [[kind, how it ended], ...]
STEPS = []              # the same of the Shell now being made. How it ended: True, None (nothing came out), False (an error)
LOST = [0.0]            # the seconds in steps that came to nothing
SPENT = [0.0]           # the seconds of the last FreeCAD Shell
APART = [False]         # this is the other process of shelltrial, where a Shell may take as long as it likes
BY_FACE = [False]       # the Shell now being made gets its names from the part's faces (shellnames): one made elsewhere will do
LOOSE = [False]         # a Shell of FreeWorks from an older file is being made: FreeCAD's result counts there as it did
WATCH = [None]          # shelltrial.Making: the window with Cancel while OK makes the Shell here
COPIES, COPIES_WAIT = 8, 3.0    # so often, and for so many seconds, FreeCAD's Shell with Intersection on is asked again
ONE_BY_ONE = 60         # so many walls are joined one after the other, when all at once came to nothing
MANY_FACES, PLAIN_FACES, MANY_ROUNDS, MANY_WALLS = 40, 200, 5, 20      # from there on a single call can take minutes
OPENING = [0]           # above 0 while a SOLIDWORKS file is opened: mend is quick then
QUICK = [False]         # in such a mend: MEND_WAIT seconds, and not the rounds off all at once (7 minutes on a base plate)
MEND_WAIT = 20.0
OPENING_WAIT = 30.0     # the import looks for the open faces: 56 choices on a base plate, each mended in vain. So long
OPENING_VAIN = 6        # and so often for one solid and thickness; the mends that make the shell don't count
_GAVE_UP = {}           # solid and thickness: (seconds, how many) of the mends in vain, when the last one ended


def _mend_time(solid, t):
    """(key, what was in vain so far, seconds) for one more mend of this solid while a file is opened."""
    key = len(solid.Faces), round(solid.Volume, 6), round(t, 6)
    lost, count, ended = _GAVE_UP.get(key, (0.0, 0, 0.0))
    if time.monotonic() - ended > 60:       # an opening before this one
        lost, count = 0.0, 0
    return key, (lost, count), min(MEND_WAIT, OPENING_WAIT - lost) if count < OPENING_VAIN else 0


def start(seconds=0, told=None):
    del STEPS[:]
    LOST[0], _TOLD[0] = 0.0, told
    _END[0] = time.monotonic() + seconds if seconds > 0 else None


def _tick():
    """Between two steps."""
    if WATCH[0] is not None and WATCH[0].look():
        raise _Stop()
    if _END[0] is not None and time.monotonic() > _END[0]:
        raise _Stop()


STOPPED_HERE = "The shell was stopped before it was made. Rebuild (Ctrl+B) to make it, or edit it."
_STOPS = {}             # a Shell that was stopped -> what it was to be made from: it isn't tried again by itself while that stays


def forget_stop(feature):
    """The Shell page is open on it: the person asks for this Shell again."""
    _STOPS.pop(_stop_name(feature), None)


def stopped(feature):
    """The person stopped this Shell, and nothing it is made from has changed since."""
    return _stop_name(feature) in _STOPS


def waits_for_ok(feature):
    """Its page is open: OK makes this Shell though nothing was changed there, as it was stopped at its last rebuild."""
    return stopped(feature) or STOPPED_HERE in (left_wrong(feature) or feature.getStatusString())


def _stop_name(feature):
    return feature.Document.Name, feature.Document.Uid, feature.Name


def ask_again(doc):
    """Rebuild (Ctrl+B) was pressed: a Shell that was stopped is made now, also right after its Cancel. FreeCAD's own Shell is
    done for FreeCAD, only its repair was stopped: without a touch Rebuild passes it by, and the part stays as it is."""
    _STOPS.clear()
    for obj in doc.findObjects("PartDesign::Thickness"):
        if STOPPED_HERE in (left_wrong(obj) or ""):
            obj.touch()


class _InRebuild:
    """A Shell made or mended in a plain rebuild, after an edit further up the tree: when it takes more than a second it gets the
    small window with Cancel that OK on the Shell page has. Without it nothing could stop it, for up to two minutes.
    Switch ShellCancelRebuild."""

    def __init__(self, feature, solid):
        centre = solid.CenterOfGravity
        self.name = _stop_name(feature)
        self.made_from = [round(n, 4) for n in (solid.Volume, solid.Area, *centre, feature.Value.Value)] + [
            str(getattr(feature, name, None)) for name in ("Reversed", "Join", "Intersection", "SharpCorners", "MultiFaces", "MultiValues")
        ] + list(feature.Base[1] if feature.Base else ())
        self.title, self.making = feature.Label, None

    def _wanted(self):
        if not App.GuiUp or OPENING[0] or WATCH[0] is not None or ON_PAGE[0] or READY[0] is not None \
                or not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellCancelRebuild", True):
            return None
        import FreeCADGui as Gui
        from PySide import QtCore, QtWidgets
        window = Gui.getMainWindow()
        if window is None or not window.isVisible() or QtWidgets.QApplication.mouseButtons() != QtCore.Qt.NoButton:
            return None             # (a window would take the mouse away in the middle of a drag)
        return window

    def __enter__(self):
        # One edit can rebuild the part several times, and a feature that failed is made again at each later rebuild
        if _STOPS.get(self.name) == self.made_from:
            raise RuntimeError(STOPPED_HERE)
        _STOPS.pop(self.name, None)
        window = self._wanted()
        if window is not None:
            from . import shelltrial
            self.making = shelltrial.Making(window, self.title).__enter__()
        return self

    def __exit__(self, kind, error, _where):
        if self.making is None:
            return
        self.making.__exit__()
        if self.making.ended and kind is not None:
            _STOPS[self.name] = self.made_from
            raise RuntimeError(STOPPED_HERE) from None


def _long(kind, step):
    """step(), a FreeCAD call that can take minutes, in which nothing can stop it. Not here before the trial has done it, and not
    again when it came to nothing there."""
    _tick()
    if _TOLD[0] == ASK or QUICK[0] and kind == "rounds":
        raise _Stop()
    number = len(STEPS)
    told = _TOLD[0][number] if _TOLD[0] and number < len(_TOLD[0]) else None
    if told is not None and told[0] != kind:
        told = _TOLD[0] = None          # it went another way here
    if told is not None and told[1] is not True:
        STEPS.append(list(told))
        if told[1] is None:
            return None
        raise RuntimeError(FAILED)
    STEPS.append([kind, False])
    began, out = time.monotonic(), None
    try:
        out = step()
        STEPS[number][1] = None if out is None else True
        return out
    finally:
        if out is None:
            LOST[0] += time.monotonic() - began


def is_multi_shell(obj):
    try:
        return obj.TypeId == TYPE and isinstance(obj.Proxy, MultiShellFeature)
    except Exception:
        return False


def _same(a, b):
    if a.isSame(b):
        return True
    try:
        if lean_on():
            # ShellLean: faces far apart are not the same face; their areas (5 ms each on the plate)
            # are not needed. Loose on purpose: a meshed face's box can be a little short.
            ba, bb = a.BoundBox, b.BoundBox
            slack = 1e-2 + 1e-3 * max(ba.DiagonalLength, bb.DiagonalLength)
            if (ba.Center - bb.Center).Length > slack or abs(ba.DiagonalLength - bb.DiagonalLength) > slack:
                return False
        return abs(a.Area - b.Area) < 1e-7 and (a.CenterOfMass - b.CenterOfMass).Length < 1e-7
    except Exception:
        return False


def _slab(face, t, solid, outward=False):
    """The solid between a face of solid and that face moved t inward, inside solid (outward:
    moved t outward, outside solid)."""
    slab = face.makeOffsetShape(t if outward else -t, 1e-6, fill=True)   # a solid's face normal points out
    return slab.cut(solid) if outward else slab.common(solid)


def lean_on():
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellLean", True)
    except Exception:
        return True


def big(solid):
    """ShellLean: a part with more faces than the ShellRescueMaxFaces setting (default 500). There
    FreeCAD's shell with Intersection on, and the face-by-face way, run for minutes (58 s and 5 min
    on an 806-face plate) and still fail: the shell is made the plain way or refused at once, as
    SolidWorks does."""
    if not lean_on():
        return False
    try:
        import FreeCAD as App
        limit = App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetInt("ShellRescueMaxFaces", 500)
        return limit > 0 and solid.countElement("Face") > limit
    except Exception:
        return False


def sharp_on():
    """New shells get sharp corners, as SolidWorks makes them (off: FreeCAD's round ones)."""
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellSharpCorners", True)
    except Exception:
        return True


def is_sharp(feature):
    """A saved shell's corners: its SharpCorners, or for one made without it, FreeCAD's own Join."""
    try:
        if "SharpCorners" in feature.PropertiesList:
            return bool(feature.SharpCorners)
        return getattr(feature, "Join", "Arc") == "Intersection"
    except Exception:
        return False


def mark_sharp(feature, on):
    """FreeCAD's own Thickness says how its corners were asked for: on a big part with no corner that
    needs it the (much faster) Arc join is used, and an edit must still know."""
    if "SharpCorners" not in feature.PropertiesList:
        if not on:
            return
        feature.addProperty("App::PropertyBool", "SharpCorners", "Shell", SHARP_TIP)
    if bool(feature.SharpCorners) != bool(on):
        feature.SharpCorners = bool(on)


ARC, SHARP = 0, 2       # OpenCascade's GeomAbs_JoinType: how two moved faces are joined across a gap
SHARP_ALWAYS = 100      # with more faces than this the sharp join (10 times slower on 800 faces) is
                        # used only when the part has a corner that needs it


def _normal(face, point):
    return face.normalAt(*face.Surface.parameter(point))


def _corner(edge, face, other):
    """+1 where face and other make an outside corner of the solid at edge, -1 an inside corner, 0 smooth."""
    a, b = edge.ParameterRange
    at = 0.5 * (a + b)
    mid = edge.valueAt(at)
    n1, n2 = _normal(face, mid), _normal(other, mid)
    if n1.dot(n2) > 0.99995:            # about half a degree
        return 0
    into = n1.cross(edge.tangentAt(at))
    if edge.Orientation == "Reversed":  # the face lies on the left of its own edges
        into = -into
    lean = into.dot(n2)
    return 1 if lean < 0 else -1


def gap_corners(solid, removed, outward=False, first=False):
    """[(edge, face, other)]: the edges between two staying faces where the moved walls turn away from
    each other and the shell must fill the corner (first: the first one is enough)."""
    owners, out = {}, []
    want = 1 if outward else -1
    gone = {}
    for r in removed:
        gone.setdefault(r.hashCode(), []).append(r)
    for face in solid.Faces:
        if any(face.isSame(r) for r in gone.get(face.hashCode(), ())):
            continue
        for edge in face.Edges:
            seen = owners.setdefault(edge.hashCode(), [])
            pair = next((p for p in seen if p[0].isSame(edge)), None)
            if pair is None:
                seen.append((edge, face))
                continue
            seen.remove(pair)
            if pair[1].isSame(face):
                continue                    # a seam
            try:
                if _corner(edge, face, pair[1]) == want:
                    out.append((edge, face, pair[1]))
                    if first:
                        return out
            except Exception:
                continue                    # a point-like edge has no direction
    return out


def joins(solid, removed, outward=False, sharp=False):
    """The ways FreeCAD's makeThickness is asked to join the walls, best first."""
    if not sharp:
        return (ARC,)
    if gap_corners(solid, removed, outward, first=True):
        return (SHARP,)
    # no corner needs it now: the same shell either way. Small parts take the sharp join, so that a
    # corner added earlier in the tree later on comes out sharp too.
    return (SHARP, ARC) if solid.countElement("Face") <= SHARP_ALWAYS else (ARC,)


_NATIVE = []    # ShellLean: [(solid, removed, t, outward, inter, join, result)], newest last; holds the shapes


def _native_memo(solid, removed, t, outward, inter, join=ARC):
    for entry in reversed(_NATIVE):
        s, r, tt, o, i, j, out = entry
        if (i == inter and j == (join, _loose()) and o == bool(outward) and abs(tt - t) < 1e-9 and len(r) == len(removed)
                and s.isPartner(solid) and all(a.isSame(b) for a, b in zip(r, removed))):
            return True, out
    return False, None


def remember_native(solid, removed, t, outward, inter, out, join=ARC):
    """A result of FreeCAD's shell found elsewhere (the Shell page's own feature): not tried again."""
    if not lean_on():
        return
    _NATIVE.append((solid, list(removed), float(t), bool(outward), bool(inter), (join, _loose()), out))
    del _NATIVE[:-8]


def forget_native():
    del _NATIVE[:]


def _bulges(face, t):
    """A free-form face that rounds outwards somewhere with a radius of t or less (to 0.01 mm): a fillet on an oval edge."""
    turn = -1.0 if face.Orientation == "Forward" else 1.0
    u0, u1, v0, v1 = face.ParameterRange
    spots = (0.1, 0.3, 0.5, 0.7, 0.9)
    return any(turn * k * (t + 0.0101) >= 1.0 for a in spots for b in spots
               for k in face.curvatureAt(u0 + a * (u1 - u0), v0 + b * (v1 - v0)))


def _endless(solid, removed, t, outward):
    """makeThickness with sharp corners now and then never comes back, and FreeCAD with it: the wall is as thick as a fillet on
    an oval edge is round, or thicker."""
    try:
        return not outward and any(
            f.Surface.TypeId == "Part::GeomBSplineSurface" and _bulges(f, t) and not any(_same(f, r) for r in removed)
            for f in solid.Faces)
    except Exception as _fw_err:
        _fw_log("multishell.py:endless", _fw_err)
        return False


def _native(solid, removed, t, outward, inter, join):
    """Such a shell comes from another FreeCAD, which is ended when it takes too long; that costs half a second."""
    from . import shelltrial
    if join == SHARP and shelltrial.limit() and _endless(solid, removed, t, outward):
        return shelltrial.native_there(solid, removed, t)
    return _native_once(solid, removed, t, outward, inter, join)


PLAIN = "Part::GeomPlane", "Part::GeomCylinder", "Part::GeomCone", "Part::GeomSphere", "Part::GeomToroid"


def _apart(solid):
    """Its Shells are made in the other process only. FreeCAD's calls for a wall behind a free-form face (from an oval, a curve
    drawn freely, a loft) now and then never come back, or close FreeCAD: with one such part in thirty."""
    from . import shelltrial
    return not APART[0] and shelltrial.limit() > 0 and any(f.Surface.TypeId not in PLAIN for f in solid.Faces)


def _asked_apart(solid, removed, t, outward, sharp, seconds=MEND_WAIT):
    """What the other process says of this shell of such a part, see shelltrial.job. None: any other part, or no such process."""
    if not _apart(solid):
        return None
    from . import shelltrial
    job = shelltrial.job(solid, removed, t, [], outward, sharp)
    if OPENING[0]:
        job["limit"], job["quick"] = min(job["limit"], max(1, int(seconds))), True
    answer = shelltrial.known(job) or shelltrial.now(job)
    return None if "cannot" in answer else answer


def native_ok(solid, removed, t, outward=False, intersection=None, join=ARC):
    """FreeCAD's makeThickness, or None when it fails or hands the solid back unchanged (it does that
    when an open face is tangent to a fillet next to it). An invalid result is tried again with
    Intersection on (a Dome on the part: the plain shell was not a valid solid); intersection=False or
    True asks for that one only. ShellLean: each answer is kept, and a big part gets no Intersection
    retry."""
    tries = (False, True) if intersection is None else (bool(intersection),)
    if join == SHARP:       # sharp corners with Intersection on: OpenCascade can crash, and FreeCAD with it
        tries = tuple(i for i in tries if not i)
    if big(solid):
        tries = tuple(i for i in tries if not i)
    for inter in tries:
        _tick()
        known, out = _native_memo(solid, removed, t, outward, inter, join) if lean_on() else (False, None)

        def made():
            if known:
                return out
            began = time.monotonic()
            shell = _native(solid, removed, t, outward, inter, join)
            SPENT[0] = time.monotonic() - began
            remember_native(solid, removed, t, outward, inter, shell, join)
            return shell
        # with Intersection on 5 to 20 seconds and more from 50 faces on, hardly ever for a shell
        alone = solid.countElement("Face") > (MANY_FACES if inter else PLAIN_FACES) and not (known and _TOLD[0] == ASK)
        shell = _long("native", made) if alone else made()
        if shell is not None:
            return shell
    return None


def native_way(solid, removed, t, outward=False, sharp=False, page=None):
    """(join, intersection) with which FreeCAD's own Thickness makes this shell, or None. page: "preview" or "ok" for the Shell
    page, which gets ASK while only a trial can tell. None too where FreeCAD's own feature could stand still at a rebuild."""
    from . import shelltrial
    if APART[0] and any(f.Surface.TypeId not in PLAIN for f in solid.Faces) or _apart(solid):
        return None
    if page and shelltrial.limit():
        answer = shelltrial.known(shelltrial.job(solid, removed, t, [], outward, sharp))
        if answer is None:
            start(HERE, ASK)
        elif "cannot" in answer:
            start(shelltrial.limit())
        elif answer.get("native") and page == "preview" and answer["again"] > PREVIEW:
            return ASK
        else:
            return tuple(answer["native"]) if answer.get("native") else None
    else:
        start()
    try:
        for join in joins(solid, removed, outward, sharp):
            for inter in (False, True):
                if native_ok(solid, removed, t, outward, intersection=inter, join=join) is not None:
                    return join, inter
        return None
    except _Stop:
        return ASK if _TOLD[0] == ASK else None
    finally:
        start()


def _native_once(solid, removed, t, outward, inter, join=ARC):
    wrong = []
    out = _native_try(solid, removed, t, outward, inter, join, wrong)
    if out is not None or not inter or _loose() or solid.countElement("Face") > MANY_FACES:
        return out
    # with Intersection on it depends on where the part lies in the computer's memory whether OpenCascade gets it right: the same
    # part was right in 2 of 3 starts of FreeCAD. A copy lies elsewhere
    numbers = [next((i for i, f in enumerate(solid.Faces) if f.isSame(r)), None) for r in removed]
    if None in numbers:
        return None
    end, copies = time.monotonic() + COPIES_WAIT, []
    while len(copies) < COPIES and time.monotonic() < end:
        _tick()
        copies.append(solid.copy())             # kept, or the next one lies in the same place
        faces = copies[-1].Faces
        out = _native_try(copies[-1], [faces[i] for i in numbers], t, outward, inter, join, wrong)
        if out is not None:
            return out
    return None


def _native_try(solid, removed, t, outward, inter, join, wrong):
    """wrong: the volumes of wrong results. The same one again isn't looked at once more, that takes the most time."""
    try:
        out = solid.makeThickness(removed, t if outward else -t, TOL, inter, False, 0, join)
    except Exception:
        return None
    if out.isNull() or not out.Solids or abs(out.Volume - solid.Volume) <= 1e-7 * max(1.0, solid.Volume) \
            or any(abs(out.Volume - v) <= 1e-7 * abs(v) for v in wrong):
        return None
    if soundshape.whole(out) and not wrong_shell(out, solid, removed, t, outward) and (_loose() or not _into_itself(out, t)):
        return out
    wrong.append(out.Volume)
    return None


def _loose():
    """Switch ShellSteadyWalls."""
    return LOOSE[0] or not App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellSteadyWalls", True)


def _into_itself(out, t):
    """The small face at a corner of the inside runs through itself, though FreeCAD calls the solid valid (three chamfers that meet
    at a pocket): what is solid there and what is not comes out by chance, and so did wrong_shell. Only faces of a few wall
    thicknesses: this look at a long free-form one can take for ever."""
    if not walls_checked():
        return False
    for face in out.Faces:
        if face.Surface.TypeId in PLAIN or face.Length > 10 * t:
            continue
        try:
            face.check(True)
        except ValueError as found:
            if "BOPAlgo SelfIntersect" in str(found):
                return True
        except Exception as _fw_err:
            _fw_log("multishell.py:into itself", _fw_err)
    return False


def walls_checked():
    try:
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellWallsChecked", True)
    except Exception:
        return True


def wrong_shell(out, solid, removed, t, outward=False):
    """A wall is missing, a part of the body that should be hollow is not, or no solid has this volume: on a thin ring
    with notches FreeCAD called a shell of 3.5e168 or -3.9 mm3 done, and valid."""
    box = solid.BoundBox
    most = (box.XLength + 2 * t) * (box.YLength + 2 * t) * (box.ZLength + 2 * t) if outward else solid.Volume
    if not 0 < out.Volume <= most * (1 + 1e-6):
        return True
    if walls_checked() and any(_same(f, r) for r in removed for f in out.Faces):
        return True             # the open face is still there: closed, where a round runs smoothly into that face
    return lost_wall(out, solid, removed) or still_solid(out, solid, removed, t, outward)


PROBES = 60             # still_solid: on a part with more faces than this not every face gets a point
SLOW_PROBES = 15        # and of the points without a new face at the wall's depth so many are looked into


def _past_corner(face, info, point, faces, t, side):
    """The point is nearest to an edge of the flat face, and too far in front of the flat face at that edge's other
    side for the corner of their two walls."""
    if info[0] != "Edge":
        return False
    edge = face.Edges[info[1]]
    for other in faces:
        if not other.isSame(face) and _is_flat(other) and any(e.isSame(edge) for e in other.Edges):
            return (point - other.CenterOfMass).dot(_normal(other, other.CenterOfMass)) * side > 1.01 * t
    return False


def _in_a_wall(point, spot, faces, own, t, side):
    """The point (spot: as a vertex) belongs to the wall of one of faces, or to the corner where two walls carry on to
    each other: it is nearest to the rim of a face there, and not deeper than t behind it (side: 1 where that is
    outside, -1 inside)."""
    rims = 0
    for face in faces:
        far, _points, infos = face.distToShape(spot)
        if far < 1.01 * t:
            return True
        if face.isSame(own) or all(info[0] == "Face" for info in infos):
            continue
        if not _is_flat(face):
            if far < 1.75 * t:              # 1.73 t in the corner of three walls square to each other
                return True
        elif -0.01 * t < (point - face.CenterOfMass).dot(_normal(face, face.CenterOfMass)) * side < 1.01 * t \
                and not all(_past_corner(face, info, point, faces, t, side) for info in infos):
            rims += 2 if far < 1.75 * t else 1
    return rims > 1


def _opens(gone, face, point, t):
    """Outward, the wall of face may end before point, because of the open face gone: point is near it, or past its
    plane where the two faces meet (the wall round a rounded edge is cut off there, however large the round is)."""
    import Part
    if gone.distToShape(Part.Vertex(point))[0] < t:
        return True
    return _is_flat(gone) and (point - gone.CenterOfMass).dot(_normal(gone, gone.CenterOfMass)) > 0 and \
        any(e.isSame(x) for e in face.Edges for x in gone.Edges)


def still_solid(out, solid, removed, t, outward=False):
    """Is there material behind a wall, deeper than its thickness, or none in the middle of a wall? FreeCAD's
    makeThickness can hollow one boss and leave the rest of the body solid, and calls the solid valid (17,056 mm3 where
    5,228 is right). Switch ShellWallsChecked."""
    if not walls_checked():
        return False
    try:
        import Part
        stay = [f for f in solid.Faces if not any(_same(f, r) for r in removed)]
        if not stay:
            return False
        low, high = _boxes(stay)
        faces = out.Faces
        low_o, high_o = _boxes(faces)
        holds, slow = {}, 0
        side = 1.0 if outward else -1.0

        def on_new_face(point):
            for i in ((low_o <= tuple(point)) & (high_o >= tuple(point))).all(axis=1).nonzero()[0]:
                if i not in holds:
                    holds[i] = _holder(faces[i])
                if holds[i](point):
                    return True
            return False

        few = len(stay) <= PROBES
        flat = [(f.CenterOfMass, _normal(f, f.CenterOfMass)) for f in faces if few and _is_flat(f)]
        spots = []          # (face, a point on it, the way into its wall, points in the wall, a point just behind the wall)
        for face in stay[::-(-len(stay) // PROBES)]:
            points = _inner_points(face, min(9, 4 * PROBES // len(stay)) if few else 1)
            if few and points and _is_flat(face):       # no moved face at all: FreeCAD filled what is left of a pocket
                n = _normal(face, points[0]) * side
                at = points[0] + n * t
                if not any(abs(m.dot(n)) > 1 - 1e-9 and abs((at - c).dot(n)) < 1e-4 for c, m in flat):
                    points += _net(face, 12)
            for p in points:
                n = _normal(face, p) * side             # (a wall over a boss lower than t can end at half its thickness)
                spots.append((face, p, n, [p + n * (deep * t) for deep in (0.5, 0.97)] if few else [], p + n * (1.02 * t + 1e-3)))
        shell, whole = manyinside.Many(out, 0.007 * t), manyinside.Many(solid, 0.007 * t)
        shell.look([q for spot in spots for q in spot[3]] + [spot[4] for spot in spots])
        last = None
        for face, p, n, walls, q in spots:
            if face is not last:
                _tick()
                last = face
            for w in walls:
                if not shell.isInside(w, 1e-7, True) and whole.isInside(w, 1e-7, True) != bool(outward) \
                        and not (outward and any(_opens(r, face, w, t) for r in removed)):
                    return True
            if on_new_face(p + n * t):
                continue                            # the wall ends here, as it should
            if few and not shell.isInside(q, 1e-7, False):
                continue
            room = App.Vector(1, 1, 1) * ((4.0 if few else 1.75) * t)
            near = ((low <= tuple(q + room)) & (high >= tuple(q - room))).all(axis=1).nonzero()[0]
            spot = Part.Vertex(q)
            if _in_a_wall(q, spot, [stay[i] for i in near], face, t, side):
                continue
            if shell.isInside(q, 1e-7, False) and whole.isInside(q, 1e-7, True) != bool(outward):
                return True
            slow += 1
            if slow >= SLOW_PROBES and not few:
                return False
    except Exception as _fw_err:
        _fw_log("multishell.py:still_solid", _fw_err)
    return False


def lost_wall(out, solid, removed):
    """Is a wall of the finished shell missing? With the bottom of a plate and one wall of its pocket open,
    FreeCAD's makeThickness lets the inside run straight through the pocket, and calls the solid valid
    (18,432 mm3; SOLIDWORKS makes 24,576). On a right shell, inward or outward, no new face crosses a face
    that stays: they are the thickness apart. New faces that cross each other are wrong as well: two walls so
    close that they become one, and the solid runs into itself there. Switch ShellWallsChecked."""
    if not walls_checked():
        return False
    try:
        gone, stay, kept = {}, [], {}
        for r in removed:
            gone.setdefault(r.hashCode(), []).append(r)
        for f in solid.Faces:
            if not any(f.isSame(r) for r in gone.get(f.hashCode(), ())):
                stay.append(f)
                kept.setdefault(f.hashCode(), []).append(f)
        low, high = _boxes(stay) if stay else (None, None)
        holds = [_holder(f) for f in stay]
        new = []
        for f in out.Faces:
            _tick()
            if not stay or any(f.isSame(k) for k in kept.get(f.hashCode(), ())):
                continue
            points = _inner_points(f, 1)        # not the rims (outward they lie outside the open face, on its
            if not points or any(_level(r, points[0]) for r in removed):        # surface), nor a staying face made anew
                continue
            if not any(holds[i](points[0]) for i in
                       ((low <= tuple(points[0])) & (high >= tuple(points[0]))).all(axis=1).nonzero()[0]):
                new.append(f)
        return _crosses(stay, new, removed) or _crosses(new, stay, removed) or _crosses(new, new, removed, own=True)
    except Exception as _fw_err:
        _fw_log("multishell.py:lost_wall", _fw_err)
        return False


def _boxes(shapes):
    """The corners of the shapes' boxes: two arrays, a row for each shape."""
    import numpy
    rows = []
    for shape in shapes:
        box = shape.BoundBox
        slack = 1e-2 + 1e-3 * box.DiagonalLength        # a meshed face's box can be a little short
        rows.append((box.XMin - slack, box.YMin - slack, box.ZMin - slack,
                     box.XMax + slack, box.YMax + slack, box.ZMax + slack))
    rows = numpy.array(rows)
    return rows[:, :3], rows[:, 3:]


def _level(face, point):
    """The point lies on the face's surface, also outside the face itself."""
    try:
        return abs(_height(face.Surface, point)) < 1e-4
    except Exception:
        return False


def _height(surface, point):
    """How far the point is above (+) or below (-) the face's surface."""
    if type(surface).__name__ == "Plane":
        return (point - surface.Position).dot(surface.Axis)
    u, v = surface.parameter(point)
    return (point - surface.value(u, v)).dot(surface.normal(u, v))


def _heights(face, rows):
    """How far the points (a row for each edge) are outside (+) or inside (-) a flat, round or conical face's surface,
    all at once; in a cone not square to it: the sign is what counts. None for other surfaces."""
    import math
    import numpy
    surface = face.Surface
    kind = type(surface).__name__
    if kind not in ("Plane", "Cylinder", "Cone"):
        return None
    axis = numpy.array(tuple(surface.Axis))
    if kind == "Plane":
        return (numpy.array(rows) - tuple(surface.Position)) @ axis
    slope = math.tan(surface.SemiAngle) if kind == "Cone" else 0.0
    if slope and any(surface.Radius + (v.Point - surface.Center).dot(surface.Axis) * slope < -1e-6
                     for v in face.Vertexes):
        return None                     # a face past the tip, on the other half of the cone
    rows = numpy.array(rows) - tuple(surface.Center)
    up = rows @ axis
    return numpy.sqrt(((rows - up[..., None] * axis) ** 2).sum(axis=-1)) - (surface.Radius + up * slope)


def _loose_edges_on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellLooseEdges", True)


def _balls(face):
    """A ball round each triangle of a free-form face, as (centres, radii): asking its surface for one point's height takes
    3 ms, and most edges are nowhere near it. None where it has no mesh."""
    import numpy
    try:
        corners, triangles = face.copy().tessellate(0.1)
        at = numpy.array([tuple(c) for c in corners])[numpy.array(triangles)]
        middle = at.mean(axis=1)
        return middle, numpy.linalg.norm(at - middle[:, None], axis=2).max(axis=1)
    except Exception:
        return None


def _crosses(ones, others, removed, own=False):
    """An edge of one of ones goes through a face of others (not in the plane of an open face: there walls may meet).
    own: ones and others are the same faces of one shell. They meet at their edges, so only an edge that goes on
    behind the face counts."""
    if not ones or not others:
        return False
    import numpy
    edges, seen = [], {}
    for face in ones:
        for edge in face.Edges:
            same = seen.setdefault(edge.hashCode(), [])
            if not any(edge.isSame(e) for e in same):
                same.append(edge)
                edges.append(edge)
    if not edges:               # a whole ball has none
        return False
    low_e, high_e = _boxes(edges)
    low_f, high_f = _boxes(others)
    points = {}

    def along(i):
        if i not in points:
            a, b = edges[i].ParameterRange
            points[i] = [(a + k * (b - a) / 8.0, edges[i].valueAt(a + k * (b - a) / 8.0)) for k in range(9)]
        return points[i]

    plain, shared = {}, {}
    # an edge that is a wall's thickness loose is no small gap: FreeCAD covers up a broken shell with it
    lenient = own and _loose_edges_on() and max(edge.Tolerance for edge in edges) < 0.05

    def rows_of(i):
        if i not in plain:
            plain[i] = [tuple(p) for _at, p in along(i)]
        return plain[i]

    fine = {}

    def far(i, balls):
        """The edge stays clear of the face's mesh, so it can't go through it."""
        if balls is None:
            return False
        if i not in fine:
            a, b = edges[i].ParameterRange
            run = numpy.array([tuple(edges[i].valueAt(a + k * (b - a) / 32.0)) for k in range(33)])
            fine[i] = run, numpy.linalg.norm(run[1:] - run[:-1], axis=1).max()
        run, step = fine[i]
        middle, size = balls
        return (numpy.linalg.norm(run[:, None] - middle, axis=2) - size).min() > step + 0.2 + 2 * edges[i].Tolerance

    for j, face in enumerate(others):
        _tick()
        surface, holds = face.Surface, _holder(face)
        free = type(surface).__name__ not in ("Plane", "Cylinder", "Cone", "Sphere", "Toroid")
        near = ((low_e <= high_f[j]) & (high_e >= low_f[j])).all(axis=1).nonzero()[0]
        if len(near) > 2:           # leaves out all edges that stay on one side, at once
            rows = _heights(face, [rows_of(i) for i in near])
            if rows is not None:
                near = near[(rows.min(axis=1) < 1e-6) & (rows.max(axis=1) > -1e-6)]
        balls = _balls(face) if free and len(near) > 12 else None
        for i in near:
            _tick()
            try:
                if far(i, balls):
                    continue
                heights = [(at, _height(surface, p)) for at, p in along(i)]
                loose = 2 * edges[i].Tolerance if lenient else 0.0
                if loose > 1e-5:        # an edge kept with a gap goes to and fro through the faces it only touches
                    rim = shared.get(j)
                    if rim is None:
                        rim = shared[j] = face.Edges
                    if any(edges[i].isSame(e) for e in rim):
                        continue
                    heights = [(at, h) for at, h in heights if abs(h) > loose]
                if not heights:
                    continue
                if not own and any(abs(h) < 1e-7 and holds(p) and not any(_level(r, p) for r in removed)
                       for (_at, h), (_a, p) in zip(heights, points[i])):
                    return True
                if own and max(abs(h) for _at, h in heights) < 1e-6:
                    continue                            # it lies in the face's plane
                for (a, ha), (b, hb) in zip(heights, heights[1:]):
                    if ha * hb >= 0:
                        continue
                    side = 0
                    for _step in range(60):             # where the edge goes through the surface (regula falsi)
                        mid = (a * hb - b * ha) / (hb - ha)
                        through = edges[i].valueAt(mid)
                        h = _height(surface, through)
                        if abs(h) < (1e-6 if free else 1e-9):      # holds() asks for 1e-4
                            break
                        if ha * h > 0:
                            a, ha, hb = mid, h, (0.5 * hb if side == 1 else hb)
                            side = 1
                        else:
                            b, hb, ha = mid, h, (0.5 * ha if side == -1 else ha)
                            side = -1
                    if own and min((through - points[i][k][1]).Length for k in (0, -1)) < max(1e-4, loose):
                        continue                        # it only ends on the face
                    if holds(through) and not any(_level(r, through) for r in removed):
                        return True
            except Exception:
                continue            # no height there (the tip of a cone)
    return False


def _valid(shape):
    """shape.isValid(), kept for the page, which asks about the same result again (1 s on the 806-face plate)."""
    try:
        from . import multiradius
        if any(v.isPartner(shape) for v in multiradius._VALID):
            return True
        if not all(shell.isValid() for shell in shape.copy(True, False).Shells) or not multiradius.known_valid(shape):
            return False                        # the shells first: see soundshape.whole
        multiradius._checked_valid(shape)
        return True
    except Exception as _fw_err:
        _fw_log("multishell.py:valid", _fw_err)
        return soundshape.whole(shape)


def drop_crash_pair(feature):
    """A Shell of FreeWorks that was saved with sharp corners and Intersection on, which can crash OpenCascade when it
    is rebuilt: Intersection off. FreeCAD's own ones stay as they are."""
    if "SharpCorners" in feature.PropertiesList and feature.Join == "Intersection" and feature.Intersection:
        feature.Intersection = False


def keep_as_saved(feature, done):
    """The import of a SOLIDWORKS file makes this Thickness and compares it with the solid in the file, so mend leaves it
    alone: while it is tried (done False), and then for as long as it is built from the same solid with the same wall."""
    if "FwShellAsSaved" not in feature.PropertiesList:
        feature.addProperty("App::PropertyFloatList", "FwShellAsSaved", "SWStyle", "", 4)
    feature.FwShellAsSaved = [feature.Value.Value, feature.Base[0].Shape.Volume, feature.Shape.Volume] if done else []


def _as_saved(feature):
    if "FwShellAsSaved" not in feature.PropertiesList:
        return False
    now = [feature.Value.Value, feature.Base[0].Shape.Volume, feature.Shape.Volume]
    return all(abs(a - b) <= 1e-6 * max(1.0, abs(a)) for a, b in zip(feature.FwShellAsSaved, now))


def left_wrong(feature):
    """Why FreeCAD's own Thickness was left wrong at its last rebuild, or "": the tree and What's Wrong show it as failed."""
    return str(getattr(feature, "FwShellWrong", "")) if feature.TypeId == "PartDesign::Thickness" and not feature.Suppressed else ""


def _leave_wrong(feature, why):
    if "FwShellWrong" not in feature.PropertiesList:
        if not why:
            return
        feature.addProperty("App::PropertyString", "FwShellWrong", "SWStyle", "", 12)      # hidden, and no reason to rebuild
    if feature.FwShellWrong != why:
        feature.FwShellWrong = why


_OWN_PLACE = {}         # (document, feature ID) -> True: this Thickness has no Placement, though the feature it is made from has one


def note_place(doc):
    """Before a rebuild, which gives every Thickness the Placement of the feature it is made from."""
    for obj in doc.findObjects("PartDesign::Thickness"):
        try:
            if obj.Shape.isNull():
                _OWN_PLACE.pop((doc.Name, obj.ID), None)
            if obj.Suppressed or "Invalid" in obj.State or not obj.Base or obj.Shape.isNull():
                continue                # as it was before
            _OWN_PLACE[doc.Name, obj.ID] = obj.Placement.isIdentity() and not obj.Base[0].Placement.isIdentity()
        except Exception as _fw_err:
            _fw_log("multishell.py:place", _fw_err)


def _brought_to(shape, place):
    """The same shape at the same spot, with this Placement."""
    if shape.Placement.isSame(place, 1e-12):
        return shape
    out = shape.copy()
    if not out.Placement.isIdentity():
        turn = out.Placement.toMatrix()
        out.Placement = App.Placement()
        out.transformShape(turn, True)
    if not place.isIdentity():
        out.transformShape(place.inverse().toMatrix(), True)
        out.Placement = place
    return out


def mend(feature):
    """FreeCAD's own Thickness after a rebuild: a wrong one gets the right shell (_mended). True when it did.

    It keeps the Placement that FreeCAD gave it, and one that had none (from an earlier version) goes on without: FreeCAD
    turns a sketch or plane on a face by the Placement of the feature the face is on. With a mended shell at one size and
    FreeCAD's own at the next, everything on the faces after it turned round by itself."""
    try:
        if feature.TypeId != "PartDesign::Thickness":
            return False
        _leave_wrong(feature, "")
        if feature.Suppressed or not feature.Base:
            return False
        right = _mended(feature)
        place = App.Placement() if _OWN_PLACE.get((feature.Document.Name, feature.ID)) else feature.Placement
        if right is not None:
            feature.Shape = _brought_to(right, place)
            return True
        if not feature.Shape.isNull() and not feature.Placement.isSame(place, 1e-12):
            from . import seamturn
            seamturn._put(feature, _brought_to(feature.Shape, place))
    except Exception as _fw_err:
        _fw_log("multishell.py:mend", _fw_err)
    return False


def _mended(feature):
    """The right shell for FreeCAD's own Thickness when that left out a wall, made a broken solid or handed the part
    back unhollowed (a pocket that now runs out through the side does both), and still calls the feature done, else None."""
    try:
        if feature.TypeId != "PartDesign::Thickness" or not walls_checked() or not feature.Base \
                or feature.Suppressed:      # then the part unhollowed is right
            return None
        source, subs = feature.Base
        out, solid = feature.Shape, source.Shape
        if out.isNull() or solid.isNull() or not subs or any(not n or "?" in n for n in subs) or _as_saved(feature):
            return None
        removed = [solid.getElement(n) for n in subs]
        same = abs(out.Volume - solid.Volume) <= 1e-7 * max(1.0, solid.Volume)
        t, outward, answer, right = feature.Value.Value, not feature.Reversed, None, None
        if not same and _valid(out) and not wrong_shell(out, solid, removed, t, outward):
            return None
        began, (key, vain, seconds) = time.monotonic(), _mend_time(solid, t) if OPENING[0] else (None, None, 0)
        if key and seconds < 1:
            return None
        try:
            with _InRebuild(feature, solid):
                answer = _asked_apart(solid, removed, t, outward, is_sharp(feature), seconds)
                if answer is not None and "error" in answer:
                    if OPENING[0]:
                        return None
                    raise RuntimeError(answer["error"])
                if OPENING[0]:
                    QUICK[0] = True
                    start(seconds, answer and answer["steps"])
                elif answer is not None:
                    start(told=answer["steps"])
                right = hollow(solid, removed, t, outward, is_sharp(feature))
        except _Stop:           # only while a file is opened: the import measures this shell against the solid in the file
            return None
        except Exception as err:
            App.Console.PrintError("%s: FreeCAD made this shell wrong, and FreeWorks could not make it "
                                   "either (%s) Edit it and change the thickness or the faces.\n" % (feature.Label, err))
            if not OPENING[0]:      # there the import compares it with the solid in the file
                _leave_wrong(feature, str(err))
            return None
        finally:
            if key and right is None:
                ended = time.monotonic()
                _GAVE_UP[key] = vain[0] + ended - began, vain[1] + 1, ended
            if QUICK[0] or answer is not None:
                QUICK[0] = False
                start()
        return right
    except Exception as _fw_err:
        _fw_log("multishell.py:mend", _fw_err)
        return None


def other_way(feature):
    """FreeCAD's own Thickness failed: the join and Intersection that do make this shell, set on the feature.
    True when they differ from what failed (the caller rebuilds it)."""
    try:
        if feature.TypeId != "PartDesign::Thickness" or not walls_checked() or not feature.Base:
            return False
        source, subs = feature.Base
        solid = source.Shape
        if solid.isNull() or not subs or any(not n or "?" in n for n in subs) or big(solid):
            return False
        given = solid, [solid.getElement(n) for n in subs], feature.Value.Value, not feature.Reversed, is_sharp(feature)
        with _InRebuild(feature, solid):
            answer = _asked_apart(*given)
            way = native_way(*given) if answer is None else answer.get("native")
        if way is None:
            return False
        join, inter = "Intersection" if way[0] == SHARP else "Arc", bool(way[1])
        if (feature.Join, bool(feature.Intersection)) == (join, inter):
            return False
        if join == "Arc" and feature.Join != "Arc":
            mark_sharp(feature, True)       # an edit still knows how the corners were asked for
        feature.Join, feature.Intersection = join, inter
        return True
    except Exception as _fw_err:
        _fw_log("multishell.py:other_way", _fw_err)
        return False


def _offset_solid(piece, by, sharp=False):
    """The solid with every face moved out by `by` (minus: in), its corners sharp or round."""
    import Part
    if sharp and by < 0 and not _has_room(piece, [], -by):      # nothing is left inside: OpenCascade can crash on it
        raise RuntimeError(FAILED)
    from . import offsetjoin
    try:
        how = by, TOL, False, False, 0, SHARP if sharp else ARC, False
        if isinstance(_TOLD[0], list):      # the other process has made this shell: it comes back
            out = piece.makeOffsetShape(*how)
        else:
            out = offsetjoin.tried(piece, *how, least=HERE if _TOLD[0] == ASK else None)
    except offsetjoin.Endless:
        if _TOLD[0] == ASK:
            raise _Stop() from None         # on the page: the whole shell in the other process, with Cancel
        raise RuntimeError(FAILED) from None
    except Exception:
        raise RuntimeError(FAILED)      # "Null shape": nothing is left
    from . import safesolid
    return out if out.Solids else safesolid.solid(Part.Shell(out.Faces))


def _offset_hollow(solid, removed, t, inside_of=None, sharp=False, strict=False, last=False):
    """Inward shell another way: the solid less its inside (the solid offset inward by t), opened
    through each removed flat face. inside_of: the shape whose inward offset is the inside (features-481:
    the solid with its thin outside rounds taken off, see _sharp_hollow). strict: not with an inside that runs into
    itself, which can still end in a solid FreeCAD calls valid. last: no other way comes after this one."""
    _tick()
    inner = _offset_solid((inside_of or solid).Solids[0], -t, sharp)
    if strict and not soundshape.whole(inner):
        raise RuntimeError(FAILED)
    SMOOTH[0] = False
    try:
        return _opened(solid, removed, t, inner, BY_FACE[0])
    except RuntimeError:
        if BY_FACE[0] or not SMOOTH[0] or not last:
            raise
    return _opened(solid, removed, t, inner, True)


SMOOTH = [False]        # _grown met a round that runs smoothly into the open face


def _opened(solid, removed, t, inner, straight):
    """The solid less its inside, which is carried on through the open faces. straight: past a round that runs smoothly into an
    open face it goes straight up from the edge. A Shell from an older file keeps the shape it has without that, if it has one."""
    tools = [inner]
    for rf in removed:
        _tick()
        if rf.Surface.TypeId != "Part::GeomPlane":
            raise RuntimeError("The shell could not be made: try a smaller thickness.")
        n = rf.normalAt(*rf.Surface.parameter(rf.CenterOfMass))
        lids = [f for f in tools[0].Faces if f.Surface.TypeId == "Part::GeomPlane" and f.normalAt(0, 0).dot(n) > 1 - 1e-6
                and abs((rf.CenterOfMass - f.CenterOfMass).dot(n) - t) < 1e-4 * max(1.0, t)]
        if not lids:
            raise RuntimeError("The shell could not be made: try a smaller thickness.")
        # the walls beside the opening carry on to it, also where they are not square to it
        _tick()
        more = tools[0].fuse(_grown(tools[0], max(lids, key=lambda f: f.Area), t, solid, straight))
        try:
            more = more.removeSplitter()
        except Exception as _fw_err:
            _fw_log("multishell.py:open", _fw_err)
        tools[0] = more.Solids[0] if len(more.Solids) == 1 else more
    _tick()
    out = solid.cut(tools[0])
    try:
        out = tidy(out)
    except Exception as _fw_err:
        _fw_log("multishell.py:89", _fw_err)
    if len(out.Solids) > 1:                     # a crumb between two openings belongs to no wall
        kept = [f for f in solid.Faces if not any(_same(f, r) for r in removed)]
        walls = [s for s in out.Solids if any(s.common(f).Area > 1e-6 * f.Area for f in kept)]
        out = walls[0] if len(walls) == 1 else out
    if len(out.Solids) != 1 or not soundshape.whole(out) or out.Volume > solid.Volume * (1 - 1e-9) \
            or wrong_shell(out, solid, removed, t):
        raise RuntimeError("The shell could not be made: try a smaller thickness.")
    return out.Solids[0]


def _kinks(surface, face):
    """(u values, v values) inside the face where its BSpline surface is only C0 (a knot as often as
    the degree). Some fillet faces FreeCAD builds are like that though they look smooth, and nothing
    can be offset across such a line."""
    if surface.TypeId != "Part::GeomBSplineSurface":
        return [], []
    u0, u1, v0, v1 = face.ParameterRange
    out = []
    for knots, mults, degree, low, high in ((surface.getUKnots(), surface.getUMultiplicities(), surface.UDegree, u0, u1),
                                            (surface.getVKnots(), surface.getVMultiplicities(), surface.VDegree, v0, v1)):
        eps = 1e-9 * max(1.0, abs(high - low))
        out.append([k for k, m in zip(knots[1:-1], mults[1:-1]) if m >= degree and low + eps < k < high - eps])
    return out[0], out[1]


def _smooth_pieces(face):
    """face as it is, or, when its surface is only C0 along some lines, one face per smooth part of
    the surface, so that each can be offset. Only for a face that is its whole surface patch (fillet
    faces are): the parts are then the patch's own rectangles."""
    surface = face.Surface
    try:
        us, vs = _kinks(surface, face)
    except Exception:
        return [face]
    if not us and not vs:
        return [face]
    u0, u1, v0, v1 = face.ParameterRange
    b = surface.bounds()
    span = max(abs(u1 - u0), abs(v1 - v0), 1.0)
    if max(abs(u0 - b[0]), abs(u1 - b[1]), abs(v0 - b[2]), abs(v1 - b[3])) > 1e-6 * span or len(face.Wires) != 1:
        return [face]
    out = []
    ucuts, vcuts = [u0] + list(us) + [u1], [v0] + list(vs) + [v1]
    for a in range(len(ucuts) - 1):
        for c in range(len(vcuts) - 1):
            part = surface.copy()
            part.segment(ucuts[a], ucuts[a + 1], vcuts[c], vcuts[c + 1])
            piece = part.toShape()
            if face.Orientation == "Reversed":
                piece.reverse()
            out.append(piece)
    if abs(sum(p.Area for p in out) - face.Area) > 2e-3 * max(1.0, face.Area) or not all(p.isValid() for p in out):
        return [face]
    return out


def _built_slab(face, t):
    """_slab's solid built by hand, for a face FreeCAD does not offset: the face, the same face on its
    surface moved t inward, and a ruled wall between each edge and its moved twin."""
    import Part
    sign = 1.0 if face.Orientation == "Reversed" else -1.0      # inward is against the face's normal
    moved = Part.OffsetSurface(face.Surface, t * sign)
    walls, wires = [], []
    for wire in face.Wires:
        edges = []
        for edge in wire.OrderedEdges:
            curve, first, last = face.curveOnSurface(edge)[:3]
            twin = curve.toShape(moved, first, last)
            edges.append(twin)
            if edge.Length > 1e-7 and twin.Length > 1e-7:
                walls.append(Part.makeRuledSurface(edge, twin))
        wires.append(Part.Wire(Part.sortEdges(edges)[0]))
    outer = max(wires, key=lambda w: w.BoundBox.DiagonalLength)
    inner_face = Part.Face(moved, [outer] + [w for w in wires if w is not outer])
    from . import sewtol
    shell = sewtol.sewn([face.copy(), inner_face] + walls, 1e-4)
    shell = shell if shell.ShapeType == "Shell" else shell.Shells[0]
    solid = Part.Solid(shell)
    if solid.Volume < 0:
        solid.reverse()
    if not solid.isValid() or solid.Volume <= 0:
        raise RuntimeError("no slab")
    return solid


def _walls(face, t):
    """The stuff within t behind a face (not yet kept inside the solid), as one or more solids."""
    out = []
    for piece in _smooth_pieces(face):
        _tick()
        try:
            slab = piece.makeOffsetShape(-t, 1e-6, fill=True)
            if slab.Solids and slab.Volume > 0 and slab.isValid():
                out.append(slab)
                continue
        except Exception:
            pass
        out.append(_long("slab", lambda: _built_slab(piece, t)))
    return out


def _corner_balls(ends, t):
    """At a corner where edges with such fills meet, the stuff within t of the corner itself: without it the wall has a notch there
    that goes down to the corner. ends: (corner, direction of the edge there)."""
    import Part
    corners = []
    for point, way in ends:
        for at, ways in corners:
            if at.distanceToPoint(point) < 1e-6:
                ways.append(way)
                break
        else:
            corners.append((point, [way]))
    return [Part.makeSphere(t, at) for at, ways in corners if any(a.cross(b).Length > 1e-3 for a in ways for b in ways)]


def _inside_corners(solid, kept, t, sharp=False, ends=None):
    """Fills for the inside corners between kept faces: there the two walls leave a gap that the
    stuff within t of the edge closes (the arc join of FreeCAD's own shell). sharp: the two walls
    carry on until they meet. ends: gets the ends of these edges, see _corner_balls."""
    import Part
    out, seen = [], []
    for i, face in enumerate(kept):
        for edge in face.Edges:
            if any(edge.isSame(e) for e in seen):
                continue
            _tick()
            other = next((g for g in kept[i + 1:] if any(edge.isSame(x) for x in g.Edges)), None)
            if other is None:
                continue
            seen.append(edge)
            try:
                a, b = edge.ParameterRange
                mid = edge.valueAt(0.5 * (a + b))
                n1 = face.normalAt(*face.Surface.parameter(mid))
                n2 = other.normalAt(*other.Surface.parameter(mid))
                if n1.dot(n2) > 0.9999:
                    continue                        # tangent: the walls meet
                step = (n1 - n2) * min(1e-3, t * 0.05)
                if not (solid.isInside(mid + step, 1e-7, False) and solid.isInside(mid - step, 1e-7, False)):
                    continue                        # an outside corner: the walls overlap there
                start = edge.valueAt(a)
                if sharp:
                    m1, m2 = _normal(face, start), _normal(other, start)
                    meet = start - (m1 + m2) * (t / (1.0 + m1.dot(m2)))
                    ring = Part.makePolygon([start, start - m1 * t, meet, start - m2 * t, start])
                else:
                    ring = Part.Wire(Part.Circle(start, edge.tangentAt(a), t).toShape())
                pipe = None
                if sharp and _corner_blocks_on() and type(edge.Curve).__name__ == "Line" and _is_flat(face) and _is_flat(other):
                    pipe = _straight_fill(solid, edge, m1, m2, t)
                pipe = pipe or Part.Wire([edge]).makePipeShell([ring], True, True)
                if pipe.Volume < 0 and not _loose():
                    pipe.reverse()                  # along an arc it can come inside out, and then fuse leaves it out
                if pipe.Solids and pipe.isValid():
                    out.append(pipe)
                    if ends is not None and not edge.isClosed():
                        ends += [(edge.valueAt(at), edge.tangentAt(at)) for at in (a, b)]
            except Exception:
                continue
    return out


def _corner_blocks_on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellCornerBlocks", True)


def _flat_corner(solid, vertex):
    """[(face, the way out of it)] and [(edge, how it turns)] of a corner of the solid where three flat faces meet,
    None for any other corner."""
    import Part
    faces = solid.ancestorsOfType(vertex, Part.Face)
    edges = solid.ancestorsOfType(vertex, Part.Edge)
    if len(faces) != 3 or len(edges) != 3 or not all(_is_flat(f) for f in faces):
        return None
    turns = []
    for e in edges:
        pair = [f for f in faces if any(e.isSame(x) for x in f.Edges)]
        if len(pair) != 2:
            return None
        turns.append((e, _corner(e, *pair)))
    return [(f, _normal(f, vertex.Point)) for f in faces], turns


def _straight_fill(solid, edge, m1, m2, t):
    """The fill along a straight inside corner between two flat faces (m1, m2: the ways out of them), its ends cut where
    the third face at that end asks for it. None: square ends are right."""
    import Part
    ends = [edge.valueAt(k) for k in edge.ParameterRange]
    way = (ends[1] - ends[0]).normalize()
    ring = [App.Vector(), m1 * -t, (m1 + m2) * (-t / (1.0 + m1.dot(m2))), m2 * -t]
    size = (ends[1] - ends[0]).Length + sum(p.Length for p in ring)
    more, cuts = [0.0, 0.0], []
    for i, out in enumerate((way * -1, way)):
        vertex = min(edge.Vertexes, key=lambda v: (v.Point - ends[i]).Length)
        found = _flat_corner(solid, vertex)
        if found is None:
            continue
        third = [n for f, n in found[0] if not any(edge.isSame(x) for x in f.Edges)]
        others = [turn for e, turn in found[1] if not e.isSame(edge)]
        if len(third) != 1:
            continue
        n = third[0]
        if others == [-1, -1]:              # the bottom corner of a pocket: not past the third moved wall
            if min(p.dot(n) for p in ring) < -t - 1e-9:
                cuts.append((ends[i] - n * t, n * -1))
        elif others == [1, 1] and out.dot(n) > 0.1 and max(abs(p.dot(n)) for p in ring) > 1e-9:
            more[i] = max(0.0, max(-p.dot(n) for p in ring) / out.dot(n)) + 0.1 * t
            cuts.append((ends[i], n))       # it comes out through the third face: as far as that, and no farther
    if not cuts:
        return None
    start = ends[0] - way * more[0]
    size = 2.0 * (size + sum(more))
    piece = Part.Face(Part.makePolygon([start + p for p in ring + ring[:1]])).extrude(
        way * ((ends[1] - ends[0]).Length + sum(more)))
    for point, n in cuts:                   # what lies behind the plane, seen against n, stays
        block = Part.makeBox(2 * size, 2 * size, size, App.Vector(-size, -size, -size))
        block.Placement = App.Placement(point, App.Rotation(App.Vector(0, 0, 1), n))
        piece = piece.common(block)
    return piece


def _corner_blocks(solid, kept, t):
    """The last piece of a sharp inside corner: where three flat walls meet in one point and all turn away from each
    other (the bottom corner of a pocket), the walls and the fills along the edges leave the part whose nearest point of
    the solid's surface is that corner. Switch ShellCornerBlocks."""
    import numpy
    import Part
    out = []
    for vertex in solid.Vertexes:
        try:
            found = _flat_corner(solid, vertex)
            if found is None or [turn for _e, turn in found[1]] != [-1, -1, -1] \
                    or not all(any(f.isSame(k) for k in kept) for f, _n in found[0]):
                continue
            ways = numpy.array([tuple(n) for _f, n in found[0]])
            # a point is the corner less y times the three ways out: y not below 0, and not past a moved wall
            planes = [(row, t) for row in ways @ ways.T] + [(-row, 0.0) for row in numpy.eye(3)]
            corners = []                    # [(y, the planes it lies on)]
            for i, j, k in ((i, j, k) for i in range(6) for j in range(i) for k in range(j)):
                rows = numpy.array([planes[q][0] for q in (i, j, k)])
                if abs(numpy.linalg.det(rows)) < 1e-9:
                    continue
                y = numpy.linalg.solve(rows, [planes[q][1] for q in (i, j, k)])
                if all(row @ y <= b + 1e-9 for row, b in planes) and not any(abs(y - o).max() < 1e-7 for o in corners):
                    corners.append(y)
            points = [vertex.Point - App.Vector(*(y @ ways)) for y in corners]
            sides = []
            for row, b in planes:
                on = [p for p, y in zip(points, corners) if abs(row @ y - b) < 1e-7]
                if len(on) < 3:
                    continue
                middle = sum(on, App.Vector()) * (1.0 / len(on))
                x = (on[0] - middle).normalize()
                n = max(((p - middle).cross(x) for p in on), key=lambda v: v.Length).normalize()
                on.sort(key=lambda p: math.atan2((p - middle).dot(n.cross(x)), (p - middle).dot(x)))
                sides.append(Part.Face(Part.makePolygon(on + on[:1])))
            block = Part.makeSolid(Part.makeShell(sides))
            if block.Volume < 0:
                block.reverse()
            if block.isValid():
                out.append(block)
            else:
                _fw_log("multishell.py:corner_blocks", "a block could not be made")
        except Exception as _fw_err:
            _fw_log("multishell.py:corner_blocks", _fw_err)
    return out


def _carried_past(solid, removed, kept, t):
    """(the solid made longer at its open faces, its faces that stay there): behind a flat wall that leans outwards the
    stuff within t ends below the open face, so the wall has to go on past it first. None where no wall leans that way,
    beside a round wall, or where walls run into each other on the way."""
    body, longer = solid, False
    for rf in removed:
        if not _is_flat(rf):
            return None
        n = _normal(rf, rf.CenterOfMass)
        beside = [(f, _normal(f, e.valueAt(0.5 * sum(e.ParameterRange))).dot(n))
                  for e in rf.Edges for f in kept if any(e.isSame(x) for x in f.Edges)]
        lean = max([k for _f, k in beside] + [0.0])
        if lean < 1e-6:
            continue
        if lean > 0.999 or any(k > 1e-6 and not _is_flat(f) for f, k in beside):
            return None
        lid = next((f for f in body.Faces if _same(f, rf)), None)
        if lid is None:                     # another open face beside it has gone on past it
            return None
        far, longer = 1.05 * t * lean, True         # the moved side of the wall is as much lower at the edge
        body = tidy(body.fuse(_grown(body, lid, far)))
        if len(body.Solids) != 1 or not body.isValid():
            return None
        body = body.Solids[0]
    if not longer:
        return None
    gone = [(rf, _normal(rf, rf.CenterOfMass)) for rf in removed]
    faces = [f for f in body.Faces if not any(_same(f, rf) for rf in removed)
             and not (_is_flat(f) and any(_normal(f, f.CenterOfMass).dot(n) > 1 - 1e-9
                                          and 1e-6 < (f.CenterOfMass - rf.CenterOfMass).dot(n) <= 1.05 * t
                                          and f.common(rf.translated(n * (f.CenterOfMass - rf.CenterOfMass).dot(n))).Area > 1e-6
                                          for rf, n in gone))]
    return (body, faces) if len(faces) == len(kept) else None


def _wall_hollow(solid, removed, t, sharp=False, looked_at=True):
    """Inward shell a third way, for bodies neither of FreeCAD's offsets can do (drafted walls with
    fillets, the everyday plastic part): the wall is built face by face. Every kept face gives the
    stuff within t behind it; together, kept inside the solid, they are the shell. Open faces give
    nothing, so they are open. looked_at=False: the caller looks for places that stayed solid (still_solid)."""
    import Part
    solid = solid.Solids[0]
    kept = [f for f in solid.Faces if not any(_same(f, r) for r in removed)]
    if not kept:
        raise RuntimeError("The shell could not be made: try a smaller thickness.")
    body, faces = solid, kept
    if _corner_blocks_on():
        try:
            body, faces = _carried_past(solid, removed, kept, t) or (solid, kept)
        except Exception as _fw_err:
            _fw_log("multishell.py:carried past", _fw_err)
    ends = []
    walls = [w for f in faces for w in _walls(f, t)] + _inside_corners(body, faces, t, sharp, ends)
    walls += _corner_blocks(body, faces, t) if sharp and _corner_blocks_on() else []
    if not sharp and not _loose():
        walls += _corner_balls(ends, t)
    _tick()

    def at_once():
        if len(walls) > MANY_WALLS:
            return _long("fuse", lambda: walls[0].fuse(walls[1:]))
        return walls[0].fuse(walls[1:]) if len(walls) > 1 else walls[0]
    one_by_one = not _loose() and 1 < len(walls) <= ONE_BY_ONE
    try:
        # a corner of FreeCAD's chamfer that is off by 0.1 mm: all at once comes to nothing there, after 10 to 30 seconds
        if not (one_by_one and solid.getTolerance(1) > 0.01):
            return _within(solid, at_once(), removed, t, looked_at)
    except _Stop:
        raise
    except Exception:
        if not one_by_one:
            raise
    # walls that touch each other in many places: OpenCascade leaves some out, or all, when it gets them at once
    walls.sort(key=lambda wall: -wall.Volume)
    try:
        return _within(solid, solid.cut(_room(solid, walls, Part.makeCompound(kept), t)), removed, t, looked_at)
    except _Stop:
        raise
    except Exception:
        return _within(solid, _joined(walls), removed, t, looked_at)


def _joined(walls):
    stuff = walls[0]
    for wall in walls[1:]:
        _tick()
        stuff = stuff.fuse(wall)
    return stuff


def _room(solid, walls, kept, t):
    """What is left of the solid when one wall after the other is taken away: the room in the shell. Crumbs between walls that
    don't quite meet (a corner chamfer of FreeCAD's is 0.1 mm off) belong to the walls."""
    import Part
    room = solid
    for wall in walls:
        _tick()
        room = room.cut(wall)
    return Part.makeCompound([r for r in room.Solids
                              if kept.distToShape(Part.Vertex(r.CenterOfMass))[0] > t or r.Volume > t ** 3])


def _within(solid, stuff, removed, t, looked_at):
    """The shell: the part of the walls that is inside the solid."""
    _tick()
    out = solid.common(stuff)
    _tick()
    try:
        out = tidy(out)
    except Exception:
        pass
    if len(out.Solids) != 1 or not soundshape.whole(out) or not (0 < out.Volume < solid.Volume * (1 - 1e-9)) \
            or looked_at and still_solid(out, solid, removed, t):
        raise RuntimeError("The shell could not be made: try a smaller thickness.")
    return out.Solids[0]


_HOMES = []     # how the solid now being hollowed was moved to lie where its own sketch lies


def _in_own_place(way, solid, removed, *rest):
    """way(solid, removed, ...) made where the solid's own sketch lies, and put back. OpenCascade's offsets fail on some
    rounded parts only because the shape carries a place (a block on the Front plane, its edges rounded in one go)."""
    home = solid.copy()
    home.Placement = App.Placement()
    faces = home.Faces
    gone = [faces[i] for i, f in enumerate(solid.Faces) if any(_same(f, r) for r in removed)]
    if len(gone) != len(removed):
        raise RuntimeError(FAILED)
    _HOMES.append(solid.Placement.inverse())
    try:
        out = way(home, gone, *rest)
    finally:
        _HOMES.pop()
    out.Placement = solid.Placement.multiply(out.Placement)
    return out


def closed_hollow(solid, t, outward=False, sharp=False):
    """SolidWorks' Shell with no faces to remove: a closed hollow part, walls t thick (outward: the
    walls grow outside the part, its own shape becomes the hollow)."""
    piece = solid.Solids[0] if solid.Solids else solid
    if sharp and not outward and not _has_room(piece, [], t):
        raise RuntimeError(FAILED)
    try:
        out = _closed_once(piece, t, outward, sharp)
    except Exception:
        out = None
    if out is None and not piece.Placement.isIdentity():
        return _in_own_place(lambda home, _none: closed_hollow(home, t, outward, sharp), piece, [])
    if out is None and not outward and not big(piece):
        try:
            out = _wall_hollow(piece, [], t, sharp)     # face by face, where the part cannot be moved as a whole
        except Exception as _fw_err:
            _fw_log("multishell.py:closed", _fw_err)
    if out is None and outward and _outward_walls_on() and piece.countElement("Face") <= SHARP_ALWAYS:
        try:
            out = _wall_outer(piece, [], t, sharp)
        except Exception as _fw_err:
            _fw_log("multishell.py:closed outward", _fw_err)
    if out is None:
        raise RuntimeError(FAILED)
    return out


def _closed_once(piece, t, outward, sharp):
    if outward:
        out = _offset_solid(piece, t, sharp).cut(piece)
    else:
        inner = _offset_solid(piece, -t, sharp)
        if inner.isNull() or inner.Volume <= 0 or inner.Volume >= piece.Volume:
            return None
        out = piece.cut(inner)
    if len(out.Solids) != 1 or not soundshape.whole(out) or abs(out.Volume - piece.Volume) < 1e-9 \
            or wrong_shell(out, piece, [], t, outward):
        return None
    return out.Solids[0]


def _round_radius(face):
    """The radius of a round face that bulges out of the solid (an outside fillet, a boss's side), or None: an
    inward wall at least that thick folds the face's offset onto itself."""
    surface = face.Surface
    kind = surface.TypeId
    if kind not in ("Part::GeomCylinder", "Part::GeomSphere", "Part::GeomToroid"):
        return None
    u0, u1, v0, v1 = face.ParameterRange
    u, v = 0.5 * (u0 + u1), 0.5 * (v0 + v1)
    p = face.valueAt(u, v)
    n = face.normalAt(u, v)                 # out of the solid
    if kind == "Part::GeomCylinder":
        axis = surface.Axis
        c = surface.Center + axis * (p - surface.Center).dot(axis)
        r = surface.Radius
    elif kind == "Part::GeomSphere":
        c, r = surface.Center, surface.Radius
    else:
        axis = surface.Axis
        rel = p - surface.Center
        flat = rel - axis * rel.dot(axis)
        if flat.Length < 1e-12:
            return None
        c = surface.Center + flat.normalize() * surface.MajorRadius
        r = surface.MinorRadius
    out = p - c
    return r if out.Length > 1e-12 and out.dot(n) > 0 else None


def _sharp_hollow(solid, removed, t, sharp=False):
    """features-481: SolidWorks shells a part whose wall is as thick as an outside round, or thicker (SW read
    040b: a 10 mm Shell after a 10 mm fillet). Inside such a round the wall's inner side has a sharp corner:
    the inside is the inward offset of the part with those rounds taken off (OCC defeaturing extends the
    faces next to them). The outside keeps its rounds. None when that cannot be made."""
    rounds = []
    for f in solid.Solids[0].Faces:
        if any(_same(f, r) for r in removed):
            continue
        r = _round_radius(f)
        if r is not None and t >= r - 1e-9:
            rounds.append(f)
    if not rounds:
        return None
    _tick()

    def plain():
        bare = solid.Solids[0].defeaturing(rounds)
        return None if bare.isNull() or not bare.isValid() else bare
    try:
        bare = _long("rounds", plain) if len(rounds) > MANY_ROUNDS else plain()
        if bare is None:
            # one round at a time: a round that cannot come off (a boss's whole side) is left, and refused below
            bare = solid.Solids[0]
            for f in rounds:
                _tick()
                g = next((g for g in bare.Faces if _same(g, f)), None)
                if g is None:
                    continue
                try:
                    trial = bare.defeaturing([g])
                    if not trial.isNull() and trial.Solids and trial.isValid():
                        bare = trial
                except Exception:
                    continue
        if bare.isNull() or not bare.Solids or not bare.isValid() or any(_round_radius(f) is not None and t >= _round_radius(f) - 1e-9
                                                                            for f in bare.Faces):
            return None
        return _offset_hollow(solid, removed, t, inside_of=bare, sharp=sharp)
    except Exception as _fw_err:
        _fw_log("multishell.py:sharp_hollow", _fw_err)
        return None


_BELOW = []     # the feature the Shell now being made stands on
BARE = [None]   # in a trial: the solid from below its Fillets, see shellrounds.without


def _brought(shape, place):
    """shape moved by place, without a placement of its own (see _in_own_place)."""
    out = shape.copy()
    place = place.multiply(out.Placement)
    out.Placement = App.Placement()
    return out if place.isIdentity() else out.transformed(place.Matrix, True)


def _tree_hollow(solid, removed, t, sharp=False):
    """The same as _sharp_hollow with the solid from below the Fillets in the tree, see shellrounds. None without one."""
    if not _BELOW and BARE[0] is None:
        return None
    from . import shellrounds
    _tick()
    try:
        bare = BARE[0] if BARE[0] is not None else shellrounds.without(_BELOW[-1], t)
        if bare is None:
            return None
        if _HOMES:                  # it comes as it lies in the body
            bare = _brought(bare, _HOMES[-1])
        opened = shellrounds.same_faces(bare, removed)
        if sharp and gap_corners(bare, opened, first=True):         # plain_shell would round them
            return _offset_hollow(solid, removed, t, inside_of=bare, sharp=True)
        if bare.countElement("Face") > MANY_FACES:
            shell = _long("bare", lambda: shellrounds.plain_shell(bare, opened, t))
        else:
            shell = shellrounds.plain_shell(bare, opened, t)        # the check comes below, once
        if shell is None:
            return _offset_hollow(solid, removed, t, inside_of=bare, sharp=sharp)
        out = tidy(solid.cut(bare.cut(shell)))
        if len(out.Solids) != 1 or not soundshape.whole(out) or out.Volume > solid.Volume * (1 - 1e-9) \
                or wrong_shell(out, solid, removed, t):
            return None
        return out.Solids[0]
    except Exception as _fw_err:
        _fw_log("multishell.py:tree_hollow", _fw_err)
        return None


def _offset_outer(solid, removed, t, sharp=False):
    """Outward shell another way: the solid moved out by t all round, less the solid itself, with each open flat
    face back where it was, the walls beside it carrying on. FreeCAD's makeThickness refuses many parts with an
    open side that is not square to its neighbours, or that lies in a pocket."""
    import Part
    room = solid.BoundBox
    room.enlarge(10.0 * t + room.DiagonalLength)
    block = Part.makeBox(room.XLength, room.YLength, room.ZLength, App.Vector(room.XMin, room.YMin, room.ZMin))
    _tick()
    outer = _offset_solid(solid.Solids[0], t, sharp)
    _tick()
    if QUICK[0] and not outer.isValid():       # each cut below takes a minute with such a one, and comes to nothing
        raise RuntimeError(FAILED)
    around = block.cut(outer)               # what lies round the shell grows in at the openings
    for rf in removed:
        _tick()
        if not _is_flat(rf):
            raise RuntimeError(FAILED)
        n = _normal(rf, rf.CenterOfMass)
        lids = [f for f in around.Faces if _is_flat(f) and _normal(f, f.CenterOfMass).dot(n) < -1 + 1e-9
                and abs((f.CenterOfMass - rf.CenterOfMass).dot(n) - t) < 1e-6 * max(1.0, t)]
        if not lids:
            raise RuntimeError(FAILED)
        around = around.fuse(_grown(around, min(lids, key=lambda f: f.distToShape(rf)[0]), t, outer)).removeSplitter()
    _tick()
    out = tidy(block.cut(around).cut(solid))
    _tick()
    if len(out.Solids) != 1 or not soundshape.whole(out) or wrong_shell(out, solid, removed, t, True):
        raise RuntimeError(FAILED)
    return out.Solids[0]


def _past_opening(solid, removed, kept, t):
    """A wall of a face that does not meet an open one goes past its plane right beside it (a boss close to an open side,
    its wall thicker than what lies between): where the shell ends there is anybody's guess."""
    import Part
    room = solid.BoundBox
    size = 4 * (room.DiagonalLength + t)
    for rf in removed:
        n, c = _normal(rf, rf.CenterOfMass), rf.CenterOfMass
        front = Part.makeBox(size, size, size, App.Vector(-size / 2, -size / 2, 0))
        front.Placement = App.Placement(c, App.Rotation(App.Vector(0, 0, 1), n))
        for f in kept:
            _tick()
            if any(e.isSame(x) for e in f.Edges for x in rf.Edges) or f.distToShape(rf)[0] > 2.5 * t:
                continue
            for wall in _walls(f, -t):
                past = wall.common(front)
                if past.Volume > 1e-6 * t ** 3 and past.distToShape(rf)[0] < 1.01 * t:
                    return True
    return False


def _wall_outer(solid, removed, t, sharp=False):
    """Outward shell a third way: what lies round the solid gets an inward shell face by face, open to all other sides.
    FreeCAD's makeThickness and offsets refuse two parts out of five that have a pocket or a boss. Switch
    ShellOutwardWalls."""
    import Part
    solid = solid.Solids[0]
    if any(not _is_flat(r) for r in removed):
        raise RuntimeError(FAILED)
    kept = [f for f in solid.Faces if not any(_same(f, r) for r in removed)]
    room = solid.BoundBox
    room.enlarge(10.0 * t)
    block = Part.makeBox(room.XLength, room.YLength, room.ZLength, App.Vector(room.XMin, room.YMin, room.ZMin))
    _tick()
    around = block.cut(solid)
    _tick()
    if len(around.Solids) != 1 or _past_opening(solid, removed, kept, t):
        raise RuntimeError(FAILED)          # a closed hole inside, which no wall can reach, or see _past_opening
    around = around.Solids[0]
    ends = [f for f in around.Faces if any(_same(f, e) for e in block.Faces) or any(_same(f, r) for r in removed)]
    out = _wall_hollow(around, ends, t, sharp, looked_at=False)
    if wrong_shell(out, solid, removed, t, True):
        raise RuntimeError(FAILED)
    return out


def _outward_walls_on():
    return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks").GetBool("ShellOutwardWalls", True)


def too_thick(solid, removed, t):
    """features-479: SolidWorks refuses a Shell whose walls are at least as thick as the radius of a round face
    that stays (Shell1: the thickness is more than the face's radius of curvature). FreeCAD's offsets fail there
    and the face-by-face way below then works for minutes with FreeCAD frozen: refuse at once instead."""
    try:
        for f in solid.Faces:
            if any(_same(f, r) for r in removed):
                continue
            r = _round_radius(f)
            if r is not None and t >= r - 1e-9:
                return r
    except Exception as _fw_err:
        _fw_log("multishell.py:too_thick", _fw_err)
    return None


def _has_room(solid, removed, t, most=600):
    """Whether anything is left inside walls of thickness t: some point of the solid lies more than t from every face
    that stays. Where nothing is, OpenCascade's offsets take minutes, hand the part back as it was, or crash FreeCAD (a
    ring thinner than the walls, with notches). Looks t deep under a few points of each face, then around the best of
    them. most: after so many looks it counts as room (a part of many faces). For sharp corners only: a Shell with round
    ones, from an older file, can keep a thin tunnel under an inside corner, where no face looks at it."""
    import Part
    try:
        faces = sorted(solid.Faces, key=lambda f: -f.Area)
        stay = [not any(_same(f, r) for r in removed) for f in faces]
        if not any(stay):
            return True
        walls, slack = Part.makeCompound([f for f, stays in zip(faces, stay) if stays]), 1e-4 * t

        def room(i, u, v):
            """How much more than t the point under this one has around it (-t: none there)."""
            _tick()
            face, (u0, u1, v0, v1) = faces[i], ranges[i]
            u, v = u0 + u * (u1 - u0), v0 + v * (v1 - v0)
            if not face.isPartOfDomain(u, v):
                return -t
            q = face.valueAt(u, v) - face.normalAt(u, v) * (2 * slack + (t if stay[i] else 0))
            return walls.distToShape(Part.Vertex(q))[0] - t if solid.isInside(q, 1e-7, False) else -t

        ranges, tried = [f.ParameterRange for f in faces], []
        for i in range(len(faces)):
            for u, v in _LOOKS:
                tried.append((room(i, u, v), i, u, v))
                if tried[-1][0] > slack or len(tried) > most:
                    return True
        for best, i, u, v in sorted(tried, reverse=True)[:6]:
            step = 0.2
            while step > 0.004:
                near = max((room(i, a, b), a, b) for a, b in ((u - step, v), (u + step, v), (u, v - step), (u, v + step))
                           if 0 <= a <= 1 and 0 <= b <= 1)
                if near[0] > slack:
                    return True
                if near[0] > best:
                    best, u, v = near
                else:
                    step /= 2
        return False
    except Exception as _fw_err:
        _fw_log("multishell.py:room", _fw_err)
        return True


_LOOKS = ((0.5, 0.5), (0.3, 0.3), (0.7, 0.7), (0.3, 0.7), (0.7, 0.3), (0.5, 0.1), (0.5, 0.9), (0.1, 0.5), (0.9, 0.5))
FAILED = "The shell could not be made: try a smaller thickness."


def hollow(solid, removed, t, outward=False, sharp=False):
    if not removed:
        return closed_hollow(solid, t, outward, sharp)
    if sharp and not outward and not _has_room(solid, removed, t):
        raise RuntimeError(FAILED)
    for join in joins(solid, removed, outward, sharp):
        out = native_ok(solid, removed, t, outward, join=join)
        if out is not None:
            return out
    if not solid.Placement.isIdentity():
        return _in_own_place(hollow, solid, removed, t, outward, sharp)
    if outward:
        if big(solid) or not walls_checked():
            raise RuntimeError(FAILED)
        try:
            return _offset_outer(solid, removed, t, sharp)
        except Exception as _fw_err:
            _fw_log("multishell.py:outward", _fw_err)
        if not _outward_walls_on() or solid.countElement("Face") > SHARP_ALWAYS:
            raise RuntimeError(FAILED)
        try:
            return _wall_outer(solid, removed, t, sharp)
        except Exception as _fw_err:
            _fw_log("multishell.py:outward walls", _fw_err)
            raise RuntimeError(FAILED)
    radius = too_thick(solid, removed, t)
    if radius is not None:
        out = _sharp_hollow(solid, removed, t, sharp) or _tree_hollow(solid, removed, t, sharp)
        if out is not None:
            return out
        raise RuntimeError("The shell could not be made: the thickness is more than the %.2fmm radius of a round "
                           "face. Try a smaller thickness." % radius)
    out = _tree_hollow(solid, removed, t, sharp)
    if out is not None:
        return out
    slow = big(solid) or sharp and solid.countElement("Face") > SHARP_ALWAYS       # face by face takes minutes there
    try:
        return _offset_hollow(solid, removed, t, sharp=sharp, strict=not slow and walls_checked(), last=big(solid))
    except Exception:
        if big(solid):
            raise RuntimeError("The shell could not be made at this thickness: try a smaller thickness, "
                               "or other faces to remove.")
        if slow:
            raise RuntimeError(FAILED)          # the round join first
    try:
        return _wall_hollow(solid, removed, t, sharp)
    except Exception:
        return _offset_hollow(solid, removed, t, sharp=sharp, last=True)


def _inner_points(face, most=9):
    """A few points well inside the face."""
    u0, u1, v0, v1 = face.ParameterRange
    out = []
    for fu, fv in ((0.5, 0.5), (0.3, 0.3), (0.7, 0.7), (0.3, 0.7), (0.7, 0.3), (0.5, 0.15), (0.5, 0.85), (0.15, 0.5),
                   (0.85, 0.5), (0.1, 0.1), (0.9, 0.9), (0.1, 0.9), (0.9, 0.1)):
        u, v = u0 + fu * (u1 - u0), v0 + fv * (v1 - v0)
        if face.isPartOfDomain(u, v):
            out.append(face.valueAt(u, v))
            if len(out) >= most:
                break
    return out


def _net(face, n):
    """Points all over the face, n ways across and n along."""
    u0, u1, v0, v1 = face.ParameterRange
    spots = [(u0 + (i + 0.5) * (u1 - u0) / n, v0 + (j + 0.5) * (v1 - v0) / n) for i in range(n) for j in range(n)]
    return [face.valueAt(u, v) for u, v in spots if face.isPartOfDomain(u, v)]


def _holds(face, point, tol=1e-4):
    surface = face.Surface
    u, v = surface.parameter(point)
    return (surface.value(u, v) - point).Length < tol and face.isPartOfDomain(u, v)


def _holder(face):
    """_holds for many points on one face. OpenCascade goes through all edges of the face again for every point (3 ms
    on a plate with 400 holes): on a flat face with many holes, a point clear of the edges is looked up in their outline."""
    if type(face.Surface).__name__ != "Plane" or len(face.Wires) < 20:
        return lambda point: _holds(face, point)
    outline = []

    def holds(point):
        import numpy
        if not outline:
            surface = face.Surface
            zero = surface.value(0, 0)
            axes = numpy.array([tuple(surface.value(1, 0) - zero), tuple(surface.value(0, 1) - zero)])
            ends = []
            for edge in face.Edges:
                corners = [v.Point for v in edge.Vertexes]
                if type(edge.Curve).__name__ in ("Line", "LineSegment"):
                    run = corners
                else:
                    run = edge.discretize(Deflection=0.05)
                    for end in (0, -1):         # exactly on the corner: a gap of 1e-15 gives a wrong count below
                        run[end] = min(corners, key=lambda c: (c - run[end]).Length)
                ends += [tuple(a) + tuple(b) for a, b in zip(run, run[1:])]
            ends = numpy.array(ends)
            a, b = (ends[:, :3] - tuple(zero)) @ axes.T, (ends[:, 3:] - tuple(zero)) @ axes.T
            outline.extend((zero, axes, a, b, numpy.minimum(a, b) - 0.1, numpy.maximum(a, b) + 0.1))
        zero, axes, a, b, low, high = outline
        if abs((point - zero).dot(face.Surface.Axis)) >= 1e-4:
            return False
        q = axes @ numpy.array(tuple(point - zero))
        close = ((low <= q) & (high >= q)).all(axis=1)
        way, to = (b - a)[close], q - a[close]
        along = numpy.clip((to * way).sum(axis=1) / numpy.maximum((way * way).sum(axis=1), 1e-30), 0.0, 1.0)
        if (((to - way * along[:, None]) ** 2).sum(axis=1) < 0.01).any():      # within 0.1 mm of an edge
            return _holds(face, point)
        sides = []
        for x, y in ((0, 1), (1, 0)):           # how many edges a line from the point to one side goes through
            over = (a[:, y] > q[y]) != (b[:, y] > q[y])
            at = a[over, x] + (q[y] - a[over, y]) * (b[over, x] - a[over, x]) / (b[over, y] - a[over, y])
            sides.append(bool((at > q[x]).sum() % 2))
        return sides[0] if sides[0] == sides[1] else _holds(face, point)

    return holds


def _moved_faces(shell, face, t, outward):
    """The faces of the finished thin shell that are face moved t inward (outward: outward)."""
    by = t if outward else -t
    points = [p + _normal(face, p) * by for p in _inner_points(face)]
    plain = ("Plane", "Cylinder", "Cone", "Sphere", "Toroid")      # a spline's offset can be of another kind
    kind, out = type(face.Surface).__name__, []
    for f in shell.Faces:
        if type(f.Surface).__name__ != kind and (kind in plain or type(f.Surface).__name__ in plain):
            continue
        hit = any(_holds(f, p) for p in points)
        if not hit:
            for q in _inner_points(f, 3):
                back = q + _normal(f, q) * -t          # the shell's own normal points out of the wall
                if _holds(face, back) and abs(_normal(face, back).dot(_normal(f, q)) - (1 if outward else -1)) < 1e-6:
                    hit = True
                    break
        if hit:
            out.append(f)
    return out


def _is_flat(face):
    """A flat face, also when its surface is written as a spline (a loft's straight side)."""
    if type(face.Surface).__name__ == "Plane":
        return True
    try:
        return (type(face.Surface).__name__ in ("BSplineSurface", "BezierSurface", "OffsetSurface")
                and face.findPlane(1e-5) is not None)
    except Exception:
        return False


def _carried_on(face, edge, n, d):
    """A face to cut with: face carried on past edge, or, for a surface that cannot be, the wall
    straight up from the edge."""
    import Part
    surface, kind = face.Surface, type(face.Surface).__name__
    reach = 4.0 * d + 2.0 * face.BoundBox.DiagonalLength
    if _is_flat(face):
        size = 4.0 * reach
        sheet = Part.makePlane(size, size, App.Vector(-size / 2, -size / 2, 0))
        sheet.Placement = App.Placement(edge.CenterOfMass, App.Rotation(App.Vector(0, 0, 1), _normal(face, edge.CenterOfMass)))
        return sheet
    if kind == "Cylinder":
        u0, u1, v0, v1 = face.ParameterRange
        return surface.toShape(u0, u1, v0 - 4.0 * d, v1 + 4.0 * d)
    return edge.extrude(n * d)


def _grown(shell, face, d, inside=None, opening=False):
    """What a flat face of the shell adds when it moves d out of the wall, the faces round it
    carrying on or cut short, as SolidWorks moves a wall. inside: kept inside this solid. opening: the face is the hollow
    behind an open face and moves out through it: a round that runs smoothly into it stays a wall, up to its edge."""
    import Part
    _tick()
    n = _normal(face, face.CenterOfMass)
    straight, tools = True, []
    for edge in face.Edges:
        other = next((g for g in shell.ancestorsOfType(edge, Part.Face) if not g.isSame(face)), None)
        if other is None:
            continue
        try:
            turn = _corner(edge, face, other)
            a, b = edge.ParameterRange
            lean = max((n.dot(_normal(other, edge.valueAt(a + k * (b - a)))) for k in (0.25, 0.5, 0.75)), key=abs)
        except Exception:
            continue
        smooth = lean > 1 - 1e-6
        SMOOTH[0] = SMOOTH[0] or smooth
        if opening and smooth:
            tools.append((None, edge))
        elif turn > 0:
            tools.append((other, edge))
            if abs(lean) > 1e-6:
                straight = False
        elif lean > 1e-6 and inside is not None:
            straight = False                    # the wall beside it leans away: the slab reaches out to it
    if straight:
        return face.extrude(n * d)
    size = face.BoundBox.DiagonalLength + 8.0 * d
    layer = Part.makeBox(2 * size, 2 * size, d, App.Vector(-size, -size, 0))
    layer.Placement = App.Placement(face.CenterOfMass, App.Rotation(App.Vector(0, 0, 1), n)).multiply(layer.Placement)
    frame = layer.Placement.inverse()
    layer = layer.common(inside) if inside is not None else layer
    layer = layer.cut(shell)
    if tools:
        pieces, _map = layer.generalFuse([e.extrude(n * d) if g is None else _carried_on(g, e, n, d) for g, e in tools])
        cells = pieces.Solids
    else:
        cells = layer.Solids
    spots = [p + n * (0.02 * d) for p in _inner_points(face)]
    touch = [c for c in cells if any(c.isInside(p, 1e-7, False) for p in spots)]
    if len(touch) < len(cells):                 # a cell no sample point lies in: by the area it shares
        touch += [c for c in cells if not any(c.isSame(x) for x in touch) and c.BoundBox.intersect(face.BoundBox)
                  and c.common(face).Area > 1e-4 * face.Area]
    if not touch or any(max(abs(q.x), abs(q.y)) > size * (1 - 1e-6)
                        for c in touch for q in (frame.multVec(v.Point) for v in c.Vertexes)):
        return face.extrude(n * d)              # a face beside it could not be carried on: straight out
    return touch[0].fuse(touch[1:]) if len(touch) > 1 else touch[0]


def _one_solid(shape):
    try:
        shape = tidy(shape)
    except Exception as _fw_err:
        _fw_log("multishell.py:one solid", _fw_err)
    return shape.Solids[0] if len(shape.Solids) == 1 else shape


def _thick_walls(solid, out, removed, tmin, d1, multi, outward):
    """The thin shell with each thicker wall's moved face grown to its own thickness."""
    walls = []
    for f in solid.Faces:
        if any(_same(f, r) for r in removed):
            continue
        t = next((t for g, t in multi if _same(g, f)), d1)
        if t > tmin + 1e-9:
            walls.append((t, f))
    for t, f in sorted(walls, key=lambda w: -w[0]):
        _tick()
        adds = []
        for g in _moved_faces(out, f, tmin, outward):
            if _is_flat(g):
                adds.append(_grown(out, g, t - tmin, None if outward else solid))
            else:
                adds.append(g.makeOffsetShape(t - tmin, 1e-6, fill=True))
        if not adds:                            # the thin wall's face is gone (a small face): the wall by itself
            adds = [_slab(f, t, solid, outward)]
        grown = out.fuse(adds)
        if not outward:
            grown = grown.common(solid)
        out = _one_solid(grown)
    return out


ROUNDED = [False]       # the last multi_shell was asked for sharp corners and could only round some


def _with_bare(job):
    """The other process doesn't know the part: it gets the solid from below its Fillets along."""
    if _BELOW and not job["outward"]:
        from . import shellrounds
        try:
            job["bare"] = shellrounds.without(_BELOW[-1], min([job["d1"]] + [t for f, t in job["multi"]]))
        except Exception as _fw_err:
            _fw_log("multishell.py:bare", _fw_err)
    return job


def _tried_first(job):
    """Tells the Shell page to have it tried in the other process."""
    ASKED[0] = _with_bare(job)
    raise RuntimeError(WORKING) from None


def multi_shell(solid, removed, d1, multi, outward=False, sharp=False):
    """solid hollowed with removed faces open, walls d1 thick, (face, t) walls t thick
    (outward: the walls grow outside the solid, which stays hollow inside, as SolidWorks' Shell outward).
    sharp: the walls meet in sharp corners; where OpenCascade cannot make those the shell comes with
    rounded corners rather than not at all, and ROUNDED says so."""
    if WATCH[0] is not None and WATCH[0].looking:
        raise RuntimeError(WORKING)             # a timer rebuilds something while that window stands: one Shell at a time
    ROUNDED[0] = False
    if min([d1] + [t for f, t in multi]) <= 0:
        raise RuntimeError("Thicknesses must be more than zero.")
    from . import shelltrial
    page, ON_PAGE[0] = ON_PAGE[0], None
    most = shelltrial.limit()
    job = shelltrial.job(solid, removed, d1, multi, outward, sharp)
    job["hand"] = BY_FACE[0]
    ready, READY[0] = READY[0], None
    if ready is not None and shelltrial.same(ready[0], job):
        if isinstance(ready[1], Exception):
            raise ready[1]
        ROUNDED[0] = ready[2]
        return ready[1]
    answer = shelltrial.known(job) if most else None
    if answer is None and _apart(solid):
        if page:
            _tried_first(job)
        if shelltrial.running(job):
            raise RuntimeError(WORKING)
        answer = shelltrial.now(_with_bare(job))
    if answer is None or "cannot" in answer:
        if page and answer is None and most:
            start(HERE, ASK)
        elif most and shelltrial.running(job):
            raise RuntimeError(WORKING)         # something else rebuilds the part while the page waits for it
        else:
            start(most if page else ANYWHERE if most else 0)
    elif "error" in answer:
        raise RuntimeError(answer["error"])
    elif BY_FACE[0] and answer.get("shape") is not None:
        ROUNDED[0] = answer["rounded"]
        return answer["shape"]
    elif page == "preview" and answer["again"] > PREVIEW:
        ASKED[0] = TAKES % round(answer["again"])
        raise RuntimeError(ASKED[0])
    else:
        if WATCH[0] is not None:
            WATCH[0].takes = answer["again"]
        start(told=answer["steps"])
    try:
        out = _any_shell(solid, removed, d1, multi, outward, sharp)
    except _Stop:
        if WATCH[0] is not None and WATCH[0].ended:
            raise RuntimeError(shelltrial.STOPPED) from None
        if _TOLD[0] != ASK:
            raise RuntimeError("The shell could not be made within %d seconds: try a smaller thickness, or other faces to "
                               "remove." % (most if page else ANYWHERE)) from None
        _tried_first(job)
    except Exception as error:
        if page:
            READY[0] = job, error, False
        raise
    finally:
        start()
    if page:
        READY[0] = job, out, ROUNDED[0]
    return out


def _by_face(obj):
    return bool(getattr(obj, "NamedByFace", False))


def ahead(obj, page):
    """For the Shell page ("preview" or "ok"), before it rebuilds the part: makes the shell of this feature if that is quick, and
    keeps it for the rebuild. Else the job that has to be tried elsewhere first, or why there is no preview. None: go on."""
    ASKED[0], READY[0], ON_PAGE[0] = None, None, page
    BY_FACE[0], LOOSE[0] = _by_face(obj), not _by_face(obj)
    _BELOW.append(obj.BaseFeature)
    try:
        base, removed, multi = _inputs(obj)
        multi_shell(base, removed, obj.Value.Value, multi, outward=not obj.Reversed, sharp=bool(obj.SharpCorners))
    except Exception as _fw_err:
        if ASKED[0] is None and READY[0] is None:
            _fw_log("multishell.py:ahead", _fw_err)     # the rebuild will say so
    finally:
        _BELOW.pop()
        ON_PAGE[0], BY_FACE[0], LOOSE[0] = None, False, False
    return ASKED[0]


def _any_shell(solid, removed, d1, multi, outward, sharp):
    if not sharp:
        return _multi_shell(solid, removed, d1, multi, outward, False)
    try:
        return _multi_shell(solid, removed, d1, multi, outward, True)
    except Exception as error:
        if big(solid):
            raise
        try:
            out = _multi_shell(solid, removed, d1, multi, outward, False)
        except Exception:
            raise error
        ROUNDED[0] = bool(gap_corners(solid, removed, outward, first=True))
        return out


def _multi_shell(solid, removed, d1, multi, outward, sharp):
    tmin = min([d1] + [t for f, t in multi])
    out = hollow(solid, removed, tmin, outward, sharp)
    if sharp:
        out = _thick_walls(solid, out, removed, tmin, d1, multi, outward)
        if out.isNull() or not soundshape.whole(out) or len(out.Solids) != 1:
            raise RuntimeError("The shell could not be made with these thicknesses.")
        return out
    adds = []
    for f in solid.Faces:
        if any(_same(f, r) for r in removed):
            continue
        t = next((t for g, t in multi if _same(g, f)), d1)
        if t > tmin + 1e-9:
            adds.append(_slab(f, t, solid, outward))
    if adds:
        out = out.fuse(adds) if len(adds) > 1 else out.fuse(adds[0])
        try:
            out = tidy(out)
        except Exception as _fw_err:
            _fw_log("multishell.py:127", _fw_err)
        if len(out.Solids) == 1:
            out = out.Solids[0]
    if out.isNull() or not soundshape.whole(out):
        raise RuntimeError("The shell could not be made with these thicknesses.")
    return out


def _follow_names(obj, source):
    """MultiFaces names faces as text: they follow an edit before the shell (elementrefs)."""
    from . import elementrefs

    # Do not rebuild a missing tracked link from its obsolete text index.
    # An explicit repick changes MultiFaces and supersedes the old link.
    active = {source.Name + ":" + n.split(".")[-1] for n in obj.MultiFaces}
    recorded = list(getattr(obj, elementrefs.NAMES, []))
    if active.intersection(recorded):
        links = elementrefs._flat(getattr(obj, elementrefs.LINK, []))
        if len(links) != len(recorded):
            raise RuntimeError("Shell lost a thickness reference. Edit Shell and select its wall again.")
        for text, (parent, name) in zip(recorded, links):
            if text in active and (parent is not source or not name or "?" in name):
                raise RuntimeError("Shell lost a thickness reference. Restore the earlier feature or select its wall again.")

    def apply(moved):
        names = [moved.get((source.Name, n.split(".")[-1]), n) for n in obj.MultiFaces]
        if names != list(obj.MultiFaces):
            obj.MultiFaces = names
    elementrefs.follow(obj, lambda: [(source, n.split(".")[-1]) for n in obj.MultiFaces], apply)


def _inputs(obj):
    """(the solid, its faces to remove, [(face, thickness), ...]) of a Shell."""
    base = obj.BaseFeature.Shape if obj.BaseFeature is not None else None
    if base is None or base.isNull():
        raise RuntimeError("Shell needs a part")
    source = obj.Base[0] if obj.Base else obj.BaseFeature
    subs = list(obj.Base[1]) if obj.Base else []
    shape = source.Shape

    def selected_face(sub):
        # A missing removal face must never turn an open shell into a closed one.
        # FreeCAD retains the old index after "?" and may reuse that index.
        message = "Shell lost a face. Restore the earlier feature or edit Shell and select the face again."
        if not sub or "?" in sub:
            raise RuntimeError(message)
        try:
            face = shape.getElement(sub.split(".")[-1])
        except Exception as exc:
            raise RuntimeError(message) from exc
        if getattr(face, "ShapeType", None) != "Face":
            raise RuntimeError(message)
        matches = [f for f in base.Faces if f.isSame(face)]
        if not matches:
            matches = [f for f in base.Faces if _same(f, face)]
        if len(matches) != 1:
            raise RuntimeError(message)
        return matches[0]

    # A link to the whole feature can be represented by one empty subname.
    removed = [] if subs == [""] else [selected_face(sub) for sub in subs]
    if len(obj.MultiFaces) != len(obj.MultiValues):
        raise RuntimeError("Edit Shell and set a thickness for each selected face.")
    return base, removed, [(selected_face(sub), float(t)) for sub, t in zip(obj.MultiFaces, obj.MultiValues)]


class MultiShellFeature:
    SAVED_UNMADE = True     # saved while its page still worked it out: stays marked for the next rebuild (cleanfiles.restore)

    def __init__(self, obj):
        self.setup(obj)
        obj.SharpCorners = sharp_on()
        from . import shellnames
        if shellnames.on():     # (a Shell from an older file has no such property: its later features hold the names it has)
            obj.addProperty("App::PropertyBool", "NamedByFace", "Shell", "Its faces are named after the part's", 0, False, True)
            obj.NamedByFace = True
        obj.Proxy = self

    def setup(self, obj):
        props = obj.PropertiesList
        if "Base" not in props:
            obj.addProperty("App::PropertyLinkSub", "Base", "Shell", "Faces to Remove")
        if "Value" not in props:
            obj.addProperty("App::PropertyLength", "Value", "Shell", "Wall thickness")
            obj.Value = 1.0
        if "Reversed" not in props:
            # FreeCAD's Thickness: Reversed = the walls go inward (SolidWorks' Shell outward off)
            obj.addProperty("App::PropertyBool", "Reversed", "Shell", "Walls go inward")
            obj.Reversed = True
        if "MultiFaces" not in props:
            obj.addProperty("App::PropertyStringList", "MultiFaces", "Multi-thickness Settings",
                            "Faces with a thickness of their own (faces of Base)")
        if "MultiValues" not in props:
            obj.addProperty("App::PropertyFloatList", "MultiValues", "Multi-thickness Settings",
                            "Their thicknesses, in mm, in the same order")
        if "SharpCorners" not in props:
            # off on a shell saved before there was a choice: it keeps its shape
            obj.addProperty("App::PropertyBool", "SharpCorners", "Shell", SHARP_TIP)

    def execute(self, obj):
        if obj.BaseFeature is not None and not obj.BaseFeature.Shape.isNull():
            _follow_names(obj, obj.Base[0] if obj.Base else obj.BaseFeature)
        base, removed, multi = _inputs(obj)
        _BELOW.append(obj.BaseFeature)
        BY_FACE[0], LOOSE[0] = _by_face(obj), not _by_face(obj)
        try:
            with _InRebuild(obj, base):
                result = multi_shell(base, removed, obj.Value.Value, multi, outward=not obj.Reversed,
                                     sharp=bool(obj.SharpCorners))
        finally:
            _BELOW.pop()
            BY_FACE[0] = LOOSE[0] = False
        self.rounded = ROUNDED[0]
        if _by_face(obj):
            from . import shellnames
            result = shellnames.named(result, base, [
                None if any(_same(f, r) for r in removed) else next((t for g, t in multi if _same(g, f)), obj.Value.Value) for f in base.Faces])
        # After a failed rebuild PartDesign shows the BaseFeature shape. Its
        # placement can survive reopen and translate an already positioned shell.
        # The computed shape is in body coordinates including its own placement.
        if obj.Placement != result.Placement:
            obj.Placement = result.Placement
        obj.Shape = result

    def onDocumentRestored(self, obj):
        self.setup(obj)
        obj.Proxy = self
        try:        # an older file: link the names while they still name the saved part
            _follow_names(obj, obj.Base[0] if obj.Base else obj.BaseFeature)
        except Exception as _fw_err:
            _fw_log("multishell.py:restore", _fw_err)

    def dumps(self):
        return None

    def loads(self, state):
        return None


class MultiShellView:
    def __init__(self, vobj):
        vobj.Proxy = self

    def attach(self, vobj):
        self.Object = vobj.Object

    def getIcon(self):
        try:
            from . import icons
            icon = icons.family(ICON)
            if not icon.isNull():
                return icon
        except Exception as _fw_err:
            _fw_log("multishell.py:211", _fw_err)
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


def new(body, name="Shell"):
    """A multi-thickness shell after the body's tip."""
    label = None
    try:
        from . import naming
        # Shell1, as SolidWorks names it; counted before the object exists (its own FreeCAD
        # label "Shell001" read as Shell1 and made it Shell2)
        label = naming.next_label(body.Document, "Shell")
    except Exception as _fw_err:
        _fw_log("multishell.py:252", _fw_err)
    obj = body.newObject(TYPE, name)
    MultiShellFeature(obj)
    if App.GuiUp:
        MultiShellView(obj.ViewObject)
    if label:
        obj.Label = label
    return obj
