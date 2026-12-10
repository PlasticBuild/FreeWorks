# SPDX-License-Identifier: LGPL-2.1-or-later
"""Sweep, Loft, Dome and Shell rows of native SLDPRT files saved by SOLIDWORKS 2025.

2025 files list every feature under the generic history tag "Feature" and keep the class only as
the display kind ("Sweep", "Cut-Sweep", "Loft", "Cut-Loft", "Dome", "Shell"). These rows reached the
rebuilder as type "Feature", which it did not build. This pass gives them the type names the
rebuilder knows, plus what 2025 stores for them:

- Sweep with a circular profile: no profile sketch, the diameter is D3 ("<MOD-DIAM>20").
- Loft: the history names only the last profile. The other profiles are the sketches just before
  it that no feature uses. When there are none, the loft starts on a face of the body, and the
  rebuilder looks for that face. Where the named profile and such a sketch are each one circle,
  a sketch whose plane is not parallel to the named one is not a profile (ValveTransparentPart2
  Loft3 took Sketch51, a D10 circle on the top face, for its first profile). The order in the tree
  does not settle it: there, Loft3's first profile is Sketch32, written before Loft1, and Loft1
  starts on a face. So each such loft also gets loft_profile_candidates: every earlier unused
  one-circle sketch coaxial with the named circle, nearest first, then "face". The rebuilder
  tries them against the stored solid.
- Dome and Shell: the selected faces are not decoded yet, so the rebuilder searches the planar
  faces of the body. Each result must still match the stored solid.
- Helper lines in extrude and cut sketches: 2025 keeps a dimensioned helper line (from the origin to a
  circle centre, or between two hole centres) as an ordinary line (record selector 0x44). In a sketch
  that only extrudes or cuts, a line with a loose end cannot be part of any closed region, so such
  lines are made construction lines (CrutchPart1 Sketch4, CrutchPart2 Sketch30). An open chain with
  exactly two loose ends gets the straight line that closes it (ValveBlue Sketch3, PhoneStand Sketch3:
  one closing line of the profile is not in the file's sketch records). The rebuilt result must still
  match the stored solid.
"""

from __future__ import annotations

import math
import re

from .planes_2025 import _local_origin

FIRST_2025 = 18000
_NUMBER = re.compile(r"^\s*(?:<MOD-DIAM>)?\s*(-?\d+(?:\.\d+)?)\s*(mm)?\s*$")


def _length(item: dict, key: str, units: str | None) -> float | None:
    """A length dimension in mm: the stored metres when present, else the shown text in mm."""
    rows = [d for d in item.get("dimensions", ()) if d.get("name") == f"{key}@{item['name']}"]
    if len(rows) != 1:
        return None
    row = rows[0]
    match = _NUMBER.match(str(row.get("text", "")))
    if match is None:
        return None
    shown = float(match.group(1))
    system = row.get("system_value")
    if system is not None:
        value = system * 1000.0
        if abs(value - shown) > 1e-6 * max(1.0, abs(shown)):
            return None         # not a mm dimension, or the text and the value disagree
        return value if value > 0 else None
    if units not in (None, "mm", "millimeter", "millimeters"):
        return None
    return shown if shown > 0 else None


def _key(point) -> tuple[float, float]:
    return (round(point[0], 6), round(point[1], 6))


def _open_ends(segments: list[dict], live: set[int]) -> dict[tuple[float, float], list[int]]:
    ends: dict[tuple[float, float], list[int]] = {}
    for i in live:
        for point in (segments[i]["start"], segments[i]["end"]):
            ends.setdefault(_key(point), []).append(i)
    return ends


def _profile_curves(segments: list[dict]) -> set[int]:
    return {i for i, seg in enumerate(segments)
            if not seg.get("construction") and not seg.get("full_circle") and seg.get("kind") in ("line", "arc")
            and "start" in seg and "end" in seg}


def loose_lines(segments: list[dict]) -> list[int]:
    """Indexes of non-construction lines that end loose: an end shared with no other curve end, after
    repeatedly taking such lines away. Full circles and construction curves do not count as ends."""
    live = _profile_curves(segments)
    removed = []
    while True:
        ends = _open_ends(segments, live)
        loose = [i for i in sorted(live) if segments[i]["kind"] == "line" and (
            len(ends[_key(segments[i]["start"])]) == 1 or len(ends[_key(segments[i]["end"])]) == 1)]
        if not loose:
            return removed
        removed += loose
        live -= set(loose)


