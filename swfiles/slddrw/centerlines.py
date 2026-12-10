# SPDX-License-Identifier: LGPL-2.1-or-later
"""SOLIDWORKS drawing center lines (Insert > Annotations > Centerline between two edges), open side.

Read from the strict walk of the Definition archive (mfc/), measured on the annotation ladder A03 drawings
(RtPlate and RT1, one center line in each of two views). Each moCenterLineBetweenLines_c holds its name
(moNodeName_c, "DetailItemN") and, for each of the two model edges it lies between, a backed-up line
(moLineBackedUpData_c) whose two end points (moPointBackedUpData_c: x, y, z doubles) are in the view's sketch
frame: metres from the view's position on the sheet, in model size, y up. The center line itself is drawn in a
sketch of the same view as a line (sketch record state 4, no model reference) along the middle of the two
edges, running 2 mm past them on the ladder drawings.
"""

import struct

from .mfc import renumber, reserialize

VIEWS = ("moAbsoluteView", "moDetailView", "moSectionAssemView", "moUnfoldedView")
LINE = "moCenterLineBetweenLines_c"


def _cstr(d, at):
    if d[at:at + 3] != b"\xff\xfe\xff":
        return None
    n = d[at + 3]
    return d[at + 4:at + 4 + 2 * n].decode("utf-16-le")


def _new_children(a, o, name):
    return [x for _at, kind, x in a.children.get(o, []) if kind == "new" and a.name.get(x) == name]


def read(data, views):
    """Center lines of a Definition stream. views: the reader's view list (name, record). Returns a list of
    {"name", "view", "edges": [((x, y), (x, y)), ((x, y), (x, y))]} in the view's sketch frame (metres), or
    raises WalkError when the drawing does not walk."""
    r = renumber.walk(data)
    if not any(n == LINE for _at, n, _o in r.trace):
        return []
    a = reserialize.Archive(data, r)
    spans = [(at, r.ends[o]) for o, (n, at) in r.objects.items() if n in VIEWS]
    out = []
    for o, (n, at) in sorted(r.objects.items()):
        if n != LINE:
            continue
        names = _new_children(a, o, "moNodeName_c")
        name = _cstr(data, a.body_at[names[0]]) if names else None
        span = next(((lo, hi) for lo, hi in spans if lo <= at < hi), None)
        view = None
        if span:
            view = next((v["name"] for v in views if v.get("record") is not None
                         and span[0] <= v["record"] < span[1]), None)
        edges = []
        for line in _new_children(a, o, "moLineBackedUpData_c"):
            pts = _new_children(a, line, "moPointBackedUpData_c")
            if len(pts) == 2:
                edges.append(tuple(struct.unpack_from("<2d", data, a.body_at[p]) for p in pts))
        if name and view and len(edges) == 2:
            out.append({"name": name, "view": view, "edges": edges, "record": at})
    return out


def middle(edges, extend=0.002):
    """The center line between two backed-up edges (sketch frame, metres), ``extend`` past each end."""
    (a0, a1), (b0, b1) = edges
    # pair each end of one edge with the nearer end of the other
    if (a0[0] - b0[0]) ** 2 + (a0[1] - b0[1]) ** 2 > (a0[0] - b1[0]) ** 2 + (a0[1] - b1[1]) ** 2:
        b0, b1 = b1, b0
    p = ((a0[0] + b0[0]) / 2, (a0[1] + b0[1]) / 2)
    q = ((a1[0] + b1[0]) / 2, (a1[1] + b1[1]) / 2)
    n = ((q[0] - p[0]) ** 2 + (q[1] - p[1]) ** 2) ** .5 or 1.0
    u = ((q[0] - p[0]) / n, (q[1] - p[1]) / n)
    return (p[0] - u[0] * extend, p[1] - u[1] * extend), (q[0] + u[0] * extend, q[1] + u[1] * extend)


# ---------------------------------------------------------------- delete (Save As SOLIDWORKS)
# A center line deleted in SOLIDWORKS (ann-witness-02 W18 against W00, RtPlate and RT1, one center line in each of
# two views, the first one deleted): its display object (moDisplayCenterLine_c) leaves its view's moCompProfile_c
# with everything only it reaches, and that list's count (the u16 just before the first center line) goes down by
# one; the sketch the line was drawn in keeps its relations but loses every point and line record (both counts 0),
# each relation (types 9, 12, 32) gets the flag u16 after its entity count set to 1, and the sketch's edit count
# goes up by 15. Later references are renumbered (mfc.reserialize). Our result is SOLIDWORKS's Definition apart
# from save noise (and RT1 doubles that differ in their last bit, and a u16 counter before moRelMgr_c that every
# SOLIDWORKS save rewrites). Only the measured shape (a view with one center line, its sketch of 8 points, 9 lines
# and 6 relations) is written; anything else is refused in plain words. On by default (SOLIDWORKS opened one,
# opencheck-ann050): Preferences "SlddrwDeleteCenterLines" (Mod/FreeWorks).
DELETE_PARAM = "SlddrwDeleteCenterLines"
DISPLAY = "moDisplayCenterLine_c"
SKETCH_POINTS, SKETCH_LINES, SKETCH_RELATIONS, EDITS = 8, 9, 6, 15
# kinds the W18 saves held besides the center lines: our delete matched SOLIDWORKS's with them present (A08 RtPlate
# and RT1; ann-witness-04 A12 RtPlate second sheet, a revision table there, its line on sheet 2)
VERIFIED = {"balloons", "centerlines", "datum tags", "geometric tolerances", "surface finish symbols", "BOM tables",
            "revision tables"}

try:
    from .cmarkedit import CenterMarkRefused as _Refused
except Exception:                         # pragma: no cover
    _Refused = Exception


