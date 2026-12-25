# SPDX-License-Identifier: LGPL-2.1-or-later
"""A detail view added to a native drawing (.slddrw) without SOLIDWORKS (EXPERIMENTAL, off by default).

SOLIDWORKS's own save of Insert > Detail View (drw-witness-05 W12) adds, to the Definition archive:
  - seven log entries (Detail Folder, Detail Circle, Plane, Sketch, Drawing View, Plane, Sketch) before the
    next-feature-id field;
  - the detail circle (moDetailCircle_c with its name, letter and handle) as the last feature of the parent
    view, and the circle itself as entities of the parent view's sketch;
  - the detail view (moDetailView: its label note, reference to the part, planes and sketches) as the last
    feature of the sheet;
and bumps a few counters (feature and view counts, the view serial, the sheet and parent component
counters, the part's view count). Header2 gets the same log entries; KeyWords and the document properties
list the view.

The blocks are SOLIDWORKS's own bytes (data/detail_w12.json, built by tools/build_detail_template.py from the
witness pair with the detail view's automatic center marks removed: drwdetail-01 showed SOLIDWORKS opens
such a drawing 0/0 and does not add them back). Their references to the drawing are resolved by role, their
feature ids and names are renumbered for the target drawing.

The detail's geometry (circle in the parent's sketch and circle block, the view's place, scale, outline and the
model fields) is written from the drawing by the rules in the template's "fields" (tools/learn_detail_fields.py,
8 SOLIDWORKS saves).
OFF: SOLIDWORKS opened all 15 of our detail saves without an error (drw-e2e-13 / drw-e2e-14), but every parent view had the
scale 1:1 there. Drawings SOLIDWORKS saved with other scales show what this gets wrong: a detail's scale is stored as it is,
not relative to its parent, and the circle in metres of the model from the view's middle, not in sheet metres. The rules
have to be learnt again from parents at other scales, and seen to open, before this may be on."""
import json
import math
import re
import struct
from pathlib import Path

from ..sldasm import container
from . import addview, caches, delview
from .mfc import insert, renumber

ENABLED = False                 # wrong size and circle for a parent view that isn't 1:1, see above
DEFINITION = "Contents/Definition"
HEADER2 = "Header2"
TEMPLATE = Path(__file__).with_name("data") / "detail_w12.json"


class AddDetailError(Exception):
    pass


def objs(r):
    return sorted((o, c, oi) for oi, (c, o) in r.objects.items())


def notes_of(r):
    out = {}
    for k, o, _ow in r.notes:
        out.setdefault(k, []).append(o)
    return out


def parent_info(r, data, name):
    vs = addview.views(r, data)
    match = [oi for oi, n, _c in vs if n == name]
    if len(match) != 1:
        raise AddDetailError("view %r not found" % name)
    par = match[0]
    nxt = [oi for oi, _n, _c in vs if r.objects[oi][1] > r.objects[par][1]]
    hi = min((r.objects[oi][1] for oi in nxt), default=r.ends[par])
    return par, r.objects[par][1], hi, vs


def _in(r, cls, lo, hi):
    return [oi for x, c, oi in objs(r) if c == cls and lo <= x < hi]


def host_roles(r, data, part_title, parent):
    """{role: object index} of the drawing objects the detail blocks refer to."""
    h = addview._host_symbols(r, data, part_title, parent)
    lo = r.objects[parent][1]
    roles = {"parent_view": parent, "ext_part": h["obj:ext_part"], "doc_path_handle": h["obj:doc_path_handle"],
             "doc_title_handle": h["obj:doc_title_handle"], "part_title_handle": h["obj:part_title_handle"],
             "part_path_handle": h["obj:part_path_handle"]}
    drawing = [oi for oi, (c, _o) in r.objects.items() if c == "moDrawing_c"]
    if len(drawing) != 1:
        raise AddDetailError("expected one drawing object")
    roles["drawing"] = drawing[0]
    sk = [oi for x, c, oi in objs(r) if c == "sgSketch" and x > lo]
    roles["parent_sketch"] = sk[0]
    return roles


