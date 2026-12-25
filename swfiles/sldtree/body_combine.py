# SPDX-License-Identifier: LGPL-2.1-or-later
"""Recover the operands and operation of a measured SOLIDWORKS Combine feature."""

import re
from math import isclose, isfinite
from pathlib import PureWindowsPath
from struct import pack, unpack_from

from .archive import read_scalars
from .normalize import row_position


_INPUTS = (26, 32, 33, 40)
_COMBINE = b"moCombineBodies_c"
_BODY = b"\xff\xff\x01\x00\x11\x00moCompSolidBody_c"
_OPERATIONS = ("Add", "Subtract", "Common")
_TAIL_START = b"\x00" * 5 + b"\x68\x42" + b"\x00" * 10 + b"\x01\x00\x00\x00"
_OUTCOME = b"\xff" * 4
_ORIGIN_PROJECTION = b"\xff\xfe\xff\x0d" + "Point1@Origin".encode("utf-16le")
_STOCK_ORIGIN_RELATION = (pack("<i16xIIHI", -1, 9, 2, 0, 0xfffe)
                          + pack("<HHiiHHii", 0x80b9, 4, -1, 0, 0x80b9, 0, -1, 0))
FILLET_NAME = "Stock corner fillet"
_FILLET_DECL = b"\xff\xff\x01\x00\x08\x00Fillet_c"
_RADIUS_DECL = b"\xff\xff\x01\x00\x11\x00ThreeDRadiusDim_c"
_EDGE_DECL = b"\xff\xff\x01\x00\x0c\x00moCompEdge_c"


def anchored_stock(history, start, end):
    at = history.find(_ORIGIN_PROJECTION, start, end)
    return at >= 0 and history.count(_STOCK_ORIGIN_RELATION, at + len(_ORIGIN_PROJECTION), end) == 1


def operation_record(history, feature_offset):
    if history[feature_offset - len(_COMBINE):feature_offset] != _COMBINE:
        return None
    feature = history[feature_offset:]
    body = feature.find(_BODY)
    if body < 58 or feature.count(_BODY) != 1 or len(feature) - body != 704:
        return None
    tag, selection, retained = unpack_from("<III", feature, body - 54)
    if tag != 1 or selection != 103 or retained not in (101, 102):
        return None
    tail = feature[-114:]
    if not (tail.startswith(_TAIL_START) and tail[93:97] == _OUTCOME
            and tail[101:105] == bytes(4) and tail[109:] == bytes(5)):
        return None
    # The reversed subtraction control swaps these two body references while
    # retaining the same operation code and feature label.
    tool, = unpack_from("<I", tail, 21)
    result, = unpack_from("<I", tail, 97)
    mode, = unpack_from("<I", tail, 105)
    if {retained, tool} != {101, 102} or mode >= len(_OPERATIONS) or result <= 103:
        return None
    return _OPERATIONS[mode], retained, tool


def _fillet_self_reference(history, owner, extra):
    """Recognize the optional SOLIDWORKS self-reference before the edge."""
    prefix = b"\xea\x80\xec\x80\xff\xfe\xff"
    second = b"\xec\x80\xff\xfe\xff"
    start = owner + 347
    if not history.startswith(prefix, start):
        return False
    size = start + len(prefix)
    path_length = history[size]
    path_end = size + 1 + 2 * path_length
    if not history.startswith(second, path_end):
        return False
    model_size = path_end + len(second)
    model_length = history[model_size]
    end = model_size + 1 + 2 * model_length
    if (extra != 83 + 2 * (path_length + model_length) or not path_length or not model_length
            or not history.startswith(b"\x02\0\0", end)
            or not history.startswith(b"\xff\xfe\xff\x07" + "Default".encode("utf-16le"), end + 37)):
        return False
    try:
        path = PureWindowsPath(history[size + 1:path_end].decode("utf-16le"))
        model = history[model_size + 1:end].decode("utf-16le")
    except UnicodeDecodeError:
        return False
    return path.is_absolute() and path.suffix.casefold() == ".sldprt" and path.stem == model


