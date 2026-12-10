# SPDX-License-Identifier: LGPL-2.1-or-later
"""Replay of one measured SOLIDWORKS drawing edit on another drawing (EXPERIMENTAL engine for addaux.py).

A view-op template (tools/build_view_op_template.py) holds, for one witness pair W00 -> W2x:
  - the inserted blocks (SOLIDWORKS's own bytes), each placed at a walker note ("next_feature_id",
    "view_features_end@<view>", "sheet_features_end") or after a host object named by (class, ordinal);
    their host references are (class, ordinal) too;
  - the host edits: per host object (class, ordinal), u32 deltas ("add"), fixed values ("set") and whole-body
    replacements ("body", only where a value rule is still missing);
  - feature-id fields of the blocks relative to the drawing's next feature id, the per-view streams SOLIDWORKS
    adds, and whether the edit adds a view (KeyWords).
A host object is found again by (class, ordinal) only when the target has as many objects of that class as the
witness; otherwise the replay refuses. That holds for drawings laid out like the ladder parts (4 views, one
sheet), which is what the witness jobs measure. Values that depend on the part (boxes, scales, positions) come
from value_rules (tools/learn_section_values.py works on these templates too)."""
import json
import struct

from ..sldasm import container
from . import adddetail, addsection, addview
from .mfc import insert, renumber


class ViewOpError(Exception):
    pass


class Locator:
    """Host objects named as [class, region, n from start, n from end, count]: region = the drawing view the
    object sits in (index in archive order, -1 before the first view or in Header2). Counts inside a view
    depend on the part (edges, nodes), so an object is found from the start of its region when the counts
    agree, else from the end when the witness had it in the second half, else from the start."""

    def __init__(self, r, d, with_views=True):
        self.r = r
        vs = addview.views(r, d) if with_views else []
        self.vstarts = sorted(r.objects[oi][1] for oi, _n, _c in vs)
        self.by = {}
        for oi, (c, o) in sorted(r.objects.items(), key=lambda kv: kv[1][1]):
            self.by.setdefault((c, self.region(o)), []).append(oi)

    def region(self, o):
        k = -1
        for j, v in enumerate(self.vstarts):
            if o >= v:
                k = j
        return k

    def key(self, oi):
        c, o = self.r.objects[oi]
        lst = self.by[(c, self.region(o))]
        n = lst.index(oi)
        return [c, self.region(o), n, len(lst) - 1 - n, len(lst)]

    def find(self, key):
        c, reg, n, m, of = key
        lst = self.by.get((c, reg), [])
        if not lst:
            raise ViewOpError("this drawing has no %s in region %d" % (c, reg))
        if len(lst) == of:
            return lst[n]
        k = len(lst) - 1 - m if n >= of / 2 else n
        if not 0 <= k < len(lst):
            raise ViewOpError("%s #%d of region %d is not in this drawing" % (c, n, reg))
        return lst[k]


def body_start(d, at):
    return at + (6 + struct.unpack_from("<H", d, at + 4)[0] if d[at:at + 2] == b"\xff\xff" else 2)


def object_end(r, d, oi):
    starts = sorted(o for _c, o in r.objects.values())
    at = r.objects[oi][1]
    k = starts.index(at)
    return starts[k + 1] if k + 1 < len(starts) else len(d)


def place(r, d, where, loc):
    """Offset in the host stream for a block's 'where' ([note kind or "after", locator key or None])."""
    kind, key = where[0], where[1]
    if kind == "end_minus":              # n bytes before the end of an object's body (an insert in its raw tail)
        return r.ends[loc.find(key)] - where[2]
    if kind == "after":
        return object_end(r, d, loc.find(key))
    if kind == "next_minus":             # n bytes before the next object (an insert in a grown raw tail)
        return object_end(r, d, loc.find(key)) - where[2]
    hits = [(o, ow) for k, o, ow in r.notes if k == kind]
    if key:
        own = loc.find(key)
        hits = [(o, ow) for o, ow in hits if ow == own]
    if len(hits) != 1:
        raise ViewOpError("no single %s in this drawing (%d)" % (where, len(hits)))
    return hits[0][0]


