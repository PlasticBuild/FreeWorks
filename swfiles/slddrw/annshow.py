# SPDX-License-Identifier: LGPL-2.1-or-later
"""Show SOLIDWORKS drawing symbols and tables on a TechDraw page (open side).

Each surface finish symbol, datum tag, geometric tolerance frame, balloon and table read by annotations.py
becomes one TechDraw symbol (an SVG drawn in sheet millimetres) placed on its sheet so that its stored points
land where SOLIDWORKS has them: the symbol / box / frame / balloon position, and the leader's end on the
attach point. TechDraw centres a symbol's SVG on the symbol's X, Y, so every SVG is cut to its own bounding
box and placed at the box centre.

Sizes not stored in the file (text height, frame cell widths, balloon circle) use SOLIDWORKS's ANSI defaults:
text 3.5 mm, balloon "2 characters" circle about 9 mm across.
"""

import math
from xml.sax.saxutils import escape

TEXT_MM = 3.5
BALLOON_R_MM = 4.5
FRAME_H_MM = 7.0
LINE_MM = 0.25
THIN_MM = 0.18
CELL_MM = 1.0           # a table's text beside its cell's side
SIDES = {0: "left", 1: "center", 2: "right"}
NOTE_FONT = "Century Gothic"    # SOLIDWORKS' own, where a table names none

# swGtolGeomCharSymbol_e (SOLIDWORKS swconst 32.5.0.48, read from its type library: log/rebuild/gtol_enum.txt of the
# native-compat lab; 23 POSITION is the code in every captured frame). Glyphs as osifont draws them: all are in the
# osifont of FreeCAD 26.3; FreeCAD 1.1.4's osifont lacks the perpendicular sign (a box there). The open runouts
# (27, 28) and the button / square modifiers (29, 30) have no frame glyph yet: shown as their code, with a warning.
GTOL_SYMBOLS = {
    "12": "",            # swGcsNONE
    "13": "\u232f",      # swGcsSYMMETRY
    "14": "\u23e4",      # swGcsSTRAIGHT
    "15": "\u23e5",      # swGcsFLAT
    "16": "\u25cb",      # swGcsROUND (circularity)
    "17": "\u232d",      # swGcsCYL (cylindricity)
    "18": "\u2312",      # swGcsLINEPROF
    "19": "\u2313",      # swGcsSURFPROF
    "20": "\u2220",      # swGcsANG (angularity)
    "21": "\u27c2",      # swGcsPERP
    "22": "\u2afd",      # swGcsPARALLEL (double solidus: in both osifonts)
    "23": "\u2316",      # swGcsPOSITION
    "24": "\u25ce",      # swGcsCONC
    "25": "\u2197",      # swGcsCIRCRUNOUT
    "26": "\u2330",      # swGcsTOTALRUNOUT
}
# the same characteristics by their names in a text's codes (<IGTOL-PARA>), as older files keep them in frames too
GTOL_CODES = {"SYMMETRY": "13", "STRAIGHT": "14", "FLAT": "15", "CIRC": "16", "CYL": "17", "LPROF": "18", "SPROF": "19",
              "ANGULAR": "20", "PERP": "21", "PARA": "22", "POSI": "23", "CONC": "24", "SRUN": "25", "TRUN": "26"}


def _mm(xy):
    return (xy[0] * 1000.0, xy[1] * 1000.0)


