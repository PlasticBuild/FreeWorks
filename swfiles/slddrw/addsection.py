# SPDX-License-Identifier: LGPL-2.1-or-later
"""A section view added to a native drawing (.slddrw) without SOLIDWORKS (EXPERIMENTAL, off by default).

SOLIDWORKS's own save of Insert > Section View (drw-witness-05 W14, horizontal cut through Drawing View1) adds,
to the Definition archive:
  - sixteen log entries before the next-feature-id field;
  - the cut line (moDrSectionLine_c with its name, line handle and segment markers) as the last feature of the
    parent view, and the line itself as entities of the parent view's sketch;
  - the section view (moSectionAssemView: an embedded section-assembly document with its own header, planes,
    the part as a component, the cut feature with its sketch and 4 dimensions, then the label note, the view
    planes and sketches) as the last feature of the sheet;
and bumps the same counters as a detail view. Header2 gets the same log entries; KeyWords and the document
properties list the view.

Rules from SOLIDWORKS read-only checks (slddrw-050/arch/section-rules-1204.md, drwsect-01/02):
  - the direction comes from the cut line in the parent view; SOLIDWORKS rebuilds the section from it;
  - the embedded cut feature, view planes and label can stay as SOLIDWORKS wrote them for a horizontal cut;
  - the section's creation time is copied ~22 times and every copy must agree (any value works).
The blocks are SOLIDWORKS's own bytes (data/section_w14.json, tools/build_section_template.py). Their
references are resolved by role, feature ids and names renumbered for the target drawing; the template's time
is kept in every copy and written to the title block (Definition and Header2), so all copies agree.

Written from the target drawing (checked against all four drw-witness-05 parts, W14):
  - the cut line: horizontal through the parent view's box centre, 5 mm past the box on each side, its arrows
    2 mm in at 1:1 (scaled with the view), in the parent sketch, the line handle, the segment marker and the
    section's own copy;
  - the section view's model and sheet values (value_rules, tools/learn_section_values.py): the part's box
    and centre, the parent's scale and origin, the section placed under the parent at y 44.85 mm;
  - the author and the part's names in the section's model stamp (the shipped template holds no author);
  - counters: sketch block manager, parent sketch list, instance nodes, title block, the sheet's own sketch
    (count and the parent view's centre) and the name array's new section-assembly entry.

NOT DONE YET: vertical cuts (only the horizontal template is measured), the section label's position (written
as SOLIDWORKS placed it for RtPlate) and one plane value (-0.03 m for RtPlate/RtBlock, 0 for MkPin/cylinder).
Until a drw-e2e run shows SOLIDWORKS opening our saves 0/0, ENABLED stays False and add_section refuses."""
import json
import re
import struct
from pathlib import Path

from ..sldasm import container
from . import adddetail, addview, caches, delview
from .mfc import insert, renumber

ENABLED = False                 # drwsect-e2e-05 passed (4 parts, h and v), all with a parent at 1:1: see adddetail.ENABLED
DEFINITION = "Contents/Definition"
HEADER2 = "Header2"
TEMPLATE = Path(__file__).with_name("data") / "section_w14.json"


class AddSectionError(Exception):
    pass


def host_roles(r, data, part_title, parent):
    """{role: object index} of the drawing objects the section blocks refer to (adddetail's roles plus the
    parent view's reference chain and its first string handle)."""
    roles = adddetail.host_roles(r, data, part_title, parent)
    lo, hi = adddetail.parent_info(r, data, _view_name(r, data, parent))[1:3]
    inside = [(c, oi) for x, c, oi in adddetail.objs(r) if lo <= x < hi]
    chain = [oi for c, oi in inside if c == "moReferenceChain_c"]
    handle = [oi for c, oi in inside if c == "moCStringHandle_c"]
    if not chain or not handle:
        raise AddSectionError("the parent view's model reference is not where it was measured")
    roles["parent_chain"] = chain[0]
    roles["parent_chain_handle"] = handle[0]
    return roles


def _view_name(r, data, oi):
    for x, n, _c in addview.views(r, data):
        if x == oi:
            return n
    raise AddSectionError("view not found")


def default_names(kwords, definition, part_title, ref, letter="A"):
    names = adddetail.default_names(kwords, definition, part_title, ref, letter)
    body = kwords[1:].decode("utf-8")
    nums = [int(m.group(1)) for m in re.finditer(r'Name="Section Line(\d+)"', body)]
    names["section_line"] = "Section Line%d" % (max(nums, default=0) + 1)
    names.pop("circle", None)
    # the section view's own model stamp copies the drawing's author and the part's names
    m = re.search(rb"\xff\xfe\xff(.)", definition, re.S)
    n = m.group(1)[0] if m else 0
    names["author"] = definition[m.end():m.end() + 2 * n].decode("utf-16le") if m and n else ""
    names["part_title"] = part_title
    names["part_instance"] = part_title + "-1"
    return names


