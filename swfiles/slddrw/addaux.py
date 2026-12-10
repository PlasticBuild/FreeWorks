# SPDX-License-Identifier: LGPL-2.1-or-later
"""Auxiliary, crop and broken-out views added to a native drawing (.slddrw) without SOLIDWORKS
(EXPERIMENTAL SCAFFOLD, off by default).

Method as for section views (addsection.py): SOLIDWORKS's own save of each edit (drw-witness-06 on the four
ladder parts) is measured into a template (tools/build_view_op_template.py), the part-dependent values are
learned across the four parts (tools/learn_section_values.py), and the edit is replayed on the target drawing
by viewop.py. Witnesses (drw-witness-06):
  W20 aux       Insert > Auxiliary View off a straight edge of Drawing View1, label A
  W21 aux_iso   the same off an edge that is angled on the sheet (isometric view)
  W22 crop      circle on Drawing View1, Crop View
  W23 brokenout circle on Drawing View1, Broken-out Section 3 mm deep
  W24 brokenout_right  the same on Drawing View3
NOT DONE YET: the templates (data/viewop_w2x.json) are built when the witness results arrive; until a drw-e2e
run shows SOLIDWORKS opening our saves 0/0, ENABLED stays False and every call refuses."""
import re
import struct
from pathlib import Path

from ..sldasm import container
from . import adddetail, addsection, caches, viewop
from .mfc import renumber

ENABLED = False                 # off by default (coordinator 12-04 14:36Z)
DATA = Path(__file__).with_name("data")
KINDS = {"aux": "viewop_w20.json", "aux_iso": "viewop_w21.json", "crop": "viewop_w22.json",
         "brokenout": "viewop_w23.json", "brokenout_right": "viewop_w24.json",
         # drw-witness-08b: crop to a circle / rectangle, break with vertical / horizontal lines
         "crop_circle": "viewop_w50.json", "crop_rect": "viewop_w51.json",
         "crop_jagged": "viewop_w54.json",      # drw-witness-08c: rectangle, jagged outline (Crop2 intensity 3)
         "break_v": "viewop_w52.json", "break_h": "viewop_w53.json"}
PARENTS = {"aux": "Drawing View1", "aux_iso": "Drawing View4", "crop": "Drawing View1",
           "brokenout": "Drawing View1", "brokenout_right": "Drawing View3",
           "crop_circle": "Drawing View1", "crop_rect": "Drawing View1", "crop_jagged": "Drawing View1",
           "break_v": "Drawing View1", "break_h": "Drawing View1"}


class AddAuxError(Exception):
    pass


def load_template(kind):
    if kind not in KINDS:
        raise AddAuxError("unknown view edit %r (one of %s)" % (kind, ", ".join(sorted(KINDS))))
    p = DATA / KINDS[kind]
    if not p.exists():
        raise AddAuxError("%s views are not measured yet (no %s)" % (kind, p.name))
    return viewop.load(p)


def names_for(tpl, raw, part_title):
    """Every name kind the template's strings use, for this drawing's part."""
    arch = container.parse(raw)
    d = arch.get("Contents/Definition")
    r = renumber.walk(d)
    ref = struct.unpack_from("<I", d, adddetail.notes_of(r)["next_feature_id"][0] + 4)[0]
    out = {"author": addsection.default_names(arch.get(caches.KEYWORDS), d, part_title, ref)["author"]}
    for s in ("Definition", "Header2"):
        for b in tpl.get(s, {}).get("blocks", ()):
            for _o, kind in b.get("strings", ()):
                if kind.startswith("pt:"):
                    out[kind] = kind[3:].replace("{p}", part_title)
                elif kind.startswith("pl:"):     # lower case (model entry names)
                    out[kind] = kind[3:].replace("{p}", part_title.lower())
    return out


