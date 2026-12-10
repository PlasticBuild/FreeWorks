# SPDX-License-Identifier: LGPL-2.1-or-later
"""SOLIDWORKS's inserted spans between two saves of one drawing (A before, B after an edit), as insert.rebuild()
templates: each block with its class tags normalized to 2 bytes, its references as sites (own objects, other
blocks, or host objects 'h<index in A>') and the offset in A where it goes. Used to measure what SOLIDWORKS
writes for an edit (tools/build_detail_template.py)."""
import struct, difflib
from . import renumber

def walkd(d, walk=None):
    r = (walk or renumber.walk)(d)
    return d, r, sorted((o, c, oi) for oi, (c, o) in r.objects.items())

def db_bytes_equal(da, a, i, db, b, j):
    """Object a[i] in A and b[j] in B have the same length (a cheap check that they are the same object)."""
    ea = a[i + 1][0] if i + 1 < len(a) else len(da); eb = b[j + 1][0] if j + 1 < len(b) else len(db)
    return ea - a[i][0] == eb - b[j][0]

def extract(A, B, walk=None):
    da, ra, a = walkd(A, walk); db, rb, b = walkd(B, walk)
    sm = difflib.SequenceMatcher(None, [c for _, c, _ in a], [c for _, c, _ in b], autojunk=False)
    bmap = {}; spans = []; deleted = []
    ops = [list(x) for x in sm.get_opcodes()]
    # slide pure inserts right over repeated classes (SOLIDWORKS appends log entries at the end of the list)
    for k, (op, i1, i2, j1, j2) in enumerate(ops):
        if op == 'insert' and k + 1 < len(ops) and ops[k + 1][0] == 'equal' and k > 0 and ops[k - 1][0] == 'equal':
            while (j2 < len(b) and i1 < len(a) and b[j1][1] == b[j2][1] and a[i1][1] == b[j2][1]
                   and ops[k + 1][2] - ops[k + 1][1] > 1 and db_bytes_equal(da, a, i1, db, b, j1)):
                ops[k - 1][2] += 1; ops[k - 1][4] += 1
                i1 += 1; i2 += 1; j1 += 1; j2 += 1
                ops[k + 1][1] += 1; ops[k + 1][3] += 1
            ops[k] = [op, i1, i2, j1, j2]
    for op, i1, i2, j1, j2 in ops:
        if op == 'equal':
            for i, j in zip(range(i1, i2), range(j1, j2)): bmap[b[j][2]] = a[i][2]
        elif op == 'insert':
            if {c for _, c, _ in b[j1:j2]} <= {'moLogs_c', 'moStamp_c'}:
                # log entries: SOLIDWORKS appends them right before the next-feature-id field
                nfb = [o for k, o, _ in rb.notes if k == 'next_feature_id'][0]
                nfa = [o for k, o, _ in ra.notes if k == 'next_feature_id'][0]
                jend = max(j for j in range(len(b)) if b[j][0] < nfb) + 1
                s = b[jend - (j2 - j1)][0]; e = nfb; P = nfa
            elif split_at_notes(ra, rb, db, b, j1, j2, bmap, spans):
                continue
            else:
                s = b[j1][0]; e = b[j2][0] if j2 < len(b) else len(db)
                P = a[i1][0] if i1 < len(a) else len(da)
                if j1 > 0 and i1 > 0:
                    # the insert sits inside the raw tail of the object before it (a view's detail circle in
                    # its view tail): the rest of that tail follows the new objects in B
                    k = s - b[j1 - 1][0]; P2 = a[i1 - 1][0] + k; t = P - P2
                    if t > 0:
                        assert len(da[P2:P]) == t and e - t > s
                        P = P2; e -= t
                anchor = (a[i1 - 1][2], s - b[j1 - 1][0]) if i1 > 0 else None
            spans.append(dict(s=s, e=e, P=P, anchor=None if {c for _, c, _ in b[j1:j2]} <= {'moLogs_c', 'moStamp_c'} else anchor))
        elif op == 'delete':
            deleted.extend(a[i1:i2])     # objects SOLIDWORKS now writes earlier, inside an inserted block (moves)
        else:
            raise ValueError('not a pure insert: %s %s %s' % (op, [c for _, c, _ in a[i1:i2]], [c for _, c, _ in b[j1:j2]]))
    # class indices map too (declarations are objects in the map)
    for at, name, oi in rb.trace:
        pass
    span_of = lambda off: next((k for k, sp in enumerate(spans) if sp['s'] <= off < sp['e']), None)
    blocks = []
    for k, sp in enumerate(spans):
        s, e = sp['s'], sp['e']
        tags = {}; decl = []
        for at, name, oi in rb.trace:
            if s <= at < e:
                if db[at:at + 2] == b'\xff\xff':
                    n = struct.unpack_from('<H', db, at + 4)[0]; decl.append((at - s, 6 + n, name))
                tags[oi] = (at - s, name)
        def norm(o, decl=decl):
            return o - sum(L - 2 for d0, L, _ in decl if d0 < o)
        sp['norm'] = norm; sp['tags'] = tags
        out = bytearray(); cur = 0
        for d0, L, name in sorted(decl):
            out += db[cur + s:d0 + s] + b'\0\0'; cur = d0 + L
        out += db[s + cur:e]
        sp['block'] = bytes(out)
    host = {}
    def sym_for(idx):
        kk = next((k for k, sp in enumerate(spans) if idx in sp['tags']), None)
        if kk is not None:
            return kk, spans[kk]['norm'](spans[kk]['tags'][idx][0])
        if idx not in bmap: raise ValueError('host object %d (%s) unmapped' % (idx, rb.objects.get(idx)))
        host['obj:h%d' % bmap[idx]] = bmap[idx]
        return None, 'h%d' % bmap[idx]
    for k, sp in enumerate(spans):
        sites = [(sp['norm'](o), 'class:' + name) for oi, (o, name) in sp['tags'].items()]
        for at, idx, kind in rb.refs:
            if not sp['s'] <= at < sp['e']: continue
            o = sp['norm'](at - sp['s'])
            if kind == 'cls':
                continue      # class refs: handled by tags (class tags inside block)
            if kind != 'obj': raise ValueError('big ref in block at %d' % at)
            kk, v = sym_for(idx)
            sites.append((o, 'obj:' + (('self@%d' % v) if kk == k else ('ins:s%d@%d' % (kk, v)) if kk is not None else v)))
        for p in (renumber.index_fields(rb) if walk is None else ()):
            if sp['s'] <= p < sp['e']:
                idx = struct.unpack_from('<I', db, p)[0]
                kk, v = sym_for(idx)
                sites.append((sp['norm'](p - sp['s']), 'u32:' + (('self@%d' % v) if kk == k else ('ins:s%d@%d' % (kk, v)) if kk is not None else v)))
        blocks.append(dict(name='s%d' % k, offset=sp['P'], block=sp['block'], sites=sorted(set(sites)), host=host, len=sp['e'] - sp['s'], anchor=sp['anchor'], b_s=sp['s'], b_e=sp['e']))
    blocks += moves(ra, rb, db, deleted, spans, bmap, sym_for)
    rb.sym_for = sym_for                  # host_edits: references in a grown raw tail (build_view_op_template)
    return da, ra, db, rb, blocks, bmap


