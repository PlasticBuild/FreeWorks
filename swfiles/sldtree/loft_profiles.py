# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve the measured SOLIDWORKS circular Loft profiles and datum links."""

from math import hypot, isclose, isfinite
import re
from struct import pack, unpack_from

from .frames import _PlaneDataIndex, _to_model


def _tag(name):
    encoded = name.encode("ascii")
    return pack("<HHH", 0xffff, 1, len(encoded)) + encoded


_BLEND = _tag("moBlend_c")
_CURVES = _tag("moGeneralCurveRef_w")
_PROFILE = _tag("moCompProfile_c")
_PLANE_TRAILER = bytes.fromhex("00000004000000ffffffff00000000")
_ORIGIN = b"\xff\xfe\xff\x0d" + "Point1@Origin".encode("utf-16-le")
_ORIGIN_COINCIDENCE = re.compile(
    re.escape(pack("<i16xIIHI", -1, 9, 2, 0, 0xfffe))
    + rb"(?P<handle>.\x80)\x02\0\xff{4}\0{4}(?P=handle)\0{2}\xff{4}\0{4}",
    re.DOTALL,
)
_RADIAL_OPERANDS = bytes.fromhex("0003000000020000")
_RADIAL_DISPLAY = _tag("moDisplayRadialDim_c")
_RADIAL_HANDLE = _tag("moSkDimHandleRadial_c")
_CIRCLE_DIM = _tag("sgCircleDim")
_LENGTH_DIM = _tag("moLengthParameter_c")
_DISPLAY_CACHE = pack("<4I", 8, 16, 1, 1)
LOFT_RELEASES = (15000, 16000, 17000)


def center_on_origin(payload, start, end):
    """Identify the native Coincident relation for an already validated single circle."""
    projection = payload.find(_ORIGIN, start, end)
    return projection >= 0 and len(list(_ORIGIN_COINCIDENCE.finditer(payload, projection + len(_ORIGIN), end))) == 1


def radius_driver(payload, owner, end, scalars, radius, center=(0., 0.)):
    """Bind the driving D1 and the live display values to the single profile circle."""
    start = owner.offset
    observed = [d for d in scalars if start < d.offset < end]
    if len(observed) != 1:
        return ()
    dimension, = observed
    at = dimension.offset
    if (dimension.object_id != owner.object_id + 1
            or not isclose(dimension.value, radius, rel_tol=0., abs_tol=1e-12)
            or at+38 > end or payload[at+29] != 0 or payload[at+30:at+38] != _RADIAL_OPERANDS):
        return ()
    layout = at - start
    prefix = _CIRCLE_DIM + bytes(4)
    if owner.value == "Sketch1" and layout in (1197, 732):
        display, handle, relative = ((250, 832, (1270, 1294)) if layout == 1197
                                     else (144, 726, (1164, 1188)))
        if (not payload.startswith(prefix + _LENGTH_DIM, at-78)
                or not payload.startswith(_RADIAL_DISPLAY, at+display, end)
                or not payload.startswith(_RADIAL_HANDLE, at+handle, end)):
            return ()
    elif owner.value == "Sketch2" and layout in (1073, 1159, 694):
        display, handle, relative = (144, 726, (1188,)) if layout == 694 else (250, 832, (1294,))
        length_class = 0x80d4 if layout == 1159 else 0x80e4
        # The smaller upper-only record has the same declared dimension
        # and display classes but can reuse different length-parameter slots.
        tag = prefix if layout == 694 else prefix + pack("<H", length_class)
        if (not payload.startswith(tag, at-55)
                or not payload.startswith(_RADIAL_DISPLAY, at+display, end)
                or not payload.startswith(_RADIAL_HANDLE, at+handle, end)):
            return ()
    elif owner.value == "Sketch2" and layout in (1058, 1144, 679):
        display, handle, relative = (129, 687, (1124,)) if layout == 679 else (235, 793, (1230,))
        # The lower sketch owns the preceding class declarations. Its
        # origin relation changes the alias base independently of this sketch.
        base, = unpack_from("<H", payload, at-40)
        display_class = 0x80cb if base == 0x80c2 else 0x80d7
        if (base not in (0x80c2, 0x80cc)
                or payload[at-40:at-30] != pack("<HIHH", base, 0, base+2, 0x8004)
                or payload[at+display:at+display+2] != pack("<H", display_class)
                or payload[at+handle:at+handle+2] != pack("<H", display_class+2)):
            return ()
    else:
        return ()
    cache = at + relative[-1]
    if cache + 8 > end or payload[cache-16:cache] != _DISPLAY_CACHE:
        return ()
    if len(relative) == 2 and any(center):
        # The earlier handle slot carries the offset of the circle center
        # when the profile is displaced. It is not another radius field.
        displacement, = unpack_from("<d", payload, at + relative[0])
        if isclose(displacement, hypot(*center), rel_tol=0., abs_tol=1e-12):
            relative = relative[-1:]
    offsets = (at, *(at + offset for offset in relative))
    if any(not isclose(unpack_from("<d", payload, offset)[0], radius, rel_tol=0., abs_tol=1e-12)
           for offset in offsets):
        return ()
    return offsets


