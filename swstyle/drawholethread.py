# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a hole callout on a plain hole with a cosmetic thread calls out the thread too.

In SolidWorks a Hole Callout on a hole that has a cosmetic thread (a drilled hole, an Extruded Cut, a Revolve:
anything not made by the Hole Wizard) shows the thread under the drill line: "⌀5.00 ↧ 15.00" then
"M6x1.0 - 6H ↧ 12.00", and the thread follows when the cosmetic thread's size or depth changes. Hole Wizard holes
already have their own thread line. Here a plain hole's callout read the model's cylinder only: a tapped hole
made as a cut plus a cosmetic thread was called out as a plain drill ("⌀5.00 THRU"), the <THREAD> callout
variable stayed empty, and holes with and without the thread were counted as the same hole ("4X").

On, a callout on a plain hole (the end-on circle, and a hole seen from the side in a section) looks for an
internal cosmetic thread on the same axis line and radius in the model and adds its line: size, " - " and class
(6H for metric, the thread's own class or 2B for inch), then THRU (Through) or "↧ depth" (the depth leaves with
Document Properties' Show hole depth off, as the drill's does). <THREAD> then has the thread's size, and the
"nX" count tells threaded from plain holes. When a cosmetic thread is changed, its holes' placed callouts are
looked at again (refresh_hole_callouts; a callout typed over stays as typed).

Off by default until the PC check passes: Preferences parameter "HoleCalloutCosmeticThread"
(Mod/FreeWorks/Drawings) = True, read live. install() (drawannot calls it when it loads) wraps drawannot.hole_text,
SideHole.text and refresh_hole_callouts.
"""

import json

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "HoleCalloutCosmeticThread"
RADIUS_TOL = 1e-4
AXIS_TOL = 1e-3

_FW_SEEN = set()
_SIGS = {}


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


def _threads(DA, view):
    """[(object, thread info)] of the internal cosmetic threads of the view's model."""
    out = []
    for o in DA._model_objects(view):
        info = getattr(o, "ThreadInfo", "") if "ThreadInfo" in getattr(o, "PropertiesList", ()) else ""
        if not info:
            continue
        try:
            t = json.loads(info)
        except ValueError:
            continue
        if t.get("internal"):
            out.append((o, t))
    return out


def find(DA, view, point, axis, radius):
    """The internal cosmetic thread on the axis line through point (model space), on a hole of radius."""
    V = App.Vector
    a = V(axis)
    if a.Length < 1e-12:
        return None
    a.normalize()
    for o, t in _threads(DA, view):
        try:
            c, d = V(*t["centre"]), V(*t["direction"])
            if d.Length < 1e-12 or abs(float(t["radius"]) - radius) > RADIUS_TOL:
                continue
            d.normalize()
            if abs(abs(d.dot(a)) - 1) > 1e-6:
                continue
            off = (c - point) - a * (c - point).dot(a)
            if off.Length < AXIS_TOL:
                return o, t
        except Exception as error:
            _fw_log("drawholethread match", error)
    return None


def line_of(o, t):
    """The thread's callout line, as the Hole Wizard's: "M6x1.0 - 6H ↧ 12.00" / "... THRU"."""
    std = str(getattr(o, "Standard", "") or "")
    if std == "None":
        name = "⌀%.2f" % (2.0 * float(t.get("other", 0.0)))
        cls = ""
    else:
        name = str(getattr(o, "Size", "") or "").strip()
        cls = str(getattr(o, "ThreadClass", "") or "").strip()
        if std == "ANSI Inch":
            cls = cls or "2B"
        elif not cls:
            cls = "6H"
    text = name + (" - " + cls if cls else "")
    if str(getattr(o, "EndCondition", "")) == "Through":
        return text + " THRU"
    return text + " ↧ %.2f" % float(t.get("length", 0.0))


def _depth_shown(DA, view):
    try:
        return bool(DA._doc_row(view.Document, "Hole Callout", "Show hole depth", True))
    except Exception:
        return True


def add_thread(DA, view, text, point, axis, radius):
    """text with the thread line under it (when the hole has a cosmetic thread and no thread line yet)."""
    hit = find(DA, view, point, axis, radius)
    if hit is None:
        return text
    line = line_of(*hit)
    if not _depth_shown(DA, view):
        line = DA._no_depth(line)
    head = line.split(" ")[0]
    if head and head in text:
        return text                                  # a thread already called out
    return text + "\n" + line.replace("%", "%%")


def sig(DA, doc):
    """What the doc's cosmetic threads look like (a change re-reads the placed callouts)."""
    out = []
    for o in doc.Objects:
        if "ThreadInfo" in getattr(o, "PropertiesList", ()):
            out.append((o.Name, getattr(o, "ThreadInfo", ""), str(getattr(o, "Size", "")),
                        str(getattr(o, "ThreadClass", "")), str(getattr(o, "EndCondition", "")),
                        str(getattr(o, "Standard", ""))))
    return tuple(out)


def install(DA):
    if getattr(DA, "_fw_hole_thread", False):
        return
    text0 = DA.hole_text

    def hole_text(view, centre, radius, digits=None, _text0=text0, *, measurements=None):
        text = _text0(view, centre, radius, digits, measurements=measurements)
        if not enabled() or not text or DA.wizard_callout(view, centre, radius):
            return text
        try:
            from . import drawings as D, drawviews as DV
            d, x, y = D.view_frame(view)
            c3 = DV.model_centre(view) + x * centre.x + y * centre.y
            return add_thread(DA, view, text, c3, d, radius)
        except Exception as error:
            _fw_log("drawholethread hole_text", error)
            return text
    DA.hole_text = hole_text
    S = DA.SideHole
    side0 = S.text

    def text(self, digits=2, view=None, _side0=side0):
        out = _side0(self, digits, view)
        if not enabled() or view is None or not out or self.wizard_text(view):
            return out
        try:
            s = self.face.Surface
            return add_thread(DA, view, out, s.Center, s.Axis, self.radius)
        except Exception as error:
            _fw_log("drawholethread side", error)
            return out
    S.text = text
    refresh0 = DA.refresh_hole_callouts

    def refresh_hole_callouts(doc, _refresh0=refresh0):
        if enabled():
            try:
                docs = {doc.Name: doc}
                for o in doc.Objects:                 # the drawing's views show other documents' parts
                    for s in getattr(o, "Source", []) or []:
                        docs[s.Document.Name] = s.Document
                now = tuple(sig(DA, d) for _n, d in sorted(docs.items()))
                if _SIGS.get(doc.Name) != now:
                    if doc.Name in _SIGS:
                        for key in [k for k in DA._CALLOUT_SIG if k[0] == doc.Name]:
                            DA._CALLOUT_SIG.pop(key, None)       # looked at again on this pass
                    _SIGS[doc.Name] = now
            except Exception as error:
                _fw_log("drawholethread refresh", error)
        return _refresh0(doc)
    DA.refresh_hole_callouts = refresh_hole_callouts
    DA._fw_hole_thread = True