class _Svg:
    """Collects SVG items in sheet millimetres (y up) and writes them in a box of their own (y down)."""

    def __init__(self):
        self.items = []
        self.lo = [1e18, 1e18]
        self.hi = [-1e18, -1e18]

    def _grow(self, x, y):
        self.lo = [min(self.lo[0], x), min(self.lo[1], y)]
        self.hi = [max(self.hi[0], x), max(self.hi[1], y)]

    def line(self, a, b, w=THIN_MM):
        self._grow(*a)
        self._grow(*b)
        self.items.append(("line", a, b, w))

    def rect(self, x0, y0, x1, y1, w=THIN_MM):
        for a, b in (((x0, y0), (x1, y0)), ((x1, y0), (x1, y1)), ((x1, y1), (x0, y1)), ((x0, y1), (x0, y0))):
            self.line(a, b, w)

    def circle(self, c, r, w=THIN_MM):
        self._grow(c[0] - r, c[1] - r)
        self._grow(c[0] + r, c[1] + r)
        self.items.append(("circle", c, r, w))

    def fill(self, points):
        for p in points:
            self._grow(*p)
        self.items.append(("fill", points))

    def text(self, xy, s, anchor="middle", size=TEXT_MM, font="osifont", bold=False):
        if not s:
            return
        width = 0.6 * size * len(s)
        x0 = xy[0] - (width / 2 if anchor == "middle" else width if anchor == "end" else 0)
        self._grow(x0, xy[1])
        self._grow(x0 + width, xy[1] + size)
        self.items.append(("text", xy, s, anchor, size, font, bold))

    def write(self, pad=0.5):
        """(the SVG, the middle of its box). The box is whole millimetres wide and high: FreeCAD rounds the size of any other and
        stretches the picture to that, 5% and more in a small one."""
        x0, y0 = self.lo[0] - pad, self.lo[1] - pad
        w, h = (math.ceil(b + pad - a - 1e-6) for a, b in ((x0, self.hi[0]), (y0, self.hi[1])))
        x1, y1 = x0 + w, y0 + h

        def X(x):
            return "%.4f" % (x - x0)

        def Y(y):
            return "%.4f" % (y1 - y)

        out = ['<svg xmlns="http://www.w3.org/2000/svg" width="%.4fmm" height="%.4fmm" viewBox="0 0 %.4f %.4f">'
               % (w, h, w, h)]
        for it in self.items:
            if it[0] == "line":
                _, a, b, lw = it
                out.append('<line x1="%s" y1="%s" x2="%s" y2="%s" stroke="#000" stroke-width="%.3f" '
                           'stroke-linecap="round"/>' % (X(a[0]), Y(a[1]), X(b[0]), Y(b[1]), lw))
            elif it[0] == "circle":
                _, c, r, lw = it
                out.append('<circle cx="%s" cy="%s" r="%.4f" fill="none" stroke="#000" stroke-width="%.3f"/>'
                           % (X(c[0]), Y(c[1]), r, lw))
            elif it[0] == "fill":
                out.append('<polygon points="%s" fill="#000"/>' % " ".join("%s,%s" % (X(p[0]), Y(p[1])) for p in it[1]))
            else:
                _, xy, s, anchor, size, font, bold = it
                out.append('<text x="%s" y="%s" font-family="%s" font-size="%.3f"%s text-anchor="%s" '
                           'fill="#000">%s</text>' % (X(xy[0]), Y(xy[1]), escape(font, {'"': "&quot;"}), size,
                                                      ' font-weight="bold"' if bold else "", anchor, escape(s)))
        out.append("</svg>")
        return _letters("\n".join(out)), ((x0 + x1) / 2, (y0 + y1) / 2)


def _letters(text):
    """The picture with its letters at their very size: Qt drops the decimals of a font-size."""
    try:
        from swstyle import symbolbox
    except ImportError:
        return text
    return symbolbox.letters(text)


def _arrow(svg, tip, frm, size=2.5):
    """A filled-looking arrowhead drawn as two short strokes at ``tip`` pointing away from ``frm``."""
    import math
    dx, dy = tip[0] - frm[0], tip[1] - frm[1]
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    for s in (1, -1):
        bx = tip[0] - size * ux + s * 0.35 * size * -uy
        by = tip[1] - size * uy + s * 0.35 * size * ux
        svg.line(tip, (bx, by))


