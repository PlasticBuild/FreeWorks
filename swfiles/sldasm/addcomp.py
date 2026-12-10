# SPDX-License-Identifier: LGPL-2.1-or-later
"""A new instance of a part that is already in a SOLIDWORKS assembly, written without SOLIDWORKS (in progress).

Decoded from SOLIDWORKS 2024's own add of MkPin-3 to MECH (sw-mates-01 addinst) and its own delete of MkTab-1
(delcomp); notes in sldasm-050/DECODE-ADDINST.md.

Config-0 is an MFC archive whose map is preloaded: the tag right after the moReference_c declaration is
moNodeName_c's, the second class declared, so base = that tag - 3. The component list is a u16 count followed by
one record per component, each record 4 objects (moReference_c, moNodeName_c, moExtFeature_c,
moCStringHandle_c) running to the next record's moReference_c tag; the last one runs to 4 zero bytes that close
the list. SOLIDWORKS puts a new record last; every tag and reference after it that names an object from the new
record's first index on moves up by the record's object count.
"""

import re
import struct

from . import archive as A

REC_CLASSES = ("moReference_c", "moNodeName_c", "moExtFeature_c", "moCStringHandle_c")
_REF_DECL = b"\xff\xff\x01\x00\x0d\x00moReference_c"
_ASM_BODY_LEN = 18


class AddError(ValueError):
    pass


def _cs(text):
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16-le")


def _f32(d, j):
    if j < 0 or j + 4 > len(d):
        return False
    x = struct.unpack_from("<f", d, j)[0]
    return x == x and 1e-6 < abs(x) < 1e6


def _datalike(d, p):
    """The two bytes at p sit inside a plausible double, or inside a run of plausible floats (sw-mates-01
    addinst: SOLIDWORKS left "34 80" inside f32 runs alone while it renumbered the tags around them)."""
    if any(A._plain_double(d, j) for j in range(p - 6, p + 1)):
        return True
    return any(_f32(d, j) and (_f32(d, j - 4) or _f32(d, j + 4)) for j in (p - 2, p))


def _text_spans(d):
    out = []
    i = d.find(b"\xff\xfe\xff")
    while i >= 0:
        if i + 3 < len(d):
            out.append((i, i + 4 + 2 * d[i + 3]))
        i = d.find(b"\xff\xfe\xff", i + 1)
    i = d.find(b"\xff\xff\x01\x00")
    while i >= 0:
        if i + 6 <= len(d):
            out.append((i, i + 6 + struct.unpack_from("<H", d, i + 4)[0]))
        i = d.find(b"\xff\xff\x01\x00", i + 1)
    return out