def host_box(r, definition, lo, hi):
    """(xmin, ymin, xmax, ymax) of the parent view on the sheet: its second unit component, +384."""
    uc = [o for o, c, _oi in adddetail.objs(r) if c == "moUnitComponent_c" and lo <= o < hi]
    if len(uc) < 2:
        raise AddSectionError("the parent view's box is not where it was measured")
    box = struct.unpack_from("<4d", definition, uc[1] + 384)
    if not (box[0] < box[2] and box[1] < box[3]):
        raise AddSectionError("the parent view's box is not where it was measured")
    return box


def host_inv_scale(r, definition, lo, hi):
    """1 / the parent view's scale: its first unit component, +124 (1.0 at 1:1, 0.2 at 5:1)."""
    uc = [o for o, c, _oi in adddetail.objs(r) if c == "moUnitComponent_c" and lo <= o < hi]
    v = struct.unpack_from("<d", definition, uc[0] + 124)[0] if uc else 0.0
    if not 1e-4 < v < 1e4:
        raise AddSectionError("the parent view's scale is not where it was measured")
    return v


SECTION_ORIGIN_Y = 0.04485     # where SOLIDWORKS put the witness's section view centre on the sheet (m)
SECTION_ORIGIN_X = 0.315       # ... and for a vertical cut (W15), level with the parent view
SECTION_BOX_MARGIN = 0.00594   # its outline margin past the cut body on the sheet (m)


def host_vars(r, definition, lo, hi):
    """Named values of the parent view that the section view copies or derives from (see value_rules)."""
    o = [x for x in adddetail.objs(r) if lo <= x[0] < hi]
    by = {}
    for off, c, _oi in o:
        by.setdefault(c, []).append(off)
    try:
        uc, dr, ab = by["moUnitComponent_c"][1], by["moDrawingRefPlnData_c"][0], by["moAbsoluteRefPlnData_c"][0]
    except (KeyError, IndexError):
        raise AddSectionError("the parent view's model data is not where it was measured")
    g = lambda b, k: struct.unpack_from("<d", definition, b + k)[0]  # noqa: E731
    v = {}
    k_ab = [i for i, x in enumerate(o) if x[0] == ab][0]
    if k_ab == 0 or o[k_ab - 1][1] != "moNodeName_c":
        raise AddSectionError("the parent view's plane name is not where it was measured")
    for k, key in ((38, "pl0"), (30, "pl1")):      # the model plane's display extents, at the end of its name
        v[key] = g(ab, -k)
    for k in list(range(283, 312, 8)) + list(range(384, 441, 8)) + list(range(630, 711, 8)):
        v["uc1+%d" % k] = g(uc, k)
    for k in (76, 84, 100):
        v["dr0+%d" % k] = g(dr, k)
    v["ab0+18"] = g(ab, 18)
    inv = v["dr0+100"]
    if not 1e-4 < inv < 1e4:
        raise AddSectionError("the parent view's scale is not where it was measured")
    s, hd, oy, m = 1 / inv, v["ab0+18"], SECTION_ORIGIN_Y, SECTION_BOX_MARGIN
    v.update({"inv": inv, "s": s, "hd": hd, "depth": 2 * hd, "oy": oy, "oy*inv": oy * inv, "hds": hd * s,
              "oy+hds": oy + hd * s, "oy-hds": oy - hd * s, "oy+hds+m": oy + hd * s + m, "oy-hds-m": oy - hd * s - m,
              "hd-0.05": hd - 0.05,
              # the label note under the section (SOLIDWORKS's own placement, fits all four witness parts)
              "label_y": oy - 1.2 * hd * s - 0.00175, "label_dy": 0.00244 - 0.2 * hd * s,
              # the cut's depth in the section view: the part's centre across the cut, on the sheet
              "cut_z": -v["uc1+638"] * s})
    # vertical cut (W15): the section sits right of the parent at x 315 mm, level with it
    bx = [v["uc1+%d" % k] for k in (384, 392, 400, 408)]
    bh = (bx[3] - bx[1]) / 2 - m                 # the part's half height on the sheet
    ox = SECTION_ORIGIN_X
    v.update({"bcy": (bx[1] + bx[3]) / 2, "ox": ox, "ox*inv": ox * inv, "ox+hds": ox + hd * s, "ox-hds": ox - hd * s,
              "ox+hds+m": ox + hd * s + m, "ox-hds-m": ox - hd * s - m, "hd-0.0809": hd - 0.0809,
              "vlabel_y": (bx[1] + bx[3]) / 2 - 1.2 * bh - 0.00175, "vlabel_dy": 0.00244 - 0.2 * bh})
    for k in ("bcy", "ox", "ox*inv", "ox+hds", "ox-hds", "ox+hds+m", "ox-hds-m", "hd-0.0809", "vlabel_y", "vlabel_dy"):
        v["-" + k] = -v[k]
    for k in list(v):
        v["-" + k] = -v[k]
    return v


