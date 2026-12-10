# SPDX-License-Identifier: LGPL-2.1-or-later
"""View-op template from one SOLIDWORKS witness pair (developer tool; feeds swfiles/slddrw/viewop.py).

    python tools/build_view_op_template.py W00-resave.SLDDRW W2x-....SLDDRW part_title out.json

Everything SOLIDWORKS changed for the edit, by (class, ordinal) so it replays on drawings with the same layout:
inserted blocks with their place and host references, host edits (u32 deltas, values, whole bodies), feature
ids relative to the next feature id, names with the part's title as {p}, the author masked, and the per-view
streams. tools/survey_view_op.py shows the same pair as a report; learn_section_values.py then turns the
part-dependent doubles into value_rules."""
import bisect
import difflib
import json
import re
import struct
import sys

sys.path.insert(0, ".")
from swfiles.sldasm import container                      # noqa: E402
from swfiles.slddrw import adddetail, addsection, viewop  # noqa: E402
from swfiles.slddrw.mfc import renumber, extract, insert  # noqa: E402

CSTR = re.compile(rb"\xff\xfe\xff(.)", re.S)


def cstrings(block):
    out = []
    for m in CSTR.finditer(block):
        n = m.group(1)[0]
        try:
            out.append((m.start(), block[m.end():m.end() + 2 * n].decode("utf-16le")))
        except UnicodeDecodeError:
            pass
    return out


def body(x):
    return 6 + struct.unpack_from("<H", x, 4)[0] if x[:2] == b"\xff\xff" else 2


def plausible(v):
    return v == 0.0 or 1e-7 < abs(v) < 1e4


