# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: ordinate sets, angular running dimensions and dimensions stay right after Rotate View or a view
scale change.

In SolidWorks a view's dimensions belong to the view: change its scale and the ordinate lines and angular running
rays still run to their features, their text line still clear of the part; turn it (Rotate View) and they turn
with it, every value the same (a horizontal ordinate set or dimension of a view turned 90 degrees stands
vertical). Here:
- ordinate sets and angular running dimensions are drawn once into a symbol at the view's scale of that moment,
  and drawn again only when a measured vertex moves. A scale change left the drawing at the old scale (lines and
  texts away from the features) and the ordinate text line where it was (inside the bigger view);
- after Rotate View an ordinate set read its vertices again in the turned view and measured them along the old
  sheet direction (a horizontal set of a view turned 90 degrees showed the part's height positions), and an
  angular running dimension took the vertices nearest its old points (other vertices of the turned view, or
  none: drawn on as before, at the old angle);
- TechDraw's horizontal and vertical dimensions measured across and up the sheet after the turn (a 40 mm width
  showed the 20 mm height) and their texts stayed where they were.

On, each set and dimension keeps the view's scale and angle it was drawn for (hidden SWDimFit "scale|angle").
On the sheet tick (drawattach.follow_scale), and before drawdimtools' own follow (refresh_ordinates,
refresh_angular_running) reads the turned view:
- scale changed: an ordinate set's text line goes as far out as the view grew (the line keeps its place relative
  to the part) and the set is drawn again at the new scale; an angular running dimension is drawn again;
