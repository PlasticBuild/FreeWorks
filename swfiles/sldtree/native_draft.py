# SPDX-License-Identifier: LGPL-2.1-or-later
"""The faces, neutral plane, direction and angle of a SOLIDWORKS neutral-plane draft (class moDraft_c).

Measured on the draft block (5 degrees, then 3, on the four sides of an extruded block, its bottom face neutral) and
on the drafts of six real parts (SOLIDWORKS 2021 to 2024). Every face reference names its face by the feature that
made it and a number, followed by the faces around it. The drafted faces are listed twice; in the first list a face
around it can come before its own name (AX-122C). One model point on each of
them follows, in the order of the first list. Files that have none (2021 and before, and some later ones) give the names
of the faces instead (open_faces.annotate_drafted_faces). A parting line draft (AX108B, AX-122C) has the same record with
the parting edges in the place of the faces. The direction
record names the neutral face or the neutral reference plane and keeps a point and the normal of its plane; behind the
normal stands whether the direction is reversed. The faces get narrower along that normal, or against it when it is
reversed. D1 is the angle."""

from math import isfinite, tau
import struct
from struct import pack, unpack_from

from .end_face import names_like

_PLANAR = pack("<2d", 1e100, 1e100)       # every face reference keeps this pair in front of the names of its faces
_NO_ENTITY = pack("<iiiI", -12345, -12345, -12345, 0)
_NEUTRAL_PLANE = 3                        # the kind of draft; step drafts are not measured
_EDGE = b"\x00\x02\x00\x00"              # 8 bytes before a pair: the reference is to an edge (3: a face)
_NAME_MAX = 40                            # bytes from one face name to the next, or to the points


class DraftConflict(ValueError):
    """The record is a draft, but it is not the measured one or its parts disagree."""


def _check(condition, message):
    if not condition:
        raise DraftConflict(message)


def _face(payload, at, end):
    """(own name, names around it, offset behind the last number) of the face reference whose pair is at ``at``. A name
    is (class of the name, object id of the feature that made the face, its stamp, number); a face that a later
    feature took over has that feature's (class, object id, stamp) in front."""
    _check(at >= 22 and payload[at + 16:at + 18] == bytes(2), "Unmeasured face reference of a draft")
    token, one, zero, count = unpack_from("<H3I", payload, at - 22)
    cursor, faces, front = at + 18, [], ()
    _check(0x8000 < token < 0xFF00 and (one, zero) == (1, 0) and 3 <= count <= 1000
           and payload[cursor + 2:cursor + 4] == bytes(2), "Unmeasured face reference of a draft")
    made_by = payload[cursor + 2:cursor + 8]       # the same two classes in every name
    extension, maker = unpack_from("<2H", made_by, 2)
    _check(0x8000 < extension < 0xFF00 and 0 < maker < 0x8000, "Unmeasured face reference of a draft")
    while True:
        _check(cursor + 20 <= end, "A face reference of a draft is cut off")
        label, = unpack_from("<H", payload, cursor)
        feature, stamp, number = unpack_from("<3I", payload, cursor + 8)
        _check(0x8000 < label < 0xFF00 and feature, "A face of a draft is not named by the feature that made it")
        if payload[cursor + 18:cursor + 24] == made_by:
            front += (label, feature, stamp)
            cursor += 16
            continue
        faces.append((*front, label, feature, stamp, number))
        cursor, front = cursor + 20, ()
        found = payload.find(made_by, cursor + 2, min(cursor + _NAME_MAX, end))
        if found < 0:
            break
        cursor = found - 2
    _check(len(faces) >= 3, "Unmeasured face reference of a draft")
    return faces[0], faces[1:], cursor


def _reads(payload, at, end):
    try:
        return bool(_face(payload, at, end))
    except (DraftConflict, struct.error):
        return False


def _points(payload, start, end, count):
    """One model point for each drafted face, behind the last face reference."""
    found = []
    for at in range(start + 16, min(start + 24 + _NAME_MAX, end - 4 - 24 * count) + 1):
        # sixteen zeros, or ten, a class and twelve zeros
        if unpack_from("<I", payload, at)[0] == count and not any(payload[at - 12:at]) and (
                not any(payload[at - 16:at - 12]) or at >= start + 24 and not any(payload[at - 24:at - 14])):
            values = [value * 1000.0 for value in unpack_from("<%dd" % (3 * count), payload, at + 4)]
            if all(isfinite(value) and abs(value) < 1e7 for value in values):
                found.append([values[i:i + 3] for i in range(0, len(values), 3)])
    _check(len(found) == 1, "The draft does not keep one point for each face")
    return found[0]


def _neutral(payload, at, end):
    """(point, unit normal, reversed) of the neutral plane; ``at`` is the empty entity of the direction record."""
    _check(payload[at + 20:at + 32] == bytes(12) and at + 200 <= end, "The neutral plane of a draft is not read")
    # the extent of the plane, a point on it and its normal; some files have no -1 in front of them
    start = at + (36 if payload[at + 32:at + 36] == b"\xff" * 4 else 32)
    values = unpack_from("<10d", payload, start)
    normal = values[7:]
    _check(all(isfinite(value) for value in values) and abs(sum(n * n for n in normal) - 1.0) < 1e-12,
           "The neutral plane of a draft is not read")
    behind = start + 80
    framed = payload[behind]              # a reference plane keeps its three axes here
    _check(framed in (0, 1), "The neutral plane of a draft is not read")
    side = behind + 58 + 72 * framed
    _check(side + 9 <= end and payload[side] in (0, 1) and not any(payload[side + 1:side + 5])
           and unpack_from("<I", payload, side + 5)[0] == _NEUTRAL_PLANE, "The direction of a draft is not read")
    return [value * 1000.0 for value in values[4:7]], list(normal), bool(payload[side]), bool(framed)


