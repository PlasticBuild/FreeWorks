# SPDX-License-Identifier: LGPL-2.1-or-later
"""Learn the tangent-edge fields of swfiles/slddrw/data/viewprops_w07.json from drwprops-w03 (SOLIDWORKS's own
one-edit saves on the four drw-witness-07 L03 drawings).

    python tools/learn_tangent_w03.py <unzipped drwprops-w03 results> [--write]

Per part folder (prop-<part>-L03-isometric): W00-resave, W38-iso-tangent-hidden, W39-iso-tangent-fonted,
W42-iso-tangent-visible (Drawing View4), W43-front-tangent-hidden (Drawing View1). The fields are learned on the
isometric view (viewprops.learn_fields), anchored to its display style byte when they sit next to it, then
checked: writing each mode on W00 must give SOLIDWORKS's bytes at every field, and the front view's W43 must read
back "hidden". Nothing is written unless every check passes and --write is given."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swfiles.sldasm import container               # noqa: E402
from swfiles.slddrw import viewprops               # noqa: E402
from swfiles.slddrw.mfc import renumber            # noqa: E402

ISO, FRONT = "Drawing View4", "Drawing View1"
KEYS = {"hidden": "W38-iso-tangent-hidden", "fonted": "W39-iso-tangent-fonted", "visible": "W42-iso-tangent-visible"}


def definition(p):
    return container.parse(Path(p).read_bytes()).get(viewprops.DEFINITION)


def main(root, write=False):
    parts = sorted(Path(root).glob("prop-*"))
    if not parts:
        raise SystemExit("no prop-* folders in %s" % root)
    samples = []
    for d in parts:
        s = {"base": definition(d / "W00-resave.SLDDRW")}
        for k, f in KEYS.items():
            p = d / (f + ".SLDDRW")
            if not p.exists():
                raise SystemExit("%s: %s missing (the witness was skipped: see native.log)" % (d.name, p.name))
            s[k] = definition(p)
        samples.append(s)
    part = viewprops.learn_fields(samples, ISO)
    part = viewprops.anchor_to_style(part, samples, ISO)
    print(json.dumps(part))
    base = part["values"]["base"]
    hit = [k for k in KEYS if part["values"][k] == base]
    print("the re-save's own mode:", hit or "none of the three")
    fails = []
    for d, s in zip(parts, samples):
        for k in KEYS:
            r = renumber.walk(s["base"])
            out = viewprops.set_fields(s["base"], ISO, part, k)
            offs = viewprops._offsets(r, s["base"], ISO, part)
            rw = renumber.walk(s[k])
            offw = viewprops._offsets(rw, s[k], ISO, part)
            if [out[o:o + n] for o, n in offs] != [s[k][o:o + n] for o, n in offw]:
                fails.append("%s %s: fields differ" % (d.name, k))
            if viewprops.read_tangent(s[k], rw, ISO, {"tangent": part}) != k:
                fails.append("%s %s: does not read back" % (d.name, k))
        front = d / "W43-front-tangent-hidden.SLDDRW"
        if front.exists():
            f = definition(front)
            got = viewprops.read_tangent(f, renumber.walk(f), FRONT, {"tangent": part})
            if got != "hidden":
                fails.append("%s W43: front view reads %r, not hidden (field not anchored the same way?)"
                             % (d.name, got))
    for f in fails:
        print("FAIL", f)
    if fails:
        return 1
    print("PASS: %d parts" % len(parts))
    if write:
        t = json.load(open(viewprops.TABLE))
        t["tangent"] = part
        t["note"] = t.get("note", "") + " Tangent edges: drwprops-w03 (W38 hidden, W39 fonted, W42 visible, " \
                                        "W43 front hidden), tools/learn_tangent_w03.py."
        with open(viewprops.TABLE, "w", newline="\n") as fh:
            json.dump(t, fh, indent=1)
            fh.write("\n")
        print("wrote", viewprops.TABLE)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], "--write" in sys.argv[2:]))
