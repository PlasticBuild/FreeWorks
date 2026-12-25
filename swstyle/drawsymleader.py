# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: the leader end of a surface finish, weld, geometric tolerance or datum target symbol is dragged on
the sheet on its own, as a note's is (drawleaderdrag).

These symbols keep their leader end and jogs in the PM settings they were placed with (drawannotedit's
SWPMSettings: "tip", "jogs", the PM's values), not as a separate property, so drawleaderdrag (notes and datum
features) did not take them: a press anywhere on one dragged all of it. On, a press on such a leader end takes
it like a note's: as the pointer moves the symbol is drawn again from its own PM settings with the new end (its
place, its jogs and every setting stay), and on release it attaches to the model edge under it (drawedgefollow's
link, so it follows the model and stops dangling) or stays free. One undo step.

Each drag draws through the symbol's own PM (drawannotedit.redraw_placed, as its pick-to-edit PM does), built
once for the drag, never shown, its transaction dropped and the drag's own kept. A symbol placed before its
settings were kept, or with No Leader, has no end to take: it drags whole as before.

On by default. Switch: Preferences parameter "SymbolLeaderEndDrag" (Mod/FreeWorks/Drawings) =
True, read live; the drag itself also needs drawleaderdrag's "LeaderEndDrag". install() (drawleaderdrag calls it
from its own install) wraps drawleaderdrag's tip_of, set_tip and redraw and adds these kinds to its KINDS.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "SymbolLeaderEndDrag"
KINDS = ("SurfaceFinish", "WeldSymbol", "GeometricTolerance", "DatumTarget")
SETTINGS = "SWPMSettings"

_FW_SEEN = set()
_PANELS = {}               # (document, symbol) -> the hidden PM drawing it during a drag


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


def mine(s):
    return getattr(s, "SWAnnotation", "") in KINDS and enabled()


def settings(s):
    try:
        return json.loads(getattr(s, SETTINGS, "") or "{}")
    except ValueError:
        return {}


def tip(s):
    """The symbol's leader end (sheet mm) from its settings, else None (no settings kept, or no leader)."""
    t = settings(s).get("tip")
    return (float(t[0]), float(t[1])) if t else None


def panel_for(DA, s):
    """The symbol's PM, built once and hidden, with the symbol's values; the drag's transaction kept."""
    key = (s.Document.Name, s.Name)
    pn = _PANELS.get(key)
    if pn is not None:
        return pn
    from . import drawannotedit as AE
    page = next((o for o in s.InList if o.TypeId == "TechDraw::DrawPage"), None)
    if page is None:
        return None
    doc = s.Document
    drag = App.getActiveTransaction()          # (name, id) also while nothing has changed in it yet, else None
    pn = getattr(DA, AE.PANELS[s.SWAnnotation])(page)
    try:
        pn.clicks.stop()                       # never shown: no sheet clicks of its own
    except Exception as error:
        _fw_log("drawsymleader clicks", error)
    doc.abortTransaction()                     # its own (still empty) transaction
    if drag:
        doc.openTransaction(drag[0])           # the drag's, which the PM's took over
    pn.editing = s
    pn.made = [s]
    controls = AE._controls(pn)
    for _k, w in controls:
        w.blockSignals(True)
    try:
        AE.restore(pn, settings(s).get("values") or {})
    finally:
        for _k, w in controls:
            w.blockSignals(False)
    _PANELS[key] = pn
    return pn


def draw_to(DA, s, p):
    """The symbol drawn again with its leader end at sheet point p (its place, jogs and settings kept)."""
    from . import drawannotedit as AE
    pn = panel_for(DA, s)              # first: opening the PM ends the drag's undo step, so a change before it is one more
    if pn is None:
        return False
    data = settings(s)
    data["tip"] = [float(p[0]), float(p[1])]
    setattr(s, SETTINGS, json.dumps(data))
    AE.redraw_placed(pn, s)
    return True


def done(s=None):
    """The hidden PMs of a finished drag let go."""
    for key in list(_PANELS):
        if s is None or key == (s.Document.Name, s.Name):
            pn = _PANELS.pop(key)
            try:
                pn.form.deleteLater()
            except Exception as error:
                _fw_log("drawsymleader done", error)


def install(DA, LD):
    if getattr(LD, "_fw_sym_leader", False):
        return
    LD.KINDS = tuple(LD.KINDS) + tuple(k for k in KINDS if k not in LD.KINDS)
    tip0, set0, redraw0, drop0 = LD.tip_of, LD.set_tip, LD.redraw, LD.drop

    def tip_of(s, _tip0=tip0):
        if getattr(s, "SWAnnotation", "") in KINDS:
            return tip(s) if enabled() else None
        return _tip0(s)

    def set_tip(DA_, s, p, _set0=set0):
        if mine(s):
            return draw_to(DA_, s, p)
        return _set0(DA_, s, p)

    def redraw(DA_, s, _redraw0=redraw0):
        if mine(s):
            t = tip(s)
            return draw_to(DA_, s, t) if t else False
        return _redraw0(DA_, s)

    def drop(DA_, s, p, view=None, edge=None, _drop0=drop0):
        try:
            return _drop0(DA_, s, p, view, edge)
        finally:
            done(s)
    LD.tip_of, LD.set_tip, LD.redraw, LD.drop = tip_of, set_tip, redraw, drop
    LD._fw_sym_leader = True
