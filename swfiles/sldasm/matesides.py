# SPDX-License-Identifier: LGPL-2.1-or-later
"""Where the sides of a mate are now, from Contents/Config-<n>-MatesList.

A mate keeps the geometry of each side twice. First the picked reference (occurrence string, then the geometry as it was
when the mate was made: mateslist.py reads this one). After both references follows what the last solve worked with, one
record per side, in the same order. Only this second one is up to date, and only it exists for a round edge.

    u32 id, 01 00, then twice: flag, [9 f64 rotation], 3 f64 translation, f64 1.0   the component's placement
        (zeros instead when the side is the assembly's own plane)
    u8 0, u32 count, u32 0
    u32 mate id, u32 number, u32 side (0, 1, ...), u32 state    (id and side are -12345 before the first solve)
    u32 file version or 0, 12 zero bytes, and one more u32 1 in files of SOLIDWORKS 2024
    the geometry in assembly coordinates, metres:
        plane     4 f64 (its extent), point, normal, then a placement (flag, [rotation], translation, 1.0)
        cylinder  4 f64, point, axis, radius; the last two of the four are 1.0 and -1.0 when it closes
        sphere    4 f64 (-1, 1, 1, -1), centre, radius
        line      2 f64 (its ends), point, direction
        point     3 f64
        an edge or face that is none of these: its Parasolid data; a round or straight edge has after it
                  8 FF, 6 zero bytes, then centre, axis, radius (round) or point, direction (straight)

Checked on 11 assemblies of SOLIDWORKS 2022 and older and 24 of SOLIDWORKS 2024: every Concentric, every Coincident and Parallel
between planes and every Distance value holds between the two records, except one Concentric in a flexible subassembly.
Reading only: the writer keeps working on the first copy and on every equal triple (writer.py).
"""

import struct

_NONE = 0xFFFFCFC7            # -12345
_PARASOLID = bytes.fromhex("231dd571da8148a2a85898b21b89ef99")
_EDGE = b"\xff" * 8 + bytes(6)


def _f64(b, o, n):
    return struct.unpack_from("<%dd" % n, b, o) if 0 <= o and o + 8 * n <= len(b) else None


def _fine(v, lim=1000.0):
    return v is not None and all(x == x and abs(x) < lim and not 0.0 < abs(x) < 1e-200 for x in v)


def _unit(v):
    return _fine(v, 1.001) and abs(sum(x * x for x in v) - 1.0) < 1e-9


def _placement(b, o):
    """(end, rotation or None, translation) of a placement at o, else None."""
    if o >= len(b) or b[o] > 1:
        return None
    p, rot = o + 1, None
    if b[o]:
        rot = _f64(b, p, 9)
        if rot is None or not all(_unit(rot[k:k + 3]) for k in (0, 3, 6)):
            return None
        p += 72
    t = _f64(b, p, 4)
    if not _fine(t) or t[3] != 1.0:
        return None
    return p + 32, rot, t[:3]


def _placed(b, a, z):
    """[(start, end, rotation, translation)] of the double placements in a mate."""
    out, o = [], a
    while True:
        o = b.find(b"\x00\x01\x00", o, z)
        if o < 0:
            return out
        one = _placement(b, o + 3)
        two = _placement(b, one[0] + 3) if one and b[one[0]:one[0] + 3] == b"\x00\x01\x00" else None
        if two:
            out.append((o, two[0], two[1], two[2]))
            o = two[0]
        else:
            o += 1


def _head(b, p):
    """(mate id, side, offset of the geometry) of the numbers at p, else None. The first two are None before a solve."""
    if p + 44 > len(b):
        return None
    mid, number, side, state, version = struct.unpack_from("<5I", b, p)
    if mid == side == _NONE:
        mid = side = None
    elif not (0 < mid < 1 << 24 and side < 16):
        return None
    if not (number == _NONE or number < 1 << 24) or state > 16 or version >= 1 << 16 or b[p + 20:p + 32] != bytes(12):
        return None
    return mid, side, p + (36 if struct.unpack_from("<I", b, p + 32)[0] == 1 else 32)


