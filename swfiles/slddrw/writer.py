# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As native for any drawing the general reader opened: view moves and note moves.

The file is copied stream by stream; only Contents/Definition, Contents/DisplayLists and Header2 change,
and in them only sheet coordinates that belong to the moved object. Everything else (other views, the
model references, previews, history) keeps its exact bytes.

What SOLIDWORKS itself rewrites when a view is dragged (measured on its own saves: the
reference-expansion and multiple-view witness pairs):
  * every stored (x, y) sheet point of the view moves by (dx, dy): the placement copies, the outline and
    label boxes, the display-list geometry, the sheet aggregate in Header2;
  * the inverse placement copies (-x/s, -y/s) move by (-dx/s, -dy/s).
For a note: the placement (x, y, 0) after its first text record, the placement unit vector and length
before its second text record, and its display-list baseline point.

Scale, orientation, text and sheet changes are refused with a reason (they need the view's geometry
caches rebuilt, which only SOLIDWORKS can do today).
"""

import math
from fractions import Fraction
import struct

from ..sldasm import container
from . import reader

DEFINITION = reader.DEFINITION
DISPLAY = "Contents/DisplayLists"
HEADER = "Header2"
STREAMS = (DEFINITION, DISPLAY, HEADER)
DEFAULT_HALF = (0.05, 0.05)  # metres around a view centre searched for its sheet points


class SaveRefused(ValueError):
    pass


def _require(ok, why):
    if not ok:
        raise SaveRefused(why)


def _pairs(data):
    """(offset, u, v) for every 16-byte window that holds two finite doubles in a sheet range."""
    out = []
    n = len(data) - 16
    unpack = struct.unpack_from
    for i in range(n + 1):
        u, v = unpack("<2d", data, i)
        if -3.0 < u < 3.0 and -3.0 < v < 3.0 and (abs(u) > 1e-7 or abs(v) > 1e-7):
            out.append((i, u, v))
    return out


def _coordinate_like(data, i):
    v = struct.unpack_from("<d", data, i)[0]
    return math.isfinite(v) and 1e-7 < abs(v) < 3.0


def _model_boxes(streams):
    """The model's half size and size (a, b, c, 2a, 2b, 2c), stored with the views in model units; their
    values can look like sheet points."""
    found = set()
    for stream in (DEFINITION, DISPLAY):
        data = streams.get(stream) or b""
        for i in range(0, len(data) - 48 + 1):
            a, b, c, d, e, f = struct.unpack_from("<6d", data, i)
            if 0 < a < 3 and 0 < b < 3 and 0 < c < 3 and d == 2 * a and e == 2 * b and f == 2 * c:
                found.update({(a, b, c), (d, e, f)})
    return found


def _aggregates(data):
    """Offsets of sheet aggregate boxes: (cx, cy, 0, maxx, maxy, 0, minx, miny, 0, r) with c the box
    centre and r its half diagonal (SOLIDWORKS keeps one for the active sheet in Definition and Header2)."""
    found = []
    for i in range(0, len(data) - 80 + 1):
        if data[i + 16:i + 24] != b"\0" * 8 or data[i + 40:i + 48] != b"\0" * 8 or data[i + 64:i + 72] != b"\0" * 8:
            continue
        cx, cy, _, ax, ay, _, nx, ny, _, r = struct.unpack_from("<10d", data, i)
        if not (0 < nx < ax < 3 and 0 < ny < ay < 3):
            continue
        if (abs((ax + nx) / 2 - cx) < 1e-12 and abs((ay + ny) / 2 - cy) < 1e-12
                and abs(math.hypot(ax - nx, ay - ny) / 2 - r) < 1e-12):
            found.append((i, (nx, ny, ax, ay)))
    return found


def _owned(streams, layout, name, half, reserved):
    """Every stored sheet point of view ``name``: (stream, offset, u, v, inverse)."""
    view = next(v for v in layout["views"] if v["name"] == name)
    return view, _owned_all(streams, layout, {name: half} if half else {}, reserved).get(name, [])


def _owned_all(streams, layout, halves, reserved, view_boxes=True):
    """{view name: [(stream, offset, u, v, inverse)]} for every stored sheet point of every view.

    A point belongs to the nearest view centre (and must lie in that view's search box, on its sheet's
    record in Definition and in its block of the display list). Point lists are read pair by pair; where
    two readings one value apart are both possible, the one closer to the view centres wins, so a list
    whose first point lies outside every box is not read one value off."""
    views = [v for v in layout["views"] if v.get("position")]
    notes = [n["position"] for n in layout["notes"] if n.get("position")]
    sheet_marks = sorted((s["record"], s["name"]) for s in layout["sheets"] if s.get("record") is not None)
    display = streams.get(DISPLAY) or b""
    anchors = []
    for other in views:
        pat = struct.pack("<2d", *other["position"])
        j = display.find(pat)
        while j >= 0:
            anchors.append((j, other["name"]))
            j = display.find(pat, j + 1)
    anchors.sort()
    many_anchors = len({n for _, n in anchors}) > 1

    def sheet_of(i):
        owner = None
        for at, sname in sheet_marks:
            if at <= i:
                owner = sname
        return owner

    records = sorted([(v["record"], v["name"]) for v in layout["views"] if v.get("record") is not None]
                     + [(at, None) for at, _ in sheet_marks])

    def record_of(i):
        owner = None
        for at, vname in records:
            if at <= i:
                owner = vname
        return owner

    def block_of(i):
        # the display list keeps each view's block as: its annotations (dimensions, ...), then its geometry
        # between copies of its exact centre; so an offset belongs to the view of the next anchor
        return next((n for j, n in anchors if j >= i), anchors[-1][1])

    def owner(u, v):
        best, bd = None, None
        for w in views:
            x, y = w["position"]
            d = max(abs(u - x), abs(v - y))
            if bd is None or d < bd:
                best, bd = w, d
        if best is None:
            return None, None
        x, y = best["position"]
        hx, hy = halves.get(best["name"]) or DEFAULT_HALF
        if abs(u - x) > hx or abs(v - y) > hy:
            return None, None
        if any(abs(u - a) < 1e-9 and abs(v - b) < 2e-2 for a, b in notes):
            return None, None
        return best, bd / max(hx, hy)

    out = {w["name"]: [] for w in views}
    boxes = _model_boxes(streams)
    for stream in STREAMS:
        data = streams.get(stream)
        if not data or stream == HEADER:  # Header2 holds only the sheet aggregate (handled separately)
            continue
        cands = {}
        for i, u, v in _pairs(data):
            if any(a <= i < b or a < i + 16 <= b for a, b in reserved.get(stream, ())):
                continue
            if i + 24 <= len(data) and struct.unpack_from("<3d", data, i) in boxes:
                continue  # the part's half size or size (model units), not a sheet point
            w, score = (None, None) if u < 1e-7 or v < 1e-7 else owner(u, v)  # sheet points are inside the sheet
            inv = False
            if w is None:
                w = next((o for o in views if o.get("scale")
                          and abs(u + o["position"][0] / o["scale"]) < 1e-9
                          and abs(v + o["position"][1] / o["scale"]) < 1e-9), None)
                inv, score = True, 0.0
            if w is None:
                continue
            if stream == DEFINITION and record_of(i) != w["name"]:
                continue  # a view's sheet points are stored in its own record
            if stream == DISPLAY and many_anchors and block_of(i) != w["name"]:
                continue
            cands[i] = (w["name"], u, v, inv, score)
        # resolve readings one value apart: over each run of coordinate-like values keep one parity
        keep = set()
        done = set()
        for i0 in sorted(cands):
            if i0 in done:
                continue
            start, end = i0, i0 + 8
            while start >= 8 and _coordinate_like(data, start - 8):
                start -= 8
            while end + 8 <= len(data) - 8 and _coordinate_like(data, end + 8):
                end += 8
            members = [i for i in cands if start <= i <= end - 8 and (i - start) % 8 == 0]
            done.update(members)
            if not any(i + 8 in cands or i - 8 in cands for i in members):
                keep.update(members)
                continue

            # each reading costs its windows' distance from their view centre (in search boxes); a window
            # that is not a point of any view costs more than any point
            def cost(first):
                windows = range(first, end - 8 + 1, 16)
                return sum(cands[i][4] if i in cands else 1.5 for i in windows) / max(1, len(windows))
            parity = start if cost(start) <= cost(start + 8) else start + 8
            keep.update(i for i in members if (i - parity) % 16 == 0)
        keep.update(i for i in cands if i not in done)
        last = -1
        for i in sorted(keep):
            if i < last:
                continue  # overlapping readings not one value apart: the first wins
            name, u, v, inv, _ = cands[i]
            out[name].append((stream, i, u, v, inv))
            last = i + 16
    if KEEP_SHARED_MODEL:
        out = _without_shared(out, streams.get(DEFINITION) or b"", layout, record_of)
        if view_boxes:   # not in the first pass, which sizes the search boxes from the points found
            out = _with_view_boxes(out, streams.get(DEFINITION) or b"", views, record_of, reserved.get(DEFINITION, ()),
                                   halves)
    return out


def _with_view_boxes(out, defn, views, record_of, reserved, halves):
    """A view's outline box (x0, y0, x1, y1) around its centre, stored in its own record, belongs to that view even
    where a corner lies nearer another view's centre (ann-witness-09 RT1-A08: Drawing View1's box corner
    (0.18344, 0.2082) is nearer Drawing View3; SOLIDWORKS moves both corners with View1)."""
    taken = {(p[0], p[1]) for pts in out.values() for p in pts}
    out = {k: list(v) for k, v in out.items()}
    for w in views:
        x, y = w["position"]
        rec = w.get("record")
        if rec is None:
            continue
        i = rec
        while i + 32 <= len(defn) and record_of(i) == w["name"]:
            x0, y0, x1, y1 = struct.unpack_from("<4d", defn, i)
            hx, hy = halves.get(w["name"]) or DEFAULT_HALF
            if (0 < x0 < x < x1 < 3 and 0 < y0 < y < y1 < 3 and x1 - x0 < 2 * hx and y1 - y0 < 2 * hy
                    and i >= rec + 9 and struct.unpack_from("<d", defn, i - 9)[0] == 1.0   # its view unit's +384
                    and not any(a < i + 32 and i < b for a, b in reserved)):
                for at, u, v in ((i, x0, y0), (i + 16, x1, y1)):
                    if (DEFINITION, at) not in taken:
                        for other in out.values():
                            other[:] = [p for p in other if not (p[0] == DEFINITION and at <= p[1] < at + 16
                                                                 or p[0] == DEFINITION and p[1] < at < p[1] + 16)]
                        out[w["name"]].append((DEFINITION, at, u, v, False))
                        taken.add((DEFINITION, at))
                i += 32
                continue
            i += 1
    return out


KEEP_SHARED_MODEL = True    # drwannmove-e2e-01 (chain 82): SOLIDWORKS opens our RT1/RtPlate-A08 moves as its own twins


def _without_shared(out, defn, layout, record_of):
    """Drop model-space values that look like sheet points of a view. A view's sheet points are its own: the
    same 16 bytes stored in another view's record are a model value (the model's box, its half size, an edge
    point), which SOLIDWORKS keeps when the view moves (ann-witness-09 RT1-A08 Drawing View2: moDVAlign_c,
    moAbsoluteRefPlnData_c, moNodeName_c and moFR_c values also stored with View1 and View3). An Alternate
    Position view shares its parent's placement, so the two count as one view, and view placements are kept."""
    group = {v["name"]: (v.get("parent") if v.get("kind") == "alternate" else v["name"]) for v in layout["views"]}
    # a view's placement is also stored with the views projected from it (and aligned to it): not a model value
    placements = {struct.pack("<2d", *v["position"]) for v in layout["views"] if v.get("position")}
    shared = set()
    for name, pts in out.items():
        for st, i, _u, _v, inv in pts:
            if st != DEFINITION or inv:
                continue
            pat = defn[i:i + 16]
            if pat in shared or pat in placements:
                continue
            j = defn.find(pat)
            while j >= 0:
                o = record_of(j)
                if o is not None and group.get(o, o) != group.get(name, name):
                    shared.add(pat)
                    break
                j = defn.find(pat, j + 1)
    if not shared:
        return out
    return {name: [p for p in pts if p[4] or struct.pack("<2d", p[2], p[3]) not in shared] for name, pts in out.items()}