SPLIT_KEYS = ("view_model_ref",)


def split_at_notes(ra, rb, db, b, j1, j2, bmap, spans):
    """An inserted run that SOLIDWORKS writes in two places with host bytes between them (a broken-out
    section: its boundary line at the end of the view's features, its part reference after the view's
    profile lists, the view's own settings between). Split where a SPLIT_KEYS note of B starts a new object
    after a gap; each piece goes to the note at its start (A's note of the same kind and owner). Returns
    False when the run is one piece."""
    new = b[j1:j2]
    end = lambda y: rb.ends.get(y[2], y[0])      # noqa: E731  (objects inside an embedded model: no end)
    tops = [x for x in new if not any(y[0] < x[0] < end(y) for y in new if y is not x)]
    notes = {}
    for k, o, ow in rb.notes:
        notes.setdefault(o, []).append((k, ow))
    # a cut where host bytes come between two new objects: at a SPLIT_KEYS note (broken-out), or where both
    # pieces end at a note (an auxiliary view: its arrow ends the parent's feature list, the view itself
    # ends the sheet's)
    cuts = [x for i, x in enumerate(tops) if i and end(tops[i - 1]) < x[0]
            and (any(k in SPLIT_KEYS for k, _ in notes.get(x[0], ()))
                 or (notes.get(end(tops[i - 1])) and notes.get(end(tops[-1]))))]
    if not cuts:
        return False
    pieces, cur = [], []
    for x in tops:
        if x in cuts and cur:
            pieces.append(cur); cur = []
        cur.append(x)
    pieces.append(cur)
    out = []
    for pc in pieces:
        s, e = pc[0][0], end(pc[-1])
        # a piece goes to A's note at its start, or (the boundary line: written just before the view's
        # feature list ends) at its end
        here = notes.get(s, []) or notes.get(e, [])
        P = None
        for k, ow in here:
            ia = bmap.get(ow) if ow else None
            hits = [o for kk, o, oa in ra.notes if kk == k and (oa == ia if ow else True)]
            if len(hits) == 1:
                P = hits[0]
                break
        if P is None:
            return False
        out.append(dict(s=s, e=e, P=P, anchor=None))
    spans.extend(out)
    return True


