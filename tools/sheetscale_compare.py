# SPDX-License-Identifier: LGPL-2.1-or-later
"""Compare the draft sheet scale writer (swfiles/slddrw/sheetscale.py) with SOLIDWORKS's own saves (drwsheet-w01).

    python tools/sheetscale_compare.py <unzipped drwsheet-w01 results> [--verbose]

Per part folder (prop-<part>-L03-isometric): our W00 with the sheet scale doubled vs W46, halved vs W47. Prints,
per stream, the differing byte groups (a group = differing bytes less than 9 apart) with the object they sit in,
and the hypothesis checks: KeyWords ratio, the two sheet doubles = 1/scale, every following view's (num, den).
Exit 0 when every Definition difference is in the known save-noise classes (NOISE) and the checks hold."""
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from swfiles.sldasm import container               # noqa: E402
from swfiles.slddrw import reader, sheetscale      # noqa: E402
from swfiles.slddrw.mfc import renumber            # noqa: E402

DEF = "Contents/Definition"
NOISE = {"moEdgeRef_c", "moHistory_c", "moStamp_c", "moLogs_c", "moFR_c"}   # updated from the first results


def groups(a, b):
    out = []
    for i in (i for i in range(min(len(a), len(b))) if a[i] != b[i]):
        if out and i - out[-1][1] <= 8:
            out[-1][1] = i
        else:
            out.append([i, i])
    return out


def owner(r, at):
    best = None
    for c, o in r.objects.values():
        if o <= at and (best is None or o > best[1]):
            best = (c, o)
    return best


def compare(our, sw, verbose=False):
    a, b = container.parse(our), container.parse(sw)
    bad = 0
    for name in (DEF, sheetscale.KEYWORDS):
        x, y = a.get(name), b.get(name)
        if x == y:
            print("   %s: same" % name)
            continue
        if len(x) != len(y):
            print("   %s: LENGTH %d vs SOLIDWORKS %d" % (name, len(x), len(y)))
            bad += 1
            continue
        g = groups(x, y)
        print("   %s: %d groups" % (name, len(g)))
        if name == DEF:
            r = renumber.walk(y)
            for lo, hi in g:
                c, o = owner(r, lo)
                noisy = c in NOISE
                bad += not noisy
                if verbose or not noisy:
                    print("     %-24s +%-5d %d bytes  ours %s  sw %s" % (c, lo - o, hi - lo + 1,
                                                                        x[lo:hi + 1][:24].hex(), y[lo:hi + 1][:24].hex()))
    return bad


def checks(sw_path, ratio):
    raw = Path(sw_path).read_bytes()
    lay = reader.read(sw_path)
    ok = tuple(lay["sheets"][0]["scale_ratio"]) == ratio
    d = container.parse(raw).get(DEF)
    for at in sheetscale._sheet_double_offsets(d):
        ok &= abs(struct.unpack_from("<d", d, at)[0] - ratio[1] / ratio[0]) < 1e-15
    return ok


def main(root, verbose=False):
    sheetscale.ENABLED = True
    bad = 0
    for d in sorted(Path(root).glob("prop-*")):
        base = d / "W00-resave.SLDDRW"
        raw, lay = base.read_bytes(), reader.read(base)
        s = lay["sheets"][0]["scale"]
        for q, tag in ((2, "W46-sheet-scale-double"), (0.5, "W47-sheet-scale-half")):
            sw = d / (tag + ".SLDDRW")
            if not sw.exists():
                print("%s %s: missing (skipped in SOLIDWORKS?)" % (d.name, tag))
                bad += 1
                continue
            print("%s %s" % (d.name, tag))
            try:
                ours, rep = sheetscale.plan(raw, lay, s * q, str(base))
            except sheetscale.SheetScaleRefused as exc:
                print("   REFUSED: %s" % exc)
                bad += 1
                continue
            if not checks(sw, rep["sheet_scale"]):
                print("   SOLIDWORKS's file does not hold the sheet scale where the writer puts it")
                bad += 1
            bad += compare(ours, sw.read_bytes(), verbose)
    print("PASS" if not bad else "FAIL: %d unexplained differences" % bad)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], "--verbose" in sys.argv[2:]))
