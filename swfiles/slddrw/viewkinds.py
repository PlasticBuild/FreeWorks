# SPDX-License-Identifier: LGPL-2.1-or-later
"""Detail and section views in SOLIDWORKS drawings (reader helpers, standard library only).

Measured on SOLIDWORKS 2024 saves of 4 parts (runs\\drw-ladder-02 L07-L10, truth from the SOLIDWORKS API):
- The searchable XML names a detail view "Detail View A (2 : 1)" and a section view "Section View B-B", but
  the view object in Contents/Definition keeps its internal name ("Drawing View5"). Every view object's name
  CString is followed within a few bytes by its "Detail FolderN" CString; that is how they are found.
- Each view keeps an outline record: outline box (xmin, ymin, xmax, ymax), inner box (model extent on paper),
  x, y, 0, scale, 1.0 (sheet metres). For a section view x, y is its centre and the scale is absolute; for a
  detail view the inner box is centred on the view and the scale is relative to the parent view.
- The detail circle object (name in the XML as Type="Detail Circle", then its letter) is followed by an arc
  handle: centre (x, y, 0) and a point on the circle (x, y, 0), sheet metres, drawn on the parent view.
- The section line object (Type="Section Line", then its letter) is followed by its points (x, y, 0), sheet
  metres, on the parent view.
"""

import math
import re
import struct

CSTRING = b"\xff\xfe\xff"


def _cstring_bytes(text):
    enc = text.encode("utf-16-le")
    n = len(enc) // 2
    head = bytes((n,)) if n < 0xFF else b"\xff" + struct.pack("<H", n)
    return CSTRING + head + enc


def _cstring_at(data, pos):
    if data[pos:pos + 3] != CSTRING or pos + 4 > len(data):
        return None
    n, p = data[pos + 3], pos + 4
    if n == 0xFF:
        n = struct.unpack_from("<H", data, p)[0]
        p += 2
    raw = data[p:p + 2 * n]
    if len(raw) != 2 * n:
        return None
    try:
        return raw.decode("utf-16-le"), p + 2 * n
    except UnicodeDecodeError:
        return None


def view_objects(data):
    """[(offset, internal name)] of every view object: a name CString after an 0x80nn tag, followed by the
    view's "Detail FolderN" CString."""
    out = []
    for m in re.finditer(re.escape(CSTRING + b"\x0e") + re.escape("Detail Folder".encode("utf-16-le")), data):
        for back in range(8, 200):
            p = m.start() - back
            if p < 2 or data[p:p + 3] != CSTRING:
                continue
            s = _cstring_at(data, p)
            if s and s[1] <= m.start() and data[p - 1] & 0x80 and s[0] and not s[0].startswith("Detail Folder"):
                out.append((p, s[0]))
                break
    return sorted(set(out))


def _letter(name):
    m = re.match(r"(?:Detail|Section) View\s+([A-Za-z0-9]+)", name)
    return m.group(1) if m else None


def match_unfound(data, kw_names, found):
    """Map searchable-XML view names that have no record of their own to internal view objects.

    Returns {xml name: (offset, internal name)}. A detail / section name is matched to an unclaimed view
    object whose segment holds that kind's label; anything left is paired in file order."""
    missing = [n for n in kw_names if n not in found]
    if not missing:
        return {}
    taken = set(found.values())
    objs = [(o, n) for o, n in view_objects(data) if o not in taken and n not in kw_names]
    ends = {o: next((x for x, _ in sorted(objs + [(v, "") for v in taken]) if x > o), len(data)) for o, _ in objs}
    out = {}
    for name in missing:
        want = b"DETAIL" if name.lower().startswith("detail") else b"SECTION" if name.lower().startswith("section") \
            else None
        pick = None
        for o, n in objs:
            if any(o == v[0] for v in out.values()):
                continue
            seg = data[o:ends[o]]
            if want is None or _cstring_bytes(want.decode()) in seg:
                pick = (o, n)
                break
        if pick:
            out[name] = pick
    return out


def outline_record(data, start, end):
    """(outline, inner, (x, y), scale) of the first outline record in data[start:end], or None."""
    for i in range(start, max(start, end - 104)):
        o = struct.unpack_from("<4d", data, i)
        if not (0 <= o[0] < o[2] < 3 and -1 < o[1] < o[3] < 3):
            continue
        n = struct.unpack_from("<4d", data, i + 32)
        if not (o[0] < n[0] < n[2] < o[2] and o[1] < n[1] < n[3] < o[3]):
            continue
        x, y, z, s = struct.unpack_from("<4d", data, i + 64)
        if struct.unpack_from("<d", data, i + 96)[0] == 1.0 and z == 0 and 0 < s < 1000:
            return o, n, (x, y), s
    return None


def _triples(data, start, end, count):
    """First run of `count` consecutive (x, y, 0) doubles (stride 24) with x, y on a sheet, from start."""
    for i in range(start, max(start, end - 24 * count)):
        pts = [struct.unpack_from("<3d", data, i + 24 * k) for k in range(count)]
        if all(p[2] == 0 and 0 < p[0] < 3 and 0 < p[1] < 3 and round(p[0], 9) == round(p[0], 12) for p in pts):
            yield i, [(p[0], p[1]) for p in pts]