def _outline(view, owned):
    """The view's outline box (minx, miny, maxx, maxy): the widest pair of adjacent stored corner points
    around its centre in Definition."""
    x, y = view["position"]
    pts = {i: (u, v) for st, i, u, v, inv in owned if st == DEFINITION and not inv}
    best = None
    for i, (a, b) in pts.items():
        c = pts.get(i + 16)
        if c and a < x < c[0] and b < y < c[1]:
            box = (a, b, c[0], c[1])
            if best is None or (box[2] - box[0]) * (box[3] - box[1]) > (best[2] - best[0]) * (best[3] - best[1]):
                best = box
    return best


OUTLINE_MARGIN = 0.0042  # paper gap between a view's geometry box and its outline (measured on views that
# look along a model axis; isometric outlines scale with the view: 0 margin on 2 of 3 measured parts)
SEARCH_ROOM = 0.03
OUTLINE_SEARCH = (0.09, 0.09)


def _axis_aligned(view):
    d = view.get("direction") or (0, 0, 1)
    return max(abs(c) for c in d) > 1 - 1e-9


def _segment(layout, data_len, name):
    """[start, end) of the view's own record in Definition (up to the next view or sheet record)."""
    marks = sorted({v["record"] for v in layout["views"] if v.get("record") is not None}
                   | {s["record"] for s in layout["sheets"] if s.get("record") is not None} | {data_len})
    view = next(v for v in layout["views"] if v["name"] == name)
    start = view["record"]
    return start, next(m for m in marks if m > start)


