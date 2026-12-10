# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read and rebuild the measured two-component origin-plane mate layouts."""

from dataclasses import dataclass
import math
import re
import struct

from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.container import read_streams


MATES_STREAM = "Contents/Config-0-MatesList"
PLANES = {"Front Plane": (0, 0, 1), "Top Plane": (0, 1, 0), "Right Plane": (1, 0, 0)}
REF_PREFIX = b"\xff\xfe\xff"


@dataclass(frozen=True)
class PlaneMate:
    name: str
    kind: str
    plane: str
    components: tuple[str, str]
    value_si: float

    @property
    def value_m(self):
        if self.kind == "Angle":
            raise ValueError("Angle mate values use radians")
        return self.value_si


def _references(data):
    matches = []
    for prefix in re.finditer(REF_PREFIX, data):
        count_at = prefix.end()
        if count_at >= len(data):
            continue
        count = data[count_at]
        begin = count_at + 1
        end = begin + 2 * count
        if not 12 <= count <= 128 or end > len(data):
            continue
        try:
            text = data[begin:end].decode("utf-16-le")
        except UnicodeDecodeError:
            continue
        parts = text.split("@")
        if len(parts) == 3 and parts[0] in PLANES and parts[1] and parts[2]:
            matches.append(parts)
    return matches


def _decode_distance_layout(payload):
    records = read_names(payload)
    mates = [record for record in records if record.object_id is not None]
    if len(mates) != 3:
        return None
    class_ends = {offset + 6 + len(value): value for offset, value in read_classes(payload)}
    first, second, distance = mates
    same_class = struct.unpack_from("<H", payload)[0] | 0x8000
    if (class_ends.get(first.offset) != "moMateCoincident"
            or payload[second.offset - 2:second.offset] != struct.pack("<H", same_class)
            or class_ends.get(distance.offset) != "moMateDistanceDim_c"):
        return None
    names = {record.offset: record.value for record in records}
    scalars = [row for row in read_scalars(payload, records)
               if names.get(row.name_offset) == "D1" and row.offset > distance.offset]
    if len(scalars) != 1 or not (0 < scalars[0].value < 10):
        return None
    if b"moDisplayDistanceDim_c" not in payload[distance.offset:scalars[0].offset]:
        return None

    result = []
    limits = (second.offset, distance.offset, scalars[0].offset)
    for record, end, kind, value in zip(
            mates, limits, ("Coincident", "Coincident", "Distance"), (0, 0, scalars[0].value)):
        refs = _references(payload[record.offset:end])
        if len(refs) != 2 or refs[0][0] != refs[1][0] or refs[0][2] != refs[1][2]:
            return None
        a, b = refs[0][1], refs[1][1]
        if a == b:
            return None
        result.append(PlaneMate(record.value, kind, refs[0][0], (a, b), value))
    if ({row.plane for row in result} != PLANES.keys()
            or len({frozenset(row.components) for row in result}) != 1):
        return None
    return result


def _decode_angle_layout(payload):
    records = read_names(payload)
    mates = [row for row in records if row.object_id is not None]
    if len(mates) != 2 or mates[0].value == mates[1].value:
        return None
    first, angle = mates
    declarations = read_classes(payload)
    class_ends = {offset + 6 + len(value): value for offset, value in declarations}
    if (class_ends.get(first.offset) != "moMateCoincident"
            or class_ends.get(angle.offset) != "moMatePlanarAngleDim_c"
            or [value for _, value in declarations if "Angle" in value or "Angular" in value] != [
                "moMatePlanarAngleDim_c", "moDisplayAngularDim_c", "AngleDim_c", "moAngleParameter_c"]):
        return None
    names = {record.offset: record.value for record in records}
    scalars = [row for row in read_scalars(payload, records)
               if row.offset > angle.offset and names.get(row.name_offset) == "D1"]
    if len(scalars) != 1 or not 0 < scalars[0].value < math.pi:
        return None
    scalar = scalars[0]
    duplicate = scalar.offset + 537
    if (duplicate + 8 > len(payload) or payload[scalar.offset:scalar.offset + 8] != payload[duplicate:duplicate + 8]
            or b"moFavoriteHandle_c" not in payload[duplicate + 8:duplicate + 36]):
        return None

    coincident_refs = _references(payload[first.offset:angle.offset])
    angle_refs = _references(payload[angle.offset:scalar.offset])
    if len(coincident_refs) != 2 or len(angle_refs) != 2:
        return None
    if ([ref[0] for ref in coincident_refs] != ["Right Plane"] * 2
            or [ref[0] for ref in angle_refs] != ["Front Plane"] * 2
            or len({ref[2] for ref in coincident_refs + angle_refs}) != 1):
        return None
    components = tuple(ref[1] for ref in coincident_refs)
    angle_components = tuple(ref[1] for ref in angle_refs)
    if len(set(components)) != 2 or set(components) != set(angle_components):
        return None
    return [PlaneMate(first.value, "Coincident", "Right Plane", components, 0),
            PlaneMate(angle.value, "Angle", "Front Plane", angle_components, scalar.value)]


def decode_plane_mates(payload):
    """Return a witnessed planar mate layout, or None for unsupported mate lists."""
    if not payload.startswith(b"\xff\xff\x01\x00\x10\x00moMateCoincident", 6):
        return None
    count, = struct.unpack_from("<H", payload, 4)
    if count == 3:
        return _decode_distance_layout(payload)
    if count == 2:
        return _decode_angle_layout(payload)
    return None


def read_plane_mates(path):
    with open(path, "rb") as source:
        _, streams = read_streams(source.read())
    return decode_plane_mates(streams.get(MATES_STREAM, b""))


def _origin_plane(comp, normal):
    import FreeCAD as App

    origin = comp.LinkedObject.Origin
    expected = App.Vector(*normal)
    for plane in origin.OriginFeatures:
        if plane.TypeId != "App::Plane" or plane.Placement.Base.Length > 1e-8:
            continue
        axis = plane.Placement.Rotation.multVec(App.Vector(0, 0, 1))
        if abs(axis.dot(expected)) < 1 - 1e-8:
            continue
        path = f"{origin.Name}.{plane.Name}."
        if comp.getSubObject(path, 1) == plane:
            return comp, path
    raise ValueError(f"Linked datum plane unavailable on {comp.Label}")


def make_plane_mates(asm, links, rows):
    import FreeCAD as App
    from swstyle import asmcore
    from .mates import _moved, _restore

    before = {component: App.Placement(component.Placement) for component in links.values()}
    created = []
    try:
        for row in rows:
            refs = [_origin_plane(links[instance], PLANES[row.plane]) for instance in row.components]
            value = math.degrees(row.value_si) if row.kind == "Angle" else row.value_si * 1000
            joint = asmcore.add_mate(asm, row.kind, *refs, value=value, name=row.name)
            created.append(joint)
            if _moved(before):
                _restore(asm, before)
        if not asmcore.solve(asm) or _moved(before) or not all(asmcore.satisfied(joint) for joint in created):
            raise ValueError("Reconstructed joints do not solve at the stored native component placement")
    except Exception:
        for joint in created:
            asm.Document.removeObject(joint.Name)
        _restore(asm, before)
        raise
    return len(created)