def title_objects(r, data):
    """(part handle, time handle, list after it): the document title block that records each new view."""
    o = adddetail.objs(r) + [(len(data), "END", -1)]
    hits = [i for i in range(3, len(o) - 1) if o[i][1] == "moCStringHandle_c" and o[i + 1][1] == "suObList"
            and o[i - 1][1] == "moCStringHandle_c" and o[i - 2][1] == "moExtObject_c" and o[i - 3][1] == "moCStringHandle_c"
            and 1.4e9 < struct.unpack_from("<I", data, o[i][0] + 35)[0] < 2.2e9]
    if len(hits) != 1:
        raise AddSectionError("the drawing's title block is not where it was measured")
    i = hits[0]
    return (o[i - 3][0], o[i - 2][0]), (o[i][0], o[i + 1][0]), o[i + 1][0]


def title_edits(r, data, te, time, taken=()):
    """Edits of the title block: the view counters (+1 at end-36, +8 at end-4 of the part handle, +2 at +71 of
    the time handle), the creation time + 1 (+35, +109) and the list's +96 (1 after a section)."""
    (a0, a1), (t0, _t1), lst = title_objects(r, data)
    u = lambda off: struct.unpack_from("<I", data, off)[0]  # noqa: E731
    out = []
    for off, val in ((a1 - 36, u(a1 - 36) + te["a_end36"]), (a1 - 4, u(a1 - 4) + te["a_end4"]),
                     (t0 + 71, u(t0 + 71) + te["t71"]), (t0 + 35, time + 1), (t0 + 109, time + 1),
                     (lst + 96, te["l96"])):
        if off not in taken and val != u(off):
            out.append((off, 4, struct.pack("<I", val)))
    return out


def line_values(x1, y, x2, arrow=0.002):
    """The cut line's values as SOLIDWORKS stores them: x1 < x2 along the line, y across it (for a vertical
    cut x1/x2 are sheet y and y is sheet x)."""
    return {"x1": x1, "x2": x2, "y": y, "len": x2 - x1, "x1a": x1 + arrow, "x2a": x2 - arrow}


def _write_line(blk, sites, vals):
    blk = bytearray(blk)
    for o, kind in sites:
        struct.pack_into("<d", blk, o, vals[kind])
    return bytes(blk)


TEMPLATES = {"h": TEMPLATE, "v": TEMPLATE.with_name("section_w15.json")}


def load_template(path=None, direction="h"):
    """The horizontal (W14) or vertical (W15) cut template."""
    return json.load(open(path or TEMPLATES[direction]))


def title_is_measured(data, at):
    """slddrwsecttitle050: the title block fields (+35/+71/+109 of the drawing's title handle at ``at``) were measured
    on 4-letter titles ("BASE"); other titles keep them further on, so sections refuse those drawings until the
    fix (0.5.1 addsection.TITLE_ANY) is checked in SOLIDWORKS."""
    return data[at:at + 2] != b"\xff\xff" and data[at + 2:at + 6] == b"\xff\xfe\xff\x04"


