# SPDX-License-Identifier: LGPL-2.1-or-later
"""General reader for native SOLIDWORKS drawings (.slddrw), 2015+ container, without SOLIDWORKS.

It reads what every drawing has, instead of one measured layout:
- sheets: name, order, active sheet, paper size, sheet scale (searchable XML + SheetPreviews/SheetNames);
- views: name, sheet, referenced model file and configuration, kind (model view with a named orientation,
  or projected/derived), position on the sheet, view scale, view axes;
- notes: text and position;
- center marks: circle centre on the sheet and in the model (annotations.py);
- surface finish symbols, datum tags, geometric tolerances, balloons and BOM / revision tables (annotations.py);
- dimensions: through the optional ``dimensions`` hook (Gemini's G-DRW1 reader); otherwise counted.

Field locations are anchored to each object's own strings (view name, orientation name, note text) and
checked against a second stored copy. When a check fails the value is reported as approximate in
``warnings`` and never guessed silently. Nothing here needs FreeCAD.
"""

import math
import os
import re
import struct
from pathlib import Path, PureWindowsPath
from xml.etree import ElementTree

from ..sldasm import container
from . import annotations, viewkinds, walked

DEFINITION = "Contents/Definition"
KEYWORDS = "swXmlContents/KeyWords"
SHEET_NAMES = "SheetPreviews/SheetNames"
CSTRING = b"\xff\xfe\xff"

# swDwgPaperSizes_e -> (width, height) in metres
PAPER = {
    0: (.2794, .2159), 1: (.2159, .2794), 2: (.4318, .2794), 3: (.5588, .4318), 4: (.8636, .5588),
    5: (1.1176, .8636), 6: (.297, .210), 7: (.210, .297), 8: (.420, .297), 9: (.594, .420),
    10: (.841, .594), 11: (1.189, .841),
}
PAPER_NAMES = {"A4": 6, "A3": 8, "A2": 9, "A1": 10, "A0": 11, "A": 0, "B": 2, "C": 3, "D": 4, "E": 5}

# Standard orientation -> (direction toward the viewer, view X axis), model coordinates
ORIENTATIONS = {
    "*Front": ((0, 0, 1), (1, 0, 0)),
    "*Back": ((0, 0, -1), (-1, 0, 0)),
    "*Top": ((0, 1, 0), (1, 0, 0)),
    "*Bottom": ((0, -1, 0), (1, 0, 0)),
    "*Right": ((1, 0, 0), (0, 0, -1)),
    "*Left": ((-1, 0, 0), (0, 0, 1)),
    "*Isometric": ((1 / math.sqrt(3),) * 3, (1 / math.sqrt(2), 0, -1 / math.sqrt(2))),
    "*Dimetric": ((0.3015, 0.3015, 0.9045), (0.9487, 0, -0.3162)),
    "*Trimetric": ((0.4554, 0.3017, 0.8378), (0.8787, 0, -0.4776)),
}
# offsets from the orientation CString, measured on SOLIDWORKS 2022-2024 saves (earlier measurement, re-checked here):
# view origin x,y then z then scale, with a second copy 165 bytes later
ORIENT_POS = (-757, -592)
# the centre record is 592 bytes before the orientation text on a plain part view; a few more on a view that holds
# centerlines (594, ann-ladder-02 RtPlate A03 on) or an assembly view (612/614, RT1): looked for in this window.
# Off with the symbol carry (symedit.carry_on): a view read this way can then be moved and rescaled; all the
# ann-witness-09 saves (moved and rescaled by SOLIDWORKS) read back their placement and scale exactly.
CENTRE_WINDOW = (-660, -560)


def _centre_search():
    try:
        from . import symedit
        return symedit.carry_on()
    except Exception:
        return False


def centre_record(data, o, width, height):
    """Offset of a model view's centre record (x, y, 0, scale numerator, denominator) before the orientation text
    at o: ORIENT_POS[1] when it is there, else the only record of that form in CENTRE_WINDOW (None: not found)."""
    def ok(at):
        v = _f(data, at, 5)
        return bool(v and 1e-6 < v[0] <= width * 1.5 and 1e-6 < v[1] <= height * 1.5 and v[2] == 0
                    and 1e-9 < v[3] < 1000 and 1e-9 < v[4] < 1000)
    if ok(o + ORIENT_POS[1]):
        return o + ORIENT_POS[1]
    if not _centre_search():
        return None
    hits = [o + k for k in range(CENTRE_WINDOW[0], CENTRE_WINDOW[1]) if ok(o + k)]
    return hits[0] if len(hits) == 1 else None