def host_edits(da, ra, db, rb, bmap, oa, cuts=(), moves=(), cut_len=None, tail_blocks=None, b_spans=None):
    sa = sorted(o for _c, o in ra.objects.values()); sb = sorted(o for _c, o in rb.objects.values())
    ea = dict(zip(sa, sa[1:] + [len(da)])); eb = dict(zip(sb, sb[1:] + [len(db)]))
    # a moved object (extract.moves): A's bytes from its tag to the next object are one block; the object
    # before it ends, in B, where the block's bytes (the reference to the copy) start
    move_at = dict(moves)
    ta = sorted(at for at, _i, _k in ra.refs); tb = sorted(at for at, _i, _k in rb.refs)
    tags = lambda t, x0, x1: [q - x0 for q in t[bisect.bisect_left(t, x0):bisect.bisect_left(t, x1)]]  # noqa: E731
    out = []
    for ib, ia in sorted(bmap.items(), key=lambda kv: ra.objects[kv[1]][1]):
        pa, pb = ra.objects[ia][1], rb.objects[ib][1]
        xa, xb = da[pa:ea[pa]], db[pb:eb[pb]]
        ha, hb = body(xa), body(xb)
        ya, yb = xa[ha:], xb[hb:]
        if ea[pa] in move_at:
            yb = db[pb + hb:move_at[ea[pa]]]
        if ya == yb:
            continue
        key = oa.key(ia)
        inside = [x for x in cuts if pa + ha < x < ea[pa]]
        if len(ya) != len(yb) and len(inside) > 1 and b_spans is not None:
            # several blocks go inside this object's span (a broken-out section: its boundary line before
            # the view's feature list ends, its part reference later in the view's tail): the tail from the
            # first cut, against B's bytes there with the blocks taken out, as aligned runs from the end
            x = inside[0]
            nxt = [ib2 for ib2, ia2 in bmap.items() if ra.objects[ia2][1] == ea[pa]]
            if len(nxt) != 1:
                raise SystemExit("no host object after the split object %s" % key)
            nb = rb.objects[nxt[0]][1]
            t = ea[pa] - x
            hb0 = pb + hb + (x - pa - ha)
            if da[pa + ha:x] != db[pb + hb:hb0] and len(da[pa + ha:x]) != len(db[pb + hb:hb0]):
                raise SystemExit("head of %s changed" % key)
            keep = []; q = hb0
            for bs, be in sorted(bs_ for bs_ in b_spans if hb0 <= bs_[0] < nb):
                keep.append((q, bs)); q = be
            keep.append((q, nb))
            ta_ = da[x:ea[pa]]
            tbn = bytearray(); pos = []
            for k0, k1 in keep:
                pos.extend(range(k0, k1)); tbn += db[k0:k1]
            for at_, idx_, kind_ in rb.refs:
                if hb0 <= at_ < nb and kind_ == "obj" and idx_ in bmap and at_ in pos:
                    j = pos.index(at_)
                    struct.pack_into("<H", tbn, j, bmap[idx_])
            tg = set()
            for q in tags(ta, x, ea[pa]):          # (already relative to x)
                tg.update(range(q, q + 2))
            bref = {pos.index(at_) for at_, _i, _k in rb.refs if hb0 <= at_ < nb and at_ in pos}
            sm = difflib.SequenceMatcher(None, ta_, bytes(tbn), autojunk=False)
            for op, i1, i2, j1, j2 in sm.get_opcodes():
                if op == "equal":
                    continue
                if op == "replace" and i2 - i1 == j2 - j1 and set(range(i1, i2)) <= tg:
                    # a host reference SOLIDWORKS points elsewhere: at an inserted object (the broken-out's
                    # part, not the reference that moved into it), written as a 2-byte block with its site
                    q0 = max(q for q in tags(ta, x, ea[pa]) if q <= i1)
                    bat = pos[j1 - (i1 - q0)]
                    hit = [idx_ for at_, idx_, kind_ in rb.refs if at_ == bat and kind_ == "obj"]
                    if len(hit) != 1 or tail_blocks is None:
                        raise SystemExit("a tail reference of %s moved: unreadable" % key)
                    kk, v = rb.sym_for(hit[0])
                    tail_blocks.append({"name": "t%d" % len(tail_blocks), "offset": x + q0,
                                        "next_minus": (oa.key(ia), t - q0), "block": db[bat:bat + 2],
                                        "sites": [(0, "obj:" + (("ins:s%d@%d" % (kk, v)) if kk is not None else v))]})
                    out.append({"obj": key, "op": "set", "rel_end": t - q0, "len": 2, "value": "", "note": "tail"})
                    continue
                if tg & set(range(i1, i2)) or any(j1 - 1 <= q < j2 for q in bref):
                    raise SystemExit("a tail edit of %s covers a reference" % key)
                out.append({"obj": key, "op": "set", "rel_end": t - i1, "len": i2 - i1,
                            "value": bytes(tbn[j1:j2]).hex(), "note": "tail"})
            continue
        if len(ya) != len(yb) and len(inside) == 1:
            # a block goes INSIDE this object's walker span (its trailing fields, e.g. next_feature_id after the
            # last log stamp, a view's feature list end): in B the head stays here and the tail follows the
            # inserted objects, just before the next host object. Head fields are measured from the body
            # start, tail fields from the end.
            x = inside[0]
            nxt = [ib2 for ib2, ia2 in bmap.items() if ra.objects[ia2][1] == ea[pa]]
            if len(nxt) != 1:
                raise SystemExit("no host object after the split object %s" % key)
            nb = rb.objects[nxt[0]][1]
            t = ea[pa] - x
            ta_, tb_ = da[x:ea[pa]], db[nb - t:nb]
            hd_a, hd_b = da[pa + ha:x], db[pb + hb:pb + hb + (x - pa - ha)]
            tg = set()
            for q in tags(ta, pa + ha, ea[pa]):
                tg.update(range(q, q + 4))
            hdiff = [q for q in range(len(hd_a)) if hd_a[q] != hd_b[q] and q not in tg]
            # (a head that differs a lot is another object of the same class: SOLIDWORKS's new last log
            # stamp; the host's own stays as it is)
            if hdiff and len(hdiff) * 10 < len(hd_a):
                runs = []
                for q in hdiff:
                    if runs and q - runs[-1][1] <= 3:
                        runs[-1][1] = q
                    else:
                        runs.append([q, q])
                for q0, q1 in runs:
                    out.append({"obj": key, "op": "set", "rel": q0, "value": hd_b[q0:q1 + 1].hex(), "note": "head"})
            ttg = {q - (x - pa - ha) for q in tg}
            words = [q for q in range(t - 4, -1, -4)
                     if ta_[q:q + 4] != tb_[q:q + 4] and not ttg & set(range(q, q + 4))]
            if len(words) <= 8 and ta_[:t % 4] == tb_[:t % 4]:
                for q in words:
                    out.append({"obj": key, "op": "add", "rel_end": t - q,
                                "delta": struct.unpack_from("<i", tb_, q)[0] - struct.unpack_from("<i", ta_, q)[0]})
                continue
            if cut_len is not None:
                s0 = pb + hb + (x - pa - ha) + cut_len.get(x, 0)
                tb_full = db[s0:nb]
                if len(tb_full) != t or set(tags(ta, x, ea[pa])) != set(tags(tb, s0, nb)):
                    # the tail grows, or its references sit elsewhere (W52/W53: a broken view's break points and
                    # gap data go into the view's trailing fields): aligned byte runs, each replacing len bytes
                    # measured from the end
                    # B's references written as the host (A) objects they map to, so moved references align
                    # as equal bytes and rebuild renumbers them; no edit may carry a raw reference
                    tbn = bytearray(tb_full)
                    for at_, idx_, kind_ in rb.refs:
                        if s0 <= at_ < nb and kind_ == "obj" and idx_ in bmap:
                            struct.pack_into("<H", tbn, at_ - s0, bmap[idx_])
                    tbn = bytes(tbn)
                    sm = difflib.SequenceMatcher(None, ta_, tbn, autojunk=False)
                    brefs = [at_ - s0 for at_, _i, _k in rb.refs if s0 <= at_ < nb]
                    atag = tags(ta, x, ea[pa]); tg2 = {q + d for q in atag for d in (0, 1)}
                    for op, i1, i2, j1, j2 in sm.get_opcodes():
                        if op != "equal":
                            if (op == "replace" and i2 - i1 == j2 - j1 and set(range(i1, i2)) <= tg2
                                    and tail_blocks is not None):
                                # a host reference SOLIDWORKS points at another object: a 2-byte block, its site
                                q0 = max(q for q in atag if q <= i1)
                                bat = s0 + j1 - (i1 - q0)
                                hit = [idx_ for at_, idx_, kind_ in rb.refs if at_ == bat and kind_ == "obj"]
                                if len(hit) != 1:
                                    raise SystemExit("a tail reference of %s moved: unreadable" % key)
                                kk, v = rb.sym_for(hit[0])
                                tail_blocks.append({"name": "t%d" % len(tail_blocks), "offset": x + q0,
                                                    "next_minus": (oa.key(ia), t - q0), "block": db[bat:bat + 2],
                                                    "sites": [(0, "obj:" + (("ins:s%d@%d" % (kk, v)) if kk is not None else v))]})
                                out.append({"obj": key, "op": "set", "rel_end": t - q0, "len": 2, "value": "",
                                            "note": "tail"})
                                continue
                            if tg2 & set(range(i1, i2)):
                                raise SystemExit("a tail edit of %s covers a host reference" % key)
                            inr = [q for q in brefs if j1 - 1 <= q < j2]
                            if inr and tail_blocks is not None:
                                # new references (to inserted objects) in the grown tail: an inserted block
                                # placed from the object's end, its references as sites; A's bytes go
                                back = j1 - min([j1] + inr); j1 -= back; i1 -= back
                                # a reference cut by the run's end (difflib matched its second byte): the
                                # whole 2 bytes go in the block, and the equal host byte with them
                                ext = max([q + 2 - j2 for q in brefs if j1 <= q < j2] + [0])
                                j2 += ext; i2 += ext
                                blk = bytearray(tb_full[j1:j2]); sites = []
                                for at_, idx_, kind_ in rb.refs:
                                    if s0 + j1 <= at_ < s0 + j2:
                                        if kind_ == "cls":     # a new object of a known class in the tail
                                            sites.append((at_ - s0 - j1, "class:" + rb.classes[idx_]))
                                            continue
                                        if kind_ != "obj":
                                            raise SystemExit("a class tag in the tail of %s" % key)
                                        kk, v = rb.sym_for(idx_)
                                        sites.append((at_ - s0 - j1, "obj:" + (("ins:s%d@%d" % (kk, v)) if kk is not None else v)))
                                # a class first declared here (W50: the crop's moCompDetailCircle_c in the
                                # view tail): a 2-byte class site, rebuild writes the declaration
                                for nm_ in set(rb.classes.values()):
                                    pat = struct.pack("<H", len(nm_)) + nm_.encode("ascii")
                                    k = bytes(blk).find(pat)
                                    if k >= 4 and blk[k - 4:k - 2] == b"\xff\xff":
                                        d0, dl = k - 4, 4 + len(pat)
                                        blk[d0:d0 + dl] = b"\0\0"
                                        sites = [(o_ - (dl - 2) if o_ > d0 else o_, sy) for o_, sy in sites]
                                        sites.append((d0, "class:" + nm_))
                                sites.sort()
                                tail_blocks.append({"name": "t%d" % len(tail_blocks), "offset": x + i1,
                                                    "next_minus": (oa.key(ia), t - i1), "block": bytes(blk),
                                                    "sites": sites})
                                if i2 > i1:
                                    out.append({"obj": key, "op": "set", "rel_end": t - i1, "len": i2 - i1,
                                                "value": "", "note": "tail"})
                                continue
                            if inr:
                                raise SystemExit("a tail edit of %s covers a reference" % key)
                            out.append({"obj": key, "op": "set", "rel_end": t - i1, "len": i2 - i1,
                                        "value": tb_full[j1:j2].hex(), "note": "tail"})
                    continue
            # a tail that changed a lot (W21: the parent isometric view's settings after a new arrow): the
            # changed byte runs themselves, measured from the end
            runs = []
            for q in range(t):
                if ta_[q] != tb_[q] and q not in ttg:
                    if runs and q - runs[-1][1] <= 3:
                        runs[-1][1] = q
                    else:
                        runs.append([q, q])
            for q0, q1 in runs:
                out.append({"obj": key, "op": "set", "rel_end": t - q0, "value": tb_[q0:q1 + 1].hex(), "note": "tail"})
            continue
        if len(ya) != len(yb):
            out.append({"obj": key, "op": "body", "value": yb.hex(), "note": "length %d -> %d" % (len(ya), len(yb))})
            continue
        skip = set()
        for q in tags(ta, pa + ha, ea[pa]) + tags(tb, pb + hb, eb[pb]):
            skip.update(range(q, q + 4))
        diff = [q for q in range(len(ya)) if ya[q] != yb[q] and q not in skip]
        runs = []
        for q in diff:
            if runs and q - runs[-1][1] <= 3:
                runs[-1][1] = q
            else:
                runs.append([q, q])
        for q0, q1 in runs:
            if q1 - q0 < 4 and q0 + 4 <= len(ya):
                dl = struct.unpack_from("<i", yb, q0)[0] - struct.unpack_from("<i", ya, q0)[0]
                if abs(dl) <= 4096:
                    out.append({"obj": key, "op": "add", "rel": q0, "delta": dl})
                    continue
            dbl = [s for s in range(max(0, q1 - 7), q0 + 1) if s + 8 <= len(ya)
                   and plausible(struct.unpack_from("<d", ya, s)[0]) and plausible(struct.unpack_from("<d", yb, s)[0])]
            if dbl and q1 < dbl[0] + 8:
                s = dbl[0]
                out.append({"obj": key, "op": "set", "rel": s, "value": yb[s:s + 8].hex(), "double": True,
                            "was": struct.unpack_from("<d", ya, s)[0], "now": struct.unpack_from("<d", yb, s)[0]})
            else:
                out.append({"obj": key, "op": "set", "rel": q0, "value": yb[q0:q1 + 1].hex()})
    return merge(out)


