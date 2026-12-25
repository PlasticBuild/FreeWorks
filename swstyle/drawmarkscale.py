# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: center marks and centerlines keep their sheet size when a view's scale changes.

In SolidWorks a center mark's size and gap and a centerline's extension past its edges are Document Properties
in sheet units (Centerlines/Center Marks): change a view's scale (or the sheet's scale, for a view using it) and
the marks still have the same cross size on the paper and the centerlines run the same few mm past the part.
Here they are cosmetic lines in view geometry, drawn once with the sheet size divided by the view's scale at that
time: scale a view from 1:2 to 1:1 and every cross, gap and overrun doubled on the paper (to 4:1, eight times).

On, each view with center marks or centerlines keeps the scale they were drawn at (hidden SWMarkK on the view; a
centerline keeps its own in SWCenterlineK: tag|scale|overrun). When its scale changes, in the same Undo step (or
else on the sheet tick, drawattach.follow_scale), its center marks are drawn again at their centre with their own
size, gap, extended lines and angle, each line keeping its look (as drawannot.follow_center_marks does after a
model change), and each centerline's overrun set back to its sheet mm. Lines that only join centres (connection
lines, pattern circles, radial lines) are model geometry and scale with the view, as in SolidWorks.

View rotation is not handled here: Rotate View already turns the marks with the view or keeps them square to the
sheet (drawrotate, SolidWorks' "Rotate center marks with view").

On by default. Switch: Preferences parameter "CenterMarkViewScale" (Mod/FreeWorks/Drawings) =
True, read live (off: nothing is remembered or changed). install() (drawannot calls it when it loads) wraps
drawattach.follow_scale, drawannot.centerline and drawannot.auto_centerlines.
"""

import FreeCAD as App

from . import cosmeticsafe

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "CenterMarkViewScale"
VIEW_K = "SWMarkK"
LINE_K = "SWCenterlineK"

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


def _prop(o, name, kind, doc):
    if name not in o.PropertiesList:
        o.addProperty(kind, name, "FreeCAD", doc)
        try:
            o.setPropertyStatus(name, ["Hidden"])
        except Exception as error:
            _fw_log("drawmarkscale hide", error)


def _scale(view):
    from . import drawviews as DV
    try:
        return float(DV.view_scale(view) or 1.0)
    except Exception:
        return 1.0


# --------------------------------------------------------------------------- centerlines: their own scale
def line_rows(view):
    """{tag: (scale, overrun sheet mm)} of the view's centerlines."""
    out = {}
    for row in list(getattr(view, LINE_K, []) or []):
        try:
            tag, k, over = row.split("|")
            out[tag] = (float(k), float(over))
        except ValueError:
            continue
    return out


def set_line_rows(view, rows):
    new = ["%s|%.9g|%.9g" % (t, k, o) for t, (k, o) in rows.items()]
    if LINE_K in view.PropertiesList and list(getattr(view, LINE_K) or []) == new:
        return                                   # unchanged: the document is not touched on every tick
    _prop(view, LINE_K, "App::PropertyStringList", "centerlines: the scale and overrun each was drawn at")
    setattr(view, LINE_K, new)


def remember_lines(DA, view, tags, over):
    if not tags:
        return
    over = DA.CENTERLINE_OVER[0] if over is None else float(over)
    rows = line_rows(view)
    k = _scale(view)
    for t in tags:
        rows[t] = (k, over)
    set_line_rows(view, rows)


def _set_ends(view, tag, a, b):
    ce = view.getCosmeticEdge(tag)
    cosmeticsafe.set_ends(ce, a, b)
    if hasattr(view, "replaceCosmeticEdge"):          # FreeCAD 1.1 has none: the edge is changed in place
        view.replaceCosmeticEdge(ce)


def follow_lines(DA, view, k):
    """Each centerline's overrun back to its sheet mm at scale k. True when one changed."""
    live = [t for t in (getattr(view, "SWCenterlines", []) or []) if t]
    if not live:
        return False
    rows = line_rows(view)
    k_view = float(getattr(view, VIEW_K, 0.0) or 0.0) if VIEW_K in view.PropertiesList else 0.0
    moves, out = [], {}
    for t in live:
        k0, over = rows.get(t, (k_view or k, DA.CENTERLINE_OVER[0]))
        out[t] = (k, over)
        if k0 <= 0 or abs(k - k0) < 1e-9:
            out[t] = (k0 if k0 > 0 else k, over)
            continue
        try:
            ce = view.getCosmeticEdge(t)
            a, b = App.Vector(ce.Start), App.Vector(ce.End)
            d = b - a
            if d.Length < 1e-9:
                continue
            u = d * (1.0 / d.Length)
            grow = over / k - over / k0                 # geometry units each end grows (shrinks when < 0)
            if d.Length + 2 * grow < 1e-6:
                continue
            moves.append((t, a - u * grow, b + u * grow, k0, over))
        except Exception as error:
            _fw_log("drawmarkscale centerline", error)
            out[t] = (k0, over)
    if moves:
        with cosmeticsafe.editing(view):        # Undo of the scale change puts them back
            for t, a, b, k0, over in moves:
                try:
                    _set_ends(view, t, a, b)
                except Exception as error:
                    _fw_log("drawmarkscale centerline", error)
                    out[t] = (k0, over)
    set_line_rows(view, out)
    return bool(moves)


# --------------------------------------------------------------------------- center marks: drawn again
def remember_marks(view):
    """A mark was just drawn: at which scale."""
    if enabled() and VIEW_K not in view.PropertiesList:
        _prop(view, VIEW_K, "App::PropertyFloat", "the view scale its center marks were drawn at")
        setattr(view, VIEW_K, _scale(view))


def follow_marks(DA, view):
    """The view's center marks drawn again at the view's scale (their size and gap in sheet mm). True when
    one was."""
    rows = list(getattr(view, "SWCenterMarkAnchors", []) or [])
    live = set(getattr(view, "SWCenterMarks", []) or [])
    out = []
    for row in rows:
        f = row.split("|")
        tags = [t for t in f[0].split(",") if t]
        out.append(row)
        if len(f) != 8 or not any(t in live for t in tags):
            continue
        try:
            ce = view.getCosmeticEdge(tags[0])
            lines = DA._mark_lines(view, (ce.Start + ce.End) * 0.5, float(f[2]), float(f[3]), bool(int(f[4])), float(f[5]),
                                   float(f[6]))
            now = DA.relined(view, tags, lines)
            if now is not None:
                out[-1] = "|".join([",".join(now)] + f[1:])
        except Exception as error:
            _fw_log("drawmarkscale redraw", error)
    if out != rows:
        view.SWCenterMarkAnchors = out
    return bool(rows)


# --------------------------------------------------------------------------- the tick
def follow_view(DA, view):
    """view's marks and centerlines back to their sheet size when its scale changed. True when changed."""
    if not (getattr(view, "SWCenterMarkAnchors", None) or getattr(view, "SWCenterlines", None)):
        return False
    k = _scale(view)
    if VIEW_K not in view.PropertiesList:
        remember_marks(view)
        rows = line_rows(view)
        live = [t for t in (getattr(view, "SWCenterlines", []) or []) if t and t not in rows]
        if live:
            for t in live:
                rows[t] = (k, DA.CENTERLINE_OVER[0])
            set_line_rows(view, rows)
        return False
    k0 = float(getattr(view, VIEW_K) or 0.0)
    changed = follow_lines(DA, view, k)
    if k0 > 0 and abs(k - k0) > 1e-9:
        changed = follow_marks(DA, view) or changed
    if abs(k - k0) > 1e-9:
        setattr(view, VIEW_K, k)
    return changed


def follow_doc(DA, doc):
    out = []
    for v in list(doc.Objects):
        if not v.isDerivedFrom("TechDraw::DrawViewPart"):
            continue
        try:
            if follow_view(DA, v):
                out.append(v)
        except Exception as error:
            _fw_log("drawmarkscale follow", error)
    if out:
        try:
            doc.recompute(out)
        except Exception as error:
            _fw_log("drawmarkscale recompute", error)
    return out


class _Observer:
    """A view's scale changes (its own, its sheet's or its projection group's): its marks and centerlines with it at
    once, in the same Undo step. What comes another way (a drawing made without this) waits for the sheet tick."""

    def __init__(self, DA):
        self.DA = DA

    def slotChangedObject(self, obj, prop):
        if prop != "Scale" or not enabled() or not obj.isDerivedFrom("TechDraw::DrawViewPart"):
            return
        doc = obj.Document
        if doc.Restoring or doc.Transacting or doc.Recomputing or VIEW_K not in obj.PropertiesList:
            return
        try:
            follow_view(self.DA, obj)
        except Exception as error:
            _fw_log("drawmarkscale scale", error)


def install(DA):
    from . import drawattach as AT
    if getattr(DA, "_fw_mark_scale", False):
        return
    App.addDocumentObserver(_Observer(DA))
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        if enabled():
            follow_doc(DA, doc)          # views, not annotations: drawattach's list is of moved annotations
        return changed
    AT.follow_scale = follow_scale
    line0 = DA.centerline

    def centerline(view, a1, b1, a2, b2, over=None, _line0=line0):
        tag = _line0(view, a1, b1, a2, b2, over)
        if enabled():
            try:
                remember_lines(DA, view, [tag], over)
            except Exception as error:
                _fw_log("drawmarkscale centerline remember", error)
        return tag
    DA.centerline = centerline
    auto0 = DA.auto_centerlines

    def auto_centerlines(view, over=None, _auto0=auto0):
        tags = _auto0(view, over)
        if enabled():
            try:
                remember_lines(DA, view, list(tags or []), over)
            except Exception as error:
                _fw_log("drawmarkscale auto remember", error)
        return tags
    DA.auto_centerlines = auto_centerlines
    DA._fw_mark_scale = True
