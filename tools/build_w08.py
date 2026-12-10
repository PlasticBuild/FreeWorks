# SPDX-License-Identifier: LGPL-2.1-or-later
"""drw-witness-08b results -> crop / break view-op templates, checked (developer tool).

    python tools/build_w08.py <run folder with crop-* subfolders> [template part, default RtPlate] [one kind]

1. every W5x file must walk (Definition + Header2); the first that does not is printed with the class at fault;
2. viewop_w50..w53.json from the template part's pair (build_view_op_template);
3. self-replay on the template part must give SOLIDWORKS's bytes (Definition + Header2);
4. learn_view_op against the other parts: what varies per part (VARY lines = rules still to write)."""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, ".")
from swfiles.sldasm import container                      # noqa: E402
from swfiles.slddrw import addaux                         # noqa: E402
from swfiles.slddrw.mfc import renumber                   # noqa: E402

TAGS = {"crop_circle": "W50-crop-circle-front", "crop_rect": "W51-crop-rect-front",
        "crop_jagged": "W54-crop-rect-jagged-front",
        "break_v": "W52-break-vertical-front", "break_h": "W53-break-horizontal-front"}


def main(run, tpart="RtPlate", only=None):
    run = Path(run)
    dirs = {p.name[5:].replace("-L03-isometric", ""): p for p in run.glob("crop-*") if p.is_dir()}
    ok = True
    for part, d in sorted(dirs.items()):
        for f in sorted(d.glob("W5[0-4]*.SLDDRW")):
            a = container.parse(f.read_bytes())
            try:
                renumber.walk(a.get("Contents/Definition"))
                renumber.walk_header2(a.get("Header2"))
            except Exception as e:                       # noqa: BLE001
                ok = False
                print("WALK FAIL", part, f.name, e)
    if not ok:
        print("teach the reader first (grammar_more.py), then run again")
        return 1
    td = dirs[tpart]
    for kind, tag in TAGS.items():
        if only and kind != only:
            continue
        if not (td / (tag + ".SLDDRW")).exists():
            print("no", tag, "(witness skipped: see the run log)")
            continue
        out = addaux.DATA / addaux.KINDS[kind]
        subprocess.run([sys.executable, "tools/build_view_op_template.py", str(td / "W00-resave.SLDDRW"),
                        str(td / (tag + ".SLDDRW")), tpart, str(out)], check=True)
        raw = (td / "W00-resave.SLDDRW").read_bytes()
        got = container.parse(addaux.add_view_op(raw, kind, tpart, force=True))
        want = container.parse((td / (tag + ".SLDDRW")).read_bytes())
        same = [s for s in ("Contents/Definition", "Header2") if got.get(s) == want.get(s)]
        print(kind, "self-replay", "EXACT" if len(same) == 2 else "differs (%s equal)" % same)
        pairs = ["%s:%s:%s" % (d / "W00-resave.SLDDRW", d / (tag + ".SLDDRW"), p) for p, d in sorted(dirs.items())
                 if (d / (tag + ".SLDDRW")).exists()]
        pairs.sort(key=lambda x: not x.endswith(":" + tpart))
        subprocess.run([sys.executable, "tools/learn_view_op.py", str(out)] + pairs)
    return 0


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
