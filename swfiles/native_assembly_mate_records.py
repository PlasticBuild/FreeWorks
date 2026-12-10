# SPDX-License-Identifier: LGPL-2.1-or-later
"""Read the measured mixed U-Joint mate lists and their native operands."""

from dataclasses import dataclass
from math import hypot, isfinite
from pathlib import PureWindowsPath
from struct import pack, unpack_from

from .sldtree.archive import read_classes, read_names, read_scalars


STRING = bytes.fromhex("fffeff")
COMPONENT = bytes.fromhex("20000a0001000000")
DATUM_TAIL = bytes.fromhex("0000000001000000")
NAMESPACE = 0x54B249AD2594C37D
FACE_NAMESPACE = pack("<2Q", NAMESPACE, NAMESPACE)
CYLINDER_DATA = b"\4" + bytes(13)
PLANE_DATA = "moAbsoluteRefPlnData_c"
LINE_DATA = "moRefLineData_c"
MATE_CLASSES = {
    "moMateConcentric": "Concentric",
    "moMateCoincident": "Coincident",
    "moMateParallel": "Parallel",
    "moMateTangent": "Tangent",
    "moMateDistanceDim_c": "Distance",
}
DATUMS = {plane.casefold(): f"{plane} Plane" for plane in ("Front", "Right", "Top")}
PROFILES = {
    "ujoint.sldasm": (195, 16, 0x810E, {
        0x80C3: "Concentric", 0x8105: "Coincident", 0x81A1: "Parallel", 0x81ED: "Tangent",
    }),
    "crank sub.sldasm": (171, 5, 0x80F9, {0x80AB: "Concentric", 0x8121: "Coincident"}),
}


@dataclass(frozen=True)
class PersistentReference:
    """The stored selector and reference-list framing in this mate stream."""

    offset: int
    selector: int
    hop_count: int
    namespace: int = NAMESPACE


@dataclass(frozen=True)
class MateReference:
    """One placed operand, in the owning assembly's coordinates and SI units."""

    component_path: tuple[str, ...]
    part: str
    config_id: int
    config_name: str
    geometry: str
    datum: str | None
    point_m: tuple[float, float, float]
    axis: tuple[float, float, float]
    radius_m: float | None
    end_m: tuple[float, float, float] | None
    persistent: PersistentReference | None
    occurrence_string: str
    geometry_offset: int


@dataclass(frozen=True)
class MateRecord:
    name: str
    native_id: int
    kind: str
    value_si: float
    alignment: int
    suppressed: bool
    references: tuple[MateReference, MateReference]


def _require(condition, reason):
    if not condition:
        raise ValueError(reason)


def _decl(name):
    return pack("<3H", 0xffff, 1, len(name)) + name.encode("ascii")


def _offsets(data, marker, start, stop):
    cursor = start
    while (offset := data.find(marker, cursor, stop)) != -1:
        yield offset
        cursor = offset + 1


def _owned_strings(data, start, stop):
    for offset in _offsets(data, STRING, start, stop):
        if offset + 4 >= stop:
            continue
        end = offset + 4 + 2 * data[offset + 3]
        if end > stop:
            continue
        try:
            value = data[offset + 4:end].decode("utf-16-le")
        except UnicodeDecodeError:
            continue
        if value.isprintable() and "@" in value:
            yield offset, end, value


def _paths(root):
    entries = {}

    def visit(node, chain, labels):
        for component in node.children:
            alias = f"{component.name}-{component.instance}@{node.name}"
            links = (*chain, alias)
            next_labels = (*labels, f"{component.name}<{component.instance}>")
            if component.doc_type == "ASSEMBLY":
                _require(len(links) == 1 and component.children and not component.suppressed,
                         "Expected the measured single nested assembly scope")
                visit(component, links, next_labels)
                continue
            path = "/".join(links).casefold()
            _require(path not in entries and component.doc_type == "PART" and not component.suppressed
                     and component.config_id is not None and component.config_name
                     and PureWindowsPath(component.path).suffix.casefold() == ".sldprt",
                     "A mate occurrence does not bind to one resolved part configuration")
            entries[path] = next_labels, component

    visit(root, (), ())
    return entries