def definition_add_section(definition, parent_name, part_title, kwords, tpl, names=None, line=None):
    """(new Definition, ref, names)."""
    try:
        r = renumber.walk(definition)
    except Exception as e:
        raise AddSectionError("drawing layout not supported yet (%s)" % e)
    from .addnote import unchecked_layout
    why = unchecked_layout(r)
    if why:
        raise AddSectionError("section views are not added yet on drawings with %s" % why)
    # drwsectid-e2e-03/04, drwdetmgr-e2e-01: SOLIDWORKS refuses (0x200000) a native section view added to a drawing that
    # already holds a broken-out section view (its embedded part model); not measured yet
    if any(c == "moBreakoutSectionPart_c" for c, _o in r.objects.values()):
        raise AddSectionError("section views are not added yet on drawings with broken-out views")
    notes = adddetail.notes_of(r)
    if len(notes.get("sheet_count", ())) != 1:
        raise AddSectionError("only single-sheet drawings are measured")
    par, lo, hi, vs = adddetail.parent_info(r, definition, parent_name)
    roles = host_roles(r, definition, part_title, par)
    if not title_is_measured(definition, r.objects[roles["doc_title_handle"]][1]):
        raise AddSectionError("the drawing's title block is not where it was measured")
    nf = notes["next_feature_id"][0]
    ref = struct.unpack_from("<I", definition, nf + 4)[0]
    # sectid37only050 (RC1 fallback): the template's fixed names are only written right when the drawing's next
    # feature id is the template's own (37); refuse elsewhere until sectconstids050's fix is checked in SOLIDWORKS
    if ref != tpl.get("ref", 37):
        raise AddSectionError("section views are not added natively yet on this drawing (it has been edited since "
                              "its view layout was measured)")
    names = dict(names or default_names(kwords, definition, part_title, ref))
    fe = [o for k, o, ow in r.notes if k == "view_features_end" and ow == par]
    fc = [o for k, o, ow in r.notes if k == "view_feature_count" and ow == par]
    se = [o for k, o, _ow in r.notes if k == "sheet_features_end"]
    if len(fe) != 1 or len(fc) != 1 or len(se) != 1:
        raise AddSectionError("the parent view's features are not where they were measured")
    ob0 = adddetail.objs(r); st0 = [x[0] for x in ob0]; j0 = st0.index(r.objects[roles["parent_sketch"]][1])
    where = {"next_feature_id": nf, "parent_features_end": fe[0], "sheet_features_end": se[0],
             "parent_sketch_end": ob0[j0 + 1][0]}
    cl = tpl.get("cut_line")
    vals = None
    if cl:
        if line is None:
            box = host_box(r, definition, lo, hi)
            if cl.get("direction", "h") == "h":
                line = (box[0] - cl["margin"], (box[1] + box[3]) / 2, box[2] + cl["margin"])
            else:
                line = (box[1] - cl["margin"], (box[0] + box[2]) / 2, box[3] + cl["margin"])
        # the arrows sit 2 mm in from the ends at 1:1, scaled with the view (0.4 mm at 5:1)
        vals = line_values(*line, arrow=cl.get("arrow", 0.002) * host_inv_scale(r, definition, lo, hi))
    raw_blocks = {b["name"]: bytes.fromhex(b["block"]) for b in tpl["blocks"]}
    if vals:
        raw_blocks = {k: _write_line(v, cl["blocks"].get(k, ()), vals) for k, v in raw_blocks.items()}
    if tpl.get("value_rules"):
        hv = host_vars(r, definition, lo, hi)
        raw_blocks = {k: _write_line(v, tpl["value_rules"].get(k, ()), hv) for k, v in raw_blocks.items()}
    if tpl.get("int_rules"):
        raw_blocks = _int_rules(r, raw_blocks, tpl, part_title)
    patched = {b["name"]: adddetail._patch(raw_blocks[b["name"]], b["ids"], b["strings"], names, ref)
               for b in tpl["blocks"]}
    shifts = {k: v[1] for k, v in patched.items()}
    inserts = []
    for b in tpl["blocks"]:
        blk = patched[b["name"]][0]
        host, out_sites = {}, []
        for o, sym in adddetail._shift_sites(b["sites"], b["name"], shifts):
            kind, _, rest = sym.partition(":")
            if rest.startswith("role:"):
                role = rest[5:]
                if role not in roles:
                    raise AddSectionError("the drawing has no %s for the section" % role)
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
    add(delview._title_count(r, definition, roles["part_title_handle"]), 4, e["part_view_count"])
    ob = adddetail.objs(r)
    uc = [oi for x, c, oi in ob if c == "moUnitComponent_c"]
    sheet_uc = [oi for oi in uc if r.objects[oi][1] < lo]
    par_uc = [oi for oi in uc if lo <= r.objects[oi][1] < hi]
    if not sheet_uc or not par_uc:
        raise AddSectionError("the sheet or parent component is not where it was measured")
    add(r.objects[sheet_uc[-1]][1] + 147, 4, e["sheet_component"])
    add(r.objects[par_uc[0]][1] + 147, 4, e["parent_component"])
    big = [ob[k][2] for k in range(len(ob) - 1) if ob[k][1] == "moLengthUserUnits_c" and ob[k + 1][0] - ob[k][0] > 3600]
    if len(big) != 1:
        raise AddSectionError("the units table is not where it was measured")
    add(r.objects[big[0]][1] + 3596, 4, e["units_count"])
    mgr = [oi for x, c, oi in ob if c == "moSketchBlockMgr_c"]
    if len(mgr) != 1:
        raise AddSectionError("expected one sketch block manager")
    if e.get("sketch_block_mgr"):
        add(r.objects[mgr[0]][1] + 189, 4, e["sketch_block_mgr"])
    m0 = r.objects[mgr[0]][1]
    m_body = m0 + (6 + struct.unpack_from("<H", definition, m0 + 4)[0] if definition[m0:m0 + 2] == b"\xff\xff" else 2)
    for k, dlt in e.get("sketch_block_mgr_body", ()):
        add(m_body + k, 4, dlt)
    # the drawing's title handle records the section's creation time + 1 twice (+35, +109); the inserted
    # blocks carry the template's time, so all ~22 copies agree (section-rules-1204.md, rule 3)
    if "title_edits" not in tpl:
        add(r.objects[roles["doc_title_handle"]][1] + 35, 4, e["doc_stamp"])
    units = [oi for x, c, oi in ob if c == "moLengthUserUnits_c"][0]
    edits.append((r.objects[units][1] + 73, 8, bytes.fromhex(e["units73"])))
    for off, raw in tpl.get("host_patches", ()):         # measured extra host fields (time copies etc.)
        role, rel = off
        edits.append((r.objects[roles[role]][1] + rel, len(bytes.fromhex(raw)), bytes.fromhex(raw)))
    sk = roles["parent_sketch"]
    starts = [x[0] for x in ob]
    j = starts.index(r.objects[sk][1])
    sk_o, lst_o = ob[j][0], ob[j + 1][0]
    if ob[j + 1][1] != "suObList":
        raise AddSectionError("the parent view's sketch is not followed by its list")
    sketch = bytes.fromhex(e["parent_sketch"])
    if vals:
        sketch = _write_line(sketch, cl["parent_sketch"], vals)
    edits.append((sk_o + 2, lst_o - sk_o - 2, sketch))
    for off, val in e["sketch_list_counts"]:
        edits.append((lst_o + off, 4, struct.pack("<I", val)))
    for off, dlt in e.get("sketch_list_deltas", ()):
        add(lst_o + off, 4, dlt)
    for off_n, c, _oi in ob:
        if c != "moNodeName_c" or definition[off_n + 2:off_n + 5] != b"\xff\xfe\xff":
            continue
        k = 6 + 2 * definition[off_n + 5]
        nm = definition[off_n + 6:off_n + k].decode("utf-16le", "replace")
        if nm.startswith(part_title + "-") and nm[len(part_title) + 1:].isdigit():
            dlt = e.get("instance_nodes", {}).get("1" if nm == part_title + "-1" else "*")
            if dlt:
                add(off_n + k + 413, 4, dlt)
    if "sheet_sketch" in e:
        uo = [x[0] for x in ob if x[1] == "uoSketch"]
        if not uo:
            raise AddSectionError("the sheet has no sketch")
        u0 = uo[-1] + (6 + struct.unpack_from("<H", definition, uo[-1] + 4)[0]
                       if definition[uo[-1]:uo[-1] + 2] == b"\xff\xff" else 2)
        add(u0, 4, e["sheet_sketch"]["count"])
        bx = host_box(r, definition, lo, hi)
        edits.append((u0 + 5, 16, struct.pack("<2d", (bx[0] + bx[2]) / 2, (bx[1] + bx[3]) / 2)))
        edits.append((u0 + 114, 1, bytes([definition[u0 + 114] | e["sheet_sketch"]["flag114"]])))
    if "name_array_entry" in e:
        arr = [k for k in range(len(ob)) if ob[k][1] == "suObArray"]
        if not arr:
            raise AddSectionError("the drawing has no name array")
        k = arr[-1]
        a0 = ob[k][0]; a1 = ob[k + 1][0] if k + 1 < len(ob) else len(definition)
        p = definition.find(b"\xff\xfe\xff", a0, a1)
        if p < 0:
            raise AddSectionError("the name array has no entries")
        add(p - 4, 4, e["name_array_count"])
        edits.append((p, 0, bytes.fromhex(e["name_array_entry"])))
    if "title_edits" in tpl:
        taken = {off for off, _n, _b in edits}
        edits += title_edits(r, definition, tpl["title_edits"]["Definition"], tpl["time"], taken)
    schemas = dict(addview.SCHEMAS); schemas.update(tpl.get("schemas", {}))
    out = insert.rebuild(definition, r, inserts, edits, schemas)
    out = _block_mgr_self(out)
    renumber.walk(out)
    return out, ref, names