def bore_radius_driver(payload, owner, limit, scalars, radius, *, release=17000):
    drives = [dim for dim in scalars if owner.offset < dim.offset < limit and dim.object_id == owner.object_id + 1]
    if len(drives) != 1:
        return ()
    drive, = drives
    start = drive.offset
    if (not isclose(drive.value, radius, rel_tol=0., abs_tol=1e-12)
            or payload[start+29:start+38] != b"\0" + _RADIAL_OPERANDS):
        return ()
    layout = start - owner.offset
    if layout == 694 and payload.startswith(_CIRCLE_DIM + bytes(4), start - 55, limit):
        display, handle, geometry = 144, 726, 930
    elif layout == 679 and payload[start-40:start-30] in (
            pack("<HIHH", 0x80c9, 0, 0x80cb, 0x8004), pack("<HIHH", 0x80cc, 0, 0x80ce, 0x8004),
            pack("<HIHH", 0x80e7, 0, 0x80de, 0x8004)):
        display, handle, geometry = 129, 711, 915
    else:
        return ()
    if release in (15000, 16000):
        geometry -= 4
    cache = start + geometry + 258
    if (cache + 8 > limit or not payload.startswith(_RADIAL_DISPLAY, start + display, limit)
            or not payload.startswith(_RADIAL_HANDLE, start + handle, limit)
            or payload[cache-16:cache] != _DISPLAY_CACHE
            or not isclose(unpack_from("<d", payload, cache)[0], radius, rel_tol=0., abs_tol=1e-12)):
        return ()
    return start, start + geometry, cache


def _profiles(payload, start, limit, *, release=17000):
    if release not in LOFT_RELEASES:
        return None
    curves = payload.find(_CURVES, start, limit)
    if curves < start + 6:
        return None
    count, repeated = unpack_from("<IH", payload, curves - 6)
    if count != repeated or count not in (2, 3):
        return None
    first = curves + len(_CURVES)
    if not payload.startswith(_PROFILE, first, limit):
        return None
    first += len(_PROFILE)
    stride = {15000: 180, 16000: 184, 17000: 188}[release]
    records = [first + i * stride for i in range(count)]
    selector = payload[first:first + 2]
    if records[-1] + 97 > limit or len(selector) != 2 or not selector[1] & 0x80:
        return None
    result = []
    for record in records:
        if payload[record:record + 16] != selector + pack("<I10x", 2):
            return None
        if record != first:
            before, after = unpack_from("<HH", payload, record - 4)
            if before not in range(0x8001, 0x8200) or after != before + 2:
                return None
        reference = record + 81
        if release == 17000:
            if unpack_from("<I", payload, reference)[0] != release:
                return None
            reference += 4
        owner, stamp = unpack_from("<II", payload, reference)
        if not owner or not stamp:
            return None
        result.append(owner)
    return tuple(result) if len(set(result)) == count else None


def _offset_support(payload, boundary, planes, raw_by_id, owners, scalars, names, release):
    if (boundary < 82 or not payload.startswith(_PLANE_TRAILER, boundary - 31)
            or payload[boundary - 8:boundary] != bytes(8)):
        return None
    # The first value advances when SOLIDWORKS journals sketch edits.
    counter, record_kind = unpack_from("<II", payload, boundary - 16)
    if not 0 < counter < 0x8000 or record_kind not in (18, 19):
        return None
    version, parent, stamp = unpack_from("<III", payload, boundary - 82)
    tx, ty, tz, scale = unpack_from("<4d", payload, boundary - 63)
    plane = raw_by_id.get(parent)
    owner = owners.get(parent)
    if (version != (17000 if release == 17000 else 0) or not stamp or (tx, ty, scale) != (0., 0., 1.)
            or plane is None or plane["kind"].casefold() != "plane" or owner is None):
        return None
    next_start = min((name.offset for name in owners.values() if name.offset > owner.offset), default=boundary)
    frame = planes.offset_plane(owner.offset, next_start, scalars, names)
    if (frame is None or frame.normal != (0., 0., 1.) or frame.u_axis != (1., 0., 0.)
            or frame.origin[:2] != (0., 0.) or not frame.origin[2] > 0
            or not isclose(frame.origin[2], -tz * 1000, rel_tol=1e-9, abs_tol=1e-8)):
        return None
    return owner, frame


