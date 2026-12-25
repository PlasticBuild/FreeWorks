# SPDX-License-Identifier: LGPL-2.1-or-later
"""What a walked drawing (mfc.renumber) says about its sheets, views, notes and sheet format.

reader.py finds these by their strings and measured distances; that fits the drawings it was measured on, but a drawing
from daily work holds a sheet format, section views of assemblies, notes with formatted text and views placed another way.
Here every value comes from the object that owns it. Lengths are metres on the sheet, origin at the lower left corner.
"""
import re
import math
import struct
from collections import Counter

from . import resync, sheetart
from .annshow import GTOL_CODES, GTOL_SYMBOLS
from .mfc import grammar_real, walker

CSTRING = b"\xff\xfe\xff"
VIEWS = {"moAbsoluteView": "model", "moUnfoldedView": "projected", "moAuxiliaryView": "projected", "moDetailView": "detail",
         "moSectionAssemView": "section", "moSectionPartView": "section", "moOverlayView": "alternate"}
STANDARDS = {"moISO_c": "ISO", "moANSI_c": "ANSI", "moDIN_c": "DIN", "moJIS_c": "JIS", "moBSI_c": "BSI", "moGOST_c": "GOST",
             "moGB_c": "GB"}
LABELS = ("moSectionViewLabel_c", "moDetailViewLabel_c", "moDisplayAssocNote_c")
SHEETS = ("moDrSheet", "moDrTemplate")
# the notes of a sheet metal part's bends and fixed face, and the tags of a hole table
TAGS = ("moDisplayBendNote_c", "moDisplayFlatPatternNote_c", "moDisplayHoleTableNote_c")
SHOWN_PARTS = (*SHEETS, *VIEWS, "moDetailFolder_c", "moDisplayNote_c", *LABELS, *TAGS, *grammar_real.DISPLAY_TABLES)
FIRST_ANGLE = 4                 # bit of the sheet's settings: 1 in all 30 First angle drawings, 0 in all 25 Third angle ones
CENTRE, LEFT, RIGHT = 1, 0, 2   # a note's justification
BREAK_BLOCK = 214               # what a pair of break lines ends with: its places


def cstring(data, p):
    """(text, end) of the CString at p."""
    if data[p:p + 3] != CSTRING:
        raise ValueError("no text at %d" % p)
    n, p = data[p + 3], p + 4
    if n == 0xFF:
        n, p = struct.unpack_from("<H", data, p)[0], p + 2
    return data[p:p + 2 * n].decode("utf-16-le", "replace"), p + 2 * n


def walk(data, start=36):
    """(walk, None) of a Definition stream, or (the walk up to where it stopped, the error). For reading only: edits use
    renumber.walk, which refuses the drawings they were never tested on. A drawing with something in it that is not known
    yet is read on after that (resync.py); ``left_out`` of the walk says what was passed over."""
    r, exc = _walk(data, start)
    if exc is not None and not resync.sheets_read(r):
        r, exc = resync.walk(data, start)
    return r, exc


def _walk(data, start):
    r = walker.Reader(data, grammar_real.G)
    r.left_out = {}
    r.p, r.s24, r.bo_ends = start, 4, {}
    try:
        r.ptr()
        if r.p != len(data):
            raise walker.WalkError("stream not fully walked (%d of %d)" % (r.p, len(data)))
    except (walker.WalkError, ValueError, KeyError, IndexError, struct.error, RecursionError) as exc:
        return r, exc
    return r, None


class Walked:
    """The objects of a walk as a tree. The walk may have stopped part-way: only finished objects are used."""

    def __init__(self, r):
        self.r, self.d = r, r.d
        self.parent, self.children, self.at, self.name = {}, {}, {}, {}
        stack = []
        for at, name, i in r.trace:
            while stack and r.ends.get(stack[-1], 1 << 60) <= at:
                stack.pop()
            self.parent[i] = stack[-1] if stack else None
            self.children.setdefault(self.parent[i], []).append(i)
            self.at[i], self.name[i] = at, name
            stack.append(i)
        self.marks = {}
        for key, at, i in r.notes:
            self.marks.setdefault((i, key), []).append(at)

    def done(self, i):
        return i in self.r.ends and i not in self.r.left_out

    def body(self, i):
        at = self.at[i]
        return at + 6 + len(self.name[i]) if self.d[at:at + 2] == b"\xff\xff" else at + 2

    def of(self, *names):
        return [i for _at, n, i in self.r.trace if n in names]

    def child(self, i, *names):
        return next((c for c in self.children.get(i, ()) if self.name[c] in names), None)

    def under(self, i, *names):
        """The finished objects of these classes written inside i, in file order."""
        out, todo = [], list(reversed(self.children.get(i, ())))
        while todo:
            c = todo.pop()
            if self.name[c] in names and self.done(c):
                out.append(c)
            todo.extend(reversed(self.children.get(c, ())))
        return out

    def owner(self, i, *names):
        i = self.parent.get(i)
        while i is not None and self.name[i] not in names:
            i = self.parent.get(i)
        return i

    def mark(self, i, key):
        return self.marks.get((i, key), [None])[0]

    def target(self, at):
        """The object the pointer at ``at`` refers to (None: NULL, or an object written there)."""
        tag = struct.unpack_from("<H", self.d, at)[0]
        if tag == 0x7FFF:
            return struct.unpack_from("<I", self.d, at + 2)[0]
        return tag if tag and tag < 0x7FFF else None

    def title(self, i):
        c = self.child(i, "moNodeName_c")
        return cstring(self.d, self.body(c))[0] if c is not None else None

    def f64(self, at, n):
        return struct.unpack_from("<%dd" % n, self.d, at)


def _matrix(w, at):
    """(rotation rows, origin, scale) of a stored transform."""
    if w.d[at]:
        v = w.f64(at + 1, 13)
        return v[:9], v[9:12], v[12]
    v = w.f64(at + 1, 4)
    return (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0), v[:3], v[3]


def _turn(w, at, x, y):
    """(cos, sin) a view was turned by after it was made: its own sketch keeps the axes it had before (the second of the
    three transforms)."""
    at += 105 if w.d[at] else 33
    if not w.d[at]:                                     # one byte between, then the second
        rot = _matrix(w, at + 1)[0]
        u = (rot[0], rot[3], rot[6])
        c, s = (sum(a * b for a, b in zip(u, axis)) for axis in (x, y))
        if abs(c * c + s * s - 1) < 1e-6:
            return c, s
    return 1.0, 0.0