def surface_finish_svg(a):
    """ISO/ANSI check mark at the symbol position, values around it, leader to the attach point."""
    svg = _Svg()
    px, py = _mm(a["position"])
    h = TEXT_MM * 2.2
    # the V: left arm short, right arm long, tip at the symbol position
    left = (px - h * 0.5, py + h * 0.5)
    right = (px + h * 0.6, py + h * 1.2)
    svg.line(left, (px, py))
    svg.line((px, py), right)
    t = list(a.get("texts") or []) + [""] * 10
    allowance, other, method, sample, rmax, rmin, spacing = t[:7]
    top = right[1]
    if method or sample:
        svg.line(right, (right[0] + max(len(method), len(sample), 3) * 0.6 * TEXT_MM + 1, top))
    svg.text((right[0] + 0.5, top + 0.5), method, anchor="start")
    svg.text((right[0] + 0.5, top - TEXT_MM - 0.5), sample, anchor="start")
    svg.text((left[0] - 0.5, py + h * 0.55), rmax, anchor="end")
    svg.text((left[0] - 0.5, py + h * 0.55 - TEXT_MM - 0.5), rmin, anchor="end")
    svg.text((left[0] - 0.5, py + h * 0.55 - 2 * (TEXT_MM + 0.5)), allowance, anchor="end")
    svg.text((px + h * 0.2, py - TEXT_MM - 0.5), spacing or other, anchor="start")
    _leader(svg, (px, py), a)
    return svg


def _leader(svg, start, a):
    if a.get("attach") is None or a.get("leader"):   # a TechDraw leader line of its view draws it instead
        return
    end = _mm(a["attach"])
    if abs(end[0] - start[0]) + abs(end[1] - start[1]) < 0.05:
        return
    svg.line(start, end)
    _arrow(svg, end, start)


def datum_svg(a):
    """Boxed letter at the stored position, a line to the attach point ending in a filled-looking triangle."""
    svg = _Svg()
    px, py = _mm(a["position"])
    half = TEXT_MM
    svg.rect(px - half, py - half, px + half, py + half)
    svg.text((px, py - TEXT_MM / 2), a["label"])
    end = _mm(a["attach"])
    start = (px + half if end[0] > px else px - half, py) if abs(end[1] - py) < abs(end[0] - px) \
        else (px, py + half if end[1] > py else py - half)
    svg.line(start, end)
    import math
    dx, dy = end[0] - start[0], end[1] - start[1]
    L = math.hypot(dx, dy) or 1.0
    ux, uy = dx / L, dy / L
    b = (end[0] - 2.5 * ux, end[1] - 2.5 * uy)
    svg.line(end, (b[0] - 1.4 * uy, b[1] + 1.4 * ux))
    svg.line(end, (b[0] + 1.4 * uy, b[1] - 1.4 * ux))
    svg.line((b[0] - 1.4 * uy, b[1] + 1.4 * ux), (b[0] + 1.4 * uy, b[1] - 1.4 * ux))
    return svg


def gtol_svg(a):
    """Feature control frame starting at the stored position (its left middle), leader to the attach point."""
    svg = _Svg()
    px, py = _mm(a["position"])
    sym = GTOL_SYMBOLS.get(a.get("symbol"), a.get("symbol") or "")
    from slddrw_dims.exact import symbols
    cells = [sym] + [symbols(t) for t in (a.get("tolerance"), *(a.get("datums") or []))]
    x = px
    y0, y1 = py - FRAME_H_MM / 2, py + FRAME_H_MM / 2
    for c in cells:
        w = max(FRAME_H_MM, 0.6 * TEXT_MM * len(c) + 2)
        svg.rect(x, y0, x + w, y1)
        svg.text((x + w / 2, py - TEXT_MM / 2), c)
        x += w
    _leader(svg, (px, py), a)
    return svg


def balloon_svg(a):
    import math
    svg = _Svg()
    c = _mm(a["position"])
    svg.circle(c, BALLOON_R_MM)
    svg.text((c[0], c[1] - TEXT_MM / 2), a.get("text") or "")
    if a.get("attach") is not None:
        end = _mm(a["attach"])
        dx, dy = end[0] - c[0], end[1] - c[1]
        L = math.hypot(dx, dy)
        if L > BALLOON_R_MM:
            start = (c[0] + BALLOON_R_MM * dx / L, c[1] + BALLOON_R_MM * dy / L)
            svg.line(start, end)
            _arrow(svg, end, start)
    return svg