class Config0:
    """The component list of a Config-0 stream."""

    def __init__(self, d):
        self.d = d
        r = d.find(_REF_DECL)
        if r < 2:
            raise AddError("Config-0 has no component list")
        self.base = d[r + len(_REF_DECL)] - 3
        if d[r + len(_REF_DECL) + 1] != 0x80 or not 0 <= self.base < 64:
            raise AddError("Config-0's first record does not open as expected")
        try:
            A._check_identity(d, 0, self.base)
        except A.ArchiveError as exc:
            raise AddError("Config-0's object map does not read back: %s" % exc)
        self.ev, self.names = A._scan(d, 0, self.base)
        self.count_at = r - 2
        count = struct.unpack_from("<H", d, self.count_at)[0]
        ev = [e for e in self.ev if e[2] in ("DECL", "NEW")]
        starts = [k for k, e in enumerate(ev) if self.names.get(e[3]) == "moReference_c"]
        if len(starts) != count:
            raise AddError("Config-0 lists %d components but holds %d records" % (count, len(starts)))
        self.records = []
        for n, k in enumerate(starts):
            stop = starts[n + 1] if n + 1 < len(starts) else k + 4
            objs = ev[k:stop]
            cls = [self.names.get(e[3]) for e in objs]
            # the first record also declares the classes and holds the assembly's own path and name handles
            # (6 objects in MECH); every other record is exactly the 4
            plain = cls == list(REC_CLASSES) and all(e[2] == "NEW" for e in objs)
            if n > 0 and not plain:
                raise AddError("component record %d does not hold the 4 objects expected" % (n + 1))
            if cls[:2] != list(REC_CLASSES[:2]) or cls[-1] != REC_CLASSES[-1]:
                raise AddError("component record %d does not open or close as expected" % (n + 1))
            self.records.append({"start": objs[0][0], "objs": objs, "plain": plain})
        for n, rec in enumerate(self.records):
            if n + 1 < len(self.records):
                rec["end"] = self.records[n + 1]["start"]
            else:
                nxt = [e for e in self.ev if e[0] > rec["objs"][-1][0] and e[2] in ("DECL", "NEW")]
                if not nxt:
                    raise AddError("nothing follows the component list")
                end = nxt[0][0] - 4
                if self.d[end:end + 4] != bytes(4):
                    raise AddError("the component list does not close as expected")
                rec["end"] = end
        for rec in self.records:
            rec["name"], rec["name_ref"] = self._names(rec)

    def _names(self, rec):
        """(instance name, offset of the u16 after its second copy): the record names its instance after the
        moNodeName_c tag and after the moCStringHandle_c tag; the u16 after the second points back at the
        record's moReference_c object."""
        d = self.d
        p1 = rec["objs"][1][0] + rec["objs"][1][1]
        p2 = rec["objs"][-1][0] + rec["objs"][-1][1]
        out = []
        for p in (p1, p2):
            if d[p:p + 3] != b"\xff\xfe\xff":
                raise AddError("a component record's name is not where expected")
            n = d[p + 3]
            out.append((d[p + 4:p + 4 + 2 * n].decode("utf-16-le"), p + 4 + 2 * n))
        if out[0][0] != out[1][0]:
            raise AddError("a component record names two instances")
        ref = struct.unpack_from("<H", d, out[1][1])[0]
        if ref != rec["objs"][0][4]:
            raise AddError("component %s: the reference after its name is not its own record" % out[0][0])
        return out[0][0], out[1][1]

    def _ordinal_at(self, buf, start):
        """Offset of a record's list ordinal: u16 after "ff ff ff ff 00 00" past its configuration name."""
        c = buf.find(b"\xff\xfe\xff", start + 4)      # the first named CString after the name: its configuration
        while c >= 0 and buf[c + 3] == 0:
            c = buf.find(b"\xff\xfe\xff", c + 4)
        if c < 0:
            raise AddError("a component record has no configuration name")
        c = c + 4 + 2 * buf[c + 3]
        q = buf.find(b"\xff\xff\xff\xff\x00\x00", c)
        if q < 0 or q - c > 64:
            raise AddError("a component record's ordinal is not where expected")
        return q + 6

    def ordinal(self, rec):
        o = self._ordinal_at(self.d, rec["objs"][1][0] + rec["objs"][1][1])
        return struct.unpack_from("<H", self.d, o)[0]

    def record(self, name):
        for rec in self.records:
            if rec["name"] == name:
                return rec
        raise AddError("%s is not a top-level component record" % name)

    def top(self):
        return max(e[4] for e in self.ev if e[2] != "REF")

    def insert_copy(self, src, new_name, new_id):
        """Config-0 bytes with a copy of src's record appended to the list as new_name, its component id
        new_id. The copy keeps src's place (move it after). Returns bytes."""
        d = self.d
        rec = self.record(src)
        if not rec["plain"]:
            raise AddError("%s's record is the list's first, which also holds the assembly's own data; a copy is "
                           "made only from another instance" % src)
        a, b = rec["start"], rec["end"]
        last = self.records[-1]
        at = last["end"]
        first_new = max(e[4] for e in self.ev if e[0] < at and e[2] != "REF") + 1
        k = 4
        # the copy: tags for its 4 objects, its names, its own reference, its id
        body = bytearray()
        pos = a
        mapping = {}
        nxt = first_new
        for e in rec["objs"]:
            body += d[pos:e[0]]
            body += struct.pack("<H", 0x8000 | e[3])
            mapping[e[4]] = nxt
            nxt += 1
            pos = e[0] + e[1]
        body += d[pos:b]
        body = bytes(body)
        # offsets inside the copy are found again (a DECL became a 2-byte tag)
        old = rec["name"]
        o1 = body.find(_cs(old))
        o2 = body.find(_cs(old), o1 + 1)
        if o1 < 0 or o2 < 0:
            raise AddError("the copied record's names were not found")
        ref_at = o2 + len(_cs(old))
        id_at = o1 + len(_cs(old)) + 8
        if body[o1 + len(_cs(old)) + 1:id_at] != bytes(6) + b"\x40":
            raise AddError("the copied record's component id is not where expected")
        body = bytearray(body)
        struct.pack_into("<H", body, ref_at, mapping[rec["objs"][0][4]])
        old_id = struct.unpack_from("<I", body, id_at)[0]
        struct.pack_into("<I", body, id_at, new_id)
        # the id again, as u32 right before the name handle's tag
        id2 = o2 - 6
        if struct.unpack_from("<I", body, id2)[0] != old_id:
            raise AddError("the copied record's second component id is not where expected")
        struct.pack_into("<I", body, id2, new_id)
        body[id2 - 1] = 0x4c        # as SOLIDWORKS marks its own new component (sw-mates-01 addinst)
        # the list ordinal, u16 after "ff ff ff ff 00 00" past the configuration name: the last record's + 1
        o_ord = self._ordinal_at(body, o1)
        struct.pack_into("<H", body, o_ord, self.ordinal(self.records[-1]) + 1)
        grow = len(_cs(new_name)) - len(_cs(old))
        body = bytes(body[:o2]) + _cs(new_name) + bytes(body[o2 + len(_cs(old)):])
        body = body[:o1] + _cs(new_name) + body[o1 + len(_cs(old)):]
        # everything after the list: tags and references at or above first_new move up by k
        out = bytearray(d)
        text = set()
        for x, y in _text_spans(d):
            if x >= at:
                text.update(range(x, y))
        top = self.top()
        p = at
        shifted = []
        while p < len(d) - 1:
            if p in text:
                p += 1
                continue
            v = struct.unpack_from("<H", d, p)[0]
            if v & 0x8000 and v != 0xFFFF and first_new <= (v & 0x7FFF) <= top + 2 and not _datalike(d, p):
                struct.pack_into("<H", out, p, v + k)
                shifted.append(p)
                p += 2
                continue
            p += 1
        sk = d.find(b"moSketchBlockMgr_c", at)
        if sk >= 0 and sk + 187 <= len(d) and d[sk + 179:sk + 183] == bytes(4):
            v = struct.unpack_from("<I", d, sk + 183)[0]
            if first_new <= v <= top + 2:
                struct.pack_into("<I", out, sk + 183, v + k)
                shifted.append(sk + 183)
        n = struct.unpack_from("<H", out, self.count_at)[0]
        struct.pack_into("<H", out, self.count_at, n + 1)
        # a counter of components added (sw-mates-01: 5 -> 6 on add, kept on delete), 8 zero bytes after the
        # two empty CStrings that follow moSketchBlockMgr_c
        if sk >= 0:
            m = d.find(b"\xff\xfe\xff\x00\xff\xfe\xff\x00", sk)
            if m < 0 or d[m + 8:m + 16] != bytes(8):
                raise AddError("the component counter after the sketch block manager is not where expected")
            v = struct.unpack_from("<I", d, m + 16)[0]
            struct.pack_into("<I", out, m + 16, v + 1)
        new = bytes(out[:at]) + body + bytes(out[at:])
        L = struct.unpack_from("<I", new, _ASM_BODY_LEN)[0]
        if _ASM_BODY_LEN + 4 + L < at:
            raise AddError("the component list is outside the assembly record")
        new = bytearray(new)
        struct.pack_into("<I", new, _ASM_BODY_LEN, L + len(body))
        return bytes(new), {"at": at, "length": len(body), "first_new": first_new, "shifted": shifted,
                            "name_grow": grow}


CMGR_CLASSES = ("moConfigObject_c", "moConfig_c", "moContextChainComponent_c", "moReferenceChain_c",
                "moExtFeatureList_c", "moExtFeature_c", "moCStringHandle_c", "moExtObject_c")


def _shift_after(d, out, at, first_new, top, k):
    """Tags after at that name an object from first_new on move up by k (in out). Returns the offsets."""
    text = set()
    for x, y in _text_spans(d):
        if x >= at:
            text.update(range(x, y))
    shifted = []
    p = at
    while p < len(d) - 1:
        if p in text:
            p += 1
            continue
        v = struct.unpack_from("<H", d, p)[0]
        if v & 0x8000 and v != 0xFFFF and first_new <= (v & 0x7FFF) <= top + 2 and not _datalike(d, p):
            struct.pack_into("<H", out, p, v + k)
            shifted.append(p)
            p += 2
            continue
        p += 1
    return shifted