def _view(w, i):
    d = w.d
    frame, matrix = w.mark(i, "view_frame"), w.mark(i, "view_matrix")
    x, y, _z, num, den = w.f64(frame + 65, 5)
    rot, origin, scale = _matrix(w, matrix)
    v = {"object": i, "record": w.body(w.child(i, "moNodeName_c")), "name": w.title(i), "cls": w.name[i],
         "kind": VIEWS[w.name[i]], "position": (x, y), "outline": w.f64(frame + 1, 4), "ratio": (num, den),
         "scale": scale, "origin": origin, "x_direction": (rot[0], rot[3], rot[6]), "direction": (rot[2], rot[5], rot[8]),
         "y_direction": (rot[1], rot[4], rot[7]), "orientation": None, "parent": None, "letter": None}
    v["turn"] = _turn(w, matrix, v["x_direction"], v["y_direction"])
    v["breaks"], v["break_gap"] = _breaks(w, i, v)
    if w.mark(i, "view_orientation") is not None:
        v["orientation"] = cstring(d, w.mark(i, "view_orientation"))[0]
    v["style"] = _display_style(d, w.mark(i, "view_style"))
    v["tangent"] = _tangent(d, w.mark(i, "view_tangent"))
    v["hidden"] = w.mark(i, "view_hidden") is not None
    if w.mark(i, "view_parent") is not None:
        p = w.target(w.mark(i, "view_parent"))
        v["parent"] = p if w.name.get(p) in VIEWS else None
    for lb in w.under(i, *LABELS):
        texts = _label_texts(w, lb)
        if texts:
            v["letter"], v["label"] = texts[1], texts
    return v


def _tangent(d, at):
    """How a view shows the edges where faces run into each other smoothly: "visible", "hidden", "fonted" (in their own line
    style), or None."""
    return None if at is None else {0: "visible", 1: "fonted", 2: "hidden"}.get(d[at] & 3)


def _breaks(w, i, v):
    """A broken view's breaks, [(across x or y: 0 or 1, from, to)], and the gap between its pieces, all in sheet metres from the
    middle of the unbroken view; ([], None) for a view without. The gap follows from the size of the broken view."""
    out, whole = [], 0.0
    for b in w.of("moBreakLine_c"):
        if w.owner(b, *VIEWS) != i or not w.done(b):
            continue
        at = w.r.ends[b] - BREAK_BLOCK
        part, a, z = w.f64(at + 5, 2), w.f64(at + 21, 3), w.f64(at + 45, 3)       # each line as a share of half the model box
        ends = w.f64(at + 70, 12)
        n = 0 if abs(ends[0] - ends[3]) < abs(ends[1] - ends[4]) else 1
        if a[n] < z[n] and part[0] * part[1]:
            out.append((n, a[n], z[n]))
            whole = 2 * a[n] / part[0]
    if not out or len({n for n, _a, _z in out}) > 1:                # (broken both ways: not seen yet, shown whole)
        return [], None
    n = out[0][0]
    box = w.f64(w.mark(i, "view_frame") + 33, 4)
    gap = (box[n + 2] - box[n] - whole + sum(z - a for _n, a, z in out)) / len(out)
    return (sorted(out), gap) if 0 <= gap < 0.1 else ([], None)


def broken(v, point):
    """Where a point of the unbroken view (sheet metres) stands when the view is broken. A point inside a break is put on the
    edge next to it."""
    if not v.get("breaks"):
        return point
    n, gap = v["breaks"][0][0], v["break_gap"]
    p, middle = list(point), v["position"][n]
    u, gone = p[n] - middle, 0.0
    for _n, a, z in v["breaks"]:
        gone += (z - a - gap) / 2 * (1 if u < (a + z) / 2 else -1)
        if a < u < z:
            p[n] += (a if u < (a + z) / 2 else z) - u
    p[n] += gone
    return tuple(p)


def _display_style(d, at):
    """The view's display style (viewprops.STYLE_NAMES), or None. The byte after the style says whether a shaded view
    shows its edges."""
    if at is None or d[at] > 3:
        return None
    return ("wireframe", "hlv", "hlr", "shaded_edges" if d[at + 2] else "shaded")[d[at]]


def _label_texts(w, i):
    """[name, letter, scale word, scale] of a view label ("SECTION", "A-A", "SCALE", "1 : 1")."""
    out, p = [], w.r.ends[i]
    note = w.child(i, "moCompNote_c")
    p = w.r.ends.get(note) if note is not None else None
    if p is None:
        return None
    try:
        p += 6 if struct.unpack_from("<H", w.d, p)[0] == 0x7FFF else 2      # its view
        _template, p = cstring(w.d, p)
        p += 4
        for _ in range(4):
            t, p = cstring(w.d, p)
            out.append(t)
    except (ValueError, struct.error):
        return None
    return out


def _text(w, i):
    """[[(text, x, width)...], ...]: the lines of a text list, each a list of runs, with each line's (width, height, ascent,
    letter height). Fields and symbols show their value."""
    lines, boxes = [], []
    arr = w.child(i, "suObArray")               # (NULL or a reference when the list is empty)
    for c in w.children.get(arr if arr is not None else i, ()):
        n, b = w.name[c], w.body(c)
        if n == "moTextDataLineHead_c":
            h, wd, asc = struct.unpack_from("<3f", w.d, b + 8)
            lines.append([])
            boxes.append([wd, h, asc, 0.0])
            continue
        if n == "moTextDataFont_c" or not lines:
            continue
        if n == "moTextDataChar_c":
            lines[-1].append(chr(struct.unpack_from("<H", w.d, b + 36)[0]))
        elif n in ("moTextDataSymbol_c",):
            library, p = cstring(w.d, b + 36)
            code = "%s-%s" % (library, cstring(w.d, p)[0])
            lines[-1].append(SYMBOLS.get(code, ""))         # (one that is not known here is left out)
        else:                                       # a field: two texts, the second one its value
            _t, p = cstring(w.d, b + 40)
            lines[-1].append(cstring(w.d, p)[0])
        boxes[-1][3] = max(boxes[-1][3], struct.unpack_from("<f", w.d, b + 8)[0])
    return [_joined(x) for x in lines], [tuple(x) for x in boxes]


def _joined(runs):
    """One text of a line's runs. A character beyond U+FFFF (an emoji, a rare Chinese one) is stored as two halves, one
    object each; a half left alone closes FreeCAD when it is given to a note."""
    return "".join(runs).encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


SYMBOLS = {"MOD-DIAM": "\u2300", "MOD-PM": "\u00b1", "MOD-DEG": "\u00b0", "MOD-CL": "\u2104", "MOD-SDIAM": "S\u2300",
           "HOLE-SPOT": "\u2334", "HOLE-SINK": "\u2335", "HOLE-DEPTH": "\u21a7", "HOLE-SQUARE": "\u25a1",
           "MOD-MMC": "\u24c2", "MOD-LMC": "\u24c1", "MOD-FMC": "\u24c8", "MOD-TANP": "\u24c9", "MOD-FREES": "\u24bb",
           **{"IGTOL-" + name: GTOL_SYMBOLS[number] for name, number in GTOL_CODES.items()}}
_CODE = re.compile(r"<([A-Z][A-Z0-9]*-[A-Z0-9-]+)>")
_FONT_TAG = re.compile(r"<FONT\s+([^>]*)>", re.I)


def shown_text(text):
    """A text with the signs its codes (<MOD-DIAM>) stand for; one that is not known here is left out."""
    return _CODE.sub(lambda m: SYMBOLS.get(m.group(1), ""), re.sub(r"</?(?:FONT|PARA|STACK)\b[^>]*>", "", text.replace("<OVER>", "/")))


def unknown_code(text):
    """Whether a text has a code that shown_text() leaves out."""
    return any(code not in SYMBOLS for code in _CODE.findall(text or ""))


SWITCHED_OFF = 2        # of the number at the end of an item's name: hidden with Hide (seen on balloons and a parts list)


