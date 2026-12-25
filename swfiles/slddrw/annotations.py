# SPDX-License-Identifier: LGPL-2.1-or-later
"""Drawing annotations of native SOLIDWORKS drawings (.slddrw) beyond views, notes and dimensions.

Reading only; nothing here needs FreeCAD. Saving stays in writer.py.

Center marks (moCenterMarkSym_c), measured on SOLIDWORKS 2024 ladder saves (runs\\drw-ladder-02, 40 drawings):
the object's name CString ("DetailItemN") is followed by
    double 2.0, int32 -1, uint32 0, empty CString, uint16 0, uint16 (varies: 0x8a, 0xa2, ...), uint16 1,
    the point object (moParametricPoint_c: full class or a 2-byte class reference), then 6 doubles:
    a point ON the marked circle (the edge point the mark is attached to), in model metres (x, y, z) and on
    the sheet in metres (x, y, depth),
then uint32 0, and 55 bytes after the 6 doubles the edge parameter of that point (radians on the circle).
NOT the centre: on the ladder parts the point is exactly one hole radius from the hole centre (RtPlate r5 x4,
RtBlock r5, MkPin r3), and the parameter is its angle (RtPlate 4.355 rad = atan2 of the offset). The mark
itself sits on the circle's centre; the bridge finds the circle of the view that passes through the point. Later center marks in the same archive name their class by a 2-byte
reference. Their point reference is the one the first (declaring) record used: when that record declares
moParametricPoint_c itself, later points use the center-mark reference + 3; when a note declared it earlier
(annotation ladder ann-ladder-02, A04 on), every later mark repeats the first mark's point reference.
Records before the center-mark class is declared are never marks (a leader note's attach point has the same shape). Other "DetailItem" objects
(view labels, section/detail label attach points) have a different record and are not taken, except a
section view's label point, which has the same record with model point == sheet point and z 0: skipped.
The sheet point follows the view: moving the view by (+10, -5) mm moves it by the same amount (L05 -> L06).
A detail view stores its own copy of every mark of its parent (another point on the same hole edge), with its
sheet point in the detail view's own frame (SOLIDWORKS's API reports y about -0.37 m there): use the model point.
The model point is in the part's own coordinates, so the bridge projects it into the view (and for a detail
view into its parent, minus the anchor).
"""

import re
import struct

CSTRING = b"\xff\xfe\xff"
CM_CLASS = b"moCenterMarkSym_c"
PP_CLASS = b"moParametricPoint_c"
_NAME = re.compile(rb"\xff\xfe\xff(.)((?:[\x20-\x7e]\x00)+)", re.S)


def _f(data, off, n):
    if off < 0 or off + 8 * n > len(data):
        return None
    return list(struct.unpack_from("<%dd" % n, data, off))


def _point_after(data, e):
    """Fixed head after the name, then the point object; returns (offset of the 6 doubles, point tag) or None."""
    if data[e:e + 8] != struct.pack("<d", 2.0) or data[e + 8:e + 12] != b"\xff\xff\xff\xff":
        return None
    if data[e + 12:e + 16] != b"\0\0\0\0" or data[e + 16:e + 20] != CSTRING + b"\0":
        return None
    if data[e + 20:e + 22] != b"\0\0" or data[e + 24:e + 26] != b"\x01\0":
        return None
    p = e + 26
    full = b"\xff\xff\x01\x00" + struct.pack("<H", len(PP_CLASS)) + PP_CLASS
    if data[p:p + len(full)] == full:
        return p + len(full), None
    tag = struct.unpack_from("<H", data, p)[0]
    if tag & 0x8000:
        return p + 2, tag
    return None


