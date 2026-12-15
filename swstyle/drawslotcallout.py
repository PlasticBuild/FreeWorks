# SPDX-License-Identifier: LGPL-2.1-or-later
"""SolidWorks: a hole callout on a slot.

In SolidWorks the Hole Callout tool takes a slot: click a slot's end arc (or one of its straight sides) and the
callout gives the slot's size, "width X length" (the length end to end, over both caps) with THRU or its depth,
"2X" in front when the view has more slots of that size. Here a click on a slot's end arc gave that arc's
diameter ("⌀6.00 THRU"), as if it were a round hole, and a click on its straight side found no hole.

On:
- a Hole Callout (the tool, Insert Hole Callout in a note, Auto Insert's callouts and the callout variables'
  <HOLE-TEXT>) on a slot's end arc gives "width X length" for a straight slot, "width X R path radius, sweep°"
  for an arc slot (as the Hole Table's slot rows: drawholeslots), then " THRU" or " ↧ depth" read from the
  model at the cap (left out with Document Properties' Show hole depth off), at the callout's precision, with
  "nX " in front when Count is on and the view has n slots of that size and depth;
- the Hole Callout tool also takes a click on a straight slot's straight side (the callout goes on its end arc);
- a placed slot callout follows the slot as a hole's does (refresh_hole_callouts), unless typed over.
A round hole's callout is made exactly as before.

Off by default until the PC check passes: Preferences parameter "SlotHoleCallout" (Mod/FreeWorks/Drawings) =
True, read live (off: as before). install() (drawannot calls it when it loads) wraps drawannot.callout_text and
HoleCalloutPanel.sheet_click.
"""

import math

import FreeCAD as App

PARAM_GROUP = "User parameter:BaseApp/Preferences/Mod/FreeWorks/Drawings"
PARAM = "SlotHoleCallout"
TOL = 1e-4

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


def _near(p, q):
    return math.hypot(p.x - q.x, p.y - q.y) < TOL


def slot_at(DA, HS, view, centre, radius):
    """(slot, all slots) when the circle centre, radius is an end cap of one of the view's slots, else None."""
    every = HS.slots(DA, view)
    for s in every:
        if abs(s[1][1] / 2.0 - radius) < TOL and any(_near(c, centre) for c in s[2]):
            return s, every
    return None


def size_of(key, digits, factor=1.):
    from . import drawholeslots
    return drawholeslots.size_text(key + ("",), digits, factor)


def slot_text(DA, HS, view, centre, radius, digits=2, count=False):
    """The callout text of the slot whose end cap is the circle centre, radius; None when it is not a slot's."""
    hit = slot_at(DA, HS, view, centre, radius)
    if hit is None:
        return None
    s, every = hit
    measurements = DA.HoleMeasurements(view)
    depth = HS.depth_key(measurements, s[2][0], radius)
    text = size_of(s[1], digits, DA._drawing_factor(view.Document)) + HS.depth_text(DA, view, depth, digits)
    if count:
        same = sum(1 for o in every if o[1] == s[1] and HS.depth_key(measurements, o[2][0], radius) == depth)
        if same > 1:
            text = "%dX %s" % (same, text)
    return text


def side_slot(DA, view, g, tol):
    """(cap edge index, cap centre, radius) of the straight slot one of whose straight sides is at geometry point g
    (within tol), else None."""
    from . import drawholeslots as HS
    best = None
    for pair in DA.round_edges(view)["slots"]:
        (i1, c1, r), (_i2, c2, _r2) = pair
        a, b = App.Vector(c1.x, c1.y, 0), App.Vector(c2.x, c2.y, 0)
        if not HS._line_along(DA, view, a, b, r):
            continue
        d = b - a
        n = d.Length
        if n < 1e-9:
            continue
        t = ((g[0] - a.x) * d.x + (g[1] - a.y) * d.y) / (n * n)
        if t < 0.0 or t > 1.0:
            continue
        off = abs((g[0] - a.x) * d.y - (g[1] - a.y) * d.x) / n
        dist = abs(off - r)
        if dist <= tol and (best is None or dist < best[0]):
            best = (dist, (i1, c1, r))
    return best[1] if best else None


def install(DA):
    if getattr(DA, "_fw_slot_callout", False):
        return
    from . import drawholeslots as HS
    text0 = DA.callout_text

    def callout_text(view, centre, radius, digits=2, count=False, _text0=text0, *, use_slots=False):
        if use_slots or enabled():
            try:
                t = slot_text(DA, HS, view, centre, radius, digits, count)
                if t:
                    return t
            except Exception as error:
                _fw_log("drawslotcallout text", error)
        return _text0(view, centre, radius, digits, count)
    DA.callout_text = callout_text

    P = DA.HoleCalloutPanel
    click0 = P.sheet_click

    def sheet_click(self, p, _click0=click0):
        if enabled() and getattr(self, "hole", None) is None:
            try:
                view, hit = DA.circle_under(self.page, p, 2.0)
                if view is not None and hit is None:
                    k = DA.DV.view_scale(view) or 1.0
                    cap = side_slot(DA, view, DA.DV.to_geometry(view, p), 2.0 / k)
                    if cap is not None:
                        self.hole = (view, cap)
                        self.say("Click where the callout goes.")
                        return True
            except Exception as error:
                _fw_log("drawslotcallout click", error)
        return _click0(self, p)
    P.sheet_click = sheet_click
    DA._fw_slot_callout = True
