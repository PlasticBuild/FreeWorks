# SPDX-License-Identifier: LGPL-2.1-or-later
"""Reference dimensions added in a native drawing (.slddrw) without SOLIDWORKS: a copy of one the drawing has.

Measured on drw-dimadd-02 (SOLIDWORKS Smart Dimension on a circle and on a straight edge, three drawings). An added
reference dimension is one display object (moDisplayRadialDim_c / moDisplayDistanceDim_c) written after the view's
other dimensions in its Detail Folder (u16 count +1), with its handle, parameter, backup and the part edge it
measures. The edge objects are the same bytes as those of any other dimension on that edge, so FreeWorks only adds
a dimension on an edge some reference dimension of the drawing already measures, of the same kind: it copies that
dimension. Objects the copied dimension writes once for later dimensions too (the part's reference chain) become
references to them, as SOLIDWORKS writes them. The copy gets:
  - the drawing's next display id (the u32 13 bytes after the named views, then +1) at body + 37;
  - its text position (sheet metres) at body + 420 / + 428;
  - the next RDn name and the next parameter id (one more than any reference parameter's);
  - an empty cached display text (SOLIDWORKS draws it on open: drw-dimshow-open-01).
SOLIDWORKS also bumps the view sketch's next ids (two points and one line or arc) and its edit count by 4; so does
this. Written that way, a copy at the place SOLIDWORKS put its own dimension equals SOLIDWORKS's file apart from
the per-save stamps, the leader geometry (circles: 44 bytes) and one placement factor (lines).

On since drw-dimadd-open-01 (12-09): SOLIDWORKS opened all 8 FreeWorks copies (cyl, MkPin, RtPlate) with 0 errors
and 0 warnings, each added RDn with its source dimension's type, edge and value, and nothing changed on rebuild: ENABLED."""
import re
import struct

from ..sldasm import container
from . import addview, caches, dimdelete, dimhide
from .mfc import insert, renumber
from .mfc.walker import WalkError

ENABLED = True
DEFINITION = dimdelete.DEFINITION
KINDS = ("moDisplayRadialDim_c", "moDisplayDistanceDim_c")   # measured; angular and the rest refuse
ID_AT, X_AT, Y_AT = 37, 420, 428                              # from the display dimension's body


class DimensionAddRefused(Exception):
    pass