def read_loft(payload, raw, names, scalars, sketches, frames, operations, *, release=17000):
    """Join the saved profile IDs, respective support IDs, and native datum offsets."""
    start = payload.find(_BLEND)
    if start < 0 or payload.find(_BLEND, start + len(_BLEND)) >= 0:
        return
    from .archive import read_classes

    classes = read_classes(payload)
    owners = {name.object_id: name for name in names if name.object_id is not None}
    raw_by_id = {feature["source_id"]: feature for feature in raw if feature["source_id"] is not None}
    loft = next((name for name in owners.values() if name.offset == start + len(_BLEND)), None)
    if loft is None or raw_by_id.get(loft.object_id, {}).get("kind", "").casefold() != "loft":
        return
    # Scope the decoder to the directly witnessed terminal base feature.
    limit = min((name.offset for name in owners.values() if name.offset > loft.offset), default=len(payload))
    profile_ids = _profiles(payload, start, limit, release=release)
    if profile_ids is None or any(index not in owners or raw_by_id.get(index, {}).get("xml_tag") != "Sketch"
                                  for index in profile_ids):
        return
    ordered = [owners[index] for index in profile_ids]
    offsets = [name.offset for name in ordered]
    if offsets != sorted(offsets) or offsets[-1] >= start:
        return
    first, *raised = ordered
    circles = {sketch.owner_offset: sketch.segments for sketch in sketches}
    for name in ordered:
        segments = circles.get(name.offset, ())
        if (len(segments) != 1 or not segments[0].get("full_circle")
                or segments[0].get("construction")):
            return
        cx, cy, z = segments[0]["center"]
        radius = segments[0]["radius"]
        if z != 0. or not all(isfinite(value) for value in (cx, cy, radius)) or radius <= 0:
            return
    first_frame = frames.get(first.offset)
    if first_frame != {"to_model": {"rotation": [1., 0., 0., 0., 1., 0., 0., 0., 1.],
                                     "origin": [0., 0., 0.], "scale": 1.}, "parents": ["Front Plane"]}:
        return
    planes = _PlaneDataIndex(payload, classes)
    supports = []
    spans = []
    prev = first
    for index, sketch in enumerate(raised):
        boundary = start
        if index + 1 < len(raised):
            end = min(name.offset for name in owners.values() if name.offset > sketch.offset)
            # The next datum can use a class alias. Its preceding sketch
            # still carries a typed support record with the same trailer.
            trailer = payload.find(_PLANE_TRAILER, sketch.offset, end)
            if trailer < 0 or payload.find(_PLANE_TRAILER, trailer + len(_PLANE_TRAILER), end) >= 0:
                return
            boundary = trailer + 31
            if boundary > end:
                return
        support = _offset_support(payload, boundary, planes, raw_by_id, owners, scalars, names, release)
        if support is None:
            return
        plane, frame = support
        if not prev.offset < plane.offset < sketch.offset:
            return
        supports.append((plane, frame))
        spans.append((prev, plane.offset))
        prev = sketch
    spans.append((prev, start))
    heights = [frame.origin[2] for _, frame in supports]
    if heights != sorted(set(heights)):
        return
    # A native radius edit can journal a D1 value under a newly allocated
    # ID even though the sketch publishes no parameter. Keep the measured
    # three-profile path limited to free radii and exclude real dimensions.
    if len(ordered) == 3 and any(
            any(circles[sketch.offset][0]["center"][:2])
            or raw_by_id[sketch.object_id]["parameters"]
            or any(sketch.offset < scalar.offset < stop
                   and (scalar.object_id <= loft.object_id or scalar.radial_driving is not None)
                   for scalar in scalars)
            for sketch, stop in spans):
        return
    operations[loft.offset] = {**operations.get(loft.offset, {}),
                               "native_loft_profiles": [name.value for name in ordered]}
    for sketch, (plane, frame) in zip(raised, supports, strict=True):
        placement = _to_model(frame)
        operations[plane.offset] = {**operations.get(plane.offset, {}), "loft_offset_frame": placement}
        frames[sketch.offset] = {"to_model": placement, "parents": [plane.value], "attach_to_plane": plane.value}
    for owner, stop in spans:
        frame_fields = frames[owner.offset]
        if center_on_origin(payload, owner.offset, stop):
            frame_fields["native_circle_center_on_origin"] = True
        radius = circles[owner.offset][0]["radius"] / 1000.
        center = tuple(axis / 1000. for axis in circles[owner.offset][0]["center"][:2])
        if radius_driver(payload, owner, stop, scalars, radius, center):
            frame_fields["native_loft_driving_radius"] = True
    if len(ordered) != 2:
        return
    bore = next((item for item in owners.values() if item.value == "Sketch3" and item.offset == limit), None)
    cut = next((item for item in owners.values() if item.value == "Cut-Extrude1"), None)
    if bore is not None and cut is not None and operations.get(cut.offset, {}).get("operation") == "cut":
        segments = circles.get(bore.offset, ())
        if len(segments) == 1 and segments[0].get("full_circle") and bore.offset in frames:
            if bore_radius_driver(payload, bore, cut.offset, scalars, segments[0]["radius"] / 1000., release=release):
                frames[bore.offset]["native_loft_driving_radius"] = True

