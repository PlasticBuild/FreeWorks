# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build-time only: derive one dimension kind's measured record spec from a SOLIDWORKS capture ladder.

    python -I tools/make_dim_kind.py <before.SLDPRT> <added.SLDPRT> <edited.SLDPRT> <callout x,y,z mm> <out stem>

before -> added is the add transition (one new parameter record); added -> edited changes only that dimension's
value. Writes <out stem>.bin (edit hunks per stream, the same format make_loose_d1_add.py writes) and
<out stem>.json (the measured spec: new internal ID, record offset, status, value caches relative to the value,
callout triple offset, class names, PMI objects, KeyWords entry, Config-0 display-value offset). The runtime
writer (swfiles/native_loose_dim_kinds.py) reads only these two files, digest-guarded.
Self-check: run on a D1 pair and the spec must list caches 0/1198/1222 and the callout triple at +631.
"""
import json, struct, sys, zipfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from swfiles.native_body_position import CONFIG, HISTORY, KEYWORDS  # noqa: E402
from make_loose_d1_add import hunks  # noqa: E402
from dim_ladder_report import step  # noqa: E402

DELTA = (HISTORY, CONFIG, KEYWORDS)


def derive(before_path, added_path, edited_path, callout_mm):
    b, sb = step(before_path)
    a, sa = step(added_path)
    e, se = step(edited_path)
    old = {r["id"] for r in b["records"]}
    new = [r for r in a["records"] if r["id"] not in old]
    if len(new) != 1:
        raise SystemExit("expected exactly one new dimension record, found %d" % len(new))
    rec = new[0]
    edited = next(r for r in e["records"] if r["id"] == rec["id"])
    if edited["value"] == rec["value"]:
        raise SystemExit("the edited step does not change the new dimension")
    rf = sa[HISTORY]
    want = [v / 1000.0 for v in callout_mm]
    hits = [i - rec["offset"] for i in range(rec["offset"], min(len(rf), rec["offset"] + 2200) - 23)
            if all(abs(x - y) < 1e-9 for x, y in zip(struct.unpack_from("<3d", rf, i), want))]

    def shown_at(cfg, value):
        # Config-0 keeps the shown value (inches, 2 places, or degrees) as a double
        cands = {round(value / 0.0254, 2), round(value * 180 / 3.141592653589793, 2), round(value * 1000, 2)}
        return [i for i in range(0, len(cfg) - 7)
                if any(abs(struct.unpack_from("<d", cfg, i)[0] - c) < 1e-9 for c in cands if c)]
    a_hits, e_hits = shown_at(sa[CONFIG], rec["value"]), shown_at(se[CONFIG], edited["value"])
    return dict(new_id=rec["id"], record_offset=rec["offset"], status=rec["status"], value=rec["value"],
                value_caches=[0] + rec["value_caches"], edited_value_caches=[0] + edited["value_caches"],
                callout_mm=list(callout_mm), callout_triple=hits, classes_before=rec["classes_before"],
                pmi_objects_before=b["pmi_objects"], pmi_objects_after=a["pmi_objects"], pmi_kinds=a["pmi_kinds"],
                keywords_after=a["keywords"], config_shown_added=a_hits, config_shown_edited=e_hits,
                streams_changed=sorted(k for k in sa if sb.get(k) != sa[k])), sb, sa


def main(before_path, added_path, edited_path, callout, stem):
    spec, sb, sa = derive(before_path, added_path, edited_path, [float(v) for v in callout.split(",")])
    with zipfile.ZipFile(stem + ".bin", "x", zipfile.ZIP_DEFLATED) as z:
        for name in DELTA:
            info = zipfile.ZipInfo("delta/" + name + ".json", (2026, 12, 4, 0, 0, 0))
            z.writestr(info, json.dumps(hunks(sb[name], sa[name]), separators=(",", ":")), zipfile.ZIP_DEFLATED)
    Path(stem + ".json").write_text(json.dumps(spec, indent=1), encoding="utf-8")
    print(json.dumps(spec, indent=1))


if __name__ == "__main__":
    main(*sys.argv[1:6])