class CMgr:
    """The component list of Contents/CMgr (the default configuration's display-state records): an MFC
    archive from index 0; one record of 8 objects per component (CMGR_CLASSES), the first also declaring the
    classes and holding the assembly's own path and name handles. SOLIDWORKS appends a new record after the
    last (sw-mates-01 addinst: 375 bytes, everything after renumbered +8)."""

    def __init__(self, d):
        self.d = d
        try:
            A._check_identity(d, 0, 0)
        except A.ArchiveError as exc:
            raise AddError("CMgr's object map does not read back: %s" % exc)
        self.ev, self.names = A._scan(d, 0, 0)
        ev = [e for e in self.ev if e[2] in ("DECL", "NEW")]
        cobj = [k for k, e in enumerate(ev) if self.names.get(e[3]) == "moConfigObject_c"]
        if not cobj:
            raise AddError("CMgr has no component records")
        # the u32 before the class's declaration counts every config object: the assembly's own (a config
        # object with no component chain) and one per component
        self.count_at = ev[cobj[0]][0] - 4
        if struct.unpack_from("<I", d, self.count_at)[0] != len(cobj):
            raise AddError("CMgr's config object count does not match its records")
        starts = [k for k in cobj if k + 2 < len(ev) and self.names.get(ev[k + 2][3]) == "moContextChainComponent_c"]
        if not starts:
            raise AddError("CMgr has no component records")
        self.records = []
        for n, k in enumerate(starts):
            stop = starts[n + 1] if n + 1 < len(starts) else k + 8
            objs = ev[k:stop]
            cls = [self.names.get(e[3]) for e in objs]
            # the first instance of a part file after the list's first record writes its file's path and name
            # handles inside its external object (plunger, UJoint resaved by SOLIDWORKS 2024: 10 objects)
            extra = cls[len(CMGR_CLASSES):]
            plain = cls[:len(CMGR_CLASSES)] == list(CMGR_CLASSES) and all(e[2] == "NEW" for e in objs) \
                and extra in ([], ["moCStringHandle_c"] * 2)
            if n > 0 and not plain:
                raise AddError("CMgr record %d does not hold the 8 objects expected" % (n + 1))
            self.records.append({"start": objs[0][0], "objs": objs, "plain": plain, "own_handles": bool(extra)})
        for n, rec in enumerate(self.records):
            rec["end"] = self.records[n + 1]["start"] if n + 1 < len(self.records) else None
        last, prev = self.records[-1], self.records[-2] if len(self.records) > 1 else None
        if prev is None:
            raise AddError("CMgr holds one component record; its end can't be told")
        trailer = d[last["start"] - 30:last["start"]]
        q = d.find(trailer, last["objs"][-1][0])
        if q < 0:
            raise AddError("CMgr's last component record does not close as the others do")
        last["end"] = q + len(trailer)
        for rec in self.records:
            rec["name"], rec["name_at"] = self._name(rec)

    def _name(self, rec):
        cls = [self.names.get(o[3]) for o in rec["objs"]]
        # the component's name: the string handle just before its external object (the first record writes the
        # assembly's path and model name first; a record that writes its part file's own handles holds two more
        # after the external object)
        x = cls.index("moExtObject_c") if "moExtObject_c" in cls else -1
        if x < 1 or cls[x - 1] != "moCStringHandle_c":
            raise AddError("a CMgr record holds no component name")
        e = rec["objs"][x - 1]
        rec["name_cls"] = e[3]
        p = e[0] + e[1]
        if self.d[p:p + 3] != b"\xff\xfe\xff":
            raise AddError("a CMgr record's name is not where expected")
        n = self.d[p + 3]
        return self.d[p + 4:p + 4 + 2 * n].decode("utf-16-le"), p

    def record(self, name):
        for rec in self.records:
            if rec["name"] == name:
                return rec
        raise AddError("%s has no CMgr record" % name)

    def insert_copy(self, src, new_name, new_id):
        d = self.d
        rec = self.record(src)
        # SOLIDWORKS copies the part's FIRST instance's record (UJoint pin-4: pin-1's, whose display state
        # differs from pin-2's and pin-3's; sw-mates-30)
        base = src.rsplit("-", 1)[0]
        same = [r for r in self.records if r["plain"] and not r.get("own_handles") and r["name"].rsplit("-", 1)[0]
                == base and r["name"].rsplit("-", 1)[-1].isdigit()]
        if same:
            rec = min(same, key=lambda r: int(r["name"].rsplit("-", 1)[1]))
        if rec.get("own_handles"):
            raise AddError("%s's CMgr record writes its part file's own references; a copy of it is not made yet" % src)
        if not rec["plain"]:
            raise AddError("%s's CMgr record is the list's first; a copy is made only from another instance" % src)
        at = self.records[-1]["end"]
        first_new = max(e[4] for e in self.ev if e[0] < at and e[2] != "REF") + 1
        top = max(e[4] for e in self.ev if e[2] != "REF")
        k = len(CMGR_CLASSES)
        body = bytearray(d[rec["start"]:rec["end"]])
        a = rec["start"]
        nm = rec["name_at"] - a
        if body[nm - 2:nm] != struct.pack("<H", 0x8000 | rec["name_cls"]):
            raise AddError("the copied CMgr record's name handle is not where expected")
        old = _cs(rec["name"])
        if bytes(body[nm:nm + len(old)]) != old:
            raise AddError("the copied CMgr record's name is not where expected")
        old_id = struct.unpack_from("<I", body, nm - 6)[0]
        struct.pack_into("<I", body, nm - 6, new_id)
        body[nm - 7] = 0x4c         # as SOLIDWORKS marks its own new component (Config-0 and CMgr alike)
        # SOLIDWORKS's new record: u32 at +118 is ffffffff, its external object points at the assembly's own
        # path and name handles (the first record's first two), and the u32 after its three empty CStrings is 0
        # A file saved before SOLIDWORKS stored its own path there (the FreeCAD test MECH: the first two handles
        # are '' and "Assem1", the ones every other record points at) gets a plain copy of the source's record:
        # pointing the new one at them with the 0 failed to open (sw-mates-27 fc-add-fix, 65536).
        first = self.records[0]
        hobjs = [e for e in first["objs"] if self.names.get(e[3]) == "moCStringHandle_c"][:2]
        if len(hobjs) != 2:
            raise AddError("CMgr's first record does not hold the assembly's path and name")
        hp = hobjs[0][0] + hobjs[0][1]
        own_path = d[hp:hp + 3] == b"\xff\xfe\xff" and d[hp + 3] > 0 and d[hp + 4:hp + 4 + 2 * d[hp + 3]].decode(
            "utf-16-le", "replace").upper().endswith(".SLDASM")
        if own_path:
            # 16 bytes after the record's display state name (+118 in MECH, +136 in plunger)
            if body[48:51] != b"\xff\xfe\xff":
                raise AddError("the copied CMgr record's display state is not where expected")
            u = 52 + 2 * body[51] + 16
            if struct.unpack_from("<I", body, u)[0] not in (0, 0xFFFFFFFF):
                raise AddError("the copied CMgr record does not hold what was measured after its display state")
            struct.pack_into("<I", body, u, 0xFFFFFFFF)
            ext = [e for e in rec["objs"] if self.names.get(e[3]) == "moExtObject_c"][-1]
            q = ext[0] + ext[1] - a
            struct.pack_into("<HH", body, q, *[e[4] for e in hobjs])
            mark = b"\xff\xfe\xff\x00\xff\xfe\xff\x00\xff\xfe\xff\x00\x00"
            t = bytes(body).find(mark, q)
            if t < 0 or t - q > 32:
                raise AddError("the copied CMgr record's external object does not close as expected")
            # a byte and a u32 (0 in MECH, a time in plunger and UJoint) after them are 0; so is the time's
            # second copy further on, and the record's last flag (sw-mates-01 addinst, sw-mates-30)
            z = t + len(mark)
            v = bytes(body[z + 1:z + 5])
            body[z:z + 5] = bytes(5)
            if v != bytes(4):
                w = bytes(body).find(v, z + 5)
                if w >= 0:
                    body[w:w + 4] = bytes(4)
            if body[-9:-5] == b"\xff\xfe\xff\x00" and body[-5] == 1:
                body[-5] = 0
        body = bytes(body[:nm]) + _cs(new_name) + bytes(body[nm + len(old):])
        out = bytearray(d)
        shifted = _shift_after(d, out, at, first_new, top, k)
        # an external object's path and name written before as handles are plain indices: from first_new on
        # they move too (UJoint's reference list after the records: "1b80 6600 6700" -> "6e00 6f00", sw-mates-30)
        for e in self.ev:
            if e[0] < at or e[2] != "NEW" or self.names.get(e[3]) != "moExtObject_c":
                continue
            p = e[0] + e[1]
            for _ in range(2):
                if d[p + 1] & 0x80 and d[p + 2:p + 5] == b"\xff\xfe\xff":
                    p = A._cs_end(d, p + 2)
                    continue
                v = struct.unpack_from("<H", d, p)[0]
                if first_new <= v <= top:
                    struct.pack_into("<H", out, p, v + k)
                    shifted.append(p)
                p += 2
        # the stream's tail names its scene object by a u32 index (plunger: "be000000" 44 bytes from the end)
        for e in self.ev:
            if e[2] != "REF" and self.names.get(e[3]) == "swCubicalScene_c" and e[4] >= first_new:
                q = len(d) - 44
                if struct.unpack_from("<I", d, q)[0] == e[4]:
                    struct.pack_into("<I", out, q, e[4] + k)
                    shifted.append(q)
        from . import cmgrstate
        h = cmgrstate.header(d)
        struct.pack_into("<I", out, h, struct.unpack_from("<I", d, h)[0] + 1)      # resolved components
        if struct.unpack_from("<I", d, h + 12)[0] < new_id:
            struct.pack_into("<I", out, h + 12, new_id)                             # the highest id
        c = struct.unpack_from("<I", out, self.count_at)[0]
        struct.pack_into("<I", out, self.count_at, c + 1)
        new = bytes(out[:at]) + body + bytes(out[at:])
        return new, {"at": at, "length": len(body), "first_new": first_new, "shifted": shifted, "old_id": old_id}