class CenterLineRefused(_Refused):
    pass


def delete_on():
    try:
        from .. import params
        return params().GetBool(DELETE_PARAM, True)
    except Exception:
        return True


def names(data):
    """Names (DetailItemN) of the center lines in a Definition stream, or [] when it does not walk."""
    try:
        r = renumber.walk(data)
    except Exception:
        return []
    if not any(n == LINE for _at, n, _o in r.trace):
        return []
    a = reserialize.Archive(data, r)
    out = []
    for o, (n, _at) in r.objects.items():
        if n == LINE:
            kids = _new_children(a, o, "moNodeName_c")
            if kids:
                out.append(_cstr(data, a.body_at[kids[0]]))
    return out


def _relation_flags(data, lo, hi):
    """Offsets of the flag u16 of each two-entity relation head (types 9, 12, 32) between lo and hi."""
    out = []
    for kind in (9, 12, 32):
        pat = struct.pack("<I2H", kind, 2, 0) + b"\0\0\xfe\xff"
        q = data.find(pat, lo, hi)
        while q >= 0:
            out.append(q + 6)
            q = data.find(pat, q + 1, hi)
    return sorted(out)


def delete(raw, gone):
    """Container bytes with the named center lines (DetailItemN) deleted. Raises CenterLineRefused."""
    from ..sldasm import container
    from . import caches, cmarkedit
    from .mfc.walker import WalkError
    arch = container.parse(raw)
    data = arch.get(cmarkedit.DEFINITION)
    try:
        r = renumber.walk(data)
    except WalkError as exc:
        raise CenterLineRefused("deleting center lines is not saved yet for this drawing (it holds items the "
                                "native save does not read yet: %s)" % str(exc).split(" at ")[0])
    kinds = [k for k in renumber.unverified(r) if k not in VERIFIED]
    if kinds:
        raise CenterLineRefused("deleting center lines is not saved yet for a drawing that also has %s (not "
                                "checked against SOLIDWORKS yet)" % ", ".join(kinds))
    a = reserialize.Archive(data, r)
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

    by_name = {}
    for o, (n, _at) in r.objects.items():
        if n == LINE:
            kids = _new_children(a, o, "moNodeName_c")
            if kids:
                by_name[_cstr(data, a.body_at[kids[0]])] = o
    sketches = cmarkedit._sketches(r, a, view_of)
    drop, edits, patches, views = set(), {}, [], set()
    for name in gone:
        if name not in by_name:
            raise CenterLineRefused("center line %s is not in the drawing" % name)
        line = by_name[name]
        comp = parent.get(line); disp = parent.get(comp); prof = parent.get(disp)
        if a.name.get(comp) != "moCompDetailItem_c" or a.name.get(disp) != DISPLAY \
                or a.name.get(prof) != "moCompProfile_c":
            raise CenterLineRefused("center line %s is not in a view's center line list" % name)
        view = view_of(disp)
        lines_here = [x for _at, k, x in a.children[prof] if k == "new" and a.name.get(x) == DISPLAY]
        count_at = a.tag_at[lines_here[0]] - 2
        if view in views or len(lines_here) != 1 or struct.unpack_from("<H", data, count_at)[0] != 1:
            raise CenterLineRefused("center line %s: deleting one of several center lines in a view is not "
                                    "saved yet" % name)
        views.add(view)
        inside = set(a.subtree(disp)); lo, hi = a.tag_at[disp], r.ends[disp]
        for at, idx, kind in r.refs:
            if kind in ("obj", "big") and idx in inside and not lo <= at < hi:
                raise CenterLineRefused("center line %s is used by another item of the drawing" % name)
        mine = [(o, sk) for o, sk in sketches.items() if view_of(o) == view and sk.lines
                and _relation_flags(data, sk.end[sk.lines[-1]], r.ends[o])]   # the one with its relations
        if len(mine) != 1:
            raise CenterLineRefused("center line %s: its sketch was not found in its view" % name)
        o, sk = mine[0]
        flags = _relation_flags(data, sk.end[sk.lines[-1]], r.ends[o])
        if len(sk.points) != SKETCH_POINTS or len(sk.lines) != SKETCH_LINES or len(flags) != SKETCH_RELATIONS:
            raise CenterLineRefused("center line %s: its sketch is not as measured (not saved yet)" % name)
        drop.add(a.tag_at[disp])
        edits[count_at] = 0
        for recs, at in ((sk.points, sk.points_at), (sk.lines, sk.lines_at)):
            patches.append((at, 4, struct.pack("<I", 0)))
            lo_, hi_ = recs[0], sk.end[recs[-1]]
            cur = lo_
            for sat, kind, x in a.children[o]:      # the records' own objects go with them
                if lo_ <= sat < hi_:
                    if sat > cur:
                        patches.append((cur, sat - cur, b""))
                    drop.add(sat)
                    cur = r.ends[x] if kind == "new" else sat + (6 if kind == "big" else 2)
            if hi_ > cur:
                patches.append((cur, hi_ - cur, b""))
        patches.append((sk.edit_count, 4, struct.pack("<I", struct.unpack_from("<I", data, sk.edit_count)[0] + EDITS)))
        patches += [(f, 2, b"\x01\x00") for f in flags]
    try:
        new = a.write(drop=drop, u16_edits=edits, patches=patches)
        left = names(new)
        renumber.walk(new)
    except WalkError as exc:
        raise CenterLineRefused("the center line delete did not read back (%s)" % exc)
    if set(gone) & set(left) or len(left) != len(by_name) - len(set(gone)):
        raise CenterLineRefused("the center line delete did not read back")
    return caches.added_view_payload(raw, {cmarkedit.DEFINITION: new})
