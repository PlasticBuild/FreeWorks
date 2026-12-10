# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the four dimensions' graphical records on the measured 2016 and 2024 two-Pad part."""
from math import hypot, isclose, isfinite
from struct import pack_into, unpack_from

from .native_body_position import require
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


def _declared(data, at, name):
    label = name.encode("ascii")
    return data.startswith(b"\xff\xff\x01\x00" + len(label).to_bytes(2, "little") + label, at)


def _close(left, right):
    return isclose(left, right, rel_tol=3e-14, abs_tol=1e-17)


def _store(source, out, at, old, new):
    actual, = unpack_from("<d", source, at)
    require(_close(actual, old), "A displayed dimension disagrees with its native owner")
    if new != old:
        pack_into("<d", out, at, new)


def _circle_radii(owned, old_diameter, new_diameter):
    groups = _record_lists(owned)
    require(len(groups) == 1 and len(groups[0].curves) == 1, "Expected a single circular sketch")
    group = groups[0]
    definition = _curve_fields(owned, group.curves[0])
    require(definition is not None, "Unknown native circular segment")
    p, q = unpack_from("<HH", owned, definition)
    require(p == q and p < len(group.points), "Unknown circular sketch seam")
    point = _record_fields(owned, group.points[p])
    require(point is not None, "Missing native sketch seam coordinates")
    x, y = unpack_from("<2d", owned, point + 2)
    radius = hypot(x, y)
    require(_close(radius, old_diameter / 2), "The sketch seam and driving diameter disagree")
    scale = new_diameter / old_diameter
    return radius, hypot(x * scale, y * scale)


def _radial(history, out, at, *, upper, modern, old_d, new_d, old_base, new_base):
    # In the second sketch the MFC class definition has already been emitted by the first.
    handle = (817 if modern else 661) - (24 if upper else 0)
    if upper:
        display, = unpack_from("<H", history, at + 235)
        radial, = unpack_from("<H", history, at + handle)
        allowed = (0x80e4, 0x80e6) if modern else (0x8125,)
        require(display in allowed and radial == display + 2, "Unknown radial dimension class references")
    else:
        require(_declared(history, at + 235, "moDisplayRadialDim_c")
                and _declared(history, at + handle, "moSkDimHandleRadial_c"), "Unknown radial dimension class")
    caption = (967 if modern else 771) - (49 if upper else 0)
    require(history.startswith(b"\xff\xfe\xff\x0a" + "<MOD-DIAM>".encode("utf-16le"), at + caption - 4),
            "Unknown packed diameter caption")
    first = caption + 72
    _store(history, out, at + first, old_d, new_d)
    # These two fields are the dimensional attachment and the dimension's current value.
    # The upper attachment is specified in the supporting Pad's world Z coordinate.
    _store(history, out, at + first + 234, old_base if upper else old_d, new_base if upper else new_d)
    _store(history, out, at + first + 258, old_d, new_d)


def _linear(history, out, at, *, upper, modern, radii, bases, depths):
    if upper:
        display, = unpack_from("<H", history, at - (707 if modern else 507))
        handle, = unpack_from("<H", history, at - (149 if modern else 105))
        parallel, = unpack_from("<H", history, at - (40 if modern else 36))
        allowed = (0x810b, 0x8111) if modern else (0x8148,)
        require(display in allowed and (handle, parallel) == (display + 2, display + 4),
                "Unknown linear dimension class references")
    else:
        require(_declared(history, at - (787 if modern else 587), "moDisplayDistanceDim_c")
                and _declared(history, at - (203 if modern else 159), "moFeatureDimHandle_c")
                and _declared(history, at - (70 if modern else 66), "ParallelPlaneDistanceDim_c"),
                "Unknown parallel-plane dimension framing")
    origin = at if modern else at - 2
    tops = tuple(base + depth for base, depth in zip(bases, depths))
    measured = tuple(top - base for top, base in zip(tops, bases))
    zero = (0., 0.)
    for offset, pair in ((31, radii), (39, zero), (47, bases), (55, radii), (63, zero), (71, tops),
                         (220, zero), (228, tuple(-r for r in radii)), (236, bases),
                         (397, tuple(-d for d in measured)), (421, tuple(-d for d in measured)),
                         (559, measured), (583, depths)):
        _store(history, out, origin + offset, *pair)


def rewrite_annotations(history, names, scalars, version, before_mm, after_mm, *, output=None, after_radii_m=None):
    """Patch only dimension graphics. Supply the original history and optionally same-length sibling edits."""
    require(version in (9000, 17000) and len(before_mm) == len(after_mm) == 4
            and all(isfinite(v) and v > 0 for seq in (before_mm, after_mm) for v in seq),
            "Unknown two-Pad display dimension layout or length")
    modern = version == 17000
    owners = [row for row in names if row.object_id is not None]
    expected = (23, 32, 33, 42, 44)
    ordered = [row for row in owners if row.object_id in expected]
    require(tuple(row.object_id for row in ordered) == expected, "Different stepped Pad feature owners")
    labels = {row.offset: row.value for row in names}
    out = bytearray(history if output is None else output)
    require(len(out) == len(history), "Dimension graphics require original record offsets")
    table = ((24, 25, 26), (27,), (34, 35, 36), (37,))
    drivers = []
    for index, (start, end) in enumerate(zip(ordered, ordered[1:])):
        group = [v for v in scalars if start.offset < v.offset < end.offset]
        require(tuple(v.object_id for v in group) == table[index]
                and all(labels.get(v.name_offset) == "D1" for v in group),
                "Unexpected stepped Pad dimension owners")
        if index in (0, 2):
            states = [unpack_from("<H", history, v.offset + (37 if modern else 35))[0] for v in group]
            require(states == [1, 1, 0], "Unexpected retired and live sketch dimension sequence")
        require(_close(group[-1].value, before_mm[index] / 1000), "Different original driving dimension")
        drivers.append(group[-1])
    old = tuple(d.value for d in drivers)
    new = tuple(v / 1000 if v != before_mm[i] else old[i] for i, v in enumerate(after_mm))
    for i in (0, 2):
        upper = i == 2
        owned = history[ordered[i].offset:ordered[i + 1].offset]
        radii = _circle_radii(owned, old[i], new[i])
        if after_radii_m is not None:
            require(len(after_radii_m) == 2 and _close(radii[1], after_radii_m[i // 2]),
                    "Displayed rim disagrees with edited sketch geometry")
            radii = radii[0], after_radii_m[i // 2]
        bases = (old[1], new[1]) if upper else (0., 0.)
        _radial(history, out, drivers[i].offset, upper=upper, modern=modern,
                old_d=old[i], new_d=new[i], old_base=bases[0], new_base=bases[1])
        _linear(history, out, drivers[i + 1].offset, upper=upper, modern=modern,
                radii=radii, bases=bases, depths=(old[i + 1], new[i + 1]))
    return bytes(out)
