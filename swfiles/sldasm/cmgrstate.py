# SPDX-License-Identifier: LGPL-2.1-or-later
"""A component's hidden / suppressed state in a SOLIDWORKS assembly, as SOLIDWORKS reads it.

sw-mates-17 / 19b: SOLIDWORKS 2024 takes both states from Contents/CMgr alone (its own hidden and suppressed
saves with every other stream put back opened with the new state; the XML tree, VisualStates, Config-0 and
Definition alone did not). Each component has one display-state record in CMgr: a class pair, then five u32s
and the display state's name, then the component's name. SOLIDWORKS's own saves changed:

    hide       v0 2 -> 1, v2 1 -> 0          (shown: 2, 1)
    suppress   v4 2 -> 0                      (resolved: 2) and the header count of resolved models -1

The XML tree gets the same state (swHidden / swSuppressed, swShowState) so FreeCAD reads it back; SOLIDWORKS
wrote those too. The header count is every resolved component at every level (MECH 5, RtBracket 2, RT1 5 + 2 = 7,
crank sub 3, UJoint 8 + 3 = 11; resolved() from the XML tree), so a suppressed subassembly takes itself and
its resolved children off: subs=. A subassembly component's record in its parent has the part's layout (RtBracket-1, crank sub-1);
writing it is a switch of its own until a SOLIDWORKS run checks it (sw-mates-22). A second configuration's
records are not written.
"""

import re
import struct

CMGR = "Contents/CMgr"
_STR = b"\xff\xfe\xff"
_HDR = re.compile(rb"\xff\xfe\xff\x00(....)\x80\x01\x04[\x00\x80]\xff\xfe\xff\x00", re.S)
SHOWN, HIDDEN = (2, 1), (1, 0)
RESOLVED, SUPPRESSED = 2, 0


class StateError(Exception):
    pass


def _strings(buf):
    """[(offset of the ff fe ff prefix, text)] for every length-prefixed UTF-16 string."""
    out = []
    for m in re.finditer(re.escape(_STR), buf):
        p = m.start()
        if p + 4 > len(buf):
            continue
        n = buf[p + 3]
        raw = buf[p + 4:p + 4 + 2 * n]
        if n == 0 or len(raw) != 2 * n:
            continue
        try:
            out.append((p, raw.decode("utf-16le")))
        except UnicodeDecodeError:
            continue
    return out


def _record_at(buf, p):
    """The five u32s before the display-state string at p, or None when p is not one."""
    a = p - 48
    if a < 0:
        return None
    c1, c2 = struct.unpack_from("<HH", buf, a)
    if not (c1 & 0x8000 and c2 & 0x8000):
        return None
    v = struct.unpack_from("<5I", buf, a + 4)
    if v[0] not in (1, 2) or v[2] not in (0, 1) or v[4] not in (0, 1, 2):
        return None
    return a + 4, v


def records(buf, names):
    """{component name: (offset of v0, (v0..v4))} for each top-level name. A name with no record, or more than
    one (a second configuration), raises StateError."""
    strs = _strings(buf)
    want = set(names)
    found = {}
    last = None             # the latest display-state record not yet claimed by a component name
    for p, text in strs:
        rec = _record_at(buf, p)
        if rec is not None:
            last = rec
            continue
        if text in want:
            if last is None:
                continue        # a name in the referenced-files list at the end, or before any record
            if text in found:
                raise StateError("%s has more than one display-state record (more than one configuration)" % text)
            found[text] = last
            last = None
    missing = sorted(want - set(found))
    if missing:
        raise StateError("no display-state record for %s" % ", ".join(missing))
    return found


def header(buf):
    """Offset of the header's count of resolved models."""
    p = buf.find(b"moNodeName_c")
    hits = [m for m in _HDR.finditer(buf, max(p, 0), max(p, 0) + 400)] if p >= 0 else []
    if len(hits) != 1:
        raise StateError("the configuration header was not found where it was measured")
    return hits[0].start(1)


def read(buf, names):
    """{name: {"hidden": bool, "suppressed": bool}} as CMgr holds them."""
    out = {}
    for name, (_off, v) in records(buf, names).items():
        out[name] = {"hidden": (v[0], v[2]) == HIDDEN, "suppressed": v[4] == SUPPRESSED}
    return out


def count(buf):
    """The header's count of resolved components (every level)."""
    return struct.unpack_from("<I", buf, header(buf))[0]


def resolved(kids):
    """The resolved components at every level of a components.tree() list: the header's count (it matched on all 13
    files checked, SOLIDWORKS's own suppressed save among them)."""
    return sum(1 + resolved(k.children or []) for k in kids if not k.suppressed)