def _block_mgr_self(data):
    """Every moSketchBlockMgr_c holds its own object index at body+165 (drwsect-e2e-04: our saves wrote the
    template's 581 on every part; SOLIDWORKS writes the manager's new index, 521 on MkPin/RtBlock, 581 on RtPlate,
    522 on the cylinder). A wrong value is what made SOLIDWORKS refuse sections on parts other than RtPlate (0x200000).
    sectmgrall050: the section's own manager (in the cut assembly block) too: its template value is right only on a
    drawing with the template host's object count (drwsectid-e2e-02: 4 real drawings refused, 0x200000)."""
    r = renumber.walk(data)
    mgr = sorted((r.objects[oi][1], oi) for _x, c, oi in adddetail.objs(r) if c == "moSketchBlockMgr_c")
    for m0, oi in mgr:
        body = m0 + (6 + struct.unpack_from("<H", data, m0 + 4)[0] if data[m0:m0 + 2] == b"\xff\xff" else 2)
        if struct.unpack_from("<I", data, body + 165)[0] != oi:
            data = data[:body + 165] + struct.pack("<I", oi) + data[body + 169:]
    return data


def _int_rules(r, raw_blocks, tpl, part_title):
    """Integer fields of the section's own objects that follow the host (drwsect-e2e-02: SOLIDWORKS refused
    every save but the template's own part until these were written):
      name_len2            a byte size that holds the part's name (UTF-16): +2 per character;
      count:<class>        a numbering that follows how many objects of that class the drawing has."""
    host = tpl["int_rules_host"]
    counts = {}
    for c, _o in r.objects.values():
        counts[c] = counts.get(c, 0) + 1
    out = {k: bytearray(v) for k, v in raw_blocks.items()}
    for name, off, size, kind, v in tpl["int_rules"]:
        if kind == "name_len2":
            nv = v + 2 * (len(part_title) - host["part_title_len"])
        elif kind.startswith("count:"):
            nv = v + counts.get(kind[6:], 0) - host[kind[6:]]
        else:
            raise AddSectionError("unknown integer rule %r" % kind)
        if not 0 <= nv < 1 << (8 * size):
            raise AddSectionError("integer rule %s out of range for this drawing" % kind)
        out[name][off:off + size] = nv.to_bytes(size, "little")
    return {k: bytes(v) for k, v in out.items()}


