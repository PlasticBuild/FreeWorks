# SPDX-License-Identifier: LGPL-2.1-or-later
"""Center marks added to a native drawing (.slddrw) without SOLIDWORKS: a copy of a mark the drawing has.

Measured on ann-witness-02 W02 (SOLIDWORKS Insert > Center Mark on a hole of RtPlate-A08 that already had one,
against the W00 resave). A center mark is one display object (moDisplayCenterMarkSym_c) in its view's center mark
list (moCompProfile_c, u16 count), and two lines and four points in a sketch of that view. SOLIDWORKS's added mark:
  - is written after the view's other marks, count +1;
  - holds the same edge reference chain (moGeneralCurveRef_w ... moEdgeRef_c and its surface ids) as the other
    marks on that circle, byte for byte: the edge id (moEdgeRef_c u32 at body + 16) is SOLIDWORKS's id of that
    model edge in this save, and marks on another circle carry another id;
  - differs from them only in its name (DetailItem<n>, one more than any DetailItem of the drawing), the point on
    the circle it is attached to (model x y z, sheet x y z and the edge parameter, in the point, the attach data
    and the reference data), its annotation number (the drawing's annotation counter, the last moView_c's u32 at
    addnote.COUNTER_AT, which goes up by one), the "first on this edge" flag (0) and the record indices of its two
    lines;
  - adds its four points and two lines after the sketch's other records (point ids as a group of four after the
    highest, line ids after the last), with the next point / line ids +4 / +2 and the sketch's edit count +2.
Re-checked on ann-witness-04 W02 (RtPlate-A12, a mark added in a view of the second sheet). So FreeWorks adds a mark
on a circle a mark of the same view is already on, and copies that mark (the copy goes into the copied mark's view). Whether SOLIDWORKS
also finds another circle from the stored geometry (a copy given another hole's points) is what K03 of
drw-cmarkadd-open-01 asks. Nothing calls this from Save As yet; ENABLED stays off until that open check passes."""
import math
import struct

from ..sldasm import container
from . import addnote, caches, cmarkedit, dimadd
from .mfc import insert, renumber
from .mfc.walker import WalkError

ENABLED = False
DEFINITION = cmarkedit.DEFINITION
POINT_REC, LINE_REC = 47 + 95, 47 + 45       # record sizes of a mark's points and lines (no model reference)


class CenterMarkAddRefused(Exception):
    pass