- angle changed: an angular running dimension's points turn with the view (any angle: its angles are the same,
  its texts level). An ordinate set turns with the view at any angle: by whole quarter turns natively (a
  horizontal set goes vertical and back, its line to the turned side), by any other angle drawn turned along the
  part (hidden SWOrdinateTurn; its texts aligned with it, as SolidWorks' are in a turned view), its values the
  same. Re-Align Ordinate and Remove From Ordinate work in the turned set's own frame. A horizontal / vertical
  TechDraw dimension stays horizontal / vertical to the view: swapped on a quarter or three quarters turn; at any
  other angle made an aligned Distance from its first point to the point square across from its second along
  the turned direction (a cosmetic point of ours, moved when the model changes; hidden SWDimAxis keeps what it
  was), so its value and line stay those of the view's direction; turned back to a quarter turn it is the
  horizontal / vertical dimension again on its own references. Every dimension's text turns round the view's
  centre with it.

On by default. Switch: Preferences parameter "DimensionViewFollow" (Mod/FreeWorks/Drawings) =
True, read live (off: nothing is remembered or changed). install() (drawannot calls it when it loads) wraps
drawattach.follow_scale; on the first sheet tick it wraps drawdimtools' refresh_ordinates,
refresh_angular_running, redraw_ordinate, ordinate_layout, realign_ordinate and RemoveFromOrdinatePanel's
sheet_click (the last four only act on a set turned by an odd angle, switch on or off).
"""

import json
import math
import re

import FreeCAD as App

from . import cosmeticsafe, symbolbox, userstep

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "DimensionViewFollow"
FIT = "SWDimFit"
TURN = "SWOrdinateTurn"
AXIS = "SWDimAxis"
SWAP = {"DistanceX": "DistanceY", "DistanceY": "DistanceX"}

_FW_SEEN = set()
_SAID = set()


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


def turn(p, deg, c=(0.0, 0.0)):
    ca, sa = math.cos(math.radians(deg)), math.sin(math.radians(deg))
    dx, dy = p[0] - c[0], p[1] - c[1]
    return (c[0] + dx * ca - dy * sa, c[1] + dx * sa + dy * ca)


def quarter(deg):
    """0..3 when deg is a whole number of quarter turns, else None."""
    q = deg / 90.0
    n = int(round(q))
    return n % 4 if abs(q - n) < 1e-6 else None


def _scale(view):
    from . import drawviews as DV
    try:
        return float(DV.view_scale(view) or 1.0)
    except Exception:
        return 1.0


def _angle(view):
    try:
        return float(getattr(view, "Rotation", 0.0) or 0.0)
    except Exception:
        return 0.0


def fit(o):
    """(scale, angle) o was last drawn for, None when never looked at."""
    raw = getattr(o, FIT, "") if FIT in o.PropertiesList else ""
    try:
        k, a = raw.split("|")
        return float(k), float(a)
    except ValueError:
        return None


def set_fit(o, k, a):
    text = "%.9g|%.9g" % (k, a)
    if FIT not in o.PropertiesList:
        o.addProperty("App::PropertyString", FIT, "FreeCAD", "the view scale and angle this was drawn for")
        try:
            o.setPropertyStatus(FIT, ["Hidden"])
        except Exception as error:
            _fw_log("drawdimfollow hide", error)
    if getattr(o, FIT) != text:
        setattr(o, FIT, text)


def _delta(o, view):
    """(old scale, new scale, turn degrees in -180..180) or None (first look: remembered)."""
    k, a = _scale(view), _angle(view)
    f = fit(o)
    if f is None:
        set_fit(o, k, a)
        return None
    deg = (a - f[1]) % 360.0
    if deg > 180.0:
        deg -= 360.0
    return f[0], k, deg


def _say(o, text):
    key = (o.Document.Name, o.Name, text)
    if key not in _SAID:
        _SAID.add(key)
        App.Console.PrintWarning("FreeCAD: %s: %s\n" % (getattr(o, "Label", o.Name), text))


# --------------------------------------------------------------------------- ordinate sets
def frame(s):
    """Degrees the ordinate set is turned on the sheet (counterclockwise) past its sheet-square drawing."""
    try:
        return float(getattr(s, TURN, 0.0) or 0.0) if TURN in s.PropertiesList else 0.0
    except Exception:
        return 0.0


def set_frame(s, t):
    if TURN not in s.PropertiesList:
        s.addProperty("App::PropertyFloat", TURN, "FreeCAD", "degrees the ordinate set is turned with its view")
        try:
            s.setPropertyStatus(TURN, ["Hidden"])
        except Exception as error:
            _fw_log("drawdimfollow turn hide", error)
    if abs(float(getattr(s, TURN) or 0.0) - t) > 1e-9:
        setattr(s, TURN, t)


def _norm(deg):
    deg = deg % 360.0
    return deg - 360.0 if deg > 180.0 else deg


def native_turn(direction, line, deg):
    """(direction, line) of a sheet-square set turned a quarter turn deg (h <-> v, the line to the turned side)."""
    spot = turn((0.0, line) if direction == "h" else (line, 0.0), deg)
    if abs(spot[1]) >= abs(spot[0]):
        return "h", spot[1]
    return "v", spot[0]


def follow_ordinate(DT, s):
    view = s.Document.getObject(getattr(s, "SWOrdinateView", "") or "")
    if view is None:
        return False
    d = _delta(s, view)
    if d is None:
        return False
    k0, k, deg = d
    if abs(k - k0) < 1e-9 and abs(deg) < 1e-9:
        return False
    line = float(s.SWOrdinateLine) * (k / k0 if k0 > 0 else 1.0)
    if abs(deg) > 1e-9:
        pts, refs = DT.ordinate_points(s), DT.ordinate_refs(s)
        new = []
        for p, i in zip(pts, refs):
            g = None
            if i >= 0:
                try:
                    v = view.getVertexByIndex(i).Point
                    g = (v.x, v.y)
                except Exception:
                    g = None
            new.append(g if g is not None else turn(p, deg))
        s.SWOrdinatePoints = DT._pts_text(new)
        t = _norm(frame(s) + deg)
        if quarter(t) is not None:
            # a whole number of quarter turns in all: drawn square to the sheet again (h <-> v)
            s.SWOrdinateDirection, line = native_turn(s.SWOrdinateDirection, line, t)
            t = 0.0
        set_frame(s, t)
    s.SWOrdinateLine = line
    DT.redraw_ordinate(s)
    set_fit(s, k, _angle(view))
    return True


def _with_frame(s, t, fn):
    """fn() with the set's points read in its own (unturned) frame."""
    raw = s.SWOrdinatePoints
    try:
        pts = [tuple(float(c) for c in q.split(",")) for q in (raw or "").split(";") if q]
        s.SWOrdinatePoints = ";".join("%.9g,%.9g" % turn(p, -t) for p in pts)
        return fn()
    finally:
        if s.SWOrdinatePoints != raw:
            s.SWOrdinatePoints = raw


def turned_symbol(symbol, t):
    """An ordinate set's svg (a square about the view centre) turned t degrees counterclockwise on the sheet."""
    m = re.match(r'(<svg [^>]*viewBox=")([-\d.e+]+) ([-\d.e+]+) ([-\d.e+]+) ([-\d.e+]+)("[^>]*>)(.*)</svg>\s*$',
                 symbol or "", re.S)
    if m is None:
        return symbol
    R = math.ceil(abs(float(m.group(2))) * math.sqrt(2.0))      # its corners turned stay inside (whole mm: symbolbox)
    head = re.sub(r'width="[^"]*"', 'width="%gmm"' % (2 * R), m.group(1), count=1)
    head = re.sub(r'height="[^"]*"', 'height="%gmm"' % (2 * R), head, count=1)
    return '%s%g %g %g %g%s<g transform="rotate(%g)">%s</g></svg>' % (head, -R, -R, 2 * R, 2 * R, m.group(6), -t,
                                                                         m.group(7))


def realign_turned(DT, DA, s, t):
    """Re-Align Ordinate on a turned set: the line FROM_MODEL off the part, measured in the set's own frame."""
    view = s.Document.getObject(s.SWOrdinateView)
    if view is None:
        return False
    k = _scale(view)
    ax = 1 if s.SWOrdinateDirection == "h" else 0
    across = [turn((p.x, p.y), -t)[ax] * k for _i, p in DA.vertices(view)]
    if not across:
        return False
    lo, hi = min(across), max(across)
    fm = DT.offsets(s.Document)[0]
    s.SWOrdinateLine = (hi + fm) if float(s.SWOrdinateLine) >= (lo + hi) / 2 else (lo - fm)
    return DT.redraw_ordinate(s)


# --------------------------------------------------------------------------- angular running
def angular_points(s):
    return [tuple(float(v) for v in q.split(",")) for q in s.SWAngularPoints.split(";") if q]


def redraw_angular(DT, DA, s, view, pts):
    prec, arcs, chain = (int(v) for v in s.SWAngularStyle.split(","))
    out, vals, reach = DT._angular_body(view, pts[0], pts[1], pts[2:], prec, bool(arcs), bool(chain))
    body = "".join(out)
    font = DA.doc_font(s.Document)
    if font:
        body = DA.with_font(body, font)
    R = max(5.0, reach + 5.0)
    s.Symbol = symbolbox.square(body, R)
    DT.layer_look(s)
    s.SWAngularValues = vals
    s.SWAngularPoints = ";".join("%.6g,%.6g" % q for q in pts)


def follow_angular(DT, DA, s):
    view = s.Document.getObject(getattr(s, "SWAngularView", "") or "")
    if view is None:
        return False
    d = _delta(s, view)
    if d is None:
        return False
    k0, k, deg = d
    if abs(k - k0) < 1e-9 and abs(deg) < 1e-9:
        return False
    pts = angular_points(s)
    if abs(deg) > 1e-9:
        pts = [turn(p, deg) for p in pts]
    redraw_angular(DT, DA, s, view, pts)
    set_fit(s, k, _angle(view))
    return True


# --------------------------------------------------------------------------- TechDraw dimensions
def _subs(dim):
    return [sub for _v, sub in cosmeticsafe.references(dim)]


def points_of(view, subs):
    """The view geometry points the references name (two vertices, or an edge's ends)."""
    out = []
    for sub in subs:
        try:
            if sub.startswith("Vertex"):
                p = view.getVertexBySelection(sub).Point
                out.append((p.x, p.y))
            elif sub.startswith("Edge"):
                e = view.getEdgeBySelection(sub)
                out += [(v.Point.x, v.Point.y) for v in (e.Vertexes[0], e.Vertexes[-1])]
        except Exception as error:
            _fw_log("drawdimfollow points", error)
    return out[:2] if len(out) >= 2 else None


def axis_data(dim):
    try:
        return json.loads(getattr(dim, AXIS, "") or "{}") if AXIS in dim.PropertiesList else {}
    except ValueError:
        return {}


def set_axis_data(dim, data):
    if AXIS not in dim.PropertiesList:
        dim.addProperty("App::PropertyString", AXIS, "FreeCAD", "the horizontal / vertical dimension it was")
        try:
            dim.setPropertyStatus(AXIS, ["Hidden"])
        except Exception as error:
            _fw_log("drawdimfollow axis hide", error)
    text = json.dumps(data) if data else ""
    if getattr(dim, AXIS) != text:
        setattr(dim, AXIS, text)


def _spot(view, sub):
    try:
        p = view.getVertexBySelection(sub).Point
        return p.x, p.y
    except Exception as error:
        _fw_log("drawdimfollow spot", error)
        return None


def _drop_cv(DT, view, data):
    """Our point off the view; the view's cosmetic points after it move up a number, so data's own references get the
    names their points have then."""
    tag = data.pop("cv", "")
    data.pop("at", None)
    if not tag:
        return
    spots = [_spot(view, sub) if sub.startswith("Vertex") else None for sub in data["refs"]]
    try:
        cosmeticsafe.drop_vertices(view, tag)
    except Exception as error:
        _fw_log("drawdimfollow cv drop", error)
        return
    data["refs"] = [_vertex_named(DT, view, p) or sub if p else sub for sub, p in zip(data["refs"], spots)]


def _carried(view, dim, tag, c):
    """Our point tag is moved to c, and dim measures to it there. (Taken away and made anew, the points of other dimensions after
    it would have other numbers.) False when the view has no such point."""
    own = next((p for p in view.CosmeticVertexes or [] if tag and p.Tag == tag), None)
    if own is None:
        return False
    from . import drawmaint, drawstay
    with cosmeticsafe.editing(view):
        own.Point = cosmeticsafe.flat(view, App.Vector(c[0], c[1], 0))
    view.CosmeticVertexes = list(view.CosmeticVertexes)
    cosmeticsafe.redrawn(view)
    drawstay.put_anew(view, tag)
    drawmaint.measured_anew(dim)
    dim.touch()
    dim.Document.recompute([dim])
    return True


def _vertex_named(DT, view, q):
    return DT._vertex_at(view, App.Vector(q[0], q[1], 0))


def _measure(view, dim, refs, kind):
    """dim on the view's lines or points refs, when it is not on them yet."""
    if _subs(dim) != list(refs):
        from . import drawmaint
        dim.References2D = [(view, r) for r in refs]
        drawmaint.measured_anew(dim)
    if dim.Type != kind:
        text = dim.FormatSpec
        dim.Type = kind
        dim.FormatSpec = text                   # (FreeCAD puts the plain one)


def _travel_end(view, dim):
    """The name that the far end of a travel dimension has now. That is a point of ours, put on the alternate position by
    drawpalette, which knows it by its tag: its number and its place on the part both change. None for other dimensions."""
    tag = getattr(dim, "SWTravelTag", "")
    from . import drawdimtools as DT
    return next((_vertex_named(DT, view, cosmeticsafe.shown(view, p.Point)) for p in view.CosmeticVertexes or [] if tag and p.Tag == tag), None)


def _names_now(view, dim, data):
    """data's own references under the names they have now: a model change can renumber the view's points. False when
    one of them is gone."""
    from . import drawmaint
    if not data.get("cv") and not data.get("lost"):             # it measures them itself: drawmaint keeps them
        data["refs"] = _subs(dim)
        return True
    was = data.get("on") or [""] * len(data["refs"])
    now = [drawmaint.follow_name(view, sub, pr, bool(data.get("lost"))) for sub, pr in zip(data["refs"], was)]
    if getattr(dim, "SWTravelTag", ""):
        now[-1] = _travel_end(view, dim)
    if None in now:
        return False
    data["refs"] = now
    return True


def _look(view, data):
    from . import drawmaint
    data["on"] = [drawmaint._print(view, sub) or "" for sub in data["refs"]]


def _lost(DT, view, dim, data):
    """One of its points is gone from the model: it dangles on its own references, as any dimension does."""
    from . import drawmaint
    drawmaint.show_dangling(dim, True, drawmaint.hide_dangling(dim.Document))
    _drop_cv(DT, view, data)
    data["lost"] = 1
    dim.References2D = [(view, r) for r in data["refs"]]
    if "SWRefPrints" in dim.PropertiesList:
        dim.SWRefPrints = drawmaint._encoded(data["on"], [(view, r) for r in data["refs"]])
    set_axis_data(dim, data)


def awaits_point(dim):
    """Undo or Redo took away the point of ours it is measured to, and the next follow makes it again: until then
    there is nothing to judge."""
    data = axis_data(dim)
    if not data.get("cv") or data.get("lost"):
        return False
    from . import drawdimtools as DT
    view = DT.view_of(dim)
    return view is not None and data["cv"] not in [p.Tag for p in view.CosmeticVertexes or []]


def reattached(dim):
    """The user put it on other lines or points (Reattach): those are its own references now."""
    data = axis_data(dim)
    if data:
        data["refs"] = _subs(dim)
        data.pop("lost", None)
        data.pop("on", None)
        set_axis_data(dim, data)


def aligned(DT, view, dim, data, t):
    """dim, kept as the horizontal / vertical dimension data says, measured along that direction turned t
    degrees: a Distance from its first point to the point square across from its second on that line (a point of
    ours when the second is not on it). True when it was set."""
    pts = points_of(view, data["refs"])
    if pts is None:
        return False
    a, b = pts
    u = turn((1.0, 0.0) if data["type"] == "DistanceX" else (0.0, 1.0), t)
    along = (b[0] - a[0]) * u[0] + (b[1] - a[1]) * u[1]
    c = (a[0] + u[0] * along, a[1] + u[1] * along)
    data.pop("lost", None)
    if math.hypot(c[0] - b[0], c[1] - b[1]) < 1e-6:            # already on the line: the two points themselves
        _drop_cv(DT, view, data)
        refs = data["refs"]
    else:
        if not (data.get("cv") and data.get("at") and math.hypot(data["at"][0] - c[0], data["at"][1] - c[1]) < 1e-6
                and _vertex_named(DT, view, c)):                # else its point is where it should be
            if not _carried(view, dim, data.get("cv"), c):
                _drop_cv(DT, view, data)
                data["cv"] = str(cosmeticsafe.point(view, App.Vector(c[0], c[1], 0)))
                cosmeticsafe.redrawn(view)
            data["at"] = [c[0], c[1]]
        na, nc = _vertex_named(DT, view, a), _vertex_named(DT, view, c)
        if na is None or nc is None:
            _drop_cv(DT, view, data)
            return False
        refs = [na, nc]
    _measure(view, dim, refs, "Distance")
    _look(view, data)
    set_axis_data(dim, data)
    return True


def restore(DT, view, dim, data, q):
    """dim back to a horizontal / vertical dimension on its own references, after q quarter turns in all."""
    _drop_cv(DT, view, data)
    _measure(view, dim, data["refs"], SWAP[data["type"]] if q in (1, 3) else data["type"])
    set_axis_data(dim, {})


# What the follow writes on a dimension after its view was turned
FOLLOWED = ("Type", "References2D", "X", "Y", FIT, AXIS, "SWRefPrints", "SWRefSource", "SWRefCopies")
SHOWN = ("FormatSpec", "Arbitrary", "SWFrozenSpec", "SWFrozenArbitrary", "SWFrozen", "SWLastValue", "SWBreakValue",
         "SWBreakText")                          # its text


class _TurnStep:
    """The follow works on the sheet tick, after the user's Undo step is closed. FreeCAD's own rebuild puts only some of
    a dimension's properties in that step: Undo then gave those back and left the rest, and Redo the other way round.
    Written here as they are, all of them (and the view's points) belong to the step that turns the view."""

    def slotChangedObject(self, obj, prop):
        if prop != "Rotation" or not enabled() or not obj.isDerivedFrom("TechDraw::DrawViewPart"):
            return
        if obj.Document.Transacting or obj.Document.Restoring or not obj.Document.HasPendingTransaction:
            return
        dims = {o.Name: o for o in obj.InList if o.TypeId == "TechDraw::DrawViewDimension"}
        for d in dims.values():
            text = d.FormatSpec
            userstep.keep_together(d, FOLLOWED)
            if d.FormatSpec != text:            # FreeCAD gives a dimension whose Type is written its plain text
                d.FormatSpec = text
            userstep.keep_together(d, SHOWN)
        if dims:
            obj.CosmeticVertexes = obj.CosmeticVertexes


class _TextsStay:
    """FreeCAD gives a dimension its plain text whenever its Type is written, also when Undo or Redo writes it: afterwards
    each has the text again that it had before that."""

    def __init__(self):
        self.before, self.wrote, self.want = {}, None, {}

    def slotBeforeChangeObject(self, obj, prop):
        if prop == "FormatSpec" and obj.Document.Transacting:
            self.before[obj] = obj.FormatSpec

    def slotChangedObject(self, obj, prop):
        if prop not in ("FormatSpec", "Type") or not obj.Document.Transacting or \
                obj.TypeId != "TechDraw::DrawViewDimension":
            return
        if prop == "FormatSpec":
            self.wrote = obj
            self.want.pop(obj, None)                # (Undo itself, after the Type)
        elif self.wrote is obj:
            self.want[obj], self.wrote = self.before[obj], None

    def _done(self, doc):
        want, self.before, self.wrote, self.want = self.want, {}, None, {}
        for dim, text in want.items():
            if dim.Name and dim.FormatSpec != text:
                dim.FormatSpec = text

    slotUndoDocument = slotRedoDocument = _done


def follow_dimension(DT, dim):
    from . import breakkeep
    view = DT.view_of(dim)
    if view is None or not view.isDerivedFrom("TechDraw::DrawViewPart"):
        return False
    d = _delta(dim, view)
    data = axis_data(dim)
    if AXIS not in dim.PropertiesList:
        set_axis_data(dim, data)                                # there before the view is turned (_TurnStep)
    if d is None:
        return False
    k0, k, deg = d
    if abs(deg) < 1e-9:
        if abs(k - k0) > 1e-9:
            set_fit(dim, k, fit(dim)[1])
        if data:                                                # the model changed: its point follows
            if _names_now(view, dim, data):
                aligned(DT, view, dim, data, _norm(_angle(view) - data["a0"]))
                breakkeep.look(dim)
            elif not data.get("lost"):
                _lost(DT, view, dim, data)
        return False
    from . import drawmaint
    if not drawmaint.view_drawn(view):
        return False                                            # its lines are still those from before the turn
    if not getattr(dim, "SWLinearOf", ""):
        drawmaint.keep_references(dim)
    if data and not data.get("cv") and not data.get("lost"):
        data["refs"] = _subs(dim)
    if dim.Type in SWAP and not data:
        data = {"type": dim.Type, "refs": _subs(dim), "a0": fit(dim)[1]}
    if data:
        t = _norm(_angle(view) - data["a0"])
        q = quarter(t)
        if q is not None:
            restore(DT, view, dim, data, q)
        elif not aligned(DT, view, dim, data, t):
            _say(dim, "its points could not be found in the turned view, so it was left as it was")
            return False
    x, y = turn(DT.at(dim), deg)
    DT.put(dim, x=x, y=y)
    set_fit(dim, k, _angle(view))
    breakkeep.look(dim)
    return True


# --------------------------------------------------------------------------- the follow
def follow_doc(DA, doc, kinds=("Ordinate", "AngularRunning", "Dimension")):
    from . import drawdimtools as DT
    out = []
    for o in list(doc.Objects):
        try:
            kind = getattr(o, "SWAnnotation", "")
            if kind == "Ordinate" and "Ordinate" in kinds and hasattr(o, "SWOrdinatePoints"):
                hit = follow_ordinate(DT, o)
            elif kind == "AngularRunning" and "AngularRunning" in kinds and hasattr(o, "SWAngularPoints"):
                hit = follow_angular(DT, DA, o)
            elif "Dimension" in kinds and o.TypeId == "TechDraw::DrawViewDimension":
                hit = follow_dimension(DT, o)
            else:
                continue
            if hit:
                out.append(o)
        except Exception as error:
            _fw_log("drawdimfollow follow", error)
    return out


def _wrap_tools(DA):
    from . import drawdimtools as DT
    if getattr(DT, "_fw_dim_follow", False):
        return
    ords0, ang0 = DT.refresh_ordinates, DT.refresh_angular_running

    def refresh_ordinates(doc, view=None, _ords0=ords0):
        if enabled():
            follow_doc(DA, doc, ("Ordinate",))       # a turned view: the set turned first, then its vertices read
        return _ords0(doc, view)

    def refresh_angular_running(doc, _ang0=ang0):
        if enabled():
            follow_doc(DA, doc, ("AngularRunning",))  # turned first: its points are then the turned vertices
        return _ang0(doc)
    DT.refresh_ordinates, DT.refresh_angular_running = refresh_ordinates, refresh_angular_running
    # a set turned by an odd angle (SWOrdinateTurn) is drawn, picked and re-aligned in its own frame (whatever the
    # switch says now: it was turned while on)
    draw0, layout0, realign0 = DT.redraw_ordinate, DT.ordinate_layout, DT.realign_ordinate

    def redraw_ordinate(s, _draw0=draw0):
        t = frame(s)
        if abs(t) < 1e-9:
            return _draw0(s)
        out = _with_frame(s, t, lambda: _draw0(s, False))
        if out:
            s.Symbol = turned_symbol(s.Symbol, t)
            DT.layer_look(s)
        return out

    def ordinate_layout(s, _layout0=layout0):
        t = frame(s)
        if abs(t) < 1e-9:
            return _layout0(s)
        return _with_frame(s, t, lambda: _layout0(s))

    def realign_ordinate(s, _realign0=realign0):
        t = frame(s)
        if abs(t) < 1e-9:
            return _realign0(s)
        return realign_turned(DT, DA, s, t)
    DT.redraw_ordinate, DT.ordinate_layout, DT.realign_ordinate = redraw_ordinate, ordinate_layout, realign_ordinate
    P = getattr(DT, "RemoveFromOrdinatePanel", None)
    if P is not None:
        click0 = P.sheet_click

        def sheet_click(self, p, _click0=click0):
            o = getattr(self, "ordinate", None)
            t = frame(o) if o is not None else 0.0
            v = getattr(self, "view", None)
            if abs(t) > 1e-9 and v is not None:
                from . import drawings as D
                p = turn(p, -t, D.view_position(v))      # the click in the set's own frame
            return _click0(self, p)
        P.sheet_click = sheet_click
    DT._fw_dim_follow = True


def install(DA):
    from . import drawattach as AT
    if getattr(DA, "_fw_dim_follow", False):
        return
    scale0 = AT.follow_scale
    DA._fw_turn_step = _TurnStep()
    App.addDocumentObserver(DA._fw_turn_step)
    DA._fw_texts_stay = _TextsStay()
    App.addDocumentObserver(DA._fw_texts_stay)

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        try:
            _wrap_tools(DA)                   # also off: sets turned while on keep being drawn turned
        except Exception as error:
            _fw_log("drawdimfollow wrap", error)
        if enabled():
            if follow_doc(DA, doc):
                try:
                    doc.recompute()
                except Exception as error:
                    _fw_log("drawdimfollow recompute", error)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_dim_follow = True