def section_outline(r, definition, lo, hi, direction):
    """The section view's outline on the sheet (xmin, ymin, xmax, ymax), as SOLIDWORKS stores it (W14/W15 truth
    on all four parts): under the parent (h) or right of it (v), the parent's extent along the cut, the part's
    depth plus the outline margin across it."""
    box = host_box(r, definition, lo, hi)
    hv = host_vars(r, definition, lo, hi)
    if direction == "h":
        return box[0], hv["oy-hds-m"], box[2], hv["oy+hds+m"]
    return hv["ox-hds-m"], box[1], hv["ox+hds+m"], box[3]


def grow_aggregates(data, outline, walk=None):
    """The sheet's extent in the title block's list (after its handle: centre x, y, 0, max x, y, 0, min x, y, 0,
    radius), grown to hold the new view's outline; Definition and Header2 both keep one. The box is the views'
    min/max; the circle is grown one corner at a time the way SOLIDWORKS does it (centre moved toward a corner
    outside it by half the overshoot, radius the mean): W00 -> W14 on all four ladder parts to 1e-5 m."""
    import math
    r = (walk or renumber.walk)(data)
    _a, _t, l0 = title_objects(r, data)
    i = l0 + 16
    cx, cy, z1, ax, ay, z2, nx, ny, z3, rad = struct.unpack_from("<10d", data, i)
    if z1 or z2 or z3 or not (nx < ax and ny < ay and rad > 0):
        raise AddSectionError("the sheet's extent is not where it was measured")
    corners = [(outline[0], outline[1]), (outline[2], outline[1]), (outline[0], outline[3]), (outline[2], outline[3])]
    for x, y in sorted(corners, key=lambda q: -math.hypot(q[0] - cx, q[1] - cy)):
        dist = math.hypot(x - cx, y - cy)
        if dist > rad:
            k = (dist - rad) / 2 / dist
            cx, cy, rad = cx + (x - cx) * k, cy + (y - cy) * k, (rad + dist) / 2
    nx, ny = min(nx, outline[0]), min(ny, outline[1])
    ax, ay = max(ax, outline[2]), max(ay, outline[3])
    out = bytearray(data)
    struct.pack_into("<10d", out, i, cx, cy, 0.0, ax, ay, 0.0, nx, ny, 0.0, rad)
    return bytes(out)


def header2_add_section(header2, tpl, names, ref):
    """adddetail.header2_add_detail plus the title block edits."""
    r = renumber.walk_header2(header2)
    notes = adddetail.notes_of(r)
    nf = notes["next_feature_id"][0]
    h = tpl["header2"]
    blk, sh = adddetail._patch(bytes.fromhex(h["block"]), h["ids"], h["strings"], names, ref)
    sites = adddetail._shift_sites(h["sites"], "h2", {"h2": sh})
    u = lambda off, size: struct.unpack_from("<I" if size == 4 else "<H", header2, off)[0]  # noqa: E731
    edits = [(notes["list_count"][0], 2, struct.pack("<H", u(notes["list_count"][0], 2) + tpl["edits"]["h2_list_count"])),
             (nf + 4, 4, struct.pack("<I", u(nf + 4, 4) + tpl["edits"]["h2_next_feature_id"]))]
    if "title_edits" in tpl:
        edits += title_edits(r, header2, tpl["title_edits"]["Header2"], tpl["time"], {o for o, _n, _b in edits})
    out = insert.rebuild(header2, r, [dict(offset=nf, block=blk, sites=sites, host={})], edits, h.get("schemas"))
    renumber.walk_header2(out)
    return out


