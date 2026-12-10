# SPDX-License-Identifier: LGPL-2.1-or-later
"""Positions that SOLIDWORKS keeps in the history for features after an edited depth (first-Pad and Extrude
depth writers).

A sketch drawn on a face, and the features after it, store where that face was: the sketch plane's origin, the
start and end levels of later extrudes, and the levels of fillets on it. When a depth edit moves the face, these
must move with it, or the tree reader (and SOLIDWORKS before its first rebuild) puts the later features back at
the old height. SOLIDWORKS's own NEMA 17 files at 34, 40 and 48 mm show which: every stored copy of a moved
level, and of its negative, in the records after the edited feature.

settle() changes those doubles; check() reads the written file back with the tree reader and checks that every
sketch plane moved exactly as the solid did and nothing else changed."""
import os
import struct
import tempfile

from .native_pad_stretch import Refused, require

MATCH = 1e-12


def _axis(m):
    k = max(range(3), key=lambda i: abs(m[i]))
    require(abs(abs(m[k]) - 1.) <= 1e-12, "The extrude direction is not a model axis")
    return k


def level_moves(before, after, m):
    """{old coordinate: new coordinate} along the model axis of m (metres), for every vertex or circle level the
    edit moved, and the set of levels it left. A level that both moved and stayed is not in the moves."""
    k = _axis(m)
    moved, kept = {}, set()

    def add(old, new):
        if abs(new - old) <= MATCH:
            kept.add(old)
        else:
            moved[old] = new
    for key, node in before.nodes.items():
        other = after.nodes.get(key)
        if other is None:
            continue
        kind = before.k(node)
        if kind == 18:
            add(before.point(node)[k], after.point(other)[k])
        elif kind == 31:
            add(before.get(node, "centre")[k], after.get(other, "centre")[k])
    for old in list(moved):     # a level that both moves and stays is left alone; check() refuses a sketch on it
        if any(abs(old - c) <= MATCH for c in kept):
            del moved[old]
    return moved, kept


def keeps_order(before, after, m):
    """False when the edit carries a level past one that stays (a recess floor left above the moved top face):
    such a solid is inside out, whatever its faces say."""
    try:
        moved, kept = level_moves(before, after, m)
    except Refused:
        return False
    return all((old - c) * (new - c) > 0 for old, new in moved.items() for c in kept)


def _start(history, name):
    from .sldtree.archive import read_names
    owners = [r for r in read_names(history) if r.object_id is not None and isinstance(r.value, str)]
    rows = [r for r in owners if r.value == name]
    require(len(rows) == 1, "The feature %s is not in the history once" % name)
    return min([r.offset for r in owners if r.offset > rows[0].offset] or [len(history)])


def dimension_values(history, version, name):
    """Offsets of doubles that are dimension values, not positions: every named scalar, and every depth copy of
    the other Extruded Boss/Cut features. A later depth equal to a moved level (motor_emax_rs1106: Cut-Extrude2 is
    4 mm deep, and Cut-Extrude1's 4 mm floor moves) must keep its value."""
    from .sldtree.archive import read_names, read_scalars
    from . import native_extrude_depth as E
    names = read_names(history)
    keep = {s.offset for s in read_scalars(history, names, sw_version=version)}
    for row in names:
        if isinstance(row.value, str) and row.object_id is not None and row.value != name and E.FEATURE.match(row.value):
            try:
                feature = E.find_feature(history, version, row.value)
            except Exception:
                continue
            keep.update(at for at, _ in feature.copies)
    return keep