def repair_profile(segments: list[dict]) -> tuple[list[int], list[dict]] | None:
    """(helper line indexes, closing lines) that make every non-construction curve of an extrude/cut
    sketch part of a closed loop, or None when that takes anything else.

    - A line touching no other curve end at either end is a helper (dimension) line -> construction.
    - A line whose two ends each already join two other curves is surplus -> construction.
    - An open chain of two or more curves whose two loose ends are the only loose ends of that chain
      is missing its closing line (2025 ValveBlue Sketch3, PhoneStand Sketch3): a straight line joins them.
    """
    live = _profile_curves(segments)
    if not live:
        return None
    ends = _open_ends(segments, live)
    helpers = [i for i in sorted(live) if segments[i]["kind"] == "line"
               and len(ends[_key(segments[i]["start"])]) == 1 and len(ends[_key(segments[i]["end"])]) == 1]
    live -= set(helpers)
    ends = _open_ends(segments, live)
    # a line whose two ends both meet two other curves duplicates part of a closed loop
    # (ValveBlue Sketch3: two records with misplaced points): it is not part of the profile
    surplus = [i for i in sorted(live) if segments[i]["kind"] == "line"
               and len(ends[_key(segments[i]["start"])]) == 3 and len(ends[_key(segments[i]["end"])]) == 3]
    for i in surplus:
        ends = _open_ends(segments, live)
        if len(ends[_key(segments[i]["start"])]) == 3 and len(ends[_key(segments[i]["end"])]) == 3:
            live.discard(i)
            helpers.append(i)
    ends = _open_ends(segments, live)
    if any(len(users) > 2 for users in ends.values()):
        return None                              # branching: not a plain open chain
    loose = [point for point, users in ends.items() if len(users) == 1]
    closing = []
    if loose:
        # pair the loose ends along each chain
        seen: set[int] = set()
        for point in loose:
            first = ends[point][0]
            if first in seen:
                continue
            chain, here, current = [first], point, first
            while True:
                seen.add(current)
                seg = segments[current]
                other = _key(seg["end"]) if _key(seg["start"]) == here else _key(seg["start"])
                nxt = [i for i in ends[other] if i != current]
                if not nxt:
                    break
                here, current = other, nxt[0]
                chain.append(current)
            if len(chain) < 2 or other == point:
                return None
            closing.append({"kind": "line", "construction": False,
                            "start": [point[0], point[1], 0.0], "end": [other[0], other[1], 0.0],
                            "native_closing_line": True})
    if not helpers and not closing:
        return None
    return helpers, closing


def _on_segment(point, seg, tol=1e-6) -> bool:
    (x, y), (ax, ay), (bx, by) = point, seg["start"][:2], seg["end"][:2]
    dx, dy = bx - ax, by - ay
    length2 = dx * dx + dy * dy
    if length2 < tol * tol:
        return False
    t = ((x - ax) * dx + (y - ay) * dy) / length2
    if t < -tol or t > 1 + tol:
        return False
    return abs((x - ax) * dy - (y - ay) * dx) / length2 ** 0.5 <= tol


