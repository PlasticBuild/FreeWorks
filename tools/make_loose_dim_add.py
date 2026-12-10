# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build-time only: the first-dimension resource for one more kind (vertical, aligned) from a SOLIDWORKS capture.

    python -I tools/make_loose_dim_add.py <undimensioned.SLDPRT> <same-part-with-the-new-D1.SLDPRT> <out.bin> [stream ...]

Extra stream names after <out.bin> are also stored as edit hunks (the circle kinds keep the source's own display
list and take only the dimension's display entries: Contents/DisplayLists).

Same format as tools/make_loose_d1_add.py (delta/<stream>.json edit hunks, stage/<stream> display layout), with
one difference: edits split by the byte diff inside one stamp (for example 9cb0d387 -> 626800d3 read as a 2-byte
and a 1-byte edit) are merged back into one same-size replacement, so the runtime writer can place them by offset
in sources saved in another session (runs\\sw-dims-01 V-vertical, A-aligned).
"""
import json, sys, zipfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from swfiles.native_body_position import codecs  # noqa: E402
from make_loose_d1_add import DELTA, STAGE_AFTER, STAGE_BEFORE, hunks  # noqa: E402


def merged(before, after):
    out = []
    for h in hunks(before, after):
        if out:
            s, o, new, ctx, old = out[-1]
            gap = h[0] - (s + o)
            if 0 <= gap <= 3 and len(new) // 2 + gap + len(h[2]) // 2 == o + gap + h[1]:
                span = before[s:h[0] + h[1]]
                out[-1] = [s, len(span), new + before[s + o:h[0]].hex() + h[2], ctx, span.hex()]
                continue
        out.append(h)
    return out


def main(before_path, after_path, out, *extra):
    codec = codecs()[0]
    load = lambda p: {k: v.expanded for k, v in codec["parse_archive"](Path(p).read_bytes()).streams.items()}
    before, after = load(before_path), load(after_path)
    pmi = "Contents/PMISemanticDataDB"
    if pmi not in after:      # a source with a dimension already (PMI in before) gives a second-dimension resource
        raise SystemExit("not a dimension-adding transition")
    with zipfile.ZipFile(out, "x", zipfile.ZIP_DEFLATED) as z:
        for name in DELTA + tuple(extra):
            info = zipfile.ZipInfo("delta/" + name + ".json", (2026, 12, 4, 0, 0, 0))
            z.writestr(info, json.dumps(merged(before[name], after[name]), separators=(",", ":")), zipfile.ZIP_DEFLATED)
        for name, src in [(n, before) for n in STAGE_BEFORE] + [(n, after) for n in STAGE_AFTER]:
            info = zipfile.ZipInfo("stage/" + name, (2026, 12, 4, 0, 0, 0))
            z.writestr(info, src[name], zipfile.ZIP_DEFLATED)


if __name__ == "__main__":
    main(*sys.argv[1:])