def _feature_records(data, kw, kind):
    """[(offset of the object name, letter)] for searchable-XML features of Type=kind (Detail Circle, Section Line)."""
    out = []
    for f in kw.iter("Feature"):
        if f.attrib.get("Type") != kind:
            continue
        pat = _cstring_bytes(f.attrib.get("Name", ""))
        for m in re.finditer(re.escape(pat), data):
            if m.start() and data[m.start() - 1] & 0x80:
                end = m.end()
                letter = None
                for p in range(end, min(end + 400, len(data) - 4)):
                    if data[p:p + 3] == CSTRING and data[p + 3] in (1, 2, 3):
                        s = _cstring_at(data, p)
                        if s and re.fullmatch(r"[A-Za-z0-9]{1,3}", s[0]):
                            letter = s[0]
                            break
                out.append((m.start(), letter, f.attrib.get("Name")))
                break
    return out


def detail_circles(data, kw):
    """[{offset, letter, name, centre, radius}] for every detail circle, in metres of the model from the view's middle, or
    in sheet metres in a file made by a program."""
    out = []
    for at, letter, name in _feature_records(data, kw, "Detail Circle"):
        for i, (c, p) in _triples(data, at, min(at + 1200, len(data)), 2):
            r = math.hypot(p[0] - c[0], p[1] - c[1])
            if 1e-5 < r < 1:
                out.append({"offset": at, "letter": letter, "name": name, "centre": c, "radius": r})
                break
    return out


def section_lines(data, kw):
    """[{offset, letter, name, points (sheet m)}] for every section line (first and farthest point)."""
    out = []
    for at, letter, name in _feature_records(data, kw, "Section Line"):
        for i, pts in _triples(data, at, min(at + 1500, len(data)), 2):
            p0 = pts[0]
            run = [p0]
            k = 1
            while i + 24 * (k + 1) <= len(data):
                x, y, z = struct.unpack_from("<3d", data, i + 24 * k)
                if z != 0 or not (0 < x < 3 and 0 < y < 3):
                    break
                run.append((x, y))
                k += 1
            far = max(run, key=lambda q: math.hypot(q[0] - p0[0], q[1] - p0[1]))
            if math.hypot(far[0] - p0[0], far[1] - p0[1]) > 1e-5:
                out.append({"offset": at, "letter": letter, "name": name, "points": [p0, far]})
                break
    return out


def paper_scan(data, papers, start=0, end=None):
    """The one stored (height, width) pair in data[start:end] that is a known paper size, as (width, height).

    SOLIDWORKS keeps it once per sheet (user-size paper), inside that sheet's part of Definition."""
    end = len(data) if end is None else end
    found = set()
    for w, h in papers:
        if data.find(struct.pack("<2d", h, w), start, end) >= 0:
            found.add((w, h))
    return found.pop() if len(found) == 1 else None


def _owner(views, offset):
    owner = None
    for rec in sorted((r for r in views if r.get("record") is not None), key=lambda r: r["record"]):
        if rec["record"] <= offset:
            owner = rec
    return owner


def attach(views, data, kw, warnings):
    """Parent, axes, scale and circle / cut line for the detail and section views in ``views`` (in place).

    New keys: detail = {letter, anchor (x, y) model metres from the parent view centre along the parent's
    x / up axes, radius model metres, ratio}; section = {letter, points [(x, y)] model metres in the same frame}.
    """
    details = [r for r in views if r.get("kind") == "detail"]
    sections = [r for r in views if r.get("kind") == "section"]
    circles = detail_circles(data, kw) if details else []
    lines = section_lines(data, kw) if sections else []

    def pick(items, rec, used):
        letter = _letter(rec["name"])
        cand = [c for c in items if c["letter"] == letter and id(c) not in used] or \
               [c for c in items if id(c) not in used]
        if cand:
            used.add(id(cand[0]))
            return cand[0]
        return None

    used = set()
    for rec in details:
        c = pick(circles, rec, used)
        parent = _owner(views, c["offset"]) if c else None
        if parent is None or not parent.get("position") or not parent.get("scale"):
            warnings.append("View %r: detail circle or its view not found; shown as a plain view" % rec["name"])
            rec["kind"] = "detail-unread"
            continue
        ps = parent["scale"]
        px, py = parent["position"]
        rec["parent"] = parent["name"]
        rec["direction"], rec["x_direction"] = parent.get("direction"), parent.get("x_direction")
        ratio, (cx, cy), k = rec.get("detail_ratio") or 2.0, c["centre"], 1.0
        o = parent.get("outline")
        if o and (abs(cx) > (o[2] - o[0]) / 2 / ps or abs(cy) > (o[3] - o[1]) / 2 / ps):    # sheet metres: made by a program
            cx, cy, k = (cx - px) / ps, (cy - py) / ps, 1.0 / ps
            ratio *= ps
        rec["scale"] = ratio
        rec["detail"] = {"letter": c["letter"], "anchor": (cx, cy), "radius": c["radius"] * k, "ratio": ratio / ps}
    used = set()
    for rec in sections:
        ln = pick(lines, rec, used)
        parent = _owner(views, ln["offset"]) if ln else None
        if parent is None or not parent.get("position") or not parent.get("scale"):
            warnings.append("View %r: section line or its view not found; shown as a projected view" % rec["name"])
            continue
        ps = parent["scale"]
        px, py = parent["position"]
        rec["parent"] = parent["name"]
        rec["section"] = {"letter": ln["letter"], "points": [((x - px) / ps, (y - py) / ps) for x, y in ln["points"]]}
