# SPDX-License-Identifier: LGPL-2.1-or-later
"""Archive blocks SOLIDWORKS inserts into Contents/Definition and Header2 when a drawing view is added.

Measured on drw-witness-01 (W07 projected Top, W08 model Right, W09 model Iso; base W00 with one view and
base R00 with two views). Every block is returned as (bytes, sites): ``sites`` lists (offset, symbol) for each
2-byte archive tag in the block, so the Definition walker can resolve them against the host and renumber.
Symbols: "class:<name>" (write 0x8000|index, or a new-class declaration if the host lacks the class).

Log block (358 bytes for a model or projected view, identical layout in Definition and Header2): six
moLogs_c entries, inserted right after the host's last log entry name. Entry:
  tag class:moLogs_c, u16 1, tag class:moStamp_c, 6 zero bytes, u32 unix time, CString "Created",
  u32 feature id, CString feature name.
Order and ids (n = the new view's component reference id, KeyWords Reference id):
  Detail Folder n+1, <view name> n+2, Plane n+3, Sketch n+4, Plane n+5, Sketch n+6.
Host fields the walker also changes (not in the block): moLogs list count +6, and the u32 "next feature id"
right after the log list (W00 0x10 -> W07 0x17, i.e. n+7).
"""

import struct
import time as _time

CREATED = "Created"


def cstring(text):
    raw = text.encode("utf-16le")
    if len(text) >= 0xFF:
        raise ValueError("long CString not supported here")
    return b"\xff\xfe\xff" + bytes([len(text)]) + raw


def log_names(view_name, ids):
    """[(id, name)] of the six log entries; ``ids`` from caches.keywords_view_ids."""
    n = ids["reference"]
    (f_id, folder) = ids["detail_folder"]
    (p1, plane1), (p2, plane2) = ids["planes"]
    (s1, sketch1), (s2, sketch2) = ids["sketches"]
    rows = [(f_id, folder), (n + 2, view_name), (p1, plane1), (s1, sketch1), (p2, plane2), (s2, sketch2)]
    if [r[0] for r in rows] != list(range(n + 1, n + 7)):
        raise ValueError("unexpected id layout %r" % rows)
    return rows


def log_block(view_name, ids, stamp=None):
    """(bytes, sites) of the six log entries for an added view."""
    stamp = int(_time.time()) if stamp is None else int(stamp)
    out, sites = bytearray(), []
    for fid, name in log_names(view_name, ids):
        sites.append((len(out), "class:moLogs_c"))
        out += b"\x00\x00" + struct.pack("<H", 1)
        sites.append((len(out), "class:moStamp_c"))
        out += b"\x00\x00" + b"\x00" * 6 + struct.pack("<I", stamp) + cstring(CREATED)
        out += struct.pack("<I", fid) + cstring(name)
    return bytes(out), sites


def resolve(block, sites, classes):
    """Fill class tags from {class name: index} (for tests and simple hosts where all classes exist)."""
    out = bytearray(block)
    for off, sym in sites:
        kind, name = sym.split(":", 1)
        if kind != "class":
            raise ValueError("cannot resolve %s here" % sym)
        struct.pack_into("<H", out, off, 0x8000 | classes[name])
    return bytes(out)


# ---------------------------------------------------------------- projected view object
# Template: the projected Top view SOLIDWORKS 2024 added to witness R00 (2-view host, all classes declared),
# 4684 bytes from its moUnfoldedView tag. Offsets below are template offsets.
import datetime as _dt
from pathlib import Path as _Path

_PROJ_TEMPLATE = _Path(__file__).with_name("data") / "view_projected_r07.bin"

PROJ_TAGS = [  # (offset, class) for every object tag in the block (34 objects)
    (0, "moUnfoldedView"), (4, "moNodeName_c"), (64, "moDetailFolder_c"), (66, "moNodeName_c"),
    (277, "moDisplayProfileFeature_c"), (285, "moCompProfile_c"), (287, "moChainComponent_c"),
    (291, "moReferenceChain_c"), (295, "moExtFeatureList_c"), (301, "moExtFeature_c"),
    (340, "moCStringHandle_c"), (410, "moReferenceInternal_c"), (412, "moNodeName_c"),
    (1128, "moRefPlane_c"), (1130, "moNodeName_c"), (1427, "moDrawingRefPlnData_c"),
    (1608, "moProfileFeature_c"), (1610, "moNodeName_c"), (1787, "sgSketch"), (1865, "suObList"),
    (2039, "suObList"), (2104, "moCompRefPlane_c"), (2106, "moUnitComponent_c"), (2269, "moRefPlane_c"),
    (2271, "moNodeName_c"), (2568, "moAbsoluteRefPlnData_c"), (2787, "moProfileFeature_c"),
    (2789, "moNodeName_c"), (2966, "sgSketch"), (3044, "suObList"), (3218, "suObList"),
    (3283, "moCompRefPlane_c"), (3285, "moUnitComponent_c"), (4131, "moDVAlign_c")]