def center_marks(data, sheet_of=None):
    """Every center mark in a Definition stream: name, edge point in the model and on the sheet (m), its edge
    parameter, sheet, record offset. The mark's centre is the centre of the circle through that point."""
    out = []
    declared = False
    first_point = None   # point reference of the declaring record (None: it declared the point class itself)
    mark_tag = None
    for m in _NAME.finditer(data):
        n, raw = m.group(1)[0], m.group(2)
        if len(raw) != 2 * n:
            continue
        name = raw.decode("utf-16le")
        if not name.startswith("DetailItem"):
            continue
        start = m.start()
        full_class = data[max(0, start - 2 - len(CM_CLASS)):start - 2] == CM_CLASS
        class_tag = None if full_class else struct.unpack_from("<H", data, start - 4)[0] if start >= 4 else None
        hit = _point_after(data, m.end())
        if hit is None:
            continue
        at, point_tag = hit
        if full_class:
            if declared:
                continue
        else:
            if not declared or class_tag is None or not class_tag & 0x8000:
                continue
            if point_tag != (class_tag + 3 if first_point is None else first_point):
                continue
            if mark_tag is not None and class_tag != mark_tag:
                continue
        vals = _f(data, at, 6)
        if vals is None or data[at + 48:at + 52] != b"\0\0\0\0":
            continue
        mx, my, mz, sx, sy, _depth = vals
        # a detail view keeps its own copies of the marks in a frame of its own (SOLIDWORKS reports y < 0 there)
        if not (all(abs(c) < 10 for c in (mx, my, mz)) and -3 < sx < 3 and -3 < sy < 3):
            continue
        if not full_class and mz == 0 and abs(mx - sx) < 1e-12 and abs(my - sy) < 1e-12:
            continue  # a sheet-anchored label point (section view label), same record shape
        if full_class:
            declared, first_point = True, point_tag
        else:
            mark_tag = class_tag
        t = _f(data, at + 48 + 55, 1)
        t = t[0] if t and -10 < t[0] < 10 else None
        out.append({"name": name, "model": (mx, my, mz), "position": (sx, sy), "parameter": t, "record": start,
                    "sheet": sheet_of(start) if sheet_of else None, "exact": True})
    return out


def assign_views(marks, views):
    """The view each mark belongs to: the view whose object record comes last before the mark's record (marks are
    stored inside their view's part of the file; a detail view keeps its own copies there). Fallback: the view
    on the mark's sheet with the nearest centre. Checked against SOLIDWORKS for all 98 marks of drw-ladder-02."""
    for cm in marks:
        sx, sy = cm["position"]
        before = [v for v in views if v.get("record") is not None and v["record"] < cm["record"]
                  and (cm["sheet"] is None or v.get("sheet") == cm["sheet"])]
        same = [v for v in views if v.get("position") and (cm["sheet"] is None or v.get("sheet") == cm["sheet"])]
        same.sort(key=lambda v: (v["position"][0] - sx) ** 2 + (v["position"][1] - sy) ** 2)
        owner = max(before, key=lambda v: v["record"]) if before else (same[0] if same else None)
        cm["view"] = owner["name"] if owner else None
        cm["views"] = [cm["view"]] if owner else []
    return marks


# ---------------------------------------------------------------- symbols and tables (ann-ladder-02)
# Measured on SOLIDWORKS 2024 annotation-ladder saves (runs\ann-ladder-02: RtPlate and RT1, steps A04-A10, 20
# drawings) against the API truth written beside each save. Every annotation record starts like a center mark:
# name "DetailItemN", the same fixed head and an attach point (model x, y, z, then sheet x, y, depth) = the
# point its leader ends on. After that:
#   surface finish (moSFSymbol_c): ten CStrings in a row, in InsertSurfaceFinishSymbol3 argument order
#     (machining allowance, other values, production method, sampling length, max roughness, min roughness,
#     roughness spacing, ...), then later "1.0 ... 01 00 01 00 00 00" and the symbol position (x, y, z);
#   datum tag (moDatumTag_c): the label CString, then the box position as three doubles followed by an empty
#     CString, a class reference and u32 6, then -1;
#   geometric tolerance (moGtolData_c): frame items (symbol code, tolerance, datums) as CStrings, then the
#     frame position with the same tail as a datum tag but u32 3;
#   balloon (moBalloonNoteData_c): a note whose text CString is followed by its position (the reader's notes
#     already hold it); the head's sheet point is where its leader ends;
#   tables (moBomGTable_c / moRevisionTable_c behind moAnnotationTable_c): the anchor (x, y) a few bytes before
#     the name; each cell's text CString is followed by its sheet position (x, y), then 8 zero bytes and a small
#     u32 (1 in revision tables, 0x18 in a BOM).
_EMPTY = CSTRING + b"\0"