def xml_insert(tree, kw, src_name, new_name, new_id):
    """COMPINSTANCETREE and KeyWords with the new instance, as SOLIDWORKS wrote its own (sw-mates-01 addinst): a
    swReference copied from the source's, given the next element id, the next swReferenceNumber of that part, the
    new swID; every element id after it +1, swObjCount +1, and the display state list takes the new swID with a
    "Yes". KeyWords gets a Reference line after the source's. Returns (tree, kw)."""
    import re
    base, inst = src_name.rsplit("-", 1)
    new_base, new_inst = new_name.rsplit("-", 1)
    if new_base != base:
        raise AddError("a new instance keeps its part's name (%s-n)" % base)
    t = tree.decode("utf-8")
    refs = list(re.finditer(r'<swReference [^>]*/>', t))
    mine = [m for m in refs if 'swComponentName="%s"' % base in m.group(0)
            and 'swReferenceNumber="%s"' % inst in m.group(0)]
    if len(mine) != 1:
        raise AddError("the component tree holds %d references for %s" % (len(mine), src_name))
    m = mine[0]
    el = m.group(0)
    old_id = int(re.search(r' id="(\d+)"', el).group(1))
    # the new element goes after the last reference of the same assembly model (the source's model closes after)
    close = t.find("</swModel>", m.end())
    if close < 0:
        raise AddError("the component tree's model does not close after %s" % src_name)
    sib = [r for r in refs if m.start() <= r.start() < close]
    after = sib[-1].end()
    new_el_id = max(int(x) for x in re.findall(r' id="(\d+)"', t[:after])) + 1

    def bump(mm):
        v = int(mm.group(1))
        return ' id="%d"' % (v + 1) if v >= new_el_id else mm.group(0)
    head, tail = t[:after], t[after:]
    tail = re.sub(r' id="(\d+)"', bump, tail)
    nums = [int(x) for x in re.findall(r'swName="%s" swReferenceNumber="(\d+)"' % re.escape(base), t)]
    new_el = re.sub(r' id="\d+"', ' id="%d"' % new_el_id, el, count=1)
    new_el = re.sub(r'swReferenceNumber="\d+"', 'swReferenceNumber="%s"' % new_inst, new_el)
    new_el = re.sub(r' swID="\d+"', ' swID="%d"' % new_id, new_el)
    if int(new_inst) in nums:
        raise AddError("%s is already in the assembly" % new_name)
    t = head + new_el + tail
    t = re.sub(r'(<swSolidWorks [^>]*swObjCount=")(\d+)"', lambda q: q.group(1) + str(int(q.group(2)) + 1) + '"', t,
               count=1)

    def dsl(q):
        return q.group(1) + q.group(2) + "%d," % new_id + '"'
    t, n = re.subn(r'(<swDisplayStateList [^>]*swCompNameList=")([^"]*)"', dsl, t, count=1)
    t = re.sub(r'(<swDisplayState [^>]*swShowState=")([^"]*)"', lambda q: q.group(1) + q.group(2) + 'Yes,"', t,
               count=1)
    k = kw.decode("latin-1")         # a marker byte (0x86) opens the stream
    sw_id = re.search(r' swID="(\d+)"', el).group(1)
    line = re.search(r'<Reference id="%s" Name="%s" Type="([^"]*)"/>' % (sw_id, re.escape(src_name)), k)
    if line is None:
        raise AddError("KeyWords has no Reference for %s" % src_name)
    k = k[:line.end()] + ('<Reference id="%d" Name="%s" Type="%s"/>' % (new_id, new_name, line.group(1))).encode("utf-8").decode("latin-1") + k[line.end():]
    return t.encode("utf-8"), k.encode("latin-1")