def _scale_slots(streams, layout, view, owned, s, q, foreign=()):
    """Scale-dependent values of a view besides its sheet points, as SOLIDWORKS rewrites them when the
    view scale changes (measured on scale /2 and x1.5 witnesses of model and projected views):
      * [x, y, z, s] after a placement point: s -> s', z (depth offset) -> z q;
      * [-x/s, -y/s, 0, 1/s] inverse placement: 1/s -> 1/s';
      * [x, y, size] label triples: size -> size q;
      * [R(3x3) t s] view transforms in the display list whose t is local: t -> t q, s -> s'.
    Returns [(stream, offset, old tuple, new tuple)]."""
    out = []
    unpack = struct.unpack_from
    starts = {(st, i) for st, i, _, _, _ in owned}
    for st, i, u, w, inv in owned:
        data = streams[st]
        if i + 32 > len(data):
            continue
        z, k = unpack("<2d", data, i + 16)
        if inv:
            if abs(k - 1 / s) < 1e-15:
                out.append((st, i + 24, (k,), (1 / (s * q),)))
            continue
        tail_zero = i + 48 <= len(data) and data[i + 32:i + 48] == bytes(16)
        if k == s and (st, i + 16) not in starts and (st != DISPLAY or tail_zero):
            # (in the display list the view placement record ends in two zeros; a centre point followed by
            # 1.0 and other data is a different record)
            out.append((st, i + 16, (z, k), (z * q, s * q)))
        elif (st, i + 16) not in starts and 1e-6 < abs(z) < 1 and k != s:
            out.append((st, i + 16, (z,), (z * q,)))  # a size after the point (label triple)
    display = streams.get(DISPLAY)
    offs = [i for st, i, _, _, _ in owned if st == DISPLAY]
    if display and offs:
        lo, hi = max(0, min(offs) - 64), min(len(display) - 104, max(offs) + 1100)
        taken = {o for st, o, _, _ in out if st == DISPLAY}
        pat = struct.pack("<d", s)
        i = display.find(pat, lo + 24, hi + 96)
        while i >= 0:
            t3 = unpack("<3d", display, i - 24)
            near_mine = min(abs(i - o) for o in offs)
            near_other = min((abs(i - o) for o in foreign), default=10 ** 9)
            if (i not in taken and (DISPLAY, i - 24) not in starts and (DISPLAY, i - 16) not in starts
                    and near_mine < near_other and all(math.isfinite(v) and abs(v) < 1 for v in t3)
                    and any(abs(v) > 1e-9 for v in t3)):
                out.append((DISPLAY, i - 24, t3 + (s,), tuple(v * q for v in t3) + (s * q,)))
                taken.add(i)
            i = display.find(pat, i + 1, hi + 96)
    return out


