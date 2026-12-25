# SPDX-License-Identifier: LGPL-2.1-or-later
"""Decode the dimensions shown in a SOLIDWORKS drawing's Contents/Definition stream.

Every displayed dimension (model or reference) is an MFC object of a moDisplay*Dim_c class. Its body
has a fixed 416-byte head (same on all SOLIDWORKS 2024 saves seen: radial, diameter, linear, angular,
on part drawings of four parts), ending in an empty CString and the label point (x, y, z) in sheet
metres. After it, before the next dimension, come the dimension's name strings and one
moDimBackupDef_c record: u32 1, the value as a double (metres or radians), u16 0, the prefix
CString ("R", "<MOD-DIAM>", ...), three empty CStrings, u32 0, the displayed text CString.

The object's class tag is either a class declaration (first instance of its class) or a class
reference; no class index table is needed because the head and the backup record are matched by
shape, and the kind comes from the prefix and the displayed text.
"""

import re
import struct
from xml.etree import ElementTree

CSTRING = b"\xff\xfe\xff"
HEAD = 416                      # class tag end -> label marker
HEAD_SIG_AT = 12                # bytes after the class tag end: 01 00 00 00 ff ff 00 00 03
HEAD_SIG = b"\x01\x00\x00\x00\xff\xff\x00\x00\x03"
LABEL = CSTRING + b"\x00"       # empty CString right before the label point
BACKUP = b"moDimBackupDef_c"
DIM_CLASS = re.compile(rb"mo(Display[A-Za-z]*Dim|[A-Za-z]*DisplayDim)_c$")


class DimensionError(ValueError):
    pass


def _cstring_at(data, pos):
    """(text, end) for the unicode CString at pos, or None."""
    if data[pos:pos + 3] != CSTRING:
        return None
    p = pos + 3
    if p >= len(data):
        return None
    n = data[p]
    p += 1
    if n == 0xFF:
        if p + 2 > len(data):
            return None
        n = struct.unpack_from("<H", data, p)[0]
        p += 2
    raw = data[p:p + 2 * n]
    if len(raw) != 2 * n:
        return None
    try:
        return raw.decode("utf-16-le"), p + 2 * n
    except UnicodeDecodeError:
        return None


def _cstring_bytes(text):
    enc = text.encode("utf-16-le")
    n = len(enc) // 2
    head = bytes((n,)) if n < 0xFF else b"\xff" + struct.pack("<H", n)
    return CSTRING + head + enc


def _class_before(data, tag_end):
    """Declared class name ending at tag_end ("ffff schema len name"), or the 0x80nn reference."""
    for n in range(8, 40):
        start = tag_end - n
        if start < 6:
            break
        if data[start - 6:start - 4] == b"\xff\xff" and struct.unpack_from("<H", data, start - 2)[0] == n:
            name = data[start:tag_end]
            if re.fullmatch(rb"mo[A-Za-z0-9_]+", name):
                return name.decode("ascii"), None
    if tag_end >= 2 and data[tag_end - 1] & 0x80:
        return None, struct.unpack_from("<H", data, tag_end - 2)[0] & 0x7FFF
    return None, None


def find_heads(data):
    """Label markers of every dimension display object: list of (marker_offset, tag_end)."""
    out = []
    pos = data.find(LABEL)
    while pos != -1:
        tag_end = pos - HEAD
        if tag_end > 2 and data[tag_end + HEAD_SIG_AT:tag_end + HEAD_SIG_AT + len(HEAD_SIG)] == HEAD_SIG \
                and pos + 4 + 24 <= len(data):
            x, y, z = struct.unpack_from("<3d", data, pos + 4)
            if all(abs(c) < 10 for c in (x, y, z)):
                out.append((pos, tag_end))
        pos = data.find(LABEL, pos + 1)
    return out


