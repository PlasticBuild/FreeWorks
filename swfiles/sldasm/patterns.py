# SPDX-License-Identifier: LGPL-2.1-or-later
"""Component patterns and mirrored components of an assembly.

Each component record of Contents/Config-0 ends with

    u32 swID, class token, name CString, u16 its own object number, i32 the swID of the pattern that made it
    (-1: none), u32 0, two empty CStrings, 40 bytes,

and, when a pattern made it, with

    u32 the pattern's swID, an item object: i32 place, i32 place in the second direction (-1: none), 9 bytes,
    u16 the object number of the component it is a copy of.

The pattern is a feature in Contents/Config-0-ResolvedFeatures: class, name CString, f64 2.0, u32 swID, u32 0. A circular
pattern has its count as "D1" and its angle as "D3"; a mirror has the record of its plane (point, normal, 01, the plane's
axes by rows, translation, 1.0). So which component is a copy of which one, and by what, is in the file. Where the copies
stand is checked against it, and a pattern that doesn't agree is not made but named in a note.
"""

import math
import struct

from . import records as R

RESOLVED = "Contents/Config-0-ResolvedFeatures"
CONFIG = "Contents/Config-0"
KINDS = {"moLocalCirPattern_c": "circular", "moMirrorCompFeat_c": "mirror"}
FLIPS = ((1, 1, -1), (1, -1, 1), (-1, 1, 1), (-1, -1, -1))      # as swstyle.asmpattern.FLIPS
_NONE = 0xFFFFFFFF
_EMPTY2 = (R.STRING + b"\x00") * 2
_HEAD = struct.pack("<d", 2.0)
TOL = 1e-6                      # metres, and for the turned axes


class Copy:
    """What the end of one component's record says."""
    __slots__ = ("name", "number", "pattern", "place", "of")

    def __init__(self, name, number, pattern=None, place=None, of=None):
        self.name, self.number, self.pattern, self.place, self.of = name, number, pattern, place, of


def copies(cfg, ids):
    """{component name: Copy} for the components in ids ({name: swID}); a record of another layout is left out."""
    out = {}
    for name, sw_id in ids.items():
        raw = R.encode_string(name)
        for o in R.finds(cfg, raw):
            token = R.u16(cfg, o - 2)
            if R.u32(cfg, o - 6) != sw_id or token is None or not token & 0x8000:
                continue
            p = o + len(raw)
            if R.u32(cfg, p + 6) != 0 or cfg[p + 10:p + 18] != _EMPTY2:
                continue
            row = Copy(name, R.u16(cfg, p))
            pattern = R.u32(cfg, p + 2)
            if pattern != _NONE:
                row.pattern = pattern
                q = p + 18 + 40
                if R.u32(cfg, q) == pattern:
                    q = _after_class(cfg, q + 4)
                    if q is not None and q + 19 <= len(cfg):
                        row.place = struct.unpack_from("<2i", cfg, q)
                        row.of = R.u16(cfg, q + 17)
            out[name] = row
            break
    return out


def _after_class(b, o):
    """The offset behind the class at o: a declaration or a token; None when there is neither."""
    token = R.u16(b, o)
    if token is None or not token & 0x8000:
        return None
    if token != 0xFFFF:
        return o + 2
    n = R.u16(b, o + 4)
    return None if not n or n > 128 else o + 6 + n


class Feature:
    __slots__ = ("name", "sw_id", "kind", "start", "stop")

    def __init__(self, name, sw_id, kind, start):
        self.name, self.sw_id, self.kind, self.start, self.stop = name, sw_id, kind, start, None