CUSTOM_SCALE_AT = -420  # u16 view flags before the orientation text: bit 3 = custom scale (measured)


def _orientation_at(streams, layout, view):
    """Offset of the orientation text (after its CString header) in the view's own record."""
    data = streams[DEFINITION]
    lo, hi = _segment(layout, len(data), view["name"])
    at = data.find(reader._cstring_bytes(view["orientation"] or ""), lo, hi)
    _require(at >= 0, "View %r: orientation record not found" % view["name"])
    return at + 4


def _custom_scale_flag(streams, layout, view):
    """A model view whose scale is set by hand stops following the sheet scale (SOLIDWORKS sets bit 3 of
    the view flags and clears the byte three after it)."""
    data = streams[DEFINITION]
    flag = _orientation_at(streams, layout, view) + CUSTOM_SCALE_AT
    old = data[flag:flag + 4]
    word = struct.unpack_from("<H", old)[0]
    if word & 8:
        return []  # already a custom scale
    _require(word & 0xFF07 == 0x0900 and old[3] in (0, 4),  # 0x0990 standard views, 0x09a0 isometric
             "View %r: unmeasured view flags %s; scale not changed" % (view["name"], old.hex()))
    return [(DEFINITION, flag, old, struct.pack("<H", word | 8) + old[2:3] + b"\0")]


def _rotation(m):
    try:
        cols = [(m[0], m[3], m[6]), (m[1], m[4], m[7]), (m[2], m[5], m[8])]
    except IndexError:
        return False
    for a in range(3):
        if abs(sum(c * c for c in cols[a]) - 1) > 1e-9:
            return False
        for b in range(a + 1, 3):
            if abs(sum(x * y for x, y in zip(cols[a], cols[b]))) > 1e-9:
                return False
    return True


# An auxiliary view (a projected view whose parent is neither level with it nor above/below it) stays on its
# alignment line, the line from its parent's centre through its own: SOLIDWORKS keeps only the part of a move
# along that line (drwmove-e2e-01, W63 Drawing View3: asked (+12, -7) mm, stored (+5.97, +3.45) mm, the move
# projected on the line). Off: such a move is refused. On: it is snapped onto the line as SOLIDWORKS does, and
# the snapped point replaces the asked one in ``view_moves`` (so the caller's read back and the view in FreeCAD
# use it too).
AUX_SNAP = False


def _aux_moves(layout, view_moves):
    views = {v["name"]: v for v in layout["views"]}
    snapped = {}
    for name, xy in list(view_moves.items()):
        v = views.get(name) or {}
        p = views.get(v.get("parent")) if v.get("kind") == "projected" else None
        if not p or not v.get("position") or not p.get("position"):
            continue
        ax, ay = v["position"][0] - p["position"][0], v["position"][1] - p["position"][1]
        if abs(ax) < 1e-9 or abs(ay) < 1e-9:
            continue                      # an ordinary projected view: moved freely (drwmove-e2e-01 PASS)
        n = math.hypot(ax, ay)
        ux, uy = ax / n, ay / n
        dx, dy = xy[0] - v["position"][0], xy[1] - v["position"][1]
        along = dx * ux + dy * uy
        if math.hypot(dx - along * ux, dy - along * uy) <= 1e-6:
            continue
        _require(AUX_SNAP, "View %r is an auxiliary view and stays lined up with view %r: move it only along "
                           "its arrow, or move the parent view" % (name, p["name"]))
        view_moves[name] = (v["position"][0] + along * ux, v["position"][1] + along * uy)
        snapped[name] = view_moves[name]
    return snapped