_LIST_DECL = b"\xff\xff\x01\x00\x11\x00moExtObjectList_c"


def _header_base(d):
    """The preloaded map size of ModelHeader: the one under which the first two objects after moStamp_c's
    declaration are a moLogs_c and a moStamp_c (each entry's log list)."""
    for base in range(0, 16):
        try:
            ev, names = A._scan(d, 0, base)
        except Exception:
            continue
        rev = {v: k for k, v in names.items() if v}
        if "moLogs_c" not in rev or "moStamp_c" not in rev:
            continue
        decl = [k for k, e in enumerate(ev) if e[2] == "DECL" and e[3] == rev["moStamp_c"]]
        news = [e for e in ev[decl[0] + 1:] if e[2] == "NEW"] if decl else []
        if len(news) >= 2 and news[0][3] == rev["moLogs_c"] and news[1][3] == rev["moStamp_c"]:
            return base, ev, rev["moLogs_c"], rev["moStamp_c"]
    raise AddError("ModelHeader's object map is not one this writer knows")


def header_insert(d, new_name, new_id, src_name, stamp, ncomp, nparts):
    """Config-0-ModelHeader (and Header2, SOLIDWORKS writes both the same) with the new instance's history
    entry, as SOLIDWORKS wrote its own (sw-mates-01 addinst): the entry list is a u16 count after "suObList",
    then per entry a moLogs_c object (u16 count, then moStamp_c objects: 6 bytes, a u32 time, the action CString)
    whose u32 id and name CString follow; the last entry's logs come after it as a u32 time and the next free id.
    The new entry goes last: a "Created" log, its id and name. Every later tag from the new objects' index on
    moves up by 2, the next free id becomes new_id + 1, and the part's file record counts one more instance (its
    save counter, a u32 32 bytes on, is left: SOLIDWORKS moves it on every save). The assembly's own record (last) takes the
    time twice and its instance count (u32 ncomp, then u32 nparts) +1. Its bounding box is left as it was."""
    base, ev, logs, stmp = _header_base(d)
    at = d.find(_LIST_DECL)
    if at < 8:
        raise AddError("ModelHeader has no file list")
    at -= 8
    nl = d.find(b"suObList")
    if nl < 0:
        raise AddError("ModelHeader has no entry list")
    count_at = nl + 8
    before = [e for e in ev if e[0] < at]
    first_new = max(max(e[3], e[4]) for e in before) + 1
    top = max(max(e[3], e[4]) for e in ev)
    out = bytearray(d)
    _shift_after(d, out, at, first_new, top, 2)
    struct.pack_into("<H", out, count_at, struct.unpack_from("<H", d, count_at)[0] + 1)
    nxt = struct.unpack_from("<I", d, at + 4)[0]
    struct.pack_into("<I", out, at + 4, max(nxt, new_id + 1))
    # the part's file record: name CString, then (u16, u8, time, three CStrings, u8, time) and its instance count
    base_name = src_name.rsplit("-", 1)[0]
    fr = d.find(_cs(base_name), at)
    if fr < 0:
        raise AddError("ModelHeader has no file record for %s" % base_name)
    q = fr + len(_cs(base_name)) + 7 + 12 + 2 + 4
    if not (1 <= struct.unpack_from("<I", d, q)[0] < 10000 and d[q + 12:q + 20] == b"\xff\xfe\xff\x00\xff\xff\xff\xff"):
        raise AddError("ModelHeader's file record for %s is not one this writer knows" % base_name)
    struct.pack_into("<I", out, q, struct.unpack_from("<I", d, q)[0] + 1)
    # the assembly's own record (last): its time after three empty strings, later u32 count, u32 4, the time.
    # The count is every component at every level (UJoint: 11 with crank sub's three), not the list's length.
    mark = b"\xff\xfe\xff\x00\xff\xfe\xff\x00\xff\xfe\xff\x00\x00"
    ar = d.rfind(mark, at)
    if ar < 0 or d[ar + 13] != 8:
        raise AddError("ModelHeader's assembly record has no time")
    tm = struct.unpack_from("<I", d, ar + 14)[0]
    # the second time can be a second off the first (plunger: 045d136b, 055d136b)
    cs_ = [i for i in range(ar + 18, len(d) - 12) if struct.unpack_from("<I", d, i + 4)[0] == 4
           and abs(struct.unpack_from("<I", d, i + 8)[0] - tm) <= 60 and 0 < struct.unpack_from("<I", d, i)[0] < 100000]
    if len(cs_) != 1:
        raise AddError("ModelHeader's assembly record has no single instance count")
    c = cs_[0]
    struct.pack_into("<I", out, c, struct.unpack_from("<I", d, c)[0] + 1)
    struct.pack_into("<I", out, c + 8, stamp)
    struct.pack_into("<I", out, ar + 14, stamp)
    # the 6 bytes of a log: u16 action (0 created, 1 modified), u32 that grows over a file's life (0 on MECH,
    # 0x0c on plunger, 6 on UJoint in SOLIDWORKS's own adds, sw-mates-30; its source is not known): the
    # highest one the file holds
    sv = 0
    for m in range(len(d) - 12):
        if d[m:m + 2] == struct.pack("<H", 0x8000 | stmp) and d[m + 12:m + 15] == b"\xff\xfe\xff":
            v = struct.unpack_from("<I", d, m + 4)[0]
            if v < 0x10000:
                sv = max(sv, v)
    entry = (struct.pack("<HHH", 0x8000 | logs, 1, 0x8000 | stmp) + struct.pack("<HI", 0, sv) + struct.pack("<I", stamp)
             + _cs("Created") + struct.pack("<I", new_id) + _cs(new_name))
    return bytes(out[:at]) + entry + bytes(out[at:])


