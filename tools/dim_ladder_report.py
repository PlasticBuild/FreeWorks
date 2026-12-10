# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build-time only: summarise a SOLIDWORKS dimension capture ladder (runs\\sw-dims-*\\<ladder>\\NN-step\\*.SLDPRT).

    python -I tools/dim_ladder_report.py <ladder folder> [<out.json>]

For each saved step (sorted by folder name) it lists every dimension parameter record in ResolvedFeatures
(internal ID, offset, status word, value, class names declared just before it), every other offset inside the
record that holds the same value as a double (value caches), the PMI rows (object IDs and kinds) and KeyWords
dimension entries. For each consecutive pair it lists the changed streams with sizes, so a new kind's add, edit,
delete and re-add transitions can be read at a glance before a record resource is built with make_loose_d1_add.py.
"""
import json, re, struct, sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from swfiles.native_body_position import HISTORY, KEYWORDS, codecs  # noqa: E402
from swfiles.sldtree.archive import read_names, read_scalars  # noqa: E402

PMI = "Contents/PMISemanticDataDB"
CLASS = re.compile(rb"\xff\xff\x01\x00(.)\x00([A-Za-z_][A-Za-z0-9_]{2,60})", re.S)


def streams(path):
    return {k: v.expanded for k, v in codecs()[0]["parse_archive"](Path(path).read_bytes()).streams.items()}


def record(rf, s, nxt):
    end = min(nxt, s.offset + 2200)
    caches = [o - s.offset for o in range(s.offset + 8, end - 7)
              if struct.unpack_from("<d", rf, o)[0] == s.value and s.value != 0]
    classes = [m.group(2).decode() for m in CLASS.finditer(rf, max(0, s.name_offset - 160), s.name_offset)
               if len(m.group(2)) == m.group(1)[0]]
    return dict(id=s.object_id, offset=s.offset, status=hex(struct.unpack_from("<I", rf, s.offset + 35)[0]),
                value=s.value, classes_before=classes, value_caches=caches)


def step(path):
    st = streams(path)
    rf = st[HISTORY]
    sc = sorted(read_scalars(rf, read_names(rf), sw_version=17000), key=lambda s: s.offset)
    recs = [record(rf, s, sc[i + 1].offset if i + 1 < len(sc) else len(rf)) for i, s in enumerate(sc)]
    pmi = st.get(PMI, b"")
    return dict(file=str(path), records=recs,
                pmi_objects=sorted({int(x) for x in re.findall(rb"<objID=(\d+)>", pmi)}),
                pmi_kinds=sorted({x.decode() for x in re.findall(rb"(Linear|Angular|Radial|Diameter|Ordinate|ArcLength)", pmi)}),
                keywords=[m.decode() for m in re.findall(rb'<Dimension Name="[^"]+">[^<]*</Dimension>', st.get(KEYWORDS, b""))],
                sizes={k: len(v) for k, v in st.items()}), st


def main(folder, out=None):
    steps = sorted(p for p in Path(folder).iterdir() if p.is_dir() and p.name[:2].isdigit())
    report, prev = [], None
    for d in steps:
        files = sorted(d.glob("*.SLDPRT"))
        if not files:
            continue
        info, st = step(files[0])
        info["step"] = d.name
        if prev is not None:
            info["changed_vs_previous"] = {k: [len(prev.get(k, b"")), len(v)] for k, v in st.items() if prev.get(k) != v}
        prev = st
        report.append(info)
    text = json.dumps(report, indent=1)
    if out:
        Path(out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main(*sys.argv[1:3])