ANNOTATION_LISTS = ("notes", "dimensions", "symbols")   # center marks and lines: moved right (ann-witness-09)
CARRIED_SYMBOLS = ("surface_finish", "datum", "gtol", "balloon")


def _annotated_content_views(layout, view_moves, view_scales):
    """A view whose placement was found by content (reader.ASM_CENTRE: assembly, annotation-ladder, break and crop
    drawings), or any view of a drawing with symbols, is not moved or scaled when annotations nothing carries are
    attached to it: SOLIDWORKS moves their attach points,
    leader and text records with the view (ann-witness-09 V01/V02/V05), which this writer does not do yet."""
    from . import symedit
    carry = getattr(symedit, "carry_on", lambda: False)()   # slddrwsymcarry050: symbols moved as SOLIDWORKS does
    views = {v["name"]: v for v in layout["views"]}
    # also views placed exactly on drawings that hold symbols (balloons, finish, datum, tolerance): reader.centre_record
    # now finds the annotation-ladder views exactly (RtPlate / RT1 A08), and SOLIDWORKS still moves their annotation
    # records with them (ann-witness-09). Plain drawings without symbols keep moving views as before (drwmove-e2e-01).
    ladder = any(a.get("kind") in CARRIED_SYMBOLS for a in layout.get("symbols") or ())
    for name in list(view_moves) + list(view_scales):
        if name not in views or (views[name].get("centre_by") != "content" and not ladder):
            continue
        tied = [a for k in ANNOTATION_LISTS for a in layout.get(k) or () if a.get("view") == name]
        if carry and name not in view_scales:
            # finish symbols, datum tags and tolerances are carried by symedit.carry; balloons keep their bytes
            # (view space). Notes with leaders: with LEADER_DEPTH on (their text keeps its model depth; viewnote.carry
            # moves the attach point). Still open: dimensions (no SOLIDWORKS twin yet). Rescales stay refused.
            tied = [a for a in tied if not (a.get("kind") in CARRIED_SYMBOLS
                                            or (a in (layout.get("notes") or ()) and (LEADER_DEPTH or not a.get("attach"))))]
        _require(not tied, "View %r has %d annotation%s attached (notes, balloons, dimensions, ...): moving or "
                           "scaling it is not saved as SOLIDWORKS yet on this drawing"
                 % (name, len(tied), "" if len(tied) == 1 else "s"))


def _with_alternates(layout, view_moves, view_scales):
    """An Alternate Position view (moOverlayView) is stored inside its parent view's record and sits on it:
    it moves and scales only with the parent, so its points are the parent's and it is planned as part of it."""
    alt = {v["name"]: v.get("parent") for v in layout["views"] if v.get("kind") == "alternate"}
    for name in list(view_moves) + list(view_scales):
        _require(name not in alt, "View %r is an Alternate Position view: move or scale its parent view %r instead"
                 % (name, alt.get(name)))
    if not alt:
        return layout
    return dict(layout, views=[v for v in layout["views"] if v["name"] not in alt])


