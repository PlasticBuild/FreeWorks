# SPDX-License-Identifier: LGPL-2.1-or-later
"""Decode the measured saved face selection for a terminal Delete and Patch."""

from math import hypot, isclose, isfinite
from struct import pack, pack_into, unpack_from

from .archive import read_classes, read_names
from .sketch_markers import _point_record, _record_head


CLASS = "moDelFaceData_c"
CYLINDER = b"moCylinderRef_w"
SINGLE = b"moSingleFaceRef_w"
PLANE = b"moPlaneRef_w"
_PLANE_HEIGHT = 419
_PLANE_ORDINAL_FIELDS = (199, 243, 283)
_PLANE_ORDINALS = {"top": (1, 1, 3), "bottom": (0, 3, 1)}
_CIRCLE_POINTS = ((259, 401), (568, 710))
_RADIUS_VALUE_SLOTS = ((1115, 2188, 2446), (1273, 3707, 3965))
_SHEET_EDGES = b"\xff\xff\x00\x00\x0e\x00su_CDWordArray" + bytes.fromhex("02000100000002000000")
_SINGLE_EDGE_GROUP = _SHEET_EDGES + bytes(4)
# The second group's archive-local handle changes when rollback reorders the
# native object list. All three measured handles have the same group payload.
_TWO_EDGE_GROUPS = tuple(_SHEET_EDGES + pack("<HHIII", handle, 2, 3, 4, 0)
                         for handle in (0x81cb, 0x81cc, 0x81cd))


def body_roster(config, *, allow_pending_cache=False):
    """Read the configuration's saved body records and their feature owners."""
    if len(config) < 18:
        raise ValueError("The native configuration body roster is incomplete")
    start = 18 + unpack_from("<I", config, 14)[0]
    if start + 18 > len(config) or not config.startswith(b"\xff\xff\x01\x00\x08\x00moPart_c"):
        raise ValueError("The native configuration body roster moved")
    count = unpack_from("<I", config, start + 14)[0]
    if (count not in (1, 2, 3)
            or unpack_from("<I", config, start)[0] != len(config) - start - 4
            or not config.startswith(b"\xff\xff\x01\x00\x08\x00moAtom_c", start + 18)
            or not config.startswith(b"\xff\xff\x01\x00\x0a\x00moRelMgr_c", start + 74 + count * 88)):
        raise ValueError("The native configuration body roster moved")
    records = {}
    cache_sizes = {}
    for index in range(count):
        record = start + 66 + index * 88
        ident, upstream, feature, owner = unpack_from("<4I", config, record)
        size, solid, duplicate = unpack_from("<3I", config, record + 36)
        if feature != owner or not size or not duplicate or feature in records:
            raise ValueError("The measured configuration body ownership changed")
        cache_sizes[feature] = (size, duplicate)
        records[feature] = ident, upstream, solid
    # One native rollback save can keep the prior serialized size next to
    # the new size for every body. The pair must be the same across the roster.
    stale = {owner for owner, (size, previous) in cache_sizes.items() if size != previous}
    if stale:
        uniform = len(set(cache_sizes.values())) == 1
        # A rolled-back native edit can refresh the active body and leave a
        # matching older cache pair on one or both inactive bodies.
        active = {owner for owner in (34, 42) if owner in records and records[owner][1] == 0}
        refreshed_active = (records.keys() in ({34, 42}, {34, 42, 43}) and len(active) == 1
                            and stale.isdisjoint(active) and len({cache_sizes[owner] for owner in stale}) == 1)
        if not allow_pending_cache or not (uniform or refreshed_active):
            raise ValueError("The measured configuration body cache sizes disagree")
    return start, records


def rollback_tip(config, manager, mode):
    """Recover the saved Pad or Cut position from the active body list and roster."""
    classes = read_classes(manager)
    markers = [offset for offset, cls in classes if cls == "moLinkedAtomIdNode_c"]
    if len(markers) != 1:
        return None
    at = markers[0] - 8
    if at < 0 or at + 92 > len(manager):
        return None
    count, ident = unpack_from("<II", manager, at)
    if count not in (1, 2) or ident != 101 or unpack_from("<IHI", manager, at + 34) != (101, 1, 34):
        return None
    if count == 1:
        if unpack_from("<I", manager, at + 64)[0] != 0:
            return None
    elif (unpack_from("<I", manager, at + 64)[0] != 1
          or unpack_from("<IHIHI", manager, at + 74) != (102, 0x8009, 102, 1, 42)):
        return None
    try:
        config_start, rows = body_roster(config, allow_pending_cache=True)
    except ValueError:
        return None
    active_owner, active_id = (34, 101) if count == 1 else (42, 102)
    if (mode == 3 and rows == {active_owner: (active_id, 0, 1)}
            and unpack_from("<I", config, config_start + 10)[0] == 103):
        # A native edit while rolled back can retain only the body's active cache.
        return active_owner
    if (rows.keys() not in ({34, 42}, {34, 42, 43}) or rows[34] != (101, int(count != 1), 1)
            or rows[42] != (102, int(count != 2), 1)):
        return None
    # A rebuild while rolled back can discard the terminal body without removing its feature.
    terminal = rows.get(43)
    if terminal is not None and (terminal[0] not in (103, 104) or terminal[1:] != (0, int(mode != 0))):
        return None
    return 34 if count == 1 else 42


