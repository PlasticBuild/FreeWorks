# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the owned native blind-Pad dimension and the projected default-plane extents."""
from math import isclose, isfinite
from struct import pack, pack_into, unpack_from

from .native_body_position import require
from .native_patterned_cut_depth_records import DRIVER, plane_fields
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.operations import _end_spec_header


def _declaration(name):
    tag = name.encode("ascii")
    return pack("<HHH", 0xffff, 1, len(tag)) + tag


def rewrite_depth(data, sketch_name, pad_name, before, after, *, attached_pocket=False, pattern_followers=0):
    require(pattern_followers in (0,1,2) and (not pattern_followers or attached_pocket),
            "Different native successors of the obround Pad")
    param, display = (0x80ce, 0x80e4) if attached_pocket else (0x80c7, 0x80dd)
    return _blind_depth(data, sketch_name, pad_name, before, after, pad_id=35, driver_id=30,
                        param=param+4*pattern_followers, display=display+4*pattern_followers)


def rewrite_d_profile_depth(data, sketch_name, pad_name, before, after):
    return _blind_depth(data, sketch_name, pad_name, before, after, pad_id=34, driver_id=29,
                        param=0x80c2, display=0x80d3)


def _blind_depth(data, sketch_name, pad_name, before, after, *, pad_id, driver_id, param, display):
    require(all(isfinite(v) and v > 0 for v in (before, after)), "The blind Pad needs a finite positive length")
    names = read_names(data)
    features = [row for row in names if row.object_id is not None]
    owners = {row.object_id: row for row in features}
    require(len(owners) == len(features) and len(features) >= 2 and features[-2].value == sketch_name
            and features[-1].value == pad_name and features[-1].object_id == pad_id,
            "Expected the original sketch and its native blind Pad")
    pad = features[-1].offset
    classes = {name: at for at, name in read_classes(data) if at > pad}
    end, dim, start = (classes.get(kind, -1) for kind in
                       ("moEndSpec_c", "ParallelPlaneDistanceDim_c", "moFromEndSpec_c"))
    require(data[:pad].endswith(_declaration("moExtrusion_c")) and pad < end < dim < start
            and _end_spec_header(data, end + len(_declaration("moEndSpec_c")) - 2, 0) == (1, False, 0),
            "The Pad is not the original one-direction blind extrusion")
    labels = [row for row in names if pad < row.offset < start]
    drivers = read_scalars(data, labels, sw_version=17000)
    require(len(labels) == len(drivers) == 1 and labels[0].value == "D1", "Expected the Pad's one driving depth")
    driver = drivers[0]
    at = driver.offset
    require(not driver.retired and driver.object_id == driver_id and driver.value == before
            and at == labels[0].offset + 32 and driver.name_offset == labels[0].offset
            and data[dim:labels[0].offset] in
            tuple(_declaration("ParallelPlaneDistanceDim_c") + pack("<IH", count, param) for count in (1, 2))
            and data[at+567:at+583] == pack("<4I", 8, 16, 1, 1)
            and data[at+591:at+597] == bytes.fromhex("ff fe ff 00") + pack("<H",display),
            "The named Pad depth or its display references changed")

    required_ids = (2, 3, 4, 5)
    require(all(key in owners for key in required_ids), "The native default plane and origin records are missing")
    front, top, right, origin = (owners[key].offset for key in required_ids)
    require((top-front, right-top, origin-right) == (523, 566, 598)
            and data[:front].endswith(_declaration("moRefPlane_c"))
            and data.startswith(_declaration("moDefaultRefPlnData_c"), front+325)
            and data[top+307:top+311] == data[right+311:right+315] == pack("<I", 5),
            "Unrecognized default-plane geometry")
    old = [(at + off, sign * before) for off, sign in DRIVER]
    new = [(at + off, sign * after) for off, sign in DRIVER]
    old.extend(plane_fields(top, right, before))
    new.extend(plane_fields(top, right, after))
    result = bytearray(data)
    if before != after:
        # In the same-path SOLIDWORKS controls a first edit of the Pad sets this
        # dimension-record word to 2. Idle saves and hole-only edits leave it at 1.
        pack_into("<I", result, dim + len(_declaration("ParallelPlaneDistanceDim_c")), 2)
    for (where, previous), (_, revised) in zip(old, new, strict=True):
        require(isclose(unpack_from("<d", data, where)[0], previous, rel_tol=0, abs_tol=2e-14),
                "The native Pad depth or its projected plane disagrees with the source")
        pack_into("<d", result, where, revised)
    return bytes(result)

