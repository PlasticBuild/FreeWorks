# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDDRW: a drawing view hidden or shown again (Hide View / Show View).

OFF until SOLIDWORKS opens our saves (ENABLED = False): while off, saveguard refuses the edit in plain words.

Measured on drwprops-w02-c (SOLIDWORKS's own one-edit saves; W67 = front view Drawing View1 hidden, on RtPlate,
RtBlock, MkPin and the R10 cylinder: scales 1:1, 1:2, 1:5, 1:2). A view's Definition record holds two
moUnitComponent_c objects, A then B. Hiding the view:
- A +147: 0x69 -> 0x68 (the only value measured; others are refused);
- B +167: 0 -> 1;
- 68 bytes inserted at B +488: u16 2, the view's sheet point (x, y, 0, 1.0), u16 0, then the view's model offset
  (B +100: tx, ty, tz) times its scale denominator k (B +472), and k.
Nothing else changes but save noise (save counters, moEdgeRef_c ids, KeyWords view order, the sheet extent box, a
view double 0.016) and the view caches, which SOLIDWORKS redraws: DisplayLists and VBLists are dropped as for an
added view (caches.added_view_payload). Showing a hidden view undoes exactly these edits (W67 -> W00).
A rotated view (B +99 = 1, a rotation matrix follows) is refused: not measured hidden.
"""
import struct

ENABLED = True       # drwhide-e2e-01 (chain 88): SOLIDWORKS opens our hides and shows as its own, 8/8 on 4 parts
DEFINITION = "Contents/Definition"
A_FLAGS = 147
B_HIDDEN = 167
B_ROTATED = 99
B_OFFSET = 100
B_CENTRE = 448
B_INSERT = 488
BLOCK = 68
SHOWN_FLAG = 0x69


class HideRefused(Exception):
    pass


def _require(ok, why):
    if not ok:
        raise HideRefused(why)


def _units(definition, view):
    """(A, B): the first two moUnitComponent_c offsets in the record of ``view`` (a layout view)."""
    from .mfc import renumber
    from .mfc.walker import WalkError
    try:
        r = renumber.walk(definition)
    except WalkError as exc:
        raise HideRefused("view %s: this drawing holds items the native save does not read yet (%s)"
                          % (view["name"], str(exc).split(" at ")[0]))
    objs = sorted((o, c) for _i, (c, o) in r.objects.items())
    starts = [o for o, c in objs if c.endswith("View") and c != "moDrSheet"]
    rec = view.get("record")
    _require(rec is not None, "view %s: its record was not found" % view["name"])
    start = max((s for s in starts if s <= rec), default=None)
    _require(start is not None, "view %s: its record was not found" % view["name"])
    end = min((s for s in starts if s > start), default=len(definition))
    units = [o for o, c in objs if c == "moUnitComponent_c" and start < o < end]
    _require(len(units) >= 2, "view %s: this view's layout is not the measured one" % view["name"])
    return units[0], units[1]


def is_hidden(definition, view):
    a, b = _units(definition, view)
    return definition[b + B_HIDDEN] == 1


def _check_common(definition, view, a, b):
    x, y = view["position"]
    _require(definition[b + B_ROTATED] == 0, "view %s is rotated: hiding or showing it is not saved yet" % view["name"])
    cx, cy, cz, k = struct.unpack_from("<4d", definition, b + B_CENTRE)
    one = struct.unpack_from("<d", definition, b + B_CENTRE + 32)[0]
    _require(abs(cx - x) < 1e-12 and abs(cy - y) < 1e-12 and cz == 0 and k > 0 and one == 1.0,
             "view %s: this view's layout is not the measured one" % view["name"])
    return x, y, k


def hide(definition, view):
    """New Definition body with ``view`` hidden."""
    a, b = _units(definition, view)
    # drwcensus r3: a flag byte other than 0 / 1 is a layout not measured (e.g. projected views, where this offset
    # reads 206), not a view that is already hidden or shown
    _require(definition[b + B_HIDDEN] in (0, 1), "view %s: this view's layout is not the measured one" % view["name"])
    _require(definition[b + B_HIDDEN] == 0, "view %s is hidden already" % view["name"])
    _require(definition[a + A_FLAGS] == SHOWN_FLAG,
             "view %s: hiding this kind of view is not saved yet (only measured on model views)" % view["name"])
    x, y, k = _check_common(definition, view, a, b)
    tx, ty, tz = struct.unpack_from("<3d", definition, b + B_OFFSET)
    block = (struct.pack("<H4d", 2, x, y, 0.0, 1.0) + struct.pack("<H4d", 0, tx * k, ty * k, tz * k, k))
    assert len(block) == BLOCK
    out = bytearray(definition)
    out[a + A_FLAGS] = SHOWN_FLAG - 1
    out[b + B_HIDDEN] = 1
    out[b + B_INSERT:b + B_INSERT] = block
    return bytes(out)


def show(definition, view):
    """New Definition body with the hidden ``view`` shown again (the inverse of hide)."""
    a, b = _units(definition, view)
    # drwcensus r3: a flag byte other than 0 / 1 is a layout not measured (e.g. projected views, where this offset
    # reads 206), not a view that is already hidden or shown
    _require(definition[b + B_HIDDEN] in (0, 1), "view %s: this view's layout is not the measured one" % view["name"])
    _require(definition[b + B_HIDDEN] == 1, "view %s is not hidden" % view["name"])
    _require(definition[a + A_FLAGS] == SHOWN_FLAG - 1,
             "view %s: showing this kind of view is not saved yet (only measured on model views)" % view["name"])
    x, y, k = _check_common(definition, view, a, b)
    blk = definition[b + B_INSERT:b + B_INSERT + BLOCK]
    tx, ty, tz = struct.unpack_from("<3d", definition, b + B_OFFSET)
    u0, bx, by, bz, one = struct.unpack_from("<H4d", blk, 0)
    u1, ox, oy, oz, kk = struct.unpack_from("<H4d", blk, 34)
    _require(u0 == 2 and u1 == 0 and abs(bx - x) < 1e-12 and abs(by - y) < 1e-12 and bz == 0 and one == 1.0
             and kk == k and max(abs(ox - tx * k), abs(oy - ty * k), abs(oz - tz * k)) < 1e-12,
             "view %s: its hidden record is not the measured one" % view["name"])
    out = bytearray(definition)
    del out[b + B_INSERT:b + B_INSERT + BLOCK]
    out[a + A_FLAGS] = SHOWN_FLAG
    out[b + B_HIDDEN] = 0
    return bytes(out)


def apply(raw, layout, edits):
    """Container bytes with views hidden or shown. edits: {view name: True (hide) or False (show)}. The view
    caches are dropped so SOLIDWORKS redraws them (it does the same on its own save)."""
    if not edits:
        return raw
    _require(ENABLED, "hiding or showing views is not saved yet")
    from ..sldasm import container
    from . import caches
    definition = container.parse(raw).get(DEFINITION)
    views = {v["name"]: v for v in layout["views"]}
    # later records first: an insert or removal moves every offset after it
    for name in sorted(edits, key=lambda n: -(views.get(n, {}).get("record") or 0)):
        v = views.get(name)
        _require(v is not None and v.get("position"), "view %s is not in the drawing" % name)
        definition = hide(definition, v) if edits[name] else show(definition, v)
    return caches.added_view_payload(raw, {DEFINITION: definition})