def add_section(raw, parent_name, part_title, letter="A", sheet=None, model_file=None, template=None, force=False,
                line=None, direction="h"):
    """Bytes of the .slddrw ``raw`` with a section view of ``parent_name`` (EXPERIMENTAL; see module doc)."""
    if not (ENABLED or force):
        raise AddSectionError("adding section views natively is not enabled yet")
    if direction not in TEMPLATES:
        raise AddSectionError("a section cut is horizontal ('h') or vertical ('v')")
    tpl = template or load_template(direction=direction)
    arch = container.parse(raw)
    kw = arch.get(caches.KEYWORDS)
    d = arch.get(DEFINITION)
    r = renumber.walk(d)
    ref = struct.unpack_from("<I", d, adddetail.notes_of(r)["next_feature_id"][0] + 4)[0]
    names = default_names(kw, d, part_title, ref, letter)
    definition, ref, names = definition_add_section(d, parent_name, part_title, kw, tpl, names, line=line)
    par, lo, hi, _vs = adddetail.parent_info(r, d, parent_name)
    outline = section_outline(r, d, lo, hi, tpl.get("cut_line", {}).get("direction", direction))
    repl = {DEFINITION: grow_aggregates(definition, outline),
            HEADER2: grow_aggregates(header2_add_section(arch.get(HEADER2), tpl, names, ref), outline,
                                     renumber.walk_header2)}
    body = kw[1:].decode("utf-8")
    if sheet is None:
        sheets = re.findall(r'<Sheet id="[^"]*" Name="([^"]*)"', body)
        if len(sheets) != 1:
            raise AddSectionError("name the sheet (found %d)" % len(sheets))
        sheet = sheets[0]
    if model_file is None:
        files = [f for f in re.findall(r'<View [^>]*>([^<]*)</View>', body)
                 if f.lower().startswith(part_title.lower() + ".")]
        if not files:
            raise AddSectionError("no view of %s in this drawing names its part file" % part_title)
        model_file = files[0]
    title = "Section View %s-%s" % (letter, letter)
    repl[caches.KEYWORDS] = keywords_add_section(kw, d, definition, sheet, title, model_file, part_title, ref)
    info = arch.get(caches.INFO)
    if info is not None:
        rows = [row for row in caches.info_views(info)
                if re.split(r"[\\/]", row[2])[-1].lower().startswith(part_title.lower() + ".")]
        if rows:
            repl[caches.INFO] = caches.info_add_view(info, "Default", rows[0][2], title, sheet)
    out = caches.added_view_payload(raw, repl)
    streams = {name.format(ref + delta): bytes.fromhex(body) for name, delta, body in tpl.get("view_streams", ())}
    return container.add_streams(out, streams) if streams else out


def keywords_add_section(kw, old_def, new_def, sheet, title, model_file, part_title, ref):
    """KeyWords after a section view, as SOLIDWORKS writes it (drw-witness-05 W14/W15, the same on all 4 parts).
    SOLIDWORKS lists the section's cut assembly in the drawing's search index: the index takes the assembly's
    name (<drawing>-SectionAssembly-1), its Section Line, default planes, Origin, Annotations, the cut part
    instance (<part>-1), the assembly reference, the Section extrusion (D1 = 0), its Dissectable sketch and
    Equations, and the id -1 entry becomes the assembly's next Directional (replacing eDrawings Markups).
    Ids are fixed offsets from the drawing's next feature id; names follow the counters in the new Definition."""
    from .addaux import _new_names
    fresh = _new_names(old_def, new_def)
    sline = _new_kind(old_def, new_def, "Section Line") or ["Section Line1"]
    dirs = sorted(_numbers(new_def, "Directional"))    # the cut assembly's last Directional (W14: 1, 2, 3 -> 3)
    directional = "Directional%d" % (dirs[-1] if dirs else 1)
    pick = lambda kind, i, dflt: fresh.get(kind, [])[i] if i < len(fresh.get(kind, [])) else dflt  # noqa: E731
    ids = {"reference": ref + 7, "detail_folder": (ref + 8, pick("Detail Folder", 0, "Detail Folder")),
           "planes": [(ref + 19, pick("Plane", 0, "Plane")), (ref + 22, pick("Plane", 1, "Plane"))],
           "sketches": [(ref + 20, pick("Sketch", 0, "Sketch")), (ref + 23, pick("Sketch", 1, "Sketch"))],
           "features": [(ref + 0, sline[0], "Section Line"), (ref + 2, "Front Plane", "PLANE"),
                        (ref + 3, "Top Plane", "PLANE"), (ref + 4, "Right Plane", "PLANE"),
                        (ref + 6, "Annotations", "Annotations"), (ref + 18, "Equations", "Equations")],
           "note": " "}
    out = caches.keywords_add_view(kw, sheet, title, model_file, "Default", "%s-1" % part_title, part_title, ids)
    body = out[1:].decode("utf-8")
    m = re.search(r'<Keywords id="[^"]*" Name="([^"]*)"', body)
    asm = "%s-SectionAssembly-1" % m.group(1)
    body = body[:m.start(1)] + caches._xml_attr(asm) + body[m.end(1):]
    q = caches._xml_attr(asm)
    body = caches._sorted_insert(body, "Reference", '<Reference id="%d" Name="%s-1" Type="%s-"/>' % (ref + 9, q, q),
                                 str(ref + 9))
    body = caches._sorted_insert(body, "Sketch", '<Sketch id="%d" Name="Origin" Type="Origin"/>' % (ref + 5), str(ref + 5))
    body = caches._sorted_insert(body, "Sketch", '<Sketch id="%d" Name="Sketch1" Dissectable="true"/>' % (ref + 16),
                                 str(ref + 16))
    ext = '<Extrusion id="%d" Name="Section1" Type="Section"><Dimension Name="D1">0</Dimension></Extrusion>' % (ref + 15)
    if "<Extrusion " in body:
        body = caches._sorted_insert(body, "Extrusion", ext, str(ref + 15))
    else:
        at = body.find("<Feature ")
        body = body[:at] + ext + body[at:]
    el = '<Feature id="-1" Name="%s" Type="Directional"/>' % directional
    old = re.search(r'<Feature id="-1" [^>]*/>', body)
    body = body[:old.start()] + el + body[old.end():] if old else caches._sorted_insert(body, "Feature", el, "-1")
    return b"\x86" + body.encode("utf-8")