def features(data):
    """{swID: Feature} of every named feature in ResolvedFeatures. kind is None for a class that isn't in KINDS, and "" when
    the record only has a token (the class was declared further up)."""
    declared = {o + 6 + len(n): n for o, n in R.classes(data)}
    out, last = {}, None
    for o, text, end in R.strings(data):
        if data[end:end + 8] != _HEAD or R.u32(data, end + 12) != 0 or not (R.u16(data, o - 2) or 0) & 0x8000:
            continue
        sw_id = R.u32(data, end + 8)
        if not sw_id or sw_id == _NONE:
            continue                                        # a dimension: ffffffff
        cls = declared.get(o - 2)
        if last is not None:
            last.stop = o
        last = Feature(text, sw_id, KINDS.get(cls) if cls else "", end + 16)
        out.setdefault(sw_id, last)
    if last is not None:
        last.stop = len(data)
    return out


def _axis_on(data, feat, there):
    """(what, component) a circular pattern turns about: "Edge@plate-1@Assem1" in its record; (None, None) when it isn't one."""
    for _o, text, _end in R.strings(data, feat.start, feat.stop):
        parts = text.split("@")
        if len(parts) > 2 and parts[-2] in there:
            return parts[0], parts[-2]
    return None, None


def _placed_as(data, feat, matrix):
    """The component a mirror plane is on: its place stands in front of the plane's record. None unless it is just one."""
    one, found = struct.pack("<d", 1.0), set()
    for o in R.finds(data, one, feat.start + 97, feat.stop):
        if data[o - 97] != 1:
            continue
        turn, base = struct.unpack_from("<9d", data, o - 96), struct.unpack_from("<3d", data, o - 24)
        for name, m in matrix.items():              # the file has the axes as rows
            if _far([m[j][i] for i in range(3) for j in range(3)], turn) < 1e-9 and _far(_base(m), base) < 1e-9:
                found.add(name)
    return found.pop() if len(found) == 1 else None


def _parameter(data, feat, name):
    """The offset of the value of the feature's dimension "D1"/"D3"; None without it."""
    for o in R.name_record(data, name, feat.start, feat.stop):
        got = R.scalar_after_name(data, o)
        if got:
            return got[0]
    return None


def _plane(data, feat):
    """(point, normal) of the plane in the feature's record; None unless there is exactly one."""
    found = []
    one = struct.pack("<d", 1.0)
    for o in R.finds(data, one, feat.start + 48 + 1 + 96, feat.stop):
        s = o - 145                                         # point, normal, 01, 9 axes, 3 of the translation, 1.0
        if data[s + 48] != 1:
            continue
        point, normal = struct.unpack_from("<3d", data, s), struct.unpack_from("<3d", data, s + 24)
        axes, move = struct.unpack_from("<9d", data, s + 49), struct.unpack_from("<3d", data, s + 121)
        if not all(math.isfinite(v) and abs(v) < 1e6 for v in point + normal + axes + move):
            continue
        if abs(sum(v * v for v in normal) - 1.0) > 1e-9 or any(abs(axes[3 * i + 2] - normal[i]) > 1e-9 for i in range(3)):
            continue
        if any(abs(sum(point[i] * axes[3 * i + k] for i in range(3)) + move[k]) > 1e-9 for k in range(3)):
            continue
        if not any(_far(point, p) < 1e-9 and _far(normal, n) < 1e-9 for p, n in found):
            found.append((point, normal))
    return found[0] if len(found) == 1 else None


# ------------------------------------------------------------------ small matrix work (rows, column vectors, metres)
def _far(a, b):
    return max(abs(p - q) for p, q in zip(a, b))


def _turn(m):
    return [list(r[:3]) for r in m[:3]]