def plan_layout(streams, layout, view_moves=None, view_scales=None, halves=None):
    """Plan for moving and rescaling views (scale about the view centre, as SOLIDWORKS does), the sheet
    aggregate box included. A projected view follows its parent's scale, as in SOLIDWORKS."""
    view_moves = dict(view_moves or {})
    view_scales = dict(view_scales or {})
    _annotated_content_views(layout, view_moves, view_scales)
    layout = _with_alternates(layout, view_moves, view_scales)
    halves = halves or {}
    for v in layout["views"]:  # projected views follow the parent scale, as in SOLIDWORKS
        if v.get("kind") != "projected":
            continue
        parent = next((p for p in layout["views"] if p["name"] == v.get("parent")), None)
        if parent is not None and parent["name"] in view_scales:
            follow = v["scale"] * view_scales[parent["name"]] / parent["scale"]
            _require(abs(view_scales.get(v["name"], follow) - follow) < 1e-12,
                     "View %r is projected from %r and keeps its scale ratio to it; change the parent's scale"
                     % (v["name"], parent["name"]))
            view_scales[v["name"]] = follow
        elif v["name"] in view_scales and abs(view_scales[v["name"]] - v["scale"]) > 1e-12:
            raise SaveRefused("View %r is projected from %r: change the scale of %r instead"
                              % (v["name"], v.get("parent"), v.get("parent")))
    reserved = {}
    aggregates = {}
    for stream in STREAMS:
        if streams.get(stream):
            aggregates[stream] = _aggregates(streams[stream])
            reserved[stream] = [(i, i + 80) for i, _ in aggregates[stream]]
    from . import symedit
    if streams.get(DEFINITION) and symedit.carry_on():
        # the view's symbols are carried by symedit.carry, point by point as SOLIDWORKS does (ann-witness-09): the
        # point search below would miss those outside the view's box and read some one value off
        reserved.setdefault(DEFINITION, []).extend(symedit.carry_spans(streams[DEFINITION]))
    if streams.get(DEFINITION) and LEADER_DEPTH and (view_moves or view_scales):
        # a view's notes are moved by viewnote.carry (attach point) and plan_note_move (text): the point search
        # would also move model points stored with a leader note (ann-witness-09 RT1 moFR_c), which SOLIDWORKS keeps
        reserved.setdefault(DEFINITION, []).extend(_view_note_spans(streams[DEFINITION]))
    plan = []
    outlines = {}
    halves = dict(halves)
    first_pass = _owned_all(streams, layout, {v["name"]: OUTLINE_SEARCH for v in layout["views"]}, reserved,
                            view_boxes=False)
    for v in layout["views"]:
        # the search box around each view: its outline plus room for its dimensions and labels, so long
        # point lists of a large view are read from their first point (and not one value off)
        if v.get("position"):
            given = halves.get(v["name"]) or DEFAULT_HALF
            first = _outline(v, first_pass.get(v["name"], []))
            if first:
                x, y = v["position"]
                halves[v["name"]] = (max(given[0], x - first[0] + SEARCH_ROOM, first[2] - x + SEARCH_ROOM),
                                     max(given[1], y - first[1] + SEARCH_ROOM, first[3] - y + SEARCH_ROOM))
    owned_all = _owned_all(streams, layout, halves, reserved)
    for v in layout["views"]:
        if not v.get("position"):
            continue
        editing = v["name"] in view_moves or v["name"] in view_scales
        if editing:
            _require(v.get("exact") and v.get("scale"),
                     "View %r: its stored placement was not read exactly, so it cannot be changed safely" % v["name"])
        view, owned = v, owned_all.get(v["name"], [])
        x, y = view["position"]
        nx, ny = view_moves.get(v["name"], (x, y))
        s = view["scale"] or 1.0
        s2 = view_scales.get(v["name"], s)
        q = s2 / s
        box = _outline(view, owned)
        newbox = None
        if box:
            hx0, hx1, hy0, hy1 = x - box[0], box[2] - x, y - box[1], box[3] - y

            margin = OUTLINE_MARGIN if _axis_aligned(view) else OUTLINE_MARGIN * math.sqrt(2)

            def grow(h):
                return (h - margin) * q + margin
            newbox = (nx - grow(hx0), ny - grow(hy0), nx + grow(hx1), ny + grow(hy1))
            outlines[v["name"]] = (v["sheet"], box, newbox)
        if not editing:
            continue
        _require(any(st == DEFINITION and not inv and abs(u - x) < 1e-12 and abs(w - y) < 1e-12
                     for st, _, u, w, inv in owned),
                 "View %r: no stored placement found" % v["name"])
        if q != 1:
            _require(box is not None, "View %r: outline not found, so its scale cannot be changed safely" % v["name"])
        corners_x = {box[0]: newbox[0], box[2]: newbox[2]} if box else {}
        corners_y = {box[1]: newbox[1], box[3]: newbox[3]} if box else {}
        for st, i, u, w, inv in owned:
            if inv:
                plan.append((st, i, (u, w), (-nx / s2 + (u + x / s), -ny / s2 + (w + y / s))))
            elif q != 1 and u in corners_x and w in corners_y:
                plan.append((st, i, (u, w), (corners_x[u], corners_y[w])))
            else:
                plan.append((st, i, (u, w), (nx + (u - x) * q, ny + (w - y) * q)))
        keep_second = None
        if q != 1 and view.get("kind") == "model":
            plan += _custom_scale_flag(streams, layout, view)
            # the centre record keeps the scale as numerator and denominator (x, y, 0, num, den)
            orient_at = _orientation_at(streams, layout, view)
            second = reader.centre_record(streams[DEFINITION], orient_at, 100.0, 100.0)
            if second is None:
                second = orient_at + reader.ORIENT_POS[1]   # as before (checked below)
            keep_second = second + 16
            num, den = struct.unpack_from("<2d", streams[DEFINITION], second + 24)
            _require(den > 0 and abs(num / den - s) < 1e-12, "View %r: unmeasured scale record" % v["name"])
            ratio = Fraction(s2).limit_denominator(10000)
            _require(abs(ratio.numerator / ratio.denominator - s2) < 1e-9,
                     "View %r: use a scale that is a ratio of whole numbers, such as 1:3" % v["name"])
            plan.append((DEFINITION, second + 24, (num, den), (float(ratio.numerator), float(ratio.denominator))))
        if q != 1:
            foreign = [i for n, o in owned_all.items() if n != v["name"] for st, i, _, _, _ in o if st == DISPLAY]
            plan += [e for e in _scale_slots(streams, layout, view, owned, s, q, foreign)
                     if not (e[0] == DEFINITION and e[1] == keep_second)]
    if view_moves or view_scales:
        active = layout.get("active_sheet")
        mine = [o for o in outlines.values() if o[0] == active]
        if any(n in view_moves or n in view_scales for n, o in outlines.items() if o[0] == active):
            old = (min(b[0] for _, b, _ in mine), min(b[1] for _, b, _ in mine),
                   max(b[2] for _, b, _ in mine), max(b[3] for _, b, _ in mine))
            new = (min(b[0] for _, _, b in mine), min(b[1] for _, _, b in mine),
                   max(b[2] for _, _, b in mine), max(b[3] for _, _, b in mine))
            for stream, found in aggregates.items():
                for i, box in found:
                    if all(abs(a - b) < 1e-12 for a, b in zip(box, old)):
                        nx0, ny0, ax, ay = new
                        values = ((ax + nx0) / 2, (ay + ny0) / 2, 0., ax, ay, 0., nx0, ny0, 0.,
                                  math.hypot(ax - nx0, ay - ny0) / 2)
                        plan.append((stream, i, struct.unpack_from("<10d", streams[stream], i), values))
    return plan