def merge(edits):
    """Overlapping edits of one object (a u32 inside a changed double, two windows) become one 'set'."""
    out = []
    for e in edits:
        if e["op"] == "body" or not out or out[-1]["obj"] != e["obj"] or out[-1]["op"] == "body":
            out.append(e)
            continue
        p = out[-1]
        if "rel_end" in e or "rel_end" in p:
            out.append(e)
            continue
        pe = p["rel"] + (4 if p["op"] == "add" else len(bytes.fromhex(p["value"])))
        if e["rel"] >= pe:
            out.append(e)
            continue
        raise SystemExit("overlapping edits in %s at %d/%d: widen by hand" % (e["obj"], p["rel"], e["rel"]))
    return out


def reseat_inner(b, da, ra, db, rb, bmap):
    """A block extract.py placed inside an object's raw tail (W20/W21: model entries in moReferenceModel_c, a
    count, then per entry a CString, a u32 and an edge reference): the innermost object around it is compared
    byte by byte with its B twin, and the block becomes that one inserted run (its leading plain bytes, the
    CString and u32 of the first entry, included), placed by its distance from the object's end."""
    import difflib
    around = [(o, oi) for oi, (_c, o) in ra.objects.items() if o < b["offset"] < ra.ends.get(oi, -1)]
    if not around:
        raise SystemExit("block %s at %d: no note and no object ends there" % (b["name"], b["offset"]))
    a0, oi = max(around)
    a1 = ra.ends[oi]
    ib = next(k for k, v in bmap.items() if v == oi)
    b0, b1 = rb.objects[ib][1], rb.ends[ib]
    ai, k = b["anchor"]
    s = rb.objects[next(kk for kk, v in bmap.items() if v == ai)][1] + k
    ins = [op for op in difflib.SequenceMatcher(None, da[a0:a1], db[b0:b1], autojunk=False).get_opcodes()
           if op[0] == "insert"]
    op = max(ins, key=lambda x: x[4] - x[3])
    j1, j2 = b0 + op[3], b0 + op[4]
    if not (j1 <= s < j2) or db[j1:s].find(b"\xff\xff\x01\x00") >= 0:
        raise SystemExit("block %s: cannot reseat inside its object" % b["name"])
    head = db[j1:s]
    keep = j2 - j1 - len(head)                   # the block's bytes inside the run (no new tags after it)
    blk = head + b["block"][:keep]
    b["sites"] = [(o + len(head), sym) for o, sym in b["sites"] if o < keep]
    b["block"] = blk
    b["offset"] = a0 + op[1]
    b["inner"] = (oi, a1 - b["offset"])


