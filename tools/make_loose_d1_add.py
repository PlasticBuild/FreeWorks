# SPDX-License-Identifier: LGPL-2.1-or-later
"""Build-time only: derive the bundled first-D1 record delta from one measured native transition.

    python -I tools/make_loose_d1_add.py <undimensioned.SLDPRT> <same-part-with-D1.SLDPRT> <out.bin>
    python -I tools/make_loose_d1_add.py --readd <D1-deleted.SLDPRT> <same-part-D1-re-added.SLDPRT> <out.bin>

The runtime writer (swfiles/native_loose_d1_create.py) never opens these files.  It reads only the resource this
script writes, guarded by its sha256.  The resource holds:
  delta/<stream>.json  edit hunks (offset, removed length, inserted hex, 16-byte left context hex, removed hex) for
                       ResolvedFeatures, Config-0 and KeyWords;
  stage/<stream>       the display-list layout SOLIDWORKS writes when a D1 exists, plus the records the existing
                       FreeWorks geometry writer needs to re-fit that layout to the user's sketch.
"""
import difflib, json, sys, zipfile
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from swfiles.native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, codecs  # noqa: E402

DELTA = (HISTORY, CONFIG, KEYWORDS)
DISPLAY = "Contents/DisplayLists"
# before-state streams the geometry writer reads (unchanged by adding D1) and after-state streams (changed by it)
STAGE_BEFORE = (LIGHTWEIGHT, PARTITION, "ModelStamps")
STAGE_AFTER = (HISTORY, HEADER, DISPLAY)


def hunks(before, after):
    sm = difflib.SequenceMatcher(None, before, after, autojunk=False)
    return [[i1, i2 - i1, after[j1:j2].hex(), before[max(0, i1 - 16):i1].hex(), before[i1:i2].hex()]
            for tag, i1, i2, j1, j2 in sm.get_opcodes() if tag != "equal"]


def main(before_path, after_path, out, readd=False):
    codec = codecs()[0]
    load = lambda p: {k: v.expanded for k, v in codec["parse_archive"](Path(p).read_bytes()).streams.items()}
    before, after = load(before_path), load(after_path)
    pmi = "Contents/PMISemanticDataDB"
    if readd:
        if pmi not in before or pmi not in after or len(after[HISTORY]) <= len(before[HISTORY]):
            raise SystemExit("not a deleted-D1 -> re-added-D1 transition")
    elif pmi in before or pmi not in after:
        raise SystemExit("not an undimensioned -> D1 transition")
    with zipfile.ZipFile(out, "x", zipfile.ZIP_DEFLATED) as z:
        for name in DELTA:
            info = zipfile.ZipInfo("delta/" + name + ".json", (2026, 12, 4, 0, 0, 0))
            z.writestr(info, json.dumps(hunks(before[name], after[name]), separators=(",", ":")), zipfile.ZIP_DEFLATED)
        for name, src in [] if readd else [(n, before) for n in STAGE_BEFORE] + [(n, after) for n in STAGE_AFTER]:
            info = zipfile.ZipInfo("stage/" + name, (2026, 12, 4, 0, 0, 0))
            z.writestr(info, src[name], zipfile.ZIP_DEFLATED)


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if a != "--readd"]
    main(*args[:3], readd="--readd" in sys.argv)
