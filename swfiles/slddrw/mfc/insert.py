"""Insert archive blocks into a walked MFC Definition stream and renumber every reference."""
import struct
from . import renumber
from .walker import WalkError

def schemas(r):
    """{class name: schema} declared in this stream (from the walk)."""
    out = {}
    for at, name, oi in r.trace:
        if r.d[at:at + 2] == b"\xff\xff":
            out[name] = struct.unpack_from("<H", r.d, at + 2)[0]
    return out

def declaration(name, schema):
    b = name.encode("ascii")
    return b"\xff\xff" + struct.pack("<HH", schema, len(b)) + b

def rebuild(data, r, inserts, edits=(), schema_table=None):
    """inserts: [{"offset": P, "replace": n bytes of host replaced (default 0), "block": bytes,
                  "sites": [(off, symbol)], "host": {symbol: old host index}}]
    edits: [(offset, old_len, new_bytes)] host field edits (must not touch reference sites).
    Symbols: "class:<name>", "obj:self@<tag offset in block>", "obj:ins:<insert name>@<tag offset in that
    block>" (a reference into another insert given a "name"), or a host key looked up in "host". "u32:" + the
    same forms marks a u32 field holding a map index.
    Returns the new stream."""
    schema_table = dict(schema_table or {}); schema_table.update(schemas(r))
    inserts = sorted(inserts, key=lambda x: x["offset"])
    # class index (old numbering) of every host class, and where it was declared
    host_class_at = {}
    for at, name, oi in r.trace:
        if r.d[at:at + 2] == b"\xff\xff":
            host_class_at[name] = (oi - 1, at)
    # objects inside replaced host spans are removed (their indices vanish; nothing outside may refer to them)
    removed = set()
    spans = []
    redeclared = []     # (class, old class index, span end): declarations inside removed spans
    for ins in inserts:
        a, b = ins["offset"], ins["offset"] + ins.get("replace", 0)
        if b > a:
            spans.append((a, b))
            for at, name, oi in r.trace:
                if a <= at < b:
                    if r.d[at:at + 2] == b"\xff\xff":
                        redeclared.append((name, oi - 1, b))
                        removed.add(oi - 1)
                    removed.add(oi)
    gone_classes = {ci for _n, ci, _b in redeclared}
    relocated = {}      # removed host object -> (insert, symbol of its copy in a block): moves (extract.moves)
    for ins in inserts:
        for idx, sym in ins.get("relocate", ()):
            relocated[idx] = sym
    for at, idx, kind in r.refs:
        if kind == "cls" and idx in gone_classes:
            continue
        if idx in removed and idx not in relocated and not any(a <= at < b for a, b in spans):
            raise WalkError("object %d is removed but referenced at %d" % (idx, at))

    def in_span(at):
        return any(a <= at < b for a, b in spans)

    # a class the host first declares after an insertion point that uses it: the block declares it and the
    # host's later declaration becomes a plain class reference (drw-witness-03 W06: suObArray); a declaration
    # inside a moved (replaced) span just goes away
    moved = {}          # name -> (old class index, declaration offset, declaration length)
    for ins in inserts:
        for o, sym in ins["sites"]:
            name = sym[6:] if sym.startswith("class:") else None
            if name and name in host_class_at and host_class_at[name][1] >= ins["offset"] and name not in moved:
                at = host_class_at[name][1]
                moved[name] = (host_class_at[name][0], at, 6 + struct.unpack_from("<H", r.d, at + 4)[0])
    redeclared = [x for x in redeclared if x[0] not in moved]
    # a removed span held the first declaration of a class that is used later: the first later object of that
    # class declares it instead (SOLIDWORKS W11: deleting the first projected view)
    redeclare = {}      # class -> (tag offset of its first later object, old class index)
    for name, ci_old, b in redeclared:
        later = [at for at, idx, kind in r.refs if kind == "cls" and idx == ci_old and at >= b
                 and not any(a0 <= at < b0 for a0, b0 in spans)]
        if later:
            redeclare[name] = (min(later), ci_old)
    inserts = sorted(list(inserts) + [dict(offset=t, redeclare=name, block=b"", sites=[], host={})
                                      for name, (t, _ci) in redeclare.items()], key=lambda x: x["offset"])
    removed |= {ci for ci, _at, _n in moved.values()}
    removed_sorted = sorted(removed)

    def removed_below(i):
        import bisect
        return bisect.bisect_left(removed_sorted, i)

    plans = []
    shift = []          # (old insertion index, size)
    new_classes = {}    # name -> new class index (declared by an earlier block)
    for ins in inserts:
        P = ins["offset"]; I = renumber.index_at(r, P)
        first_new = I - removed_below(I) + sum(sz for i0, sz in shift)
        if ins.get("redeclare"):
            new_classes[ins["redeclare"]] = first_new
            shift.append((I, 1))
            continue
        counter = first_new
        tags = sorted((o, s) for o, s in ins["sites"] if s.startswith("class:"))
        local = {}      # tag offset -> new object index
        tag_bytes = {}  # tag offset -> bytes to emit
        for o, sym in tags:
            name = sym[6:]
            if name in host_class_at and host_class_at[name][1] < P and name not in moved:
                ci_old = host_class_at[name][0]
                ci = ci_old - removed_below(ci_old) + sum(sz for i0, sz in shift if i0 <= ci_old)
                tag_bytes[o] = struct.pack("<H", 0x8000 | ci); local[o] = counter; counter += 1
            elif name in new_classes:
                tag_bytes[o] = struct.pack("<H", 0x8000 | new_classes[name]); local[o] = counter; counter += 1
            else:
                if name not in schema_table:
                    raise WalkError("no schema known for new class %s" % name)
                tag_bytes[o] = declaration(name, schema_table[name])
                new_classes[name] = counter; local[o] = counter + 1; counter += 2
        size = counter - first_new
        plans.append((ins, I, first_new, local, tag_bytes, size))
        shift.append((I, size))

    def new_index(i):
        return i - removed_below(i) + sum(sz for i0, sz in shift if i0 <= i)

    named = {ins["name"]: local for ins, _I, _f, local, _t, _s in plans if ins.get("name")}

    def resolve(ins, local, sym):
        """New map index for an object symbol: own block, another named block, or a host object."""
        if sym.startswith("self@"):
            return local[int(sym[5:])]
        if sym.startswith("ins:"):
            name, at = sym[4:].rsplit("@", 1)
            return named[name][int(at)]
        return new_index(ins["host"]["obj:" + sym])

    # host bytes with refs renumbered and field edits applied
    out = bytearray(data)
    moved_ci = {ci: name for name, (ci, _at, _n) in moved.items()}
    moved_ci.update({ci: name for name, (_t, ci) in redeclare.items()})
    for at, idx, kind in r.refs:
        if kind == "cls" and idx in moved_ci:
            struct.pack_into("<H", out, at, 0x8000 | new_classes[moved_ci[idx]])
            continue
        if idx in removed:
            if idx in relocated and kind == "obj" and not in_span(at):
                struct.pack_into("<H", out, at, resolve(None, None, relocated[idx]))
            continue                      # inside a removed span
        n = new_index(idx)
        if n >= 0x7fff: raise WalkError("index %d needs a big reference" % n)
        if kind == "cls":
            struct.pack_into("<H", out, at, 0x8000 | n)
        elif kind == "obj":
            struct.pack_into("<H", out, at, n)
        else:
            struct.pack_into("<I", out, at + 2, n)
    for at, name, oi in r.trace:
        if name in renumber.SELF_INDEX and oi not in removed:
            p = renumber.self_index_at(data, at, name)
            struct.pack_into("<H", out, p, new_index(oi))
    for p in renumber.index_fields(r):          # u32 fields holding a map index (a view label's folder)
        if any(a <= p < b for a, b in spans):
            continue
        v = struct.unpack_from("<I", data, p)[0]
        if v in removed:
            raise WalkError("object %d is removed but its index is held at %d" % (v, p))
        struct.pack_into("<I", out, p, new_index(v))
    pieces = [(off, old_len, new) for off, old_len, new in edits]
    for name, (ci, at, n) in moved.items():
        if not in_span(at):
            pieces.append((at, n, struct.pack("<H", 0x8000 | new_classes[name])))
    for name, (t, _ci) in redeclare.items():
        pieces.append((t, 2, declaration(name, schema_table[name])))
    for ins, I, first_new, local, tag_bytes, size in plans:
        blk = bytearray(ins["block"])
        for o, sym in ins["sites"]:
            if sym.startswith("obj:"):
                struct.pack_into("<H", blk, o, resolve(ins, local, sym[4:]))
            elif sym.startswith("u32:"):          # a u32 field holding a map index (index_fields)
                struct.pack_into("<I", blk, o, resolve(ins, local, sym[4:]))
        # splice class tags (declarations change length)
        parts, cur = [], 0
        for o in sorted(tag_bytes):
            parts.append(bytes(blk[cur:o])); parts.append(tag_bytes[o]); cur = o + 2
        parts.append(bytes(blk[cur:]))
        pieces.append((ins["offset"], ins.get("replace", 0), b"".join(parts)))
    pieces.sort(key=lambda x: (x[0], x[1]))   # an insert before a field edit at the same offset (its tail)
    res, cur = bytearray(), 0
    for off, old_len, new in pieces:
        if off < cur: raise WalkError("overlapping edits at %d" % off)
        res += out[cur:off] + new; cur = off + old_len
    res += out[cur:]
    return bytes(res)