def _cstr(data, p):
    """(text, end) of a CString at p, or None."""
    if data[p:p + 3] != CSTRING or p + 4 > len(data):
        return None
    n = data[p + 3]
    if n == 0xFF:
        return None
    end = p + 4 + 2 * n
    try:
        return data[p + 4:end].decode("utf-16le"), end
    except UnicodeDecodeError:
        return None


def _records(data):
    """(name, start, end of name, class name or None) of every DetailItem record."""
    for m in _NAME.finditer(data):
        n, raw = m.group(1)[0], m.group(2)
        if len(raw) != 2 * n:
            continue
        name = raw.decode("utf-16le")
        if not name.startswith("DetailItem") or not name[10:].isdigit():
            continue
        cls = re.search(rb"(mo[A-Za-z]+_c)$", data[max(0, m.start() - 40):m.start() - 2])
        yield name, m.start(), m.end(), cls.group(1).decode() if cls else None


def _head(data, e):
    """Attach point after the fixed head: (model xyz, sheet xy) or None."""
    hit = _point_after(data, e)
    if hit is None:
        return None
    vals = _f(data, hit[0], 6)
    if vals is None or not (all(abs(c) < 10 for c in vals[:3]) and -3 < vals[3] < 3 and -3 < vals[4] < 3):
        return None
    return {"model": tuple(vals[:3]), "sheet": (vals[3], vals[4]), "after": hit[0] + 48}


def _on_sheet(xy):
    return xy is not None and all(-3 < c < 3 for c in xy)


def _tail_position(data, start, stop, kind):
    """Three doubles followed by an empty CString, a class reference and u32 ``kind`` then -1."""
    tail = struct.pack("<I", kind) + b"\xff\xff\xff\xff"
    p = start
    while True:
        p = data.find(_EMPTY, p, stop)
        if p < 0:
            return None, None
        if data[p + 4 + 2:p + 6 + 8] == tail and data[p + 5] & 0x80:
            xyz = _f(data, p - 24, 3)
            if xyz and _on_sheet(xyz[:2]):
                return (xyz[0], xyz[1]), p
        p += 1


def _strings(data, start, stop):
    out = []
    p = start
    while p < stop:
        p = data.find(CSTRING, p, stop)
        if p < 0:
            break
        s = _cstr(data, p)
        if s is None:
            p += 1
            continue
        out.append((p, s[0]))
        p = s[1]
    return out


def _next_record(data, after):
    m = data.find(b"D\0e\0t\0a\0i\0l\0I\0t\0e\0m\0", after)
    return len(data) if m < 0 else m


def surface_finishes(data):
    out = []
    for name, s, e, cls in _records(data):
        head = _head(data, e)
        if head is None:
            continue
        stop = _next_record(data, e)
        texts = None
        for p, t in _strings(data, head["after"], min(stop, head["after"] + 1200)):
            run, q = [], p
            while len(run) < 10:
                c = _cstr(data, q)
                if c is None:
                    break
                run.append(c[0])
                q = c[1]
            if len(run) == 10:
                texts, end = run, q
                break
        if texts is None or cls not in (None, "moSFSymbol_c"):
            continue
        key = struct.pack("<d", 1.0)
        straight, bent = (data.find(k + b"\x00\x01\x00\x00\x00", end, min(stop, end + 900)) for k in (b"\x01", b"\x02"))
        at = max(straight, bent)
        pos = _f(data, at + 6, 3) if at > 0 else None
        if pos is None or not _on_sheet(pos[:2]) or data.rfind(key, end, at) < 0:
            continue
        out.append({"name": name, "kind": "surface_finish", "record": s, "texts": texts,
                    "position": (pos[0], pos[1]), "attach": head["sheet"], "attach_model": head["model"],
                    "bent": bent > straight})
    return out