DIM_CLASSES = (b"moDisplayRadialDim_c", b"moDisplayDiamDim_c", b"moDisplayLinearDim_c", b"moDisplayAngularDim_c",
               b"moDisplayOrdinateDim_c", b"moDisplayDim_c", b"moDisplayArcLengthDim_c", b"moDisplayChamferDim_c")

# optional dimension decoder, set by swfiles.slddrw.set_dimension_reader (Gemini G-DRW1 slddrw_dims)
dimension_reader = None


class DrawingError(ValueError):
    pass


def _cstrings(data, start=0, end=None):
    """Every MFC CString (unicode form) in data[start:end] -> list of (offset, end, text)."""
    end = len(data) if end is None else end
    out = []
    pos = data.find(CSTRING, start, end)
    while pos != -1:
        p = pos + 3
        n = data[p] if p < len(data) else 0
        p += 1
        if n == 0xFF and p + 2 <= len(data):
            n = struct.unpack_from("<H", data, p)[0]
            p += 2
        raw = data[p:p + 2 * n]
        if len(raw) == 2 * n:
            try:
                out.append((pos, p + 2 * n, raw.decode("utf-16-le")))
            except UnicodeDecodeError:
                pass
        pos = data.find(CSTRING, pos + 1, end)
    return out


def _cstring_bytes(text):
    enc = text.encode("utf-16-le")
    n = len(enc) // 2
    head = bytes((n,)) if n < 0xFF else b"\xff" + struct.pack("<H", n)
    return CSTRING + head + enc


def _keywords(raw):
    at = raw.find(b"<?xml")
    if at < 0:
        raise DrawingError("The drawing has no searchable XML")
    return ElementTree.fromstring(raw[at:])


def _sheet_order(raw):
    if not raw or len(raw) < 2:
        return [], None
    count = struct.unpack_from("<H", raw, 0)[0]
    names, pos = [], 2
    for _ in range(count):
        if raw[pos:pos + 3] != CSTRING:
            return [], None
        n = raw[pos + 3]
        names.append(raw[pos + 4:pos + 4 + 2 * n].decode("utf-16-le"))
        pos += 4 + 2 * n
    active = struct.unpack_from("<I", raw, pos)[0] if pos + 4 <= len(raw) else None
    return names, active


# A detail or section view's label is a note whose text is a template of view-label variables, e.g.
# "<VLNAME> <VLLABEL>\r\n<VLSCALE> <VLSCALEV>"; Keywords keeps it with the variables blanked (" \n "). Three copies
# of the template follow in the Definition (drwcensus r3, 9 ladder drawings, detail and section): the placed one
# (label point right after it), an empty one, and one followed by u32 0 and the values in order (VLNAME VLLABEL
# VLSCALE VLSCALEV: "DETAIL" "A" "SCALE" "4 : 1"; a section's "SECTION" "B-B").
VIEW_LABEL_VARS = ("<VLNAME>", "<VLLABEL>", "<VLSCALE>", "<VLSCALEV>")


def _cstring_at(data, p):
    """(text, end) of the CString at p, or (None, p)."""
    if data[p:p + 3] != b"\xff\xfe\xff" or data[p + 3] == 0xFF:
        return None, p
    n = data[p + 3]
    try:
        return data[p + 4:p + 4 + 2 * n].decode("utf-16-le"), p + 4 + 2 * n
    except UnicodeDecodeError:
        return None, p


def _stored_axes(data, start, end):
    """(direction, x_direction) of a model view whose orientation is the bare "*" (the model's current view, not a
    named one): its 3 x 3 orientation matrix, stored after the text (drwcensus r8: RT1 L00 / L35 / A10 View3,
    five equal copies from +4916; columns = view X, view Y, view direction). None unless every orthonormal
    3 x 3 in the segment is the same matrix."""
    found = set()
    p = start
    while p + 72 <= end:
        m = struct.unpack_from("<9d", data, p)
        if all(abs(x) <= 1.0 + 1e-9 for x in m):
            rows = (m[0:3], m[3:6], m[6:9])
            if all(abs(sum(x * x for x in r) - 1) < 1e-9 for r in rows) and all(
                    abs(sum(a * b for a, b in zip(rows[i], rows[j]))) < 1e-9 for i, j in ((0, 1), (0, 2), (1, 2))):
                found.add(tuple(round(x, 12) for x in m))
        p += 1
    if len(found) != 1:
        return None
    m = found.pop()
    x_dir, y_dir, view_dir = (m[0], m[3], m[6]), (m[1], m[4], m[7]), (m[2], m[5], m[8])
    cross = (view_dir[1] * x_dir[2] - view_dir[2] * x_dir[1], view_dir[2] * x_dir[0] - view_dir[0] * x_dir[2],
             view_dir[0] * x_dir[1] - view_dir[1] * x_dir[0])      # Y = direction x X, as TechDraw takes it
    if any(abs(a - b) > 1e-6 for a, b in zip(cross, y_dir)):
        return None
    return view_dir, x_dir