def _circle_points(history):
    names = read_names(history)
    sketch, = (item.offset for item in names if (item.value, item.object_id) == ("Sketch2", 35))
    cut, = (item.offset for item in names if (item.value, item.object_id) == ("Cut-Extrude1", 42))
    if sketch + 726 > cut or not history.startswith(b"\xff\xff\x01\x00\x0b\x00sgArcHandle", sketch + 421):
        raise ValueError("Expected the measured two-bore Sketch2")
    offsets = tuple(tuple(sketch + offset for offset in pair) for pair in _CIRCLE_POINTS)
    for at in (value for pair in offsets for value in pair):
        if (history[at - 2:at] != b"\x1e\x00" or not _record_head(history, at - 66)
                or not _point_record(history, at - 66)):
            raise ValueError("The cut circle point records moved")
    return offsets


def read_circles(history):
    """Recover the two original circle identities in native ordinal order, in metres."""
    circles = []
    for center, rim in _circle_points(history):
        x, y = unpack_from("<2d", history, center)
        u, v = unpack_from("<2d", history, rim)
        radius = round(hypot(u - x, v - y), 15)
        if not all(map(isfinite, (x, y, radius))) or radius <= 0:
            raise ValueError("Invalid native circle center or radius")
        circles.append((x, y, radius))
    return tuple(circles)


def write_circles(history, before, after):
    result = bytearray(history)
    for (center, rim), (x, y, old_radius), (u, v, radius) in zip(
            _circle_points(history), before, after, strict=True):
        if (x, y, old_radius) != (u, v, radius):
            rim_x, rim_y = unpack_from("<2d", history, rim)
            pack_into("<2d", result, center, u, v)
            pack_into("<2d", result, rim, u + (rim_x - x) * radius / old_radius,
                      v + (rim_y - y) * radius / old_radius)
    return bytes(result)


def radius_slots(history):
    """Find both driving radius records and their two saved display values."""
    points = _circle_points(history)
    sketch = points[0][0] - _CIRCLE_POINTS[0][0]
    cut, = (item.offset for item in read_names(history) if (item.value, item.object_id) == ("Cut-Extrude1", 42))
    display = b"\xff\xff\x01\x00\x14\x00moDisplayRadialDim_c"
    if history.find(display, sketch, cut) < 0:
        return ()
    if not (sketch + 3980 < cut and history.startswith(display, sketch + 1402)
            and history.startswith(b"\xff\xff\x01\x00\x15\x00moSkDimHandleRadial_c", sketch + 1984)):
        raise ValueError("Unsupported radial dimensions in the two-bore sketch")
    slots = tuple(tuple(sketch + offset for offset in row) for row in _RADIUS_VALUE_SLOTS)
    for index, ((value, presentation, cache), (x, y, radius)) in enumerate(zip(slots, read_circles(history), strict=True)):
        name = f"D{index + 1}".encode("utf-16-le")
        if not (history.startswith(b"\xff\xfe\xff\x02" + name, value - 30)
                and unpack_from("<I", history, value + 11) == (44 + index,)
                and history[value + 29:value + 38] == bytes.fromhex("000003000000020000")
                and history[value + 43:value + 45] in (b"\x33\x81", b"\x34\x81", b"\x35\x81")
                and history[value + 45:value + 47] == bytes((index, 0))
                and all(isclose(unpack_from("<d", history, at)[0], radius, abs_tol=1e-12, rel_tol=0)
                        for at in (value, presentation, cache))
                and all(isclose(actual, wanted, abs_tol=1e-12, rel_tol=0)
                        for gap in (16, 64) for actual, wanted in
                        zip(unpack_from("<2d", history, presentation + gap), (x, y), strict=True))):
            raise ValueError("A native driving radius or its circle owner differs")
    return slots