def outline_split(segments: list[dict]) -> tuple[list[int], list[int], list[dict]] | None:
    """(lines to make construction, construction lines to use, new lines) for a cut sketch that redraws
    the face outline as one closed loop of lines and splits it with one open chain of lines whose two ends
    lie on that outline (2025 PhoneStand Sketch3: rectangle + a 30-degree chamfer line and a notch).
    The cut takes the smaller side of the chain. A construction line that runs from a chain end to the
    outline extends the chain (PhoneStand's chamfer line is stored as construction). Where a chain line
    runs along the outline the two cancel, so the side splits into separate loops."""
    live = _profile_curves(segments)
    if not live or any(segments[i]["kind"] != "line" for i in live):
        return None
    ends = _open_ends(segments, live)
    if any(len(users) > 2 for users in ends.values()):
        return None
    # components by shared ends
    parent = {i: i for i in live}

    def root(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for users in ends.values():
        if len(users) == 2:
            parent[root(users[0])] = root(users[1])
    groups: dict[int, list[int]] = {}
    for i in live:
        groups.setdefault(root(i), []).append(i)
    loops = [g for g in groups.values() if all(len(ends[_key(segments[i][e])]) == 2 for i in g for e in ("start", "end"))]
    chains = [g for g in groups.values() if g not in loops]
    if len(loops) != 1 or len(chains) != 1 or len(loops[0]) < 3:
        return None
    outline, chain = sorted(loops[0]), chains[0]
    loose = [p for p, users in ends.items() if len(users) == 1]
    if len(loose) != 2:
        return None

    def on_outline(p):
        return any(_on_segment(p, segments[i]) for i in outline)
    if not all(on_outline(p) for p in loose):
        return None
    # walk the chain from one loose end
    path = [loose[0]]
    order = []
    here, current = loose[0], ends[loose[0]][0]
    while True:
        order.append(current)
        seg = segments[current]
        other = _key(seg["end"]) if _key(seg["start"]) == here else _key(seg["start"])
        path.append(other)
        nxt = [i for i in ends[other] if i != current]
        if not nxt:
            break
        here, current = other, nxt[0]
    if sorted(order) != sorted(chain):
        return None
    # construction lines from a chain end to the outline extend the chain
    used = []
    for which in (0, -1):
        tip = path[which]
        for i, seg in enumerate(segments):
            if not seg.get("construction") or seg.get("kind") != "line" or i in used:
                continue
            a, b = _key(seg["start"]), _key(seg["end"])
            if tip not in (a, b):
                continue
            far = b if a == tip else a
            if far in path or not on_outline(far) or any(
                    _on_segment(tip, segments[j]) and _on_segment(far, segments[j]) for j in outline):
                continue
            used.append(i)
            if which == 0:
                path.insert(0, far)
            else:
                path.append(far)
            break
    # outline as a vertex ring, with the two path ends inserted
    ring = []
    start = outline[0]
    here, current = _key(segments[start]["start"]), start
    while True:
        ring.append(here)
        seg = segments[current]
        other = _key(seg["end"]) if _key(seg["start"]) == here else _key(seg["start"])
        nxt = [i for i in ends[other] if i != current and i in outline]
        if other == ring[0] or not nxt:
            break
        here, current = other, nxt[0]
    if len(ring) != len(outline):
        return None

    def insert(point):
        if point in ring:
            return ring.index(point)
        for k in range(len(ring)):
            a, b = ring[k], ring[(k + 1) % len(ring)]
            if _on_segment(point, {"start": a, "end": b}):
                ring.insert(k + 1, point)
                return k + 1
        return None
    if insert(path[0]) is None or insert(path[-1]) is None:
        return None
    ia, ib = ring.index(path[0]), ring.index(path[-1])
    if ia == ib:
        return None
    n = len(ring)
    forward = [ring[(ib + k) % n] for k in range((ia - ib) % n + 1)]       # b -> a one way
    backward = [ring[(ib - k) % n] for k in range((ib - ia) % n + 1)]      # b -> a the other way

    def area(poly):
        return abs(sum(poly[k][0] * poly[(k + 1) % len(poly)][1] - poly[(k + 1) % len(poly)][0] * poly[k][1]
                       for k in range(len(poly)))) / 2
    sides = [path + side[1:-1] for side in (forward, backward)]
    loop = min(sides, key=area)
    if area(loop) < 1e-9:
        return None
    edges = [(loop[k], loop[(k + 1) % len(loop)]) for k in range(len(loop))]
    # cancel collinear opposite runs (a chain line lying on the outline)
    pieces = []
    done = set()
    for k, (a, b) in enumerate(edges):
        if k in done:
            continue
        d = (b[0] - a[0], b[1] - a[1])
        length = (d[0] ** 2 + d[1] ** 2) ** 0.5
        if length < 1e-9:
            done.add(k)
            continue
        u = (d[0] / length, d[1] / length)
        group = [j for j, (p, q) in enumerate(edges) if j not in done
                 and abs((p[0] - a[0]) * u[1] - (p[1] - a[1]) * u[0]) <= 1e-6
                 and abs((q[0] - a[0]) * u[1] - (q[1] - a[1]) * u[0]) <= 1e-6]
        done.update(group)
        cuts = sorted({round((p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1], 9) for j in group for p in edges[j]})
        for s, t in zip(cuts, cuts[1:]):
            mid = (s + t) / 2
            net = 0
            for j in group:
                p, q = edges[j]
                sp = (p[0] - a[0]) * u[0] + (p[1] - a[1]) * u[1]
                sq = (q[0] - a[0]) * u[0] + (q[1] - a[1]) * u[1]
                if min(sp, sq) < mid < max(sp, sq):
                    net += 1 if sq > sp else -1
            if net:
                p0 = (round(a[0] + u[0] * s, 6), round(a[1] + u[1] * s, 6))
                p1 = (round(a[0] + u[0] * t, 6), round(a[1] + u[1] * t, 6))
                pieces.append((p0, p1) if net > 0 else (p1, p0))
    # keep an original line where a piece is exactly it
    originals = {}
    for i in list(chain) + used:
        originals[frozenset((_key(segments[i]["start"]), _key(segments[i]["end"])))] = i
    exact = {}
    for seg in segments:
        for point in (seg.get("start"), seg.get("end")):
            if point is not None:
                exact.setdefault(_key(point), [float(point[0]), float(point[1])])
    keep, new = set(), []
    for p, q in pieces:
        p, q = _key(p), _key(q)
        i = originals.get(frozenset((p, q)))
        if i is not None:
            keep.add(i)
        else:
            new.append({"kind": "line", "construction": False, "start": exact.get(p, list(p)) + [0.0],
                        "end": exact.get(q, list(q)) + [0.0], "native_closing_line": True})
    to_construction = sorted(set(outline) | (set(chain) - keep))
    to_use = sorted(set(used) & keep)
    return to_construction, to_use, new


def _profile_helper_lines(features: list[dict]) -> None:
    users: dict[str, list[dict]] = {}
    for item in features:
        for parent in item.get("parents", ()):
            users.setdefault(parent, []).append(item)
    for item in features:
        sketch = item.get("sketch")
        if item.get("type") != "ProfileFeature" or not isinstance(sketch, dict) or not sketch.get("segments"):
            continue
        consumers = users.get(item.get("name"), [])
        if not consumers or any(user.get("type") not in ("Extrusion", "Cut") or user.get("thin")
                                or user.get("kind") != "extrude" for user in consumers):
            continue
        if all(user.get("type") == "Cut" for user in consumers):
            split = outline_split(sketch["segments"])
            if split is not None:
                off, on, new = split
                for i in off:
                    sketch["segments"][i]["construction"] = True
                for i in on:
                    sketch["segments"][i]["construction"] = False
                base = len(sketch["segments"])
                for k, seg in enumerate(new):
                    seg["index"] = base + k
                sketch["segments"].extend(new)
                sketch["native_outline_split"] = {"construction": off, "used": on, "added": len(new)}
                continue
        repair = repair_profile(sketch["segments"])
        if repair is None:
            continue
        helpers, closing = repair
        for i in helpers:
            sketch["segments"][i]["construction"] = True
        if helpers:
            sketch["native_helper_lines"] = helpers
        if closing:
            base = len(sketch["segments"])
            for k, seg in enumerate(closing):
                seg["index"] = base + k
            sketch["segments"].extend(closing)
            sketch["native_closing_lines"] = len(closing)


def _circle(item: dict | None):
    """(centre, unit normal, radius) in model space of a sketch that is exactly one full circle, else None."""
    sketch = (item or {}).get("sketch")
    if not isinstance(sketch, dict):
        return None
    segments = [seg for seg in sketch.get("segments") or [] if not seg.get("construction")]
    frame = sketch.get("to_model") or {}
    rotation, origin = frame.get("rotation"), frame.get("origin")
    if len(segments) != 1 or segments[0].get("kind") != "arc" or not rotation or len(rotation) != 9 or not origin:
        return None
    arc = segments[0]
    centre, radius = arc.get("center"), arc.get("radius")
    if not centre or not radius:
        return None
    start, end = arc.get("start"), arc.get("end")
    if not arc.get("full_circle") and start is not None and end is not None \
            and math.dist(start, end) > 1e-9 * max(1.0, radius):
        return None                           # an open arc, not a circle
    origin = _local_origin(frame) or origin   # 2025 offset planes: see planes_2025
    axes = rotation[0:3], rotation[3:6], rotation[6:9]
    point = [origin[i] + sum(centre[k] * axes[k][i] for k in range(3)) for i in range(3)]
    return point, list(axes[2]), radius


def _parallel(a, b) -> bool:
    return abs(sum(x * y for x, y in zip(a[1], b[1]))) > 1 - 1e-6


def _coaxial(a, b) -> bool:
    if not _parallel(a, b):
        return False
    d = [p - q for p, q in zip(a[0], b[0])]
    n = a[1]
    cross = (d[1] * n[2] - d[2] * n[1], d[2] * n[0] - d[0] * n[2], d[0] * n[1] - d[1] * n[0])
    return math.sqrt(sum(c * c for c in cross)) <= 1e-6 * max(1.0, math.sqrt(sum(c * c for c in d)))


def _legacy_face_lofts(tree: dict, raw: list[dict]) -> None:
    """A pre-2025 loft from a face of the body to one sketch (saddle Loft1, SOLIDWORKS 2009: from the
    top face of Extrude1 to Sketch2). The row has one sketch among its parents, the rest are solid
    features, and no earlier sketch is left unused, so the other profile can only be a face. The
    rebuild's loft_from_face then tries the body's faces parallel to the sketch."""
    native = {row["name"]: str(row.get("kind") or "") for row in raw
              if row.get("xml_tag") == "Feature" and row.get("name")}
    features = tree.get("features", [])
    by_name = {item.get("name"): item for item in features}
    used = {parent for item in features for parent in item.get("parents", ())}
    for item in features:
        if item.get("kind") != "loft" or item.get("type") != "Feature":
            continue
        parents = list(item.get("parents", ()))
        named = [p for p in parents if by_name.get(p, {}).get("type") == "ProfileFeature"]
        others = [p for p in parents if p not in named]
        if len(named) != 1 or not others or any(
                by_name.get(p, {}).get("type") in (None, "RefPlane", "ProfileFeature") for p in others):
            continue
        index = features.index(item)
        if any(earlier.get("type") == "ProfileFeature" and earlier["name"] not in used
               for earlier in features[:index]):
            continue
        item["type"] = "BlendCut" if native.get(item.get("name"), "").lower().startswith("cut") else "Blend"
        item["loft_profiles"] = named
        item["loft_face_profile"] = True


def annotate(tree: dict, raw: list[dict], version: int | None) -> None:
    if version is not None and version < FIRST_2025:
        _legacy_face_lofts(tree, raw)
    if version is None or version < FIRST_2025:
        return
    _profile_helper_lines(tree.get("features", []))
    native = {row["name"]: str(row.get("kind") or "") for row in raw
              if row.get("xml_tag") == "Feature" and row.get("name")}
    features = tree.get("features", [])
    by_name = {item.get("name"): item for item in features}
    used = {parent for item in features for parent in item.get("parents", ())}
    units = tree.get("units") if isinstance(tree.get("units"), str) else None
    for index, item in enumerate(features):
        kind = item.get("kind")
        label = native.get(item.get("name"), "")
        if kind == "sweep" and item.get("type") == "Feature":
            item["type"] = "SweepCut" if label.lower().startswith("cut") else "Sweep"
            sketches = [p for p in item.get("parents", ())
                        if by_name.get(p, {}).get("type") == "ProfileFeature"]
            diameter = _length(item, "D3", units)
            if diameter is not None and len(sketches) == 1 and str(
                    next(d for d in item["dimensions"] if d["name"].startswith("D3@"))["text"]).startswith("<MOD-DIAM>"):
                item["circular_profile"] = diameter
        elif kind == "loft" and item.get("type") == "Feature":
            item["type"] = "BlendCut" if label.lower().startswith("cut") else "Blend"
            named = [p for p in item.get("parents", ())
                     if by_name.get(p, {}).get("type") == "ProfileFeature"]
            before = []
            for earlier in reversed(features[:index]):
                if earlier.get("type") == "RefPlane":
                    continue
                if earlier.get("type") != "ProfileFeature":
                    break
                if earlier["name"] not in used:
                    before.append(earlier["name"])
            last = _circle(by_name.get(named[-1])) if named else None
            if last is not None:
                before = [name for name in before
                          if (_circle(by_name.get(name)) is None or _parallel(_circle(by_name.get(name)), last))]
            profiles = before[::-1] + named
            item["loft_profiles"] = profiles
            if len(profiles) < 2:
                item["loft_face_profile"] = True     # starts on a face of the body
            if last is not None and len(named) == 1:
                candidates = []
                for earlier in reversed(features[:index]):
                    circle = _circle(earlier) if earlier.get("type") == "ProfileFeature" else None
                    if (circle is not None and earlier["name"] not in used and earlier["name"] not in named
                            and _coaxial(circle, last)):
                        candidates.append(earlier["name"])
                item["loft_profile_candidates"] = candidates + ["face"]
        elif kind == "dome" and item.get("type") == "Feature":
            item["type"] = "Dome"
            height = _length(item, "D1", units)
            if height is not None:
                item["height"] = height
            item["face_search"] = True
        elif kind == "fillet" and item.get("type") == "Fillet" and not item.get("edges"):
            item["edge_signature_search"] = True     # edge identities are withheld for 2025 fillets
        elif kind == "shell" and item.get("type") == "Shell" and not item.get("faces"):
            if not item.get("thickness"):
                thickness = _length(item, "D1", units)
                if thickness is not None:
                    item["thickness"] = thickness
            item["face_search"] = True


__all__ = ["annotate", "loose_lines", "repair_profile"]