def _view_labels(data):
    """[(template, keywords text, label point offset, resolved text)] of the view-label notes, in file order."""
    out, pending = [], []
    for m in re.finditer("<VLNAME>".encode("utf-16-le"), data):
        p = m.start() - 4
        tpl, end = _cstring_at(data, p)
        if not tpl or not tpl.startswith("<VLNAME>"):
            continue
        xy = _f(data, end, 2)
        if (xy and data[end:end + 4] != b"\x00\x00\x00\x00" and data[end:end + 3] != b"\xff\xfe\xff"
                and all(abs(c) <= 1.5 for c in xy) and any(abs(c) > 1e-6 for c in xy)):
            # the placed copy (a section label can sit below the sheet: MkPin-L08-section B-B at y -16.7 mm)
            pending.append((tpl, end))
            continue
        if data[end:end + 4] != b"\x00\x00\x00\x00" or not pending:
            continue
        values, q = [], end + 4
        for _ in VIEW_LABEL_VARS:
            v, q2 = _cstring_at(data, q)
            if v is None:
                break
            values.append(v)
            q = q2
        if len(values) != len(VIEW_LABEL_VARS):
            continue
        k = next((i for i, (t, _e) in enumerate(pending) if t == tpl), None)
        if k is None:
            continue
        t, at = pending.pop(k)
        text = t
        for var, val in zip(VIEW_LABEL_VARS, values):
            text = text.replace(var, val)
        blank = t
        for var in VIEW_LABEL_VARS:
            blank = blank.replace(var, "")
        out.append((t, blank.replace("\r\n", "\n"), at, text.replace("\r\n", "\n")))
    return out


def _f(data, off, n=1):
    if off < 0 or off + 8 * n > len(data):
        return None
    vals = struct.unpack_from("<%dd" % n, data, off)
    return vals if n > 1 else vals[0]


def _near(a, b, tol=1e-12):
    return a is not None and b is not None and abs(a - b) <= tol


def _is_rotation(m):
    if any(abs(x) > 1 + 1e-9 for x in m):
        return False
    for i in range(3):
        if abs(sum(x * x for x in m[3 * i:3 * i + 3]) - 1) > 1e-9:
            return False
        for j in range(i + 1, 3):
            if abs(sum(m[3 * i + k] * m[3 * j + k] for k in range(3))) > 1e-9:
                return False
    return True


def _view_record_starts(data, names):
    """Offset of the view object's name CString for each view name (preceded by a 0x80nn tag)."""
    found = {}
    for name in names:
        pattern = _cstring_bytes(name)
        hits = [m.start() for m in re.finditer(re.escape(pattern), data) if m.start() >= 2 and data[m.start() - 1] == 0x80]
        if hits:
            found[name] = hits[0]
    return found


def _view_class(data, at):
    """Declared class name right before a view record (first instance of its class), or None."""
    window = data[max(0, at - 48):at]
    m = list(re.finditer(rb"\xff\xff\x01\x00(.)\x00(mo[A-Za-z]+View|moDrSheet)", window, re.S))
    if m and m[-1].end() >= len(window) - 6:
        return m[-1].group(2).decode()
    return None


def _segment_origin(data, start, end, width, height):
    """First (x, y, ~0, 0, 0, 1) tuple with x, y on the sheet: the view's reference-plane origin."""
    for i in range(start, end - 48):
        v = struct.unpack_from("<6d", data, i)
        if (v[3] == 0 and v[4] == 0 and v[5] == 1.0 and abs(v[2]) < 1e-12
                and 1e-4 < v[0] <= width * 1.5 and 1e-4 < v[1] <= height * 1.5):
            return i, (v[0], v[1])
    return None, None


# Views whose centre record is not at ORIENT_POS[1] (assembly drawings, annotation and break witnesses: 12% of
# model views across the 1009 test drawings sit 574..1149 bytes before the orientation text). The record is the
# same (x, y, 0, hand scale, ratio) tuple; it is taken only when it is the one such tuple between the view's
# settings and its orientation text whose x, y is the view's reference-plane origin, and every copy agrees.
ASM_CENTRE = True    # drwmove-e2e-01 (21 PASS) and drwannmove-e2e-01 (chain 82, 0 FAIL) passed in SOLIDWORKS