def default_names(kwords, definition, part_title, ref, view_letter="A", scale_text=None):
    body = kwords[1:].decode("utf-8")
    text = definition.decode("latin-1")

    def nxt(prefix, src=body):
        nums = [int(m.group(1)) for m in re.finditer(r'Name="%s(\d+)"' % re.escape(prefix), src)]
        return max(nums, default=0) + 1

    def nxt_def(prefix):
        pat = "".join(c + "\x00" for c in prefix) + r"((?:\d\x00)+)"
        nums = [int(m.group(1).replace("\x00", "")) for m in re.finditer(pat, text)]
        return max(nums, default=0) + 1
    p, s = nxt("Plane"), nxt("Sketch")
    names = {"detail_folder": "Detail Folder%d" % nxt("Detail Folder"),
             "circle": "Detail Circle%d" % nxt("Detail Circle"),
             "plane1": "Plane%d" % p, "plane2": "Plane%d" % (p + 1),
             "sketch1": "Sketch%d" % s, "sketch2": "Sketch%d" % (s + 1),
             "view": "Drawing View%d" % nxt_def("Drawing View"),
             "item": "DetailItem%d" % nxt_def("DetailItem"),
             "instance": addview.next_instance(definition, part_title),
             "letter": view_letter}
    if scale_text:
        names["scale"] = scale_text
    return names


def _cstring(text):
    raw = text.encode("utf-16le")
    return b"\xff\xfe\xff" + bytes([len(text)]) + raw


def _patch(block, ids, strings, names, ref):
    """(block bytes with ids and names for this drawing, offset map old -> new)."""
    blk = bytearray(block)
    for o, delta in ids:
        struct.pack_into("<I", blk, o, ref + delta)
    moves = []                          # (old offset, size change)
    for o, kind in sorted(strings, reverse=True):
        if kind not in names:
            continue
        old = 4 + 2 * blk[o + 3]
        new = _cstring(names[kind])
        blk[o:o + old] = new
        if len(new) != old:
            moves.append((o, len(new) - old))

    def shift(x):
        return x + sum(d for o, d in moves if x > o)
    return bytes(blk), shift


def _shift_sites(sites, own, shifts):
    """Sites with offsets (and the @offsets in their symbols) moved by the string changes."""
    out = []
    for o, sym in sites:
        m = re.match(r"(obj|u32):(self|ins:(s\d+))@(\d+)$", sym)
        if m:
            sh = shifts[own] if m.group(2) == "self" else shifts[m.group(3)]
            sym = "%s:%s@%d" % (m.group(1), m.group(2), sh(int(m.group(4))))
        out.append((shifts[own](o), sym))
    return out


RIM_ANGLE = math.radians(17.0)     # SOLIDWORKS stores the circle's rim point at 17 degrees (drw-witness-05)


def _marks(r, data, lo, hi):
    return sum(struct.unpack_from("<I", data, o)[0] & 0xffff for k, o, _w in r.notes if k == "cmark_count" and lo <= o < hi)


def field_values(geom, margin, box, parent_scale):
    """The doubles of the detail blocks that follow from the detail's geometry (tools/learn_detail_fields.py)."""
    cx, cy, r = geom["circle"]; dx, dy = geom["centre"]; sc = float(geom["scale"])
    ox, oy = dx - sc * cx, dy - sc * cy
    b = 1.2 * sc * r; a = b + margin
    (c0, c1, c2), (M0, M1, M2), (m0, m1, m2) = box
    return {"cx": cx, "cy": cy, "cy+r": cy + r, "dx": dx, "dy": dy, "ox": ox, "oy": oy, "-ox/s": -ox / sc,
            "-oy/s": -oy / sc, "1/s": 1 / sc, "s": sc,
            "out_x0": dx - a, "out_y0": dy - a, "out_x1": dx + a, "out_y1": dy + a,
            "box_x0": dx - b, "box_y0": dy - b, "box_x1": dx + b, "box_y1": dy + b,
            "ox-s*c0": ox - sc * c0, "oy-s*c1": oy - sc * c1, "-s*c2": -sc * c2,
            "ox+s*(m0-c0)": ox + sc * (m0 - c0), "oy+s*(m1-c1)": oy + sc * (m1 - c1),
            "ox+s*(M0-c0)": ox + sc * (M0 - c0), "oy+s*(M1-c1)": oy + sc * (M1 - c1),
            "margin_x": sc * 0.0375 * (M0 - m0) / parent_scale, "margin_y": sc * 0.0375 * (M1 - m1) / parent_scale,
            "c2": c2, "-c2": -c2, "c0": c0, "c1": c1}