def _switched_off(w, i):
    c = w.child(i, "moNodeName_c")
    return c is not None and w.done(c) and bool(struct.unpack_from("<H", w.d, w.r.ends[c] - 4)[0] & SWITCHED_OFF)


NO_LEADER, UNDERLINE = 1, 10


def _leaders(w, i):
    """The leaders of a note or balloon: {"leaders": [(x, y on the sheet, whether it ends on a face: in a dot, not an arrow)],
    "bent": with a level piece at the text, "underline": it runs on below the text}."""
    ends = [c for c in w.children.get(i, ()) if w.name.get(c) == "moAttachPointData_c"]
    out = {"leaders": [], "bent": False, "underline": False}
    if ends:
        off, bent = struct.unpack_from("<2H", w.d, w.r.ends[ends[-1]])
        style, = struct.unpack_from("<I", w.d, w.r.ends[ends[-1]] + 38)
        out.update(bent=bent == 1, underline=style == UNDERLINE)
        for p in w.children[i] if off == 0 else ():
            if w.name.get(p) == "moParametricPoint_c" and any(c in w.name for c in w.children.get(p, ())) \
                    or w.name.get(p) == "moSketchAttachPoint_c":
                x, y = w.f64(w.body(p) + 24, 2)
                if math.isfinite(x + y) and max(abs(x), abs(y)) < 100:
                    out["leaders"].append((x, y, w.child(p, "moGeneralSurfRef_w") is not None))
    return out


def _on_face(w, i):
    return any(w.child(p, "moGeneralSurfRef_w") is not None for p in w.children.get(i, ()) if w.name.get(p) == "moParametricPoint_c")


def _stacked(w, i):
    """One more balloon of a stack: the first one has the list of them and the only leader."""
    at = w.child(i, "moStackedNoteData_c")
    return at is not None and w.child(at, "moStackedNoteMasterData_c") is None


TEXT_FLAGS, INVISIBLE = 75, 4        # before a text's end: an invisible field of a block (an AutoCAD attribute)
TEXT_COLOUR = 62


def _note(w, i):
    g = w.child(i, "moGenericText_c")
    if g is None or not w.done(g):
        return None
    b = w.body(g)
    raw, p = cstring(w.d, b)
    x, y = w.f64(p, 2)
    lst = w.child(g, "moGenTextDataList_c")
    lines, boxes = _text(w, lst) if lst is not None else ([], [])
    fmt = w.child(g, "utCharFormat_c")
    q = w.r.ends[fmt] if fmt is not None else p + 28 + 2                    # after the character format, or its NULL
    label = w.owner(i, *LABELS) is not None
    n = {"record": p if label else b, "raw": raw, "text": "\n".join(lines), "position": (x, y), "lines": lines, "boxes": boxes,
         "just": struct.unpack_from("<I", w.d, q)[0], "width": max([x[0] for x in boxes] or [0.0]),
         "height": sum(x[1] for x in boxes), "font": None, "em": None, "colour": None, "format": w.owner(i, "moDrTemplate"),
         "sheet": w.owner(i, "moDrSheet"), "view": w.owner(i, *VIEWS), "label": label, "tag": w.owner(i, *TAGS) is not None,
         "hidden": _switched_off(w, i) or bool(w.d[w.r.ends[g] - TEXT_FLAGS] & INVISIBLE), "stacked": _stacked(w, i),
         **_leaders(w, i)}
    colour = struct.unpack_from("<I", w.d, w.r.ends[g] - TEXT_COLOUR)[0]
    if colour not in (0, 0xFFFFFFFF):                   # (black, or none of its own)
        n["colour"] = (colour & 255, colour >> 8 & 255, colour >> 16 & 255)
    if fmt is not None:
        n["font"], z = cstring(w.d, w.body(fmt))
        size = w.f64(z, 1)[0]
        if 0 < size < 1:
            n["em"] = size * 4 / 3
    for tag in _FONT_TAG.findall(raw):
        for key, val in re.findall(r"(\w+)=(\"[^\"]*\"|\S+)", tag):
            val = val.strip('"')
            if key.lower() == "color" and re.fullmatch(r"0x[0-9a-fA-F]{1,8}", val):
                c = int(val, 16)
                n["colour"] = (c & 255, c >> 8 & 255, c >> 16 & 255)
            elif key.lower() == "size" and re.fullmatch(r"[\d.]+PTS", val, re.I):
                n["em"] = float(val[:-3]) * .0254 / 72
    if not n["em"] and boxes:
        n["em"] = 1.014 * max(x[3] or x[1] for x in boxes)      # letters are 4.175 high in a 4.233 mm (12 point) font
    return n


def place(note):
    """The middle of a note's text: its stored point is on the text's upper edge, at the left end, the middle or the right
    end."""
    (x, y), wd = note["position"], note["width"]
    x += {LEFT: wd / 2, RIGHT: -wd / 2}.get(note["just"], 0.0)
    return x, y - note["height"] / 2


WIDTHS = (.13, .18, .35, .5, .7, 1.0, 1.4, 2.0)     # mm: the line thicknesses of the Line Format toolbar, by index
CUSTOM_WIDTH = 10


HIDDEN, SHOWN, CONSTRUCTION = 1, 4, 8          # bits of a sketch entity's first number


CENTRE_LINE = (0xFFFFFFFF, 4, 0)


def _line_format(w, at):
    """(width in mm, colour or None, line style: 0 solid ... 4 centre line) of the sketch entity whose own data starts at
    ``at``."""
    colour, style, width, own = struct.unpack_from("<IHHf", w.d, at - 32)
    if (colour, style, width) == CENTRE_LINE:       # one made with Centerline, or by itself
        return WIDTHS[1], (0, 0, 0), style
    style = style if 0 < style < 7 else 4 if struct.unpack_from("<I", w.d, at)[0] & CONSTRUCTION else 0
    if width != 0xFFFF and width >= len(WIDTHS) and width != CUSTOM_WIDTH:      # (settings that were never filled in)
        return WIDTHS[1], None, style
    mm = own * 1000 if width == CUSTOM_WIDTH and 0 < own < .01 else WIDTHS[width] if width < len(WIDTHS) else WIDTHS[1]
    return mm, None if colour == 0xFFFFFFFF else (colour & 255, colour >> 8 & 255, colour >> 16 & 255), style


def _sketch_lines(w, i, hidden=False):
    """[((x, y), (x, y), width in mm, colour or None, style)] of the lines shown in a sketch. (Not the copies of the model's
    edges a sketch keeps for its dimensions and relations: SOLIDWORKS doesn't draw them, nor keep them up to date.)
    ``hidden``: those that are not shown too."""
    pts, copies = [w.f64(at + 29, 2) for at in w.marks.get((i, "sketch_point"), ())], w.marks.get((i, "sketch_reference"), ())
    out = []
    for at in w.marks.get((i, "sketch_line"), ()):
        if at in copies or not hidden and struct.unpack_from("<I", w.d, at)[0] & (SHOWN | HIDDEN) != SHOWN:
            continue
        a, b = struct.unpack_from("<2H", w.d, at + 27)
        if a < len(pts) and b < len(pts):
            out.append((pts[a], pts[b], *_line_format(w, at)))
    return out