def _geometry(b, q, z):
    """(kind, point, direction, radius) of the geometry at q, or None."""
    if b.find(_PARASOLID, q, min(z, q + 90)) >= 0:
        o = b.find(_EDGE, q, z)
        while o >= 0:
            v = _f64(b, o + 14, 7)
            if v and _fine(v[:6]) and _unit(v[3:6]):
                if 1e-7 < v[6] < 100.0:
                    return "Circle", v[:3], v[3:6], v[6]
                return "Line", v[:3], v[3:6], 0.0
            o = b.find(_EDGE, o + 1, z)
        return None
    v = _f64(b, q, 11)
    if v and _fine(v[:7]):
        if _unit(v[7:10]):
            if _placement(b, q + 80):
                return "Plane", v[4:7], v[7:10], 0.0
            if _fine(v[10:]) and 1e-7 < v[10] < 100.0:
                tail = _f64(b, q + 90, 3)
                if v[2:4] == (1.0, -1.0) or (b[q + 88:q + 90] == b"\x01\x00" and _unit(tail)):
                    return "Cylinder", v[4:7], v[7:10], v[10]
        if v[:4] == (-1.0, 1.0, 1.0, -1.0) and 1e-7 < v[7] < 100.0:
            return "Sphere", v[4:7], (0.0, 0.0, 0.0), v[7]
    v = _f64(b, q, 8)
    if v and _fine(v[:5]) and _unit(v[5:8]):
        return "Line", v[2:5], v[5:8], 0.0
    v = _f64(b, q, 3)
    if _fine(v, 100.0) and not any(0.0 < abs(x) < 1e-60 for x in v):
        return "Point", v, (0.0, 0.0, 0.0), 0.0
    return None


def read(b, a, z):
    """The solved sides of the mate in b[a:z], in order: {"placed": (rotation or None, translation) or None for the
    assembly's own, "kind", "point", "dir", "radius"} (metres, assembly coordinates; kind None when it was not read).
    [] when the mate holds none or they do not follow each other as expected."""
    found = []
    for o, end, rot, t in _placed(b, a, z):
        head = _head(b, end + 9) if b[end:end + 1] + b[end + 5:end + 9] == bytes(5) else None
        if head is None:
            return []
        found.append((end + 9, head, (rot, t)))
    if not found:
        return []
    ids = {h[0] for _p, h, _t in found}
    if len(ids) != 1:
        return []
    mid = ids.pop()
    # the assembly's own planes: the same numbers, without placements before them
    first, taken, sides = found[0][0], {p for p, _h, _t in found}, {h[1] for _p, h, _t in found}
    key = struct.pack("<I", _NONE if mid is None else mid)
    o = b.find(key, a, z)
    while o >= 0:
        if (o not in taken and b[o - 12:o - 8] + b[o - 4:o] == bytes(8) and b[o - 6:o - 4] == bytes(2)
                and (mid is not None or o > first)):
            head = _head(b, o)
            if head is not None and head[0] == mid and (mid is None or head[1] not in sides):
                found.append((o, head, None))
        o = b.find(key, o + 1, z)
    found.sort(key=lambda f: f[0])
    if mid is not None and [h[1] for _p, h, _t in found] != list(range(len(found))):
        return []
    out = []
    for k, (p, head, placed) in enumerate(found):
        got = _geometry(b, head[2], found[k + 1][0] if k + 1 < len(found) else z)
        kind, point, direction, radius = got or (None, None, None, 0.0)
        out.append({"placed": placed, "kind": kind, "point": point, "dir": direction, "radius": radius})
    return out


_EYE = (1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0)


def _turned(v, r):
    return tuple(sum(v[i] * r[3 * i + j] for i in range(3)) for j in range(3))      # rows, as the file has them


def _moved(side, rot, t):
    """The side's (point, direction) with its component at (rot, t) instead of where the record has it: the last solve can
    be older than the component's place (a part dragged round since), but the part's own geometry is the same."""
    r0, t0 = side["placed"]
    r0 = r0 or _EYE
    if rot == r0 and t == t0:
        return side["point"], side["dir"]

    def back(v):
        return tuple(sum(v[j] * r0[3 * i + j] for j in range(3)) for i in range(3))

    p = _turned(back(tuple(x - y for x, y in zip(side["point"], t0))), rot)
    return tuple(x + y for x, y in zip(p, t)), _turned(back(side["dir"]), rot)


def _place(path, tree):
    """(rotation, translation) the assembly has now for the component a side is on; for a part inside a subassembly
    ("Sub-1/Leaf-1") the record has the subassembly's. None for a part of a flexible subassembly, which has its own."""
    c = next((c for c in tree["components"] if c["name"] == path.split("/")[0]), None)
    t = c.get("transform_si") if c else None
    if t is None or ("/" in path and c.get("flexible")):
        return None
    return tuple(t[0:3]) + tuple(t[4:7]) + tuple(t[8:11]), tuple(t[12:15])


_ROLES = (("Right Plane", "YZ_Plane"), ("Top Plane", "XZ_Plane"), ("Front Plane", "XY_Plane"))