def write_driving_radii(history, slots, before, after):
    """Keep the two saved radial handles attached to their original circle centers."""
    result = bytearray(history)
    for values, old, new in zip(slots, before, after, strict=True):
        if old[:2] != new[:2]:
            _, presentation, _ = values
            for gap in (16, 64):
                pack_into("<2d", result, presentation + gap, *new[:2])
        if old[2] != new[2]:
            for offset in values:
                pack_into("<d", result, offset, new[2])
    radius_slots(result)
    return result


def read_selection(history):
    offsets = [offset+6 for offset,name in read_classes(history) if name==CLASS]
    if len(offsets) != 1:
        return None
    start = offsets[0]
    tail = history[start:]
    if len(tail) < 400 or unpack_from("<IH",tail,len(CLASS)) != (1,1):
        return None
    if tail.startswith(PLANE, 27):
        return _read_cap(tail, start)
    if tail[27:].startswith(CYLINDER):
        if len(tail)==484:
            option = 462
            groups = 0
        elif (tail.startswith(b"\xff\xff\x01\x00\x0c\x00moCompEdge_c",460)
              and tail.startswith(b"\xff\xff\x01\x00\x0b\x00moEdgeRef_c",564)
              and tail.endswith((_SINGLE_EDGE_GROUP, *_TWO_EDGE_GROUPS))):
            trailer, = (suffix for suffix in (_SINGLE_EDGE_GROUP, *_TWO_EDGE_GROUPS) if tail.endswith(suffix))
            option = len(tail) - len(trailer) - 18
            groups = 1 if trailer == _SINGLE_EDGE_GROUP else 2
        else:
            return None
        stored, tag, tangent, enabled, groups_saved = unpack_from("<IIIIH", tail, option)
        if (stored not in ((0,1,2) if groups else (1,2)) or tag != 2 or groups_saved != groups
                or (tangent,enabled) not in (((0,0),(3,1)) if stored == 2 else ((0,0),))):
            return None
        mode = 3 if enabled else stored
        if tail[48:60]!=b"moCompFace_c" or unpack_from("<I",tail,194)[0]!=42:
            return None
        body_id, same_id = unpack_from("<II",tail,69)
        ordinal, = unpack_from("<I",tail,202)
        point = unpack_from("<3d",tail,380)
        radius, = unpack_from("<d",tail,428)
        if not body_id or body_id!=same_id or ordinal not in (1,2) or not all(map(isfinite,(*point,radius))) or radius<=0:
            return None
        return {"offset":start,"point":point,"radius":radius,"ordinal":ordinal,"body_id":body_id,
                "mode":mode,"tangent_offset":start+option+8}
    if tail[27:].startswith(SINGLE) and len(tail)==440 and tail[50:62]==b"moCompFace_c":
        ordinal, = unpack_from("<I",tail,204)
        body_id, same_id = unpack_from("<II",tail,71)
        if (unpack_from("<I",tail,196)[0]==42 and unpack_from("<IH",tail,418)==(1,2)
                and ordinal in (1,2) and body_id and body_id==same_id):
            return {"offset":start,"point":None,"ordinal":ordinal,"body_id":body_id,"mode":1}
    return None


def _read_cap(tail, start):
    if len(tail) == 555:
        option, groups = 533, 0
    elif (len(tail) == 1284 and tail.endswith(_SINGLE_EDGE_GROUP)
          and tail.startswith(b"\xff\xff\x01\x00\x0c\x00moCompEdge_c", 531)
          and tail.startswith(b"\xff\xff\x01\x00\x0b\x00moEdgeRef_c", 635)):
        option, groups = 1232, 1
    else:
        return None
    height = unpack_from("<d", tail, _PLANE_HEIGHT)[0]
    normal = unpack_from("<3d", tail, 427)
    ids = tuple(unpack_from("<I", tail, at)[0] for at in _PLANE_ORDINAL_FIELDS)
    if normal == (0., 0., 1.) and height > 0 and isfinite(height):
        plane = "top"
    elif normal == (0., 0., -1.) and height == 0.:
        plane = "bottom"
    else:
        return None
    if (not tail.startswith(b"moCompFace_c", 45) or unpack_from("<II", tail, 66) != (102, 102)
            or unpack_from("<I", tail, 191) != (34,)
            or unpack_from("<3d", tail, 403) != (0., 0., height)
            or ids != _PLANE_ORDINALS[plane]
            or unpack_from("<IIIIH", tail, option) != (2, 2, 3, 1, groups)):
        return None
    return {"offset": start, "body_id": 102, "mode": 3, "plane": plane, "height": height}