PROJ_REFS = [  # (offset, symbol) plain u16 object references
    (281, "obj:self@64"), (283, "obj:self@0"), (303, "obj:doc_path_handle"), (305, "obj:doc_title_handle"),
    (741, "obj:ext_part"), (837, "obj:self@301"), (2199, "obj:self@1128"), (3378, "obj:self@2269"),
    (4123, "obj:self@1608"), (4127, "obj:self@2787"), (4129, "obj:self@410"), (4133, "obj:parent_view"),
    (4180, "obj:self@64"), (4634, "obj:parent_view")]

PROJ_CSTRINGS = {"view": [6], "detail_folder": [68], "instance": [342, 414], "configuration": [751],
                 "display_state": [4063], "plane1": [1132], "sketch1": [1612], "plane2": [2273], "sketch2": [2791]}
PROJ_IDS = {"view": [44], "detail_folder": [108], "reference": [336, 490], "plane1": [1156],
            "sketch1": [1638], "plane2": [2297], "sketch2": [2817]}
PROJ_SERIAL = 1028           # u32: host's highest view serial + 1 (see view_serials)
PROJ_FILETIMES = [229, 611, 1277, 1759, 2418, 2938, 3621]   # low dword; high dword is the 4 bytes before
PROJ_SCALE = [3736, 4045]    # view scale s (2 for 2:1)
PROJ_INV_SCALE = [1502, 2230]  # 1/s
PROJ_BBOX = 661              # model box: centre(3), max(3), min(3), half-diagonal; plane origin = centre at 2570
PROJ_PLANE_ORIGIN = 2570
PROJ_DOUBLES = {             # (offset, count)
    "centre": (1429, 2), "inverse1": (1478, 2), "inverse2": (2206, 2), "origin": (3712, 2),
    "outline": (3957, 4), "geom_box": (3989, 4), "centre2": (4021, 2), "geom_box2": (4566, 4)}

_SERIAL_ANCHOR = bytes.fromhex("0003ffffffff000000000000 80bf00000000".replace(" ", ""))


def view_serials(definition):
    """The u32 view serials of the host's views (W00: 10, 12; R00: 10, 12, 13). A new view takes max+1."""
    import re
    return [struct.unpack_from("<I", definition, m.end())[0] for m in re.finditer(re.escape(_SERIAL_ANCHOR), definition)]


def _filetime(when):
    t = int((when - _dt.datetime(1601, 1, 1, tzinfo=_dt.timezone.utc)).total_seconds() * 10_000_000)
    return t >> 32, t & 0xFFFFFFFF


# Projection direction (drw-witness-01 W07 and wit-mv-W00 on the third-angle W00 sheet; lad-*-L05 View2/View3 on
# first-angle sheets). The view's rotation is stored five times as 9 doubles, row-major, whose columns are the view's
# x axis, up axis and direction (model axes, as the reader's direction / x_direction); after the first two comes
# -(x.c, up.c, dir.c) for the part's box centre c. The reference plane point is c - 0.0809 x + 0.05 up (same on all
# eight measured views). moDVAlign_c holds the alignment axis (2 doubles) and a side code (u16): below the parent
# (0, 1) and 4, right of it (1, 0) and 2 (both projection angles). Above and left are not measured yet.
PROJ_FRAMES = (2619, 3385, 3640, 3746, 3852)
PROJ_FRAME_CENTRE = (2691, 3457)
PROJ_PLANE_POINT = 2530
PROJ_ALIGN_AXIS = 4136
PROJ_SIDE_CODE = 4636
PROJ_SIDES = {"below": ((0.0, 1.0), 4), "right": ((1.0, 0.0), 2)}
# SOLIDWORKS's own rotation doubles per view direction (reader convention), with its rounding
_E = -3.4914813388431334e-15
PROJ_ROTATIONS = {
    (0, -1, 0): (1.0, 0.0, 0.0, 0.0, _E, -1.0, 0.0, 1.0, _E),    # W07 (third angle, below)
    (1, 0, 0): (_E, 0.0, 1.0, 0.0, 1.0, 0.0, -1.0, 0.0, _E),     # wit-mv-W00 (third angle, right)
    (0, 1, 0): (1.0, 0.0, 0.0, 0.0, _E, 1.0, 0.0, -1.0, _E),     # lad-*-L05 View2 (first angle, below)
    (-1, 0, 0): (_E, 0.0, -1.0, 0.0, 1.0, 0.0, 1.0, 0.0, _E)}    # lad-*-L05 View3 (first angle, right)