def _own_plane(side):
    """The entity of a side on a plane of the assembly itself: the origin plane that faces the same way, and how far
    the mated plane is from it along +X, +Y or +Z (a plane the user made). None when it faces another way."""
    if side["kind"] != "Plane":
        return None
    k = max(range(3), key=lambda i: abs(side["dir"][i]))
    if abs(abs(side["dir"][k]) - 1.0) > 1e-9:
        return None
    datum, role = _ROLES[k]
    off = side["point"][k] * 1000.0
    return {"component": None, "datum": datum, "text": datum, "assembly_plane": role, "plane_offset": off if abs(off) > 1e-6 else 0.0,
            "ref": "Plane", "point": [x * 1000.0 for x in side["point"]], "dir": list(side["dir"]), "radius": 0.0,
            "geometry_offset": None, "assembly_datum": True, "solved": True}


def used(tree):
    """The tree the reader gave with the solved sides (row["solved"], from read) on its mates, for making the joints. A
    copy: the writer goes by the first copy of each side (its geometry_offset), which must stay as the file has it."""
    rows = []
    for row in tree.get("mates") or []:
        ents = _sides(row, tree)
        # a file our own writer moved a part in: it brings the first copy up to date, and of the last solve only the place
        if _holds(row, ents) is False and _holds(row, row.get("entities") or []):
            ents = row["entities"]
        rows.append(dict(row, entities=ents))
    return dict(tree, mates=rows)


def _sides(row, tree):
    ents, solved = [dict(e) for e in row.get("entities") or []], row.get("solved") or []
    placed, own = [s for s in solved if s["placed"]], [s for s in solved if not s["placed"]]
    mine = [e for e in ents if e.get("component")]
    if not placed or len(placed) != len(mine):
        return ents
    if len(mine) > 2:
        placed = _in_order(mine, placed, tree)      # a Hinge: the round sides come first here, not among the references
        if placed is None:
            return ents
    for e, side in zip(mine, placed):
        if side["kind"] is None or (e.get("datum") == "Origin" and e.get("ref") is None):
            continue
        at = _place(e["component"], tree)
        point, direction = _moved(side, *at) if at else (side["point"], side["dir"])
        e.update(ref=side["kind"], point=[x * 1000.0 for x in point], dir=list(direction),
                 radius=side["radius"] * 1000.0, solved=True)
    planes = [_own_plane(s) for s in own]
    if own and all(planes) and len(ents) - len(mine) <= len(own):
        return mine + planes
    return ents


def _in_order(ents, sides, tree):
    """The sides in the order of the entities, each told by its kind and the place of its component; None when one fits
    nowhere."""
    left, out = list(sides), []
    for e in ents:
        at = _place(e["component"], tree)
        k = next((i for i, s in enumerate(left) if s["kind"] == e.get("ref") and at and _same(s["placed"], at)), None)
        if k is None:
            return None
        out.append(left.pop(k))
    return out


def _same(a, b):
    return all(abs(x - y) < 1e-6 for x, y in zip((a[0] or _EYE) + a[1], b[0] + b[1]))


def _holds(row, ents, tol=1e-3):
    """Whether two sides stand as the mate asks (mm); None when that can't be told from them."""
    if len(ents) != 2 or any(e.get("ref") is None or e.get("point") is None or not e.get("dir") for e in ents):
        return None
    a, b = ents
    kind, refs = row.get("type"), {a["ref"], b["ref"]}
    dot = sum(x * y for x, y in zip(a["dir"], b["dir"]))
    gap = [y - x for x, y in zip(a["point"], b["point"])]
    parallel = abs(abs(dot) - 1.0) < 1e-6
    if kind == "CONCENTRIC" and refs <= {"Cylinder", "Line", "Circle"}:
        along = sum(x * y for x, y in zip(gap, a["dir"]))
        return parallel and sum((x - along * d) ** 2 for x, d in zip(gap, a["dir"])) < tol * tol
    if refs == {"Plane"} and (kind == "COINCIDENT" or kind == "DISTANCE" and not row.get("limit") and row.get("value") is not None):
        want = 0.0 if kind == "COINCIDENT" else abs(row["value"]) * 1000.0
        return parallel and abs(abs(sum(x * y for x, y in zip(gap, a["dir"]))) - want) < tol
    if refs == {"Plane"} and kind == "PARALLEL":
        return parallel
    return None


def complete(row):
    """True when the last solve holds the geometry of every side of the mate."""
    solved = row.get("solved") or []
    return len(solved) >= max(2, len(row.get("entities") or [])) and all(s["kind"] for s in solved)