def hits(history, name, moved, keep=frozenset(), stays=()):
    """[(offset, new value)] for every double after feature `name`'s record that equals a moved level (or its
    negative), other than the dimension values in keep (overlapping doubles included) and doubles that are
    themselves a level that stays (camera_runcam_micro_eagle: its +19 mm face stays while -19 mm moves)."""
    start = _start(history, name)
    olds = [(o, n) for o, n in moved.items() if abs(o) > 1e-9]
    out = []
    i = start
    while i + 8 <= len(history):
        v = struct.unpack_from("<d", history, i)[0]
        hit = None
        if v == v and 1e-9 < abs(v) < 100.:
            for old, new in olds:
                if abs(v - old) <= MATCH:
                    hit = v + (new - old)
                elif abs(v + old) <= MATCH:
                    hit = v - (new - old)
                if hit is not None:
                    break
        if hit is not None and (any(abs(i - k) < 8 for k in keep) or any(abs(v - c) <= MATCH for c in stays)):
            hit = None
        if hit is None:
            i += 1
            continue
        out.append((i, hit))
        i += 8
    return out


def apply(history, chosen):
    data = bytearray(history)
    for offset, value in chosen:
        struct.pack_into("<d", data, offset, value)
    return bytes(data)


def settle(source, history, name, new_depth_mm, moved, m, build, keep=frozenset(), stays=()):
    """The written file (build(history bytes) -> file bytes) with the later positions moved, checked by verify().

    Most matches are the stored plane and level copies; a sketch coordinate that happens to equal a moved level
    is not. When moving every match changes a sketch's geometry, each match is kept only if the tree reader still
    reads the same geometry, and the result must then pass verify(). Returns (file bytes, matches moved)."""
    found = hits(history, name, moved, keep, stays)
    result = build(apply(history, found))
    old = _tree(source)
    if not readable(old):
        if partly(old, _tree(result), name, new_depth_mm) is None:
            return result, len(found)
        # a match that changes a sketch or another depth is not a stored level (sg90: a Sketch6 coordinate)
        chosen = [hit for hit in found if partly(old, _tree(build(apply(history, [hit]))), name, new_depth_mm) is None]
        result = build(apply(history, chosen))
        problem = partly(old, _tree(result), name, new_depth_mm)
        require(problem is None, problem or "")
        return result, len(chosen)
    problem = check(old, _tree(result), name, new_depth_mm, moved, m)
    if problem is None:
        return result, len(found)
    # A match that is some other number (a coordinate across the axis, a sketch on another plane, a depth) shows
    # itself when moved alone: drop those and try the rest together (camera_runcam_micro_eagle: Sketch3's x = 19
    # equals the moved z = 19 level; Boss-Extrude2's start and end must move together, so one at a time fails).
    rest = [hit for hit in found if not misplaced(old, _tree(build(apply(history, [hit]))), name, m)]
    if len(rest) < len(found):
        result = build(apply(history, rest))
        if check(old, _tree(result), name, new_depth_mm, moved, m) is None:
            return result, len(rest)
    chosen = []
    for hit in found:
        trial = build(apply(history, chosen + [hit]))
        if check(old, _tree(trial), name, new_depth_mm, moved, m, planes=False) is None:
            chosen.append(hit)
    result = build(apply(history, chosen))
    problem = check(old, _tree(result), name, new_depth_mm, moved, m)
    require(problem is None, problem or "")
    return result, len(chosen)


def misplaced(old, new, name, m):
    """True when moving one match alone does what no level move can: changes a sketch's points while its frame
    stays, or moves a sketch origin across the axis, or along it on a plane not square to it. (One copy alone often leaves a sketch frame or a later depth
    unreadable; that says nothing, since the copies only agree once all of them move.)"""
    if not new or not new.get("features"):
        return False
    a, b = old["features"], new["features"]
    if [f.get("name") for f in a] != [f.get("name") for f in b]:
        return False
    k = _axis(m)
    for f, g in zip(a, b):
        s, t = (f.get("sketch") or {}).get("to_model"), (g.get("sketch") or {}).get("to_model")
        if not s or not t:
            continue
        if s == t and (f.get("sketch") or {}).get("segments") != (g.get("sketch") or {}).get("segments"):
            return True     # a sketch point that happens to equal a level (its frame is unchanged)
        p, q = s["origin"], t["origin"]
        square = abs(abs(s["rotation"][3 * k + 2]) - 1.) <= 1e-9
        for j in range(3):
            if abs(p[j] - q[j]) > 1e-6 and (j != k or not square):
                return True
    return False