def _times(a, b):
    return [[sum(a[i][k] * b[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _put(m, v):
    return [sum(m[i][k] * v[k] for k in range(3)) for i in range(3)]


def _back(m):
    return [[m[j][i] for j in range(3)] for i in range(3)]


def _base(m):
    return [m[i][3] / 1000.0 for i in range(3)]


def _between(seed, copy):
    """(turn, move) that takes the seed to its copy."""
    turn = _times(_turn(copy), _back(_turn(seed)))
    return turn, [a - b for a, b in zip(_base(copy), _put(turn, _base(seed)))]


def _about(axis, angle):
    c, s, t = math.cos(angle), math.sin(angle), 1.0 - math.cos(angle)
    x, y, z = axis
    return [[t * x * x + c, t * x * y - s * z, t * x * z + s * y],
            [t * x * y + s * z, t * y * y + c, t * y * z - s * x],
            [t * x * z - s * y, t * y * z + s * x, t * z * z + c]]


def _axis_of(turn):
    """(axis, angle) of a turn; None for none at all."""
    cos = max(-1.0, min(1.0, (turn[0][0] + turn[1][1] + turn[2][2] - 1.0) / 2.0))
    v = [turn[2][1] - turn[1][2], turn[0][2] - turn[2][0], turn[1][0] - turn[0][1]]
    n = math.sqrt(sum(c * c for c in v))
    if n > 1e-6:
        return [c / n for c in v], math.atan2(n / 2.0, cos)
    if cos > 0.0:
        return None
    k = max(range(3), key=lambda i: turn[i][i])             # half a turn
    v = [(turn[i][k] + (1.0 if i == k else 0.0)) / 2.0 for i in range(3)]
    n = math.sqrt(sum(c * c for c in v))
    return [c / n for c in v], math.pi


def _fixed_point(axis, angle, move):
    """The point of the axis nearest the origin: the turn about it and nothing along it gives move. None when it moves along."""
    along = sum(a * m for a, m in zip(axis, move))
    if abs(along) > TOL:
        return None
    x = [axis[1] * move[2] - axis[2] * move[1], axis[2] * move[0] - axis[0] * move[2], axis[0] * move[1] - axis[1] * move[0]]
    half = 1.0 / math.tan(angle / 2.0)
    return [(m + half * c) / 2.0 for m, c in zip(move, x)]


# ------------------------------------------------------------------ the two kinds
def _circular(data, feat, pairs, matrix):
    at1, at3 = _parameter(data, feat, "D1"), _parameter(data, feat, "D3")
    count, total = R.u32(data, at1) if at1 else None, R.f64(data, at3) if at3 else None
    if not count or not 2 <= count <= 100000 or not total:
        return "its count and angle were not read"
    if any(b != -1 or not 1 <= a < count for _s, _c, (a, b) in pairs):
        return "a second direction is not read yet"
    if abs(total - 2.0 * math.pi) < 1e-9:
        steps = [(total / count, True), (total, False)]
    else:
        steps = [(total, False), (total / (count - 1), True)]
    seed, copy, (place, _b) = min(pairs, key=lambda p: p[2][0])
    for step, equal in steps:
        for sign in (1.0, -1.0):
            axis = point = None
            turn, move = _between(matrix[seed], matrix[copy])
            got = _axis_of(turn)
            if got is None:
                break
            axis = [c * sign for c in got[0]]
            if _far([v for r in _about(axis, step * place) for v in r], [v for r in turn for v in r]) > TOL:
                continue
            point = _fixed_point(got[0], got[1], move)
            if point is None:
                continue
            if all(_stands(matrix, s, c, _about(axis, step * k), point) for s, c, (k, _b) in pairs):
                return {"kind": "circular", "TotalInstances": count, "axis": axis, "axis_point": [1000.0 * v for v in point],
                        "angle": 360.0 if abs(total - 2.0 * math.pi) < 1e-9 else math.degrees(total), "equal": equal}
    return "its copies don't stand where its count and angle put them"


def _stands(matrix, seed, copy, turn, point):
    got, move = _between(matrix[seed], matrix[copy])
    want = [p - q for p, q in zip(point, _put(turn, point))]
    return _far([v for r in got for v in r], [v for r in turn for v in r]) <= TOL and _far(move, want) <= TOL


def _mirror(data, feat, pairs, matrix):
    plane = _plane(data, feat)
    if plane is None:
        return "its plane was not read"
    point, normal = plane
    flips = {}
    for seed, copy, _place in pairs:
        s, c = matrix[seed], matrix[copy]
        image = [[(1.0 if i == j else 0.0) - 2.0 * normal[i] * normal[j] for j in range(3)] for i in range(3)]
        off = 2.0 * sum(n * (b - p) for n, b, p in zip(normal, _base(s), point))
        want = [b - off * n for b, n in zip(_base(s), normal)]
        flip = next((f for f in FLIPS if _far([v for r in _times(_times(image, _turn(s)), [[f[0], 0, 0], [0, f[1], 0], [0, 0, f[2]]])
                                               for v in r], [v for r in _turn(c) for v in r]) <= TOL), None)
        if flip is None:
            return "%s does not stand as the mirror image of %s" % (copy, seed)
        flips[copy] = {"flip": list(flip), "origin": _far(want, _base(c)) <= TOL}
    return {"kind": "mirror", "point": [1000.0 * v for v in point], "normal": list(normal), "flips": flips}


def read(arch, rows, occ):
    """(pattern rows for asmrt, notes). rows: the component rows of the reader, with "matrix" in mm."""
    cfg, data = arch.get(CONFIG), arch.get(RESOLVED)
    if cfg is None or data is None:
        return [], []
    known = features(data)
    there = {c["name"] for c in rows}
    ids = {n: o.obj_id for n, o in occ.items() if n in there}
    ends = copies(cfg, ids)
    # files before SOLIDWORKS 2017 have something else in the pattern's place: it needs the copy's item, or a pattern feature
    made = [c for c in ends.values() if c.pattern in known and (c.place is not None or known[c.pattern].kind)]
    out, notes = [], []
    by_number = {c.number: c.name for c in ends.values()}
    matrix = {c["name"]: c["matrix"] for c in rows}
    part = {c["name"]: str(c.get("file") or "").lower() for c in rows}
    config = {c["name"]: c.get("config") for c in rows}
    for sw_id in sorted({c.pattern for c in made}, key=lambda i: known[i].start):
        feat = known[sw_id]
        mine = [c for c in made if c.pattern == sw_id]
        pairs = [(by_number.get(c.of), c.name, c.place) for c in mine]
        row = None
        if any(s is None or p is None or s == n for s, n, p in pairs):
            row = "which component each copy comes from was not read"
        elif feat.kind is None:
            row = "this kind of component pattern is not read yet"
        elif any(part[s] != part[n] or (feat.kind != "circular" and config[s] != config[n]) for s, n, _p in pairs):
            # it stands just where the turned original would, but Edit Feature would put the original in its place
            row = "it made %s, which is not read yet" % ("a copy that is another part" if feat.kind == "circular" else "an opposite-hand version")
        else:
            tries = [_circular, _mirror] if feat.kind == "" else [{"circular": _circular, "mirror": _mirror}[feat.kind]]
            got = [t(data, feat, pairs, matrix) for t in tries]
            row = next((g for g in got if isinstance(g, dict)), got[0] if feat.kind else "this kind of component pattern is not read yet")
        if isinstance(row, dict):
            seeds = []
            for s, _n, _p in pairs:
                if s not in seeds:
                    seeds.append(s)
            what, on = _axis_on(data, feat, there) if row["kind"] == "circular" else (None, _placed_as(data, feat, matrix))
            out.append(dict(row, name=feat.name, type=row["kind"], sw_id=sw_id, seeds=seeds, instances=[n for _s, n, _p in pairs],
                            copies=[[s, n, p[0]] for s, n, p in pairs], on=on, on_what=what))
        else:
            notes.append("%s: %s, so its %s" % (feat.name, row, "copy is a component of its own" if len(mine) == 1
                                                else "%d copies are components of their own" % len(mine)))
    seen = {known[c.pattern].name for c in made}
    for feat in known.values():
        if feat.kind and feat.name not in seen:
            notes.append("%s: which components it made was not read; they are components of their own" % feat.name)
    return out, notes