PROJ_DIRECTIONS = tuple(PROJ_ROTATIONS)
_TEMPLATE_DIRECTION = (0, -1, 0)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _set_direction(data, direction, side, model_box):
    """Write the view rotation, frame centre, plane point and alignment for ``direction`` placed on ``side``."""
    rows = PROJ_ROTATIONS[tuple(direction)]
    xd, up, direction = (rows[0], rows[3], rows[6]), (rows[1], rows[4], rows[7]), (rows[2], rows[5], rows[8])
    if model_box is not None:
        (ax, ay, az), (bx, by, bz) = model_box
        c = ((ax + bx) / 2, (ay + by) / 2, (az + bz) / 2)
    else:
        c = struct.unpack_from("<3d", data, PROJ_PLANE_ORIGIN)
    for at in PROJ_FRAMES:
        struct.pack_into("<9d", data, at, *rows)
    for at in PROJ_FRAME_CENTRE:
        struct.pack_into("<3d", data, at, *(-_dot(xd, c) + 0.0, -_dot(up, c) + 0.0, -_dot(direction, c) + 0.0))
    struct.pack_into("<3d", data, PROJ_PLANE_POINT,
                     *(ci - 0.0809 * xi + 0.05 * ui + 0.0 for ci, xi, ui in zip(c, xd, up)))
    axis, code = PROJ_SIDES[side]
    struct.pack_into("<2d", data, PROJ_ALIGN_AXIS, *axis)
    struct.pack_into("<H", data, PROJ_SIDE_CODE, code)


def projected_view_block(view_name, instance, ids, serial, centre, scale, geom_box, origin,
                         configuration="Default", when=None, margin=0.0042, model_box=None,
                         direction=_TEMPLATE_DIRECTION, side="below"):
    """(bytes, sites) of a projected view object (moUnfoldedView) for the Definition walker.

    centre (x, y), geom_box (xmin, ymin, xmax, ymax) and origin (x, y): sheet metres, as FreeCAD's TechDraw
    view gives them (geom_box = the projected part's extent on the sheet, origin = where the model origin
    lands). scale = view scale as a number (2 for 2:1). Outline = geom_box grown by ``margin`` (4.2 mm).
    model_box ((min xyz), (max xyz)) fills the stored part box; optional because SOLIDWORKS recomputes the
    part-dependent fields (extents, view rotation, plane transforms, outline) from the model on open
    (PC check drwcache-01c); it reads the view position from ``centre``.
    sites: [(offset, "class:<name>")] for tags and [(offset, "obj:<what>")] for plain references; self refs
    are "obj:self@<offset of the referenced object's tag in this block>".
    """
    direction = tuple(int(round(v)) for v in direction)
    if direction not in PROJ_DIRECTIONS or side not in PROJ_SIDES:
        raise ValueError("no SOLIDWORKS measurement for a projected view looking %r placed %s" % (direction, side))
    template = _PROJ_TEMPLATE.read_bytes()
    if direction != _TEMPLATE_DIRECTION or side != "below":
        # the template (W07) is the measured view below a front view looking up from below; other measured
        # directions only change the fields above (wit-mv-W00 Right, lad-*-L05: byte-checked in the tests)
        data = bytearray(template)
        _set_direction(data, direction, side, model_box)
        template = bytes(data)
    return _view_block(template, PROJ_TAGS, PROJ_REFS, PROJ_CSTRINGS, view_name, instance, ids,
                       serial, centre, scale, geom_box, origin, configuration, when, margin, model_box)