def table_grid(t):
    """Column and row edges (sheet mm) from the anchor and the cell text positions (centred in their cells).
    Returns (column x edges, row y edges top-down, merged rows) or None."""
    if t.get("widths"):             # read from its object (walked.py): every size is known
        x, y = _mm(t["corner"])
        edges, rows = [x], [y]
        for n in t["widths"]:
            edges.append(edges[-1] + n * 1000.0)
        for n in t["heights"]:
            rows.append(rows[-1] - n * 1000.0)
        return edges, rows, set(), [(a + b) / 2 for a, b in zip(rows, rows[1:])]
    ax, ay = _mm(t["anchor"])
    pts = [_mm(c["position"]) for c in t["cells"]]
    xs = sorted({round(p[0], 3) for p in pts})
    ys = sorted({round(p[1], 3) for p in pts}, reverse=True)
    if not xs or not ys:
        return None
    # a row whose only text is centred over the whole table is a merged title row: its centre is not a column
    span_rows = set()
    cols = list(xs)
    for y in ys:
        row = [p[0] for p in pts if abs(p[1] - y) < 1e-3]
        if len(set(round(v, 3) for v in row)) == 1 and len(ys) > 1 and len(xs) > 2:
            span_rows.add(y)
    cols = sorted({round(p[0], 3) for p in pts if round(p[1], 3) not in span_rows}) or xs
    right_anchor = all(c < ax for c in cols)
    edges = [ax]
    if right_anchor:
        for c in reversed(cols):
            edges.insert(0, edges[0] - 2 * (edges[0] - c) if c < edges[0] else edges[0])
    else:
        for c in cols:
            edges.append(edges[-1] + 2 * (c - edges[-1]))
    # rows: the stored row height (all rows equal in the measured tables), else the text row spacing
    if t.get("row_height"):
        h = t["row_height"] * 1000.0
    elif len(ys) > 1:
        h = (ys[0] - ys[-1]) / (len(ys) - 1)
    else:
        h = 2 * (ay - ys[0]) + 1.0
    rows = [ay - i * h for i in range(len(ys) + 1)]
    return edges, rows, span_rows, ys


def _drawn_only(t):
    """FreeCAD's table view has one line of text in a cell and one size of letters: another table is shown as a picture."""
    if not t.get("widths"):
        return False
    sizes = [c["em"] for c in t["cells"] if c["em"] and c["text"].strip()]
    return any("\n" in c["text"] for c in t["cells"]) or bool(sizes) and max(sizes) > 1.15 * min(sizes)


def _exact_svg(t, edges, rows):
    """The picture of a table read from its object: each cell with its own lines, letters and side."""
    svg = _Svg()
    for c in t["cells"]:
        x0, x1, y0, y1 = edges[c["column"]], edges[c["last_column"] + 1], rows[c["last_row"] + 1], rows[c["row"]]
        svg.rect(x0, y0, x1, y1)
        size = (c["em"] or 0) * 1000.0 or TEXT_MM
        lines = c["text"].split("\n")
        step = c["height"] * 1000.0 / len(lines) if c["height"] else 1.2 * size
        x, side = {0: (x0 + CELL_MM, "start"), 2: (x1 - CELL_MM, "end")}.get(c["just"], ((x0 + x1) / 2, "middle"))
        y = (y0 + y1) / 2 + step * (len(lines) / 2 - 0.5) - size * 0.36
        for line in lines:
            svg.text((x, y), line, side, size, c["font"] or NOTE_FONT, c["bold"])
            y -= step
    return svg


def table_svg(t):
    svg = _Svg()
    g = table_grid(t)
    if g is None:
        return None
    edges, rows, span_rows, ys = g
    x0, x1 = edges[0], edges[-1]
    for r in rows:
        svg.line((x0, r), (x1, r), LINE_MM if r in (rows[0], rows[-1]) else THIN_MM)
    for i, y in enumerate(ys):
        top, bot = rows[i], rows[i + 1]
        inner = [] if y in span_rows else edges[1:-1]
        for x in [x0] + inner + [x1]:
            svg.line((x, top), (x, bot), LINE_MM if x in (x0, x1) else THIN_MM)
    if t.get("widths"):
        return _exact_svg(t, edges, rows)
    size = min(TEXT_MM * 0.8, (rows[0] - rows[1]) * 0.6)
    for c in t["cells"]:
        x, y = _mm(c["position"])
        i = min(range(len(ys)), key=lambda k: abs(ys[k] - y))
        # stored x is the cell centre; the stored y is a text reference that differs between table kinds,
        # so the text is centred in its row
        svg.text((x, (rows[i] + rows[i + 1]) / 2 - size * 0.35), c["text"], size=size)
    return svg


