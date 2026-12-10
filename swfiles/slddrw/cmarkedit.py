# SPDX-License-Identifier: LGPL-2.1-or-later
"""Center marks deleted from a native drawing (.slddrw) without SOLIDWORKS.

A center mark is one display object (moDisplayCenterMarkSym_c) in its model view's center mark list
(moCompProfile_c). Deleting it takes that object and everything only it reaches out of the Definition
archive; objects it shares with later marks (the part reference, class declarations) move to the next mark,
and every later reference is renumbered (mfc.reserialize), as SOLIDWORKS's own save does. The display caches
are dropped and rebuilt by SOLIDWORKS on open (caches.py, PC tests drwcache-01).

Only drawings whose whole archive the walker reads are edited; any other drawing refuses in plain words."""
import struct

from ..sldasm import container
from . import caches
from .mfc import renumber, reserialize
from .mfc.walker import WalkError

DEFINITION = "Contents/Definition"
DISPLAY, COMP, SYM = "moDisplayCenterMarkSym_c", "moCompDetailItem_c", "moCenterMarkSym_c"


class CenterMarkRefused(Exception):
    pass


VIEWS = ("moAbsoluteView", "moDetailView", "moSectionAssemView", "moUnfoldedView")
REC = 6 + 4 + 35 + 2                     # sketch record head: separator, entity id, settings, model reference
LIVE, GONE = 4, 5                        # first body byte of a sketch point or line: drawn / deleted


class Sketch:
    """The drawn points and lines of one sgSketch (grammar_more.sketch), by record index. A record whose
    entity follows a model edge (ann-ladder A03 center lines) holds that reference as an object in its head,
    so records are found with the walk, not by a fixed size."""

    def __init__(self, r, notes):
        self.d = r.d
        self._r = r
        self._obj_at = {at: oi for oi, (_n, at) in r.objects.items()}
        self.points_at, self.lines_at = notes["sketch_points"], notes["sketch_lines"]
        self.next_ids, self.edit_count = notes["sketch_next_ids"], notes["sketch_edit_count"]
        self.body, self.end = {}, {}
        self.points = self._records(self.points_at, 95, handle_at=49)
        self.lines = self._records(self.lines_at, 45)

    def _skip_ptr(self, q):
        tag = struct.unpack_from("<H", self.d, q)[0]
        if tag == 0 or (tag < 0x8000 and tag != 0x7fff):
            return q + 2
        if tag == 0x7fff:
            return q + 6
        return self._r.ends[self._obj_at[q]]

    def _records(self, at, body, handle_at=None):
        n = struct.unpack_from("<I", self.d, at)[0]
        out, q = [], at + 4
        for _ in range(n):
            b = self._skip_ptr(q + REC - 2)
            e = b + body if handle_at is None else self._skip_ptr(b + handle_at) + body - handle_at - 2
            out.append(q)
            self.body[q], self.end[q] = b, e
            q = e
        return out

    def state(self, rec):
        return self.d[self.body[rec]]

    def line_points(self, i):
        return struct.unpack_from("<HH", self.d, self.body[self.lines[i]] + 27)

    def point_xy(self, i):
        return struct.unpack_from("<2d", self.d, self.body[self.points[i]] + 29)


def _sketches(r, a, view_of):
    """{sgSketch object: Sketch} for every sketch, from the walker's notes."""
    by_owner = {}
    for key, off, owner in r.notes:
        if key.startswith("sketch_"):
            by_owner.setdefault(owner, {})[key] = off
    return {o: Sketch(r, n) for o, n in by_owner.items() if len(n) == 4}


def _mark_lines(data, a, r, disp, sketches, view_of, name):
    """The mark's two drawn lines and four points: (sketch object, Sketch, line indices, point indices).
    Its node (moDisplayCmarkNode_c) holds its center and the record indices of its two lines in one of its
    view's sketches; the sketch is the one whose two lines end at four points centered on the mark."""
    node = [x for x in a.subtree(disp) if a.name[x] == "moDisplayCmarkNode_c"]
    if len(node) != 1:
        raise CenterMarkRefused("center mark %s has no display node" % name)
    b = a.body_at[node[0]]
    site = a.children[node[0]][0] if a.children[node[0]] else None
    if not site or site[0] != b or site[1] != "obj":
        raise CenterMarkRefused("center mark %s: unexpected display node" % name)
    cx, cy = struct.unpack_from("<2d", data, b + 2)
    la, lb = struct.unpack_from("<2I", data, b + 34)
    found = []
    for o, sk in sketches.items():
        if view_of(o) != view_of(disp) or max(la, lb) >= len(sk.lines):
            continue
        pts = sorted(set(sk.line_points(la)) | set(sk.line_points(lb)))
        if len(pts) != 4 or max(pts) >= len(sk.points):
            continue
        xs = [sk.point_xy(i) for i in pts]
        mx = sum(x for x, _ in xs) / 4; my = sum(y for _, y in xs) / 4
        if abs(mx - cx) < 1e-9 and abs(my - cy) < 1e-9:
            found.append((o, sk, (la, lb), pts))
    if len(found) != 1:
        raise CenterMarkRefused("center mark %s: its lines were not found in its view" % name)
    o, sk, lines, pts = found[0]
    for rec in [sk.lines[i] for i in lines] + [sk.points[i] for i in pts]:
        if sk.state(rec) != LIVE:
            raise CenterMarkRefused("center mark %s: its lines are already deleted" % name)
    return found[0]