# Break views (drw-witness-08b W52/W53, drwbrk-e2e-01). SOLIDWORKS keeps each break line's position as a
# fraction L of the model box's half size across the break (moBreakLine_c +197/+205); on open it recomputes the
# sheet positions (p = L * E), the broken outline and the cached edges from L, so a template replayed with
# another part's L draws the breaks in the wrong place (e2e-01 "-min" on RtBlock/MkPin/cylinder). The rules
# below write every position field from the host view and L; the edge cache (block s2 and the edge edits) is
# only kept when the host is the template's own part, otherwise SOLIDWORKS redraws it (e2e-01: 18/18 0/0).
BREAK_GAP = 0.01                 # sheet gap between the halves (document default, all witnesses)
BREAK_GEOM = ("moParametricPoint_c", "moEdgeRef_c", "moFR_c", "moAttachPointData_c", "suObArray")


def break_defaults(hv, vertical):
    """SOLIDWORKS's lines as the witness placed them: +-1/3 of the outline's half size over the view scale."""
    o = [hv["uc1+%d" % k] for k in (384, 392, 400, 408)]
    half = ((o[2] - o[0]) if vertical else (o[3] - o[1])) / hv["uc1+307"] / 2
    e = _break_extent(hv, vertical)
    return (-half / 3 / e, half / 3 / e)


def _break_extent(hv, vertical):
    b = [hv["uc1+%d" % k] for k in (416, 424, 432, 440)]
    return ((b[2] - b[0]) if vertical else (b[3] - b[1])) / 2


def break_template(tpl, hv, vertical, fractions=None):
    """The break template rewritten for the host view ``hv`` (addsection.host_vars) and line fractions."""
    import copy
    t = copy.deepcopy(tpl)
    d = t["Definition"]
    out = [hv["uc1+%d" % k] for k in (384, 392, 400, 408)]
    box = [hv["uc1+%d" % k] for k in (416, 424, 432, 440)]
    l1, l2 = fractions or break_defaults(hv, vertical)
    if not -1 < l1 < l2 < 1:
        raise AddAuxError("break lines must lie inside the view, in order (got %r, %r)" % (l1, l2))
    e = _break_extent(hv, vertical)
    ep = _break_extent(hv, not vertical)
    p1, p2 = l1 * e, l2 * e
    sh = ((p2 - p1) - BREAK_GAP) / 2           # each side of the outline moves in by this much
    ax = 0 if vertical else 1
    out2, box2 = list(out), list(box)
    out2[ax] += sh; out2[ax + 2] -= sh; box2[ax] += sh; box2[ax + 2] -= sh
    tail = [x for x in d["edits"] if x.get("note") == "tail"]
    own = next(x for x in tail if x["rel_end"] == 290)
    own_box = struct.unpack("<4d", bytes.fromhex(own["value"]))
    same = all(abs(a - b) < 1e-12 for a, b in zip(own_box, box)) and fractions is None
    if not same:                                # SOLIDWORKS redraws the edges (e2e-01 "-min")
        d["blocks"] = [b for b in d["blocks"] if b["name"] != "s2"]
        d["edits"] = [x for x in d["edits"] if x["obj"][0] not in BREAK_GEOM
                      and x["obj"][:2] != ["moCStringHandle_c", -1]
                      and not (x["obj"][0] == "moNodeName_c" and x["op"] == "add")]
        t["Header2"]["edits"] = [x for x in t["Header2"]["edits"] if x["obj"][:2] != ["moCStringHandle_c", -1]]

    def put(buf, at, v):
        if abs(struct.unpack_from("<d", buf, at)[0] - v) > 1e-12:    # keep SOLIDWORKS's own bits when equal
            struct.pack_into("<d", buf, at, v)

    s1 = next(b for b in d["blocks"] if b["name"] == "s1")
    blk = bytearray(bytes.fromhex(s1["block"]))
    # offsets in the block (the object's +197 is the block's 180): L1 L2, the two break points (x, y, z), then
    # the four line ends (x, y, z) at +p1 / +p2 across the model's other half size
    put(blk, 180, l1); put(blk, 188, l2)
    put(blk, 196 + 8 * ax, p1); put(blk, 220 + 8 * ax, p2)
    for i, (p, sgn) in enumerate(((p1, 1), (p1, -1), (p2, 1), (p2, -1))):
        put(blk, 245 + 24 * i + 8 * ax, p)
        put(blk, 245 + 24 * i + 8 * (1 - ax), sgn * ep)
    s1["block"] = blk.hex()
    edits = []
    for x in d["edits"]:
        if x.get("note") != "tail":
            edits.append(x); continue
        r = x["rel_end"]
        if r == 290:
            x = dict(x, value=struct.pack("<4d", *box).hex())
        elif r == 350:
            v = bytearray(bytes.fromhex(x["value"]))
            put(v, 4 + 8 * ax, sh); put(v, 28 + 8 * ax, -sh)
            x = dict(x, value=v.hex())
        elif x.get("len", 0) and x["len"] < 8 and 618 <= r <= 681:
            continue                            # the outline/box doubles, written whole below
        edits.append(x)
    for i in (ax, ax + 2):                      # host tail: outline at end-681.., model box at end-649..
        for base, vals, olds in ((681, out2, out), (649, box2, box)):
            if abs(vals[i] - olds[i]) > 1e-12:
                edits.append({"obj": ["moUnitComponent_c", 0, 1, 0, 2], "op": "set", "rel_end": base - 8 * i,
                              "len": 8, "value": struct.pack("<d", vals[i]).hex(), "note": "tail"})
    d["edits"] = edits
    return t


