# SPDX-License-Identifier: LGPL-2.1-or-later
"""The arrows of an opened drawing's lengths and angles on the side SOLIDWORKS draws them.

SOLIDWORKS keeps no side for them ("Smart"): they stand outside when text and arrows don't fit between the extension
lines (slddrw_dims.exact.arrows says which). FreeCAD has a rule of its own, by the width of the text as this computer
writes it, and FlipArrowheads only turns that round. So the side is looked up on the sheet once a dimension is drawn, and
turned where it is the other one. A sheet is drawn when its window first opens: its dimensions wait here until then.
Switch Mod/FreeWorks/SolidWorksFiles DrawingArrowSides (on)."""
import math
import time

SMART = "Smart"             # SWArrows of a dimension turned here, as the Dimension PropertyManager names it
PICKED = "SWArrowsPicked"   # hidden: the FlipArrowheads set here. Any other value is the user's own (propguard)
RESTYLE_S = 4.0             # this long after opening, text height and font may still change (fcbridge.SETTLE_MS)
_WAIT = {}                  # document name -> [when it was opened, {dimension's name: its record}, the document]


def expect(doc, layout):
    """Remember what the dimensions of a drawing just opened should look like."""
    from .. import params
    if params().GetBool("DrawingArrowSides", True):
        rest = {d["object"]: d for d in layout.get("dimensions", []) if d.get("object") and "arrows_out" in d}
        _WAIT.pop(doc.Name, None)
        if rest:
            _WAIT[doc.Name] = [time.monotonic(), rest, doc]


def by_user(dim, flipped):
    """Has the user picked this side? flipped: its FlipArrowheads."""
    return (getattr(dim, "SWArrows", "") or SMART) != SMART or bool(flipped) != getattr(dim, PICKED, False)


def _drawn_outside(item, arrow_type, d):
    """Do the two arrows of a drawn dimension stand outside? None when that can't be told."""
    ends = [(c.scenePos(), c.sceneBoundingRect().center()) for c in item.childItems() if c.type() == arrow_type and c.isVisible()]
    if len(ends) != 2:
        return None
    if d.get("corner"):                 # an angle: seen from its corner, is the arrow between the sides?
        x, y, middle = d["corner"][0], d["corner"][1], d["corner"][3]

        def off(p, rez):                # how far from the middle of the angle
            way = math.atan2(-p.y() / rez - y * 1000, p.x() / rez - x * 1000)
            return abs((way - middle + math.pi) % (2 * math.pi) - math.pi)
        from swstyle.drawdimpm import D
        sides = [off(body, D.REZ) > off(tip, D.REZ) for tip, body in ends]
    else:
        (p, a), (q, b) = ends
        ux, uy = q.x() - p.x(), q.y() - p.y()
        sides = [(a.x() - p.x()) * ux + (a.y() - p.y()) * uy < 0, (b.x() - q.x()) * ux + (b.y() - q.y()) * uy > 0]
    return sides[0] if sides[0] == sides[1] else None


def settle(doc):
    """Turn the arrows that are drawn on the wrong side; leave the ones that aren't drawn yet, or the user has set."""
    waiting = _WAIT.get(doc.Name)
    if not waiting:
        return
    opened, rest, whose = waiting
    if whose is not doc:                # closed: this is another document of that name
        _WAIT.pop(doc.Name)
        return
    if doc.HasPendingTransaction or doc.Recomputing:
        return                          # it would become part of the user's step. At the next change of window then
    from swstyle import drawdimpm
    for page in doc.findObjects("TechDraw::DrawPage"):
        view = drawdimpm.D.page_view(page)
        if view is None:
            continue
        for item in view.scene().items():
            if item.type() != drawdimpm.DIM_ITEM or item.data(1) not in rest:
                continue
            dim, d = doc.getObject(item.data(1)), rest[item.data(1)]
            if dim is None or by_user(dim, dim.ViewObject.FlipArrowheads):
                rest.pop(item.data(1))
                continue
            now = _drawn_outside(item, drawdimpm.ARROW_ITEM, d)
            if now is not None and now != d["arrows_out"]:
                if "SWArrows" not in dim.PropertiesList:        # (without it Document Properties turns them back)
                    dim.addProperty("App::PropertyString", "SWArrows", "FreeCAD", "arrows outside / inside / smart")
                    dim.SWArrows = SMART
                if PICKED not in dim.PropertiesList:
                    dim.addProperty("App::PropertyBool", PICKED, "FreeCAD", "the side the opened file wants", hidden=True)
                turned = not dim.ViewObject.FlipArrowheads
                setattr(dim, PICKED, turned)
                dim.ViewObject.FlipArrowheads = turned
            if time.monotonic() - opened > RESTYLE_S:
                rest.pop(item.data(1))
    if not rest:
        _WAIT.pop(doc.Name, None)