def readable(tree):
    """A tree the reader read without notes (a part it reads only in part is opened as an imported body anyway)."""
    return bool(tree) and bool(tree.get("features")) and not tree.get("errors")


def _tree(data):
    from . import sldtree
    handle, path = tempfile.mkstemp(suffix=".SLDPRT")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        return sldtree.read_tree(path)
    finally:
        os.remove(path)


def verify(source, written, name, new_depth_mm, moved, m):
    """Raise Refused unless check() passes on the source and written files, or partly() when the reader reads the
    source only with notes."""
    old = _tree(source)
    problem = (check if readable(old) else partly)(old, _tree(written), name, new_depth_mm, *(
        (moved, m) if readable(old) else ()))
    require(problem is None, problem or "")


def partly(old, new, name, new_depth_mm):
    """None when a source the tree reader reads only with notes reads back the same way: the same notes and features,
    `name` at the new depth, every other depth and sketch the same. (The plane check needs to know which face each
    sketch is on, which the notes leave open; FreeCAD's shape check still covers the solid.) A source the reader
    cannot read at all must stay unreadable (FreeCAD's shape check is then all there is)."""
    if not old or not old.get("features"):
        if new and new.get("features"):
            return "The written history reads differently from the part as opened"
        return None
    if not new or (new.get("errors") or []) != (old.get("errors") or []):
        return "The written history does not read back"
    return check(dict(old, errors=[]), dict(new, errors=[]), name, new_depth_mm, {}, (0., 0., 1.), planes=False)


def check(old, new, name, new_depth_mm, moved, m, *, planes=True):
    """None when the tree reader reads the written file as: the same features and sketch geometry, `name` at the
    new depth, every other depth the same, and (planes) each sketch plane's origin moved exactly as its level
    moved in the solid. Otherwise the reason."""
    if not readable(new) or (new.get("errors") or []) != (old.get("errors") or []):
        return "The written history does not read back"
    a, b = old["features"], new["features"]
    if [f.get("name") for f in a] != [f.get("name") for f in b]:
        return "The written history lists other features"
    k = _axis(m)
    edited = next(i for i, f in enumerate(a) if f.get("name") == name) if any(
        f.get("name") == name for f in a) else -1
    for i, (f, g) in enumerate(zip(a, b)):
        later = i > edited >= 0     # only features after `name` store positions the writer moved (see hits())
        if f.get("name") == name:
            if abs((g.get("depth") or 0.) - new_depth_mm) > 1e-6:
                return "The written depth does not read back"
        elif f.get("depth") != g.get("depth"):
            return "%s's depth changed in the history" % f.get("name")
        s, t = f.get("sketch") or {}, g.get("sketch") or {}
        if s.get("segments") != t.get("segments"):
            return "%s's geometry changed in the history" % f.get("name")
        if not planes or not s.get("to_model"):
            continue
        p, q = s["to_model"]["origin"], t["to_model"]["origin"]
        if s["to_model"]["rotation"] != t["to_model"]["rotation"]:
            return "%s's plane turned" % f.get("name")
        r = s["to_model"]["rotation"]
        square = abs(abs(r[3 * k + 2]) - 1.) <= 1e-9      # the sketch's normal is the extrude axis
        want = list(p)
        for o, n in moved.items():
            if later and square and abs(p[k] / 1000. - o) <= 1e-9:
                want[k] = n * 1000.
        if not all(abs(x - y) <= 1e-6 for x, y in zip(want, q)):
            return "%s's plane is stored at %s mm, the solid puts it at %s mm" % (
                f.get("name"), [round(x, 6) for x in q], [round(x, 6) for x in want])
    return None
