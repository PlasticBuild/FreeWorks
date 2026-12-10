# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save As .SLDDRW: the sheet scale changed (EXPERIMENTAL, OFF: ENABLED = False).

Until SOLIDWORKS's own saves of this edit are measured (drwsheet-w01: W46 sheet scale doubled, W47 halved, W48 with
the front view on its own scale) and an open check passes, saveguard keeps refusing the edit in plain words.

What the file holds, measured on the 712-drawing corpus (124 one-sheet drawings, every sheet scale):
- KeyWords: <ScaleNumerator>/<ScaleDenominator> in the sheet's element;
- the sheet's 1/scale as a double at moAbsoluteRefPlnData_c #0 +101 and at moUnitComponent_c #1 +124 (all 124);
- every view that follows the sheet scale keeps it as (numerator, denominator) in its centre record (the record
  the view-scale writer already edits), and its own placement/outline/scale slots.
Draft plan (to be checked byte for byte against W46/W47 with tools/sheetscale_compare.py):
- every model view whose custom-scale flag is clear is rescaled by the view-scale writer (projected views follow
  their parent, as in SOLIDWORKS), then its custom-scale flag is put back (it still follows the sheet);
- every following view's (numerator, denominator) = the sheet's new ratio;
- the two sheet doubles and KeyWords get the new ratio.
Refused: drawings with more than one sheet, views other than model/projected views on the sheet, a sheet record
that is not the measured one."""
import re
import struct
from fractions import Fraction

from ..sldasm import container
from . import reader, writer
from .mfc import renumber

ENABLED = False
DEFINITION = "Contents/Definition"
KEYWORDS = reader.KEYWORDS
PAIR_AT = 760
SHEET_DOUBLES = (("moAbsoluteRefPlnData_c", 0, 101), ("moUnitComponent_c", 1, 124))


class SheetScaleRefused(Exception):
    pass


def _require(ok, why):
    if not ok:
        raise SheetScaleRefused(why)


def ratio_of(scale):
    r = Fraction(scale).limit_denominator(10000)
    _require(abs(r.numerator / r.denominator - scale) < 1e-9,
             "use a sheet scale that is a ratio of whole numbers, such as 1:3")
    return float(r.numerator), float(r.denominator)


def _sheet_double_offsets(d):
    r = renumber.walk(d)
    objs = sorted(r.objects.values(), key=lambda co: co[1])
    out = []
    for cls, nth, rel in SHEET_DOUBLES:
        hits = [o for c, o in objs if c == cls]
        _require(len(hits) > nth, "the sheet record is not the measured one (%s)" % cls)
        out.append(hits[nth] + rel)
    return out


def _follows_sheet(streams, layout, v):
    """True when a model view takes the sheet scale (its custom-scale flag, writer.CUSTOM_SCALE_AT, is clear)."""
    at = writer._orientation_at(streams, layout, v) + writer.CUSTOM_SCALE_AT
    word = struct.unpack_from("<H", streams[DEFINITION], at)[0]
    return not word & 8, at


def _centre_pair(data, streams, layout, v, pair):
    """Offset of the view's (numerator, denominator): a model view's centre record; a projected view has no
    orientation-anchored record: its moUnitComponent_c +760 (as the model views' centre records on the corpus)."""
    if v.get("kind") == "model":
        o = writer._orientation_at(streams, layout, v)
        at = reader.centre_record(data, o, 100.0, 100.0)
        _require(at is not None, "view %s: its scale record was not found" % v["name"])
        return at + 24
    lo, hi = writer._segment(layout, len(data), v["name"])
    r = renumber.walk(data)
    hits = [o + PAIR_AT for c, o in r.objects.values() if c == "moUnitComponent_c" and lo <= o < hi
            and o + PAIR_AT + 16 <= len(data) and struct.unpack_from("<2d", data, o + PAIR_AT) == tuple(pair)]
    _require(len(hits) == 1, "view %s: its scale record was not found (%d copies)" % (v["name"], len(hits)))
    return hits[0]


def plan(raw, layout, new_scale, source="drawing"):
    """(payload bytes, report) with the only sheet's scale set to ``new_scale`` (a float, sheet/model)."""
    _require(ENABLED, "sheet scale is not saved yet")
    _require(len(layout["sheets"]) == 1, "changing the sheet scale is saved only on drawings with one sheet")
    sheet = layout["sheets"][0]
    num0, den0 = sheet["scale_ratio"]
    s0 = num0 / den0
    num1, den1 = ratio_of(new_scale)
    q = (num1 / den1) / s0
    arch = container.parse(raw)
    streams = {n: arch.get(n) for n in (DEFINITION,)}
    d0 = streams[DEFINITION]
    views = [v for v in layout["views"] if v.get("sheet", sheet["name"]) == sheet["name"]]
    _require(all(v.get("kind") in ("model", "projected") for v in views),
             "the sheet holds views other than model and projected views; its scale is not saved yet")
    follow, flags, scales = [], {}, {}
    for v in views:
        if v.get("kind") != "model":
            continue
        yes, at = _follows_sheet(streams, layout, v)
        if yes:
            _require(abs(v["scale"] - s0) < 1e-12, "view %s follows the sheet but has another scale" % v["name"])
            follow.append(v)
            flags[v["name"]] = at
            scales[v["name"]] = v["scale"] * q
    names = {v["name"] for v in follow}
    followers = follow + [v for v in views if v.get("kind") == "projected" and v.get("parent") in names]
    pairs = {}
    for v in followers:
        at = _centre_pair(d0, streams, layout, v, (num0, den0))
        _require(struct.unpack_from("<2d", d0, at) == (num0, den0),
                 "view %s: its scale record does not hold the sheet scale" % v["name"])
        pairs[v["name"]] = at
    sheet_at = _sheet_double_offsets(d0)
    for at in sheet_at:
        _require(abs(struct.unpack_from("<d", d0, at)[0] - 1 / s0) < 1e-15, "the sheet record is not the measured one")
    kw = arch.get(KEYWORDS)
    pat = re.compile(rb'(<Sheet id="[^"]*" Name="' + re.escape(sheet["name"].encode("utf-8")) +
                     rb'"[^>]*>.*?<ScaleDenominator id="">)([0-9.]+)(</ScaleDenominator><ScaleNumerator id="">)'
                     rb'([0-9.]+)(</ScaleNumerator>)', re.S)
    m = pat.search(kw)
    _require(m is not None, "the searchable sheet scale was not found")

    payload, report = writer.build(raw, source, view_scales=scales) if scales else (raw, {})
    out = container.parse(payload)
    d = bytearray(out.get(DEFINITION))
    for name, at in flags.items():              # still follows the sheet: put the flag back as it was
        d[at:at + 4] = d0[at:at + 4]
    for name, at in pairs.items():
        d[at:at + 16] = struct.pack("<2d", num1, den1)
    for at in sheet_at:
        d[at:at + 8] = struct.pack("<d", den1 / num1)
    kw2 = kw[:m.start(2)] + b"%.6f" % den1 + m.group(3) + b"%.6f" % num1 + kw[m.end(4):]
    payload = container.repack(out, {DEFINITION: bytes(d), KEYWORDS: kw2})
    back = reader.read_streams(container.parse(payload).get, source)
    _require(back["sheets"][0]["scale_ratio"] == (num1, den1), "readback of the sheet scale failed")
    got = {v["name"]: v["scale"] for v in back["views"]}
    for v in followers:
        _require(abs(got[v["name"]] - v["scale"] * q) < 1e-12, "readback of view %s scale failed" % v["name"])
    renumber.walk(bytes(d))
    report = dict(report or {}, sheet_scale=(num1, den1), followers=sorted(v["name"] for v in followers))
    return payload, report