def resolved_insert(d, cfg_k=4, cfg_ref=None):
    """Config-0-ResolvedFeatures with the new instance's history item, as SOLIDWORKS wrote its own (sw-mates-01
    addinst). The stream's u32 0 is Config-0's object count (its map is preloaded with Config-0's: base = that
    - 1), so Config-0's new record moves every index from its first object on up by cfg_k. The component list is a
    u16 count before the moHistoryCompItemData_c declaration and one item of 4 objects per component (item data,
    chain, reference chain, feature list whose u16 after its count is the component's moReference_c index in
    Config-0, as this stream numbers it); the new item is a copy of the last one pointing at Config-0's new record
    (the last item's index + cfg_k, which is also the first index that moves), and every later index from the
    item's first object on moves up by 4 more. The u16 after that index changes on every save and is copied; the
    mate group's trailing double (0 -> 1.0 in SOLIDWORKS' own) is left."""
    base0 = struct.unpack_from("<I", d, 0)[0]
    base = base0 - 1
    try:
        A._check_identity(d, 4, base)
    except A.ArchiveError as exc:
        raise AddError("ResolvedFeatures' object map does not read back: %s" % exc)
    ev, names = A._scan(d, 4, base)
    hist = [k for k, e in enumerate(ev) if names.get(e[3]) == "moHistoryCompItemData_c"]
    if not hist and cfg_ref is not None:
        return _resolved_first(d, ev, names, base0, base, cfg_k, cfg_ref)
    if len(hist) < 2:
        raise AddError("ResolvedFeatures holds fewer than two component items")
    for k in hist:
        if [names.get(e[3]) for e in ev[k:k + 4]] != ["moHistoryCompItemData_c", "moChainComponent_c",
                                                     "moReferenceChain_c", "moExtFeatureList_c"]:
            raise AddError("a ResolvedFeatures component item is not one this writer knows")
    count_at = ev[hist[0]][0] - 2
    if struct.unpack_from("<H", d, count_at)[0] != len(hist):
        raise AddError("ResolvedFeatures' component count does not match its items")
    lastk = hist[-1]
    a = ev[lastk][0]
    at = ev[lastk + 4][0] if lastk + 4 < len(ev) else None
    if at is None:
        raise AddError("ResolvedFeatures' last component item does not close")
    fl = ev[lastk + 3]
    ref_at = fl[0] + 2 + 4
    if struct.unpack_from("<I", d, fl[0] + 2)[0] != 1:
        raise AddError("ResolvedFeatures' last component item lists more than one feature")
    local_first = max(max(e[3], e[4]) for e in ev if e[0] < at) + 1
    refs = [struct.unpack_from("<H", d, ev[k + 3][0] + 6)[0] for k in hist]
    if any(y - x != cfg_k for x, y in zip(refs[1:], refs[2:])) or refs[-1] >= 0x8000:
        raise AddError("ResolvedFeatures' component references are not one record apart")
    cfg_first_new = refs[-1] + cfg_k
    out = bytearray(d)
    struct.pack_into("<I", out, 0, base0 + cfg_k)
    for e in ev:
        if e[2] != "NEW":
            continue
        v = e[3]
        dv = (cfg_k if v >= cfg_first_new else 0) + (4 if e[0] >= at and v >= local_first else 0)
        if dv:
            struct.pack_into("<H", out, e[0], 0x8000 | (v + dv))
    # back-references (a u16 object index with no tag bit): to an object of this stream written earlier, from
    # the new item's first object on; or to one of Config-0's that moves, right before a tag or declaration
    # (sw-mates-01 addinst: SOLIDWORKS moved these three and left the "65 00 00 00" fields alone)
    busy = set()
    for e in ev:
        busy.update(range(e[0], e[0] + e[1]))
    for x, y in _text_spans(d):
        busy.update(range(x, y))
    made = {e[4]: e[0] for e in ev}
    for p in range(at, len(d) - 3):
        if p in busy or p + 1 in busy or d[p - 1] != 0 or _datalike(d, p):
            continue
        v = struct.unpack_from("<H", d, p)[0]
        nxt = struct.unpack_from("<H", d, p + 2)[0]
        if v >= local_first and v in made and made[v] < p and d[p + 2:p + 4] == b"\x00\x00":
            struct.pack_into("<H", out, p, v + cfg_k + 4)
        elif cfg_first_new <= v < base and nxt & 0x8000:
            struct.pack_into("<H", out, p, v + cfg_k)
    struct.pack_into("<H", out, count_at, len(hist) + 1)
    body = bytearray(out[a:at])
    struct.pack_into("<H", body, ref_at - a, cfg_first_new)
    top = max(max(e[3], e[4]) for e in ev)
    info = {"cfg_first_new": cfg_first_new, "cfg_k": cfg_k, "local_first": local_first, "top": top, "k": 4}
    return bytes(out[:at]) + bytes(body) + bytes(out[at:]), info


# The first component item SOLIDWORKS writes into a list that has none (an assembly saved before such items
# were kept: plunger, UJoint; sw-mates-30): its four classes declared, the feature list pointing at Config-0's
# new record (+_FIRST_REF) followed by a u16 that changes on every save (35 and 39 in SOLIDWORKS's own)
_FIRST_ITEM = bytes.fromhex(
    "ffff010017006d6f486973746f7279436f6d704974656d446174615f6300000100000000000040ffffffff00000000fffeff00"
    "ffff010012006d6f436861696e436f6d706f6e656e745f630200"
    "ffff010012006d6f5265666572656e6365436861696e5f630000"
    "ffff010012006d6f457874466561747572654c6973745f6301000000450023000000fffeff00ffffffffcb000000")
_FIRST_REF = _FIRST_ITEM.index(b"moExtFeatureList_c") + len(b"moExtFeatureList_c") + 4
_HISTORY = b"\xff\xfe\xff\x07" + "History".encode("utf-16-le")