def _sketch_patches(sk, gone_lines, gone_points):
    """SOLIDWORKS's own delete (witnesses W01 on RtPlate-L08 and the cylinder L08): the mark's lines and
    points are marked deleted in place (first body byte 4 -> 5, a point's byte 47 1 -> 0) so that later
    marks keep their record indices; deleted records at the end of a list are dropped; the sketch's edit
    count goes up by 6 for each deleted mark."""
    patches = []
    lines_gone = [sk.state(rec) == GONE or i in gone_lines for i, rec in enumerate(sk.lines)]
    points_gone = [sk.state(rec) == GONE or i in gone_points for i, rec in enumerate(sk.points)]
    for recs, gone, body, mine in ((sk.points, points_gone, 95, gone_points), (sk.lines, lines_gone, 45, gone_lines)):
        keep = len(recs)
        while keep and gone[keep - 1]:
            keep -= 1
        at = sk.points_at if recs is sk.points else sk.lines_at
        if keep < len(recs):
            patches.append((at, 4, struct.pack("<I", keep)))
            end = sk.end[recs[-1]]
            patches.append((recs[keep], end - recs[keep], b""))
        for i in sorted(mine):
            if i < keep:
                patches.append((sk.body[recs[i]], 1, bytes([GONE])))
                if body == 95:
                    if sk.d[sk.body[recs[i]] + 47] != 1:
                        raise CenterMarkRefused("a center mark point has an unexpected state")
                    patches.append((sk.body[recs[i]] + 47, 1, b"\0"))
    n = len(gone_lines) // 2
    patches.append((sk.edit_count, 4, struct.pack("<I", struct.unpack_from("<I", sk.d, sk.edit_count)[0] + 6 * n)))
    return patches


def _cstr(d, at):
    if d[at:at + 3] != b"\xff\xfe\xff":
        return None
    n = d[at + 3]
    return d[at + 4:at + 4 + 2 * n].decode("utf-16-le", "replace")


def marks(data, r=None, a=None):
    """{mark name: (display object, its list owner)} for every center mark of a walked Definition."""
    r = r or renumber.walk(data)
    a = a or reserialize.Archive(data, r)
    parent = {}
    for o, sites in a.children.items():
        for _at, kind, x in sites:
            if kind == "new":
                parent[x] = o
    out = {}
    for o, name in a.name.items():
        if name != SYM:
            continue
        first = a.children[o][0] if a.children[o] else None
        if not first or first[1] != "new" or a.name[first[2]] != "moNodeName_c":
            raise CenterMarkRefused("a center mark has no name of its own")
        mark = _cstr(data, a.body_at[first[2]])
        comp = parent.get(o); disp = parent.get(comp)
        if a.name.get(comp) != COMP or a.name.get(disp) != DISPLAY:
            raise CenterMarkRefused("center mark %s is not in a view's center mark list" % mark)
        out[mark] = (disp, parent.get(disp))
    return out, r, a


def delete(raw, names):
    """Container bytes with the named center marks (DetailItemN) deleted."""
    arch = container.parse(raw)
    data = arch.get(DEFINITION)
    try:
        found, r, a = marks(data)
    except WalkError as exc:
        raise CenterMarkRefused("deleting center marks is not saved yet for this drawing (it holds items the "
                                "native save does not read yet: %s)" % str(exc).split(" at ")[0])
    kinds = renumber.unverified(r)
    if kinds:
        raise CenterMarkRefused("deleting center marks is not saved yet for a drawing that also has %s "
                                "(not checked against SOLIDWORKS yet)" % ", ".join(kinds))
    counts = {}
    for key, off, owner in r.notes:
        if key == "cmark_count":
            counts[owner] = off
    parent = {}
    for o, sites in a.children.items():
        for _at, kind, x in sites:
            if kind == "new":
                parent[x] = o

    def view_of(x):
        while x in parent:
            x = parent[x]
            if a.name[x] in VIEWS:
                return x
        return None

    sketches = _sketches(r, a, view_of)
    per_sketch = {}                      # sketch object -> (Sketch, line indices, point indices)
    drop, edits = set(), {}
    for name in names:
        if name not in found:
            raise CenterMarkRefused("center mark %s is not in the drawing" % name)
        disp, owner = found[name]
        if a.name.get(owner) != "moCompProfile_c" or owner not in counts:
            raise CenterMarkRefused("center mark %s is not in a view's center mark list" % name)
        inside = set(a.subtree(disp))
        mark_own = {disp} | {x for x in inside if a.name[x] in (COMP, SYM, "moNodeName_c", "moDisplayCmarkNode_c",
                                                                     "moAttachPointData_c", "moFavoriteHandle_c")}
        lo, hi = a.tag_at[disp], r.ends[disp]
        for at, idx, kind in r.refs:
            if kind in ("obj", "big") and idx in mark_own and not lo <= at < hi:
                raise CenterMarkRefused("center mark %s is used by another item of the drawing" % name)
        if name in found:
            o, sk, lines, pts = _mark_lines(data, a, r, disp, sketches, view_of, name)
            entry = per_sketch.setdefault(o, (sk, set(), set()))
            entry[1].update(lines); entry[2].update(pts)
        drop.add(a.tag_at[disp])
        off = counts[owner]
        edits[off] = edits.get(off, struct.unpack_from("<H", data, off)[0]) - 1
    patches = []
    for sk, lines, pts in per_sketch.values():
        patches += _sketch_patches(sk, lines, pts)
    new = a.write(drop=drop, u16_edits=edits, patches=patches)
    try:
        check = renumber.walk(new)                   # the result must read back end to end
        left, _, _ = marks(new, check)
    except WalkError:
        raise CenterMarkRefused("the center mark delete did not read back")
    if set(names) & set(left) or len(left) != len(found) - len(set(names)):
        raise CenterMarkRefused("the center mark delete did not read back")
    return caches.added_view_payload(raw, {DEFINITION: new})