def _kind_at(payload, at):
    """Where the kind of the draft stands, behind the plane of the direction record (see _neutral)."""
    start = at + (36 if payload[at + 32:at + 36] == b"\xff" * 4 else 32)
    return start + 80 + 58 + 72 * payload[start + 80] + 5


def read_draft(payload, owner, end, names, scalars):
    """The operation properties of a measured draft; DraftConflict for any other one."""
    try:
        return _read_draft(payload, owner, end, names, scalars)
    except struct.error as exc:
        raise DraftConflict("A draft record is cut off") from exc


def _read_draft(payload, owner, end, names, scalars):
    labels = {name.offset: name.value for name in names}
    rows = [row for row in scalars if owner.offset < row.name_offset < end]
    _check([labels.get(row.name_offset) for row in rows] == ["D1"] and rows[0].object_id and not rows[0].retired,
           "The draft does not have one angle")
    angle = rows[0].value
    _check(isfinite(angle) and 0.0 < angle < tau / 4, "The draft has no possible angle")
    empty = payload.find(_NO_ENTITY, rows[0].offset, end)
    _check(empty >= 0 and payload.find(_NO_ENTITY, empty + 1, end) < 0, "The draft does not have one direction record")
    point, normal, reverse, framed = _neutral(payload, empty, end)

    marks, at = [], payload.find(_PLANAR, rows[0].offset, end)
    while at >= 0:
        marks.append(at)
        at = payload.find(_PLANAR, at + 16, end)
    neutral = [mark for mark in marks if mark < empty]
    marks = marks[len(neutral):]
    if len(neutral) > 1:            # another reference in front of the one to the neutral face (AX-103C)
        neutral = [mark for mark in neutral if _reads(payload, mark, empty)]
    _check(len(neutral) == (0 if framed else 1), "The neutral plane of a draft is not read")
    _check(len(marks) >= 2 and len(marks) % 2 == 0, "The faces of the draft are not listed twice")
    faces = [_face(payload, mark, end) for mark in marks]
    count = len(faces) // 2
    second = {tuple(sorted([own, *near])): (own, near) for own, near, _end in faces[count:]}
    same = [tuple(sorted([own, *near])) for own, near, _end in faces[:count]]
    # a face is listed once; of the edges of a parting line several can run along one drafted face (AX-103C)
    once = second if all(payload[mark - 8:mark - 4] == _EDGE for mark in marks) else {own for own, _near in second.values()}
    _check(len(once) == count and sorted(same) == sorted(second),
           "The two lists of drafted faces differ")
    first = [(*second[names], None) for names in same]
    names_of = None
    try:
        points = _points(payload, faces[-1][2], end, count)
    except DraftConflict:
        _check(all(len(own) == 4 for own, _near, _end in first), "The draft does not keep one point for each face")
        at = marks[0] + 18
        points = None

        def named(face):
            name = (*face[1:], face[0])
            return {"name": name, "names": names_like(payload, payload[at + 4:at + 8], name)}
        names_of = [{**named(own), "near": [named(face) for face in near if len(face) == 4]} for own, near, _end in first]

    order = {own: number for number, (own, _near, _end) in enumerate(first)}
    if points is None and unpack_from("<H", payload, _kind_at(payload, empty) + 4)[0] and all(
            payload[mark - 8:mark - 4] == _EDGE for mark in marks) and all(len(near[0]) == 4 for _own, near, _end in first):
        # a list of flags (Other Face) follows the kind, and every reference is to an edge: a parting line draft. An
        # edge is named by the face that is drafted, the one on its other side and then the two at its ends
        listed = [face["name"] for row in names_of for face in (row, *row["near"])]
        for row in names_of:
            row["across"] = across = row["near"][0]
            sides = {}
            for name in listed:
                if name[:2] == across["name"][:2] and name[3] != across["name"][3]:
                    sides.setdefault(name[3], set()).add(name[2])
            if across["name"][2] < 2 and len(sides) == 1 and all(0 not in found and max(found) > 1 for found in sides.values()):
                across["end"] = True
    draft = {"angle": angle, "faces": points,
             "beside": [sorted({order[face] for face in near if face in order}) for _own, near, _end in first],
             "neutral_point": point, "neutral_normal": normal, "reverse": reverse}
    if names_of:
        draft["named"] = names_of
    if framed:
        plane, = unpack_from("<I", payload, empty - 38)
        named = [name.value for name in names if name.object_id == plane]
        _check(plane and len(named) == 1, "The neutral plane of a draft is not in the file")
        draft["neutral_plane"] = named[0]
    else:
        own, around, _end = _face(payload, neutral[0], empty)
        _check(own not in order, "The neutral face of a draft is drafted too")
        draft["on_neutral"] = [number for number, (face, near, _end) in enumerate(first) if own in near or face in around]
    return {"native_draft": draft}