# The circle block's rim point (x, y at +353 / +361 of the F-RtBlock template's circle block). SOLIDWORKS keeps the
# point the circle was dragged to (W12: straight up, cx / cy + r on all 4 parts; W13: to the right) and ignores it
# on open (drwdetail-02), so the learner found no single rule; FreeWorks' own reader takes the radius from it.
RIM_FIELDS = (("s1", 353, "cx"), ("s1", 361, "cy+r"))


def apply_fields(blocks, fields, host, fe, parent_objs, objs, values, marks):
    """Blocks (normalized layout, before names) with the drawing-dependent fields written."""
    out = {k: bytearray(v) for k, v in blocks.items()}
    for name, j, cls, k, rel, n in fields.get("copy", ()):
        pb = [b for c, b in parent_objs if c == cls]
        if k >= len(pb):
            raise AddDetailError("the parent view has no %s #%d to copy" % (cls, k + 1))
        at = objs[name][j][0] + rel
        out[name][at:at + n] = host[pb[k] + rel:pb[k] + rel + n]
    for name, i, d in fields.get("tail", ()):
        out[name][i:i + 8] = host[fe + d:fe + d + 8]
    for name, i, key, k0 in fields.get("value", ()):
        struct.pack_into("<d", out[name], i, values[key] + k0)
    for name, i, a, b in fields.get("marks", ()):
        out[name][i] = a + b * marks
    if fields.get("value"):
        for name, i, key in RIM_FIELDS:
            struct.pack_into("<d", out[name], i, values[key])
    return {k: bytes(v) for k, v in out.items()}


def _body_start(data, at):
    if data[at:at + 2] == b"\xff\xff":
        return at + 6 + struct.unpack_from("<H", data, at + 4)[0]
    return at + 2


def load_template(path=None):
    return json.load(open(path or TEMPLATE))


def doc_stamp_at(data, at):
    """Offset of the drawing's save stamp in its own title handle (the moCStringHandle_c at ``at``): 21 bytes after
    the end of the title text. The witnesses' drawings are titled "BASE", where that is +35; a drawing titled
    "Draw1" or "Bracket-assembly" keeps it further on (SOLIDWORKS's own W70-W78 saves of a 29-letter title)."""
    p = at + 2 if data[at:at + 2] != b"\xff\xff" else at + 6 + struct.unpack_from("<H", data, at + 4)[0]
    if data[p:p + 3] != b"\xff\xfe\xff" or data[p + 3] == 0xff:
        raise AddDetailError("the drawing's title is not where it was measured")
    return p + 4 + 2 * data[p + 3] + 21