def datum_tags(data):
    out = []
    for name, s, e, cls in _records(data):
        if cls not in (None, "moDatumTag_c"):
            continue
        head = _head(data, e)
        if head is None:
            continue
        stop = _next_record(data, e)
        pos, at = _tail_position(data, head["after"], min(stop, head["after"] + 2500), 6)
        if pos is None:
            continue
        label = next((t for p, t in _strings(data, head["after"], at) if t and t.isalnum() and len(t) <= 3), None)
        if label is None:
            continue
        out.append({"name": name, "kind": "datum", "record": s, "label": label, "position": pos,
                    "attach": head["sheet"], "attach_model": head["model"]})
    return out


def gtols(data):
    out = []
    for name, s, e, cls in _records(data):
        if cls not in (None, "moGtolData_c"):
            continue
        head = _head(data, e)
        if head is None:
            continue
        stop = _next_record(data, e)
        pos, at = _tail_position(data, head["after"], min(stop, head["after"] + 4000), 3)
        if pos is None:
            continue
        items = [t for p, t in _strings(data, head["after"], at) if t and not re.match(r"<[A-Za-z]+>$", t)]   # (a style's name)
        if not items:
            continue
        code = next((k for k, t in enumerate(items) if re.match(r"<IGTOL-\w+>$", t)), None)
        if code is not None:                    # (an older file: names of its view and font come first)
            from .annshow import GTOL_CODES
            items = [GTOL_CODES.get(items[code][7:-1], "12"), *items[code + 1:]]
        symbol = items[0] if items[0].isdigit() else None
        rest = items[1:] if symbol else items
        out.append({"name": name, "kind": "gtol", "record": s, "symbol": symbol, "tolerance": rest[0] if rest else "",
                    "datums": rest[1:], "position": pos, "attach": head["sheet"], "attach_model": head["model"]})
    return out


def _walked_balloons(data):
    """{name: where its upper text is stored (None: not found)} of every balloon by its class in the object walk;
    empty when the drawing does not walk."""
    if b"moBalloonNoteData_c" not in data:
        return {}
    try:
        from .symedit import symbols
        found, r, a = symbols(data)
    except Exception:   # a drawing the walk does not read yet: only the declaring record is known
        return {}
    texts = sorted(at for cls, at in r.objects.values() if cls == "moGenericText_c")
    out = {}
    for name, (disp, _i, kind) in found.items():
        if kind == "balloon":
            out[name] = next((at + 2 for at in texts if a.tag_at[disp] <= at < r.ends[disp]), None)
    return out


def balloons(data, notes, known=None):
    """Notes that are balloons: their leader end (sheet), by matching the note record that follows the head. ``known``: those
    of a drawing read by its objects (walked.read)."""
    out = []
    by_record = sorted(notes, key=lambda n: n.get("record") or 0)
    walked = {} if known else _walked_balloons(data)
    for name, s, e, cls in _records(data):
        # the record that declares the balloon class is one; a later balloon names its class by a reference,
        # which the object walk resolves (ann-ladder-03 A11: two balloons each, the iso one was a plain note)
        this = known.get(e) if known else None
        if this is None and (known or cls != "moBalloonNoteData_c" and name not in walked):
            continue
        head = _head(data, e)
        if head is None:
            continue
        stop = _next_record(data, e)
        note = next((n for n in by_record if n.get("record") is not None and e < n["record"] < stop), None)
        # A balloon given its own text in FreeWorks still has the old one in the searchable text, so the reader
        # finds the old one again in the balloon's lower text, which has no place on the sheet, or not at all.
        at = this["text_at"] if this else walked.get(name)
        own = _cstr(data, at) if at is not None and e < at < stop else None
        if own and own[0] and (note is None or note["record"] != at):
            xy = _f(data, own[1], 2)
            if xy and _on_sheet(xy) and any(xy):
                if note is None:
                    note = {}
                note.update(text=own[0], record=at, position=tuple(xy), exact=True)
        if not note or not this and note["record"] - e > 1500:
            continue
        out.append({"name": name, "kind": "balloon", "record": s, "text": note["text"], "position": note["position"],
                    "attach": head["sheet"], "note_record": note["record"],
                    **{k: bool(this and this[k]) for k in ("hidden", "on_face", "stacked")}})
    return out


