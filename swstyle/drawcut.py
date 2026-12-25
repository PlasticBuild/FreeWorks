# SPDX-License-Identifier: LGPL-2.1-or-later
"""FreeWorks drawings: what is drawn over a cut or broken view follows the part.

TechDraw hatches only a section view's own cut and has two break line styles. FreeWorks draws the rest itself: Auto
hatching's and Emphasize outline's lines, the hatch of a broken-out section, of a broken section view and of an isometric
section, and the drawn break lines. When the part (or the view's cut, scale or turn) changes, the sheet's refresh draws
them again where the lines are now.

Each symbol knows what it was drawn for (SWDrawnFor), so only what changed is drawn again. That happens outside the user's
undo steps, and an object made or deleted there makes FreeCAD's Undo lose count (it can crash): the symbols are kept and
get new lines, and one that is not needed any more is left empty."""

import contextlib
import hashlib
import math

import FreeCAD as App

DRAWN_FOR = "SWDrawnFor"
_FOLLOWING = [False]            # True while follow() draws again
_PRINTS = {}                    # (document, object): (model change count, shape, print)
_NOTHING = {}                   # (document, view, kind): what gave no lines at all, so it is not tried every second
_WAITS = set()                  # documents follow() has to look at again
_FW_SEEN = set()


def _fw_log(site, err):
    """Log a swallowed error once per place (Log level: invisible in the Report view at normal level)."""
    if site not in _FW_SEEN:
        _FW_SEEN.add(site)
        App.Console.PrintLog("FreeCAD %s: %s\n" % (site, err))


# --------------------------------------------------------------------------- what the lines depend on
def _number(x):
    return round(float(x) + 1.3e-6, 5) + 0.0        # a little aside: sizes such as 0.125 are not on the edge of rounding


def _plain(v):
    if isinstance(v, App.Vector):
        return (_number(v.x), _number(v.y), _number(v.z))
    if isinstance(v, (float, App.Units.Quantity)):
        return _number(getattr(v, "Value", v))
    if isinstance(v, (list, tuple)):
        return tuple(_plain(x) for x in v)
    return v


def print_of(o):
    """A short text that changes with o's shape: where its corners are."""
    from . import drawviews as DV
    key = (o.Document.Name, o.Name)
    try:
        sh = o.Shape
        got = _PRINTS.get(key)
        if got is None or not DV.same_shape(got[1], sh, got[0]):
            text = repr([_plain(v.Point) for v in sh.Vertexes])
            got = (DV.SHAPE_GEN[0], sh, hashlib.sha1(text.encode()).hexdigest()[:12])
            if len(_PRINTS) > 5000:
                _PRINTS.clear()
            _PRINTS[key] = got
        return got[2]
    except Exception:
        return o.Name


def signature(sources, *parts):
    text = repr((sorted((o.Name, print_of(o)) for o in sources), _plain(parts)))
    return hashlib.sha1(text.encode()).hexdigest()[:16]


# --------------------------------------------------------------------------- the symbols, used again
class Redraw:
    """The symbols old, drawn again on page for signature sig: put() notes the new ones, done() draws them on the old
    symbols, one by one. More than before: new symbols; when nothing may be made (following()), the last one takes them in.
    Fewer: the rest is deleted, or left without lines."""

    def __init__(self, page, old, sig):
        self.page, self.old, self.sig, self.new = page, list(old), sig, []

    def put(self, name, body, reach, at, label, kind, props, view, tied=False):
        """One symbol of SVG body at sheet place at. props: {property: (type, value, help)}. view: the view it belongs to:
        tied to it by expressions, else attached to it."""
        self.new.append((name, body, reach, at, label, kind, props, view, tied))

    def done(self):
        """The symbols that are drawn now."""
        old, new = self.old, self.new
        if _FOLLOWING[0] and len(new) > len(old):
            new = new[:max(0, len(old) - 1)] + ([_joined(new[len(old) - 1:])] if old else [])
        made = [self._draw(item, old[i] if i < len(old) else None) for i, item in enumerate(new)]
        for o in old[len(new):]:
            if _FOLLOWING[0]:
                self._empty(o)
            else:
                o.Document.removeObject(o.Name)
        return made

    def _draw(self, item, into):
        from . import drawannot as DA, drawattach, drawrotfollow, drawviews as DV
        name, body, reach, at, label, kind, props, view, tied = item
        h = DA.svg_symbol(self.page, name, body, reach, at, label, kind, into)
        for prop, (ptype, value, text) in props.items():
            if prop not in h.PropertiesList:
                h.addProperty(ptype, prop, "FreeCAD", text)
            if getattr(h, prop) != value:
                setattr(h, prop, value)
        _keep(h, DRAWN_FOR, self.sig, "what it was drawn for")
        if tied:
            _tie(h, view, at)
            if not h.LockPosition:          # the mouse can't pull it off its view
                h.LockPosition = True
            return h
        turn = float(getattr(view, "Rotation", 0.0))
        for prop, value in (("Rotation", turn), ("Scale", 1.0)):
            if abs(float(getattr(h, prop)) - value) > 1e-9:
                setattr(h, prop, value)
        for prop, value in ((drawrotfollow.ROT, turn), ("SWHatchK", float(DV.view_scale(view)))):
            if prop in h.PropertiesList:
                setattr(h, prop, value)
        drawattach.attach(h, view)
        return h

    def _empty(self, o):
        from . import drawannot as DA
        empty = DA.symbol_svg("", 1.0)
        if o.Symbol != empty:
            o.Symbol = empty
        _keep(o, DRAWN_FOR, self.sig, "what it was drawn for")