def definition_add_detail(definition, parent_name, part_title, kwords, tpl, names=None, geom=None, parent_scale=None):
    """(new Definition, ids, names)."""
    try:
        r = renumber.walk(definition)
    except Exception as e:
        raise AddDetailError("drawing layout not supported yet (%s)" % e)
    from .addnote import unchecked_layout
    why = unchecked_layout(r)
    if why:
        raise AddDetailError("detail views are not added yet on drawings with %s" % why)
    # drwsectid-e2e-03/04, drwdetmgr-e2e-01: SOLIDWORKS refuses (0x200000) a native detail view added to a drawing that
    # already holds a broken-out section view (its embedded part model); not measured yet
    if any(c == "moBreakoutSectionPart_c" for c, _o in r.objects.values()):
        raise AddDetailError("detail views are not added yet on drawings with broken-out views")
    notes = notes_of(r)
    if len(notes.get("sheet_count", ())) != 1:
        raise AddDetailError("only single-sheet drawings are measured")
    par, lo, hi, vs = parent_info(r, definition, parent_name)
    roles = host_roles(r, definition, part_title, par)
    nf = notes["next_feature_id"][0]
    ref = struct.unpack_from("<I", definition, nf + 4)[0]
    names = dict(names or default_names(kwords, definition, part_title, ref))
    fe = [o for k, o, ow in r.notes if k == "view_features_end" and ow == par]
    fc = [o for k, o, ow in r.notes if k == "view_feature_count" and ow == par]
    se = [o for k, o, _ow in r.notes if k == "sheet_features_end"]
    if len(fe) != 1 or len(fc) != 1 or len(se) != 1:
        raise AddDetailError("the parent view's features are not where they were measured")
    where = {"next_feature_id": nf, "parent_features_end": fe[0], "sheet_features_end": se[0]}
    inserts = []
    raw_blocks = {b["name"]: bytes.fromhex(b["block"]) for b in tpl["blocks"]}
    if geom is not None and tpl.get("fields"):
        if not parent_scale:
            raise AddDetailError("the parent view's scale is needed")
        margin = addview.host_margin(r, definition, vs)
        box = struct.unpack_from("<9d", definition, fe[0] + 467)
        box = (box[0:3], box[3:6], box[6:9])
        parent_objs = [(c, _body_start(definition, x)) for x, c, oi in objs(r) if lo <= x < hi]
        tobjs = {b["name"]: [(o + 2, sym[6:]) for o, sym in sorted(b["sites"]) if sym.startswith("class:")]
                 for b in tpl["blocks"]}
        values = field_values(geom, margin, box, parent_scale)
        raw_blocks = apply_fields(raw_blocks, tpl["fields"], definition, fe[0], parent_objs, tobjs, values,
                                  _marks(r, definition, lo, hi))
    patched = {k: _patch(v, b["ids"], b["strings"], names, ref) for b in tpl["blocks"] for k, v in [(b["name"], raw_blocks[b["name"]])]}
    shifts = {k: v[1] for k, v in patched.items()}
    for b in tpl["blocks"]:
        blk = patched[b["name"]][0]
        sites = _shift_sites(b["sites"], b["name"], shifts)
        host = {}
        out_sites = []
        for o, sym in sites:
            kind, _, rest = sym.partition(":")
            if rest.startswith("role:"):
                role = rest[5:]
                host["obj:" + role] = roles[role]
                sym = "%s:%s" % (kind, role)
            out_sites.append((o, sym))
        inserts.append(dict(name=b["name"], offset=where[b["where"]], block=blk, sites=out_sites, host=host))
    e = tpl["edits"]
    edits = []

    def add(off, size, delta):
        fmt = "<I" if size == 4 else "<H"
        edits.append((off, size, struct.pack(fmt, struct.unpack_from(fmt, definition, off)[0] + delta)))
    add(notes["list_count"][0], 2, e["list_count"])
    add(nf + 4, 4, e["next_feature_id"])
    add(notes["sheet_count"][0], 2, e["sheet_count"])
    add(notes["after_named_views"][0] + 13, 4, e["serial"])
    add(fc[0], 2, e["parent_feature_count"])
    tc = delview._title_count(r, definition, roles["part_title_handle"])
    add(tc, 4, e["part_view_count"])
    uc = [oi for x, c, oi in objs(r) if c == "moUnitComponent_c"]
    sheet_uc = [oi for oi in uc if r.objects[oi][1] < lo]
    par_uc = [oi for oi in uc if lo <= r.objects[oi][1] < hi]
    if not sheet_uc or not par_uc:
        raise AddDetailError("the sheet or parent component is not where it was measured")
    add(r.objects[sheet_uc[-1]][1] + 147, 4, e["sheet_component"])
    add(r.objects[par_uc[0]][1] + 147, 4, e["parent_component"])
    ob = objs(r)
    big = [ob[k][2] for k in range(len(ob) - 1) if ob[k][1] == "moLengthUserUnits_c" and ob[k + 1][0] - ob[k][0] > 3600]
    if len(big) != 1:
        raise AddDetailError("the units table is not where it was measured")
    add(r.objects[big[0]][1] + 3596, 4, e["units_count"])
    mgr = [oi for x, c, oi in ob if c == "moSketchBlockMgr_c"]
    if len(mgr) != 1:
        raise AddDetailError("expected one sketch block manager")
    add(r.objects[mgr[0]][1] + 189, 4, e["sketch_block_mgr"])
    add(doc_stamp_at(definition, r.objects[roles["doc_title_handle"]][1]), 4, e["doc_stamp"])
    units = [oi for x, c, oi in ob if c == "moLengthUserUnits_c"][0]
    edits.append((r.objects[units][1] + 73, 8, bytes.fromhex(e["units73"])))
    edits.append((fe[0] + 33, 8, bytes(8)))          # SOLIDWORKS clears a double in the parent's view tail
    # the circle as entities of the parent view's sketch, with its handle-list counts
    sk = roles["parent_sketch"]
    starts = [x[0] for x in ob]
    j = starts.index(r.objects[sk][1])
    sk_o, lst_o = ob[j][0], ob[j + 1][0]
    if ob[j + 1][1] != "suObList":
        raise AddDetailError("the parent view's sketch is not followed by its list")
    sketch = bytearray(bytes.fromhex(e["parent_sketch"]))
    if geom is not None:
        cx, cy, rad = geom["circle"]
        struct.pack_into("<2d", sketch, 80, cx, cy)
        struct.pack_into("<2d", sketch, 222, cx + rad * math.cos(RIM_ANGLE), cy + rad * math.sin(RIM_ANGLE))
    edits.append((sk_o + 2, lst_o - sk_o - 2, bytes(sketch)))
    for off, val in e["sketch_list_counts"]:
        edits.append((lst_o + off, 4, struct.pack("<I", val)))
    schemas = dict(addview.SCHEMAS); schemas.update(tpl.get("schemas", {}))
    out = _block_mgr_self(insert.rebuild(definition, r, inserts, edits, schemas))
    ids = {"reference": ref, "detail_folder": (ref + 2, names["detail_folder"]),
           "circle": (ref + 3, names["circle"]),
           "planes": [(ref + 4, names["plane1"]), (ref + 7, names["plane2"])],
           "sketches": [(ref + 5, names["sketch1"]), (ref + 8, names["sketch2"])]}
    return out, ids, names