def note_leaders(data, notes):
    """Set "attach" (sheet point of the leader's end) on the notes that have a leader. A note's DetailItem
    record comes just before its text record; its head holds the attach point. A note on a model point has
    a leader (its model point differs from its sheet point); a note on the sheet does not (its head then
    repeats one sheet point as both). Measured on the annotation ladder A04-A10 (one leader note and two
    sheet notes in each), against SOLIDWORKS's leader end points."""
    by_record = sorted((n for n in notes if n.get("record") is not None), key=lambda n: n["record"])
    for n in by_record:
        if n.get("leaders"):                # read from its object (walked.notes)
            n["attach"] = n["leaders"][0][:2]
    for name, s, e, cls in _records(data):
        if cls not in (None, "moNoteData_c"):
            continue
        head = _head(data, e)
        if head is None:
            continue
        sheet, model = head["sheet"], head["model"]
        if abs(model[0] - sheet[0]) < 1e-9 and abs(model[1] - sheet[1]) < 1e-9:
            continue
        stop = _next_record(data, e)
        note = next((n for n in by_record if e < n["record"] < stop), None)
        if note is None or note.get("attach") is not None or "leaders" in note:
            continue
        note["attach"] = sheet
        note["detail_item"] = name


def tables(data, sheet_of=None):
    out = []
    for name, s, e, cls in _records(data):
        decl = data[max(0, e):e + 400]
        if b"moBomGTable_c" in decl:
            kind = "bom"
        elif b"moRevisionTable_c" in decl:
            kind = "revision"
        elif cls == "moAnnotationTable_c":
            kind = "table"
        else:
            continue
        anchor = None
        for back in range(16, 80):
            xy = _f(data, s - back - 16, 2)
            if xy and 1e-4 < xy[0] < 3 and 1e-4 < xy[1] < 3 and all(abs(v * 1e6 - round(v * 1e6)) < 1e-3 for v in xy):
                anchor = tuple(xy)
                break
        if anchor is None:
            continue
        stop = _next_record(data, e)
        cells = []
        p = e
        while p < stop:
            p = data.find(CSTRING, p, stop)
            if p < 0:
                break
            c = _cstr(data, p)
            if c is None:
                p += 1
                continue
            text, q = c
            xy = _f(data, q, 2)
            if xy and _on_sheet(xy) and data[q + 16:q + 24] == b"\0" * 8 and data[q + 26:q + 28] == b"\0\0" \
                    and xy[0] > 1e-4 and xy[1] > 1e-4:
                cells.append({"text": text, "position": (xy[0], xy[1])})
                p = q + 16
            else:
                p = q
        if not cells:
            continue
        row_h = None   # the row class (declared in the table head) is followed by the row height
        r = re.search(rb"mo(?:RevisionTable)?Row_c", data[e:e + 1200])
        if r:
            h = _f(data, e + r.end(), 1)
            row_h = h[0] if h and 0.001 < h[0] < 0.1 else None
        out.append({"name": name, "kind": kind, "record": s, "anchor": anchor, "cells": cells, "row_height": row_h,
                    "sheet": sheet_of(s) if sheet_of else None})
    return out


def symbols(data, notes, sheet_of=None, seen=None):
    """All annotation symbols and tables read here, each with its record offset and sheet. ``seen``: walked.read's."""
    seen = seen or {"balloons": None, "marks": {}}
    found = surface_finishes(data) + datum_tags(data) + gtols(data) + balloons(data, notes, seen["balloons"])
    for a in found:
        a.update(seen["marks"].get(a["record"], {}))
        a["sheet"] = sheet_of(a["record"]) if sheet_of else None
    return found, tables(data, sheet_of)