def _centre_record(data, start, orient_at, width, height):
    _i, xy = _segment_origin(data, start, orient_at, width, height)
    if not xy:
        return None
    pat = struct.pack("<3d", xy[0], xy[1], 0.0)
    found = set()
    i = data.find(pat, start, orient_at)
    while i >= 0:
        s, q = struct.unpack_from("<2d", data, i + 24)
        if 0 < s < 1000 and 0 < q < 1000:
            found.add((s, q))
        i = data.find(pat, i + 1, orient_at)
    if len(found) != 1:
        return None
    s, q = found.pop()
    return xy[0], xy[1], s / q


def _segment_transform(data, start, end, width, height):
    """The [R(3x3) t(3) s] block of the view (projected and derived views): the one whose translation
    lies on the sheet. Earlier blocks in the record are local sketch frames."""
    i = start
    while i < end - 13 * 8:
        m = struct.unpack_from("<13d", data, i)
        if (_is_rotation(m[:9]) and 0 < m[12] < 1000 and all(math.isfinite(x) for x in m)
                and 1e-4 < m[9] <= width * 1.5 and 1e-4 < m[10] <= height * 1.5):
            return i, m
        i += 1
    return None, None


def _paper(sheet):
    name = (sheet.findtext("PaperSize") or "").strip()
    node = sheet.find("PaperSize")
    code = None
    if node is not None and node.attrib.get("Description", "").strip().lstrip("-").isdigit():
        code = int(node.attrib["Description"])
    if code not in PAPER and name.upper() in PAPER_NAMES:
        code = PAPER_NAMES[name.upper()]
    return name, code


def _stored_paper(data, near):
    """User-size paper: the model view record keeps (height, width) a little after its orientation text."""
    for off in range(near + 120, min(near + 260, len(data) - 16)):
        hw = _f(data, off, 2)
        if hw and 0.05 < hw[0] < 3 and 0.05 < hw[1] < 3 and round(hw[0], 4) == hw[0] and round(hw[1], 4) == hw[1] \
                and (hw[1], hw[0]) in PAPER.values():
            return (hw[1], hw[0])
    hw = _f(data, near + 162, 2)  # any other user size (measured position on 2024 saves)
    if hw and 0 < hw[0] < 3 and 0 < hw[1] < 3:
        return (hw[1], hw[0])
    return None


def _objects_on():
    """Views, sheets and notes from the drawing's own objects (walked.py). Off: Mod/FreeWorks/SolidWorksFiles
    DrawingReadObjects = false, or env FW_DRW_OBJECTS=0."""
    env = os.environ.get("FW_DRW_OBJECTS")
    if env is not None:
        return env != "0"
    try:
        from .. import params
        return params().GetBool("DrawingReadObjects", True)
    except Exception:
        return True


def _measured(data):
    """The drawing has only the layouts our edits were tested on (renumber.walk reads it end to end)."""
    from .mfc import renumber
    try:
        renumber.walk(data)
        return True
    except Exception:
        return False


def _drawn_scales(views, streams_get):
    """The scale of views that have none on record, from the stored lines that name them. They got the sheet's, and stood at
    half or twice their size."""
    from . import storedlines
    try:
        drawn = {n: b["ratio"] for b in storedlines.read(streams_get(storedlines.STREAM) or b"\0\0\0\0") if b
                 for n in storedlines.names_of(b)}
    except storedlines.Unread:
        return
    for v in views:
        ratio = drawn.get(v["name"])
        if ratio and ratio > 0:
            v["scale"] = 1 / ratio


