# SPDX-License-Identifier: LGPL-2.1-or-later
"""What is drawn on a sheet itself, and not in a view of a model: lines and arcs, hatched areas, the blocks placed there,
and dimensions that measure nothing, as a drawing made from a DWG has them. A view without a model has them too.

It is shown as part of the sheet, next to the sheet format (sheetformat.svg), and can't be edited in FreeCAD.
"""
import math
import re
import struct

PIECES = ("moDisplLine_c", "moDisplArc_c", "moDisplSolid_c", "moDisplText_c")       # of a dimension that came with a DWG
LEVELS = 8                          # blocks in blocks in blocks
BOX = 2e-6                          # metres: how well a placed block fits the box SOLIDWORKS keeps of it
_STACK = re.compile(r"\\S([^;^#/]*)[\^#/]([^;]*);")        # AutoCAD's two short lines behind a value: \S+0.000^-0.005;


def empty():
    return {"lines": [], "arcs": [], "solids": [], "texts": [], "lost": 0}


def something(art):
    return any(art.get(k) for k in ("lines", "arcs", "solids", "texts"))


def add(art, more):
    for k in art:
        art[k] = art[k] + more[k]


def of_sheet(w, i):
    """What is drawn on sheet object ``i`` itself, in sheet metres (see ``empty``; lost: blocks that could not be placed):
    lines (p, q, width in mm, colour or None, style), arcs (centre, radius, (start, end) or None, width, colour, style), solids
    (points, colour), texts ({at: the middle of their upper edge, text, over and under: two short lines behind it, em, font, colour})."""
    from . import walked
    art, blocks = empty(), None
    for sk in w.under(i, "sgSketch"):
        if w.owner(sk, "moDrTemplate", "moSketchBlockDef_c", "moDrSheet", *walked.VIEWS) != i:
            continue
        blocks = _numbers(w) if blocks is None else blocks
        add(art, _sketch(w, sk, blocks))
    for d in w.under(i, *walked.DIMENSIONS):
        if w.owner(d, "moDrTemplate", "moSketchBlockDef_c", "moDrSheet", *walked.VIEWS) == i:
            add(art, dimension(w, d))
    return art


def of_view(w, i, view):
    """The same of a view's dimensions that came with a DWG; its own lines and arcs are in view["drawn"]."""
    from . import walked
    art, (cx, cy), k = empty(), view["position"], view["scale"] or 1.0
    for d in w.under(i, *walked.DIMENSIONS):
        if w.owner(d, *walked.VIEWS) == i:
            add(art, dimension(w, d))
    return _moved(art, ((k, 0.0), (0.0, k)), (cx, cy))


def leaders(n, arrow=None):
    """The leaders of note ``n`` (reader.py) of a view that is drawn on the sheet. ``arrow``: how wide and how long its head is, and
    its length with the tail (walked._look)."""
    from . import annshow
    art, colour = empty(), n.get("colour") or (0, 0, 0)
    wide, long, _tail = arrow or (0.001, 0.003, 0.006)
    for x, y, _face in n["leaders"]:
        points = [(x, y)] + [(px / 1000, py / 1000) for px, py in annshow.leader_tail(n, (x * 1000, y * 1000))]
        art["lines"] += [(p, q, .18, colour, 0) for p, q in zip(points, points[1:])]
        dx, dy = points[1][0] - x, points[1][1] - y
        far = math.hypot(dx, dy)
        if far > long:
            dx, dy = dx / far, dy / far
            art["solids"].append(([(x, y)] + [(x + dx * long - s * dy * wide / 2, y + dy * long + s * dx * wide / 2)
                                              for s in (1, -1)], colour))
    return art


# ------------------------------------------------------------------ lines, arcs, hatches and blocks of a sketch

def _sketch(w, sk, blocks, level=0):
    from . import walked
    art = empty()
    art["lines"] = walked._sketch_lines(w, sk) + hatches(w, sk)
    art["arcs"] = walked._sketch_arcs(w, sk)
    for b in w.children.get(sk, ()):
        if w.name[b] == "sgBlock" and w.done(b):
            inside = blocks.get(struct.unpack_from("<I", w.d, w.at[b] - 4)[0])
            here = _placed(w, b, _sketch(w, inside, blocks, level + 1)) if inside is not None and level < LEVELS else None
            if here is None:
                art["lost"] += 1
            else:
                add(art, here)
    return art


def hatches(w, sk):
    """The lines of a sketch's hatched areas, as SOLIDWORKS drew them last."""
    from . import walked
    looks, out = w.marks.get((sk, "sketch_hatch"), ()), []
    areas = [c for c in w.children.get(sk, ()) if w.name[c] == "skHatchData_c"]
    if len(looks) != len(areas):                    # (one that refers to another's lines)
        return out
    for at, c in zip(looks, areas):
        if not w.done(c):
            continue
        b, look = w.body(c), walked._line_format(w, at)
        pts = [w.f64(b + 16 + 24 * n, 2) for n in range(struct.unpack_from("<I", w.d, b + 12)[0])]
        out += [(p, q, *look[:2], 0) for p, q in zip(pts[::2], pts[1::2])]
    return out