# Crop views (drw-witness-08c W50 circle / W51 rectangle; template part RtBlock, whose layout 3 of 4 parts share).
# The crop is a moDetailCircle_c (centre and a point on the shape) with a copy of the view's unit component
# (value_rules), a sketch of the shape, and the view's own unit component losing its cached data (+83 up to its
# last 300 bytes becomes 4 bytes and a stamp). SOLIDWORKS puts the circle's sketch point at 17 degrees.
CROP_POINT_ANGLE = 0.29670597283903605
CROP_PLACES = {"crop_circle": {"dc": "s1", "centre": 490, "point": 514, "view": 896, "box": 1078, "box2": 1187},
               "crop_rect": {"dc": "s2", "centre": 526, "point": 550, "view": 932, "box": 1114, "box2": 1223},
               "crop_jagged": {"dc": "s2", "centre": 526, "point": 550, "view": 950, "box": 2813, "box2": 2922,
                               "ghost": 1363, "knots": 1600, "cps": 1684}}
# the copied unit component's model box (host uc1+630..702, ten doubles), its first three again at "box2" and,
# negated, at +100 (template-part values that only matched by chance are not learned rules)
CROP_BOX = [("box", 8 * i, "uc1+%d" % (630 + 8 * i), 1) for i in range(10)] + \
    [("box2", 8 * i, "uc1+%d" % (630 + 8 * i), 1) for i in range(3)] + \
    [(None, 100 + 8 * i, "uc1+%d" % (630 + 8 * i), -1) for i in range(3)]
CROP_KEEP = (caches.VBLISTS, caches.DISPLAYLISTS)   # drwcrop-e2e-03: both kept = control 12/12; VBLists only: view empty
PART_ONLY = ("moEdgeRef_c",)   # per-save counters: the host's are kept


def jagged_spline(x0, y0, x1, y1):
    """A jagged crop's ghost outline (drw-witness-08c W54, all 4 parts): the closed (periodic) cubic B-spline
    through the rectangle's corners (x0, y0), (x1, y0), (x1, y1), its knots spaced by chord length (width,
    height, diagonal; period 1, from -1 to 2). Returns the 10 knots and the 6 control points (3, repeated)."""
    import math
    w, h = x1 - x0, y1 - y0
    tot = w + h + math.hypot(w, h)
    a, b = w / tot, h / tot
    t = [-1.0, -1 + a, -1 + a + b, 0.0, a, a + b, 1.0, 1 + a, 1 + a + b, 2.0]

    def basis(i, p, x):
        if p == 0:
            return 1.0 if t[i] <= x < t[i + 1] else 0.0
        u = 0.0 if t[i + p] == t[i] else (x - t[i]) / (t[i + p] - t[i]) * basis(i, p - 1, x)
        v = 0.0 if t[i + p + 1] == t[i + 1] else (t[i + p + 1] - x) / (t[i + p + 1] - t[i + 1]) * basis(i + 1, p - 1, x)
        return u + v
    m = []
    for x in (t[3], t[4], t[5]):
        row = [0.0, 0.0, 0.0]
        for i in range(6):
            row[i % 3] += basis(i, 3, x)
        m.append(row)

    def det(q):
        return (q[0][0] * (q[1][1] * q[2][2] - q[1][2] * q[2][1]) - q[0][1] * (q[1][0] * q[2][2] - q[1][2] * q[2][0])
                + q[0][2] * (q[1][0] * q[2][1] - q[1][1] * q[2][0]))
    pts = ((x0, y0), (x1, y0), (x1, y1))
    dm = det(m)
    c = []
    for j in range(3):
        c.append(tuple(det([[pts[r][k] if col == j else m[r][col] for col in range(3)] for r in range(3)]) / dm
                       for k in range(2)))
    return t, c + c