def _view_block(template, tags, refs, cstrings, view_name, instance, ids, serial, centre, scale, geom_box,
                origin, configuration, when, margin, model_box, orientation=None, part_stamp=None,
                use_sheet_scale=True):
    when = when or _dt.datetime.now(_dt.timezone.utc)
    data = bytearray(template)
    if orientation is not None and not use_sheet_scale:
        if data[MODEL_SCALE_FLAGS] & 0x08 or data[MODEL_SCALE_FLAGS + 3] != 0x04:
            raise ValueError("model view template scale flags not as measured")
        data[MODEL_SCALE_FLAGS] |= 0x08
        data[MODEL_SCALE_FLAGS + 3] = 0
    if part_stamp is not None:
        for key, off in MODEL_PART_STAMP.items():
            struct.pack_into("<I", data, off, part_stamp[key])
    ids_by = {"view": ids["reference"] + 2, "detail_folder": ids["detail_folder"][0],
              "reference": ids["reference"], "plane1": ids["planes"][0][0], "sketch1": ids["sketches"][0][0],
              "plane2": ids["planes"][1][0], "sketch2": ids["sketches"][1][0]}
    for key, offs in PROJ_IDS.items():
        for off in offs:
            struct.pack_into("<I", data, off, ids_by[key])
    struct.pack_into("<I", data, PROJ_SERIAL, serial)
    for k, off in enumerate(PROJ_FILETIMES):
        hi, lo = _filetime(when + _dt.timedelta(milliseconds=10 * k))
        struct.pack_into("<II", data, off - 4, hi, lo)
    x, y = centre
    x0, y0, x1, y1 = geom_box
    vals = {"centre": (x, y), "inverse1": (-x / scale, -y / scale), "inverse2": (-x / scale, -y / scale),
            "origin": tuple(origin), "outline": (x0 - margin, y0 - margin, x1 + margin, y1 + margin),
            "geom_box": (x0, y0, x1, y1), "centre2": (x, y), "geom_box2": (x0, y0, x1, y1)}
    for key, (off, n) in (PROJ_DOUBLES if orientation is None else MODEL_DOUBLES).items():
        struct.pack_into("<%dd" % n, data, off, *vals[key])
    for off in PROJ_SCALE:
        struct.pack_into("<d", data, off, float(scale))
    for off in PROJ_INV_SCALE:
        struct.pack_into("<d", data, off, 1.0 / scale)
    if model_box is not None:
        (ax, ay, az), (bx, by, bz) = model_box      # part bounding box min, max (metres, model axes)
        c = ((ax + bx) / 2, (ay + by) / 2, (az + bz) / 2)
        half = ((bx - ax) ** 2 + (by - ay) ** 2 + (bz - az) ** 2) ** 0.5 / 2
        if orientation is not None:
            _model_extents(data, orientation, c, (bx, by, bz), (ax, ay, az), half, scale, centre)
        else:
            struct.pack_into("<10d", data, PROJ_BBOX, *c, bx, by, bz, ax, ay, az, half)
            struct.pack_into("<3d", data, PROJ_PLANE_ORIGIN, *c)
    names = {"view": view_name, "detail_folder": ids["detail_folder"][1], "instance": instance,
             "configuration": configuration, "display_state": "<%s>_Display State 1" % configuration,
             "plane1": ids["planes"][0][1], "sketch1": ids["sketches"][0][1],
             "plane2": ids["planes"][1][1], "sketch2": ids["sketches"][1][1]}
    if orientation is not None:
        names["orientation"] = orientation
    edits = []
    for key, offs in cstrings.items():
        for off in offs:
            old_len = 4 + 2 * data[off + 3]
            edits.append((off, old_len, cstring(names[key])))
    sites = [(o, "class:" + c) for o, c in tags] + list(refs)
    out, shift_at = _splice(bytes(data), edits)
    sites = [(shift_at(o), s if not s.startswith("obj:self@") else "obj:self@%d" % shift_at(int(s[9:])))
             for o, s in sites]
    return out, sorted(sites)


def _splice(data, edits):
    """Apply (offset, old_len, new_bytes) edits; return (bytes, function mapping old offsets to new)."""
    edits = sorted(edits)
    out, cur, deltas = bytearray(), 0, []
    for off, old_len, new in edits:
        out += data[cur:off] + new
        cur = off + old_len
        deltas.append((off + old_len, len(new) - old_len))
    out += data[cur:]

    def shift_at(o):
        return o + sum(d for end, d in deltas if o >= end)
    return bytes(out), shift_at


