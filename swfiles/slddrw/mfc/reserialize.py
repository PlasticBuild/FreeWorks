# SPDX-License-Identifier: LGPL-2.1-or-later
"""Write a walked Definition archive again, object by object, the way MFC serializes it.

Every object is written where it is first reached: whole (with its class declared on the first object of
that class), and as a reference everywhere after. Index numbering is recomputed from scratch, so dropping a
pointer (deleting a center mark from its list) moves any object or class first written inside the dropped
part to its next reference and renumbers every later reference: what SOLIDWORKS's own save does (witness W01:
the next center mark takes over the class declarations of the deleted first one).

With nothing dropped the output equals the input byte for byte (tested on every walkable drawing)."""
import struct
import sys

from . import renumber
from .walker import WalkError


class Archive:
    """Object tree of a strictly walked Definition stream."""

    def __init__(self, data, r):
        self.d, self.r = data, r
        self.name, self.tag_at, self.body_at = {}, {}, {}
        self.decl = set()
        for at, name, oi in r.trace:
            self.name[oi], self.tag_at[oi] = name, at
            if data[at:at + 2] == b"\xff\xff":
                n = struct.unpack_from("<H", data, at + 4)[0]
                self.body_at[oi] = at + 6 + n
                self.decl.add(oi)
            else:
                self.body_at[oi] = at + 2
        self.schema = {}
        for oi in self.decl:
            self.schema[self.name[oi]] = struct.unpack_from("<H", data, self.tag_at[oi] + 2)[0]
        # pointer sites: new objects (by tag offset) and references (obj / big)
        sites = [(at, "new", oi) for oi, at in self.tag_at.items()]
        sites += [(at, kind, idx) for at, idx, kind in r.refs if kind in ("obj", "big")]
        sites.sort()
        # direct sites of each object: inside its body, not inside a nested object
        self.children = {oi: [] for oi in self.name}
        self.root = min(self.tag_at, key=lambda o: self.tag_at[o])
        stack = []
        for at, kind, x in sites:
            while stack and at >= r.ends[stack[-1]]:
                stack.pop()
            if stack:
                self.children[stack[-1]].append((at, kind, x))
            if kind == "new":
                stack.append(x)
        self.index_fields = renumber.index_fields(r)
        self.self_index = {}
        for oi, name in self.name.items():
            if name in renumber.SELF_INDEX:
                self.self_index[oi] = renumber.self_index_at(data, self.tag_at[oi], name)

    def subtree(self, oi):
        """Objects written inside oi (oi included), in stream order."""
        out, todo = [], [oi]
        while todo:
            o = todo.pop()
            out.append(o)
            todo.extend(x for at, kind, x in self.children[o] if kind == "new")
        return out

    def write(self, drop=(), u16_edits=None, patches=()):
        """drop: tag or reference offsets of pointers to leave out (with whatever only they reach).
        u16_edits: {offset: new u16} for list counts inside bodies.
        patches: [(offset, old length, new bytes)] byte edits inside bodies, away from pointer sites (new
        bytes may be shorter: sketch records trimmed)."""
        d, drop = self.d, set(drop)
        patches = sorted(list(patches) + [(o, 2, struct.pack("<H", v)) for o, v in (u16_edits or {}).items()])
        for (o1, l1, _), (o2, _l2, _) in zip(patches, patches[1:]):
            if o1 + l1 > o2:
                raise WalkError("overlapping patches at %d and %d" % (o1, o2))
        u16_edits = patches
        out = bytearray(d[:self.tag_at[self.root]])
        index = {}                 # old object index -> new
        class_index = {}           # class name -> new class index
        count = [1]
        fixups = []                # (output offset, old object index) of index fields
        sys.setrecursionlimit(max(sys.getrecursionlimit(), 20000))

        def ref(oi):
            n = index[oi]
            if n < 0x7fff:
                out.extend(struct.pack("<H", n))
            else:
                out.extend(struct.pack("<HI", 0x7fff, n))

        def emit(oi):
            name = self.name[oi]
            if name in class_index:
                ci = class_index[name]
                if ci >= 0x7fff:
                    raise WalkError("class index %d needs a big tag" % ci)
                out.extend(struct.pack("<H", 0x8000 | ci))
            else:
                b = name.encode("ascii")
                out.extend(b"\xff\xff" + struct.pack("<HH", self.schema[name], len(b)) + b)
                class_index[name] = count[0]; count[0] += 1
            index[oi] = count[0]; count[0] += 1
            start = len(out)
            cur = self.body_at[oi]
            for at, kind, x in self.children[oi]:
                self._copy(out, cur, at, u16_edits, fixups)
                cur = at + (2 if kind != "big" else 6)
                if kind == "new":
                    cur = self.r.ends[x]
                if at in drop:
                    continue
                target = x
                if target in index:
                    ref(target)
                else:
                    emit(target)
            self._copy(out, cur, self.r.ends[oi], u16_edits, fixups)
            if oi in self.self_index:
                p = start + (self.self_index[oi] - self.body_at[oi])
                struct.pack_into("<H", out, p, index[oi])

        emit(self.root)
        out.extend(d[self.r.ends[self.root]:])
        for q, old in fixups:              # u32 fields holding a map index as a plain number (view labels)
            if old not in index:
                raise WalkError("an index field names object %d, which the edit removes" % old)
            struct.pack_into("<I", out, q, index[old])
        return bytes(out)

    def _copy(self, out, a, b, patches, fixups):
        """Copy source bytes [a, b) with the patches applied; note where each index field inside lands."""
        q = len(out)
        cur, shift = a, []
        for off, old_len, new in patches:
            if off + old_len <= a or off >= b:
                continue
            if off < a or off + old_len > b:
                raise WalkError("a patch at %d crosses an object boundary" % off)
            out.extend(self.d[cur:off]); out.extend(new); cur = off + old_len
            shift.append((off, old_len, len(new)))
        out.extend(self.d[cur:b])
        for off in self.index_fields:
            if a <= off and off + 4 <= b:
                moved = 0
                for p0, ol, nl in shift:
                    if p0 < off + 4 and off < p0 + ol:
                        raise WalkError("a patch at %d changes an index field" % p0)
                    if p0 + ol <= off:
                        moved += nl - ol
                fixups.append((q + off - a + moved, struct.unpack_from("<I", self.d, off)[0]))
