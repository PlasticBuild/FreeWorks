# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: an annotation attached to a model edge goes dangling when that edge is gone, and can be attached
again.

In SolidWorks a note, surface finish, weld, datum feature or datum target symbol whose leader is attached to an
edge shows in the dangling colour (olive) when the edge is deleted, is listed in Dangling Annotations, is hidden
by Document Properties > Detailing "Hide dangling dimensions and annotations", and is attached again by dropping
it on another edge. Dimensions here already did all of that (drawmaint, drawreattach); the edge-linked
annotations (drawedgefollow's SWEdgeLink) were simply left where they were, in their own colour, with nothing to
say the edge was gone.

On, whenever drawedgefollow looks for a linked annotation's edge and the view is drawn but has no edge like it
(or the view is gone), the annotation dangles: its picture is drawn in the dangling colour (drawmaint's, set in
Options > Colors) and the colours it had are kept (SWDangleSymbol), or it is hidden while the Detailing option
says so (drawmaint._hide). When its edge comes back (undo, the feature unsuppressed) it gets its own colours
again and follows as before. Tools > Dimensions > Dangling Annotations lists these too (Type: the annotation's
kind), with Select, Delete and Reattach: Reattach puts a dangling annotation on the view edge selected with it
(its leader end goes to the nearest point of that edge), or says to select one.

Off by default until the PC check passes: Preferences parameter "EdgeLinkDangling" (Mod/FreeWorks/Drawings) =
True, read live; the links themselves come from drawedgefollow ("SymbolEdgeFollow"). install() (drawannot calls
it when it loads, after drawedgefollow, drawdatumedge and drawnotefollow) wraps drawedgefollow.follow and the
Dangling Annotations dialog's fill and reattach.
"""

import json
import re

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "EdgeLinkDangling"
KEPT = "SWDangleSymbol"           # the picture before it dangled
OLIVE = "SWDangleSymbolOlive"     # the dangling picture (to tell whether it was redrawn since)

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
        return App.ParamGet(PARAM_GROUP).GetBool(PARAM, False)
    except Exception:
        return False


def _hex(rgb):
    return "#%02x%02x%02x" % tuple(int(round(max(0.0, min(1.0, c)) * 255)) for c in rgb[:3])


def tinted(svg, colour):
    """svg with every colour (stroke, fill, text) in colour; "none" stays none."""
    out = re.sub(r'(stroke|fill)="(?!none)[^"]*"', lambda m: '%s="%s"' % (m.group(1), colour), svg)
    out = re.sub(r'(stroke|fill):(?!none)[^;"]+', lambda m: '%s:%s' % (m.group(1), colour), out)
    return re.sub(r"<text (?![^>]*fill=)", '<text fill="%s" ' % colour, out)


def lost(DA, EF, s):
    """True: the annotation's edge is gone (its view drawn, nothing like it there, or the view gone). False: found.
    None: cannot tell yet (the view not drawn)."""
    try:
        d = json.loads(getattr(s, EF.LINK, "") or "{}")
    except ValueError:
        return None
    if not d.get("kind"):
        return None
    view = s.Document.getObject(d.get("view", ""))
    if view is None:
        return True
    found = DA.edges(view)
    if not found:
        return None
    return EF.match(d, found) is None


def is_dangling(s):
    return KEPT in getattr(s, "PropertiesList", ())


def _hide_option(doc):
    from . import drawmaint as DMT
    return DMT.hide_dangling(doc)


def set_dangling(s, on):
    """Olive (or hidden, per the Detailing option) while on; its own picture back when not."""
    from . import drawmaint as DMT
    hide = on and _hide_option(s.Document)
    DMT._hide(s, hide)
    if on and not hide:
        if KEPT not in s.PropertiesList:
            for p in (KEPT, OLIVE):
                s.addProperty("App::PropertyString", p, "FreeCAD", "dangling annotation picture")
                s.setPropertyStatus(p, "Hidden")
            setattr(s, KEPT, s.Symbol)
        olive = tinted(getattr(s, KEPT), _hex(DMT.dangling_color()))
        if s.Symbol != olive:
            s.Symbol = olive
            setattr(s, OLIVE, olive)
        return
    if KEPT in s.PropertiesList:
        if s.Symbol == getattr(s, OLIVE, ""):          # not redrawn since: its own picture back
            s.Symbol = getattr(s, KEPT)
        s.removeProperty(KEPT)
        s.removeProperty(OLIVE)


def check(DA, EF, s):
    """The annotation's dangling state brought up to date. True when it changed."""
    state = lost(DA, EF, s)
    if state is None:
        return False
    was = is_dangling(s) or getattr(s, "SWHiddenDangling", False)
    if state != was or (state and was):
        set_dangling(s, state)
    return state != was


def dangling(doc):
    """The document's dangling edge-linked annotations."""
    from . import drawedgefollow as EF
    return [s for s in doc.Objects
            if EF.LINK in getattr(s, "PropertiesList", ()) and getattr(s, "SWAnnotation", "") in EF.KINDS and
            (is_dangling(s) or getattr(s, "SWHiddenDangling", False))]


def reattach(DA, EF, s, view, sub):
    """s attached to the view's edge sub: its leader end (or itself, no leader) goes to the nearest point of the
    edge, its own colours back. True when done."""
    from . import drawviews as DV, drawings as D
    if view is None or not str(sub).startswith("Edge"):
        return False
    try:
        e = view.getEdgeByIndex(int(sub[4:]))
    except Exception:
        return False
    if e is None:
        return False
    import Part
    tip = getattr(s, "SWTip", None)
    has_tip = tip is not None and tip.z >= 0
    pt = (tip.x, tip.y) if has_tip else (float(s.X), float(s.Y))
    k = DV.view_scale(view) or 1.0
    x0, y0 = D.view_position(view)
    g = DV.to_geometry(view, pt)
    near = e.distToShape(Part.Vertex(App.Vector(g[0], g[1], 0)))[1][0][0]
    q = (x0 + near.x * k, y0 + near.y * k)
    dx, dy = q[0] - pt[0], q[1] - pt[1]
    doc = s.Document
    doc.openTransaction("Reattach")
    try:
        set_dangling(s, False)
        if getattr(s, "SWAnnotation", "") == "Note":
            if has_tip:
                s.SWTip = App.Vector(q[0], q[1], 0)       # a note: only the leader end goes
            else:
                s.X, s.Y = q
            DA.redraw_note(s)
        else:
            EF._shift(s, dx, dy)
        d = EF.describe(e, (near.x, near.y))
        d.update({"view": view.Name, "k": k})
        setattr(s, EF.LINK, json.dumps(d))
        if "SWHiddenDangling" in s.PropertiesList:
            from . import drawmaint as DMT
            DMT._hide(s, False)
    finally:
        doc.commitTransaction()
    doc.recompute()
    return True


def selected_edge():
    """(view, "EdgeN") selected in a drawing view, else None."""
    import FreeCADGui as Gui
    for sel in Gui.Selection.getSelectionEx():
        o = sel.Object
        if o.TypeId not in ("TechDraw::DrawViewPart", "TechDraw::DrawProjGroupItem", "TechDraw::DrawViewSection",
                            "TechDraw::DrawViewDetail"):
            continue
        for sub in sel.SubElementNames:
            if sub.startswith("Edge"):
                return o, sub
    return None


def install(DA):
    if getattr(DA, "_fw_edge_dangle", False):
        return
    from . import drawedgefollow as EF
    follow0 = EF.follow

    def follow(DA_, s, _follow0=follow0):
        if enabled():
            try:
                check(DA_, EF, s)
            except Exception as error:
                _fw_log("drawedgedangle check", error)
            if is_dangling(s) or getattr(s, "SWHiddenDangling", False):
                return False                              # gone: it stays where it was, dangling
        return _follow0(DA_, s)
    EF.follow = follow
    DA._fw_edge_dangle = True
    try:
        from . import drawreattach as RA
    except Exception as error:
        _fw_log("drawedgedangle reattach import", error)
        return
    G = RA.DanglingDialog
    fill0, reattach0 = G.fill, G.reattach

    def fill(self, _fill0=fill0):
        _fill0(self)
        if not enabled():
            return
        from PySide import QtCore, QtWidgets
        for s in dangling(self.doc):
            try:
                d = json.loads(getattr(s, EF.LINK) or "{}")
                v = self.doc.getObject(d.get("view", ""))
                it = QtWidgets.QTreeWidgetItem([s.Label, v.Label if v is not None else "-",
                                                getattr(s, "SWAnnotation", "")])
                it.setData(0, QtCore.Qt.UserRole, s.Name)
                self.list.addTopLevelItem(it)
            except Exception as error:
                _fw_log("drawedgedangle fill", error)

    def reattach_(self, _reattach0=reattach0):
        mine = [o for o in self.picked() if is_dangling(o) or getattr(o, "SWHiddenDangling", False)]
        if not mine or not enabled():
            return _reattach0(self)
        edge = selected_edge()
        if edge is None:
            self.select()
            RA._status("Select the edge it goes on in a view (Ctrl+click), then click Reattach again.")
            return None
        done = sum(1 for s in mine if reattach(DA, EF, s, edge[0], edge[1]))
        RA._status("%d annotation%s attached to %s." % (done, "" if done == 1 else "s", edge[1]))
        self.fill()
        return None
    G.fill, G.reattach = fill, reattach_