# ---------------------------------------------------------------- part reference block (+1024 B)
# Inserted into the moReferenceModel_c's suObArray (count +1 in the host, walker side). Two groups for the
# referenced part (lower-case part title), each with edge / end-face / sketch-entity surface references and
# moExtObject_c entries pointing at the part's path and title string handles. Identical bytes for projected
# Top, model Right and model Iso views of the R10 cylinder (W07/W08/W09); the face ids inside are the
# cylinder's, so a different part needs a SOLIDWORKS witness before trusting this template.
_PART_TEMPLATE = _Path(__file__).with_name("data") / "partref_r07.bin"
PART_TAGS = [(72, "moEdgeRef_c"), (112, "moEndFaceSurfIdRep_c"), (116, "moFR_c"), (118, "moExtObject_c"),
             (211, "moFromSktEntSurfIdRep_c"), (215, "moFR_c"), (217, "moExtObject_c"),
             (306, "moFromSktEntSurfIdRep_c"), (310, "moFR_c"), (312, "moExtObject_c"),
             (401, "moFromSktEntSurfIdRep_c"), (405, "moFR_c"), (407, "moExtObject_c"),
             (580, "moEdgeRef_c"), (620, "moFromSktEntSurfIdRep_c"), (624, "moFR_c"), (626, "moExtObject_c"),
             (715, "moEndFaceSurfIdRep_c"), (719, "moFR_c"), (721, "moExtObject_c"),
             (814, "moEndFaceSurfIdRep_c"), (818, "moFR_c"), (820, "moExtObject_c"),
             (913, "moEndFaceSurfIdRep_c"), (917, "moFR_c"), (919, "moExtObject_c")]
PART_REFS = [(o, s) for base in (120, 219, 314, 409, 628, 723, 822, 921)
             for o, s in ((base, "obj:part_path_handle"), (base + 2, "obj:part_title_handle"))]


def part_reference_block(part_title, configuration="Default"):
    """(bytes, sites) of the part reference block for an added view of ``part_title`` (only the R10
    cylinder's topology is measured, see above)."""
    import re
    data = _PART_TEMPLATE.read_bytes()
    edits = []
    for m in re.finditer(rb"\xff\xfe\xff(.)", data, re.S):
        n = m.group(1)[0]
        text = data[m.end():m.end() + 2 * n].decode("utf-16le")
        if text == "freeworks-drawing-cylinder-r10":
            edits.append((m.start(), 4 + 2 * n, cstring(part_title.lower())))
        elif text == "Default":
            edits.append((m.start(), 4 + 2 * n, cstring(configuration)))
    out, shift_at = _splice(data, edits)
    sites = [(shift_at(o), "class:" + c) for o, c in PART_TAGS] + [(shift_at(o), s) for o, s in PART_REFS]
    return out, sorted(sites)


# ---------------------------------------------------------------- model view object (named orientation)
# Templates: SOLIDWORKS's model Right (W08, 4638 B) and Isometric (W09, 4646 B) views added to W00. Same layout as
# the projected view up to offset 4130 (same tags, refs and fields); then a NULL where the projected view has
# moDVAlign_c, no parent reference, and its own tail ending with the orientation name CString.
MODEL_TEMPLATES = {"*Right": "view_model_right_w08.bin", "*Isometric": "view_model_iso_w09.bin"}
MODEL_TAGS = [(0, "moAbsoluteView")] + [t for t in PROJ_TAGS[1:] if t[0] < 4131]
MODEL_REFS = [r for r in PROJ_REFS if r[0] < 4131] + [(4153, "obj:self@64")]
# 4153: the view's own moDetailFolder_c (the projected view has it at 4180). Left out before r7, it kept the
# template's index, right only on the witness-01 drawing (drw-witness-04: a stray reference elsewhere)
MODEL_ORIENT_CSTRING = {"*Right": 4609, "*Isometric": 4609}
# The view's moNodeName_c (template 412..1128) carries a stamp of the referenced part: u32 at node end -381,
# u32 save time at end -299, u32 at end -261. Every model view of the same part holds the same three values
# (drw-witness-04: SOLIDWORKS's own added Right/Iso copy them from the part; the templates hold the test
# cylinder's 0x86 / 2026-11-28 / 0x68). addview passes the host's own values when it has a model view.
# View scale mode: u32 flags at template 4193 (0x990 / 0x9A0) and the byte at 4196. "Use sheet scale" off sets
# flag bit 0x08 and clears the byte (SOLIDWORKS's own scale edits wit-mv/wit-re/wit-ms W01/W02, and its own
# Right/Iso added through the API with a scale in drw-witness-04: 0x998 00 00 vs 0x990 00 04). The templates
# (witness-01 W08/W09) use the sheet scale.
MODEL_SCALE_FLAGS = 4193
MODEL_PART_STAMP = {"flag": 1128 - 381, "time": 1128 - 299, "count": 1128 - 261}
MODEL_DOUBLES = dict(PROJ_DOUBLES, geom_box2=(4539, 4))   # model tail is 27 bytes shorter than the projected tail