def _keep(o, prop, text, about):
    if prop not in o.PropertiesList:
        o.addProperty("App::PropertyString", prop, "FreeCAD", about)
        o.setPropertyStatus(prop, ["Hidden"])
    if getattr(o, prop) != text:
        setattr(o, prop, text)


def _from_centre(view, at):
    """Sheet place at, measured from view's centre as if the view was not turned."""
    from . import drawings as D
    from .drawrotfollow import turn
    c = D.view_position(view)
    x, y = turn(at, c, -float(getattr(view, "Rotation", 0.0)))
    return x - c[0], y - c[1]


def _joined(items):
    """Several symbols of one view as one."""
    first = items[0]
    x0, y0 = _from_centre(first[7], first[3])
    body, reach = first[1], float(first[2])
    for item in items[1:]:
        x, y = _from_centre(item[7], item[3])
        body += '<g transform="translate(%g %g)">%s</g>' % (x - x0, y0 - y, item[1])
        reach = max(reach, math.hypot(x - x0, y - y0) + float(item[2]))
    return (first[0], body, reach) + tuple(first[3:])


def _tie(h, view, at):
    """h stays where it is over view when the view is moved or turned."""
    tie(h, view, *_from_centre(view, at))


def tie(h, view, dx, dy, scaled=False):
    """h stays dx, dy (sheet mm, as if the view was not turned) from view's centre, and turns with it. scaled: h is a view
    itself and goes with view's scale too."""
    from . import drawviews as DV
    n = view.Name
    by = ""
    if scaled:
        by, k = " * %s.Scale" % n, DV.view_scale(view)
        dx, dy = dx / k, dy / k
    holders = [n] + [o.Name for o in view.InList if o.TypeId == "TechDraw::DrawViewClip" or
                     o.TypeId == "TechDraw::DrawProjGroup"][:1]          # a cropped view's place counts from its crop
    want = tuple((axis, "%s + %.6f mm%s * %s(%s.Rotation) %s %.6f mm%s * %s(%s.Rotation)" % (
        " + ".join("%s.%s" % (h, axis) for h in holders), dx, by, a, n, sign, dy, by, b, n))
        for axis, a, sign, b in (("X", "cos", "-", "sin"), ("Y", "sin", "+", "cos"))) + (("Rotation", "%s.Rotation" % n),)
    if scaled:
        want += (("Scale", "%s.Scale" % n),)
    if getattr(h, "SWTied", "") == repr(want) and len(h.ExpressionEngine) >= len(want):
        return
    for prop, text in want:
        h.setExpression(prop, text)
    _keep(h, "SWTied", repr(want), "how it is tied to its view")


# --------------------------------------------------------------------------- following
def _stale(view, kind, symbols, sig):
    if any(getattr(o, DRAWN_FOR, "") != sig for o in symbols):
        return True
    return not symbols and _NOTHING.get((view.Document.Name, view.Name, kind)) != sig


