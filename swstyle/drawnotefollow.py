# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a note whose leader is attached to a model edge or vertex keeps its leader on it when the model
changes.

In SolidWorks a note's leader that ends on an edge or a vertex is attached there: change the part and the leader's
end goes where the edge went, while the note's text stays where it was put (its jogs too). Here a note's leader
end was a fixed sheet point: after a model change it pointed where the edge used to be.

On, a note placed with its leader end within reach of a view edge (a vertex is an edge's end) keeps that edge, as
drawedgefollow keeps one for surface finish and weld symbols (SWEdgeLink). After a model change drawedgefollow
finds the edge again, and for a note only the leader's end moves: the note is drawn again (drawannot.redraw_note,
its $PRP links read again) with the same text place, format and jogs. A note without a leader is not attached to
the model (as in SolidWorks) and is not linked. Balloons are TechDraw's own (they stay attached to their view).

Off by default until the PC check passes: Preferences parameter "NoteEdgeFollow" (Mod/FreeWorks/Drawings) = True,
read live; following also needs drawedgefollow's "SymbolEdgeFollow". install() (drawannot calls it when it loads,
after drawedgefollow) wraps NotePanel.place, adds "Note" to drawedgefollow.KINDS and has drawedgefollow.follow
move only a note's leader end.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "NoteEdgeFollow"
KIND = "Note"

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


def follow_note(DA, EF, s):
    """The note's leader end back on its edge; the note drawn again. True when it moved."""
    from . import drawviews as DV
    try:
        d = json.loads(getattr(s, EF.LINK, "") or "{}")
    except ValueError:
        return False
    tip = getattr(s, "SWTip", None)
    view = s.Document.getObject(d.get("view", ""))
    if view is None or not d.get("kind") or tip is None or tip.z < 0:
        return False
    nd = EF.match(d, DA.edges(view))
    if nd is None:
        return False
    k = DV.view_scale(view) or 1.0
    k0 = float(d.get("k", k))
    p0, p1 = EF.point_of(d), EF.point_of(nd)
    dx, dy = p1[0] * k - p0[0] * k0, p1[1] * k - p0[1] * k0
    nd.update({"view": view.Name, "k": k})
    setattr(s, EF.LINK, json.dumps(nd))
    if abs(dx) < 1e-6 and abs(dy) < 1e-6:
        return False
    s.SWTip = App.Vector(tip.x + dx, tip.y + dy, 0)       # the text, its place and jogs stay; the leader follows
    DA.redraw_note(s)
    return True


def install(DA):
    if getattr(DA, "_fw_note_follow", False):
        return
    from . import drawedgefollow as EF
    if KIND not in EF.KINDS:
        EF.KINDS = tuple(EF.KINDS) + (KIND,)
    follow0 = EF.follow

    def follow(DA_, s, _follow0=follow0):
        if getattr(s, "SWAnnotation", "") == KIND:
            return follow_note(DA_, EF, s)
        return _follow0(DA_, s)
    EF.follow = follow
    P = DA.NotePanel
    place0 = P.place

    def place(self, p, tip, _place0=place0):
        s = _place0(self, p, tip)
        if s is not None and tip is not None and getattr(self, "editing", None) is None and enabled():
            try:
                EF.link(getattr(s, "_o", s), DA, self.page, p, tip)
            except Exception as error:
                _fw_log("drawnotefollow link", error)
        return s
    P.place = place
    DA._fw_note_follow = True