def _sketch_arcs(w, i):
    """[(centre, radius, (start, end) in degrees counterclockwise or None for a circle, width, colour, style)] of the arcs shown
    in a sketch."""
    pts, copies = [w.f64(at + 29, 2) for at in w.marks.get((i, "sketch_point"), ())], w.marks.get((i, "sketch_reference"), ())
    out = []
    for at in w.marks.get((i, "sketch_arc"), ()):
        if at in copies or struct.unpack_from("<I", w.d, at)[0] & (SHOWN | HIDDEN) != SHOWN:
            continue
        a, b = struct.unpack_from("<2H", w.d, at + 27)
        way, c = struct.unpack_from("<iH", w.d, at + 43)
        if max(a, b, c) >= len(pts):
            continue
        one, two = [math.degrees(math.atan2(pts[k][1] - pts[c][1], pts[k][0] - pts[c][0])) for k in (a, b)]
        if way < 0:
            one, two = two, one
        out.append((pts[c], math.dist(pts[a], pts[c]), None if a == b else (one, two if two > one else two + 360.0),
                    *_line_format(w, at)))
    return out


def _cross_lines(lines):
    """Whether a sketch holds nothing but the crosses of centre marks (drawn as centre marks already)."""
    def near(x):
        return round(x * 1e6 + .3137)       # (+ .3137: a multiple of 1/16 inch is not halfway between two numbers)
    alike = Counter((near((p[0] + q[0]) / 2), near((p[1] + q[1]) / 2), near(math.dist(p, q))) for p, q, *_ in lines)
    return all(n % 2 == 0 for n in alike.values())


MARK_HALF, MARK_GAP = .00125, .0025     # a centre mark on the sheet: half its small cross, the gap around it
MARK_LOOKS = ((WIDTHS[1], (0, 0, 0), 0), (WIDTHS[0], (0, 0, 0), 4))     # the cross, the lines beyond the gap


def _same_spot(p, q):
    return abs(p[0] - q[0]) + abs(p[1] - q[1]) < 1e-6


def _middle(e):
    """The middle of a line (point, point, look) or arc (centre, radius, span, look)."""
    if len(e) == 5:
        return (e[0][0] + e[1][0]) / 2, (e[0][1] + e[1][1]) / 2
    t = math.radians(sum(e[2]) / 2) if e[2] else 0.0
    return e[0][0] + e[1] * math.cos(t), e[0][1] + e[1] * math.sin(t)


def _ends(e):
    if len(e) == 5:
        return e[:2]
    return [(e[0][0] + e[1] * math.cos(math.radians(t)), e[0][1] + e[1] * math.sin(math.radians(t))) for t in e[2]]


def _marks_of(lines, arcs, spots):
    """Takes the lines and arcs that belong to centre marks at these points out of a sketch's: [(line or arc, whether it runs
    through a mark's centre)]. In a pattern or a slot, others join the marks. A mark's line is often there twice."""
    could = [e for e in lines + arcs if tuple(e[-3:]) == (WIDTHS[1], None, 0) and (len(e) == 5 or e[2])]
    through = [e for e in could if any(_same_spot(_middle(e), s) for s in spots)]
    tips = [p for e in through for p in _ends(e)]
    between = [e for e in could if e not in through and all(any(_same_spot(p, t) for t in tips) for p in _ends(e))]
    out = []
    for e in through + between:
        if not any(len(e) == len(o) and all(any(_same_spot(p, q) for q in _ends(o)) for p in _ends(e))
                   and _same_spot(_middle(e), _middle(o)) for o, _c in out):
            out.append((e, e in through))
    for e in through + between:
        (lines if len(e) == 5 else arcs).remove(e)
    return out


def _left_marks(lines, arcs):
    """The centres of the crosses in a sketch that no centre mark has: what is left of deleted marks, which SOLIDWORKS doesn't
    draw. A cross is two equally long lines, or a line and an arc, square to each other at their middles."""
    could = [(_middle(e), *_run(e)) for e in lines + arcs if tuple(e[-3:]) == (WIDTHS[1], None, 0) and (len(e) == 5 or e[2])]
    return [m for k, (m, (ux, uy), size) in enumerate(could)
            if size and any(abs(size - other) < 1e-6 and _same_spot(m, n) and abs(ux * vx + uy * vy) < 1e-3
                            for n, (vx, vy), other in could[k + 1:])]


def _run(e):
    """(direction at the middle, length) of a line or an arc."""
    if len(e) == 5:
        (ax, ay), (bx, by) = e[:2]
        size = math.dist(e[0], e[1])
        return ((bx - ax) / size, (by - ay) / size) if size else (0.0, 0.0), size
    _c, r, (one, two), *_ = e
    mid = math.radians((one + two) / 2)
    return (-math.sin(mid), math.cos(mid)), r * math.radians(two - one)


def _mark_pieces(e, centred):
    """A centre mark's line or arc (on the sheet) as SOLIDWORKS draws it: the small cross's part, a gap, the rest."""
    cross, beyond = MARK_LOOKS
    line = len(e) == 5
    if not centred:
        return [(*e[:-3], *beyond)]
    if line:
        (ax, ay), (bx, by) = e[:2]
        half, x, y = math.dist(e[0], e[1]) / 2, (ax + bx) / 2, (ay + by) / 2
        ux, uy = (bx - ax) / (2 * half), (by - ay) / (2 * half)

        def piece(a, b, look):
            return (x + ux * a, y + uy * a), (x + ux * b, y + uy * b), *look
    else:
        c, r, (one, two), *_ = e
        half, mid = r * math.radians(two - one) / 2, (one + two) / 2

        def piece(a, b, look):
            return c, r, (mid + math.degrees(a / r), mid + math.degrees(b / r)), *look
    if half < MARK_HALF:
        return [piece(-half, half, cross)]
    out, start = [piece(-MARK_HALF, MARK_HALF, cross)], MARK_HALF + MARK_GAP
    if half > start:
        out += [piece(-half, -start, beyond), piece(start, half, beyond)]
    return out