def write_cap(history, selection, plane, depth):
    """Move the recorded face pick and its ordered boundary references to a stock cap."""
    start = selection["offset"]
    result = bytearray(history)
    height = depth if plane == "top" else 0.
    pack_into("<d", result, start + _PLANE_HEIGHT, height)
    if plane != selection["plane"]:
        for at, ordinal in zip(_PLANE_ORDINAL_FIELDS, _PLANE_ORDINALS[plane], strict=True):
            pack_into("<I", result, start + at, ordinal)
        normal = (-0., -0., 1.) if plane == "top" else (0., 0., -1.)
        pack_into("<3d", result, start + 427, *normal)
    saved = read_selection(result)
    if saved is None or (saved["plane"], saved["height"]) != (plane, height):
        raise ValueError("The planar tangent-fill selection failed readback")
    return result


def write_tangent_mode(history, selection, mode):
    if selection["mode"] not in (2, 3) or mode not in (2, 3):
        raise ValueError("Tangent fill applies to the measured Fill operation")
    result = bytearray(history)
    pack_into("<II", result, selection["tangent_offset"], *((3, 1) if mode == 3 else (0, 0)))
    saved = read_selection(result)
    if saved is None or saved["mode"] != mode or saved["ordinal"] != selection["ordinal"]:
        raise ValueError("The native tangent fill fields failed readback")
    return result


def describe(tree, history, seed):
    selected = read_selection(history)
    if not selected:
        return None
    rows = [object for object in tree["features"] if object.get("kind")!="plane"]
    if len(rows)!=4 or tuple(row["type"] for row in rows)!=("ProfileFeature","Extrusion","ProfileFeature","Cut"):
        return None
    _,pad,profile,cut = rows
    if cut["name"]!=seed or cut.get("end")!="through_all" or pad.get("end")!="blind" or any(
            row.get("suppressed") for row in rows):
        return None
    sketch = profile["sketch"]
    placement = sketch.get("to_model")
    if placement!={"origin":[0.,0.,0.],"rotation":[1.,0.,0.,0.,1.,0.,0.,0.,1.],"scale":1.}:
        return None
    circles = [segment for segment in sketch["segments"] if not segment.get("construction")]
    if len(circles) not in (1,2) or any(
            not c.get("full_circle") or c["center"][2]!=0 or c["radius"]<=0 for c in circles):
        return None
    candidates = [(*circle["center"][:2],circle["radius"]) for circle in circles]
    mode = selected["mode"]
    if mode != 1 and len(candidates) != 2:
        return None
    expected = None
    if len(candidates) == 2:
        try:
            ordered = tuple(tuple(value * 1000 for value in circle) for circle in read_circles(history))
        except ValueError:
            ordered = ()
        close = lambda a, b: isclose(a, b, rel_tol=0, abs_tol=1e-8)
        if ordered and all(sum(all(close(a, b) for a, b in zip(circle, target, strict=True))
                               for circle in candidates) == 1 for target in ordered):
            if sketch.get("dimensions"):
                if not radius_slots(history) or {d["name"] for d in sketch["dimensions"]} != {"D1@Sketch2", "D2@Sketch2"}:
                    return None
                sketch["native_patch_radii"] = tuple(
                    (f"D{index + 1}", next(segment["index"] for segment, candidate in zip(circles, candidates, strict=True)
                                           if all(close(a, b) for a, b in zip(candidate, target, strict=True))), target[2])
                    for index, target in enumerate(ordered))
                for dimension in sketch["dimensions"]:
                    dimension["driving"] = True
            # A recovered face ordinal survives edits to Sketch2. The recorded
            # axis and radius may still describe the old pick after native rebuild.
            expected = selected.get("plane") or ordered[selected["ordinal"] - 1]
            return {"patch_candidates": candidates, "patch_expected": expected,
                    "delete_face_mode": mode}
    if mode != 1:
        return None
    if selected["point"] is not None:
        x,y,z = selected["point"]
        expected = tuple(value*1000 for value in (x,y,selected["radius"]))
        close = lambda a,b: isclose(a,b,rel_tol=0,abs_tol=1e-8)
        # SOLIDWORKS preserves the pick point at the previous Pad height after
        # a depth edit. The cylinder axis and radius still identify the wall.
        if z <= 0 or not any(
                all(close(a,b) for a,b in zip(circle,expected)) for circle in candidates):
            return None
    return {"patch_candidates":candidates,"patch_expected":expected,"delete_face_mode":mode}