def _persistent(data, start, stop):
    records = []
    for namespace in _offsets(data, FACE_NAMESPACE, start, stop):
        offset = namespace - 20
        _require(start <= offset <= stop - 38 and data[offset + 36:offset + 38] == bytes(2),
                 "Unexpected native mate selection header")
        family, flags, hops, width, selector = unpack_from("<5I", data, offset)
        _require((family, flags, width) == (1, 0, 512) and 1 <= hops <= 64 and selector > 0,
                 "Unknown native mate selection framing")
        records.append(PersistentReference(offset, selector, hops))
    return records


def _plausible(point, axis):
    return all(isfinite(value) and abs(value) < 2 for value in point) and abs(hypot(*axis) - 1.) < 1e-9


def _cylinder(data, start, stop, persistent, tail, *, unoriented_copy=False):
    values = []
    for marker in _offsets(data, CYLINDER_DATA, start, stop):
        offset = marker + len(CYLINDER_DATA)
        vector = data[offset:offset + 56]
        if len(vector) != 56 or offset + 204 > stop:
            continue
        item = unpack_from("<7d", vector)
        repeat = data[offset + 148:offset + 204]
        if not _plausible(item[:3], item[3:6]) or not 1e-8 < item[6] < 1.:
            continue
        if repeat != vector:
            copy = unpack_from("<7d", repeat)
            if (not unoriented_copy or not _plausible(copy[:3], copy[3:6]) or not isfinite(copy[6])
                    or abs(abs(_dot(item[3:6], copy[3:6])) - 1.) >= 1e-9
                    or any(abs(item[i] - copy[i]) > 1e-12 for i in (0, 1, 2, 6))):
                continue
        if data.find(repeat, persistent.offset + 38, tail) != -1:
            values.append((offset, item))
    _require(len(values) == 1, "A cylindrical mate selection lost its repeated native geometry")
    offset, item = values[0]
    return offset, item[:3], item[3:6], item[6], None


def _plane(data, start, stop, alias):
    values = []
    for marker in (_decl(PLANE_DATA), pack("<H", alias)):
        for at in _offsets(data, marker, start, stop):
            offset = at + len(marker)
            if offset + 289 > stop or not data.startswith(bytes(25) + pack("<d", 1.) + bytes(36), offset + 48):
                continue
            vector = data[offset:offset + 48]
            if not data.startswith(vector, offset + 241):
                continue
            item = unpack_from("<6d", vector)
            if _plausible(item[:3], item[3:]):
                values.append((offset, item))
    _require(len(values) == 1, "A planar mate selection lost its repeated native geometry")
    offset, item = values[0]
    return offset, item[:3], item[3:], None, None


def _line(data, start, stop):
    tag = _decl(LINE_DATA)
    offsets = list(_offsets(data, tag, start, stop))
    _require(len(offsets) == 1 and offsets[0] + len(tag) + 48 <= stop, "The line mate lost its typed endpoints")
    offset = offsets[0] + len(tag)
    values = unpack_from("<6d", data, offset)
    apart = tuple(b - a for a, b in zip(values[:3], values[3:], strict=True))
    length = hypot(*apart)
    _require(length > 1e-8 and all(isfinite(value) and abs(value) < 2 for value in values),
             "Invalid stored straight-edge mate geometry")
    return offset, values[:3], tuple(delta / length for delta in apart), None, values[3:]


def _operands(data, start, stop, kind, paths, plane_alias, *, unoriented_copy=False):
    owners = []
    datums = {}
    for offset, end, value in _owned_strings(data, start, stop):
        key = value.casefold()
        if key in paths:
            tag = data[offset - 8:offset]
            datum = (tag == DATUM_TAIL and data[offset - 14:offset - 12] == b"\xff\xff"
                     and unpack_from("<I", data, offset - 12)[0] in (1, 2, 3))
            _require(tag == COMPONENT or datum, "The mate occurrence has an unsupported owner frame")
            owners.append((offset, end, value, datum))
            continue
        plane, separator, owner = value.partition("@")
        owner = owner.casefold()
        _require(separator and plane.casefold() in DATUMS and owner in paths and owner not in datums,
                 "The mate datum or nested occurrence cannot be identified")
        datums[owner] = DATUMS[plane.casefold()]
    _require(len(owners) == 2 and owners[0][2].casefold() != owners[1][2].casefold(),
             "Expected two distinct bounded mate operands")
    headers = _persistent(data, start, stop)
    _require(len(headers) == sum(not datum for _, _, _, datum in owners),
             "The mate selectors do not agree with the operand kinds")
    selected = iter(headers)

    geometry = ("Plane", "Plane")
    if kind == "Concentric":
        geometry = ("Cylinder", "Cylinder")
    elif kind == "Tangent":
        geometry = ("Cylinder", "Plane")
    elif kind == "Coincident" and data.find(_decl(LINE_DATA), owners[1][1], stop) != -1:
        geometry = ("Plane", "Line")

    result = []
    for index, ((_, end, owner, datum), shape) in enumerate(zip(owners, geometry, strict=True)):
        key = owner.casefold()
        labels, component = paths[key]
        limit = owners[index + 1][0] if index == 0 else stop
        reference = None if datum else next(selected)
        _require(datum == (key in datums) and (not datum or shape == "Plane"), "Unmeasured named datum operand")
        if shape == "Cylinder":
            _require(reference is not None, "A cylinder mate lacks a native face selector")
            tail = headers[index + 1].offset if index + 1 < len(headers) else stop
            values = _cylinder(data, end, limit, reference, tail, unoriented_copy=unoriented_copy)
        elif shape == "Plane":
            values = _plane(data, end, limit, plane_alias)
        else:
            values = _line(data, end, limit)
        offset, point, axis, radius, last = values
        result.append(MateReference(labels, PureWindowsPath(component.path).name, component.config_id,
                                    component.config_name, shape, datums.get(key), point, axis, radius,
                                    last, reference, owner, offset))
    return tuple(result)


