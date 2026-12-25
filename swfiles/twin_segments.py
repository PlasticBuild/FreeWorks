# SPDX-License-Identifier: LGPL-2.1-or-later
"""Segments that a SOLIDWORKS sketch holds twice, one exactly on the other.

SOLIDWORKS takes such a pair as one line.  FreeCAD makes a face of each closed outline and takes the inner ones from
the outer one, so a hole that is drawn twice is taken away twice and the profile comes out empty."""

__all__ = ["later"]


def _key(segment):
    def at(name):
        return tuple(round(value, 6) + 0.0 for value in segment[name])

    if segment["kind"] == "line":
        return "line", *sorted((at("start"), at("end")))
    if segment["kind"] == "arc":
        circle = "arc", at("center"), round(segment["radius"], 6)
        if segment.get("full_circle"):
            return circle
        ends = at("start"), at("end")
        return circle + (ends if segment.get("direction", 1) > 0 else ends[::-1])
    return None


def _ends(segment):
    """The two end points of an open segment, else nothing."""
    if segment["kind"] == "spline":
        points = segment.get("through_points") or ()
        return (points[0], points[-1]) if len(points) > 1 else ()
    if segment.get("full_circle") or "start" not in segment or "end" not in segment:
        return ()
    return segment["start"], segment["end"]


def _corners(segments):
    """For every segment the numbers of the two corners it runs between, nothing for a closed one.  Ends closer than
    0.00001 mm are one corner."""
    points, cells = [], {}

    def number(point):
        x, y = round(point[0] * 1e4), round(point[1] * 1e4)
        for cell in ((x + i, y + j) for i in (0, 1, -1) for j in (0, 1, -1)):
            for n in cells.get(cell, ()):
                if abs(points[n][0] - point[0]) < 1e-5 and abs(points[n][1] - point[1]) < 1e-5:
                    return n
        points.append(point)
        cells.setdefault((x, y), []).append(len(points) - 1)
        return len(points) - 1

    pairs = [tuple(number(point) for point in _ends(segment)) for segment in segments]
    return [pair if len(set(pair)) == 2 else () for pair in pairs]


def _chains(numbers, corners):
    """These segments in groups that hang together by their ends."""
    group = {}
    for n in numbers:
        mine = [n]
        for chain in {id(group[c]): group[c] for c in corners[n] if c in group}.values():
            mine += chain
        for c in [c for m in mine for c in corners[m]]:
            group[c] = mine
        if not corners[n]:
            yield mine
    yield from {id(chain): chain for chain in group.values()}.values()


def _opens(chain, corners, keys, at):
    """Without this chain an outline would stand open: two profiles side by side, each with its own line on their
    common edge.  Both lines are needed there."""
    own = {keys[n] for n in chain}
    for corner in {c for n in chain for c in corners[n]}:
        there = at[corner]
        if own.issuperset(keys[n] for n in there):
            continue                    # the loose end of an open line that is drawn twice
        if len(there) % 2 == 0 and (len(there) - sum(n in there for n in chain)) % 2:
            return True
    return False


def later(segments):
    """The index of every solid line, arc or circle that lies exactly on an earlier solid one and is not needed to
    close an outline."""
    solid = [segment for segment in segments if not segment.get("construction")]
    keys = [_key(segment) for segment in solid]
    seen, twins = set(), []
    for n, key in enumerate(keys):
        if key in seen:
            twins.append(n)
        elif key is not None:
            seen.add(key)
    if not twins:
        return set()
    corners, at = _corners(solid), {}
    for n, pair in enumerate(corners):
        for corner in pair:
            at.setdefault(corner, set()).add(n)
    return {solid[n]["index"] for chain in _chains(twins, corners) if not _opens(chain, corners, keys, at) for n in chain}