def corner_fillet(history, names):
    """Return the measured terminal constant fillet's class boundary and D1."""
    records = [row for row in names if row.object_id == 43 and row.value == FILLET_NAME]
    if len(records) != 1:
        return None
    owner = records[0].offset
    boundary = owner - len(_FILLET_DECL)
    extra = len(history) - owner - 3783
    if (extra < 0 or not history.startswith(_FILLET_DECL, boundary)
            or (extra and not _fillet_self_reference(history, owner, extra))
            or not history.startswith(_EDGE_DECL, owner + 571 + extra)
            or not history.startswith(_RADIUS_DECL, owner + 1482 + extra)):
        return None
    drivers = [row for row in read_scalars(history, names, sw_version=17000)
               if row.object_id == 42 and row.offset == owner + 1543 + extra and row.name_offset == owner + 1511 + extra]
    if len(drivers) != 1 or not isfinite(drivers[0].value) or drivers[0].value <= 0.:
        return None
    return boundary, drivers[0]


_GENERAL_TAIL = re.compile(rb"\0{4}\xff{4}\0{4}(?:\xc7\xcf\xff\xff){3}\0{4}(.{4})\0{12}\xff{4}", re.S)
_FORMATS = (0, *range(8000, 21000, 1000))


def _selection(history, start, at):
    """What general_record gives, for the record whose tail stands at ``at``, or None."""
    if at - 24 < start or at + 60 > len(history) or history[at - 20:at - 4] != bytes(16):
        return None
    main, = unpack_from("<I", history, at - 4)
    _result, zero, mode = unpack_from("<III", history, at + 48)
    if zero or mode >= len(_OPERATIONS) or main <= 100:
        return None
    ids_end = at - 24
    for count in range(1, 65):
        head = ids_end - 4 * count - 4
        if head < start:
            break
        if unpack_from("<I", history, head)[0] == count:
            listed = unpack_from("<%dI" % count, history, head + 4)
            if all(100 < body < 0x10000 for body in listed) and len(set(listed)) == count:
                return _OPERATIONS[mode], main, list(listed)
    return None


def general_record(history, start, end):
    """(operation, main body id, listed body ids) of a Combine record of any shape, or None.

    The record ends: u32 count, the listed body ids, 4 bytes, 16 zero bytes, the main body id,
    u32 0, u32 -1, u32 0, three ``c7 cf ff ff`` words, u32 0, a file format number or 0, 12 zero bytes,
    u32 -1, the result, u32 0 and the operation (0 add, 1 subtract, 2 common). The two-pad layout
    ``operation_record`` reads is one case of it. In front of it a body list with the same tail but
    no operation can stand.
    """
    found = [_selection(history, start, hit.start()) for hit in _GENERAL_TAIL.finditer(history, start, end)
             if unpack_from("<I", hit[1])[0] in _FORMATS]
    found = [selection for selection in found if selection]
    return found[0] if len(found) == 1 else None


def _general(tree, raw, history, names, combined):
    """Add a Combine of any shape as a "combine_bodies" row in its tree position."""
    owners = [item for item in names if item.object_id == combined["source_id"] and item.value == combined["name"]]
    if len(owners) != 1 or history[owners[0].offset - len(_COMBINE) - 6:owners[0].offset].find(_COMBINE) < 0:
        return False
    start = owners[0].offset
    later = [item.offset for item in names if item.offset > start and item.object_id is not None
             and item.object_id != combined["source_id"]]
    end = min(later) if later else len(history)
    selection = general_record(history, start, end)
    if selection is None:
        return False
    operation, main, listed = selection
    record = {"name": combined["name"], "type": "Combine", "kind": "combine_bodies",
              "operation": operation.lower(), "parents": [], "suppressed": bool(combined["suppressed"]),
              "native_body_ids": {"main": main, "listed": listed}}
    features = tree["features"]
    position = row_position(features, raw, names, combined)
    # A boss after the first solid that starts a new body (Merge result off) is only named when it
    # is the one way to get the bodies Combine lists: as many bosses as extra bodies, and no
    # pattern, mirror, split or body operation in between.
    solids = [item for item in features[:position] if item.get("type") not in ("RefPlane", "ProfileFeature")]
    extra = [body for body in listed if body != main]
    bosses = [item for item in solids[1:] if item.get("type") in ("Extrusion", "Revolution")
              and item.get("operation") == "join"]
    others = [item for item in solids[1:] if item not in bosses
              and item.get("type") not in ("Cut", "RevCut", "Fillet", "Chamfer", "HoleWzd")]
    if solids and extra and len(bosses) == len(extra) and not others:
        for item in bosses:
            item["merge"] = False
    features.insert(position, record)
    tree["native_combine_bodies"] = True
    return True


