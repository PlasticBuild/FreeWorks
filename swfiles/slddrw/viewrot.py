# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDDRW: a drawing view rotated on the sheet (Rotate View).

ON since drwrot-e2e-01 (chain 90, 0 FAIL); with ENABLED = False saveguard refuses the edit in plain words.

Measured on drwprops-w02-c W69 (SOLIDWORKS's own save with the isometric Drawing View4 rotated by 30 degrees, on
RtPlate, RtBlock, MkPin and the R10 cylinder). The view turns about its centre c = (x, y), counter-clockwise by a.
With C = cos a, S = sin a, SOLIDWORKS writes, in the view's record:
- its moDrawingRefPlnData_c: the first transform gets a rotation (flag 1, then C, -S, 0, S, C, 0, -z, 0, 1, where z is the
  signed zero at +18 of the object, which becomes +0.0) and the
  translation -(C x + S y), S x - C y; the second transform gets the inverse rotation (C, S, 0, -S, C, 0, 0, 0, 1);
- its first moUnitComponent_c: the same first transform at +99; byte +147 0x67 -> 0x68 (the only value measured);
- its second moUnitComponent_c: the model-to-sheet matrix M (+355; its copy at +567 has no offset) becomes M Rz with
  Rz = (C, S, 0; -S, C, 0; 0, 0, 1), its sheet offset t becomes c + (t - c) Rz (z kept); the view's outline box
  (+672), the same box less the 5.94 mm margin (+704, again at +1254) are the rotated view's; the angle (+1009);