def _dot(left, right):
    return sum(a * b for a, b in zip(left, right, strict=True))


def _check_geometry(kind, alignment, value, references):
    first, second = references
    apart = tuple(b - a for a, b in zip(first.point_m, second.point_m, strict=True))
    axis_dot = _dot(first.axis, second.axis)
    gap = _dot(apart, first.axis)
    if kind == "Tangent":
        _require(alignment == 1 and abs(axis_dot) < 1e-8
                 and abs(abs(_dot(apart, second.axis)) - first.radius_m) < 1e-9,
                 "Stored tangent face does not touch the cylinder")
        return
    if second.geometry == "Line":
        _require(kind == "Coincident" and alignment == 0 and abs(axis_dot) < 1e-8 and abs(gap) < 1e-9,
                 "Stored straight edge does not lie in its coincident plane")
        return
    _require(alignment in (1, 2) and abs(axis_dot - (1 if alignment == 1 else -1)) < 1e-8,
             "Mate alignment disagrees with the recorded directions")
    if kind == "Concentric":
        lateral = tuple(delta - gap * v for delta, v in zip(apart, first.axis, strict=True))
        _require(hypot(*lateral) < 1e-9, "Stored concentric axes are not coaxial")
    if kind == "Coincident":
        _require(abs(gap) < 1e-9, "Stored coincident planes are separated")
    if kind == "Distance":
        _require(abs(abs(gap) - value) < 1e-9, "Stored plane separation differs from the driving distance")


def decode_single_concentric(payload, root):
    """Read a flat list with one explicitly declared cylindrical face mate."""
    declaration = _decl("moMateConcentric")
    if not payload.startswith(pack("<H", 1) + declaration, 4):
        return None
    if len(root.children) != 2 or any(child.doc_type != "PART" for child in root.children):
        return None
    named = [row for row in read_names(payload) if row.object_id is not None]
    _require(len(named) == 1 and named[0].offset == 6 + len(declaration), "The native mate label is ambiguous")
    row, = named
    end = row.offset + 6 + len(row.value.encode("utf-16-le"))
    _require(end + 176 < len(payload) and payload[end:end + 8] in (bytes(7) + b"\x40", b"\0\1" + bytes(5) + b"\x40")
             and unpack_from("<I", payload, end + 8)[0] == row.object_id
             and payload[end + 155:end + 163] == bytes(8)
             and payload[end + 165:end + 176] == bytes.fromhex("0100000200000000000000")
             and payload.startswith(_decl("moCylinderRef_w"), end + 176),
             "The native mate is outside the measured unlocked concentric layout")
    alignment, = unpack_from("<H", payload, end + 163)
    operands = _operands(payload, end + 176, len(payload), "Concentric", _paths(root), 0, unoriented_copy=True)
    _check_geometry("Concentric", alignment, 0., operands)
    return (MateRecord(row.value, row.object_id, "Concentric", 0., alignment, False, operands),)