def annotate(tree, raw, history, names, version):
    """Return false for a recognized Combine file outside the verified layout."""
    records = [row for row in raw if row["kind"] == "Combine"]
    if not records:
        return True
    if version not in (16000, 17000) or history is None:
        return False
    if version == 16000 or len(records) != 1 or records[0]["source_id"] != 41:
        return all(_general(tree, raw, history, names, row) for row in records)
    combined, = records
    if combined["source_id"] != 41 or combined["suppressed"]:
        return False
    roles = [item for item in names if item.object_id in (*_INPUTS, 41)]
    if tuple(item.object_id for item in roles) != (*_INPUTS, 41):
        return False
    end = roles[-1]
    features = tree["features"]
    fillet = None
    if len(features) == 8 and features[-1]["kind"] == "fillet" and features[-1]["name"] == FILLET_NAME:
        fillet = corner_fillet(history, names)
        if fillet is None:
            return False
    # A following class occupies the four bytes reserved for the terminal
    # history marker when Combine is the last feature.
    standalone = history if fillet is None else history[:fillet[0]] + bytes(4)
    selection = operation_record(standalone, end.offset)
    if end.value != combined["name"] or selection is None:
        return False
    operation, retained, tool = selection

    inputs = features[3:] if fillet is None else features[3:-1]
    if len(inputs) != len(_INPUTS) or tuple(item["name"] for item in inputs) != tuple(row.value for row in roles[:-1]):
        return False
    stock_sketch, stock, tool_sketch, tool_pad = inputs
    for sketch, extrusion in ((stock_sketch, stock), (tool_sketch, tool_pad)):
        segments = sketch.get("sketch", {}).get("segments", ())
        if (sketch["type"] != "ProfileFeature" or len(segments) != 4
                or any(segment["kind"] != "line" or segment["construction"] for segment in segments)
                or extrusion["type"] != "Extrusion" or extrusion.get("end") != "blind"
                or extrusion.get("reverse") or extrusion.get("thin") or extrusion.get("both_directions")
                or not extrusion.get("depth", 0) > 0 or sketch["name"] not in extrusion.get("parents", ())
                or sketch.get("suppressed") or extrusion.get("suppressed")):
            return False
    for sketch, extrusion in ((stock_sketch, stock), (tool_sketch, tool_pad)):
        extrusion.update(kind="separate_body_pad", parents=[sketch["name"]])
    if anchored_stock(history, roles[0].offset, roles[1].offset):
        stock_sketch["sketch"]["native_combine_stock_origin"] = True
    roles_by_body = {101: stock["name"], 102: tool_pad["name"]}
    record = {"name": combined["name"], "type": "Combine", "kind": "body_combine",
              "parents": [roles_by_body[retained], roles_by_body[tool]], "operation": operation,
              "suppressed": False}
    if fillet is None:
        features.append(record)
    else:
        radius = fillet[1].value
        tip = features[-1]
        if (selection not in (("Add", 101, 102), ("Subtract", 101, 102)) or tip.get("suppressed")
                or not isclose(tip.get("radius", 0.) / 1000, radius, rel_tol=0., abs_tol=1e-12)):
            return False
        points = [segment[key] for segment in stock_sketch["sketch"]["segments"] for key in ("start", "end")]
        x, y = (min(point[axis] for point in points) / 1000 for axis in (0, 1))
        # The native display anchor of this vertical corner is the round's
        # upper circle center, expressed in model coordinates.
        if not all(isclose(value, expected, rel_tol=0., abs_tol=1e-12)
                   for value, expected in zip(unpack_from("<3d", history, fillet[1].offset + 31),
                                              (x + radius, y + radius, stock["depth"] / 1000), strict=True)):
            return False
        tip.update(parents=[combined["name"]], native_combine_fillet_stock=stock["name"])
        record["track_stock_corner"] = True
        features.insert(-1, record)
        tree["native_combine_fillet"] = True
    tree["native_body_combine"] = True
    return True
