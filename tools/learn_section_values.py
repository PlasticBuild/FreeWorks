# SPDX-License-Identifier: LGPL-2.1-or-later
"""Add value_rules to a section template from more SOLIDWORKS witness pairs (developer tool).

    python tools/learn_section_values.py section_w14.json W00:W14:part_title [W00:W14:part_title ...]

The template's own pair is the first one. For every double of the inserted blocks that differs between parts,
find the named parent-view value (addsection.host_vars) that gives it in every pair; record its template
offset. Doubles no name explains are listed and left as the template's."""
import json
import struct
import sys

sys.path.insert(0, ".")
from swfiles.sldasm import container                      # noqa: E402
from swfiles.slddrw import adddetail, addsection          # noqa: E402
from swfiles.slddrw.mfc import renumber, extract          # noqa: E402


def pair(a_path, b_path):
    da = container.parse(open(a_path, "rb").read()).get("Contents/Definition")
    db = container.parse(open(b_path, "rb").read()).get("Contents/Definition")
    _a, ra, _b, rb, blocks, _m = extract.extract(da, db)
    par, lo, hi, vs = adddetail.parent_info(ra, da, "Drawing View1")
    hv = addsection.host_vars(ra, da, lo, hi)
    out = {}
    for bl in blocks:
        blk = bl["block"]
        starts = sorted(o for o, s in bl["sites"] if s.startswith("class:")) + [len(blk)]
        out[bl["name"]] = [blk[starts[i]:starts[i + 1]] for i in range(len(starts) - 1)]
    return hv, out


def main(tpl_path, *pairs):
    tpl = json.load(open(tpl_path))
    got = [pair(*p.split(":")[:2]) for p in pairs]
    h0, o0 = got[0]
    rules, unexplained = {}, []
    for b in tpl["blocks"]:
        name = b["name"]
        blk = bytes.fromhex(b["block"])
        starts = sorted(o for o, s in b["sites"] if s.startswith("class:")) + [len(blk)]
        tobjs = [(starts[i], starts[i + 1]) for i in range(len(starts) - 1)]
        if any(len(o[name]) != len(tobjs) for _h, o in got):
            raise SystemExit("block %s: object counts differ between pairs" % name)
        found, exact = {}, {}
        for j, (t0, t1) in enumerate(tobjs):
            tob = blk[t0:t1]
            for hq, oq in got[1:]:
                qob = oq[name][j]
                n = min(len(tob), len(qob))
                for rel_end in range(8, n + 1):
                    a = tob[len(tob) - rel_end:len(tob) - rel_end + 8]; q = qob[len(qob) - rel_end:len(qob) - rel_end + 8]
                    if a == q:
                        continue
                    va, vq = struct.unpack("<d", a)[0], struct.unpack("<d", q)[0]
                    if not (abs(va) < 10 and abs(vq) < 10 and (abs(va) > 1e-6 or abs(vq) > 1e-6)):
                        continue
                    key = t1 - rel_end
                    ok = {e for e, v in hq.items() if abs(v - vq) < 1e-9 and abs(h0[e] - va) < 1e-9}
                    ex = {e for e in ok if hq[e] == vq and h0[e] == va}
                    found[key] = found.get(key, ok) & ok
                    exact[key] = exact.get(key, ex) & ex
        # a double straddling a found one is noise from the unaligned scan
        for key in sorted(found):
            if found[key]:
                # bit-exact copies first (SOLIDWORKS copied that field), then plain names before formulas
                pick = sorted(exact.get(key) or found[key], key=lambda e: (not e[0:2] in ("uc", "dr", "ab", "pl"), e))
                rules.setdefault(name, []).append((key, pick[0]))
        taken = {k for k, _e in rules.get(name, ())} | {k for k, _e in tpl.get("cut_line", {}).get("blocks", {}).get(name, ())}
        for key in sorted(found):
            if not found[key] and not any(abs(key - t) < 8 for t in taken):
                unexplained.append((name, key, struct.unpack_from("<d", blk, key)[0]))
                taken.add(key)
    tpl["value_rules"] = rules
    json.dump(tpl, open(tpl_path, "w"), indent=0)
    print("rules", {k: len(v) for k, v in rules.items()})
    print("unexplained", len(unexplained), [(n, k, round(v, 6)) for n, k, v in unexplained])


if __name__ == "__main__":
    main(*sys.argv[1:])