def _numbers(data, kind):
    pat = re.escape(kind.encode("utf-16-le")) + rb"((?:[0-9]\x00)+)"
    return {int(m.group(1).decode("utf-16-le")) for m in re.finditer(pat, data)}


def _new_kind(old, new, kind):
    return ["%s%d" % (kind, n) for n in sorted(_numbers(new, kind) - _numbers(old, kind))]


# ---- FreeCAD side: which TechDraw section views the writer can store (fcbridge calls this; no FreeCAD import) ----

# a section's own view frame (TechDraw Direction, XDirection) as SOLIDWORKS stores it for a cut on a front view:
# W14 (horizontal cut, section below) = the parent's bottom projection, W15 (vertical, section right) = its right one
SECTION_FRAMES = {"h": ((0.0, 1.0, 0.0), (1.0, 0.0, 0.0)), "v": ((-1.0, 0.0, 0.0), (0.0, 0.0, 1.0))}


def _v(p):
    return (float(p.x), float(p.y), float(p.z)) if hasattr(p, "x") else tuple(float(c) for c in p)


def _dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def _unit(a):
    n = _dot(a, a) ** 0.5
    return tuple(x / n for x in a) if n > 1e-12 else None


def section_spec(parent, obj, model_centre, others_have_section, tol_mm=0.01, tol_place=0.0005):
    """(spec, None) for a TechDraw::DrawViewSection the writer can store, else (None, reason).

    parent: the base view's layout entry (needs "direction", "x_direction", "position", "scale", "model_file",
    "name"/"internal_name", "sheet"); obj: the TechDraw section (SectionNormal, SectionOrigin, Direction,
    XDirection, X, Y, Scale, SectionSymbol); model_centre: the part's bounding box centre in mm (TechDraw and
    SOLIDWORKS centre a view on it). Checks, in this order: front base view, one section per drawing, the cut
    horizontal or vertical in the base view and through its middle, letter A, same scale as the base view,
    and the view where SOLIDWORKS places it. The returned spec is add_section's arguments."""
    if not ENABLED:
        return None, "section views are not saved natively yet"
    if not (_close3(parent.get("direction"), (0, 0, 1)) and _close3(parent.get("x_direction"), (1, 0, 0))):
        return None, "a section is saved natively only from a front view for now"
    if others_have_section:
        return None, "only one section view per drawing is saved natively for now"
    normal = _unit(_v(obj.SectionNormal))
    if normal is None:
        return None, "its cut has no direction"
    direction = next((k for k, (d, _x) in SECTION_FRAMES.items() if abs(abs(_dot(normal, d)) - 1) < 1e-6), None)
    if direction is None:
        return None, "only a horizontal or vertical cut is saved natively for now"
    d, x = SECTION_FRAMES[direction]
    if not (_close3(_v(obj.Direction), d) and _close3(_v(obj.XDirection), x)):
        return None, ("the section must look the way SOLIDWORKS's does (%s cut: view %s of the base view)"
                      % ("horizontal" if direction == "h" else "vertical", "below" if direction == "h" else "right"))
    off = tuple(a - b for a, b in zip(_v(obj.SectionOrigin), _v(model_centre)))
    if abs(_dot(off, normal)) > tol_mm:
        return None, "only a cut through the middle of the base view is saved natively for now"
    letter = (getattr(obj, "SectionSymbol", "") or "A")
    if letter != "A":
        return None, "only section A is saved natively for now"
    ps = float(parent.get("scale") or 0)
    if abs(float(obj.Scale) - ps) > 1e-9:
        return None, "the section must have its base view's scale"
    px, py = parent["position"]
    # SOLIDWORKS aligns the section with the base view's centre (x for a horizontal cut, y for a vertical one) and
    # puts it at a fixed place across (SECTION_ORIGIN_Y / _X, drw-witness-05)
    want = (px, SECTION_ORIGIN_Y) if direction == "h" else (SECTION_ORIGIN_X, py)
    got = (float(obj.X.Value) / 1000, float(obj.Y.Value) / 1000)
    if max(abs(a - b) for a, b in zip(want, got)) > tol_place:
        return None, ("put the section at X %.2f mm, Y %.2f mm on the sheet, where SOLIDWORKS places it (other places "
                      "are not saved natively yet)" % (want[0] * 1000, want[1] * 1000))
    from pathlib import Path as _P
    return {"kind": "section", "parent": parent.get("internal_name") or parent["name"],
            "part_title": _P(parent.get("model_file") or "").stem, "sheet": parent.get("sheet"),
            "letter": letter, "direction": direction}, None


def _close3(a, b, tol=1e-6):
    return a is not None and len(tuple(a)) == 3 and all(abs(float(p) - q) < tol for p, q in zip(a, b))