def _backup(data, start, end):
    """The moDimBackupDef_c record in data[start:end] -> dict, or None.

    Declared form: ffff 0100 1000 'moDimBackupDef_c' then the body; referenced form: 0x80nn tag then
    the body. The body is recognised by shape: u32 1, double, u16 0, CString.
    """
    at = data.find(BACKUP, start, end)
    cands = []
    if at != -1:
        cands.append(at + len(BACKUP))
    # referenced instances: scan for the body shape
    i = start
    while i < end - 20:
        if data[i + 1] & 0x80 and data[i + 2:i + 6] == b"\x01\x00\x00\x00" and (
                (data[i + 14:i + 16] == b"\x00\x00" and data[i + 16:i + 19] == CSTRING)
                or data[i + 14:i + 16] == b"\xff\xff" or data[i + 15] & 0x80):   # dimtol: a tolerance object
            cands.append(i + 2)
        i += 1
    for body in sorted(set(cands)):
        if data[body:body + 4] != b"\x01\x00\x00\x00":
            continue
        value = struct.unpack_from("<d", data, body + 4)[0]
        p = body + 14
        tol = None
        if data[p - 2:p] != b"\x00\x00":
            # dimtol: a moDimTolerance_c object instead of the null tag (declared ffff... or a 0x80nn reference)
            tol = _tolerance(data, body + 12, end)
            if tol is None:
                continue
            p = tol.pop("tail")
        pre = _cstring_at(data, p)
        if pre is None:
            continue
        prefix, p = pre
        extra = []                      # suffix, text above, text below (fidelity R1: e.g. " TYP", "THRU", "NOTE")
        for _ in range(3):
            got = _cstring_at(data, p)
            if got is None:
                break
            extra.append(got[0])
            p = got[1]
        if len(extra) != 3 or data[p:p + 4] != b"\x00\x00\x00\x00":
            continue
        p += 4  # u32 0
        shown = _cstring_at(data, p)
        if shown is None:
            continue
        out = {"value": value, "prefix": prefix, "text": shown[0], "offset": body}
        for k, t in zip(("suffix", "above", "below"), extra):
            if t:
                out[k] = t
        if tol is not None:
            out["tolerance"] = tol
        return out
    return None


TOLERANCE = b"moDimTolerance_c"


def _tolerance(data, at, end):
    """The moDimTolerance_c object at ``at`` (its class tag) inside a moDimBackupDef_c record: {"type", "plus",
    "minus", "tail"} where tail is the offset of the record's prefix CString, or None. Declared form:
    ffff, u16 schema, u16 length, the class name; referenced form: a 0x80nn tag. Body: u32 type, u32, then the
    upper and lower values as doubles (metres or radians). The rest of the body (display fields and its own
    texts) is skipped as the MFC grammar walks it (mfc/grammar_dims.py dim_tolerance): 109 bytes with empty texts."""
    if data[at:at + 2] == b"\xff\xff":
        n = struct.unpack_from("<H", data, at + 4)[0]
        if data[at + 6:at + 6 + n] != TOLERANCE:
            return None
        body = at + 6 + n
    elif data[at + 1] & 0x80:
        body = at + 2
    else:
        return None
    if body + 24 > end:
        return None
    kind = struct.unpack_from("<I", data, body)[0]
    plus, minus = struct.unpack_from("<2d", data, body + 8)
    if kind > 16 or not all(abs(v) < 10 for v in (plus, minus)):
        return None
    # the body as walked (mfc/grammar_dims.py dim_tolerance): 49 bytes, two texts, 36 bytes, three texts, u32 0
    p = body + 49
    for n in (2, 3):
        for _ in range(n):
            got = _cstring_at(data, p)
            if got is None:
                return None
            p = got[1]
        if n == 2:
            p += 36
    if p + 4 > end or data[p:p + 4] != b"\x00\x00\x00\x00":
        return None
    return {"type": kind, "plus": plus, "minus": minus, "tail": p + 4}


def _why_not(data, start, end):
    """Why no backup record was accepted in data[start:end] (for the open warning): a record whose three text
    parts after the prefix are NOT empty (suffix, text above, text below) is not decoded yet (fidelity R1)."""
    i = start
    while i < end - 20:
        if data[i:i + 4] == b"\x01\x00\x00\x00" and data[i + 12:i + 14] == b"\x00\x00":
            pre = _cstring_at(data, i + 14)
            if pre is not None:
                p, parts = pre[1], []
                for _ in range(3):
                    s = _cstring_at(data, p)
                    if s is None:
                        break
                    parts.append(s[0])
                    p = s[1]
                if len(parts) == 3 and any(parts):
                    return "it has extra text (%s)" % ", ".join(repr(t) for t in parts if t)
        i += 1
    return "its value record was not recognised"


