# SPDX-License-Identifier: LGPL-2.1-or-later
"""SOLIDWORKS drawing Definition stream: MFC archive walker (grammar per class).

Each class reader consumes its body with r.<primitive>() calls and r.ptr() for object pointers.
r.ptr() reads a tag: 0 = NULL, ffff = new class + object, 0x8000|c = new object of class c, else a reference.
Every reference site is recorded, so the archive can be renumbered exactly."""
import os
import re
import struct

# drawingopen r1 (post-release): skip_to_tag tests only places a tag can start. Same result as the byte loop.
# Off: Mod/FreeWorks/SolidWorksFiles DrawingFastTagScan = false, or env FW_DRW_FAST_SCAN=0.
_HIGH = re.compile(rb"[\x80-\xff]")


def _fast_skip():
    env = os.environ.get("FW_DRW_FAST_SCAN")
    if env is not None:
        return env != "0"
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "DrawingFastTagScan", True)
    except Exception:
        return True


FAST_SKIP = _fast_skip()

class WalkError(Exception):
    pass

class Reader:
    def __init__(self, data, grammar):
        self.d, self.p, self.g = data, 0, grammar
        self.count = 1           # MFC map count: 0 = NULL
        self.classes = {}        # index -> name
        self.objects = {}        # index -> (class name, tag offset)
        self.refs = []           # (offset, index, kind) kind: 'obj' | 'cls'
        self.trace = []
        self.marks = []          # (tag offset, map count before it)
        self.ends = {}           # object index -> offset just after its body
        self.notes = []          # (key, offset, owner object index) for fields an edit may change
        self.owner = []          # stack of object indices being read
        self.lenient = False     # unknown class: skip its body to the next tag (exploration only)
        self.unknown = {}        # class name -> count of objects skipped
        self.skipped = []        # (start, end) of bytes skipped without a grammar
    def need(self, n):
        if self.p + n > len(self.d):
            raise WalkError("end of stream at %d" % self.p)
    def raw(self, n):
        self.need(n); b = self.d[self.p:self.p + n]; self.p += n; return b
    def u8(self): return self.raw(1)[0]
    def u16(self): return struct.unpack("<H", self.raw(2))[0]
    def u32(self): return struct.unpack("<I", self.raw(4))[0]
    def i32(self): return struct.unpack("<i", self.raw(4))[0]
    def f64(self, n=1):
        v = struct.unpack("<%dd" % n, self.raw(8 * n)); return v if n > 1 else v[0]
    def peek16(self, at=0):
        self.need(at + 2); return struct.unpack_from("<H", self.d, self.p + at)[0]
    def cstr(self):
        if self.raw(3) != b"\xff\xfe\xff":
            raise WalkError("CString expected at %d" % (self.p - 3))
        n = self.u8()
        if n == 0xff:
            n = self.u16()
            if n == 0xffff:
                n = self.u32()
        return self.raw(2 * n).decode("utf-16-le", "replace")
    def note(self, key, offset=None):
        self.notes.append((key, self.p if offset is None else offset, self.owner[-1] if self.owner else 0))
    def is_tag(self, at):
        """A class tag at ``at``: a new class declaration or an object of a class already declared."""
        if at + 2 > len(self.d):
            return False
        v = struct.unpack_from("<H", self.d, at)[0]
        if v == 0xffff:
            if at + 6 > len(self.d):
                return False
            n = struct.unpack_from("<H", self.d, at + 4)[0]
            name = self.d[at + 6:at + 6 + n]
            return 3 <= n < 80 and name[:1].isalpha() and all(c == 95 or 48 <= c <= 57 or 65 <= c <= 90 or 97 <= c <= 122 for c in name)
        return bool(v & 0x8000) and (v & 0x7fff) in self.classes
    def skip_to_tag(self, limit=1 << 20):
        """Skip a tail that holds no pointers, up to the next class tag (measured layouts only)."""
        if FAST_SKIP and isinstance(self.d, (bytes, bytearray)):
            return self._skip_to_tag_fast(limit)
        q = self.p
        while q < len(self.d) and not self.is_tag(q):
            q += 1
            if q - self.p > limit:
                raise WalkError("no tag within %d bytes of %d" % (limit, self.p))
        self.p = q
    def _skip_to_tag_fast(self, limit):
        """drawingopen r1: the same stop as the byte-by-byte loop above. A tag's second byte has its top bit set
        (0x8000 | class index, or 0xffff for a new class), so only places where the NEXT byte is >= 0x80 are
        tested; every other place is_tag() would refuse. Stops at the first tag, else at the end; refused exactly
        when the byte loop would be (no tag in the first limit + 1 places, all inside the stream)."""
        d, start = self.d, self.p
        n = len(d)
        q = start
        while q < n:
            m = _HIGH.search(d, q + 1)
            if m is None:
                q = n
                break
            q = m.start() - 1
            if self.is_tag(q):
                break
            q += 1
        if q - start > limit:
            raise WalkError("no tag within %d bytes of %d" % (limit, start))
        self.p = q
    def ptr(self, want=None):
        at = self.p
        self.marks.append((at, self.count))   # map count before this tag
        tag = self.u16()
        if tag == 0:
            return None
        if tag == 0xffff:
            schema = self.u16(); n = self.u16(); name = self.raw(n).decode("ascii")
            ci = self.count; self.classes[ci] = name; self.count += 1
        elif tag == 0x7fff:
            idx = self.u32(); self.refs.append((at, idx, "big"))
            if idx not in self.objects: raise WalkError("bad big ref %d at %d" % (idx, at))
            return ("ref", idx)
        elif tag & 0x8000:
            ci = tag & 0x7fff
            if ci not in self.classes:
                raise WalkError("class ref %#x to unknown class at %d" % (tag, at))
            name = self.classes[ci]; self.refs.append((at, ci, "cls"))
        else:
            if tag not in self.objects:
                raise WalkError("reference %#x to unknown object at %d" % (tag, at))
            self.refs.append((at, tag, "obj"))
            if want and self.objects[tag][0] not in want and self.objects[tag][0] != "*embedded*":
                raise WalkError("expected %s, reference %d is %s at %d" % (want, tag, self.objects[tag][0], at))
            return ("ref", tag)
        oi = self.count; self.count += 1
        self.objects[oi] = (name, at)
        if want and name not in want:
            raise WalkError("expected %s, got %s at %d" % (want, name, at))
        fn = self.g.get(name)
        if fn is None and self.lenient:
            self.unknown[name] = self.unknown.get(name, 0) + 1
            self.trace.append((at, name, oi)); a = self.p; self.skip_to_tag(1 << 22); self.skipped.append((a, self.p))
            return ("obj", oi)
        if fn is None:
            raise WalkError("no grammar for class %s (object at %d)" % (name, at))
        self.trace.append((at, name, oi))
        self.owner.append(oi)
        try:
            fn(self)
        finally:
            self.owner.pop()
        self.ends[oi] = self.p
        return ("obj", oi)