def _block_mgr_self(data):
    """Every moSketchBlockMgr_c holds its own object index at body +165 (all 1,272 in SOLIDWORKS-saved drawings).
    The template's value is right only on hosts with the template host's object count: a detail added to a drawing
    with notes, captions or other views left the drawing's own manager pointing at its old index (detailmgrall050;
    the same 0x200000 refusal as the section writer's, drwsectid-e2e-02/03)."""
    r = renumber.walk(data)
    for m0, oi in sorted((r.objects[oi][1], oi) for _x, c, oi in objs(r) if c == "moSketchBlockMgr_c"):
        body = m0 + (6 + struct.unpack_from("<H", data, m0 + 4)[0] if data[m0:m0 + 2] == b"\xff\xff" else 2)
        if struct.unpack_from("<I", data, body + 165)[0] != oi:
            data = data[:body + 165] + struct.pack("<I", oi) + data[body + 169:]
    renumber.walk(data)
    return data


def header2_add_detail(header2, tpl, names, ref, title=None, views_before=None):
    r = renumber.walk_header2(header2)
    notes = notes_of(r)
    nf = notes["next_feature_id"][0]
    h = tpl["header2"]
    blk, sh = _patch(bytes.fromhex(h["block"]), h["ids"], h["strings"], names, ref)
    sites = _shift_sites(h["sites"], "h2", {"h2": sh})
    fmt = lambda off, size, d: (off, size, struct.pack("<I" if size == 4 else "<H",  # noqa: E731
                                                       struct.unpack_from("<I" if size == 4 else "<H", header2, off)[0] + d))
    edits = [fmt(notes["list_count"][0], 2, tpl["edits"]["h2_list_count"]),
             fmt(nf + 4, 4, tpl["edits"]["h2_next_feature_id"])]
    if title is not None:   # Header2's copy of the part's view count (W00 -> W12: 4 -> 5, as in the Definition)
        edits += addview.header2_title_count_edits(r, header2, title, views_before)
    out = insert.rebuild(header2, r, [dict(offset=nf, block=blk, sites=sites, host={})], edits, h.get("schemas"))
    renumber.walk_header2(out)
    return out


