# SPDX-License-Identifier: LGPL-2.1-or-later
"""Learn which bytes of SOLIDWORKS's detail-view inserts depend on the drawing (developer tool).

    python tools/learn_detail_fields.py samples.json out.json

samples.json: [{"before": W00.SLDDRW, "after": W12-or-W13 (center marks removed), "part": title,
                "circle": [cx, cy, r], "centre": [x, y] (view centre on the sheet), "scale": s}, ...]
For every byte that differs between samples, finds a rule that explains it in all of them:
  copy  - the same bytes as the parent view's object of the same class (n-th in the parent), same body offset;
  value - a double from the detail's parameters (see FORMULAS);
and reports what stays unexplained."""
import json
import struct
import sys

sys.path.insert(0, ".")
from swfiles.sldasm import container            # noqa: E402
from swfiles.slddrw import adddetail as ad      # noqa: E402
from swfiles.slddrw.mfc import extract          # noqa: E402

BOX = 4184      # unused here; the formulas take the parent's model box through copy rules


def body_start(data, at):
    if data[at:at + 2] == b"\xff\xff":
        return at + 6 + struct.unpack_from("<H", data, at + 4)[0]
    return at + 2


def sample(s):
    A = container.read(s["before"]).get("Contents/Definition")
    B = container.read(s["after"]).get("Contents/Definition")
    da, ra, db, rb, blocks, bmap = extract.extract(A, B)
    par, lo, hi, vs = ad.parent_info(ra, da, "Drawing View1")
    fe = [o for k, o, ow in ra.notes if k == "view_features_end" and ow == par][0]
    out = {"blocks": {}, "objs": {}, "parent": []}
    for bl in blocks:
        blk = bl["block"]
        # instance names normalized so every sample has the same layout
        strings = [(o, "instance") for o, t in _cstrings(blk) if t.lower().startswith(s["part"].lower() + "-")]
        blk2, shift = ad._patch(blk, [], strings, {"instance": "X"}, 0)
        out["blocks"][bl["name"]] = blk2
        out.setdefault("sites", {})[bl["name"]] = {shift(o) + q for o, sym in bl["sites"] for q in (0, 1, 2, 3)
                                                   if not sym.startswith("class:") and (q < 2 or sym.startswith("u32:"))}
        out["objs"][bl["name"]] = [(shift(o) + 2, sym[6:]) for o, sym in sorted(bl["sites"]) if sym.startswith("class:")]
    for x, c, oi in sorted((o, c, oi) for oi, (c, o) in ra.objects.items()):
        if lo <= x < hi:
            out["parent"].append((c, body_start(da, x)))
    out["host"] = da
    out["fe"] = fe
    out["cm"] = parent_marks(ra, da, lo, hi)
    return out


def _cstrings(block):
    import re
    res = []
    for m in re.finditer(rb"\xff\xfe\xff(.)", block, re.S):
        n = m.group(1)[0]
        raw = block[m.end():m.end() + 2 * n]
        if n and len(raw) == 2 * n:
            try:
                res.append((m.start(), raw.decode("utf-16le")))
            except UnicodeDecodeError:
                pass
    return res


def parent_marks(r, data, lo, hi):
    """Number of center marks in the parent view (low half of its center mark list count)."""
    return sum(struct.unpack_from("<I", data, o)[0] & 0xffff for k, o, _w in r.notes if k == "cmark_count" and lo <= o < hi)


def model_box(host, fe):
    """The parent view's stored model box (centre, max, min: 3 doubles each) at its view tail (fe + 467)."""
    v = struct.unpack_from("<9d", host, fe + 467)
    return v[0:3], v[3:6], v[6:9]


def params(s, margin, box=None, ps=None):
    cx, cy, r = s["circle"]; dx, dy = s["centre"]; sc = s["scale"]
    ox, oy = dx - sc * cx, dy - sc * cy
    v = {"cx": cx, "cy": cy, "cy+r": cy + r, "dx": dx, "dy": dy, "ox": ox, "oy": oy, "-ox/s": -ox / sc, "-oy/s": -oy / sc,
         "1/s": 1 / sc, "s": sc}
    b = 1.2 * sc * r; a = b + margin
    v.update({"out_x0": dx - a, "out_y0": dy - a, "out_x1": dx + a, "out_y1": dy + a,
              "box_x0": dx - b, "box_y0": dy - b, "box_x1": dx + b, "box_y1": dy + b})
    if box:
        (c0, c1, c2), (M0, M1, M2), (m0, m1, m2) = box
        v.update({"ox-s*c0": ox - sc * c0, "oy-s*c1": oy - sc * c1, "-s*c2": -sc * c2,
                  "ox+s*(m0-c0)": ox + sc * (m0 - c0), "oy+s*(m1-c1)": oy + sc * (m1 - c1),
                  "ox+s*(M0-c0)": ox + sc * (M0 - c0), "oy+s*(M1-c1)": oy + sc * (M1 - c1),
                  "margin_x": sc * 0.0375 * (M0 - m0) / ps, "margin_y": sc * 0.0375 * (M1 - m1) / ps,
                  "c2": c2, "-c2": -c2, "c0": c0, "c1": c1})
    return v


