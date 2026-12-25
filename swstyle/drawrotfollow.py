# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: annotations attached to a view turn with it when the view is rotated.

In SolidWorks, Rotate View turns the view and what belongs to it: a note, GTol, datum, surface finish or weld
symbol in the view goes round the view's centre with it, its leader still ends on the same point of the part, and
its text stays level (annotations are read from the bottom of the sheet). Here an attached annotation followed its
view's moves only (drawattach, SWAttachAt): after Rotate View it stayed where it was, its leader pointing where the
edge used to be, and an annotation linked to its model edge (drawedgefollow's SWEdgeLink) no longer found that
edge (the edge now runs another way), so it stopped following model changes as well.

On, each attached annotation keeps the view angle it was placed for (hidden SWAttachRot). On the sheet tick
(drawattach.follow_scale, after drawattach has moved it with its view), when the view's angle changed:
- its place, its leader end and the jogs / place kept in its PM settings go round the view's centre by as much;
- its edge link turns with the view's geometry, so model changes still find the edge;
- its leader is drawn again to the new end, text level: notes (drawannot.redraw_note), datum features (their
  frame and leader style), and surface finish, weld, GTol and datum target symbols through their own PM settings
  (drawsymleader.draw_to). An area hatch turns with the view. Any other kind (revision cloud, block...) moves whole: its
  centre goes round the view, its drawing is not turned (a cloud's outline stays square to the sheet).
Annotations on the sheet, and TechDraw's own dimensions and balloons, are not changed.

Center marks already follow Rotate View (drawrotate's "Rotate center marks with view").

On by default. Switch: Preferences parameter "AnnotationViewRotation" (Mod/FreeWorks/Drawings)
= True, read live (off: nothing is remembered or changed). install() (drawannot calls it when it loads) wraps
drawattach.follow_scale, and drawedgefollow.follow so a turned view's linked annotations are turned before
their edge is looked for again.
"""

import json
import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "AnnotationViewRotation"
ROT = "SWAttachRot"
LINK = "SWEdgeLink"
SETTINGS = "SWPMSettings"
LEADER_KINDS = ("Note", "DatumFeature")
SYMBOL_KINDS = ("SurfaceFinish", "WeldSymbol", "GeometricTolerance", "DatumTarget")

_FW_SEEN = set()


def _fw_log(site, err):
    try:
        if site not in _FW_SEEN:
            _FW_SEEN.add(site)
            App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))
    except Exception:
        return


def enabled():
    try:
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, True)
    except Exception:
        return False


def turn(p, c, deg):
    """Point p (x, y) turned deg (counterclockwise) about c."""
    ca, sa = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    dx, dy = p[0] - c[0], p[1] - c[1]
    return (c[0] + dx * ca - dy * sa, c[1] + dx * sa + dy * ca)


def turn_link(d, deg):
    """An edge link (view geometry, centred on the view) turned with the view's geometry."""
    o = (0.0, 0.0)
    if d.get("kind") == "circle":
        d["c"] = list(turn(d["c"], o, deg))
        d["ang"] = float(d.get("ang", 0.0)) + math.radians(deg)
    elif d.get("kind") == "line":
        d["a"] = list(turn(d["a"], o, deg))
        d["b"] = list(turn(d["b"], o, deg))
    return d


def _angle(view):
    try:
        return float(getattr(view, "Rotation", 0.0) or 0.0)
    except Exception:
        return 0.0


def _tip(o):
    t = getattr(o, "SWTip", None)
    return (t.x, t.y) if t is not None and getattr(t, "z", -1) >= 0 else None


def _redraw(DA, o):
    """o's leader drawn again to its (turned) end. True when it was."""
    kind = getattr(o, "SWAnnotation", "")
    if kind in LEADER_KINDS:
        from . import drawleaderdrag as LD
        return bool(LD.redraw(DA, o)) or kind == "Note"
    if kind in SYMBOL_KINDS:
        from . import drawsymleader as SL
        try:
            t = (json.loads(getattr(o, SETTINGS, "") or "{}")).get("tip")
        except ValueError:
            t = None
        if not t:
            return False
        try:
            return SL.draw_to(DA, o, (float(t[0]), float(t[1])))
        finally:
            SL.done(o)
    return False


def follow_one(DA, o, view):
    """o turned with view when the view's angle changed since o was last fitted. True when it was."""
    from . import drawings as D
    a = _angle(view)
    if ROT not in o.PropertiesList:
        o.addProperty("App::PropertyFloat", ROT, "FreeCAD", "the view angle the annotation was placed for")
        try:
            o.setPropertyStatus(ROT, ["Hidden"])
        except Exception as error:
            _fw_log("drawrotfollow hide", error)
        setattr(o, ROT, a)
        return False
    deg = (a - float(getattr(o, ROT))) % 360.0
    if deg > 180.0:
        deg -= 360.0
    if abs(deg) < 1e-9:
        return False
    c = D.view_position(view)
    kind = getattr(o, "SWAnnotation", "")
    old = (float(o.X), float(o.Y))
    new = turn(old, c, deg)
    o.X, o.Y = new
    if kind == "AreaHatch":
        o.Rotation = float(o.Rotation) + deg          # it lies in the view as the view's lines do
    redraw = kind in LEADER_KINDS or kind in SYMBOL_KINDS
    tip = _tip(o)
    if tip is not None:
        # a leader end on the part goes round with it; a kind drawn whole keeps its leader as it was drawn
        t = turn(tip, c, deg) if redraw else (tip[0] + new[0] - old[0], tip[1] + new[1] - old[1])
        o.SWTip = App.Vector(t[0], t[1], 0)
    raw = getattr(o, SETTINGS, "") or ""
    if raw:
        try:
            data = json.loads(raw)
            mv = (lambda p: list(turn(p, c, deg))) if redraw else \
                (lambda p: [p[0] + new[0] - old[0], p[1] + new[1] - old[1]])
            if data.get("tip"):
                data["tip"] = mv(data["tip"])
            if data.get("at"):
                data["at"] = mv(data["at"])
            data["jogs"] = [mv(j) for j in data.get("jogs") or []]
            setattr(o, SETTINGS, json.dumps(data))
        except Exception as error:
            _fw_log("drawrotfollow settings", error)
    if LINK in o.PropertiesList and getattr(o, LINK, ""):
        try:
            d = json.loads(getattr(o, LINK))
            if d.get("view") == view.Name:
                setattr(o, LINK, json.dumps(turn_link(d, deg)))
        except Exception as error:
            _fw_log("drawrotfollow link", error)
    setattr(o, ROT, a)
    if redraw:
        try:
            _redraw(DA, o)
        except Exception as error:
            _fw_log("drawrotfollow redraw", error)
    return True


class _DetailCircles:
    """A detail circle goes round with its view: TechDraw counts its place as the turned view is shown, so without this the
    circle stayed where it was on the sheet, off the part. In the undo step that turns the view."""

    def __init__(self):
        self.before = {}

    def slotBeforeChangeObject(self, obj, prop):
        if prop == "Rotation" and obj.isDerivedFrom("TechDraw::DrawViewPart"):
            self.before[(obj.Document.Name, obj.Name)] = _angle(obj)

    def slotChangedObject(self, obj, prop):
        if prop != "Rotation":
            return
        before = self.before.pop((obj.Document.Name, obj.Name), None)
        if before is None or obj.Document.Transacting or obj.Document.Restoring or not enabled():
            return
        deg = _angle(obj) - before
        from . import drawdetailcircle
        for d in obj.InList:
            if deg and d.TypeId == "TechDraw::DrawViewDetail" and d.BaseView == obj:
                drawdetailcircle.put(d, *turn(drawdetailcircle.place(d), (0.0, 0.0), deg))


def pending(o):
    """True when o's view was turned since o was last fitted (its edge link still describes the old angle)."""
    try:
        if ROT not in o.PropertiesList:
            return False
        v = o.Document.getObject(getattr(o, "SWAttachedTo", "") or "")
        if v is None:
            return False
        deg = (_angle(v) - float(getattr(o, ROT))) % 360.0
        return 1e-9 < deg < 360.0 - 1e-9
    except Exception:
        return False


def follow_doc(DA, doc):
    out = []
    for o in list(doc.Objects):
        if o.TypeId != "TechDraw::DrawViewSymbol":
            continue
        name = getattr(o, "SWAttachedTo", "") or ""
        if not name or "SWTagAt" in o.PropertiesList:
            continue
        v = doc.getObject(name)
        if v is None or not v.isDerivedFrom("TechDraw::DrawViewPart"):
            continue
        try:
            if follow_one(DA, o, v):
                out.append(o)
        except Exception as error:
            _fw_log("drawrotfollow follow", error)
    return out


def install(DA):
    from . import drawattach as AT
    if getattr(DA, "_fw_rot_follow", False):
        return
    DA._fw_detail_circles = _DetailCircles()
    App.addDocumentObserver(DA._fw_detail_circles)
    from . import drawdetailcircle
    DA._fw_detail_watch = drawdetailcircle.Watch()
    App.addDocumentObserver(DA._fw_detail_watch)
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        if enabled():
            changed = list(changed or []) + follow_doc(DA, doc)
        return changed
    AT.follow_scale = follow_scale
    try:
        from . import drawedgefollow as EF
        efollow0 = EF.follow

        def follow(DA_, s, _efollow0=efollow0):
            if enabled() and pending(s):
                return False             # turned first (the tick), then its edge is looked for again
            return _efollow0(DA_, s)
        EF.follow = follow
    except Exception as error:
        _fw_log("drawrotfollow edge follow", error)
    DA._fw_rot_follow = True