def detail_view_title(letter, scale_text):
    return "Detail View %s (%s)" % (letter, scale_text)


def add_detail(raw, parent_name, part_title, letter="A", scale_text=None, sheet=None, model_file=None,
               template=None, force=False, geom=None, parent_scale=None):
    """Bytes of the .slddrw ``raw`` with a detail view of ``parent_name`` (EXPERIMENTAL; see module doc)."""
    if not (ENABLED or force):
        raise AddDetailError("adding detail views natively is not enabled yet")
    tpl = template or load_template()
    arch = container.parse(raw)
    kw = arch.get(caches.KEYWORDS)
    d = arch.get(DEFINITION)
    r = renumber.walk(d)
    ref = struct.unpack_from("<I", d, notes_of(r)["next_feature_id"][0] + 4)[0]
    scale_text = scale_text or tpl["template_names"]["scale"]
    names = default_names(kw, d, part_title, ref, letter, scale_text)
    title, views_before = addview.part_view_count(d, part_title)
    definition, ids, names = definition_add_detail(d, parent_name, part_title, kw, tpl, names, geom, parent_scale)
    repl = {DEFINITION: definition, HEADER2: header2_add_detail(arch.get(HEADER2), tpl, names, ref, title, views_before)}
    body = kw[1:].decode("utf-8")
    if sheet is None:
        sheets = re.findall(r'<Sheet id="[^"]*" Name="([^"]*)"', body)
        if len(sheets) != 1:
            raise AddDetailError("name the sheet (found %d)" % len(sheets))
        sheet = sheets[0]
    if model_file is None:
        files = [f for f in re.findall(r'<View [^>]*>([^<]*)</View>', body)
                 if f.lower().startswith(part_title.lower() + ".")]
        if not files:
            raise AddDetailError("no view of %s in this drawing names its part file" % part_title)
        model_file = files[0]
    title = detail_view_title(letter, scale_text)
    kw2 = caches.keywords_add_view(kw, sheet, title, model_file, "Default", names["instance"], part_title, ids)
    kw2 = b"\x86" + caches._sorted_insert(kw2[1:].decode("utf-8"), "Feature", '<Feature id="%d" Name="%s" Type="Detail Circle"/>'
                                          % (ids["circle"][0], names["circle"]), str(ids["circle"][0])).encode("utf-8")
    repl[caches.KEYWORDS] = kw2
    info = arch.get(caches.INFO)
    if info is not None:
        rows = [row for row in caches.info_views(info)
                if re.split(r"[\\/]", row[2])[-1].lower().startswith(part_title.lower() + ".")]
        if rows:
            repl[caches.INFO] = caches.info_add_view(info, "Default", rows[0][2], title, sheet)
    return caches.added_view_payload(raw, repl)