def _jobs(doc, page, v):
    """[(kind, its symbols, signature, the function that draws them)] of view v."""
    from . import drawpalette as DP, drawunfold, drawviews as DV
    out = []
    if getattr(v, "SWAlternateOf", "") and DP.phantoms_of(v):       # one read from a SOLIDWORKS drawing has none
        out.append(("alternate position", DP.phantoms_of(v), DP.phantom_sig(v), lambda: DP.phantom(v)))
    if v.isDerivedFrom("TechDraw::DrawViewSection"):
        if getattr(v, "SWAutoHatch", False) or drawunfold.hatches(v):
            out.append(("auto hatch", DV.auto_hatch_of(v), DV.auto_hatch_sig(v), lambda: DV.auto_hatch(v)))
        elif DV.EMPHASIZE_CUT_OUTLINE and getattr(v, "SWEmphasizeOutline", False):
            out.append(("outline", DV.emphasis_of(v), DV.auto_hatch_sig(v), lambda: DV.emphasize_cut_outline(v)))
        if DV.scope_overlay(v) is not None:
            out.append(("left out", [DV.scope_overlay(v)], DV.overlay_sig(v), lambda: DV.place_scope_overlay(v)))
        if DV.cutting_lines_of(v):
            out.append(("cutting line", DV.cutting_lines_of(v), DV.cutting_line_sig(v), lambda: DV.cutting_line(v)))
    if v.TypeId == "TechDraw::DrawViewDetail" and v.BaseView.isDerivedFrom("TechDraw::DrawViewSection"):
        out.append(("detail hatch", DV.auto_hatch_of(v), DV.detail_hatch_sig(v), lambda: DV.detail_hatch(v)))
    from . import drawbrokenlines, drawcutends, drawdetailcircle, drawhalfcut, drawnothingleft
    out += drawnothingleft.jobs(v) + drawcutends.jobs(v) + drawhalfcut.jobs(page, v) + drawdetailcircle.jobs(page, v) + drawbrokenlines.jobs(page, v)
    if getattr(v, "SWBrokenSection", ""):
        out.append(("broken section", DV.broken_section_hatches(v), DV.broken_section_sig(v),
                    lambda: DV.hatch_broken_section(page, v)))
    if DV.is_broken_view(v) and getattr(v, "SWBreakStyle", "") in DV._DRAWN and not DV.is_unbroken(v):
        out.append(("break lines", [v], DV.break_lines_sig(v), lambda: DV.set_break_style(v, v.SWBreakStyle)))
    for bo in DV.broken_outs_of(v):
        out.append(("broken-out " + bo.Name, DV.broken_out_hatches(v, bo), DV.broken_out_sig(v, bo),
                    lambda bo=bo: DV.hatch_broken_out(page, v, bo)))
    return out


def waits(doc):
    """True when follow() could not do its work the last time."""
    return doc.Name in _WAITS


def follow(doc):
    """The sheet's refresh: what is drawn over the cut and broken views drawn again where it is out of date. Returns the
    views it was done for; what has to wait (an open command, lines still worked out) is done at the next tick (waits())."""
    import FreeCADGui as Gui
    from . import drawmaint, drawready
    from .safetimer import rebuilding
    _WAITS.add(doc.Name)
    if rebuilding() or doc.HasPendingTransaction or Gui.Control.activeDialog() or not drawready.idle():
        return []
    todo = []
    for page in doc.findObjects("TechDraw::DrawPage"):
        for v in drawmaint.views_on(page):
            try:
                if v.isDerivedFrom("TechDraw::DrawViewPart") and not drawmaint.held(page, v):
                    todo += [(v,) + job for job in _jobs(doc, page, v) if _stale(v, *job[:3])]
            except Exception as error:
                _fw_log("drawcut jobs", error)
    if todo and not drawready.settle():     # the views' lines as they are now
        return []
    _WAITS.discard(doc.Name)
    if not todo:
        return []
    with following():
        for v, kind, _symbols, sig, draw in todo:
            try:
                if not draw():
                    _NOTHING[(doc.Name, v.Name, kind)] = sig
            except Exception as error:
                _fw_log("drawcut follow", error)
    doc.recompute()
    return [job[0] for job in todo]


@contextlib.contextmanager
def following():
    """Inside, a redraw keeps every symbol: it is not part of an undo step."""
    before = _FOLLOWING[0]
    _FOLLOWING[0] = True
    try:
        yield
    finally:
        _FOLLOWING[0] = before