def stream_template(da, db, walk, part_title, ref, author):
    _a, ra, _b, rb, blocks, bmap = extract.extract(da, db, walk=walk)
    oa = viewop.Locator(ra, da, walk is renumber.walk)
    ends = {}
    sa = sorted((o, oi) for oi, (_c, o) in ra.objects.items())
    for k, (o, oi) in enumerate(sa):
        ends.setdefault(sa[k + 1][0] if k + 1 < len(sa) else len(da), oi)
    notes = {}
    for k, o, ow in ra.notes:
        notes.setdefault(o, []).append((k, ow))
    for b in blocks:
        if not b.get("move") and not notes.get(b["offset"]) and b["offset"] not in ends:
            reseat_inner(b, da, ra, db, rb, bmap)
    cut_len, tail_blocks = {}, []
    for b in blocks:
        if not b.get("move"):
            cut_len[b["offset"]] = cut_len.get(b["offset"], 0) + b.get("len", len(b["block"]))
    st = {"blocks": [], "edits": host_edits(da, ra, db, rb, bmap, oa, [b["offset"] for b in blocks if not b.get("move")],
                                             [(b["offset"], b["b_at"]) for b in blocks if b.get("move")],
                                             cut_len, tail_blocks,
                                             [(b["b_s"], b["b_e"]) for b in blocks if "b_s" in b])}
    blocks = blocks + tail_blocks
    for b in blocks:
        if b.get("move"):                # a host object SOLIDWORKS now writes inside an inserted block
            msites = []
            for o, sym in b["sites"]:
                m = re.match(r"(obj|u32):h(\d+)$", sym)
                if m:
                    sym = "%s:loc:%s" % (m.group(1), json.dumps(oa.key(int(m.group(2))), separators=(",", ":")))
                msites.append((o, sym))
            st["blocks"].append({"name": b["name"], "move": True, "where": ["obj", oa.key(b["obj"])],
                                 "block": b["block"].hex(), "sites": msites, "ids": [], "strings": [],
                                 "relocate": [[oa.key(q), sym] for q, sym in b["relocate"]]})
            continue
        here = notes.get(b["offset"], [])
        if "next_minus" in b:
            where = ["next_minus", b["next_minus"][0], b["next_minus"][1]]
        elif "inner" in b:
            where = ["end_minus", oa.key(b["inner"][0]), b["inner"][1]]
        elif here:
            k, ow = sorted(here, key=lambda x: x[1] is None)[0]
            where = [k, None if ow is None else oa.key(ow)]
        elif b["offset"] in ends:
            where = ["after", oa.key(ends[b["offset"]])]
        else:
            # inside an object's raw tail (a model entry's edge reference in moReferenceModel_c): measured back
            # from the end of the innermost object around it
            around = [(o, oi) for oi, (_c, o) in ra.objects.items() if o < b["offset"] < ra.ends.get(oi, -1)]
            if not around:
                raise SystemExit("block %s at %d: no note and no object ends there" % (b["name"], b["offset"]))
            _o, oi = max(around)
            where = ["end_minus", oa.key(oi), ra.ends[oi] - b["offset"]]
        sites = []
        for o, sym in b["sites"]:
            m = re.match(r"(obj|u32):h(\d+)$", sym)
            if m:
                sym = "%s:loc:%s" % (m.group(1), json.dumps(oa.key(int(m.group(2))), separators=(",", ":")))
            sites.append((o, sym))
        blk = bytearray(b["block"])
        site_at = {o for o, _ in sites}
        ids = [(o, struct.unpack_from("<I", blk, o)[0] - ref) for o in range(len(blk) - 3)
               if 0 <= struct.unpack_from("<I", blk, o)[0] - ref <= 40 and struct.unpack_from("<I", blk, o)[0] >= 8
               and not any(o - 3 <= q <= o + 3 for q in site_at)]
        strings = []
        for o, t in cstrings(bytes(blk)):
            if author and t == author:
                n = blk[o + 3]
                blk[o + 4:o + 4 + 2 * n] = ("?" * n).encode("utf-16le")
                strings.append((o, "author"))
            elif part_title in t:
                strings.append((o, "pt:" + t.replace(part_title, "{p}")))
            elif part_title.lower() in t:        # model entry names: the part title in lower case
                strings.append((o, "pl:" + t.replace(part_title.lower(), "{p}")))
        st["blocks"].append({"name": b["name"], "where": where, "block": bytes(blk).hex(), "sites": sites,
                             "ids": ids, "strings": strings})
    sch = insert.schemas(rb)
    used = {s[6:] for b in st["blocks"] for _o, s in b["sites"] if s.startswith("class:")}
    st["schemas"] = {c: sch[c] for c in sorted(used) if c in sch}
    return st