def _resolved_first(d, ev, names, base0, base, cfg_k, cfg_ref):
    """resolved_insert for a list with no component items: the count (u16 0, 151 bytes after the history
    folder's name, as in every file measured) becomes 1 and the item follows it. The item's 4 classes and 4
    objects take 8 indices: every later one moves up by cfg_k + 8, Config-0's from its new record on by cfg_k."""
    h = d.find(_HISTORY)
    if h < 0 or d.find(_HISTORY, h + 1) >= 0:
        raise AddError("ResolvedFeatures has no single history folder")
    count_at = h + len(_HISTORY) + 151
    if d[count_at:count_at + 2] != b"\x00\x00":
        raise AddError("ResolvedFeatures' empty component list is not where expected")
    at = count_at + 2
    if any(e[0] < at < e[0] + e[1] for e in ev):
        raise AddError("ResolvedFeatures' component list falls inside an object")
    if not 0 < cfg_ref < base:
        raise AddError("Config-0's new record is outside ResolvedFeatures' map")
    k = 8
    local_first = max(max(e[3], e[4]) for e in ev if e[0] < at) + 1
    out = bytearray(d)
    struct.pack_into("<I", out, 0, base0 + cfg_k)
    for e in ev:
        if e[2] != "NEW":
            continue
        v = e[3]
        dv = (cfg_k if v >= cfg_ref else 0) + (k if e[0] >= at and v >= local_first else 0)
        if dv:
            struct.pack_into("<H", out, e[0], 0x8000 | (v + dv))
    busy = set()
    for e in ev:
        busy.update(range(e[0], e[0] + e[1]))
    for x, y in _text_spans(d):
        busy.update(range(x, y))
    made = {e[4]: e[0] for e in ev}
    for p in range(at, len(d) - 3):
        if p in busy or p + 1 in busy or d[p - 1] != 0 or _datalike(d, p):
            continue
        v = struct.unpack_from("<H", d, p)[0]
        nxt = struct.unpack_from("<H", d, p + 2)[0]
        if v >= local_first and v in made and made[v] < p and d[p + 2:p + 4] == b"\x00\x00":
            struct.pack_into("<H", out, p, v + cfg_k + k)
        elif cfg_ref <= v < base and nxt & 0x8000:
            struct.pack_into("<H", out, p, v + cfg_k)
    struct.pack_into("<H", out, count_at, 1)
    item = bytearray(_FIRST_ITEM)
    struct.pack_into("<H", item, _FIRST_REF, cfg_ref)
    top = max(max(e[3], e[4]) for e in ev)
    L = local_first + cfg_k
    info = {"cfg_first_new": cfg_ref, "cfg_k": cfg_k, "local_first": local_first, "top": top, "k": k,
            "classes": {"moHistoryCompItemData_c": L, "moChainComponent_c": L + 2, "moReferenceChain_c": L + 4,
                        "moExtFeatureList_c": L + 6}}
    return bytes(out[:at]) + bytes(item) + bytes(out[at:]), info


def map_after_resolved(info):
    """old index -> new index for a stream preloaded with ResolvedFeatures' map, after resolved_insert."""
    a, k1, b, k2 = info["cfg_first_new"], info["cfg_k"], info["local_first"], info["k"]

    def m(v):
        return v if v < a else v + k1 if v < b else v + k1 + k2
    return m


def _in_double(d, p):
    """Both bytes of the tag at p lie in doubles of a run (geometry: 1e-20 < |x| < 1e7, the run's next or
    previous double plausible too). UJoint holds one tag straddling 0.01905 and 0.00127, and one inside
    1.2e-16 next to other coordinates (sw-mates-30)."""
    def ok(j):
        if j < 0 or j + 8 > len(d):
            return False
        x = struct.unpack_from("<d", d, j)[0]
        return x == x and (x == 0 or 1e-20 < abs(x) < 1e7)

    def real(j):
        if j < 0 or j + 8 > len(d):
            return False
        x = struct.unpack_from("<d", d, j)[0]
        return x == x and 1e-20 < abs(x) < 1e7
    for j in range(p - 7, p + 1):
        if real(j) and (ok(j - 8) or ok(j + 8)):
            if j + 8 > p + 1 or real(j + 8):
                return True
    return False


def _events_lined_up(ml, base, starts):
    """MatesList's events. Where a preloaded class tag read inside a double puts the map out of line (UJoint's
    Tangent mates), the walker's realignment (archive.REALIGN, off for deletes) is used for this read only; the
    result must still read back byte for byte."""
    try:
        A._check_identity(ml, 6, base, starts)
        return A.events(ml, 6, base, starts)
    except A.ArchiveError as first:
        if A.REALIGN:
            raise
        A.REALIGN = True
        try:
            A._check_identity(ml, 6, base, starts)
            return A.events(ml, 6, base, starts)
        except A.ArchiveError:
            raise first
        finally:
            A.REALIGN = False


def _face_component(ml, pos, out, mv, walked=()):
    """The component index (u16 after "02 00") in a component face's reference object, moved; the new pos."""
    v = struct.unpack_from("<H", ml, pos + 2)[0]
    if v & 0x8000:      # a tag (the walk's own next event, e.g. plunger "02 00 f5 80"): nothing to move here
        return pos
    n = mv(v)
    if pos + 3 in walked:
        # the walk reads the high byte and the next "80" as a tag (plunger "37 03 80 01"): it writes that
        # byte back itself, so only the low byte goes here
        if n >> 8 != v >> 8:
            raise AddError("a component face's reference crosses a tag the walk reads")
        out += ml[pos:pos + 2] + bytes([n & 0xFF])
        return pos + 3
    out += ml[pos:pos + 2] + struct.pack("<H", n)
    return pos + 4


def _file_refs(ml):
    """Offsets of the u16 right after each part/assembly file path CString ("ff fe ff", length, UTF-16): an
    object index when it is not a tag (plunger link_plunger.SLDPRT "0b 02" -> SOLIDWORKS "14 02", sw-mates-30)."""
    out = set()
    for m in re.finditer(rb"\xff\xfe\xff", ml):
        n = ml[m.end()] if m.end() < len(ml) else 0
        end = m.end() + 1 + 2 * n
        if n < 8 or end + 2 > len(ml):
            continue
        name = ml[m.end() + 1:end].decode("utf-16-le", "replace").lower()
        if name.endswith((".sldprt", ".sldasm")) and not ml[end + 1] & 0x80:
            out.add(end)
    return out


def _copy_moving(ml, a, b, out, refs, mv):
    """ml[a:b] into out, with each file path's object index (refs) inside it moved."""
    for q in sorted(r for r in refs if a <= r and r + 2 <= b):
        try:
            n = mv(struct.unpack_from("<H", ml, q)[0])
        except KeyError:
            raise AddError("a file reference in the mates points ahead of itself") from None
        out += ml[a:q] + struct.pack("<H", n)
        a = q + 2
    out += ml[a:b]