def _kind(cls, prefix, text):
    low = (cls or "").lower()
    if "<MOD-DIAM>" in prefix or "<MOD-DIAM>" in text or "diam" in low:
        return "diameter"
    if prefix.strip().upper().startswith("R") or "radial" in low:
        return "radius"
    if "angular" in low or "°" in text or "<MOD-DEG>" in text:
        return "angular"
    if "ordinate" in low:
        return "ordinate"
    if "chamfer" in low:
        return "other"
    return "linear"


def _views(kw_xml):
    at = kw_xml.find(b"<?xml")
    if at < 0:
        raise DimensionError("The drawing has no searchable XML")
    root = ElementTree.fromstring(kw_xml[at:])
    return [(s.attrib.get("Name", ""), [v.attrib.get("Name", "") for v in s.findall("View")])
            for s in root.findall("Sheet")]


def _view_starts(data, names):
    """Offset of each view object's name CString (the one right after a 0x80nn tag)."""
    found = []
    for name in names:
        pat = _cstring_bytes(name)
        hits = [m.start() for m in re.finditer(re.escape(pat), data) if m.start() >= 2 and data[m.start() - 1] & 0x80]
        if hits:
            found.append((hits[0], name))
    return sorted(found)


def _names(data, start, end):
    """Dimension name and full name from the strings between the head and the backup record."""
    strings = []
    p = data.find(CSTRING, start, end)
    while p != -1:
        s = _cstring_at(data, p)
        if s and s[0]:
            strings.append(s[0])
        p = data.find(CSTRING, p + 1, end)
    full = next((s for s in strings if s.count("@") >= 2), None)
    if full:
        parts = full.split("@")
        name = parts[0]
        model = parts[2].rsplit(".", 1)[0]
        return name, "%s@%s@%s" % (parts[0], parts[1], model), False
    ref = next((s for s in strings if re.fullmatch(r"RD\d+", s)), None)
    if ref:
        return ref, ref, True
    plain = next((s for s in strings if re.fullmatch(r"[A-Za-z]+\d+", s)), None)
    return plain, plain, plain is None or plain.startswith("RD")


def shown_value(rec):
    """How SOLIDWORKS writes the value itself: (number, what follows it, (upper, lower) limits written small), from the
    displayed text without the texts before, after, above and below. "69.00 h8" with 0.00 over -0.05: ("69.00", "h8",
    ("0.00", "-0.05")). (None, "", None) when the text does not tell."""
    t = (rec.get("text") or "").strip()
    for part, cut in (("above", str.startswith), ("prefix", str.startswith), ("below", str.endswith), ("suffix", str.endswith)):
        own = (rec.get(part) or "").strip()
        if own:
            if not cut(t, own):
                return None, "", None
            t = (t[len(own):] if cut is str.startswith else t[:-len(own)]).strip()
    stacks = _STACK.findall(t)
    limits = tuple("".join(s[k].strip() for s in stacks) for k in (0, 1)) if stacks else None
    m = _VALUE.fullmatch(_STACK.sub(" ", t).strip())
    return (m.group(1), m.group(2) or "", limits) if m else (None, "", None)


_STACK = re.compile(r"<STACK[^>]*>(.*?)<OVER>(.*?)</STACK>")
_VALUE = re.compile(r"\(?((?:\d+[ -])?\d+/\d+|\d*[.,]?\d+)(?:<MOD-DEG>|\u00b0)?\s*"
                    r"([A-Za-z]{1,2}\d{1,2}(?:\s*/\s*[A-Za-z]{1,2}\d{1,2})?|MIN|MAX)?\s*\)?")


SHAPES = {"radial": ("radius", "diameter"), "chamfer": ("other", "other")}      # (a row of ordinates: exact.ordinates)