def _drawn(w, i, view):
    """What is drawn by hand in a view and its centre marks, in sheet metres: {"lines": [(p, q, width, colour, style)], "arcs":
    [(centre, radius, (start, end) or None, width, colour, style)], "marks": the names of the centre marks in it}."""
    out = {"lines": [], "arcs": [], "marks": []}
    spots = {m: [w.f64(at, 2) for n in w.under(m, "moDisplayCmarkNode_c") for at in w.marks.get((n, "cmark_node"), ())]
             for m in w.under(i, "moCenterMarkSym_c") if w.owner(m, *VIEWS) == i} if view["kind"] != "detail" else {}
    (cx, cy), k = view["position"], view["scale"] or 1.0

    def sheet(p):
        x, y = _in_view(p, view, flat)
        return cx + k * x, cy + k * y

    turned = math.degrees(math.atan2(view["turn"][1], view["turn"][0]))
    for sk in w.under(i, "sgSketch"):
        if w.owner(sk, "moSection_c", "moSectionLine_c", "moDrSectionLine_c", *VIEWS) != i or not w.done(sk):
            continue
        lines, arcs, points = _sketch_lines(w, sk), _sketch_arcs(w, sk), [p for s in spots.values() for p in s]
        middles = [_middle(e) for e in _sketch_lines(w, sk, True)]
        out["marks"] += [w.title(m) for m, own in spots.items() if any(_same_spot(q, p) for q in middles for p in own)]
        flat = False
        for e, centred in _marks_of(lines, arcs, points):
            e = (sheet(e[0]), sheet(e[1]), *e[2:]) if len(e) == 5 else \
                (sheet(e[0]), e[1] * k, (e[2][0] + turned, e[2][1] + turned), *e[3:])
            out["lines" if len(e) == 5 else "arcs"] += _mark_pieces(e, centred)
        _marks_of(lines, arcs, _left_marks(lines, arcs))
        if not arcs and _cross_lines(lines):        # (nothing else, or what is left of deleted marks)
            continue
        ends = [p for ln in lines for p in ln[:2]] or [a[0] for a in arcs]
        flat = 2 * sum(_on_the_sheet(p, view) for p in ends) > len(ends)
        out["lines"] += [(sheet(p), sheet(q), *look) for p, q, *look in lines]
        out["lines"] += [(sheet(p), sheet(q), *look) for p, q, *look in sheetart.hatches(w, sk)]
        for c, r, span, *look in arcs:
            if span and not flat:
                span = (span[0] + turned, span[1] + turned)
            out["arcs"].append((sheet(c), r * (1.0 if flat else k), span, *look))
    return out


def _in_view(point, view, on_sheet=None):
    """A point of a view's own sketch in model metres from the view's centre. SOLIDWORKS stores it so (along the axes the
    view had before it was turned), or (a sketch made while the sheet was active) in sheet metres."""
    (x, y), (cx, cy), k = point, view["position"], view["scale"] or 1.0
    if _on_the_sheet(point, view) if on_sheet is None else on_sheet:
        return (x - cx) / k, (y - cy) / k
    c, s = view["turn"]
    return x * c - y * s, x * s + y * c


def _on_the_sheet(point, view):
    (x, y), (cx, cy), k = point, view["position"], view["scale"] or 1.0
    return (x - cx) ** 2 + (y - cy) ** 2 < (x * x + y * y) * k * k