def mates_shift(ml, rows, info):
    """Config-0-MatesList after the new instance, as SOLIDWORKS wrote it (sw-mates-01 addinst): its map is
    preloaded with ResolvedFeatures' (u32 0 = that map's size + 1), so every index moves as
    map_after_resolved says, the list's own ones by the whole growth. Back-references: the archive's known
    slots, and the component index (u16 after "02 00") in each component face's reference object. Left as
    they were: SOLIDWORKS' save counters, a block of numbers it moves by 762 (face ids?) and the order of
    one mate record it moved."""
    base = struct.unpack_from("<I", ml, 0)[0] - 1
    if base != info["top"]:
        raise AddError("MatesList does not continue ResolvedFeatures' object map")
    starts = A.mate_starts(ml, rows)
    ev, names = _events_lined_up(ml, base, starts)
    m = map_after_resolved(info)
    # the reference object right after each component face (moChainComponent_c); on older files (plunger) its
    # class is first declared there too, so look at every face, declared or not (sw-mates-34: with only the
    # declared face looked at, plunger's component indices stayed put and SOLIDWORKS dropped every mate)
    cf = [e for e in ev if e[2] in ("DECL", "NEW") and names.get(e[3]) == "moCompFace_c"]
    after = {e[0] + e[1] for e in cf}
    inner = {e[3] for e in ev if e[2] in ("DECL", "NEW") and e[0] in after}
    walked = {e[0] for e in ev}
    refs = {q for q in _file_refs(ml) if q not in walked and q + 1 not in walked}
    if len(inner) > 1:
        raise AddError("MatesList's component faces hold more than one kind of reference")
    # classes ResolvedFeatures declares now (its first component item): a declaration of one of them here
    # becomes a tag, one index instead of two (UJoint, plunger: moChainComponent_c, moReferenceChain_c,
    # moExtFeatureList_c, 66 bytes shorter in SOLIDWORKS's own, sw-mates-30)
    known = dict(info.get("classes", {}))
    cls, obj = {}, {}
    c = m(base)

    def mv(v):
        return m(v) if v <= base else obj[v]
    out = bytearray()
    pos = 0
    for e in ev:
        _copy_moving(ml, pos, e[0], out, refs, mv)
        pos = e[0] + e[1]
        if e[2] == "DECL":
            nm = names.get(e[3])
            if nm in known:
                cls[e[3]] = known.pop(nm)
                out += struct.pack("<H", 0x8000 | cls[e[3]])
            else:
                c += 1
                cls[e[3]] = c
                out += ml[e[0]:pos]
            c += 1
            obj[e[4]] = c
        elif e[2] == "NEW":
            k = m(e[3]) if e[3] <= base else cls[e[3]]
            # a tag read inside a double, or whose low byte ends a run of ff, is data SOLIDWORKS leaves as it
            # is (UJoint "f4 67 80 ff", plunger "ff ff ff ff 80 01", sw-mates-30); the walk still counts it
            if (names.get(e[3]) is None and e[3] <= base and _in_double(ml, e[0])) or ml[e[0] - 3:e[0] + 1] == b"\xff" * 4:
                k = e[3]
            out += struct.pack("<H", 0x8000 | k)
            c += 1
            obj[e[4]] = c
            # (unless the walk reads that u16 as a back-reference event of its own: it is moved there)
            if e[3] in inner and ml[pos:pos + 2] == b"\x02\x00" and pos + 2 not in walked:
                pos = _face_component(ml, pos, out, mv, walked)
        else:
            out += struct.pack("<H", mv(e[3]))
    _copy_moving(ml, pos, len(ml), out, refs, mv)
    struct.pack_into("<I", out, 0, m(base) + 1)
    return bytes(out)


import os as _os
HEADER_LINE = _os.environ.get("FW_SLDASM_ADD_HEADER") == "1"

CONFIG = "Contents/Config-0"
CMGR_STREAM = "Contents/CMgr"
TREE = "swXmlContents/COMPINSTANCETREE"
KEYWORDS = "swXmlContents/KeyWords"
HEADER = "Contents/Config-0-ModelHeader"
HEADER2 = "Header2"
RESOLVED = "Contents/Config-0-ResolvedFeatures"
MATES = "Contents/Config-0-MatesList"


def _mate_rows(arch, ml):
    from . import bcinfo, mateslist
    bc = arch.get(bcinfo.STREAM) or b""
    roster = bcinfo.mates(bc)
    defs = mateslist.read(ml, [r.name for r in roster])
    return [(r.name, r.cls, d.offset) for r, d in zip(roster, defs)]


def streams(arch, src_name, new_name, stamp=None):
    """{stream: bytes} for a new instance new_name of src_name's part, placed where src_name is (move it
    after). Written: Config-0, CMgr, the XML tree and KeyWords, ModelHeader and Header2, ResolvedFeatures and
    MatesList. Not written (SOLIDWORKS rebuilds or rewrites them on save; sw-mates-26 checks which it needs):
    the display lists, face tessellations, visual states, document content info, Biography, 3DEXPERIENCE
    exchange data and the preview."""
    import time
    stamp = int(time.time()) if stamp is None else stamp
    mh = arch.get(HEADER)
    if not mh:
        raise AddError("the assembly has no ModelHeader")
    at = mh.find(_LIST_DECL)
    if at < 8:
        raise AddError("ModelHeader has no next free id")
    new_id = struct.unpack_from("<I", mh, at - 4)[0] + 1        # SOLIDWORKS took next + 1 (sw-mates-01)
    c0 = Config0(arch.get(CONFIG))
    names = [c0._names(r)[0] for r in c0.records]
    if new_name in names:
        raise AddError("%s is already in the assembly" % new_name)
    ncomp = len(c0.records)
    nparts = len({n.rsplit("-", 1)[0] for n in names})
    out = {}
    out[CONFIG], _info = c0.insert_copy(src_name, new_name, new_id)
    out[CMGR_STREAM], _ci = CMgr(arch.get(CMGR_STREAM)).insert_copy(src_name, new_name, new_id)
    out[TREE], out[KEYWORDS] = xml_insert(arch.get(TREE), arch.get(KEYWORDS), src_name, new_name, new_id)
    # ModelHeader/Header2 (the history list) are left as they are: with the new history line SOLIDWORKS refused
    # the older MECH save and plunger (65536, sw-mates-31 fix-mh-entry, p-add); without it MECH opened on both
    # saves (sw-mates-29 fix-add-noMH, res-noMH) and SOLIDWORKS adds the line itself on its next save.
    # FW_SLDASM_ADD_HEADER=1 writes it again (what SOLIDWORKS 2024 writes, sw-mates-01).
    if HEADER_LINE:
        out[HEADER] = header_insert(mh, new_name, new_id, src_name, stamp, ncomp, nparts)
        if arch.get(HEADER2) is not None:
            out[HEADER2] = out[HEADER]
    # Config-0's new record as ResolvedFeatures numbers it (Config-0's own + 2: MECH, plunger, UJoint)
    out[RESOLVED], info = resolved_insert(arch.get(RESOLVED), cfg_ref=_info["first_new"] + 2)
    ml = arch.get(MATES)
    if ml:
        out[MATES] = mates_shift(ml, _mate_rows(arch, ml), info)
    return out, new_id


def insert(src, dst, adds, stamp=None):
    """Write src to dst with new instances: adds = [(source instance, new name)]. Returns [(name, id)]."""
    from . import container
    from .rename import _View
    arch = container.read(src)
    rep, done = {}, []
    for s, n in adds:
        got, nid = streams(_View(arch, rep), s, n, stamp)
        rep.update(got)
        done.append((n, nid))
    data = container.repack(arch, rep)
    with open(dst, "wb") as f:
        f.write(data)
    return done