def write(buf, names, states, subs=None):
    """buf (bytes) with states {name: {"hidden": bool?, "suppressed": bool?}} written; names are every
    top-level component (the records are found by them); subs: {subassembly component: its own resolved count}.
    Returns (new bytes, [(name, key, old, new)])."""
    subs = subs or {}
    out = bytearray(buf)
    recs = records(bytes(buf), names)
    done = []
    count_at = None
    delta = 0
    for name in sorted(states):
        off, v = recs[name]
        want = states[name]
        if "hidden" in want:
            if v[4] == SUPPRESSED and not (want.get("suppressed") is False):
                raise StateError("%s is suppressed in the file; its visibility is not written" % name)
            now = (v[0], v[2]) == HIDDEN
            if (v[0], v[2]) not in (SHOWN, HIDDEN):
                raise StateError("%s: its visibility is stored as %r, not as measured" % (name, (v[0], v[2])))
            if bool(want["hidden"]) != now:
                v0, v2 = HIDDEN if want["hidden"] else SHOWN
                struct.pack_into("<I", out, off, v0)
                struct.pack_into("<I", out, off + 8, v2)
                done.append((name, "hidden", now, bool(want["hidden"])))
        if "suppressed" in want:
            if v[4] not in (RESOLVED, SUPPRESSED):
                raise StateError("%s: its suppression is stored as %d (lightweight?), not as measured" % (name, v[4]))
            now = v[4] == SUPPRESSED
            if bool(want["suppressed"]) != now:
                struct.pack_into("<I", out, off + 16, SUPPRESSED if want["suppressed"] else RESOLVED)
                step = 1 + int(subs.get(name, 0))
                delta += -step if want["suppressed"] else step
                done.append((name, "suppressed", now, bool(want["suppressed"])))
    if delta:
        count_at = header(bytes(out))
        n = struct.unpack_from("<I", out, count_at)[0] + delta
        if n < 0:
            raise StateError("the count of resolved models would go below zero")
        struct.pack_into("<I", out, count_at, n)
    return bytes(out), done


# --------------------------------------------------------------------------- XML tree
def _set_attr(tag, attr, value):
    pat = re.compile(r'(\b%s=")([^"]*)(")' % attr)
    if not pat.search(tag):
        raise StateError("the component tree entry has no %s" % attr)
    return pat.sub(lambda m: m.group(1) + value + m.group(3), tag, count=1)


def write_xml(xml, top_ids, changes):
    """xml (bytes) with swHidden / swSuppressed (and the display state's swShowState) set for the changed
    components. top_ids: the top model's swID values in tree order; changes: {swID: {"hidden": b, "suppressed": b}}
    with the state each component ends up in."""
    text = xml.decode("utf-8")
    refs = list(re.finditer(r'<swReference\b[^>]*>', text))
    by_id = {}
    for m in refs:
        i = re.search(r'\bswID="([^"]*)"', m.group(0))
        if i:
            by_id.setdefault(i.group(1), []).append(m)
    edits = []
    for sw_id, st in changes.items():
        hits = by_id.get(str(sw_id)) or []
        if not hits:
            raise StateError("component id %s is not in the component tree" % sw_id)
        m = hits[-1]                    # the top model's references come last
        tag = m.group(0)
        hidden = bool(st["hidden"]) or bool(st["suppressed"])        # SOLIDWORKS marks a suppressed one hidden
        tag = _set_attr(tag, "swHidden", "YES" if hidden else "NO")
        tag = _set_attr(tag, "swSuppressed", "YES" if st["suppressed"] else "NO")
        edits.append((m.start(), m.end(), tag))
    for a, b, tag in sorted(edits, reverse=True):
        text = text[:a] + tag + text[b:]
    show = list(re.finditer(r'(<swDisplayState\b[^>]*?\bswShowState=")([^"]*)(")', text))
    if len(show) == 1:
        vals = show[0].group(2).split(",")
        tail = vals and vals[-1] == ""
        items = vals[:-1] if tail else vals
        if len(items) == len(top_ids):
            for k, sw_id in enumerate(top_ids):
                st = changes.get(str(sw_id))
                if st is not None and "hidden" in st and not st["suppressed"]:
                    items[k] = "No" if st["hidden"] else "Yes"
            new = ",".join(items) + ("," if tail else "")
            m = show[0]
            text = text[:m.start(2)] + new + text[m.end(2):]
    return text.encode("utf-8")