def main(spec, out_path):
    specs = json.load(open(spec))
    S = [sample(s) for s in specs]
    rules = {"copy": [], "value": [], "unexplained": []}
    for name in S[0]["blocks"]:
        bl = [x["blocks"][name] for x in S]
        assert len({len(b) for b in bl}) == 1, (name, [len(b) for b in bl])
        n = len(bl[0])
        varying = [i for i in range(n) if len({b[i] for b in bl}) > 1]
        tagged = {t - 2 + q for t, _c in S[0]["objs"][name] for q in (0, 1)}
        varying = [i for i in varying if i not in tagged and i not in S[0]["sites"][name]]
        done = set()
        objs = S[0]["objs"][name]
        # copy rules: per new object, per parent object of its class
        for j, (bstart, cls) in enumerate(objs):
            bend = objs[j + 1][0] - 2 if j + 1 < len(objs) else n
            mine = [i for i in varying if bstart <= i < bend and i not in done]
            if not mine:
                continue
            k_max = min(sum(1 for c, _b in x["parent"] if c == cls) for x in S)
            for k in range(k_max):
                for i in mine:
                    if i in done:
                        continue
                    rel = i - bstart
                    ok = True
                    for x, b in zip(S, bl):
                        pb = [bb for c, bb in x["parent"] if c == cls][k]
                        if x["host"][pb + rel] != b[x["objs"][name][j][0] + rel]:
                            ok = False; break
                    if ok:
                        rules["copy"].append((name, j, cls, k, rel)); done.add(i)
        # copy from the parent's view tail (fe-relative), 8-byte windows
        for i in range(n - 7):
            if not any(q in varying and q not in done for q in range(i, i + 8)):
                continue
            for d in range(-4000, 1200):
                if all(0 <= x["fe"] + d and x["host"][x["fe"] + d:x["fe"] + d + 8] == b[i:i + 8] for x, b in zip(S, bl)):
                    rules.setdefault("tail", []).append((name, i, d)); done.update(range(i, i + 8)); break
        # value rules: doubles
        for i in range(n - 7):
            if not any(q in varying and q not in done for q in range(i, i + 8)):
                continue
            vals = [struct.unpack_from("<d", b, i)[0] for b in bl]
            P = [params(sp, sp.get("margin", 0.00594), model_box(x["host"], x["fe"]), sp["parent_scale"])
                 for sp, x in zip(specs, S)]
            hit = None
            for key in P[0]:
                if all(abs(pp[key] - v) < 1e-7 for pp, v in zip(P, vals)):
                    hit = (key, 0.0); break
            if hit is None:
                for key in ("dx", "dy", "c0", "c1", "cx", "cy", "out_y0", "out_y1", "out_x0", "out_x1"):
                    if key not in P[0]:
                        continue
                    k0 = vals[0] - P[0][key]
                    if abs(k0) < 1 and all(abs(pp[key] + k0 - v) < 1e-7 for pp, v in zip(P, vals)):
                        hit = (key, k0); break
            if hit:
                rules["value"].append((name, i, hit[0], hit[1])); done.update(range(i, i + 8))
        # small counts that follow the parent's center marks: v = a + b * marks
        for i in varying:
            if i in done:
                continue
            for b_ in (1, 8):
                a_ = bl[0][i] - b_ * S[0]["cm"]
                if all(b[i] == a_ + b_ * x["cm"] for x, b in zip(S, bl)) and len({x["cm"] for x in S}) > 1:
                    rules.setdefault("marks", []).append((name, i, a_, b_)); done.add(i); break
        rest = [i for i in varying if i not in done]
        runs = []
        for i in rest:
            if runs and i - runs[-1][1] <= 1: runs[-1][1] = i
            else: runs.append([i, i])
        rules["unexplained"] += [(name, a, b - a + 1, [x["blocks"][name][a:b + 1].hex() for x in S]) for a, b in runs]
    # merge copy rules into runs
    merged = []
    for r in sorted(rules["copy"]):
        if merged and merged[-1][:4] == list(r[:4]) and merged[-1][4] + merged[-1][5] == r[4]:
            merged[-1][5] += 1
        else:
            merged.append(list(r) + [1])
    rules["copy"] = merged
    json.dump(rules, open(out_path, "w"), indent=0)
    print("copy runs", len(merged), "value", len(rules["value"]), "unexplained runs", len(rules["unexplained"]))
    for u in rules["unexplained"]:
        print("  ", u[0], u[1], u[2], u[3][:4])


if __name__ == "__main__":
    main(*sys.argv[1:3])