def decode_plane_and_concentric(payload, root):
    """Read a flat two-part list with one planar face mate and one cylindrical face mate."""
    if not payload.startswith(pack("<H", 2) + _decl("moMateCoincident"), 4):
        return None
    if len(root.children) != 2 or any(child.doc_type != "PART" for child in root.children):
        return None
    classes = read_classes(payload)
    cut, = (at for at, name in classes if name == "moMateConcentric")
    rows = [row for row in read_names(payload) if row.object_id is not None]
    _require(len(rows) == 2 and len({row.object_id for row in rows}) == len({row.value for row in rows}) == 2
             and rows[0].offset == 6 + len(_decl("moMateCoincident"))
             and rows[1].offset == cut + len(_decl("moMateConcentric")),
             "The native two-mate list lost its feature records")
    paths = _paths(root)
    mates = []
    for row, kind, shape, stop in zip(rows, ("Coincident", "Concentric"),
                                      ("moPlaneRef_w", "moCylinderRef_w"), (cut, len(payload)), strict=True):
        end = row.offset + 6 + len(row.value.encode("utf-16-le"))
        _require(end + 176 + len(_decl(shape)) < stop
                 and payload[end:end + 12] == b"\0\1" + bytes(5) + b"\x40" + pack("<I", row.object_id)
                 and payload[end + 155:end + 163] == bytes(8)
                 and payload[end + 165:end + 176] == bytes.fromhex("0100000200000000000000")
                 and payload.startswith(_decl(shape), end + 176),
                 "The native two-mate list has an unsupported constraint frame")
        alignment, = unpack_from("<H", payload, end + 163)
        references = _operands(payload, end + 176, stop, kind, paths, 0x80B1, unoriented_copy=True)
        _require(all(item.persistent and item.datum is None for item in references),
                 "Expected two physical face selections for each native mate")
        _check_geometry(kind, alignment, 0., references)
        mates.append(MateRecord(row.value, row.object_id, kind, 0., alignment, False, references))
    return tuple(mates)


def decode(payload, root, archive_name):
    """Return the measured mixed mate records, or None for another layout.

    A matching list header with contradictory data raises ValueError. Alignment
    retains the serialized code. The matched lists only contain active mates.
    """
    profile = PROFILES.get(PureWindowsPath(archive_name).name.casefold())
    if profile is None:
        return None
    identity, count, plane_alias, aliases = profile
    if not payload.startswith(pack("<IH", identity, count)):
        return None

    classes = {at + 6 + len(name): (at, name) for at, name in read_classes(payload)}
    names = read_names(payload)
    named = [row for row in names if row.object_id is not None]
    _require(len(named) == count and len({row.object_id for row in named}) == count
             and len({row.value for row in named}) == count, "Unexpected mixed mate count or identity")
    frames = []
    for row in named:
        declaration = classes.get(row.offset)
        if declaration and declaration[1] in MATE_CLASSES:
            frames.append((declaration[0], MATE_CLASSES[declaration[1]], row))
        else:
            token, = unpack_from("<H", payload, row.offset - 2)
            _require(token in aliases, "Unmeasured mixed mate class reference")
            frames.append((row.offset - 2, aliases[token], row))
    _require(frames[0][0] == 6, "The mixed mate list lost its initial declaration")
    paths = _paths(root)
    mates = []
    for index, (start, kind, row) in enumerate(frames):
        end = row.offset + 6 + len(row.value.encode("utf-16-le"))
        stop = frames[index + 1][0] if index + 1 < len(frames) else len(payload)
        _require(start < end < end + 176 < stop and row.value.startswith(kind) and row.value[len(kind):].isdigit()
                 and payload[end:end + 8] == b"\0\1" + bytes(5) + b"\xc0"
                 and unpack_from("<I", payload, end + 8)[0] == row.object_id,
                 "Native mixed mate name, type or identity disagree")
        alignment, = unpack_from("<H", payload, end + 163)
        _require(payload[end + 155:end + 163] == bytes(8) and alignment in (0, 1, 2)
                 and payload[end + 165:end + 176] == bytes.fromhex("0100000200000000000000"),
                 "Unmeasured native suppression or operand framing")
        references = _operands(payload, end + 176, stop, kind, paths, plane_alias)
        value = 0.
        if kind == "Distance":
            dimensions = [item for item in read_scalars(payload, names) if start < item.offset < stop]
            _require(len(dimensions) == 1 and dimensions[0].value > 0, "The native Distance scalar is unsupported")
            value = dimensions[0].value
        _check_geometry(kind, alignment, value, references)
        mates.append(MateRecord(row.value, row.object_id, kind, value, alignment, False, references))
    return tuple(mates)