def main(A, B, part_title, out_path, kind="?"):
    xa = container.parse(open(A, "rb").read()); xb = container.parse(open(B, "rb").read())
    da = xa.get("Contents/Definition")
    r = renumber.walk(da)
    ref = struct.unpack_from("<I", da, adddetail.notes_of(r)["next_feature_id"][0] + 4)[0]
    kw = xa.get("swXmlContents/KeyWords")
    author = addsection.default_names(kw, da, part_title, ref).get("author")
    tpl = {"kind": kind, "part_title": part_title, "ref": ref, "source": B.replace("\\", "/").split("/")[-1],
           "Definition": stream_template(da, xb.get("Contents/Definition"), renumber.walk, part_title, ref, author),
           "Header2": stream_template(xa.get("Header2"), xb.get("Header2"), renumber.walk_header2, part_title, ref,
                                      author)}
    tpl["view_streams"] = [(re.sub(r"View-\d+$", "View-{}", n), int(re.search(r"View-(\d+)$", n).group(1)) - ref,
                            xb.get(n).hex()) for n in xb.names() if re.search(r"/View-\d+$", n) and n not in xa.names()]
    ka, kb = kw[1:].decode("utf-8"), xb.get("swXmlContents/KeyWords")[1:].decode("utf-8")
    va = re.findall(r'<View [^>]*Name="([^"]*)"', ka); vb = re.findall(r'<View [^>]*Name="([^"]*)"', kb)
    tpl["new_views"] = sorted(set(vb) - set(va))
    tpl["template_names"] = {"author": "?"}
    # no personal data in a shipped template: author masked above; check nothing else names it
    blob = json.dumps(tpl)
    if author and len(author) > 2 and author.encode("utf-16le").hex() in blob:
        raise SystemExit("the author's name is still in the template (an edit or body): mask it first")
    json.dump(tpl, open(out_path, "w"), indent=0)
    for s in ("Definition", "Header2"):
        st = tpl[s]
        print(s, "blocks", [(b["name"], b["where"], len(b["block"]) // 2) for b in st["blocks"]])
        print(s, "edits", len(st["edits"]), "add", sum(e["op"] == "add" for e in st["edits"]),
              "set", sum(e["op"] == "set" for e in st["edits"]), "body", [e["obj"] for e in st["edits"] if e["op"] == "body"])
    print("new views", tpl["new_views"], "streams", [n for n, _d, _b in tpl["view_streams"]])


if __name__ == "__main__":
    main(*sys.argv[1:])