def measure_host_edits(da, ra, db, rb, bmap, ha, hb, par, lo, hi, vs):
    """The host edits SOLIDWORKS made (A -> B), as deltas for definition_add_detail (template builder)."""
    inv = {v: k for k, v in bmap.items()}
    na, nb = notes_of(ra), notes_of(rb)
    u = lambda d, o, s=4: struct.unpack_from("<I" if s == 4 else "<H", d, o)[0]  # noqa: E731
    pb = inv[par]
    owner_note = lambda r, key, ow: [o for k, o, w in r.notes if k == key and w == ow][0]  # noqa: E731
    e = {"list_count": u(db, nb["list_count"][0], 2) - u(da, na["list_count"][0], 2),
         "next_feature_id": u(db, nb["next_feature_id"][0] + 4) - u(da, na["next_feature_id"][0] + 4),
         "sheet_count": u(db, nb["sheet_count"][0], 2) - u(da, na["sheet_count"][0], 2),
         "serial": u(db, nb["after_named_views"][0] + 13) - u(da, na["after_named_views"][0] + 13),
         "parent_feature_count": u(db, owner_note(rb, "view_feature_count", pb), 2)
         - u(da, owner_note(ra, "view_feature_count", par), 2)}
    title = [oi for oi, (c, _o) in ra.objects.items() if c == "moCStringHandle_c"]
    roles = None
    for oi in title:
        try:
            tc = delview._title_count(ra, da, oi)
        except Exception:
            continue
        if u(da, tc) == len(vs):
            roles = oi
    e["part_view_count"] = u(db, delview._title_count(rb, db, inv[roles])) - u(da, delview._title_count(ra, da, roles))
    oa = objs(ra)
    uc = [oi for x, c, oi in oa if c == "moUnitComponent_c"]
    s_uc = [oi for oi in uc if ra.objects[oi][1] < lo][-1]
    p_uc = [oi for oi in uc if lo <= ra.objects[oi][1] < hi][0]
    at = lambda oi, k: (ra.objects[oi][1] + k, rb.objects[inv[oi]][1] + k)  # noqa: E731
    for key, oi, k in (("sheet_component", s_uc, 147), ("parent_component", p_uc, 147)):
        a, b = at(oi, k); e[key] = u(db, b) - u(da, a)
    big = [oa[k][2] for k in range(len(oa) - 1) if oa[k][1] == "moLengthUserUnits_c" and oa[k + 1][0] - oa[k][0] > 3600][0]
    a, b = at(big, 3596); e["units_count"] = u(db, b) - u(da, a)
    mgr = [oi for x, c, oi in oa if c == "moSketchBlockMgr_c"][0]
    a, b = at(mgr, 189); e["sketch_block_mgr"] = u(db, b) - u(da, a)
    doc = [x for x in ra.ext if x[1] == 4][0][3]
    a, b = at(doc, 35); e["doc_stamp"] = u(db, b) - u(da, a)
    units = [oi for x, c, oi in oa if c == "moLengthUserUnits_c"][0]
    e["units73"] = db[rb.objects[inv[units]][1] + 73:rb.objects[inv[units]][1] + 81].hex()
    sk = [oi for x, c, oi in oa if c == "sgSketch" and x > lo][0]
    ob = objs(rb); starts = [x[0] for x in ob]; j = starts.index(rb.objects[inv[sk]][1])
    e["parent_sketch"] = db[ob[j][0] + 2:ob[j + 1][0]].hex()
    la = [x for x in oa if x[2] == sk + 1][0][0]; lb = ob[j + 1][0]
    e["sketch_list_counts"] = [(off, u(db, lb + off)) for off in (24, 32, 138) if u(db, lb + off) != u(da, la + off)]
    rha, rhb = renumber.walk_header2(ha), renumber.walk_header2(hb)
    nha, nhb = notes_of(rha), notes_of(rhb)
    e["h2_list_count"] = u(hb, nhb["list_count"][0], 2) - u(ha, nha["list_count"][0], 2)
    e["h2_next_feature_id"] = u(hb, nhb["next_feature_id"][0] + 4) - u(ha, nha["next_feature_id"][0] + 4)
    return {"edits": e}
