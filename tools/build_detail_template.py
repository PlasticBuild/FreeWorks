# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build swfiles/slddrw/data/detail_w12.json from a SOLIDWORKS witness pair (developer tool).

    python tools/build_detail_template.py W00-resave.SLDDRW W12-without-detail-marks.SLDDRW part_title out.json

A = the drawing before, B = SOLIDWORKS's save after Insert > Detail View on 'Drawing View1' (drw-witness-05
W12), with the detail view's automatic center marks deleted (cmarkedit; drwdetail-01: SOLIDWORKS opens it
0/0 and does not add them back). The SOLIDWORKS inserts become templates: their references to the drawing
are named by role, their feature ids are stored relative to the new reference id, and their names
(Detail Folder6, Plane10, '<part>-5', ...) are stored by kind, so adddetail.py can replay them on another
drawing."""
import json
import re
import struct
import sys

sys.path.insert(0, ".")
from swfiles.sldasm import container                      # noqa: E402
from swfiles.slddrw import addview, delview, adddetail   # noqa: E402
from swfiles.slddrw.mfc import renumber, insert          # noqa: E402
from swfiles.slddrw.mfc import extract                   # noqa: E402

CSTR = re.compile(rb"\xff\xfe\xff(.)", re.S)


def cstrings(block):
    out = []
    for m in CSTR.finditer(block):
        n = m.group(1)[0]
        raw = block[m.end():m.end() + 2 * n]
        if n and len(raw) == 2 * n:
            try:
                out.append((m.start(), raw.decode("utf-16le")))
            except UnicodeDecodeError:
                pass
    return out


def main(A, B, part_title, out_path, rules_path=None):
    arch_a = container.parse(open(A, "rb").read()); arch_b = container.parse(open(B, "rb").read())
    da = arch_a.get("Contents/Definition"); db = arch_b.get("Contents/Definition")
    da_, ra, db_, rb, blocks, bmap = extract.extract(da, db)
    inv = {v: k for k, v in bmap.items()}
    par, lo, hi, vs = adddetail.parent_info(ra, da, "Drawing View1")
    roles = adddetail.host_roles(ra, da, part_title, par)
    by_index = {v: k for k, v in roles.items()}
    notes = adddetail.notes_of(ra)
    ref = struct.unpack_from("<I", da, notes["next_feature_id"][0] + 4)[0]
    names = adddetail.default_names(arch_a.get(adddetail.caches.KEYWORDS), da, part_title, ref)
    text_kind = {v: k for k, v in names.items() if isinstance(v, str)}
    tpl = {"part_title": part_title, "ref": ref, "blocks": []}
    # instance names normalized to "X" first (the learned field offsets use that layout)
    shifts = {}
    for bl in blocks:
        inst = [(o, "instance") for o, t in cstrings(bl["block"]) if t == names["instance"]]
        bl["block"], shifts[bl["name"]] = adddetail._patch(bl["block"], [], inst, {"instance": "X"}, 0)
    for bl in blocks:
        bl["sites"] = adddetail._shift_sites(bl["sites"], bl["name"], shifts)
    for bl in blocks:
        sites = []
        for o, sym in bl["sites"]:
            kind, _, rest = sym.partition(":")
            if kind in ("obj", "u32") and rest.startswith("h"):
                idx = int(rest[1:])
                if idx not in by_index:
                    raise SystemExit("host object %d (%s) has no role" % (idx, ra.objects[idx][0]))
                sym = "%s:role:%s" % (kind, by_index[idx])
            sites.append((o, sym))
        blk = bl["block"]
        site_at = {o for o, _ in sites}
        ids = [(o, struct.unpack_from("<I", blk, o)[0] - ref) for o in range(len(blk) - 3)
               if 0 <= struct.unpack_from("<I", blk, o)[0] - ref <= 9 and not any(o - 1 <= q <= o + 1 for q in site_at)
               and struct.unpack_from("<I", blk, o)[0] >= 8]
        strs = [(o, "instance" if t == "X" else text_kind[t]) for o, t in cstrings(blk) if t in text_kind or t == "X"]
        tpl["blocks"].append({"name": bl["name"], "where": {"s0": "next_feature_id", "s1": "parent_features_end",
                                                            "s2": "sheet_features_end"}[bl["name"]],
                              "block": blk.hex(), "sites": sites, "ids": ids, "strings": strs})
    # Header2: the same seven log entries
    import swfiles.slddrw.mfc.extract as ex
    ha, hb = arch_a.get("Header2"), arch_b.get("Header2")
    _a, rha, _b, rhb, hblocks, _m = ex.extract(ha, hb, walk=renumber.walk_header2)
    assert len(hblocks) == 1 and not [s for _o, s in hblocks[0]["sites"] if not s.startswith("class:")]
    hb0 = hblocks[0]["block"]
    tpl["header2"] = {"block": hb0.hex(), "sites": hblocks[0]["sites"],
                      "ids": [(o, struct.unpack_from("<I", hb0, o)[0] - ref) for o in range(len(hb0) - 3)
                              if 0 <= struct.unpack_from("<I", hb0, o)[0] - ref <= 9],
                      "strings": [(o, text_kind[t]) for o, t in cstrings(hb0) if t in text_kind]}
    tpl.update(adddetail.measure_host_edits(da, ra, db, rb, bmap, ha, hb, par, lo, hi, vs))
    m = re.search(r'Name="Detail View [^"(]*\(([^)]*)\)"', arch_b.get(adddetail.caches.KEYWORDS)[1:].decode("utf-8"))
    names["scale"] = m.group(1)
    tpl["template_names"] = names
    sch = insert.schemas(rb)
    used = {s[6:] for b in tpl["blocks"] for _o, s in b["sites"] if s.startswith("class:")}
    tpl["schemas"] = {c: sch[c] for c in sorted(used) if c in sch}
    sch2 = insert.schemas(rhb)
    tpl["header2"]["schemas"] = {s[6:]: sch2[s[6:]] for _o, s in tpl["header2"]["sites"] if s[6:] in sch2}
    if rules_path:
        tpl["fields"] = json.load(open(rules_path))
        tpl["fields"].pop("unexplained", None)
    json.dump(tpl, open(out_path, "w"), indent=0)
    print("template", out_path, [(b["name"], len(b["block"]) // 2, len(b["ids"]), len(b["strings"]))
                                 for b in tpl["blocks"]])


if __name__ == "__main__":
    main(*sys.argv[1:6])
