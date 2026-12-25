# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: an annotation dragged on the sheet keeps its leader's end where it points.

In SolidWorks dragging a note (datum feature, surface finish, weld, geometric tolerance, datum target, flag note,
stacked balloon) moves its text; the leader's end stays on the edge it is attached to and the leader is drawn to
the new place. Here the annotation is one drawing, so a drag took the leader's end off the edge with it, and the
next redraw (text changed, Rebuild) made it jump back.

On, whatever moves an annotation by hand (a drag, the arrow keys, Tools > Align, the Note PM's X / Y) draws it
again at its new place with its leader's end where it was, in the same undo step. An annotation that moves because
its view moved is another matter: its leader's end goes with the view (drawattach.follow).

Preferences parameter "LeaderEndStays" (Mod/FreeWorks/Drawings), on by default, read live.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "LeaderEndStays"
FLAG = "FlagNote"
STACK = "StackedBalloon"
SETTINGS = ("SWPMSettings", "SWStackOptions", "SWStackSettings")     # each keeps the leader end, sheet mm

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


def carry(o, dx, dy):
    """The leader end, jogs and place kept in o's PM settings moved by (dx, dy): o went somewhere as a whole."""
    for name in SETTINGS:
        raw = getattr(o, name, "") or ""
        if not raw:
            continue
        try:
            data = json.loads(raw)
            for key in ("tip", "at"):
                if data.get(key):
                    data[key] = [float(data[key][0]) + dx, float(data[key][1]) + dy]
            if data.get("jogs"):
                data["jogs"] = [[float(j[0]) + dx, float(j[1]) + dy] for j in data["jogs"]]
            setattr(o, name, json.dumps(data))
        except Exception as error:
            _fw_log("drawleaderstay carry", error)


def kept_tip(o):
    """The leader end (sheet mm) kept in o's PM settings, else None."""
    for name in SETTINGS:
        try:
            t = json.loads(getattr(o, name, "") or "{}").get("tip")
        except ValueError:
            continue
        if t:
            return float(t[0]), float(t[1])
    return None


def _tip(o):
    t = getattr(o, "SWTip", None)
    return t is not None and getattr(t, "z", -1) >= 0


def hold(objs):
    """Call before the move, with nothing changed yet: those of objs whose leader end has to stay."""
    if not enabled():
        return []
    out = []
    for o in objs:
        try:
            if getattr(o, "TypeId", "") != "TechDraw::DrawViewSymbol":
                continue
            kind = getattr(o, "SWAnnotation", "")
            if kind in ("Note", "DatumFeature", FLAG):
                if _tip(o):
                    out.append(o)
            elif kind == STACK:
                if getattr(o, "SWStackOptions", ""):
                    out.append(o)
            elif kind == "Balloon":
                from . import drawballoonfollow
                if drawballoonfollow.hold(o):
                    out.append(o)
            else:
                from . import drawannot as DA, drawsymleader as SL
                # its PM draws it; opened now, because opening it ends an undo step that has a change in it
                if kind in SL.KINDS and SL.tip(o) and SL.panel_for(DA, o) is not None:
                    out.append(o)
        except Exception as error:
            _fw_log("drawleaderstay hold", error)
    return out


def put(held):
    """Call after the move, in the same undo step: hold()'s annotations drawn again to their leader ends. True
    when one was."""
    if not held:
        return False
    from . import drawannot as DA, drawleaderdrag as LD, drawsymleader as SL
    done = False
    for o in held:
        kind = getattr(o, "SWAnnotation", "")
        try:
            if kind == FLAG:
                from . import drawflagnotes
                o.Symbol = drawflagnotes.flag_svg(o)
            elif kind == STACK:
                from . import drawstackfollow
                drawstackfollow.redraw(DA, o)
            elif kind == "Balloon":
                from . import drawballoonfollow
                drawballoonfollow.put(o)
            elif kind in SL.KINDS:
                SL.draw_to(DA, o, SL.tip(o))
            else:
                LD.redraw(DA, o)
            if kind not in SL.KINDS and getattr(o, "SWLayer", ""):
                from . import drawpmparts
                drawpmparts.apply_layer(o)          # its layer's look on the new drawing
            done = True
        except Exception as error:
            _fw_log("drawleaderstay put", error)
        finally:
            SL.done(o)
    return done
