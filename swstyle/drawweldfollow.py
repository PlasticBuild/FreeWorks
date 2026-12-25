# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a weld symbol inserted from the model's weld bead stays linked to the bead.

Model Items > Welds draws each weld bead's own weld symbol (its glyph, size, length-pitch, field weld, all around,
process) on a leader to the bead. In SolidWorks that symbol is the bead's: change the bead (a 3 mm fillet made
5 mm, an intermittent length added, the bead moved to another edge) and the drawing's symbol shows the new
values and its leader still ends on the bead. Here it was drawn once: the sheet kept the old size, pitch and
leader end until the symbol was deleted and inserted again (only the Weld Table followed its beads).

On, each weld symbol that came from a bead (SWModelItemKey "weld:<bead>") keeps what it was drawn from (hidden
SWWeldSig: the bead's symbol data and where it is). On the sheet tick (drawattach.follow_scale), a symbol whose
bead changed is drawn again from the bead (drawannot.model_weld_svg, document font kept) at the same place on the
sheet, its leader to the bead's middle as it is now. A symbol whose bead was deleted goes, as before
(drawannot.drop_lost_weld_symbols); one whose bead's part is closed is left as it is.

On by default. Switch: Preferences parameter "ModelWeldSymbolFollow" (Mod/FreeWorks/Drawings)
= True, read live. install() (drawannot calls it when it loads) wraps drawattach.follow_scale.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "ModelWeldSymbolFollow"
SIG = "SWWeldSig"
PREFIX = "weld:"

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


def _page(o):
    return next((p for p in o.InList if p.TypeId == "TechDraw::DrawPage"), None)


def bead_and_view(DA, s):
    """(the bead, a view of the symbol's sheet that shows it), else (None, None)."""
    name = str(getattr(s, "SWModelItemKey", ""))[len(PREFIX):]
    page = _page(s)
    if not name or page is None:
        return None, None
    for v in list(page.Views):
        if not v.isDerivedFrom("TechDraw::DrawViewPart"):
            continue
        try:
            for o in DA._model_objects(v):
                if o.Name == name and hasattr(o, "Paths") and hasattr(o, "SymbolText"):
                    return o, v
        except Exception as error:
            _fw_log("drawweldfollow view", error)
    return None, None


def signature(bead, tip):
    return json.dumps([str(getattr(bead, "Paths", "")), str(getattr(bead, "SymbolText", "")),
                       [round(tip[0], 4), round(tip[1], 4)]])


def tip_of(DA, bead, view):
    c = DA.shown_shape(bead).BoundBox.Center if not bead.Shape.isNull() else None
    return DA._sheet(view, c) if c is not None else None


def follow_one(DA, s):
    bead, view = bead_and_view(DA, s)
    if bead is None:
        return False
    tip = tip_of(DA, bead, view)
    if tip is None:
        return False
    sig = signature(bead, tip)
    if SIG not in s.PropertiesList:
        s.addProperty("App::PropertyString", SIG, "FreeCAD", "what the weld symbol was drawn from")
        try:
            s.setPropertyStatus(SIG, ["Hidden"])
        except Exception as error:
            _fw_log("drawweldfollow hide", error)
        setattr(s, SIG, sig)
        return False
    if getattr(s, SIG) == sig:
        return False
    at = (float(s.X), float(s.Y))
    body, reach = DA.model_weld_svg(bead, at, tip)
    if not body:
        body, reach = DA.note_svg(bead.SymbolText or "Weld", at, tip, doc=s.Document)
    font = DA.doc_font(s.Document)
    if font:
        body = DA.with_font(body, font)
    s.Symbol = DA.symbol_svg(body, reach)
    setattr(s, SIG, sig)
    return True


def follow_doc(DA, doc):
    out = []
    for s in list(doc.Objects):
        if getattr(s, "SWAnnotation", "") != "WeldSymbol" or \
                not str(getattr(s, "SWModelItemKey", "")).startswith(PREFIX):
            continue
        try:
            if follow_one(DA, s):
                out.append(s)
        except Exception as error:
            _fw_log("drawweldfollow follow", error)
    return out


def install(DA):
    if getattr(DA, "_fw_weld_follow", False):
        return
    from . import drawattach as AT
    scale0 = AT.follow_scale

    def follow_scale(doc, _scale0=scale0):
        changed = _scale0(doc)
        if enabled():
            changed = list(changed or []) + follow_doc(DA, doc)
        return changed
    AT.follow_scale = follow_scale
    DA._fw_weld_follow = True