def moves(ra, rb, db, deleted, spans, bmap, sym_for):
    """Objects A writes at one place that B writes earlier, inside an inserted block, leaving a reference behind
    (a broken-out section's part model takes over the part's reference objects: drw-witness-06 W23/W24).
    Each moved subtree becomes a block that replaces A's bytes from the object's tag up to A's next object
    (the subtree and the raw bytes after it) by B's bytes there: the 2-byte reference to the copy and what
    follows it. 'relocate' sends every other reference to a moved object to its copy. Moved objects are
    matched in class order with the objects of that class inside the inserted blocks."""
    if not deleted:
        return []
    names_b = {oi: name for at, name, oi in rb.trace}
    pool = {}                               # class -> [(block k, tag offset in B, B index)] in stream order
    for k, sp in enumerate(spans):
        for oi, (o, name) in sorted(sp['tags'].items(), key=lambda kv: kv[1][0]):
            pool.setdefault(names_b.get(oi, name), []).append((k, o, oi))
    gone = {oi for _o, _c, oi in deleted}
    sa = sorted(o for _c, o in ra.objects.values())
    a_at = {o: oi for oi, (_c, o) in ra.objects.items()}
    inv = {v: k for k, v in bmap.items()}
    tops = [oi for _o, _c, oi in sorted(deleted)
            if not any(ra.objects[p][1] < ra.objects[oi][1] < ra.ends[p] for p in gone if p != oi)]

    def where_was(oi):
        at, end = ra.objects[oi][1], ra.ends[oi]
        prev = max(o for o in sa if o < at)
        nxt = min([o for o in sa if o >= end] or [None])
        if a_at[prev] not in inv or nxt is None or a_at[nxt] not in inv:
            raise ValueError('moved object %d: its neighbours are not matched' % oi)
        return rb.objects[inv[a_at[prev]]][1], rb.objects[inv[a_at[nxt]]][1]

    used = set()
    target, copy_of = {}, {}                # A index -> symbol of its copy / B index of its copy
    for top in tops:
        # the top object's copy: the candidate of its class that B references where A had it (W24: several
        # copies of a class sit in the inserted blocks); the objects inside it follow its copy in order
        pb, nb = where_was(top)
        c = ra.objects[top][0]
        cand = [x for x in pool.get(c, []) if x[2] not in used and x[2] not in bmap]
        refd = {idx for r_at, idx, kind in rb.refs if kind == 'obj' and pb < r_at < nb}
        hit = [x for x in cand if x[2] in refd]
        if not hit:
            # no copy: SOLIDWORKS wrote a reference to an equal host object instead (W24: a moExtObject_c's
            # string handle becomes a reference to the same string written earlier). Nothing inside may stay
            # referenced from elsewhere (rebuild refuses a reference to a removed object).
            copy_of[top] = None
            continue
        k, o, ib = hit[0]
        used.add(ib); target[top] = 'ins:s%d@%d' % (k, spans[k]['norm'](o)); copy_of[top] = ib
        at, end = ra.objects[top][1], ra.ends[top]
        for _o2, c2, oi in sorted(deleted):
            if oi == top or not at <= ra.objects[oi][1] < end:
                continue
            cand = [x for x in pool.get(c2, []) if x[2] not in used and x[2] not in bmap and x[0] == k]
            if not cand:
                raise ValueError("moved object %d (%s): no copy in its parent's block" % (oi, c2))
            k2, o2, ib2 = min(cand, key=lambda x: (x[1] < o, abs(x[1] - o)))   # nearest after, else before
            used.add(ib2); target[oi] = 'ins:s%d@%d' % (k2, spans[k2]['norm'](o2)); copy_of[oi] = ib2
    out = []
    for n, oi in enumerate(tops):
        at, end = ra.objects[oi][1], ra.ends[oi]
        inside = [q for q in gone if at <= ra.objects[q][1] < end]
        others = [q for q, (_c, o) in ra.objects.items() if at <= o < end and q not in gone]
        if others:
            raise ValueError('moved object %d holds objects that stay (%s)' % (oi, others[:3]))
        prev = max(o for o in sa if o < at)
        nxt = min([o for o in sa if o >= end] or [None])
        if a_at[prev] not in inv or nxt is None or a_at[nxt] not in inv:
            raise ValueError('moved object %d: its neighbours are not matched' % oi)
        pb, nb = rb.objects[inv[a_at[prev]]][1], rb.objects[inv[a_at[nxt]]][1]
        if copy_of[oi] is None:
            b0 = pb + (at - prev)            # where A's tag was, after the same leading bytes
        else:
            here = [r_at for r_at, idx, kind in rb.refs if kind == 'obj' and idx == copy_of[oi] and pb < r_at < nb]
            if len(here) != 1:
                raise ValueError('moved object %d: %d references to its copy where it was' % (oi, len(here)))
            b0 = here[0]
        sites = []
        for r_at, idx, kind in rb.refs:
            if b0 <= r_at < nb:
                if kind != 'obj':
                    raise ValueError('moved object %d: a %s reference after it' % (oi, kind))
                kk, v = sym_for(idx)
                sites.append((r_at - b0, 'obj:' + (('ins:s%d@%d' % (kk, v)) if kk is not None else v)))
        out.append(dict(name='m%d' % n, move=True, obj=oi, offset=at, replace=nxt - at, block=bytes(db[b0:nb]),
                        b_at=b0, sites=sorted(sites), relocate=sorted((q, target[q]) for q in inside if q in target),
                        host={}, len=nb - b0, anchor=None))
    return out