def _objects(data, objects, sheet_of_view, skipped):
    """read_dimensions for dimension objects found by walking the drawing (swfiles.slddrw.walked.dimensions)."""
    out = []
    for i, o in enumerate(objects):
        body, end, shape = o["body"], o["end"], o["shape"]
        x, y, z = struct.unpack_from("<3d", data, body + HEAD + 4)
        back = _backup(data, body + HEAD + 28, end) or o.get("own")
        if back is None:
            if skipped is not None:
                skipped.append("A dimension at %.1f, %.1f mm is not shown: %s"
                               % (x * 1000, y * 1000, _why_not(data, body + HEAD + 28, end)))
            continue
        name, full, driven = _names(data, body + HEAD + 28, back["offset"])
        if abs(x) + abs(y) < 1e-9 and not o.get("hidden"):          # (else a line across the drawing to the sheet's corner)
            if skipped is not None:
                skipped.append("Dimension %s (%s) has no place on the sheet in the file and is not shown"
                               % (name or "Dim%d" % (i + 1), (back["text"] or "%g mm" % (back["value"] * 1000)).strip()))
            continue
        small, big = SHAPES.get(shape, (shape, shape))
        number, follows, limits = shown_value(back)
        out.append({
            "number": number, "follows": follows, "limits": limits,
            "brackets": o.get("brackets", False), "no_value": o.get("no_value", False),
            "name": name or "Dim%d" % (i + 1), "full_name": full, "cls": o["cls"], "class_ref": None,
            "kind": big if "<MOD-DIAM>" in back["prefix"] + back["text"] else small,
            "value": back["value"], "driven": bool(driven), "text": back["text"].strip(),
            "prefix": back["prefix"], "text_xy": (x, y), "text_z": z, "view": o["view"],
            "sheet": sheet_of_view.get(o["view"]), "entities": [], "offset": body, "label_offset": body + HEAD + 4,
            "length": back["offset"] - body, "ends": o["ends"], "as_length": o.get("as_length", False),
            "hide": o.get("hidden", False), "dangling": o.get("dangling", False),
            **({"row": o["row"]} if o.get("row") else {}), **({"other_ends": o["other_ends"]} if o.get("other_ends") else {}),
            **({"tolerance": back["tolerance"]} if back.get("tolerance") else {}),
            **{k: back[k] for k in ("suffix", "above", "below") if back.get(k)},
        })
    return out


def read_dimensions(definition, keywords_xml, skipped=None, objects=None):
    """Every displayed dimension -> list of dicts (see module doc). ``skipped`` (a list, optional) gets one plain
    sentence for every dimension-shaped object that is NOT returned (fidelity R1/R2), so open can warn. ``objects``:
    the dimension objects, when the drawing could be walked (they need not be found by their shape then)."""
    data = definition
    if not data or len(data) < 64:
        raise DimensionError("Definition stream is empty or truncated")
    sheets = _views(keywords_xml) if keywords_xml else []
    view_names = [v for _, vs in sheets for v in vs]
    sheet_of_view = {v: s for s, vs in sheets for v in vs}
    if objects is not None:
        return _objects(data, objects, sheet_of_view, skipped)
    starts = _view_starts(data, view_names)
    heads = find_heads(data)
    out = []
    for i, (mark, tag_end) in enumerate(heads):
        nxt = heads[i + 1][1] - 40 if i + 1 < len(heads) else len(data)
        x, y, z = struct.unpack_from("<3d", data, mark + 4)
        cls, ref = _class_before(data, tag_end)
        if cls is not None and not DIM_CLASS.search(cls.encode()):
            if skipped is not None:
                skipped.append("A dimension of kind %s is not shown (not decoded yet)" % cls)
            continue
        back = _backup(data, mark + 28, nxt)
        if back is None:
            if skipped is not None:
                skipped.append("A dimension at %.1f, %.1f mm is not shown: %s"
                               % (x * 1000, y * 1000, _why_not(data, mark + 28, nxt)))
            continue
        view = None
        for at, name in starts:
            if at < mark:
                view = name
        if view is None and sheets:
            raise DimensionError("Dimension at %d has no owning view" % mark)
        name, full, driven = _names(data, mark + 28, back["offset"])
        out.append({
            "name": name or "Dim%d" % (i + 1), "full_name": full, "cls": cls, "class_ref": ref,
            "kind": _kind(cls, back["prefix"], back["text"]),
            "value": back["value"], "driven": bool(driven), "text": back["text"].strip(),
            "prefix": back["prefix"], "text_xy": (x, y), "text_z": z, "view": view,
            "sheet": sheet_of_view.get(view), "entities": [], "offset": tag_end, "label_offset": mark + 4,
            "length": back["offset"] - tag_end,
            **({"tolerance": back["tolerance"]} if back.get("tolerance") else {}),
            **{k: back[k] for k in ("suffix", "above", "below") if back.get(k)},
        })
    return out