def _cstr(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16-le")


def span_block(d, r, s, e):
    """Bytes [s, e) of a walked Definition as an insert.rebuild block. Class tags become 2-byte class sites,
    references to objects inside become self sites and to objects outside host sites. An object inside that
    something outside also references (written once, used again later) becomes a reference to it."""
    inside = {oi: at for at, _name, oi in r.trace if s <= at < e}
    shared = {idx for at, idx, kind in r.refs
              if kind == "obj" and idx in inside and idx in r.ends and not s <= at < e}
    cut = sorted((inside[i], r.ends[i], i) for i in shared)
    tops = [c for c in cut if not any(o[0] < c[0] and c[1] <= o[1] for o in cut if o is not c)]

    def skipped(at):
        return any(a <= at < b for a, b, _i in tops)

    decl, tags = [], {}
    for at, name, oi in r.trace:
        if s <= at < e and not skipped(at):
            if d[at:at + 2] == b"\xff\xff":
                decl.append((at - s, 6 + struct.unpack_from("<H", d, at + 4)[0]))
            tags[oi] = (at - s, name)
    cuts = sorted([(d0, n) for d0, n in decl] + [(a - s, b - a) for a, b, _i in tops])

    def norm(o):
        return o - sum(n - 2 for d0, n in cuts if d0 < o)

    out, cur = bytearray(), 0
    for d0, n in cuts:
        out += d[s + cur:s + d0] + b"\0\0"
        cur = d0 + n
    out += d[s + cur:e]
    sites, host = [(norm(o), "class:" + name) for _oi, (o, name) in tags.items()], {}

    def sym(idx):
        if idx in tags:
            return "self@%d" % norm(tags[idx][0])
        host["obj:h%d" % idx] = idx
        return "h%d" % idx

    for a, _b, i in tops:
        sites.append((norm(a - s), "obj:" + sym(i)))
    for at, idx, kind in r.refs:
        if not s <= at < e or kind == "cls" or skipped(at):
            continue
        if kind != "obj":
            raise DimensionAddRefused("not the measured layout (a long reference inside the dimension)")
        sites.append((norm(at - s), "obj:" + sym(idx)))
    for p in renumber.index_fields(r):
        if s <= p < e and not skipped(p):
            sites.append((norm(p - s), "u32:" + sym(struct.unpack_from("<I", d, p)[0])))
    return bytearray(out), sorted(set(sites)), host, norm


def _parameter_ids(data, a):
    """Ids of the drawing's reference parameters (u32 after the value; -1 for model dimensions)."""
    out = []
    for o, name in a.name.items():
        if name.endswith("Parameter_c"):
            b = a.body_at[o]
            if data[b + 2:b + 5] == b"\xff\xfe\xff" and data[b + 5] != 0xFF:
                q = b + 6 + 2 * data[b + 5] + 33
                v = struct.unpack_from("<I", data, q)[0]
                if v != 0xFFFFFFFF:
                    out.append(v)
    return out


def definition_add(data, view, copy_of, xy):
    """(new Definition, new name): a copy of reference dimension copy_of of view, its text at xy (sheet metres)."""
    try:
        found, r, a = dimdelete.view_dimensions(data)
    except WalkError as exc:
        raise DimensionAddRefused("adding dimensions is not saved yet for this drawing (it holds items the native "
                                  "save does not read yet: %s)" % str(exc).split(" at ")[0])
    except dimdelete.DimensionRefused as exc:
        raise DimensionAddRefused(str(exc))
    kinds = renumber.unverified(r)
    if kinds:
        raise DimensionAddRefused("adding dimensions is not saved yet for a drawing that also has %s"
                                  % ", ".join(kinds))
    if view not in found:
        raise DimensionAddRefused("%s has no dimension to copy" % view)
    count_at, dims = found[view]
    hits = [x for x, n in dims if n == copy_of]
    if len(hits) != 1:
        raise DimensionAddRefused("dimension %s is not in %s once" % (copy_of, view))
    src = hits[0]
    if a.name[src] not in KINDS or not re.fullmatch(r"RD\d+", copy_of or ""):
        raise DimensionAddRefused("only copies of reference radius, diameter and length dimensions are saved yet")
    s, e = a.tag_at[src], r.ends[src]
    block, sites, host, norm = span_block(data, r, s, e)
    bb = norm(a.body_at[src] - s)
    named = [o for k, o, _ow in r.notes if k == "after_named_views"]
    if len(named) != 1:
        raise DimensionAddRefused("not the measured layout (display id counter)")
    counter = named[0] + 13
    did = struct.unpack_from("<I", data, counter)[0]
    if struct.unpack_from("<I", block, bb + ID_AT)[0] >= did:
        raise DimensionAddRefused("not the measured layout (display id)")
    struct.pack_into("<I", block, bb + ID_AT, did)
    struct.pack_into("<d", block, bb + X_AT, xy[0])
    struct.pack_into("<d", block, bb + Y_AT, xy[1])
    # name and parameter id (the parameter's node name is the first string of its body)
    names = [n for _v, (_c, ds) in found.items() for _x, n in ds]
    new = "RD%d" % (max([int(n[2:]) for n in names if re.fullmatch(r"RD\d+", n or "")] + [0]) + 1)
    pars = [o for o in sorted(a.subtree(src), key=lambda o: a.tag_at[o]) if a.name[o].endswith("Parameter_c")]
    if not pars:
        raise DimensionAddRefused("not the measured layout (parameter)")
    pb = norm(a.body_at[pars[0]] - s) + 2
    old_c, new_c = _cstr(copy_of), _cstr(new)
    if bytes(block[pb:pb + len(old_c)]) != old_c:
        raise DimensionAddRefused("not the measured layout (parameter name)")
    grow = len(new_c) - len(old_c)
    block[pb:pb + len(old_c)] = new_c
    sites = [(o + grow if o > pb else o, sym) for o, sym in sites]
    if any(sym.startswith("obj:self@") for _o, sym in sites):
        sites = [(o, "obj:self@%d" % (int(sym[9:]) + grow) if sym.startswith("obj:self@") and int(sym[9:]) > pb
                  else sym) for o, sym in sites]
    struct.pack_into("<I", block, pb + len(new_c) + 33, max(_parameter_ids(data, a) + [0]) + 1)
    # the view sketch: two points and a line or an arc more, edit count +4
    edits = [(count_at, 2, struct.pack("<H", len(dims) + 1)), (counter, 4, struct.pack("<I", did + 1))]
    vo = [oi for oi, name, _c in addview.views(r, data) if name == view]
    v0, v1 = r.objects[vo[0]][1], r.ends[vo[0]]
    ids = [o for k, o, _ow in r.notes if k == "sketch_next_ids" and v0 <= o < v1]
    edit_counts = [o for k, o, _ow in r.notes if k == "sketch_edit_count" and v0 <= o < v1]
    if not ids or not edit_counts:
        raise DimensionAddRefused("not the measured layout (view sketch)")
    p, ec = min(ids), min(edit_counts)

    def bump(off, n):
        edits.append((off, 4, struct.pack("<I", struct.unpack_from("<I", data, off)[0] + n)))

    bump(p, 2 << 16)
    bump(p + 4 if a.name[src] == "moDisplayDistanceDim_c" else p + 8, 1 << 16)
    bump(ec, 4)
    try:
        out = insert.rebuild(data, r, [dict(name="add", offset=r.ends[dims[-1][0]], block=bytes(block),
                                            sites=sites, host=host)], edits=edits)
        f2, _r2, a2 = dimdelete.view_dimensions(out)
        x = [x for x, n in f2[view][1] if n == new]
        at, n = dimhide._text_at(out, a2, x[0])
        out = a2.write(patches=[(at, n, dimhide.EMPTY)])
        f3, _r3, _a3 = dimdelete.view_dimensions(out)
    except (WalkError, dimdelete.DimensionRefused, dimhide.DimensionHideRefused, IndexError):
        raise DimensionAddRefused("the added dimension did not read back")
    if [n for _x, n in f3[view][1]] != [n for _x, n in dims] + [new]:
        raise DimensionAddRefused("the added dimension did not read back")
    return out, new


def add(raw, adds):
    """(container bytes, [new names]) of the .slddrw raw with adds = [(view, copy_of, (x, y))] added in order."""
    arch = container.parse(raw)
    d = arch.get(DEFINITION)
    names = []
    for view, copy_of, xy in adds:
        d, new = definition_add(d, view, copy_of, xy)
        names.append(new)
    return caches.added_view_payload(raw, {DEFINITION: d}), names