MAKERS = {"surface_finish": surface_finish_svg, "datum": datum_svg, "gtol": gtol_svg, "balloon": balloon_svg}
LABELS = {"surface_finish": "Surface finish", "datum": "Datum", "gtol": "Geometric tolerance", "balloon": "Balloon",
          "bom": "BOM table", "revision": "Revision table", "bend": "Bend table", "hole": "Hole table",
          "cutlist": "Weldment cut list", "table": "Table"}


def _view_of(doc, layout, a):
    v = next((v for v in layout.get("views", []) if v["name"] == a.get("view") and v.get("object")), None)
    view = doc.getObject(v["object"]) if v else None
    return view if view is not None and hasattr(view, "Scale") else None


ARROW, DOT, NONE = 0, 3, 7


def make_leader(doc, page, view, points, label, start=ARROW):
    """A TechDraw leader line owned by ``view`` (it moves with the view, as SOLIDWORKS's leaders do) through ``points``
    (page mm), with an arrow at the first one. Same set-up as TechDraw's own DrawLeaderLine::makeLeader: the
    leader's X, Y are its first point less the view's position, unscaled; way points are deltas from it, y down."""
    import FreeCAD as App
    leader = doc.addObject("TechDraw::DrawLeaderLine", "LeaderLine")
    leader.Label = label
    page.addView(leader)
    leader.LeaderParent = view
    leader.Scalable = False
    leader.AutoHorizontal = False
    (x, y), k = points[0], float(view.Scale) or 1.0         # TechDraw multiplies the leader's place by the view's scale
    leader.X = (x - view.X.Value) / k
    leader.Y = (y - view.Y.Value) / k
    leader.WayPoints = [App.Vector(px - x, y - py, 0) for px, py in points]
    leader.StartSymbol = start
    leader.EndSymbol = NONE
    view.touch()
    return leader


def _leader_tail(a):
    """Where the symbol's own leader leaves it (page mm): as drawn by its SVG maker."""
    return _mm(a["position"])


def make_balloon(doc, page, view, a):
    """A TechDraw balloon of ``view`` (a real DrawViewBalloon: it moves with the view and keeps its arrow on
    the attach point). TechDraw keeps a balloon's text centre (X, Y) and arrow tip (OriginX, OriginY) in its
    view's unscaled coordinates, y up (QGSPage::createBalloon)."""
    s = float(view.Scale) or 1.0
    vx, vy = view.X.Value, view.Y.Value
    px, py = _mm(a["position"])
    tx, ty = _mm(a["attach"]) if a.get("attach") is not None else (px, py)
    b = doc.addObject("TechDraw::DrawViewBalloon", "Balloon")
    b.Label = "Balloon %s" % a["name"]
    b.SourceView = view
    b.OriginX = (tx - vx) / s
    b.OriginY = (ty - vy) / s
    b.X = (px - vx) / s
    b.Y = (py - vy) / s
    b.Text = a.get("text") or ""
    b.BubbleShape = "Circular"
    b.KinkLength = 0                       # SOLIDWORKS's leader runs straight to the circle
    if a.get("on_face"):
        b.EndType = "Dot"
    page.addView(b)
    if a.get("stacked") and getattr(b, "ViewObject", None) is not None:
        b.ViewObject.LineVisible = False   # the stack has one leader, its first balloon's
    view.touch()
    return b


TABLE_UNIT = 10        # spreadsheet column widths and row heights are whole numbers: kept in 0.1 mm
PIXEL_MM = 25.4 / 96   # what TechDraw's table view makes of one of them at scale 1


def _col(c):
    s = ""
    c += 1
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