- its moAbsoluteRefPlnData_c: byte +59 0 -> 1, the double at +75 (2.8e-17) -> 0.
Everything else that differs is save noise (counters, last bits of recomputed doubles, the sheet extent). The view
caches are dropped so SOLIDWORKS redraws them, as for an added view. The new outline is the rotated geometry's box:
fcbridge passes the one FreeCAD draws; without it the rotated old box is used (larger; SOLIDWORKS's check decides).
Refused, in plain words: a view other views are projected from (SOLIDWORKS re-lays its children: W68), a view
rotated already, a layout other than the measured one, a drawing the native walk does not read.
"""
import math
import struct

ENABLED = True       # drwrot-e2e-01 (chain 90): SOLIDWORKS opens our rotations as its own, 16/16 on 4 parts
NOTES = True         # plain notes in the turned view keep their bytes: drwrotnote-e2e-01 (chain 98) PASS
DIMS = False         # reference distance dimensions turned with the view (drwrot-w01 W77); on after a SOLIDWORKS check
LEADERS = True       # leader notes turned with the view (W75): drwrotnote-e2e-02 (SW chain 102) 0 FAIL on 4 files
DEFINITION = "Contents/Definition"
MARGIN = 0.00594      # outline box less this = the inner box (measured: 4 parts, W00 and W69)
A_FLAGS, A_FLAG_IN, A_FLAG_OUT = 147, 0x67, 0x68
XFORM = 1 + 72 + 32
OUTLINE_TOL = 1e-6    # metres on the sheet: FreeCAD's geometry box vs the view's stored one


class RotateRefused(Exception):
    pass


def _require(ok, why):
    if not ok:
        raise RotateRefused(why)


def _objects(definition, view):
    from .mfc import renumber
    from .mfc.walker import WalkError
    try:
        r = renumber.walk(definition)
    except WalkError as exc:
        raise RotateRefused("view %s: this drawing holds items the native save does not read yet (%s)"
                            % (view["name"], str(exc).split(" at ")[0]))
    objs = sorted((o, c) for _i, (c, o) in r.objects.items())
    starts = [o for o, c in objs if c.endswith("View") and c != "moDrSheet"]
    rec = view.get("record")
    _require(rec is not None, "view %s: its record was not found" % view["name"])
    start = max((s for s in starts if s <= rec), default=None)
    _require(start is not None, "view %s: its record was not found" % view["name"])
    end = min((s for s in starts if s > start), default=len(definition))
    inside = [(o, c) for o, c in objs if start < o < end]

    def first(cls, n=1):
        found = [o for o, c in inside if c == cls]
        _require(len(found) >= n, "view %s: this view's layout is not the measured one" % view["name"])
        return found[:n]
    return first("moDrawingRefPlnData_c")[0], first("moUnitComponent_c", 2), first("moAbsoluteRefPlnData_c")[0]


def _active_sketch(definition):
    """Offset of the drawing's uoSketch (the sketch of the view last active: the last view a note was added in)."""
    from .mfc import renumber
    r = renumber.walk(definition)
    found = [o for _i, (c, o) in r.objects.items() if c == "uoSketch"]
    return found[0] if len(found) == 1 else None


def _d(data, at, n=1):
    v = struct.unpack_from("<%dd" % n, data, at)
    return v if n > 1 else v[0]


def angle(definition, view):
    """The view's rotation on the sheet in radians (counter-clockwise), 0.0 for an unrotated view; None when the
    view's layout is not the measured one."""
    try:
        drp, (ua, ub), arp = _objects(definition, view)
    except RotateRefused:
        return None
    d = definition
    t1 = drp + 50
    if d[t1] not in (0, 1) or d[ua + 99] != d[t1] or _d(d, ub + 1246) != -2.0:
        return None
    a = _d(d, ub + 1009)
    if d[t1] == 0:
        return 0.0 if a == 0.0 else None
    c, s = _d(d, t1 + 1), _d(d, t1 + 25)       # the first transform: (C, -S, 0, S, C, ...)
    return a if abs(math.cos(a) - c) < 1e-9 and abs(math.sin(a) - s) < 1e-9 else None


def _turn_view_notes(definition, layout, view, angle):
    """New Definition with the leader notes of ``view`` turned with it (drwrot-w01 W75): every stored copy of a
    note's attach point goes round the view centre, and its text moves by the same step (the attach-to-text vector
    is kept). Plain notes in the view keep their bytes (W73)."""
    import struct
    from . import delnote, viewnote
    from .mfc import renumber
    notes = [n for n in layout.get("notes") or () if n.get("view") == view["name"] and n.get("attach")]
    if not notes:
        return definition
    x, y = view["position"]
    c, s = math.cos(angle), math.sin(angle)
    r = renumber.walk(definition)
    items = [ab for _count_at, its in delnote._view_note_items(r, definition, ()) for ab in its]
    out = bytearray(definition)
    for n in notes:
        span = [(a, b) for a, b in items if n.get("record") is not None and a <= n["record"] < b]
        _require(len(span) == 1, "view %s: note %r could not be matched to its record" % (view["name"], n["text"]))
        a, b = span[0]
        try:
            first, (px, py), _vec_at, (u0, u1, _u2, length) = viewnote._note_place(bytes(out), n["text"], a, b)
        except ValueError as exc:
            raise RotateRefused("view %s: %s" % (view["name"], exc))
        ax, ay = px - u0 * length, py - u1 * length
        nax, nay = x + (ax - x) * c - (ay - y) * s, y + (ax - x) * s + (ay - y) * c
        dx, dy = nax - ax, nay - ay
        moved = 0
        for i in range(a, b - 15):
            u, v = struct.unpack_from("<2d", out, i)
            if abs(u - ax) < 1e-9 and abs(v - ay) < 1e-9 and i != first:
                struct.pack_into("<2d", out, i, nax, nay)
                moved += 1
        _require(moved > 0, "view %s: the attach point of note %r was not found" % (view["name"], n["text"]))
        struct.pack_into("<2d", out, first, px + dx, py + dy)
    return bytes(out)


_DIM_CLASSES = ("moDisplayDistanceDim_c", "moDisplayRadialDim_c", "moDisplayAngularDim_c")


def _view_dimensions(definition, view):
    """[(display class, handle class, label offset)] for the dimensions stored in ``view``'s record: the label
    (x, y, z on the sheet) is display_dim's f64(3)."""
    from .mfc import walker, grammar, grammar_more, grammar_dims  # noqa: F401  (registers the classes)
    found = []
    orig = {k: grammar.G[k] for k in _DIM_CLASSES}

    def wrap(fn):
        def g(r):
            rec = {"label": None, "handle": None}
            f64, ptr = r.f64, r.ptr

            def f(n=1):
                if n == 3 and rec["label"] is None:
                    rec["label"] = r.p
                return f64(n)

            def q(*a, **k):
                at = r.p
                res = ptr(*a, **k)
                if rec["handle"] is None and "moFavoriteHandle_c" not in (k.get("want") or ()) and res \
                        and "DimHandle" in r.objects[res[1]][0]:
                    rec["handle"] = r.objects[res[1]][0]
                return res
            r.f64, r.ptr = f, q
            try:
                fn(r)
            finally:
                r.f64, r.ptr = f64, ptr
            found.append((r.objects[r.owner[-1]][0], rec["handle"], rec["label"]))
        return g
    for k in _DIM_CLASSES:
        grammar.G[k] = wrap(orig[k])
    try:
        from .mfc import renumber
        r = renumber.walk(definition)
    finally:
        for k in _DIM_CLASSES:
            grammar.G[k] = orig[k]
    objs = sorted((o, c) for _i, (c, o) in r.objects.items())
    starts = [o for o, c in objs if c.endswith("View") and c != "moDrSheet"]
    rec = view.get("record")
    start = max((st for st in starts if st <= rec), default=None)
    end = min((st for st in starts if st > (start if start is not None else rec)), default=len(definition))
    return [(c, h, at) for c, h, at in found if at is not None and start is not None and start < at < end]


def _turn_view_dimensions(definition, view, angle):
    """New Definition with the reference distance dimensions of ``view`` turned with it (drwrot-w01 W77): the
    label goes round the view centre (z kept); everything else keeps its bytes (SOLIDWORKS recomputes the lines).
    Other dimensions (model, radial, angular: not measured turned) are refused, and all of them while DIMS is off."""
    dims = _view_dimensions(definition, view)
    if not dims:
        return definition
    _require(DIMS, "view %s has %d dimension%s: turning them with the view is not saved yet"
             % (view["name"], len(dims), "" if len(dims) == 1 else "s"))
    bad = [c for c, h, _at in dims if c != "moDisplayDistanceDim_c" or h != "moRefDimHandle_c"]
    _require(not bad, "view %s: turning a %s with the view is not saved yet (only reference distance dimensions "
                      "were measured)" % (view["name"], "model or radial or angular dimension"))
    x, y = view["position"]
    c, s = math.cos(angle), math.sin(angle)
    out = bytearray(definition)
    for _c, _h, at in dims:
        lx, ly = _d(definition, at, 2)
        struct.pack_into("<2d", out, at, x + (lx - x) * c - (ly - y) * s, y + (lx - x) * s + (ly - y) * c)
    return bytes(out)


def rotate(definition, view, angle, outline=None):
    """New Definition body with ``view`` turned counter-clockwise by ``angle`` (radians) about its centre.
    ``outline``: the rotated view's outline box (x0, y0, x1, y1) on the sheet; or a function ``extent(u, v)`` giving
    (min, max) of p.u and of p.v over the part's model points p (metres), u and v being the sheet x and y
    directions in model space: the box is then SOLIDWORKS's (t + k (p M), measured: = its own to 1e-15 on the W69
    block); or None: the rotated old box (larger)."""
    name = view["name"]
    x, y = view["position"]
    drp, (ua, ub), arp = _objects(definition, view)
    d = definition
    # the measured layout: no rotation yet, the transforms where SOLIDWORKS keeps them
    t1 = drp + 50
    t2 = t1 + 33 + 64
    _require(d[t1] == 0 and d[t2] == 0 and d[ua + 99] == 0,
             "view %s is rotated already: rotating it again is not saved yet" % name)
    sc = _d(d, t1 + 25)                     # the view scale (translation is stored times it)
    _require(sc > 0 and max(abs(_d(d, t1 + 1) + x * sc), abs(_d(d, t1 + 9) + y * sc)) < 1e-12
             and d[ua + 100:ua + 132] == d[t1 + 1:t1 + 33]
             and _d(d, t2 + 1, 4) == (0.0, 0.0, 0.0, 1.0),
             "view %s: this view's layout is not the measured one" % name)
    _require(d[ua + A_FLAGS] == A_FLAG_IN,
             "view %s: rotating this kind of view is not saved yet (only measured on isometric views)" % name)
    _require(d[ub + 354] == 1 and d[ub + 355:ub + 427] == d[ub + 567:ub + 639]
             and max(abs(a - b) for a, b in zip(_d(d, ub + 736, 2), (x, y))) < 1e-12
             and _d(d, ub + 1009) == 0.0 and _d(d, ub + 1246) == -2.0 and d[ub + 704:ub + 736] == d[ub + 1254:ub + 1286],
             "view %s: this view's layout is not the measured one" % name)
    _require(_d(d, ub + 451) > 0, "view %s: this view's layout is not the measured one" % name)
    _require(d[arp + 59] == 0 and abs(_d(d, arp + 75)) < 1e-15, "view %s: this view's layout is not the measured one"
             % name)
    box = _d(d, ub + 672, 4)
    inner = _d(d, ub + 704, 4)
    _require(all(abs(a - b - m) < 1e-9 for a, b, m in zip(inner, box, (MARGIN, MARGIN, -MARGIN, -MARGIN))),
             "view %s: this view's layout is not the measured one" % name)
    c, s = math.cos(angle), math.sin(angle)
    z0 = _d(d, drp + 18)                    # a zero whose sign SOLIDWORKS moves into the rotation (then +0.0)
    _require(z0 == 0.0, "view %s: this view's layout is not the measured one" % name)
    zt = _d(d, t1 + 17)                     # z of the translation (0.0 or -0.0) and the scale, kept
    fwd = struct.pack("<B13d", 1, c, -s, 0.0, s, c, 0.0, -z0, 0.0, 1.0, -(c * x + s * y) * sc, (s * x - c * y) * sc,
                      zt, sc)
    inv = struct.pack("<B9d", 1, c, s, 0.0, -s, c, 0.0, 0.0, 0.0, 1.0) + d[t2 + 1:t2 + 33]
    m = _d(d, ub + 355, 9)
    tx, ty, tz = _d(d, ub + 427, 3)
    rows = [m[0:3], m[3:6], m[6:9]]
    new_m = [v for r in rows for v in (r[0] * c - r[1] * s, r[0] * s + r[1] * c, r[2])]
    dx, dy = tx - x, ty - y
    new_t = (x + dx * c - dy * s, y + dx * s + dy * c, tz)
    if callable(outline):                   # sheet point = t + k (p M); the inner box is the geometry's box
        k = _d(d, ub + 451)
        extent = outline

        def box_of(mm, tt):
            (ux0, ux1), (vy0, vy1) = extent(tuple(mm[0::3]), tuple(mm[1::3]))
            return tt[0] + k * ux0, tt[1] + k * vy0, tt[0] + k * ux1, tt[1] + k * vy1
        # the geometry must give the unrotated view's own box first (same part, same coordinates), else the
        # rotated old box is used
        try:
            outline = None
            if max(abs(a - b) for a, b in zip(box_of(m, (tx, ty)), inner)) < OUTLINE_TOL:
                b = box_of(new_m, new_t)
                outline = (b[0] - MARGIN, b[1] - MARGIN, b[2] + MARGIN, b[3] + MARGIN)
        except Exception:                   # FreeCAD could not measure the part: the rotated old box
            outline = None
    if outline is None:                     # the rotated old box: contains the rotated view
        hx0, hx1, hy0, hy1 = x - box[0], box[2] - x, y - box[1], box[3] - y
        corners = [(px * c - py * s, px * s + py * c) for px in (-hx0, hx1) for py in (-hy0, hy1)]
        outline = (x + min(p[0] for p in corners), y + min(p[1] for p in corners),
                   x + max(p[0] for p in corners), y + max(p[1] for p in corners))
    _require(outline[0] < x < outline[2] and outline[1] < y < outline[3], "view %s: the rotated outline is not "
             "around the view's centre" % name)
    new_inner = (outline[0] + MARGIN, outline[1] + MARGIN, outline[2] - MARGIN, outline[3] - MARGIN)
    # the drawing's active sketch, when it is this view's (its offset = the view centre, its scale = the view's):
    # SOLIDWORKS gives it the inverse rotation (drwrot-w01 W73/W75: a note added in the view before it was turned)
    us = _active_sketch(d)
    sk = None
    if us is not None:
        hdr = 14 if d[us:us + 2] == b"\xff\xff" else 2
        sk = us + hdr + 4
        _require(d[sk] in (0, 1), "view %s: this drawing's active sketch is not the measured one" % name)
        if d[sk] == 1 or max(abs(_d(d, sk + 1) - x), abs(_d(d, sk + 9) - y)) > 1e-12 or _d(d, sk + 25) != _d(d, ub + 451):
            sk = None                       # another view's sketch (W69), or turned already: left as it is
    out = bytearray(d)
    # same-length edits first (offsets before any insert), then the inserts from the end backwards
    out[ua + A_FLAGS] = A_FLAG_OUT
    mt = struct.pack("<12d", *new_m, *new_t)
    out[ub + 355:ub + 451] = mt
    out[ub + 567:ub + 639] = mt[:72]        # the matrix only: this copy's offset stays 0
    out[ub + 672:ub + 704] = struct.pack("<4d", *outline)
    out[ub + 704:ub + 736] = struct.pack("<4d", *new_inner)
    out[ub + 1254:ub + 1286] = struct.pack("<4d", *new_inner)
    out[ub + 1009:ub + 1017] = struct.pack("<d", angle)
    out[drp + 18:drp + 26] = struct.pack("<d", 0.0)
    out[arp + 59] = 1
    out[arp + 75:arp + 83] = struct.pack("<d", 0.0)
    assert drp < ua < ub and arp > ua
    if sk is not None:
        assert sk > arp
        out[sk:sk + 1] = struct.pack("<B9d", 1, c, s, 0.0, -s, c, 0.0, 0.0, 0.0, 1.0)
    out[ua + 99:ua + 132] = fwd             # +72 at ua (after drp's edits below, which come first in the file)
    out[t2:t2 + 33] = inv
    out[t1:t1 + 33] = fwd
    return bytes(out)


def apply(raw, layout, edits, outlines=None):
    """Container bytes with views rotated. edits: {view name: angle in radians, counter-clockwise}; outlines:
    {view name: rotated outline box} from FreeCAD, optional. The view caches are dropped (SOLIDWORKS redraws)."""
    if not edits:
        return raw
    _require(ENABLED, "rotating views is not saved yet")
    from ..sldasm import container
    from . import caches
    definition = container.parse(raw).get(DEFINITION)
    # r9b: kinds the walk reads but no SOLIDWORKS witness has checked under an edit (renumber.UNVERIFIED): the
    # same refusal as dimdelete, addnote, delnote, delview, adddetail, addsection
    from .mfc import renumber
    from .mfc.walker import WalkError
    try:
        kinds = renumber.unverified(renumber.walk(definition))
    except WalkError:
        kinds = []      # the per-view walk below gives the plain refusal
    _require(not kinds, "rotating views is not saved yet for a drawing that also has %s (not checked against "
             "SOLIDWORKS yet)" % ", ".join(kinds))
    views = {v["name"]: v for v in layout["views"]}
    for name in sorted(edits, key=lambda n: -(views.get(n, {}).get("record") or 0)):
        v = views.get(name)
        _require(v is not None and v.get("position"), "view %s is not in the drawing" % name)
        _require(not any(o.get("parent") == name for o in layout["views"]),
                 "view %s has views projected from it: rotating it is not saved yet" % name)
        # notes (plain or with a leader) keep their bytes: SOLIDWORKS stores them in the view and turns them with it
        # (drwrot-w01 W73/W75 = ours). Dimensions and symbols are not measured turned yet.
        tied = [a for k in (("symbols",) if NOTES else ("notes", "symbols"))
                for a in layout.get(k) or () if a.get("view") == name]
        tied += [n for n in layout.get("notes") or () if NOTES and not LEADERS and n.get("view") == name
                 and n.get("attach")]
        _require(not tied, "view %s has %d annotation%s attached (%s): turning them with the view is not saved yet"
                 % (name, len(tied), "" if len(tied) == 1 else "s",
                    "dimensions, symbols" if NOTES else "notes, dimensions, symbols"))
        if abs(edits[name]) < 1e-12:
            continue
        definition = rotate(definition, v, edits[name], (outlines or {}).get(name))
        if NOTES and LEADERS:
            definition = _turn_view_notes(definition, layout, v, edits[name])
        definition = _turn_view_dimensions(definition, v, edits[name])
    return caches.added_view_payload(raw, {DEFINITION: definition})