def _cut_line(w, i, view):
    """{letter, view, points}: a section's cutting line (its longest straight piece) on its parent view."""
    pieces = [(v[:2], v[3:5]) for v in (w.f64(w.body(m), 6) for m in w.children.get(i, ()) if w.name[m] == "sgSegmentMarker")]
    if not pieces:
        return None
    a, b = max(pieces, key=lambda p: (p[0][0] - p[1][0]) ** 2 + (p[0][1] - p[1][1]) ** 2)
    if (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 < 1e-12:
        return None
    mid = ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
    on_sheet = _on_the_sheet(mid, view)
    return {"letter": cstring(w.d, w.mark(i, "section_letter"))[0], "view": view["record"],
            "points": [_in_view(p, view, on_sheet) for p in (a, b)],
            "path": [_in_view(p, view, on_sheet) for p in _chain(pieces)] if len(pieces) > 1 else None}


def _chain(pieces, near=1e-7):
    """The corners of a line of several pieces from end to end; [] if they don't hang together."""
    left, path = list(pieces[1:]), list(pieces[0])

    def same(p, q):
        return abs(p[0] - q[0]) < near and abs(p[1] - q[1]) < near
    while left:
        for p in left:
            a, b = p
            if same(path[-1], a) or same(path[-1], b):
                path.append(b if same(path[-1], a) else a)
            elif same(path[0], a) or same(path[0], b):
                path.insert(0, b if same(path[0], a) else a)
            else:
                continue
            left.remove(p)
            break
        else:
            return []
    return path


def _circle(w, i, view):
    """{letter, view, anchor, radius}: a detail view's circle on its parent view."""
    at = w.mark(i, "circle")
    c, p = w.f64(at, 2), w.f64(at + 24, 2)
    a = _in_view(c, view)
    k = 1.0 / (view["scale"] or 1.0) if _on_the_sheet(c, view) else 1.0
    radius = ((p[0] - c[0]) ** 2 + (p[1] - c[1]) ** 2) ** .5 * k
    return {"letter": cstring(w.d, w.mark(i, "circle_letter"))[0], "view": view["record"], "anchor": a, "radius": radius,
            "on_sheet": _on_the_sheet(c, view)} if radius > 1e-6 else None


def _detail_frame(v, parent, circles):
    """Settle a detail view: its circle, its scale, where the model stands on the sheet, and the circle's middle there. Its
    scale is its own, not times its parent's. Only a circle with its numbers in sheet metres (made by a program, or by an
    older FreeWorks) goes with a scale that is relative to the parent."""
    k = parent["scale"]
    v["detail_ratio"] = v["scale"] / k
    found = []
    for c in circles:
        if c["view"] != v["parent"]:
            continue
        at = [(p - q) / k + a for p, q, a in zip(parent["position"], parent["origin"], c["anchor"])]    # of the model
        if c["on_sheet"]:
            scale, middle = v["scale"] * k, v["position"]
            origin = [p - scale * q for p, q in zip(middle, at)]
        else:
            scale, origin = v["scale"], v["origin"]
            middle = [p + scale * q for p, q in zip(origin, at)]
        if _inside_view(v, middle):
            found.append((c, (*origin[:2], 0.0), scale, tuple(middle)))
    letter = (v["letter"] or "").split("-")[0]
    found = [f for f in found if f[0]["letter"] == letter] or found
    if len(found) == 1:
        (v["circle"], v["origin"], v["scale"], v["middle"]), v["detail_ratio"] = found[0], found[0][2] / parent["scale"]


DIMENSIONS = {"moDisplayDistanceDim_c": "linear", "moDisplayRadialDim_c": "radial", "moDisplayAngularDim_c": "angular",
              "moDisplayChamferDim_c": "chamfer", "moDisplayOrdDim_c": "ordinate"}


def _inside_view(view, p):
    x0, y0, x1, y1 = view["outline"]
    return min(x0, x1) <= p[0] <= max(x0, x1) and min(y0, y1) <= p[1] <= max(y0, y1)


HIDDEN_DIM, DANGLING = 0x10, 0x80       # of the byte 4 = shown, 16 = hidden (dimhide.py); 128 = its edge is gone in the model
WITH_VALUE, IN_BRACKETS = 0x04, 0x80        # of the byte before: a hole callout is all text, a reference dimension has brackets
ORDINATE_ZERO = 55      # from the end of an ordinate dimension back to the reference to its zero
AS_LENGTH = 55          # in a radial dimension's body: bit 1 = "Display As Linear" (only where bit 8 two bytes on is set: files
                        # of about 2004 have bit 1 on diameters drawn the usual way)


def _dimension(w, i, view):
    """A dimension shown in a view: where its object is, its kind, and the four points it measures between, on the sheet (a
    length: its two ends twice; an angle: two points on each side; a radius: its centre). "as_length": a diameter drawn as a
    length ("Display As Linear"). "own": its value and texts, for one that keeps no copy of them with the text shown."""
    d = {"body": w.body(i), "end": w.r.ends[i], "cls": w.name[i], "shape": DIMENSIONS[w.name[i]], "view": view["record"],
         "ends": None}
    if d["cls"] == "moDisplayRadialDim_c":
        d["as_length"] = bool(w.d[d["body"] + AS_LENGTH] & 1 and w.d[d["body"] + AS_LENGTH + 2] & 8)
    if d["cls"] == "moDisplayOrdDim_c":             # those of one row point to its zero, which comes first
        d["row"] = i if w.child(i, "suObList") is not None else w.target(w.r.ends[i] - ORDINATE_ZERO)
    d["hidden"] = bool(w.d[w.mark(i, "dim_shown")] & HIDDEN_DIM)
    d["dangling"] = bool(w.d[w.mark(i, "dim_shown")] & DANGLING)
    look = w.d[w.mark(i, "dim_shown") - 1]
    d["brackets"], d["no_value"] = bool(look & IN_BRACKETS), not look & WITH_VALUE
    at, p, texts = w.mark(i, "dim_values"), w.mark(i, "dim_text"), []
    for _ in range(4):
        text, p = cstring(w.d, p)
        texts.append(text)
    d["own"] = dict(zip(("prefix", "suffix", "above", "below"), texts), value=w.f64(at + 4, 1)[0], text="", offset=at)
    h = next((c for c in w.children.get(i, ()) if w.mark(c, "dim_points") is not None), None)
    if h is None:
        return d
    at = w.mark(h, "dim_points")
    pts = [w.f64(at + 24 * k, 3) for k in range(4)]     # points of the model, or of the sheet with a frame of its own
    model, sheet = [on_sheet(_frame(view), p) for p in pts], [p[:2] for p in pts]
    pts, other = (model, sheet) if w.mark(h, "dim_frame") is None else (sheet, model)
    if view["kind"] == "detail":        # always points of the model
        pts = model
    elif sum(_inside_view(view, p) for p in other) > sum(_inside_view(view, p) for p in pts):  # (a view's own sketch)
        pts = other
    if d["shape"] == "ordinate":        # either kind of points: those that lie as far from the zero as the value says
        far = d["own"]["value"] * view["scale"]
        pts = next((q for q in (sheet, model) if any(abs(abs(q[0][k] - q[2][k]) - far) < 2e-6 for k in (0, 1))), pts)
    if all(abs(c) < 10 for p in pts for c in p):
        d["ends"] = pts
        # some lengths of one edge have their points along the view's own axes instead; the view's lines tell (exact.find)
        x, y, k = *view["origin"][:2], view["scale"]
        own = [(x + k * p[0], y + k * p[1]) for p in (w.f64(at + 24 * n, 3) for n in range(4))]
        if d["shape"] == "linear" and view["kind"] != "detail" and sum(_inside_view(view, p) for p in own) == 4 \
                and any(abs(a - b) > 1e-6 for p, q in zip(own, pts) for a, b in zip(p, q)):
            d["other_ends"] = own
    return d


TABLE_KINDS = {"moBomGTable_c": "bom", "moRevisionTable_c": "revision", "moBendGTable_c": "bend", "moHoleGTable_c": "hole",
               "moWeldmentGTable_c": "cutlist"}


def _lengths(w, items):
    """[(object, length)] of a table's columns or rows that show: a hidden one has bit 1 of the number after its length."""
    return [(c, w.f64(w.body(c), 1)[0]) for c in items if not struct.unpack_from("<I", w.d, w.body(c) + 8)[0] & 1]


def _cells(w, table, columns, rows):
    """{(row, column): its text as _note gives it, with its weight} of the cells that show; None for one without a text."""
    cells = {}
    col = {c: k for k, (c, _n) in enumerate(columns)}
    row = {c: k for k, (c, _n) in enumerate(rows)}
    for g in w.under(table, *grammar_real.TABLE_GRIDS):
        at, ref = w.body(g) + 14, []
        for _ in range(2):
            ref.append(w.target(at))
            at += 6 if w.d[at:at + 2] == b"\xff\x7f" else 2
        if ref[0] not in col or ref[1] not in row:
            continue
        c = w.child(g, "moCellContent_c")
        n = _note(w, c) if c is not None and w.done(c) else None
        if n is not None:
            fmt = w.child(w.child(c, "moGenericText_c"), "utCharFormat_c")
            n["bold"] = fmt is not None and struct.unpack_from("<I", w.d, w.r.ends[fmt] - 4)[0] >= 600
        cells[row[ref[1]], col[ref[0]]] = n
    return cells


def _covered(n):
    """A cell under a merged one keeps an empty text without a place."""
    return n is None or not n["text"].strip() and n["position"] == (0.0, 0.0)


def _merged(cells, widths, heights):
    """[(row, column, last row, last column, text)]: every cell that shows, over the cells it covers."""
    out, taken = [], set()
    for (r, c), n in sorted(cells.items()):
        if (r, c) in taken or _covered(n):
            continue
        r1, c1 = r, c
        while c1 + 1 < len(widths) and (r, c1 + 1) not in taken and _covered(cells.get((r, c1 + 1))):
            c1 += 1
        while r1 + 1 < len(heights) and all((r1 + 1, k) not in taken and _covered(cells.get((r1 + 1, k)))
                                            for k in range(c, c1 + 1)):
            r1 += 1
        taken.update((i, k) for i in range(r, r1 + 1) for k in range(c, c1 + 1))
        out.append((r, c, r1, c1, n))
    return out


def _table(w, i):
    """A table as SOLIDWORKS shows it: its rows and columns with their sizes, its cells and its upper left corner (sheet metres).
    Its own point is one of its four corners, and the file doesn't say which one in a way known here: the texts' places do."""
    grid = w.child(i, *TABLE_KINDS)
    if grid is None:
        return None
    parts = w.children.get(grid, ())
    columns = _lengths(w, [c for c in parts if w.name[c] in grammar_real.TABLE_COLUMNS and w.done(c)])
    rows = _lengths(w, [c for c in parts if w.name[c] in grammar_real.TABLE_ROWS and w.done(c)])
    widths, heights = [n for _c, n in columns], [n for _c, n in rows]
    if not widths or not heights or not all(1e-4 < n < 5 for n in widths + heights):
        return None
    cells = _merged(_cells(w, grid, columns, rows), widths, heights)
    lefts, tops = [], []
    for r, c, r1, c1, n in cells:
        wide, high = sum(widths[c:c1 + 1]), sum(heights[r:r1 + 1])
        x, y = n["position"]
        lefts.append(x - sum(widths[:c]) - {0: 0, 2: wide}.get(n["just"], wide / 2))
        tops.append(y + sum(heights[:r]) + max(0.0, (high - n["height"]) / 2))
    if not lefts:
        return None
    x, y = sorted(lefts)[len(lefts) // 2], sorted(tops)[len(tops) // 2]
    if sum(abs(a - x) > .003 for a in lefts) * 5 > len(lefts) or sum(abs(a - y) > .003 for a in tops) * 5 > len(tops):
        return None                                 # (the texts don't lie in these rows and columns: not understood)
    wide, high = sum(widths), sum(heights)
    ax, ay = w.f64(w.at[i] - 28, 2)
    x = min((ax, ax - wide, x), key=lambda v: abs(v - x) + (.002 if v == x else 0))
    y = min((ay, ay + high, y), key=lambda v: abs(v - y) + (.002 if v == y else 0))
    return {"name": w.title(i), "kind": TABLE_KINDS[w.name[grid]], "record": w.at[i], "hidden": _switched_off(w, i), "anchor": (ax, ay), "corner": (x, y),
            "widths": widths, "heights": heights, "sheet": w.owner(i, "moDrSheet"),
            "cells": [{"row": r, "column": c, "last_row": r1, "last_column": c1, "text": n["text"], "just": n["just"],
                       "font": n["font"], "em": n["em"], "bold": n["bold"], "height": n["height"], "position": n["position"]}
                      for r, c, r1, c1, n in cells]}


def _sheet(w, i):
    at = w.mark(i, "sheet_setup")
    num, den, _c, h, wd = struct.unpack_from("<2d2s2d", w.d, at + 68)
    return {"object": i, "name": w.title(i), "record": w.body(w.child(i, "moNodeName_c")), "size": (wd, h),
            "scale_ratio": (num, den), "first_angle": bool(struct.unpack_from("<I", w.d, at + 32)[0] & FIRST_ANGLE),
            "format": None}


FONT_NAME = re.compile(rb"\xff\xfe\xff([\x03-\x20])(?=(?:[ -~]\x00){3})")
ARROW_AT = (72, 68)     # behind a font: height, width and length of an arrow in metres (68: before SOLIDWORKS 2024)


def _look(w):
    """{"text": height of the dimensions' text, "arrow": (height, width, length)} in metres, from the document's settings. They
    follow the relations and begin with the font of the dimensions; those of the document itself are the last ones."""
    for i in reversed(w.of("moRelMgr_c")):
        for m in FONT_NAME.finditer(w.d, w.body(i), w.r.ends[i]):
            at = m.end() + 2 * m[1][0]
            size, points, unit = *struct.unpack_from("<di", w.d, at), w.f64(at + 24, 1)[0]
            if size == -1.0 and 0 < points < 200:       # (12 points are 3.175 mm: a font is a third higher than its letters)
                size = points * .0254 / 72 * 3 / 4
            if unit != 0.001 or not 5e-4 < size < 0.1:
                continue
            arrow = next((a for a in (w.f64(at + k, 3) for k in ARROW_AT) if 1e-4 < a[0] < a[1] <= a[2] < 0.1), None)
            return {"text": size, **({"arrow": arrow} if arrow else {})}
    return {}


def read(r):
    """{standard, complete, sheets, views, notes, …} of a walk. complete: it got past the last sheet and passed over nothing
    that shows on the way; "passed" and "read" are the parts of the stream for known()."""
    w = Walked(r)
    passed = [(at, r.ends[i], name) for i, name in r.left_out.items() for at in (r.objects[i][1],)]
    out = {"walk": r, "complete": resync.sheets_read(r) and all(resync.NOT_SHOWN.match(name) for _a, _b, name in passed),
           "passed": passed, "read": [(w.at[i], r.ends[i]) for i in w.of(*SHOWN_PARTS) if w.done(i)], "begun": {},
           "sheets": [], "views": [], "notes": [], "cuts": [], "circles": [], "dims": [], "tables": [], "balloons": {}, "marks": {},
           "no_table": 0, "pictured": [],
           "standard": next((STANDARDS[w.name[i]] for i in w.of(*STANDARDS)), None), "look": _look(w)}
    index = {}
    for i in w.of("moDrSheet"):
        if w.mark(i, "sheet_setup") is None:            # the walk stopped in it: its sheet format may be there already
            s = {"name": w.title(i), "format": None, "record": w.at[i], "size": None}
            out["begun"][s["name"]] = s
        else:
            s = _sheet(w, i)
            s["art"] = sheetart.of_sheet(w, i)
            out["sheets"].append(s)
        index[i] = s
        f = w.child(i, "moDrTemplate")
        if f is not None and w.done(f):
            s["size"] = s["size"] or w.f64(w.mark(f, "sheet_setup") + 86, 2)[::-1]      # (a format has its paper's size)
            s["format"] = {"lines": [ln for sk in w.under(f, "sgSketch") for ln in _sketch_lines(w, sk)], "notes": []}
    views = {}
    for i in w.of(*VIEWS):
        if w.done(i) and w.owner(i, "moDrSheet") is not None and w.mark(i, "view_frame") is not None:
            v = views[i] = _view(w, i)
            v["sheet"] = w.title(w.owner(i, "moDrSheet"))
            v["drawn"] = _drawn(w, i, v)
            v["pictures"] = sheetart.of_view(w, i, v)
            out["views"].append(v)
    for v in out["views"]:
        parent = views.get(w.owner(v["object"], *VIEWS) if v["kind"] == "alternate" else v["parent"])
        v["parent"] = parent["record"] if parent else None
        if v["kind"] == "detail":                       # its frame is local: the outline's middle is where it stands
            x0, y0, x1, y1 = v["outline"]
            v["position"] = (x0 + x1) / 2, (y0 + y1) / 2
    for name, key, fn in (("moDrSectionLine_c", "cuts", _cut_line), ("moDetailCircle_c", "circles", _circle)):
        for i in w.of(name):
            host = views.get(w.owner(i, *VIEWS))
            got = fn(w, i, host) if host and w.done(i) else None
            if got:
                out[key].append(got)
    by = {v["record"]: v for v in out["views"]}
    for v in out["views"]:
        if v["kind"] == "detail" and v["parent"] in by:
            _detail_frame(v, by[v["parent"]], out["circles"])
    for i in w.of(*DIMENSIONS):
        host = views.get(w.owner(i, *VIEWS))
        if w.done(i) and w.child(i, *sheetart.PIECES) is not None:
            out["pictured"].append(w.at[i])
            continue
        # (a section's own depth settings and the places of a hole table's holes are dimension objects too, shown nowhere)
        if host and w.done(i) and w.owner(i, "moEndSpec_c", "moSectionAssem_c", "moSectionPart_c", "moHoleTableData_c") is None:
            out["dims"].append(_dimension(w, i, host))
    for i in w.of("moNoteData_c"):
        if not w.done(i) or w.owner(i, "moDisplayNote_c", *LABELS, *TAGS) is None:
            continue
        n = _note(w, i)
        if n is None:
            continue
        s = index.get(n["sheet"])
        if n["format"] is not None:
            if s and s["format"]:
                s["format"]["notes"].append(n)
            continue
        n["sheet"] = s["name"] if s else None
        n["view"] = views[n["view"]]["record"] if n["view"] in views else None
        out["notes"].append(n)
    for i in w.of("moBalloonNoteData_c"):               # by where its name ends (annotations.balloons)
        name, n = w.child(i, "moNodeName_c"), _note(w, i) if w.done(i) else None
        if name is not None and n is not None:
            out["balloons"][cstring(w.d, w.body(name))[1]] = {
                "text_at": n["record"], "hidden": n["hidden"], "stacked": n["stacked"], "on_face": any(p[2] for p in n["leaders"])}
    for i in w.of("moGtolData_c", "moSFSymbol_c", "moDatumTag_c"):      # by where its name begins (annotations.symbols)
        if w.done(i) and w.child(i, "moNodeName_c") is not None:
            out["marks"][w.body(w.child(i, "moNodeName_c"))] = {"hidden": _switched_off(w, i), "on_face": _on_face(w, i)}
    for i in w.of("moAnnotationTable_c"):
        t = _table(w, i) if w.done(i) else None
        if t is not None:
            t["sheet"] = index[t["sheet"]]["name"] if t["sheet"] in index else None
            out["tables"].append(t)
        else:
            out["no_table"] += 1
    return out


def layout(data):
    """read() of a Definition stream; None when nothing of it could be used."""
    try:
        out = read(walk(data)[0])
    except Exception:           # an unknown layout: the older reading is all there is
        return None
    return out if out["sheets"] or out["views"] else None


def unread(seen, at, sheets):
    """A note found by its text at this place of the stream is not one of notes() or of a sheet format, and its sheet is
    known: it is in a part that was passed over, or after the place where the walk stopped in the last of the sheets."""
    for a, b, name in seen["passed"]:
        if a <= at < b:
            return not re.search("Table|Bom", name)     # (what a table's cells say are not notes)
    if at >= seen["walk"].p:
        return len(seen["sheets"]) + len(seen["begun"]) == sheets and bool(seen["begun"])
    return not any(a <= at < b for a, b in seen["read"])


def _near(a, b, tol):
    return a is not None and b is not None and all(abs(p - q) <= tol for p, q in zip(a, b))


def agrees(rec, v, turned=False):
    """The older reading of a view says the same as the walk (``turned``: but for a turn on the sheet, read by viewrot)."""
    return bool(rec.get("exact") and rec.get("scale") and _near(rec["position"], v["position"], 1e-7)
                and abs(rec["scale"] - v["scale"]) <= 1e-7 * v["scale"] and _near(rec["direction"], v["direction"], 1e-3)
                and (turned or _near(rec["x_direction"], v["x_direction"], 1e-3))
                and (rec["kind"] == v["kind"] or {rec["kind"], v["kind"]} == {"model", "projected"})
                and (rec["kind"] not in ("detail", "section") or rec.get(rec["kind"])))


def _frame(v):
    return v["origin"], v["x_direction"], v["y_direction"], v["scale"]


def on_sheet(frame, point):
    """Where a model point (metres) of a view stands on the sheet."""
    origin, x, y, scale = frame
    return tuple(origin[k] + scale * sum(a * b for a, b in zip(axis, point)) for k, axis in enumerate((x, y)))


def match_views(names, views):
    """{name in the searchable XML: view}. The views of one sheet keep their names, but a section or detail view is called
    "Section View A-A" there and "Drawing View6" in its object; its letter tells which it is."""
    out, left = {}, [v for v in views if not v["name"].startswith("*")]

    def take(name, pick):
        if name not in out and pick is not None:
            out[name] = pick
            left.remove(pick)

    for name in names:
        take(name, next((v for v in left if v["name"] == name), None))
    for name in names:
        words = name.replace("(", " ").split()
        take(name, next((v for v in left if v["letter"] and v["letter"] in words and v["kind"] in ("section", "detail")), None))
    for name in names:
        kind = name.split()[0].lower() if name.split() else ""
        take(name, next((v for v in left if v["kind"] == kind), None))
    for name in [n for n in names if n not in out]:
        rest = [v for v in left if v["kind"] in ("section", "detail", "alternate")]
        take(name, rest[0] if rest else None)
    return out


def sheet_setup(seen, sheets):
    """Each sheet's size, scale, projection, sheet format and record."""
    by_name = {s["name"]: s for s in seen["sheets"]}
    for s in sheets:
        t = by_name.get(s["name"])
        if t is None:
            t = seen["begun"].get(s["name"])
            if t:
                s.update(record=t["record"], format=t["format"], size=t["size"])
            continue
        s.update(size=t["size"], record=t["record"], first_angle=t["first_angle"], format=t["format"], art=t["art"])
        if all(t["scale_ratio"]):
            s.update(scale_ratio=t["scale_ratio"], scale=t["scale_ratio"][0] / t["scale_ratio"][1])


def correct(seen, sheets, records, measured):
    """Put what the walk says in the older reading's view records. Returns the names of the views it settled. ``measured``:
    a drawing with the layouts our edits were tested on; its views keep the older reading where it is sure."""
    settled = set()
    names = {}
    pairs = []
    for s in sheets:
        recs = [r for r in records if r["sheet"] == s["name"]]
        got = match_views([r["name"] for r in recs], [v for v in seen["views"] if v["sheet"] == s["name"]])
        for r in recs:
            if r["name"] in got:
                pairs.append((r, got[r["name"]]))
                names[got[r["name"]]["record"]] = r["name"]
    for rec, v in pairs:
        settled.add(rec["name"])
        if not measured and (v["kind"] != "detail" or v.get("middle")):
            rec["frame"] = _frame(v)
            rec["drawn"], rec["pictures"] = v["drawn"], v["pictures"]
            if v.get("middle"):
                rec["middle"] = v["middle"]
        if not measured:
            rec["hidden"] = v["hidden"]
            if v["style"]:
                rec["style"] = v["style"]
            if v["breaks"]:
                rec.update(breaks=v["breaks"], break_gap=v["break_gap"])
        if v["tangent"] and (not measured or v["tangent"] != "visible"):
            rec["tangent"] = v["tangent"]
        letter = (v["letter"] or "").split("-")[0]
        cut = next((c for c in seen["cuts"] if c["view"] == v["parent"] and c["letter"] == letter), None) \
            if v["kind"] == "section" else None
        if agrees(rec, v, measured):
            if cut and cut["path"] is not None and rec.get("section"):
                rec["section"]["path"] = cut["path"]
            continue
        rec.update({k: v[k] for k in ("record", "cls", "kind", "position", "scale", "direction", "x_direction", "outline")},
                   internal_name=v["name"], orientation=v["orientation"], exact=True, by="walk",
                   parent=names.get(v["parent"]))
        rec.pop("section", None), rec.pop("detail", None)
        if cut:
            rec["section"] = {k: cut[k] for k in ("letter", "points", "path") if cut[k] is not None}
        elif v["kind"] == "detail":
            rec["detail_ratio"] = v.get("detail_ratio")
            if v.get("circle"):
                rec["detail"] = {**{k: v["circle"][k] for k in ("letter", "anchor", "radius")}, "ratio": v["detail_ratio"]}
    return settled


def dimensions(seen, names):
    """The dimensions as slddrw_dims.dims wants them; ``names``: view record -> view name."""
    return [dict(d, view=names[d["view"]]) for d in seen["dims"] if d["view"] in names]


def notes(seen, names):
    """The sheet's and views' own notes as reader.py lists them; ``names``: view record -> view name."""
    return [{"text": n["text"], "position": n["position"], "record": n["record"], "sheet": n["sheet"], "exact": True,
             "place": place(n), "size": (n["width"], n["height"]), "just": n["just"], "font": n["font"], "em": n["em"],
             "colour": n["colour"], "in_view": names.get(n["view"]), **({"view_label": True} if n["label"] else {}),
             **{k: True for k in ("tag", "hidden") if n[k]}, **{k: n[k] for k in ("leaders", "bent", "underline")}}
            for n in seen["notes"] if n["text"].strip()]