def table_cells(t):
    """{cell address: text} and merged ranges of a table on its grid (table_grid): the row by the nearest text
    row, the column by the column interval holding the text centre; a merged title row spans every column."""
    g = table_grid(t)
    if g is None:
        return None
    edges, rows, span_rows, ys = g
    cells, merged = {}, []
    if t.get("widths"):
        for c in t["cells"]:
            first, last = ("%s%d" % (_col(c[k]), c[r] + 1) for k, r in (("column", "row"), ("last_column", "last_row")))
            cells[first] = c["text"]
            if first != last:
                merged.append("%s:%s" % (first, last))
        return cells, merged, g
    ncol = len(edges) - 1
    for c in t["cells"]:
        x, y = _mm(c["position"])
        r = min(range(len(ys)), key=lambda k: abs(ys[k] - y))
        if ys[r] in span_rows:
            k = 0
            rng = "A%d:%s%d" % (r + 1, _col(ncol - 1), r + 1)
            if rng not in merged and ncol > 1:
                merged.append(rng)
        else:
            k = next((i for i in range(ncol) if edges[i] - 1e-6 <= x <= edges[i + 1] + 1e-6), None)
            if k is None:
                return None
        addr = "%s%d" % (_col(k), r + 1)
        if c["text"] or addr not in cells:
            cells[addr] = c["text"]
    return cells, merged, g