def crop_defaults(hv, kind):
    o = [hv["uc1+%d" % k] for k in (384, 392, 400, 408)]
    cx, cy, w, h = (o[0] + o[2]) / 2, (o[1] + o[3]) / 2, o[2] - o[0], o[3] - o[1]
    if kind == "crop_circle":
        return (cx, cy, 0.35 * min(w, h))
    return (cx - 0.3 * w, cy - 0.3 * h, cx + 0.3 * w, cy + 0.3 * h)


def _portable(t):
    """Drop the edits that only hold on the template's own part (an edit some witness part lacks, per-save
    counters): SOLIDWORKS rebuilds them (drwbrk-e2e-01 "-min": 18/18 open 0/0)."""
    for st in (t["Definition"], t.get("Header2") or {}):
        st["edits"] = [x for x in st.get("edits", ()) if x["obj"][0] not in PART_ONLY
                       and not (x.get("vary") and None in x["vary"])]


def crop_template(tpl, hv, kind, shape=None):
    import copy
    import math
    t = copy.deepcopy(tpl)
    host = t.get("host") or {}
    same = shape is None and all(abs(hv[k] - v) < 1e-12 for k, v in host.items())
    if same:
        return t
    _portable(t)
    o = [hv["uc1+%d" % k] for k in (384, 392, 400, 408)]
    vc = ((o[0] + o[2]) / 2, (o[1] + o[3]) / 2)
    shape = tuple(shape or crop_defaults(hv, kind))
    if kind == "crop_circle":
        if len(shape) != 3 or shape[2] <= 0:
            raise AddAuxError("a crop circle is (centre x, centre y, radius)")
        cx, cy, rad = shape
        dc_pt = (cx + rad, cy)
        sk = {80: cx, 88: cy, 222: cx + rad * math.cos(CROP_POINT_ANGLE), 230: cy + rad * math.sin(CROP_POINT_ANGLE)}
    else:
        if len(shape) != 4 or not (shape[0] < shape[2] and shape[1] < shape[3]):
            raise AddAuxError("a crop rectangle is (x0, y0, x1, y1), lower left first")
        x0, y0, x1, y1 = shape
        cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
        dc_pt = (x1, cy)
        sk = {80: x0, 88: y0, 222: x1, 230: y1, 364: x0, 372: y1, 506: x1, 514: y0}
    pl = CROP_PLACES[kind]
    d = t["Definition"]
    b = next(x for x in d["blocks"] if x["name"] == pl["dc"])
    blk = bytearray(bytes.fromhex(b["block"]))
    put = [(pl["centre"], cx), (pl["centre"] + 8, cy), (pl["point"], dc_pt[0]), (pl["point"] + 8, dc_pt[1]),
           (pl["view"], vc[0]), (pl["view"] + 8, vc[1])]
    put += [((pl[base] if base else 0) + off, sgn * hv[key]) for base, off, key, sgn in CROP_BOX]
    if "ghost" in pl:                    # the jagged outline's ghost sketch: its start point and spline
        knots, cps = jagged_spline(x0, y0, x1, y1)
        put += [(pl["ghost"], x0), (pl["ghost"] + 8, y0)]
        put += [(pl["knots"] + 8 * i, k) for i, k in enumerate(knots)]
        put += [(pl["cps"] + 24 * i + 8 * j, cp[j]) for i, cp in enumerate(cps) for j in range(2)]
    for at, v in put:
        struct.pack_into("<d", blk, at, v)
    b["block"] = blk.hex()
    mine = {at for at, _v in put}
    vr = d.get("value_rules", {})
    if pl["dc"] in vr:
        vr[pl["dc"]] = [x for x in vr[pl["dc"]] if x[0] not in mine]
    out = []
    for x in d["edits"]:
        if x["obj"][0] == "sgSketch" and x["op"] == "body":
            v = bytearray(bytes.fromhex(x["value"]))
            for at, val in sk.items():
                struct.pack_into("<d", v, at, val)
            x = dict(x, value=v.hex())
        elif x["obj"][0] == "moLengthUserUnits_c" and x["op"] == "set":
            # the last sketch value shown in user units (inches; all 4 parts): a circle's radius to 2 decimals,
            # a rectangle's lower edge y to 8
            v = round(rad / 0.0254, 2) if kind == "crop_circle" else round(y0 / 0.0254, 8)
            x = dict(x, value=struct.pack("<d", v).hex())
        elif x["obj"][0] == "uoSketch" and x["op"] == "set" and x.get("rel") == 5:
            x = dict(x, value=struct.pack("<2d", *vc).hex())
        elif x["obj"][:2] == ["moUnitComponent_c", 0] and x["op"] == "body":
            nb = bytes.fromhex(x["value"])
            x = {"obj": x["obj"], "op": "splice", "rel": 83, "keep_end": len(nb) - 91, "value": nb[83:91].hex(),
                 "note": "the view's cached data goes"}
        out.append(x)
    d["edits"] = out
    return t