def _cstr(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16-le")


def _parents(a):
    parent = {}
    for o, sites in a.children.items():
        for _at, kind, x in sites:
            if kind == "new":
                parent[x] = o
    return parent


def _detail_numbers(data):
    """Every DetailItem<n> number named in the stream."""
    out, key = [], _cstr("DetailItem")[:3]
    i = data.find(key)
    while i >= 0:
        n = data[i + 3]
        try:
            s = data[i + 4:i + 4 + 2 * n].decode("utf-16-le")
        except UnicodeDecodeError:
            s = ""
        if s.startswith("DetailItem") and s[10:].isdigit():
            out.append(int(s[10:]))
        i = data.find(key, i + 1)
    return out


def _replace(block, old, new, what):
    """Every occurrence of the doubles old (packed) in block becomes new; at least one must be there."""
    o, n = struct.pack("<%dd" % len(old), *old), struct.pack("<%dd" % len(new), *new)
    hits, i = [], block.find(o)
    while i >= 0:
        hits.append(i)
        i = block.find(o, i + 1)
    if not hits:
        raise CenterMarkAddRefused("not the measured layout (%s)" % what)
    for i in hits:
        block[i:i + len(n)] = n
    return len(hits)


def definition_add(data, copy_of, point):
    """(new Definition, new name): a copy of center mark copy_of attached at point = (model xyz, sheet xyz, edge
    parameter) on the same circle (metres, radians)."""
    try:
        found, r, a = cmarkedit.marks(data)
    except WalkError as exc:
        raise CenterMarkAddRefused("adding center marks is not saved yet for this drawing (it holds items the "
                                   "native save does not read yet: %s)" % str(exc).split(" at ")[0])
    except cmarkedit.CenterMarkRefused as exc:
        raise CenterMarkAddRefused(str(exc))
    kinds = renumber.unverified(r)
    if kinds:
        raise CenterMarkAddRefused("adding center marks is not saved yet for a drawing that also has %s"
                                   % ", ".join(kinds))
    if copy_of not in found:
        raise CenterMarkAddRefused("center mark %s is not in the drawing" % copy_of)
    disp, owner = found[copy_of]
    counts = {o: off for k, off, o in r.notes if k == "cmark_count"}
    if a.name.get(owner) != "moCompProfile_c" or owner not in counts:
        raise CenterMarkAddRefused("center mark %s is not in a view's center mark list" % copy_of)
    parent = _parents(a)

    def view_of(x):
        while x in parent:
            x = parent[x]
            if a.name[x] in cmarkedit.VIEWS:
                return x
        return None

    sketches = cmarkedit._sketches(r, a, view_of)
    try:
        so, sk, lines, pts = cmarkedit._mark_lines(data, a, r, disp, sketches, view_of, copy_of)
    except cmarkedit.CenterMarkRefused as exc:
        raise CenterMarkAddRefused(str(exc))
    sub = sorted(a.subtree(disp), key=lambda o: a.tag_at[o])
    names = [a.name[o] for o in sub]
    if names.count("moParametricPoint_c") != 1 or names.count("moEdgeRef_c") != 1 or \
            names.count("moDisplayCmarkNode_c") != 1 or names.count("moAttachPointData_c") != 1:
        raise CenterMarkAddRefused("only marks on an edge of a part view are copied yet")
    s, e = a.tag_at[disp], r.ends[disp]
    block, sites, host, norm = dimadd.span_block(data, r, s, e)
    pp = a.body_at[[o for o in sub if a.name[o] == "moParametricPoint_c"][0]]
    old_model, old_sheet = struct.unpack_from("<3d", data, pp), struct.unpack_from("<3d", data, pp + 24)
    old_t = struct.unpack_from("<d", data, pp + 103)[0]
    model, sheet, t = point
    if len(model) != 3 or len(sheet) != 3:
        raise CenterMarkAddRefused("a center mark point needs model and sheet x, y, z")
    _replace(block, old_model, model, "point on the circle")
    _replace(block, old_sheet, sheet, "point on the sheet")
    _replace(block, (old_t,), (t,), "edge parameter")
    # the "first mark on this edge" flag (81 bytes before the attach data) and the annotation number (52 before):
    # the drawing's annotation counter (the last moView_c's u32 at addnote.COUNTER_AT), which goes up by one
    fb = a.tag_at[[o for o in sub if a.name[o] == "moAttachPointData_c"][0]]
    new = "DetailItem%d" % (max(_detail_numbers(data) + [0]) + 1)
    views = [o for oi, (c, o) in r.objects.items() if c == "moView_c"]
    if not views:
        raise CenterMarkAddRefused("not the measured layout (annotation counter)")
    counter = max(views) + addnote.COUNTER_AT
    number = struct.unpack_from("<I", data, counter)[0]
    flag_at = norm(fb - s) - FLAG_BEFORE     # in the block (class declarations there are 2-byte references)
    num_at = norm(fb - s) - NUMBER_BEFORE
    if block[flag_at] not in (0, 1) or not 0 < struct.unpack_from("<H", block, num_at)[0] < number < 0x10000:
        raise CenterMarkAddRefused("not the measured layout (annotation number)")
    block[flag_at] = 0
    struct.pack_into("<H", block, num_at, number)
    # its two lines: the next record indices of the sketch
    nb = a.body_at[[o for o in sub if a.name[o] == "moDisplayCmarkNode_c"][0]]
    nl, npnt = len(sk.lines), len(sk.points)
    struct.pack_into("<2I", block, norm(nb + 34 - s), nl, nl + 1)
    # the name (the first string of the mark's node name)
    nn = a.body_at[[o for o in sub if a.name[o] == "moNodeName_c"][0]]
    old_c, new_c = _cstr(copy_of), _cstr(new)
    at = norm(nn - s)
    if bytes(block[at:at + len(old_c)]) != old_c:
        raise CenterMarkAddRefused("not the measured layout (mark name)")
    grow = len(new_c) - len(old_c)
    block[at:at + len(old_c)] = new_c
    sites = [(o + grow if o > at else o, sym) for o, sym in sites]
    sites = [(o, "obj:self@%d" % (int(sym[9:]) + grow) if sym.startswith("obj:self@") and int(sym[9:]) > at
              else sym) for o, sym in sites]
    # the sketch: four points and two lines after the others
    cx, cy = struct.unpack_from("<2d", data, nb + 2)
    recs_p, recs_l = bytearray(), bytearray()
    ids = [struct.unpack_from("<I", data, q + 6)[0] for q in sk.points]
    base = max(ids) + 1 - min(ids[i] for i in pts)       # SOLIDWORKS numbers a mark's points as a group of four
    last_l = struct.unpack_from("<I", data, sk.lines[-1] + 6)[0]
    for i, pi in enumerate(pts):
        q = sk.points[pi]
        rec = bytearray(data[q:sk.end[q]])
        if len(rec) != POINT_REC:
            raise CenterMarkAddRefused("not the measured layout (mark point)")
        struct.pack_into("<I", rec, 6, ids[pi] + base)
        recs_p += rec            # same offsets from the center: same circle, same mark size
    remap = {pi: npnt + i for i, pi in enumerate(pts)}
    for i, li in enumerate(lines):
        q = sk.lines[li]
        rec = bytearray(data[q:sk.end[q]])
        if len(rec) != LINE_REC:
            raise CenterMarkAddRefused("not the measured layout (mark line)")
        struct.pack_into("<I", rec, 6, last_l + 1 + i)
        p1, p2 = struct.unpack_from("<HH", rec, sk.body[q] - q + 27)
        struct.pack_into("<HH", rec, sk.body[q] - q + 27, remap[p1], remap[p2])
        recs_l += rec
    edits = [(sk.points_at, 4, struct.pack("<I", npnt + 4)), (sk.lines_at, 4, struct.pack("<I", nl + 2))]

    def bump(off, n):
        edits.append((off, 4, struct.pack("<I", struct.unpack_from("<I", data, off)[0] + n)))

    bump(sk.next_ids, 4 << 16)
    bump(sk.next_ids + 4, 2 << 16)
    bump(sk.edit_count, 2)
    bump(counter, 1)
    co = counts[owner]
    edits.append((co, 2, struct.pack("<H", struct.unpack_from("<H", data, co)[0] + 1)))
    last = max((d_ for d_, o in found.values() if o == owner), key=lambda x: a.tag_at[x])
    try:
        out = insert.rebuild(data, r, [
            dict(name="mark", offset=r.ends[last], block=bytes(block), sites=sites, host=host),
            dict(name="points", offset=sk.end[sk.points[-1]], block=bytes(recs_p), sites=[], host={}),
            dict(name="lines", offset=sk.end[sk.lines[-1]], block=bytes(recs_l), sites=[], host={})],
            edits=edits)
        left, _r2, _a2 = cmarkedit.marks(out)
    except (WalkError, cmarkedit.CenterMarkRefused, IndexError):
        raise CenterMarkAddRefused("the added center mark did not read back")
    if set(left) != set(found) | {new}:
        raise CenterMarkAddRefused("the added center mark did not read back")
    return out, new


FLAG_BEFORE, NUMBER_BEFORE = 81, 52   # bytes before the attach data's tag (W02)


def circle_of(data, name, found=None, a=None):
    """(centre (model x, y), radius, point (model xyz, sheet xyz, parameter)) of center mark name. The mark's
    reference data holds the circle's start and end point (centre + radius along x, z 0) and its centre (W02)."""
    if found is None:
        found, _r, a = cmarkedit.marks(data)
    disp = found[name][0]
    sub = [o for o in a.subtree(disp)]
    pp = a.body_at[[o for o in sub if a.name[o] == "moParametricPoint_c"][0]]
    model, sheet = struct.unpack_from("<3d", data, pp), struct.unpack_from("<3d", data, pp + 24)
    t = struct.unpack_from("<d", data, pp + 103)[0]
    lo, hi = a.tag_at[disp], max(a.tag_at[o] for o in sub)
    for q in range(lo, hi):
        v = struct.unpack_from("<9d", data, q)
        if v[0] == v[3] and v[1] == v[4] == v[7] and v[2] == v[5] == v[8] == 0 and v[0] > v[6]:
            r_ = v[0] - v[6]
            if abs(math.hypot(model[0] - v[6], model[1] - v[7]) - r_) < 1e-9:
                return (v[6], v[7]), r_, (model, sheet, t)
    raise CenterMarkAddRefused("not the measured layout (circle of %s)" % name)


def point_at(data, name, t):
    """A point at edge parameter t on the circle of center mark name: (model xyz, sheet xyz, t), for definition_add.
    The sheet point is the model point moved as the mark's own point is (a view at scale 1 seen from the front;
    other views refuse)."""
    (cx, cy), rad, (model, sheet, t0) = circle_of(data, name)
    if abs(math.cos(t0) * rad + cx - model[0]) > 1e-9 or abs(math.sin(t0) * rad + cy - model[1]) > 1e-9:
        raise CenterMarkAddRefused("only marks in a front view at scale 1 are placed yet")
    m = (cx + rad * math.cos(t), cy + rad * math.sin(t), model[2])
    return m, (m[0] + sheet[0] - model[0], m[1] + sheet[1] - model[1], sheet[2]), t


def add(raw, adds):
    """(container bytes, [new names]) of the .slddrw raw with adds = [(copy_of, point)] added in order."""
    arch = container.parse(raw)
    d = arch.get(DEFINITION)
    names = []
    for copy_of, point in adds:
        d, new = definition_add(d, copy_of, point)
        names.append(new)
    return caches.added_view_payload(raw, {DEFINITION: d}), names