def _numbers(w):
    """{the number of a placed block: the sketch of the block}."""
    from . import walked
    out = {}
    for i in w.of("moSketchBlockInst_c"):
        name, at = w.child(i, "moNodeName_c"), w.mark(i, "block")
        if name is None or at is None or not w.done(i):
            continue
        block = w.target(at) or next((c for c in w.children[i] if w.at[c] == at), None)
        sketch = w.child(block, "sgSketch") if w.name.get(block) == "moSketchBlockDef_c" else None
        if sketch is not None:
            out[struct.unpack_from("<I", w.d, walked.cstring(w.d, w.body(name))[1] + 8)[0]] = sketch
    return out


def _placed(w, b, art):
    """A block's content where the block is. None: turned in a way that doesn't give the box SOLIDWORKS keeps of it."""
    at = w.mark(b, "placed_block")
    r, move, k = w.f64(at + 72, 9), w.f64(at + 152, 2), w.f64(at + 176, 1)[0]
    turns = [((r[0], r[1]), (r[3], r[4])), ((r[0], r[3]), (r[1], r[4]))]        # its axes by rows, or by columns
    if not 1e-9 < abs(k) < 1e9 or not all(math.isfinite(c) and abs(c) < 1e6 for c in (*r, *move)):
        return None
    (x1, y1), (x0, y0) = w.f64(at + 216, 2), w.f64(at + 240, 2)
    for turn in turns:
        out = _moved(art, tuple(tuple(k * c for c in row) for row in turn), move)
        if r[:2] + r[3:5] == (1.0, 0.0, 0.0, 1.0):
            return out                              # not turned: nothing to choose
        pts = [p for ln in out["lines"] for p in ln[:2]]
        if pts and all(lo - BOX < p[a] < hi + BOX for p in pts for a, lo, hi in ((0, x0, x1), (1, y0, y1))) and (
                out["arcs"] or all(abs(got - want) < BOX for got, want in zip(
                    [f(p[a] for p in pts) for f in (min, max) for a in (0, 1)], (x0, y0, x1, y1)))):
            return out
    return None


def _moved(art, m, move):
    """``art`` turned and scaled by the matrix ``m`` (its rows) and moved."""
    def at(p):
        return tuple(m[a][0] * p[0] + m[a][1] * p[1] + move[a] for a in (0, 1))

    k = math.sqrt(abs(m[0][0] * m[1][1] - m[0][1] * m[1][0]))
    turn, mirrored = math.degrees(math.atan2(m[1][0], m[0][0])), m[0][0] * m[1][1] - m[0][1] * m[1][0] < 0

    def span(s):
        return s and ((turn - s[1], turn - s[0]) if mirrored else (turn + s[0], turn + s[1]))

    return {"lines": [(at(p), at(q), *look) for p, q, *look in art["lines"]],
            "arcs": [(at(c), r * k, span(s), *look) for c, r, s, *look in art["arcs"]],
            "solids": [([at(p) for p in pts], colour) for pts, colour in art["solids"]],
            "texts": [dict(t, at=at(t["at"])) for t in art["texts"]], "lost": art["lost"]}


# ------------------------------------------------------------------ dimensions that came with a DWG

def dimension(w, i):
    """The lines, arrow heads and text of a dimension that came with a DWG, as they were there. (Nothing for one of
    SOLIDWORKS's own.)"""
    from . import walked
    art = empty()
    if w.d[w.mark(i, "dim_shown")] & walked.HIDDEN_DIM:
        return art
    n = struct.unpack_from("<I", w.d, w.body(i) + 21)[0]
    colour = (0, 0, 0) if n == 0xFFFFFFFF else (n & 255, n >> 8 & 255, n >> 16 & 255)
    look = (walked.WIDTHS[1], colour, 0)
    for c in w.children.get(i, ()):
        name = w.name[c]
        if name == "moDisplLine_c":
            v = w.f64(w.mark(c, "drawn_line"), 6)
            art["lines"].append((v[:2], v[3:5], *look))
        elif name == "moDisplArc_c":
            v = w.f64(w.mark(c, "drawn_arc"), 12)
            (x, y), a, b = v[:2], v[6:8], v[9:11]
            one, two = [math.degrees(math.atan2(q[1] - y, q[0] - x)) for q in ((a, b) if v[5] >= 0 else (b, a))]
            art["arcs"].append(((x, y), math.dist((x, y), a), (one, two if two > one else two + 360.0), *look))
        elif name == "moDisplSolid_c":
            at = w.mark(c, "drawn_solid")
            art["solids"].append(([w.f64(at + 4 + 24 * k, 2) for k in range(struct.unpack_from("<I", w.d, at)[0])], colour))
        elif name == "moDisplText_c":
            text, p = walked.cstring(w.d, w.mark(c, "drawn_text"))
            fmt = w.child(c, "utCharFormat_c")
            font, z = walked.cstring(w.d, w.body(fmt)) if fmt is not None else (None, None)
            size = w.f64(z, 1)[0] if fmt is not None else 0
            pair = _STACK.search(text)
            art["texts"].append({"at": w.f64(p, 2), "text": walked.shown_text(_STACK.sub("", text)), "font": font,
                                 "over": pair[1] if pair else "", "under": pair[2] if pair else "",
                                 "em": size * 4 / 3 if 0 < size < 1 else 0.00423, "colour": colour})
    return art
