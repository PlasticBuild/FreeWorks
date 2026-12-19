# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sketches made only of converted entities (Convert Entities of another sketch's outline).

A sketch whose every curve was converted keeps a record list of its POINTS only: the usual list
header (point count, object id) and point records, but no curve records after them. Each end
point names the curves it joins by handle (a handle class tag, the curve's id in this sketch, then
``ff ff ff ff``); a centre point names none. The curves themselves are not stored in the sketch:
they are references to the source entities.

The geometry is rebuilt from those references: every handle (tag, id) is one curve, with the end
points that name it. Its shape is the source sketch's entity between the same two points: a line,
or an arc (one or several stored arcs on one circle, joined) whose centre is one of this sketch's
points. The source is the other sketch of the part whose entities cover every point of this one;
when the converted sketch's own support plane is unresolved it lies in the source's plane (the
points are the source's points in the same sketch coordinates). Nothing is guessed from names,
dimensions or the stored solid: a sketch whose handles cannot all be matched to the source's
entities is left as it was.

Switch: User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles ConvertedSketchRefs
(default True), env FW_CONVERTED_SKETCH_REFS=0 turns it off.
"""
from __future__ import annotations

import math
import os
import struct

from . import legacy_markers as _lm

UNRESOLVED = "sketch support plane is unresolved"
_TOL = 1.0e-6          # mm: points are copies of the source's doubles
_MAX_POINTS = 512


def _on():
    env = os.environ.get("FW_CONVERTED_SKETCH_REFS")
    if env is not None:
        return env not in ("0", "false", "False", "")
    try:
        import FreeCAD as App
        return App.ParamGet("User parameter:BaseApp/Preferences/Mod/FreeWorks/SolidWorksFiles").GetBool(
            "ConvertedSketchRefs", True)
    except Exception:
        return True


def _same(a, b):
    return math.dist(a[:2], b[:2]) <= _TOL


def point_only_lists(payload):
    """[(header head, [(point head, (x, y, 0) mm, [(tag, id), ...]), ...])] for record lists of points with no
    curve records after them."""
    heads = _lm._record_heads(payload)
    out = []
    index = 0
    while index < len(heads):
        head = heads[index]
        header = head - 14
        if header < 0 or head < 4:
            index += 1
            continue
        count = _lm._u32(payload, header)
        oid = _lm._u32(payload, header + 10)
        if (not 1 <= count <= _MAX_POINTS or _lm._u16(payload, header + 4) != 0 or _lm._u16(payload, header + 8) != 0
                or oid in (0, _lm._SENTINEL32) or oid != _lm._u32(payload, head - 4) or index + count > len(heads)):
            index += 1
            continue
        points = heads[index:index + count]
        if not all(_lm._point_record(payload, p) for p in points):
            index += 1
            continue
        run = []
        for curve in heads[index + count:]:
            if _lm._curve_fields(payload, curve) is not None:
                run = None      # an ordinary list with real curves (legacy_markers reads it)
                break
            if not _lm._external_record(payload, curve):
                break
            run.append(curve)
        if run is None:
            index += 1
            continue
        after = heads[index + count] if index + count < len(heads) else None
        rows = []
        for n, p in enumerate(points):
            at = _lm._point_coordinates(payload, p)
            if at is None:
                rows = None
                break
            end = points[n + 1] if n + 1 < len(points) else (after if after is not None else min(len(payload), p + 400))
            rows.append((p, at, _handles(payload, _lm._record_fields(payload, p) + 18, end)))
        if rows:
            out.append((head, rows))
        index += count + len(run)
    return out


def _handles(payload, start, end):
    """(class tag, id) of each curve handle in a point record's tail."""
    found = []
    at = start
    while at + 8 <= end:
        tag = struct.unpack_from("<H", payload, at)[0]
        if tag & 0x8000 and tag != 0xFFFF and payload[at + 4:at + 8] == b"\xff\xff\xff\xff":
            found.append((tag, struct.unpack_from("<H", payload, at + 2)[0]))
            at += 8
            continue
        at += 1
    return found


def _arc_chain(source, a, b, centres):
    """The source arcs on one circle (centre among centres) that run from a to b, joined, or None."""
    arcs = [s for s in source if s.get("kind") == "arc" and not s.get("construction") and not s.get("full_circle")]
    for c in centres:
        ring = [s for s in arcs if _same(s["center"], c)]
        if not ring:
            continue
        # walk from a along joined arcs until b
        for first in ring:
            for flip in (False, True):
                s0, e0 = (first["end"], first["start"]) if flip else (first["start"], first["end"])
                if not _same(s0, a):
                    continue
                used, cur, chain = {id(first)}, e0, [first]
                while not _same(cur, b):
                    nxt = None
                    for s in ring:
                        if id(s) in used:
                            continue
                        if _same(s["start"], cur):
                            nxt, cur = s, s["end"]
                        elif _same(s["end"], cur):
                            nxt, cur = s, s["start"]
                        if nxt is not None:
                            break
                    if nxt is None:
                        break
                    used.add(id(nxt))
                    chain.append(nxt)
                if _same(cur, b):
                    return chain, c
    return None


def _joined_arc(chain, centre, a, b):
    """One arc from a to b through the chain's arcs (same circle)."""
    r = math.dist(a[:2], centre[:2])
    # direction: the sense in which the chain turns from a (counter-clockwise = 1)
    first = chain[0]
    mid_ang = None
    for s in chain:
        # a point inside the first arc: the midpoint angle of its own sweep
        sa = math.atan2(s["start"][1] - centre[1], s["start"][0] - centre[0])
        ea = math.atan2(s["end"][1] - centre[1], s["end"][0] - centre[0])
        d = s.get("direction", 1)
        sweep = (ea - sa) % (2 * math.pi) if d > 0 else -((sa - ea) % (2 * math.pi))
        mid_ang = sa + sweep / 2
        break
    aa = math.atan2(a[1] - centre[1], a[0] - centre[0])
    ccw = ((mid_ang - aa) % (2 * math.pi)) < math.pi
    return {"kind": "arc", "construction": False, "center": list(centre[:2]) + [0.0], "start": list(a[:2]) + [0.0],
            "end": list(b[:2]) + [0.0], "radius": r, "full_circle": False, "direction": 1 if ccw else -1}


def rebuild(rows, source):
    """Segments for a point-only converted sketch from the source sketch's segments, or None."""
    pts = [at for _h, at, _hs in rows]
    curves = {}
    for _h, at, hs in rows:
        for key in hs:
            curves.setdefault(key, []).append(at)
    if not curves or any(len(v) != 2 for v in curves.values()):
        return None
    loose = [at for _h, at, hs in rows if not hs]            # centre points
    lines = [s for s in source if s.get("kind") == "line" and not s.get("construction")]
    taken = set()
    out = []
    pending = []
    for key in sorted(curves):
        a, b = curves[key]
        options = []
        for s in lines:
            if (_same(s["start"], a) and _same(s["end"], b)) or (_same(s["start"], b) and _same(s["end"], a)):
                options.append(("line", s))
        found = _arc_chain(source, a, b, loose) or _arc_chain(source, b, a, loose)
        if found is not None:
            options.append(("arc", found))
        if not options:
            return None
        pending.append((key, a, b, options))
    # each source entity once: curves with one option first, then the rest take what is left
    pending.sort(key=lambda p: len(p[3]))
    for key, a, b, options in pending:
        pick = next((o for o in options if _okey(o) not in taken), None)
        if pick is None:
            return None
        taken.add(_okey(pick))
        if pick[0] == "line":
            out.append({"kind": "line", "construction": False, "start": list(a[:2]) + [0.0], "end": list(b[:2]) + [0.0]})
        else:
            chain, centre = pick[1]
            start, end = (a, b) if _same(chain[0]["start"], a) or _same(chain[0]["end"], a) else (b, a)
            out.append(_joined_arc(chain, centre, start, end))
    # every point is an end of a rebuilt curve or the centre of a rebuilt arc
    for p in pts:
        if not any(_same(p, s.get("start", p)) or _same(p, s.get("end", p)) or _same(p, s.get("center", (1e30, 1e30)))
                   for s in out):
            return None
    return out


def _okey(option):
    if option[0] == "line":
        return ("line", id(option[1]))
    return ("arc",) + tuple(sorted(id(s) for s in option[1][0]))


def _covers(source, pts):
    defining = []
    for s in source:
        for k in ("start", "end", "center"):
            if k in s:
                defining.append(s[k])
    return all(any(_same(p, d) for d in defining) for p in pts)


def annotate(tree, payload, names):
    """Give each converted-only sketch (no segments, a point-only record list in its own region) its geometry."""
    if not payload or not _on():
        return
    features = tree.get("features") or []
    empty = [f for f in features if f.get("type") == "ProfileFeature" and not (f.get("sketch") or {}).get("segments")]
    if not empty:
        return
    lists = point_only_lists(payload)
    if not lists:
        return
    ordered = sorted(names, key=lambda n: n.offset)
    offsets = [n.offset for n in ordered]
    import bisect
    for f in empty:
        try:
            _annotate_one(f, features, lists, ordered, offsets, tree, bisect)
        except Exception:      # r2 (review S2): this sketch stays as it was read; the others go on
            continue


def _annotate_one(f, features, lists, ordered, offsets, tree, bisect):
    """Rebuild one empty sketch; the tree is changed only once every value is ready."""
    if True:
        for head, rows in lists:
            i = bisect.bisect_right(offsets, head) - 1
            # the list belongs to the sketch whose name record comes last before it (feature names only)
            owner = next((ordered[j].value for j in range(i, max(-1, i - 6), -1)
                          if any(g.get("name") == ordered[j].value for g in features)), None)
            if owner != f.get("name"):
                continue
            pts = [at for _h, at, _hs in rows]
            sources = [g for g in features if g is not f and g.get("type") == "ProfileFeature"
                       and (g.get("sketch") or {}).get("segments") and _covers(g["sketch"]["segments"], pts)]
            built = None
            for g in sources:
                built = rebuild(rows, g["sketch"]["segments"])
                if built is not None:
                    break
            if built is None:
                continue
            for n, seg in enumerate(built):
                seg["index"] = n
            old = f.get("sketch") or {}
            unresolved = [e for e in tree.get("errors", []) if e.get("where") == f.get("name") and e.get("error") == UNRESOLVED]
            to_model = old.get("to_model")
            if not to_model or unresolved:
                src = g["sketch"].get("to_model")
                if not src:
                    continue           # no frame to place it on: leave the sketch as read
                to_model = dict(src)
            sketch = dict(old)
            sketch["segments"] = built
            sketch.setdefault("points", [{"index": n, "at": list(p)} for n, p in enumerate(pts)])
            sketch.setdefault("relations", [])
            sketch.setdefault("dimensions", [])
            sketch["to_model"] = to_model
            sketch["converted_from"] = g.get("name")
            f["sketch"] = sketch
            for e in unresolved:
                tree["errors"].remove(e)
            break
