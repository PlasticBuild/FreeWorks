# SPDX-License-Identifier: LGPL-2.1-or-later
"""The cutting line of a section view and the circle of a detail view, on the view they were taken from, for a drawing opened
without its part files. TechDraw draws both only for its own section and detail views, which need the model; a view of stored
lines (storedlines.py) is a plain one.

The line and the circle are TechDraw leader lines of the parent view without arrowheads: they move with it and can only be
picked on the line itself. Each arrow with its letter is a small symbol beyond the view. Sizes as in SOLIDWORKS's PDFs, in mm:
ANSI: a line of 0.35 between the stored ends, arrows of 12.7 from the ends the way you look, the letter beyond the head.
ISO: a thin line with thick ends, arrows that end on the line, the letter beside the arrow's tail.
"""
import math

from . import annshow

ARROW, HEAD, HALF, THICK, THIN = 12.7, 6.35, 1.02, 0.35, 0.18
LETTER_ON, LETTER_SIDE, BEYOND = 2.7, 3.75, 1.59        # from the head (ANSI), beside the shaft (ISO); a thick end past the arrow
USUAL, FONT, CAPITAL = 0.0035, 4.66, 3.05       # osifont of this size has capitals as high as SOLIDWORKS's 3.5 mm text
FILLED, NONE, CONTINUOUS, CHAIN = 0, 7, "Continuous", "DashDotDot"
ROUND = 48


def _sheet(parent, p):
    k = parent["scale"]
    return tuple((c + k * q) * 1000 for c, q in zip(parent["position"], p))


def _way(p, q):
    long = math.hypot(q[0] - p[0], q[1] - p[1])
    return (q[0] - p[0]) / long, (q[1] - p[1]) / long


def _look(v, parent):
    """The way a section looks (into the sheet of the section view), seen in its parent view."""
    d, x = parent["direction"], parent["x_direction"]
    y = (d[1] * x[2] - d[2] * x[1], d[2] * x[0] - d[0] * x[2], d[0] * x[1] - d[1] * x[0])
    return tuple(-sum(a * b for a, b in zip(axis, v["direction"])) for axis in (x, y))


def _end(at, out, look, letter, iso, big):
    """One arrow with its letter. at: the end of the line, out: along the line away from it, look: across the line, big: the
    letter's size, 1 for 3.5 mm."""
    svg = annshow._Svg()

    def p(along, across):
        return at[0] + out[0] * along + look[0] * across, at[1] + out[1] * along + look[1] * across
    tail, tip = (-ARROW, 0.0) if iso else (0.0, ARROW)
    svg.line(p(0, tail), p(0, tip - HEAD / 2), THICK)
    svg.fill([p(0, tip), p(HALF, tip - HEAD), p(-HALF, tip - HEAD)])
    if iso:
        svg.line(p(BEYOND, 0), p(BEYOND - ARROW, 0), THICK)
    more = (big - 1) * CAPITAL / 2
    x, y = p(LETTER_SIDE + more, tail + 1.6) if iso else p(0, tip + LETTER_ON + more)
    svg.text((x, y - big * CAPITAL / 2), letter, size=big * FONT)
    return svg


def _line(doc, page, view, points, label, style, width):
    """A leader line of the view through sheet points, without arrowheads."""
    import FreeCAD as App
    line = doc.addObject("TechDraw::DrawLeaderLine", "CutLine")
    line.Label = label
    page.addView(line)
    line.LeaderParent = view
    line.Scalable = False
    line.AutoHorizontal = False
    x, y = points[0]
    k = float(view.Scale) or 1.0                        # (TechDraw multiplies the place of a leader line by the view's scale)
    line.X, line.Y = (x - view.X.Value) / k, (y - view.Y.Value) / k
    line.WayPoints = [App.Vector(a - x, y - b, 0) for a, b in points]
    line.StartSymbol = line.EndSymbol = NONE
    vo = getattr(line, "ViewObject", None)
    if vo is not None:
        vo.LineWidth, vo.LineStyle, vo.Color = width, style, (0.0, 0.0, 0.0)
    return line