# Part extents in a model view object (drw-witness-04: RtPlate, RtBlock L03 W08/W09 against the cylinder
# templates; template offsets). SOLIDWORKS needs them to match the part, or the drawing "needs repair".
#   661 and 4203: box centre (3), max (3), min (3), half-diagonal      2570 and 4312: box centre
#   2530: box centre + a fixed offset per orientation                  2691 and 3457: F(centre)
#   3712: view origin on the sheet = view centre + scale * F(centre)[:2]; 3728: scale * F(centre)[2]
# F: the orientation's fixed map from model axes (solved exactly from the three parts; *Right is exact).
MODEL_FRAME = {
    "*Right": ((0.0, 0.0, 1.0), (0.0, -1.0, 0.0), (-1.0, 0.0, 0.0)),
    "*Isometric": ((-0.7071067811865462, -1.1564823173178715e-16, 0.7071067811865488),
                   (0.40820405591135517, -0.81654081188575, 0.4082040559113538),
                   (-0.5773815451999839, -0.5772877120855426, -0.577381545199982))}
MODEL_BOX_AT = (661, 4203)
MODEL_CENTRE_AT = (2570, 4312)
MODEL_OFFSET_POINT = 2530
MODEL_FRAME_CENTRE_AT = (2691, 3457)
MODEL_ORIGIN, MODEL_ORIGIN_Z = 3712, 3728


def model_origin(orientation, model_box, centre, scale):
    """Where the part's model origin lands on the sheet for a model view centred at ``centre``."""
    (ax, ay, az), (bx, by, bz) = model_box
    c = ((ax + bx) / 2, (ay + by) / 2, (az + bz) / 2)
    f = [sum(m * v for m, v in zip(row, c)) for row in MODEL_FRAME[orientation]]
    return centre[0] + scale * f[0], centre[1] + scale * f[1]


def _model_extents(data, orientation, c, top, bottom, half, scale, centre):
    old_c = struct.unpack_from("<3d", data, MODEL_BOX_AT[0])
    old_p = struct.unpack_from("<3d", data, MODEL_OFFSET_POINT)
    for at in MODEL_BOX_AT:
        struct.pack_into("<10d", data, at, *c, *top, *bottom, half)
    for at in MODEL_CENTRE_AT:
        struct.pack_into("<3d", data, at, *c)
    struct.pack_into("<3d", data, MODEL_OFFSET_POINT, *(p - o + n for p, o, n in zip(old_p, old_c, c)))
    f = [sum(m * v for m, v in zip(row, c)) for row in MODEL_FRAME[orientation]]
    for at in MODEL_FRAME_CENTRE_AT:
        struct.pack_into("<3d", data, at, *f)
    struct.pack_into("<2d", data, MODEL_ORIGIN, centre[0] + scale * f[0], centre[1] + scale * f[1])
    struct.pack_into("<d", data, MODEL_ORIGIN_Z, scale * f[2])


def model_view_block(view_name, instance, ids, serial, centre, scale, geom_box, origin, orientation,
                     configuration="Default", when=None, margin=0.0042, model_box=None, part_stamp=None,
                     use_sheet_scale=True):
    """(bytes, sites) of a model view with a named orientation (measured: *Right and *Isometric).

    Same parameters and site symbols as projected_view_block; no parent view. SOLIDWORKS recomputes the
    view geometry from the model (drwcache-01c); whether it takes the direction from the orientation name
    or from the stored transforms is not yet tested for other names, so only measured orientations are allowed.
    """
    if orientation not in MODEL_TEMPLATES:
        raise ValueError("no SOLIDWORKS template for model view orientation %r" % orientation)
    template = (_Path(__file__).with_name("data") / MODEL_TEMPLATES[orientation]).read_bytes()
    cstrings = dict(PROJ_CSTRINGS, orientation=[MODEL_ORIENT_CSTRING[orientation]])
    return _view_block(template, MODEL_TAGS, MODEL_REFS, cstrings, view_name, instance, ids, serial, centre,
                       scale, geom_box, origin, configuration, when, margin, model_box, orientation, part_stamp,
                       use_sheet_scale)