def add_view_op(raw, kind, part_title, parent_name=None, sheet=None, model_file=None, template=None, force=False,
                breaks=None, shape=None):
    """Bytes of ``raw`` with SOLIDWORKS's ``kind`` edit replayed (see module doc). ``breaks`` (break views
    only): the two lines as fractions (-1..1) of the model's half size across the break, left/bottom first.
    ``shape`` (crop views only, sheet metres): (cx, cy, r) for crop_circle, (x0, y0, x1, y1) for crop_rect and
    crop_jagged."""
    if not (ENABLED or force):
        raise AddAuxError("adding %s views natively is not enabled yet" % kind)
    tpl = template or load_template(kind)
    parent_name = parent_name or PARENTS.get(kind)
    if parent_name != PARENTS.get(kind):
        raise AddAuxError("only %s is measured for %s views" % (PARENTS.get(kind), kind))
    names = names_for(tpl, raw, part_title)
    arch = container.parse(raw)
    d = arch.get("Contents/Definition")
    r = renumber.walk(d)
    if kind in ("aux", "aux_iso"):
        # the template adds the view's model entries (count, then CString/u32/edge reference each) to a model
        # with none; a drawing whose model already has entries would get a second count
        at = [o for k, o, _ow in r.notes if k == "model_entries"]
        if len(at) != 1 or struct.unpack_from("<I", d, at[0])[0] != 0:
            raise AddAuxError("this drawing's model already has edge entries (not measured)")
    _par, lo, hi, _vs = adddetail.parent_info(r, d, parent_name)
    hv = addsection.host_vars(r, d, lo, hi) if tpl["Definition"].get("value_rules") else None
    if kind in ("break_v", "break_h"):
        tpl = break_template(tpl, addsection.host_vars(r, d, lo, hi), kind == "break_v", breaks)
    elif kind in CROP_PLACES:
        tpl = crop_template(tpl, hv, kind, shape)
    try:
        ref, repl = viewop.apply(raw, tpl, names, hv)
    except viewop.ViewOpError as e:
        raise AddAuxError(str(e))
    if tpl.get("new_views"):
        kw = arch.get(caches.KEYWORDS)
        body = kw[1:].decode("utf-8")
        if sheet is None:
            sheets = re.findall(r'<Sheet id="[^"]*" Name="([^"]*)"', body)
            if len(sheets) != 1:
                raise AddAuxError("name the sheet (found %d)" % len(sheets))
            sheet = sheets[0]
        if model_file is None:
            files = [f for f in re.findall(r'<View [^>]*>([^<]*)</View>', body)
                     if f.lower().startswith(part_title.lower() + ".")]
            if not files:
                raise AddAuxError("no view of %s in this drawing names its part file" % part_title)
            model_file = files[0]
        kwid = tpl.get("keywords_ids")
        if not kwid:
            raise AddAuxError("the template has no KeyWords ids yet")
        # the names SOLIDWORKS gave the new features are the ones the new Definition holds and the old one
        # did not (Plane10, Sketch10, Detail Folder6, View Arrow2 in a drawing that had up to Plane9 ...)
        fresh = _new_names(d, repl["Contents/Definition"])
        nm = lambda kind, i, dflt: fresh.get(kind, [])[i] if i < len(fresh.get(kind, [])) else dflt  # noqa: E731
        ids = {"reference": ref + kwid["reference"],
               "detail_folder": (ref + kwid["detail_folder"][0], nm("Detail Folder", 0, kwid["detail_folder"][1])),
               "planes": [(ref + n, nm("Plane", i, x)) for i, (n, x) in enumerate(kwid["planes"])],
               "sketches": [(ref + n, nm("Sketch", i, x)) for i, (n, x) in enumerate(kwid["sketches"])],
               "features": [(ref + n, nm(t, i, x), t) for i, (n, x, t) in enumerate(kwid.get("features", ()))],
               "note": kwid.get("note")}
        for title in tpl["new_views"]:
            repl[caches.KEYWORDS] = caches.keywords_add_view(repl.get(caches.KEYWORDS, kw), sheet, title, model_file,
                                                             "Default", tpl.get("instance", "{p}-1").replace("{p}", part_title),
                                                             part_title, ids)
            info = arch.get(caches.INFO)
            if info is not None:
                rows = [row for row in caches.info_views(info)
                        if re.split(r"[\\/]", row[2])[-1].lower().startswith(part_title.lower() + ".")]
                if rows:
                    repl[caches.INFO] = caches.info_add_view(repl.get(caches.INFO, info), "Default", rows[0][2],
                                                             title, sheet)
    # a crop clears the cropped view's own cached geometry; SOLIDWORKS's save keeps VBLists as they were and
    # draws the view from them (drwcrop-e2e-01: with VBLists dropped, View1 opened 0/0 but showed nothing)
    out = caches.added_view_payload(raw, repl, keep=CROP_KEEP if kind in CROP_PLACES else ())
    streams = {n.format(ref + dl): bytes.fromhex(b) for n, dl, b in tpl.get("view_streams", ())}
    return container.add_streams(out, streams) if streams else out


def _new_names(old, new):
    """{kind: [names, by number]} of feature names (UTF-16 in the stream) the new Definition has and the old
    one has not, for kinds Plane, Sketch, Detail Folder and View Arrow."""
    out = {}
    for kind in ("Plane", "Sketch", "Detail Folder", "View Arrow"):
        pat = re.escape(kind.encode("utf-16-le")) + rb"((?:[0-9]\x00)+)"
        seen = lambda d: {int(m.group(1).decode("utf-16-le")) for m in re.finditer(pat, d)}  # noqa: E731
        out[kind] = ["%s%d" % (kind, n) for n in sorted(seen(new) - seen(old))]
    return out


# ---- FreeCAD side (fcbridge calls this; no FreeCAD import) ----

def aux_spec(parent, obj, others):
    """(spec, None) when TechDraw view ``obj`` can be stored as one of the measured edits, else (None, reason).
    TechDraw has no auxiliary, crop or broken-out view class; this scaffold accepts nothing until the witness
    results say which TechDraw views map to which SOLIDWORKS edit."""
    return None, "auxiliary, crop and broken-out views are not measured yet"
