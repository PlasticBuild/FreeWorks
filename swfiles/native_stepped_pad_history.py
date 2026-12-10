# SPDX-License-Identifier: LGPL-2.1-or-later
"""Patch the four original driving records, their owned circle points and the moving sketch frame."""
from math import hypot, isclose, isfinite
from struct import pack_into, unpack_from

from .native_body_position import require
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


def rewrite_driving_records(history, tree, version, before_mm, after_mm):
    """Return a same-length partial history. The save path must also apply the native annotations."""
    require(version in (9000, 17000), "Unsupported stepped Pad history version")
    require(len(before_mm) == len(after_mm) == 4 and all(isfinite(x) and x > 0 for x in after_mm)
            and after_mm[0] > after_mm[2], "Expected two nested, positive cylindrical Pads")
    sketches = [feature for feature in tree["features"] if "sketch" in feature]
    pads = [feature for feature in tree["features"] if feature.get("kind") == "extrude"]
    require(len(sketches) == len(pads) == 2 and not tree.get("errors")
            and sketches[0]["sketch"].get("native_circle_center_on_origin")
            and "native_concentric_rim_radius" in sketches[1]["sketch"]
            and sketches[1]["parents"] == [pads[0]["name"]], "Unqualified two-Pad history")
    names = read_names(history)
    owners = sorted((n for n in names if n.object_id is not None), key=lambda n: n.offset)
    ranges = {n.value: (n.offset, following.offset) for n, following in zip(owners, owners[1:])}
    params = read_scalars(history, names, sw_version=version)
    result = bytearray(history)
    written = set()

    def field(at, old, new):
        current, = unpack_from("<d", history, at)
        require(at not in written and isclose(current, old, abs_tol=1e-13, rel_tol=2e-12),
                "A source sketch or Pad field disagrees with its owning dimension")
        written.add(at)
        if new != old:
            pack_into("<d", result, at, new)

    for i, (sketch, pad) in enumerate(zip(sketches, pads)):
        start, end = ranges[sketch["name"]]
        pad_start, pad_end = ranges[pad["name"]]
        old_d, old_h = (x / 1000 for x in before_mm[2*i:2*i+2])
        new_d, new_h = (x / 1000 for x in after_mm[2*i:2*i+2])
        require(abs(sketch["sketch"]["native_circle_drivers"][0][3]/1000-old_d) < 1e-13
                and abs(pad["depth"]/1000-old_h) < 1e-13, "The requested starting dimensions have changed")
        sketch_dims = [s for s in params if start < s.offset < end]
        require(len(sketch_dims) == 3, "Unexpected number of circle dimension records")
        active, = [s for s in sketch_dims
                   if unpack_from("<H", history, s.offset + (35 if version == 9000 else 37))[0] == 0]
        linear, = [s for s in params if pad_start < s.offset < pad_end]
        require(all(n.value == "D1" for n in names if n.offset in (active.name_offset, linear.name_offset)),
                "Unexpected dimension name")
        field(active.offset, old_d, new_d)
        field(linear.offset, old_h, new_h)
        scope = history[start:end]
        records, = _record_lists(scope)
        curve, = records.curves
        definition = _curve_fields(scope, curve)
        seam, other = unpack_from("<HH", scope, definition)
        require(seam == other, "The original contour is not a full circle")
        point = _record_fields(scope, records.points[seam])
        require(point is not None, "Missing circular seam point")
        x, y = unpack_from("<2d", scope, point+2)
        require(isclose(hypot(x,y), old_d/2, abs_tol=1e-13, rel_tol=0),
                "The circular seam disagrees with the driving diameter")
        if old_d != new_d:
            field(start+point+2, x, x*(new_d/old_d))
            field(start+point+10, y, y*(new_d/old_d))
        if i == 0:
            continue
        require(len(records.points) == 4, "Unrecognized projected rim point list")
        projected = _record_fields(scope, records.points[3])
        require(projected is not None and unpack_from("<d", scope, projected+10) == (0.,),
                "The selected external rim has a different seam direction")
        stock_radius, new_radius = before_mm[0]/2000, after_mm[0]/2000
        field(start+projected+2, stock_radius, new_radius)
        classes = {k: pos for pos,k in read_classes(scope)}
        cached_arc = classes.get("moArcBackedUpData_c")
        if cached_arc is not None:
            at = cached_arc + 6 + len("moArcBackedUpData_c")
            first = unpack_from("<H", scope, at)
            require(first == unpack_from("<H", scope, at+26)
                    and unpack_from("<2d", scope, at+10) == (0.,0.)
                    and unpack_from("<2d", scope, at+36) == (0.,0.),
                    "The projected arc copy has a different reference layout")
            field(start+at+2, stock_radius, new_radius)
            field(start+at+28, stock_radius, new_radius)
        selected_face = start + classes["moFaceRefPlnData_c"]
        offsets = (-18,40,419) if version == 9000 else (-22,40,489)
        inverses = (89,548) if version == 9000 else (89,618)
        height, new_height = before_mm[1]/1000, after_mm[1]/1000
        for offset in offsets:
            field(selected_face+offset, height, new_height)
        for offset in inverses:
            field(selected_face+offset, -height, -new_height)
    return bytes(result)