def apply_stream(d, walk, st, ref, names=None, host_vars=None):
    """New stream bytes from the template part ``st`` (Definition or Header2)."""
    r = walk(d)
    loc = Locator(r, d, walk is renumber.walk)
    blocks = {b["name"]: bytes.fromhex(b["block"]) for b in st["blocks"]}
    if host_vars and st.get("value_rules"):
        blocks = {k: addsection._write_line(v, st["value_rules"].get(k, ()), host_vars) for k, v in blocks.items()}
    # an "id" found where a rule's double sits (W50: the scale 2.0's top byte read as ref + 27) is not an id
    ruled = {k: {o + i for o, _n in st.get("value_rules", {}).get(k, ()) for i in range(8)} if host_vars else set()
             for k in blocks}
    patched = {b["name"]: adddetail._patch(blocks[b["name"]], [x for x in b["ids"]
                                                               if not ruled[b["name"]] & set(range(x[0], x[0] + 4))],
                                           b.get("strings", ()), names or {}, ref)
               for b in st["blocks"]}
    shifts = {k: v[1] for k, v in patched.items()}
    inserts = []
    for b in st["blocks"]:
        host, sites = {}, []
        for o, sym in adddetail._shift_sites(b["sites"], b["name"], shifts):
            kind, _, rest = sym.partition(":")
            if rest.startswith("loc:"):
                host["obj:" + rest] = loc.find(json.loads(rest[4:]))
            sites.append((o, sym))
        if b.get("move"):                # the host object goes; a reference to its copy in a block stays
            oi = loc.find(b["where"][1])
            at = r.objects[oi][1]
            reloc = [(loc.find(k), adddetail._shift_sites([(0, "obj:" + sym)], b["name"], shifts)[0][1][4:])
                     for k, sym in b["relocate"]]
            nxt = min([o for _c, o in r.objects.values() if o >= r.ends[oi]] or [len(d)])
            inserts.append(dict(name=b["name"], offset=at, replace=nxt - at, block=patched[b["name"]][0],
                                sites=sites, host=host, relocate=reloc))
            continue
        inserts.append(dict(name=b["name"], offset=place(r, d, b["where"], loc), block=patched[b["name"]][0],
                            sites=sites, host=host))
    edits = []
    for e in st["edits"]:
        oi = loc.find(e["obj"])
        at = r.objects[oi][1]
        b0 = body_start(d, at)
        if "rel_end" in e and e["op"] == "set":  # trailing bytes, measured from the object's end
            raw = bytes.fromhex(e["value"])
            edits.append((object_end(r, d, oi) - e["rel_end"], e.get("len", len(raw)), raw))
        elif "rel_end" in e:                     # a trailing field, measured from the object's end
            q = object_end(r, d, oi) - e["rel_end"]
            v = struct.unpack_from("<i", d, q)[0] + e["delta"]
            edits.append((q, 4, struct.pack("<i", v)))
        elif e["op"] == "add":
            v = struct.unpack_from("<i", d, b0 + e["rel"])[0] + e["delta"]
            edits.append((b0 + e["rel"], 4, struct.pack("<i", v)))
        elif e["op"] == "set":
            raw = bytes.fromhex(e["value"])
            edits.append((b0 + e["rel"], len(raw), raw))
        elif e["op"] == "splice":                # bytes from +rel up to keep_end bytes before the end
            q1 = object_end(r, d, oi) - e["keep_end"]
            edits.append((b0 + e["rel"], q1 - b0 - e["rel"], bytes.fromhex(e["value"])))
        elif e["op"] == "body":
            edits.append((b0, object_end(r, d, oi) - b0, bytes.fromhex(e["value"])))
        else:
            raise ViewOpError("unknown edit %r" % e["op"])
    schemas = dict(addview.SCHEMAS); schemas.update(st.get("schemas", {}))
    out = insert.rebuild(d, r, inserts, edits, schemas)
    walk(out)
    return out


def apply(raw, tpl, names=None, host_vars=None):
    """Container bytes of ``raw`` with the template's edit replayed (Definition, Header2, per-view streams).
    KeyWords and the information XML are left to the caller (addaux.py)."""
    arch = container.parse(raw)
    d = arch.get("Contents/Definition")
    r = renumber.walk(d)
    ref = struct.unpack_from("<I", d, adddetail.notes_of(r)["next_feature_id"][0] + 4)[0]
    repl = {"Contents/Definition": apply_stream(d, renumber.walk, tpl["Definition"], ref, names, host_vars)}
    if tpl.get("Header2"):
        repl["Header2"] = apply_stream(arch.get("Header2"), renumber.walk_header2, tpl["Header2"], ref, names)
    return ref, repl


def load(path):
    return json.load(open(path))