def _symbol(doc, page, view, svg, label):
    text, centre = svg.write()
    sym = doc.addObject("TechDraw::DrawViewSymbol", "Symbol")
    sym.Label = label
    sym.Symbol = text
    page.addView(sym)
    sym.X, sym.Y = centre
    annshow._follow_view(sym, view)
    return sym


def show(doc, page, v, parent, view, standard, big=1.0):
    """{name: its place on the parent view} of the objects made for the section or detail view v on its parent (its layout and
    its FreeCAD view). big: the letters' size, 1 for 3.5 mm."""
    cut, circle, made = v.get("section"), v.get("detail"), []
    if cut and len(cut.get("points") or ()) == 2:
        path = [_sheet(parent, p) for p in cut.get("path") or cut["points"]]
        across = _look(v, parent)
        ways = [_way(path[1], path[0]), _way(path[-2], path[-1])]         # out of the line at each end
        sides = [-out[1] * across[0] + out[0] * across[1] for out in ways]
        if max(map(abs, sides)) < 0.1:                  # not a cut across this view
            return {}
        # the section looks across the one piece it is drawn for; going along the line, every piece is looked at from one side
        turn = 1 if (sides[0] if abs(sides[0]) >= abs(sides[1]) else -sides[1]) > 0 else -1
        iso, letter = standard != "ANSI", cut.get("letter") or ""
        name = "Section line %s-%s" % (letter, letter)
        made.append(_line(doc, page, view, path, name, CHAIN, THIN if iso else THICK))
        made += [_symbol(doc, page, view, _end(at, (x, y), (-y * t, x * t), letter, iso, big), name)
                 for at, (x, y), t in ((path[0], ways[0], turn), (path[-1], ways[1], -turn))]
    elif circle and circle.get("radius"):
        (x, y), r = _sheet(parent, circle["anchor"]), circle["radius"] * parent["scale"] * 1000
        made.append(_line(doc, page, view, [(x + r * math.cos(math.tau * i / ROUND), y + r * math.sin(math.tau * i / ROUND))
                                            for i in range(ROUND + 1)], "Detail circle %s" % circle.get("letter"), CONTINUOUS, THIN))
        svg = annshow._Svg()
        svg.text((x + r + 1.5 + 1.5 * big, y - big * CAPITAL / 2), circle.get("letter") or "", size=big * FONT)
        if svg.items:
            made.append(_symbol(doc, page, view, svg, made[0].Label))
    return {o.Name: _place(o, view) for o in made}


def _place(obj, view):
    """Where one of these objects stands, seen from its view's middle: a leader line is kept so, with its points, a symbol by
    the sheet."""
    x, y = float(obj.X), float(obj.Y)
    if obj.TypeId == "TechDraw::DrawLeaderLine":
        return [x, y] + [c for p in obj.WayPoints for c in (p.x, p.y)]
    return [x - float(view.X), y - float(view.Y)]


def refusals(doc, layout):
    """Plain sentences for a section line or a circle that was deleted or moved: a .slddrw keeps it as it was."""
    out, named = [], {v["name"]: v for v in layout.get("views", [])}
    for v in layout.get("views", []):
        made, on = v.get("cut_objects") or {}, doc.getObject((named.get(v.get("parent")) or {}).get("object") or "")
        if on is None or not made or doc.getObject(v.get("object") or "") is None:
            continue                                    # a deleted view is told by the view
        now = [doc.getObject(n) for n in made]
        places = [] if None in now else [(_place(o, on), at) for o, at in zip(now, made.values())]
        what = "deleted" if None in now else "moved" if any(
            len(new) != len(at) or any(abs(p - q) > 1e-3 for p, q in zip(new, at)) for new, at in places) else ""
        if what:
            out.append("the section line or circle of view %s was %s (not saved yet)" % (v["name"], what))
    return out
