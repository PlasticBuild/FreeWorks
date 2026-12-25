# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a part shows each cosmetic thread's callout in the model ("M10x1.5-6H THRU", "1/4-20 UNC-2B x
12.00 deep"), a note with a leader to the thread's start edge, while annotations are displayed (View > Hide/Show >
All Annotations, the Annotations folder's Display Annotations) and the thread has a callout (With thread
callout). Before this the callout was only a read-only field in the thread's PM: nothing in the model said what
the thread was.

The callout is drawn with the cosmetic threads themselves (cosmeticthread._Overlay, over the model, never saved):
its leader leaves the start edge's outer circle (the major diameter) square to the thread, and its text, which
faces the screen at a fixed size as the other 3D annotations do, sits past the leader's end. It follows the
thread: a new size, end condition or depth rewrites it, Hide/Show All Annotations takes it away and back.

Off by default until the PC check passes: Preferences parameter "ShowCallout" (Mod/FreeWorks/CosmeticThreads) =
True. install() (cosmeticthread calls it when it loads) wraps _Overlay._draw and _Overlay.tick.
"""

import re

import FreeCAD as App

from . import holethreads

PARAMS = "User parameter:BaseApp/Preferences/Mod/FreeWorks/CosmeticThreads"
PARAM = "ShowCallout"
TEXT_PX = 13                 # the callout's text height on the screen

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
        return App.ParamGet(PARAMS).GetBool(PARAM, False)
    except Exception:
        return False


def annotations_shown():
    try:
        from . import treevirtual
        return bool(treevirtual.annotations_shown())
    except Exception as error:
        _fw_log("cthreadcallout annotations", error)
        return True


def leader(info):
    """(start, end) of a callout's leader, in the part's own coordinates: from the start edge's outer circle,
    square to the thread, out by its radius."""
    V = App.Vector
    centre, d = V(*info["centre"]), V(*info["direction"])
    d.normalize()
    x = d.cross(V(0, 0, 1)) if abs(d.z) < 0.9 else d.cross(V(1, 0, 0))
    x.normalize()
    r = max(float(info["radius"]), float(info["other"]))
    a = centre + x * r
    return a, a + x * max(r, 3.0) - d * min(r, 3.0)


def callout_node(coin, place, info, text):
    """The callout's scene: its leader and its text (screen facing)."""
    a, b = leader(info)
    a, b = place.multVec(a), place.multVec(b)
    sep = coin.SoSeparator()
    coords = coin.SoCoordinate3()
    coords.point.setValues(0, 2, [(a.x, a.y, a.z), (b.x, b.y, b.z)])
    line = coin.SoLineSet()
    line.numVertices.setValue(2)
    sep.addChild(coords)
    sep.addChild(line)
    dot = coin.SoSeparator()                        # the leader's end on the edge: a dot, as a note's
    t0 = coin.SoTranslation()
    t0.translation = (a.x, a.y, a.z)
    mark = coin.SoMarkerSet()
    mark.markerIndex = coin.SoMarkerSet.CIRCLE_FILLED_5_5
    one = coin.SoCoordinate3()
    one.point.setValues(0, 1, [(0.0, 0.0, 0.0)])
    for n in (t0, one, mark):
        dot.addChild(n)
    sep.addChild(dot)
    label = coin.SoSeparator()
    t = coin.SoTranslation()
    t.translation = (b.x, b.y, b.z)
    font = coin.SoFont()
    font.size = TEXT_PX
    words = coin.SoText2()
    words.string.setValues(0, 1, [str(text)])
    for n in (t, font, words):
        label.addChild(n)
    sep.addChild(label)
    return sep


def install(CT):
    O = CT._Overlay
    if getattr(O, "_fw_callout", False):
        return
    draw0, tick0 = O._draw.__func__, O.tick.__func__

    def _draw(cls, view, items, shaded, doc, _draw0=draw0):
        out = _draw0(cls, view, items, shaded, doc)
        if not (enabled() and annotations_shown()) or cls.root is None:
            return out
        import json
        from pivy import coin
        for name, text, _place in items:
            try:
                obj = holethreads.find(doc, name)
                words = holethreads.words(obj) if obj is not None else ""
                if not words:
                    continue
                place = obj.getParentGeoFeatureGroup().getGlobalPlacement()
                node = callout_node(coin, place, json.loads(text), words)
                node.setName(str("SWStyle_ThreadCallout_" + re.sub("[^A-Za-z0-9_]", "_", name)))
                cls.root.addChild(node)
                if name in cls.drawn:
                    cls.drawn[name]["callout"] = words
            except Exception as error:
                _fw_log("cthreadcallout draw", error)
        return out

    def tick(cls, _tick0=tick0):
        try:
            doc = App.ActiveDocument
            shown = enabled()                       # off: no need to read every thread each time
            state = (shown, annotations_shown(), CT.part_units(doc) if doc is not None and shown else None,
                     tuple((o.Name, getattr(o, "Callout", ""), getattr(o, "WithCallout", True))
                           for o in holethreads.every(doc.Objects if doc is not None and shown else [])))
            if state != getattr(cls, "_fw_callout_state", None):
                cls._fw_callout_state = state
                cls.signature = None                # drawn again with (or without) the callouts
        except Exception as error:
            _fw_log("cthreadcallout tick", error)
        return _tick0(cls)
    O._draw = classmethod(_draw)
    O.tick = classmethod(tick)
    O._fw_callout = True
    try:
        if O.timer is not None:                     # started before this: its slot is the old tick
            O.timer.timeout.disconnect()
            from . import safetimer
            O.timer.timeout.connect(safetimer.calm(O.tick))
    except Exception as error:
        _fw_log("cthreadcallout timer", error)