def make_table(doc, page, t):
    """A table as a FreeCAD spreadsheet shown by a TechDraw spreadsheet view: SOLIDWORKS's column widths and row
    heights (from its stored cell centres and row height), its texts, a merged title row; placed so the grid
    lands where SOLIDWORKS has it. Returns (view, sheet, {address: text})."""
    got = table_cells(t)
    if got is None:
        return None
    cells, merged, (edges, rows, _span, ys) = got
    sheet = doc.addObject("Spreadsheet::Sheet", "Sheet")
    sheet.Label = "%s %s" % (LABELS.get(t["kind"], "Table"), t["name"])
    for i in range(len(edges) - 1):
        sheet.setColumnWidth(_col(i), int(round((edges[i + 1] - edges[i]) * TABLE_UNIT)))
    for r in range(len(ys)):
        sheet.setRowHeight(str(r + 1), int(round((rows[r] - rows[r + 1]) * TABLE_UNIT)))
    for addr, text in cells.items():
        if text:
            sheet.set(addr, "'" + text)
        sheet.setAlignment(addr, "center|vcenter")
    for c in t["cells"] if t.get("widths") else ():
        addr = "%s%d" % (_col(c["column"]), c["row"] + 1)
        sheet.setAlignment(addr, "%s|vcenter" % SIDES.get(c["just"], "center"))
        if c["bold"]:
            sheet.setStyle(addr, "bold")
    for rng in merged:
        sheet.mergeCells(rng)
    sheet.recompute()
    view = doc.addObject("TechDraw::DrawViewSpreadsheet", "Table")
    view.Label = sheet.Label
    view.Source = sheet
    view.CellStart = "A1"
    view.CellEnd = "%s%d" % (_col(len(edges) - 2), len(ys))
    view.TextSize = TEXT_MM * 0.8 * TABLE_UNIT
    sizes = [c["em"] for c in t["cells"] if c.get("em")]
    if t.get("widths") and sizes:
        view.TextSize = sorted(sizes)[len(sizes) // 2] * 1000.0 * TABLE_UNIT
        view.Font = next((c["font"] for c in t["cells"] if c["font"]), NOTE_FONT)
    view.LineWidth = THIN_MM / PIXEL_MM     # (its lines are LineWidth pixels at any scale)
    page.addView(view)
    view.ScaleType = "Custom"
    view.Scale = 1.0 / TABLE_UNIT / PIXEL_MM
    view.X = (edges[0] + edges[-1]) / 2
    view.Y = (rows[0] + rows[-1]) / 2
    return view, sheet, cells


def keep_looks(doc, tables):
    """Document Properties give every new table their own letters a moment after it is made: the drawing's tables get back
    theirs."""
    for t in tables:
        view = doc.getObject(t.get("object") or "")
        for name, value in (t.get("look") or {}).items():
            if view is not None and getattr(view, name, value) != value:
                setattr(view, name, value)


def _follow_view(sym, view):
    """With symbols carried (symedit.carry_on), a finish symbol, datum tag or tolerance moves with its view on the
    page, as in SOLIDWORKS (drawattach, the sheet tick); the save writes it moved with its view (ann-witness-09)."""
    from . import symedit
    if not symedit.carry_on():
        return
    try:
        from swstyle import drawattach
        drawattach.attach(sym, view)
    except Exception:   # outside FreeWorks (tests, freecadcmd): the symbol stays where it is on the page
        pass


def place(doc, layout, pages, warnings):
    """Add the TechDraw objects for every symbol and table in layout["symbols"] / layout["tables"] and for the
    leaders of notes: balloons are TechDraw balloons of their view; surface finish symbols, datum tags,
    geometric tolerances and tables are TechDraw symbols (SVG, as TechDraw's own surface finish tool makes
    them); a leader (finish, tolerance, note) is a TechDraw leader line of its view. Each entry gets "object"
    (its name), "xy" (its X, Y) and "leader" (the leader line's name, if any) so the save side can tell what
    moved or was deleted."""
    for a in list(layout.get("symbols", [])) + list(layout.get("tables", [])):
        page = pages.get(a.get("sheet")) or next(iter(pages.values()), None)
        if page is None:
            continue
        view = _view_of(doc, layout, a)
        if a["kind"] == "balloon" and view is not None:
            try:
                b = make_balloon(doc, page, view, a)
                a["object"] = b.Name
                a["xy"] = (b.X.Value, b.Y.Value)
                a["origin_xy"] = (b.OriginX.Value, b.OriginY.Value)
                continue
            except Exception as exc:  # fall back to the drawn balloon below
                warnings.append("Balloon %s is drawn as a picture (%s)" % (a["name"], exc))
        if a["kind"] in ("surface_finish", "gtol") and view is not None and a.get("attach") is not None:
            tail, tip = _leader_tail(a), _mm(a["attach"])
            if abs(tip[0] - tail[0]) + abs(tip[1] - tail[1]) >= 0.05:
                try:
                    elbow = [(tail[0] + math.copysign(BENT_MM, tip[0] - tail[0]), tail[1])] if a.get("bent") else []
                    a["leader"] = make_leader(doc, page, view, [tip] + elbow + [tail],
                                              "Leader %s %s" % (LABELS[a["kind"]], a["name"]), DOT if a.get("on_face") else ARROW).Name
                except Exception as exc:  # the SVG then draws its own leader
                    a.pop("leader", None)
                    warnings.append("%s %s: leader drawn in its symbol (%s)" % (LABELS[a["kind"]], a["name"], exc))
        if a["kind"] not in MAKERS:
            try:
                made = None if _drawn_only(a) else make_table(doc, page, a)
            except Exception as exc:  # fall back to the drawn table below
                made = None
                warnings.append("%s %s is drawn as a picture (%s)" % (LABELS.get(a["kind"], "Table"), a["name"], exc))
            if made:
                view, sheet, cells = made
                a["object"], a["spreadsheet"], a["cell_texts"] = view.Name, sheet.Name, cells
                a["xy"] = (view.X.Value, view.Y.Value)
                a["look"] = {k: getattr(view, k) for k in ("TextSize", "Font", "LineWidth")}
                continue
        maker = MAKERS.get(a["kind"], table_svg)
        try:
            svg = maker(a)
        except Exception as exc:  # one odd symbol must not stop the drawing from opening
            svg = None
            warnings.append("%s %s could not be drawn (%s)" % (LABELS.get(a["kind"], a["kind"]), a["name"], exc))
        if svg is None:
            continue
        text, centre = svg.write()
        sym = doc.addObject("TechDraw::DrawViewSymbol", "Symbol")
        sym.Label = "%s %s" % (LABELS.get(a["kind"], a["kind"]), a["name"])
        sym.Symbol = text
        page.addView(sym)
        sym.X, sym.Y = centre
        a["object"] = sym.Name
        a["xy"] = centre
        if view is not None and a["kind"] in ("surface_finish", "datum", "gtol"):
            _follow_view(sym, view)
        if a["kind"] == "gtol" and a.get("symbol") and a["symbol"] not in GTOL_SYMBOLS:
            warnings.append("Geometric tolerance %s: symbol code %s is shown as its number (not yet matched to "
                            "a SOLIDWORKS symbol)" % (a["name"], a["symbol"]))
    hide(doc, layout.get("symbols", []) + layout.get("tables", []))
    # balloons replace the plain note the reader also returns for them
    gone = {a["note_record"] for a in layout.get("symbols", []) if a["kind"] == "balloon" and a.get("object")}
    return gone


def stay(doc, layout, before):
    """Views got their exact place after their annotations were made: balloons and leaders, which a view carries along, go back
    to where they were on the sheet. before: {view object's name: (X, Y) it had}."""
    for o in doc.Objects:
        view = getattr(o, "SourceView" if o.TypeId == "TechDraw::DrawViewBalloon" else "LeaderParent", None)
        if view is None or view.Name not in before:
            continue
        k = float(view.Scale) or 1.0
        shift = [(now.Value - was) / k for now, was in zip((view.X, view.Y), before[view.Name])]
        if not any(shift):
            continue
        for x, y in (("X", "Y"), ("OriginX", "OriginY")):
            if hasattr(o, x):
                setattr(o, x, getattr(o, x).Value - shift[0])
                setattr(o, y, getattr(o, y).Value - shift[1])
    for a in layout.get("symbols", []):
        obj, view = doc.getObject(a.get("object") or ""), _view_of(doc, layout, a)
        if obj is None or view is None:
            continue
        if a["kind"] == "balloon":
            a["xy"], a["origin_xy"] = (obj.X.Value, obj.Y.Value), (obj.OriginX.Value, obj.OriginY.Value)
        elif getattr(obj, "SWAttachedTo", ""):
            _follow_view(obj, view)


def hide(doc, items):
    """What SOLIDWORKS keeps hidden is there and hidden too, with its leader."""
    for a in items:
        for name in [a.get("object"), a.get("leader")] + (a.get("leaders_too") or []) if a.get("hidden") else ():
            obj = doc.getObject(name or "")
            if obj is not None:
                obj.Visibility = False


BENT_MM, GAP_MM = 6.35, 1.0     # a bent leader's level piece, and its distance from the text


def leader_tail(n, tip):
    """Where a note's leader to ``tip`` leaves the text (page mm): at the side of the text nearer to it, by the first line on the
    left and by the last one on the right, with a level piece if it is bent; or along the text's lower edge."""
    if not n.get("place") or not n.get("size") or not all(n["size"]):
        return [_mm(n["position"])]
    (x, y), (wide, high) = _mm(n["place"]), _mm(n["size"])
    side = 1 if tip[0] > x else -1
    if n.get("underline"):
        return [(x + side * wide / 2, y - high / 2), (x - side * wide / 2, y - high / 2)]
    level = y - side * (high - high / len(n["text"].split("\n"))) / 2
    near = x + side * (wide / 2 + GAP_MM)
    return [(x + side * (wide / 2 + BENT_MM), level), (near, level)] if n.get("bent") else [(near, level)]


def note_leader(doc, layout, page, note, n):
    """The leaders of a note: TechDraw leader lines of the note's view, each from its point on the model to the text, or to the
    place where another one leaves the text. Sets n["leader"], and n["leaders_too"] for more."""
    view = _view_of(doc, layout, n)
    if view is None or n.get("attach") is None or n.get("position") is None:
        return
    made, tails = [], []
    for x, y, on_face in n.get("leaders") or [(*n["attach"], False)]:
        tip = _mm((x, y))
        tail = leader_tail(n, tip)
        points = [tip] + (tail[:1] if tail in tails else tail)
        tails.append(tail)
        made.append(make_leader(doc, page, view, points, "Leader " + note.Label, DOT if on_face else ARROW).Name)
    n["leader"], n["leaders_too"] = made[0], made[1:]