def plan_moves(streams, layout, view_moves, halves=None):
    return plan_layout(streams, layout, view_moves, None, halves)


def plan_view_move(streams, layout, name, new_xy, half=None):
    """Plan for moving one view (see plan_moves)."""
    _require(any(v["name"] == name for v in layout["views"]), "View %r is not in the drawing" % name)
    return plan_moves(streams, layout, {name: new_xy}, {name: half} if half else None)


LEADER_DEPTH = True   # drwannmove-e2e-01 (chain 82, 0 FAIL)


def _view_note_spans(definition):
    from . import delnote, symedit
    from .mfc import renumber
    try:
        r = renumber.walk(definition)
        lists = delnote._view_note_items(r, definition, tuple(symedit.KINDS) if symedit.carry_on() else ())
    except Exception:
        return []
    return [span for _count_at, items in lists for span in items]


def _note_records(definition, text):
    token = reader._cstring_bytes(text)
    hits = []
    at = definition.find(token)
    while at >= 0:
        hits.append(at)
        at = definition.find(token, at + 1)
    return token, hits


def plan_note_move(streams, layout, text, new_xy):
    notes = [n for n in layout["notes"] if n["text"] == text]
    _require(len(notes) == 1, "Note %r: expected one note with this text" % text)
    note = notes[0]
    _require(note.get("exact") and note.get("position"), "Note %r: placement not read exactly" % text)
    definition = streams[DEFINITION]
    x, y = note["position"]
    nx, ny = new_xy
    token, hits = _note_records(definition, text)
    _require(len(hits) == 2, "Note %r: expected the two stored text records, found %d" % (text, len(hits)))
    plan = []
    first = hits[0] + len(token)
    px, py, pz = struct.unpack_from("<3d", definition, first)
    # pz: 0 on sheet notes; a leader note on a model view keeps the model depth of its attach point there
    # (ann-witness-09: 0.005 on RtPlate, 0.0135 on RT1), which SOLIDWORKS keeps when the note moves
    _require(abs(px - x) < 1e-12 and abs(py - y) < 1e-12 and (abs(pz) < 1e-12 or (LEADER_DEPTH and abs(pz) < 3)),
             "Note %r: placement moved" % text)
    plan.append((DEFINITION, first, (px, py), (nx, ny)))
    vec_at = hits[1] - 42
    u0, u1, u2, length = struct.unpack_from("<4d", definition, vec_at)
    _require(length > 1e-10 and abs(math.hypot(u0, u1, u2) - 1) < 1e-9,
             "Note %r: placement vector not found" % text)
    ox, oy, vz = x - u0 * length, y - u1 * length, -u2 * length
    vx, vy = nx - ox, ny - oy
    new_len = math.hypot(vx, vy, vz)
    _require(new_len > 1e-10, "Note %r: choose a position away from the placement origin" % text)
    plan.append((DEFINITION, vec_at, (u0, u1, u2, length), (vx / new_len, vy / new_len, vz / new_len, new_len)))
    display = streams.get(DISPLAY) or b""
    at = display.find(token)
    if at >= 40:
        bx, by, bz = struct.unpack_from("<3d", display, at - 40)
        if abs(bx - x) < 1e-12 and 0 <= y - by < 0.02 and abs(bz) < 1e-12:
            plan.append((DISPLAY, at - 40, (bx, by), (nx, by + ny - y)))
    return plan


def apply(streams, plan):
    out = {name: bytearray(streams[name]) for name in {p[0] for p in plan}}
    for stream, offset, old, new in plan:
        if isinstance(new, (bytes, bytearray)):
            _require(len(new) == len(old) and out[stream][offset:offset + len(old)] == old,
                     "A stored value changed while planning the save")
            out[stream][offset:offset + len(new)] = new
        else:
            struct.pack_into("<%dd" % len(new), out[stream], offset, *new)
    return {name: bytes(data) for name, data in out.items()}