def read_streams(streams_get, source=""):
    """``streams_get(name) -> bytes|None``. Returns the drawing layout dict."""
    data = streams_get(DEFINITION)
    raw_kw = streams_get(KEYWORDS)
    if not data or not raw_kw:
        raise DrawingError("Not a SOLIDWORKS drawing: no Definition or searchable XML")
    if not data[:64].count(b"moDrawing_c"):
        raise DrawingError("Not a SOLIDWORKS drawing (no drawing record)")
    kw = _keywords(raw_kw)
    warnings = []
    seen = walked.layout(data) if _objects_on() else None
    measured = seen is not None and _measured(data)
    order, active_index = _sheet_order(streams_get(SHEET_NAMES))
    sheets = []
    for sheet in kw.findall("Sheet"):
        name = sheet.attrib.get("Name", "")
        if (seen or _objects_on()) and sheet.attrib.get("Type") == "Sheet Format":
            continue        # a sheet's border and title block, not a sheet
        paper_name, code = _paper(sheet)
        num = float(sheet.findtext("ScaleNumerator") or 1)
        den = float(sheet.findtext("ScaleDenominator") or 1)
        views = [{"name": v.attrib.get("Name", ""), "configuration": v.attrib.get("Description", ""),
                  "model_file": (v.text or "").strip()} for v in sheet.findall("View")]
        sheets.append({"name": name, "id": sheet.attrib.get("id"), "paper_name": paper_name, "paper_code": code,
                       "size": PAPER.get(code), "scale": num / den if den else 1.0, "scale_ratio": (num, den),
                       "template": sheet.findtext("TemplateName") or "", "views": views, "notes": []})
    if order:
        rank = {n: i for i, n in enumerate(order)}
        sheets.sort(key=lambda s: rank.get(s["name"], len(rank)))
    active = order[active_index] if order and active_index is not None and active_index < len(order) else (
        sheets[0]["name"] if sheets else None)

    if seen:
        walked.sheet_setup(seen, sheets)
    # physical sheet regions: each sheet object's name CString (moDrSheet record) in Definition
    sheet_at = _view_record_starts(data, [s["name"] for s in sheets])
    for s in sheets:
        s["record"] = s.get("record") or sheet_at.get(s["name"])
        if s["size"] is None:
            # user-defined paper: (height, width) pair stored with each model view; fill in below
            s["size"] = None
    regions = sorted((at, s["name"]) for s, at in ((s, s["record"]) for s in sheets) if at is not None)

    def sheet_of(offset):
        owner = None
        for at, name in regions:
            if at <= offset:
                owner = name
        return owner

    all_views = [v["name"] for s in sheets for v in s["views"]]
    starts = _view_record_starts(data, all_views)
    # detail / section views keep an internal name ("Drawing View5") that the searchable XML does not show
    aliases = viewkinds.match_unfound(data, all_views, starts)
    for name, (off, _internal) in aliases.items():
        starts[name] = off
    # an Alternate Position view (moOverlayView, drw-witness-10b W60/W61) is stored inside its parent view's
    # record, before the parent's own settings: it does not end the parent's segment
    overlays = {n for n, at in starts.items() if at is not None and _view_class(data, at) == "moOverlayView"}
    bounds = sorted(set([at for n, at in starts.items() if n not in overlays and at is not None]
                        + [at for at, _ in regions] + [len(data)]))
    by_sheet = {s["name"]: s for s in sheets}
    strings = _cstrings(data)
    said, warnings = warnings, []
    view_out, unsure = [], []
    for s in sheets:
        width, height = s["size"] or (1.2, 0.9)
        for v in s["views"]:
            at = starts.get(v["name"])
            rec = dict(v, sheet=s["name"], record=at, kind=None, cls=None, orientation=None, position=None,
                       scale=None, direction=None, x_direction=None, parent=None, exact=False)
            view_out.append(rec)
            if at is None:
                warnings.append("View %r: record not found; placed by default" % v["name"])
                continue
            end = next(b for b in bounds if b > at)
            rec["cls"] = _view_class(data, at)
            rec["internal_name"] = aliases[v["name"]][1] if v["name"] in aliases else v["name"]
            if v["name"] in overlays:
                rec["kind"] = "alternate"        # placed like its parent view (filled in below)
                continue
            inner = [starts[n] for n in overlays if at < starts[n] < end]
            at_settings = max(inner) if inner else at   # the parent's own settings follow its alternate view
            if v["name"] in aliases and v["name"].lower().startswith("detail"):
                # detail view: centre and parent-relative scale from its outline record; the parent, the
                # circle, the absolute scale and the axes are filled in once every view is read
                box = viewkinds.outline_record(data, at, end)
                rec.update(kind="detail", model_paths=[t for o, e, t in strings if at < o < end
                                                       and re.search(r"\.sld(prt|asm)$", t, re.I)])
                if box:
                    o, _inner, _xy, ratio = box
                    rec.update(position=((o[0] + o[2]) / 2, (o[1] + o[3]) / 2), outline=o, detail_ratio=ratio,
                               exact=True)
                else:
                    warnings.append("View %r: detail view outline not found" % v["name"])
                continue
            # orientation CString inside the segment (model views)
            orient = next(((o, t) for o, e, t in strings if at_settings < o < end and t.startswith("*")
                           and t != "*Full Sheet"), None)
            if orient and orient[1] in ORIENTATIONS or (orient and _f(data, orient[0] + ORIENT_POS[0], 4)):
                o = orient[0] + 4  # offsets are from the orientation text
                # the -592 record is the view centre: x, y, 0, the scale last set by hand, and its ratio to
                # the current scale. The -757 record is where the model origin lands (x, y, depth, scale);
                # it equals the centre only for a part centred on its origin, and isometric views omit it.
                c_at = centre_record(data, o, width, height)
                second = _f(data, c_at, 5) if c_at is not None else None
                if (second and 1e-4 < second[0] <= width * 1.5 and 1e-4 < second[1] <= height * 1.5
                        and second[2] == 0 and 0 < second[3] < 1000 and 0 < second[4] < 1000):
                    rec.update(kind="model", orientation=orient[1], position=(second[0], second[1]),
                               scale=second[3] / second[4], exact=True)
                    if s["size"] is None:
                        s["size"] = _stored_paper(data, o)
                else:
                    rec.update(kind="model", orientation=orient[1])
                    centre = _centre_record(data, at_settings, orient[0], width, height) if ASM_CENTRE else None
                    if centre:
                        rec.update(position=centre[:2], scale=centre[2], exact=True, centre_by="content")
                d_x = ORIENTATIONS.get(orient[1]) or (_stored_axes(data, orient[0], end) if orient[1] == "*" else None)
                if d_x:
                    rec["direction"], rec["x_direction"] = d_x
                else:
                    warnings.append("View %r: named orientation %r read as Front" % (v["name"], orient[1]))
                    rec["direction"], rec["x_direction"] = ORIENTATIONS["*Front"]
            else:
                rec["kind"] = "projected"
            if rec["position"] is None:
                _, xy = _segment_origin(data, at, end, width, height)
                if xy:
                    rec["position"] = xy
            if rec["kind"] == "projected":
                _, m = _segment_transform(data, at, end, width, height)
                if m:
                    # columns of R are the view axes in model coordinates
                    rec["x_direction"] = (m[0], m[3], m[6])
                    rec["direction"] = (m[2], m[5], m[8])
                    rec["scale"] = m[12]
                    rec["exact"] = rec["position"] is not None
                else:
                    warnings.append("View %r: projection axes not found; shown as Front" % v["name"])
                    rec["direction"], rec["x_direction"] = ORIENTATIONS["*Front"]
            if rec["scale"] is None:
                rec["scale"] = s["scale"]
                unsure.append(rec)
            if rec["position"] is None:
                warnings.append("View %r: position not found; centred on the sheet" % v["name"])
                rec["position"] = (width / 2, height / 2)
            # parent: nearest preceding model view on the same sheet that is aligned in x or y
            # (filled in below, once every view on the sheet is read)
            # model reference: full stored path in the segment if any
            paths = [t for o, e, t in strings if at < o < end and re.search(r"\.sld(prt|asm)$", t, re.I)]
            rec["model_paths"] = paths
    for rec in view_out:
        if rec["kind"] == "projected" and rec["record"] is not None and rec["name"] in aliases \
                and rec["name"].lower().startswith("section"):
            rec["kind"] = "section"
    if unsure:                              # their own scale was not found: the one their lines were drawn with
        _drawn_scales(unsure, streams_get)
    viewkinds.attach(view_out, data, kw, warnings)
    if seen:
        settled = walked.correct(seen, sheets, view_out, measured)
        warnings = [m for m in warnings if not any(m.startswith("View %r:" % n) for n in settled)]
    warnings = said + warnings
    for rec in view_out:
        if rec["kind"] == "alternate" and not (rec.get("by") and rec["parent"]):
            host = next((o for o in view_out if o["name"] not in overlays and o["record"] is not None
                         and rec["record"] is not None and o["record"] < rec["record"]
                         and o["sheet"] == rec["sheet"]
                         and all(not (o["record"] < b <= rec["record"]) for b in bounds)), None)
            if host is None:
                warnings.append("Alternate position view %r: parent view not found; not shown" % rec["name"])
                continue
            rec["parent"] = host["name"]
            for k in ("orientation", "position", "scale", "direction", "x_direction", "exact"):
                rec[k] = host[k]
            rec["model_paths"] = host.get("model_paths", [])
    for rec in view_out:
        if rec["kind"] == "projected" and rec["position"] and not rec.get("by"):
            px, py = rec["position"]
            cands = [o for o in view_out if o["sheet"] == rec["sheet"] and o["kind"] == "model" and o["position"]]
            # a projected view looks at its parent from the side: aligned on the sheet, directions at 90 deg
            aligned = [o for o in cands if abs(o["position"][1] - py) < 1e-9 or abs(o["position"][0] - px) < 1e-9]
            if rec["direction"]:
                square = [o for o in aligned if o["direction"]
                          and abs(sum(a * b for a, b in zip(o["direction"], rec["direction"]))) < 1e-6]
                aligned = square or aligned
            pick = (aligned or cands)[:1]
            rec["parent"] = pick[0]["name"] if pick else None
    for s in sheets:
        if s["size"] is None:  # the one user paper size stored in this sheet's part of the file
            here = [at for at, name in regions if name == s["name"]]
            later = [at for at, _ in regions if here and at > here[0]]
            s["size"] = viewkinds.paper_scan(data, PAPER.values(), here[0] if len(regions) > 1 and here else 0,
                                             min(later) if later else None)
        if s["size"] is None:
            s["size"] = (.297, .210)
            warnings.append("Sheet %r: paper size unknown; using A4" % s["name"])

    # notes (searchable XML text -> first stored record -> position right after the text)
    # Notes with the same text each get their own record, in order (fidelity R4): the record whose placement
    # follows the text; the second text copy of each note (no placement after it) is skipped.
    notes, used = [], {}
    blank = 0
    labels = None
    own = seen and not measured
    if own:
        notes = walked.notes(seen, {r["record"]: r["name"] for r in view_out})
        for note in notes:
            if note["sheet"] in by_sheet:
                by_sheet[note["sheet"]]["notes"].append(note)
        if not seen["complete"]:                        # the rest by its text, as in a drawing that can't be walked
            warnings.append("This drawing holds something that can't be read yet. Some notes, dimensions, tables or views may "
                            "be missing")
    for node in kw.findall("Note") if not own or not seen["complete"] else ():
        text = node.text or ""
        if not text:
            blank += 1   # fidelity R5: said in a warning below, not dropped silently
            continue
        if not text.strip() and data.find(_cstring_bytes(text)) < 0:   # a detail / section view's label
            if labels is None:
                labels = _view_labels(data)
                if own:
                    labels = [lb for lb in labels if walked.unread(seen, lb[2], len(sheets))]
            k = next((i for i, lb in enumerate(labels) if lb[1] == text), None)
            if k is not None:
                _t, _b, at, shown = labels.pop(k)
                xy = _f(data, at, 2)
                sheet = sheet_of(at) or active
                note = {"text": shown, "position": tuple(xy), "record": at, "sheet": sheet, "exact": True,
                        "view_label": True}
                notes.append(note)
                if sheet in by_sheet:
                    by_sheet[sheet]["notes"].append(note)
                continue
        pattern = _cstring_bytes(text)
        hit = data.find(pattern, used.get(text, -1) + 1)
        first = hit
        while hit >= 0 and (used.get(text) is not None or own):
            if own and not walked.unread(seen, hit, len(sheets)):
                hit = data.find(pattern, hit + 1)
                continue
            xy = _f(data, hit + len(pattern), 2)
            # (0, 0) is a balloon's empty lower text repeating its upper one (ann-ladder A12: a third
            # balloon "1" on sheet 2 took the second balloon's lower text at the sheet origin)
            if xy and all(c == 0 or 1e-6 < c <= 1.5 for c in xy) and any(xy):
                break
            hit = data.find(pattern, hit + 1)
        if hit < 0 and own:                             # (one message for all of them, above)
            continue
        if hit < 0:
            warnings.append("Note %r: record not found" % text if first < 0 and text not in used
                            else "Note %r: a further note with this text was not found" % text)
            continue
        used[text] = hit
        xy = _f(data, hit + len(pattern), 2)
        ok = xy and all(0 <= c <= 1.5 for c in xy)
        sheet = sheet_of(hit) or active
        note = {"text": text if measured else walked.shown_text(text), "position": tuple(xy) if ok else None,
                "record": hit, "sheet": sheet, "exact": bool(ok)}
        notes.append(note)
        if sheet in by_sheet:
            by_sheet[sheet]["notes"].append(note)
        if not ok and not own:
            warnings.append("Note %r: position not readable" % text)

    if blank and not own:
        warnings.append("%d note%s without plain text (a symbol, picture or empty note) %s not shown"
                        % (blank, "s" if blank > 1 else "", "are" if blank > 1 else "is"))

    dims = []
    if dimension_reader is not None:
        try:
            import inspect
            skipped = []
            try:
                takes = inspect.signature(dimension_reader).parameters
            except (TypeError, ValueError):
                takes = ()
            found = walked.dimensions(seen, {r["record"]: r["name"] for r in view_out}) if own else []
            if own and (found or seen["complete"]) and "objects" in takes:
                dims = list(dimension_reader(data, raw_kw, skipped, objects=found))
            else:
                dims = list(dimension_reader(data, raw_kw, skipped) if "skipped" in takes
                            else dimension_reader(data, raw_kw))
            warnings.extend(skipped)
            # fidelity R2: every dimension object in the archive must be shown or named in a warning
            try:
                from .mfc import renumber
                try:
                    r = renumber.walk(data) if measured or not seen else seen["walk"]
                except Exception:
                    if not seen:
                        raise
                    r = seen["walk"]
                # a section view's cut feature keeps its own end-condition dimensions (moSection_c > moEndSpec_c:
                # distance / angle) with no value record and the label at 0, 0, i.e. not placed on the sheet
                # (drwcensus r4: all 20 in the 296-drawing census), so they are not counted as dimensions not shown;
                # nor are those a hole table keeps the places of its holes in
                inside = [(at, r.ends[i]) for i, (c, at) in r.objects.items()
                          if c in ("moEndSpec_c", "moHoleTableData_c") and i in r.ends]
                pictured = set((seen or {}).get("pictured", ()))        # (shown as they were in the DWG: sheetart)
                total = sum(1 for c, at in r.objects.values()
                            if re.fullmatch(r"mo(Display[A-Za-z]*Dim|[A-Za-z]*DisplayDim)_c", c)
                            and not any(s <= at < e for s, e in inside) and at not in pictured)
            except Exception:
                total = None   # layout not walkable: the decoder's own list is all there is
            if total is not None and total > len(dims) + len(skipped):
                warnings.append("%d of %d dimensions in this drawing are not shown (not decoded yet)"
                                % (total - len(dims), total))
        except Exception as exc:  # the decoder is optional; keep the drawing openable
            warnings.append("Dimensions not read: %s" % exc)
    else:
        count = sum(data.count(c) for c in DIM_CLASSES)
        if count:
            warnings.append("This drawing has dimensions; they are not shown yet (dimension reader not installed)")

    try:
        marks = annotations.assign_views(annotations.center_marks(data, lambda at: sheet_of(at) or active), view_out)
        drawn = {v["name"]: v["drawn"].get("marks", ()) for v in view_out if v.get("drawn")}
        marks = [m for m in marks if m["name"] not in drawn.get(m["view"], ())]     # (these are among the lines drawn)
    except Exception as exc:  # optional extra; keep the drawing openable
        marks = []
        warnings.append("Center marks not read: %s" % exc)

    try:
        symbols, tables = annotations.symbols(data, notes, lambda at: sheet_of(at) or active, seen)
        balloon_notes = {a.get("note_record") for a in symbols if a["kind"] == "balloon"}
        annotations.note_leaders(data, [n for n in notes if n.get("record") not in balloon_notes and not n.get("tag")])
        n_owners = annotations.assign_views([dict(n, position=n["attach"]) for n in notes if n.get("attach")],
                                            view_out)
        for n, o in zip([n for n in notes if n.get("attach")], n_owners):
            n["view"] = o["view"]
        owners = annotations.assign_views([dict(a, position=a["attach"]) for a in symbols], view_out)
        for a, o in zip(symbols, owners):
            a["view"] = o["view"]
    except Exception as exc:  # optional extra; keep the drawing openable
        symbols, tables = [], []
        warnings.append("Symbols and tables not read: %s" % exc)
    if seen:            # tables read from their objects have their very sizes, letters and place
        named = {t["name"] for t in seen["tables"]}
        lost = seen["no_table"] - sum(t["name"] not in named for t in tables)
        tables = seen["tables"] + [t for t in tables if t["name"] not in named]
        if lost > 0:
            warnings.append("%s of this drawing can't be shown yet" % ("One table" if lost == 1 else "%d tables" % lost))

    center_lines = []
    if b"moCenterLineBetweenLines_c" in data and not any(v.get("drawn") for v in view_out):  # (else they are drawn there)
        try:
            from . import centerlines
            center_lines = centerlines.read(data, view_out)
        except Exception as exc:  # optional extra; keep the drawing openable
            warnings.append("Center lines not shown (%s)" % str(exc).split(" at ")[0])

    refs = [{"name": r.attrib.get("Name", ""), "model": r.attrib.get("Description", "")}
            for r in kw.findall("Reference")]
    return {"source": source, "name": kw.attrib.get("Name", ""), "sheets": sheets, "active_sheet": active,
            "views": view_out, "notes": notes, "dimensions": dims, "center_marks": marks, "symbols": symbols,
            "tables": tables, "center_lines": center_lines, "references": refs,
            "standard": seen["standard"] if seen else None, "look": seen["look"] if seen else {}, "measured": measured or not seen,
            "warnings": warnings}


def read(path):
    raw = Path(path).read_bytes()
    arch = container.parse(raw)
    return read_streams(arch.get, str(path))


def find_model(drawing_path, view):
    """The model file a view references: beside the drawing first (as SOLIDWORKS searches), then the
    stored absolute path. Returns a Path or None."""
    folder = Path(drawing_path).parent
    leaf = PureWindowsPath(view.get("model_file") or "").name
    candidates = [leaf] + [PureWindowsPath(p).name for p in view.get("model_paths", [])]
    for name in candidates:
        if not name:
            continue
        for item in folder.iterdir():
            if item.is_file() and item.name.casefold() == name.casefold():
                return item
    for p in view.get("model_paths", []):
        q = Path(p)
        if q.is_file():
            return q
    return None
