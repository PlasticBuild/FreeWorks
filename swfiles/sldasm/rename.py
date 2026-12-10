# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rename a top-level component of a SOLIDWORKS assembly without SOLIDWORKS (sw-mates-20: SOLIDWORKS 2024's own
rename of MkPin-2 to PinRenamed-2 in MECH, saved; component Name, "update component names" off).

What SOLIDWORKS changed (besides its save counters and the 3DEXPERIENCE exchange cache, which it rebuilds):
  * every UTF-16 CString that is the instance name ("MkPin-2") or starts with it and "@" ("MkPin-2@MECH"):
    Contents/CMgr, Config-0, Config-0-ModelHeader, Header2, Config-0-MatesList, DisplayLists,
    FaceTessellations/Directory;
  * Config-0's moAssembly_c body length (u32 at 18) grows with the strings inside it;
  * SwDocContentMgrInfo: the mate labels "Coincident1 (MkPin<1>,MkPin<2>)" and the instance's base name CString
    ("MkPin" -> "PinRenamed", the n-th one for instance n);
  * swXmlContents: COMPINSTANCETREE swComponentName of that swReference, KeyWords Reference Name.
The new name keeps the "-<n>" instance number (SOLIDWORKS keeps it: PinRenamed-2)."""

import re
import struct

from . import components, container

_BODY_LEN = 18
STREAMS = ("Contents/CMgr", "Contents/Config-0", "Contents/Config-0-ModelHeader", "Header2",
           "Contents/Config-0-MatesList", "Contents/DisplayLists", "FaceTessellations/Directory")


class RenameError(ValueError):
    pass


def _cs(text):
    if len(text) > 254:
        raise RenameError("name too long")
    return b"\xff\xfe\xff" + bytes([len(text)]) + text.encode("utf-16-le")


def split(name):
    m = re.match(r"^(.+)-(\d+)$", name)
    if not m:
        raise RenameError("%s is not a component instance name (Name-n)" % name)
    return m.group(1), int(m.group(2))


def _cstrings(buf, old, new, prefix_ok=True):
    """buf with each CString equal to old, or old + "@..." (prefix_ok), written with new. Returns (bytes, count,
    [(offset, growth)])."""
    out = bytearray()
    pos, n, moves = 0, 0, []
    pat = re.compile(re.escape(b"\xff\xfe\xff") + b"(.)" + re.escape(old.encode("utf-16-le")), re.S)
    for m in pat.finditer(buf):
        k = m.start()
        ln = buf[k + 3]
        if k + 4 + 2 * ln > len(buf):
            continue
        text = buf[k + 4:k + 4 + 2 * ln].decode("utf-16-le", "replace")
        if text != old and not (prefix_ok and text.startswith(old + "@")):
            continue
        rep = new + text[len(old):]
        out += buf[pos:k] + _cs(rep)
        pos = k + 4 + 2 * ln
        moves.append((k, 2 * (len(rep) - len(text))))
        n += 1
    out += buf[pos:]
    return bytes(out), n, moves


def _labels(buf, old_base, new_base, inst):
    """SwDocContentMgrInfo: CStrings holding "<old_base><inst>" (mate labels) and the inst-th bare old_base."""
    tag = "%s<%d>" % (old_base, inst)
    out = bytearray()
    pos, n, bare = 0, 0, 0
    for m in re.finditer(re.escape(b"\xff\xfe\xff"), buf):
        k = m.start()
        if k < pos or k + 4 > len(buf):
            continue
        ln = buf[k + 3]
        if k + 4 + 2 * ln > len(buf):
            continue
        try:
            text = buf[k + 4:k + 4 + 2 * ln].decode("utf-16-le")
        except UnicodeDecodeError:
            continue
        rep = None
        if tag in text:
            rep = text.replace(tag, "%s<%d>" % (new_base, inst))
        elif text == old_base:
            bare += 1
            if bare == inst:
                rep = new_base
        if rep is None:
            continue
        out += buf[pos:k] + _cs(rep)
        pos = k + 4 + 2 * ln
        n += 1
    out += buf[pos:]
    return bytes(out), n


def _xml(arch, old, new):
    old_base = split(old)[0]
    new_base = split(new)[0]
    out = {}
    kw = arch.get("swXmlContents/KeyWords")
    if not kw:
        raise RenameError("no component key words in this file")
    hits = re.findall(rb'<Reference id="(\d+)" Name="%s"' % re.escape(old.encode()), kw)
    if len(hits) != 1:
        raise RenameError("KeyWords names %s %d times" % (old, len(hits)))
    sw_id = hits[0]
    a = b'<Reference id="%s" Name="%s"' % (sw_id, old.encode())
    out["swXmlContents/KeyWords"] = kw.replace(a, b'<Reference id="%s" Name="%s"' % (sw_id, new.encode()))
    tree = arch.get("swXmlContents/COMPINSTANCETREE")
    if tree:
        # the component's own reference: KeyWords' id is its swID (a subassembly's part can share name and number)
        pat = re.compile(rb'<swReference [^>]*swID="%s"[^>]*/>' % sw_id)
        hits = [m for m in pat.finditer(tree) if b'swComponentName="%s"' % old_base.encode() in m.group(0)]
        if len(hits) != 1:
            raise RenameError("the component tree holds %d references for %s" % (len(hits), old))
        m = hits[0]
        el = m.group(0).replace(b'swComponentName="%s"' % old_base.encode(), b'swComponentName="%s"' % new_base.encode())
        out["swXmlContents/COMPINSTANCETREE"] = tree[:m.start()] + el + tree[m.end():]
    return out


def streams(arch, old, new):
    """{stream: new bytes} for renaming top-level component old to new."""
    split(old)
    if split(new)[1] != split(old)[1]:
        raise RenameError("the new name must keep the instance number (-%d)" % split(old)[1])
    if not re.match(r"^[^@<>/\\:\"|?*]+$", new):
        raise RenameError("%s holds a character SOLIDWORKS does not allow in a name" % new)
    tree = components.tree(arch.get(components.TREE), "")[2] if arch.get(components.TREE) else []
    top = [c.name for c in tree]
    inner = set()

    def walk(cs):
        for c in cs:
            inner.add(c.name)
            walk(c.children)
    for c in tree:
        walk(c.children)
    if old not in top:
        raise RenameError("%s is not a top-level component of this assembly" % old)
    if new in top or new in inner:
        raise RenameError("a component named %s is already in this assembly" % new)
    if old in inner:
        # the same name inside a subassembly: its strings can't be told apart from the top one's yet
        raise RenameError("%s is also the name of a component inside a subassembly" % old)
    out = {}
    for name in STREAMS:
        buf = arch.get(name)
        if buf is None:
            continue
        nb, n, moves = _cstrings(buf, old, new)
        if not n:
            continue
        if name == "Contents/Config-0":
            body = struct.unpack_from("<I", buf, _BODY_LEN)[0]
            end = _BODY_LEN + 4 + body
            grow = sum(g for k, g in moves if k < end)
            nb = bytearray(nb)
            struct.pack_into("<I", nb, _BODY_LEN, body + grow)
            nb = bytes(nb)
        out[name] = nb
    if "Contents/CMgr" not in out or "Contents/Config-0" not in out:
        raise RenameError("%s is not a top-level component of this assembly" % old)
    info = arch.get("SwDocContentMgr/SwDocContentMgrInfo")
    if info:
        nb, n = _labels(info, split(old)[0], split(new)[0], split(old)[1])
        if n:
            out["SwDocContentMgr/SwDocContentMgrInfo"] = nb
    out.update(_xml(arch, old, new))
    return out


def rename(src, dst, renames):
    arch = container.read(src)
    rep = {}
    for old, new in renames.items():
        got = streams(_View(arch, rep), old, new)
        rep.update(got)
    data = container.repack(arch, rep)
    with open(dst, "wb") as f:
        f.write(data)
    return sorted(rep)


class _View:
    def __init__(self, arch, rep):
        self.arch, self.rep = arch, rep

    def get(self, name, default=None):
        return self.rep[name] if name in self.rep else self.arch.get(name, default)