def _span(entry):
    stream, offset, old, new = entry
    return range(offset, offset + (len(new) if isinstance(new, (bytes, bytearray)) else 8 * len(new)))


# Hooks for edits whose decoders come from elsewhere (Gemini's dimension reader, job G-DRW1):
# dimension_label_editor(definition: bytes, name: str, xy) -> bytes  (moves every stored copy of one label)
dimension_label_editor = None


def save_as(source, target, view_moves=None, note_moves=None, halves=None, note_texts=None, dimension_moves=None,
            view_scales=None):
    """Write ``target`` from ``source`` with views / notes moved (positions in metres), note texts changed
    ({old: new}, same length) and dimension labels moved ({name: xy}, needs the dimension editor hook).
    Returns a report dict. The source file is not changed; the target is replaced in one step (publish)."""
    from pathlib import Path
    payload, report = build(Path(source).read_bytes(), source, view_moves, note_moves, halves, note_texts,
                            dimension_moves, view_scales)
    publish(target, payload)
    return report


def publish(target, data):
    """Replace ``target`` with ``data`` in one step: a temp file beside it, then os.replace. Nothing is left
    behind on failure, and a reader never sees a half-written drawing."""
    import os
    import tempfile
    folder = os.path.dirname(os.path.abspath(str(target))) or "."
    fd, tmp = tempfile.mkstemp(prefix=".fw-", suffix=".tmp", dir=folder)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, str(target))
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def build(raw, source, view_moves=None, note_moves=None, halves=None, note_texts=None, dimension_moves=None,
          view_scales=None):
    """(payload bytes, report) for the edits of save_as, made on the drawing bytes ``raw`` in memory and read
    back; nothing is written. ``source``: the drawing's path (for the reader's messages only)."""
    from . import textedit
    target = source
    arch = container.parse(raw)
    streams = {n: arch.get(n) for n in STREAMS + (textedit.KEYWORDS,) if arch.get(n) is not None}
    layout = reader.read_streams(arch.get, str(source))
    plan = []
    for name in view_moves or {}:
        _require(any(v["name"] == name for v in layout["views"]), "View %r is not in the drawing" % name)
    snapped = _aux_moves(layout, view_moves) if view_moves else {}
    for name in view_scales or {}:
        _require(any(v["name"] == name for v in layout["views"]), "View %r is not in the drawing" % name)
        _require(0 < view_scales[name] < 1000, "View %r: scale must be positive" % name)
    plan += plan_layout(streams, layout, view_moves or {}, view_scales or {}, halves)
    for text, xy in (note_moves or {}).items():
        plan += plan_note_move(streams, layout, text, xy)
    replaced = {}
    for old, new in (note_texts or {}).items():
        try:
            edits, keywords = textedit.plan_note_text(streams, old, new)
        except textedit.TextRefused as exc:
            raise SaveRefused(str(exc))
        plan += edits
        streams[textedit.KEYWORDS] = keywords
        replaced[textedit.KEYWORDS] = keywords
    taken = set()
    for entry in plan:
        for k in _span(entry):
            _require((entry[0], k) not in taken, "Two edits claim the same stored value; save them one at a time")
            taken.add((entry[0], k))
    changed = apply(streams, plan)
    changed.update(replaced)
    if dimension_moves:
        _require(dimension_label_editor is not None,
                 "Moving dimensions is not saved as SOLIDWORKS yet (the dimension reader is not installed)")
        definition = changed.get(DEFINITION, streams[DEFINITION])
        for name, xy in dimension_moves.items():
            definition = dimension_label_editor(definition, name, xy)
        changed[DEFINITION] = definition
    payload = container.repack(arch, changed) if changed else raw
    check = reader.read_streams(container.parse(payload).get, str(target))
    got = {v["name"]: v["position"] for v in check["views"]}
    for name, xy in (view_moves or {}).items():
        _require(all(abs(a - b) < 1e-12 for a, b in zip(got[name], xy)), "Readback of view %r failed" % name)
    gots = {v["name"]: v["scale"] for v in check["views"]}
    for name, sc in (view_scales or {}).items():
        _require(abs(gots[name] - sc) < 1e-12, "Readback of view %r scale failed" % name)
    gotn = {n["text"]: n["position"] for n in check["notes"]}
    renamed = dict(note_texts or {})
    for text, xy in (note_moves or {}).items():
        key = renamed.get(text, text)
        _require(key in gotn and all(abs(a - b) < 1e-12 for a, b in zip(gotn[key], xy)),
                 "Readback of note %r failed" % text)
    for old, new in renamed.items():
        _require(new in gotn and old not in gotn, "Readback of note text %r failed" % new)
    return payload, {"changed_values": len(plan), "plan": [(e[0], e[1]) for e in plan],
            "note_texts": renamed, "dimension_moves": sorted(dimension_moves or {}),
            "verified_in_solidworks": False, "aux_snapped": snapped}
