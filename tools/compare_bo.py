# SPDX-License-Identifier: LGPL-2.1-or-later
"""drwbo-e2e-01 results: did SOLIDWORKS keep or rebuild a broken-out section's embedded part model?

    python tools/compare_bo.py <results run folder> <job files folder>

For each checked drawing: opened / error, then (when a -resaved copy exists) the embedded model SOLIDWORKS wrote
compared with the model in the checked file and with the host part's own model (its -ctl file): bytes that
differ, and whether the resave equals the host's own model (= SOLIDWORKS rebuilt it from the part)."""
import json
import sys
from pathlib import Path

sys.path.insert(0, ".")
from swfiles.sldasm import container                      # noqa: E402
from swfiles.slddrw.mfc import renumber                   # noqa: E402


def model(path):
    c = container.parse(Path(path).read_bytes())
    d = c.get("Contents/Definition")
    r = renumber.walk(d)
    s, e, _n0, k = r.opaque[0]
    return d[s:e], k


def diff(a, b):
    if len(a) != len(b):
        return "length %d vs %d" % (len(a), len(b))
    return "%d bytes differ" % sum(x != y for x, y in zip(a, b))


def main(run, files):
    run, files = Path(run), Path(files)
    own = {}
    for f in sorted(files.glob("BO-*-ctl.SLDDRW")):
        own[f.stem.split("-")[1]] = model(f)[0]
    for cj in sorted(run.rglob("*.check.json")):
        j = json.loads(cj.read_text(encoding="utf-8-sig"))
        tag = cj.name[:-len(".check.json")]
        host = tag.split("-")[1]
        line = "%-45s opened=%s error=%s" % (tag, j.get("opened"), j.get("error"))
        rs = cj.parent / (tag + "-resaved.SLDDRW")
        if rs.exists():
            try:
                m, k = model(rs)
                mine, _ = model(files / (tag + ".SLDDRW"))
                line += " | resave vs checked: %s | vs %s's own: %s" % (diff(m, mine), host, diff(m, own[host]))
            except Exception as e:                       # noqa: BLE001
                line += " | resave not read: %s" % e
        feats = [f for f in json.dumps(j.get("after_rebuild", {})).split('"type": ') if "Broken" in f or "Break" in f]
        if feats:
            line += " | broken-out feature listed"
        print(line)


if __name__ == "__main__":
    main(*sys.argv[1:])
