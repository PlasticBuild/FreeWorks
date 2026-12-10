# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rebuild one measured native face-to-face Concentric mate without a bridge."""

from dataclasses import dataclass
from math import hypot, isclose, isfinite, tau
from pathlib import Path, PureWindowsPath
import re
from struct import error as StructError, pack, unpack_from
from xml.etree.ElementTree import ParseError

from .native_mates import MATES_STREAM
from .sldtree.archive import read_classes, read_names
from .sldtree.container import read_streams
from .sldtree.keywords import _parse_xml


_STRING = b"\xff\xfe\xff"
_COMPONENT = bytes.fromhex("20 00 0a 00 01 00 00 00")
_OWNER_NS = "{http://www.solidworks.com/sw2003/schema}"
_HISTORY = "Contents/Config-0-ResolvedFeatures"
_FACE_TOL_MM = 1e-6
_BINDINGS = (
    ("moLPatternSurfIdRep_c", "LPattern1", 378, 349),
    ("moFromSktEntSurfIdRep_c", "Boss-Extrude1", 359, 262),
)


@dataclass(frozen=True)
class CylinderReference:
    component: str
    assembly: str
    part: PureWindowsPath
    created: int
    producer_name: str
    producer: tuple[int, int]
    selector: int
    point: tuple[float, float, float]
    axis: tuple[float, float, float]
    radius: float


@dataclass(frozen=True)
class ConcentricMate:
    name: str
    native_id: int
    references: tuple[CylinderReference, CylinderReference]


def _require(condition):
    if not condition:
        raise ValueError("Unsupported native concentric mate record")


def _wide(payload, offset):
    _require(payload.startswith(_STRING, offset) and offset + 4 <= len(payload))
    units = payload[offset + 3]
    end = offset + 4 + 2 * units
    _require(0 < units < 255 and end <= len(payload))
    text = payload[offset + 4:end].decode("utf-16-le")
    _require(text.isprintable())
    return text, end


def _decode(payload):
    classes = read_classes(payload)
    records = [row for row in read_names(payload) if row.object_id is not None]
    _require(len(records) == 1 and classes[:1] == [(6, "moMateConcentric")])
    row, = records
    _require(row.offset == 28)
    _, name_end = _wide(payload, row.offset + 2)
    _require(payload[name_end:name_end + 8] == b"\0\1\0\0\0\0\0\x40")
    owners = {name: offset for offset, name in classes}
    _require(len(owners) == len(classes))
    _require(owners.get("moCylinderRef_w") == name_end + 176
             and owners.get("moCompRefCylinder_c") == name_end + 197)
    # The measured aligned, unsuppressed form has one mate and two cylindrical faces.
    _require(payload[name_end + 163:name_end + 176] == bytes.fromhex("01000100000200000000000000"))
    anchors = [match.end() - 3 for match in re.finditer(re.escape(_COMPONENT + _STRING), payload)]
    _require(len(anchors) == 2)

    face_class = owners["moFaceRef_c"]
    first_body = face_class + 6 + len("moFaceRef_c")
    second_body = owners["moFromSktEntSurfIdRep_c"] - 38
    _require(payload[second_body - 2:second_body] == b"\xc1\x80")
    first_path = owners["moExtObject_c"] + 6 + len("moExtObject_c") + 2
    second_path = owners["moFromSktEntSurfIdRep_c"] + 6 + len("moFromSktEntSurfIdRep_c") + 8
    refs = []
    for index, (representation, producer_name, geom_relative, tail_relative) in enumerate(_BINDINGS):
        instance, instance_end = _wide(payload, anchors[index])
        component, separator, assembly = instance.partition("@")
        _require(separator and component and "@" not in assembly and "/" not in instance and assembly)
        if index == 0:
            _require(owners.get("moRefCylinder_c") == instance_end + 58)
        else:
            _require(payload[instance_end + 58:instance_end + 60] == b"\xb1\x80")
        geometry = instance_end + geom_relative
        vector = payload[geometry:geometry + 56]
        _require(payload[geometry - 14:geometry] == b"\4" + b"\0" * 13
                 and vector == payload[geometry + 148:geometry + 204])

        body = (first_body, second_body)[index]
        by_type, zero, kind, size, selector, ns1, ns2 = unpack_from("<5I2Q", payload, body)
        _require((by_type, zero, kind, size) == (1, 0, 5, 512) and selector > 0
                 and ns1 == ns2 == 0x54B249AD2594C37D and owners[representation] == body + 38)
        path, path_end = _wide(payload, (first_path, second_path)[index])
        part = PureWindowsPath(path)
        title, title_end = _wide(payload, path_end + 2)
        _require(part.suffix.casefold() == ".sldprt" and title.casefold() == part.stem.casefold()
                 and component.rpartition("-")[0].casefold() == title.casefold())
        kind, created = unpack_from("<HI", payload, title_end + 1)
        _require(payload[title_end] == 2 and kind == 0 and created)
        config, config_end = _wide(payload, title_end + 37)
        _require(config == "Default")
        producer = unpack_from("<II", payload, config_end + 16)
        tail = config_end + tail_relative
        _require(all(producer) and vector == payload[tail:tail + 56])
        coords = unpack_from("<7d", vector)
        point, axis, radius = coords[:3], coords[3:6], coords[6]
        _require(all(isfinite(value) for value in coords) and radius > 0
                 and isclose(hypot(*axis), 1., rel_tol=0, abs_tol=1e-8))
        _require(unpack_from("<H3d", payload, tail + 56) == (1, *axis))
        refs.append(CylinderReference(component, assembly, part, created, producer_name, producer,
                                      selector, point, axis, radius))
    a, b = refs
    _require(a.component != b.component and a.assembly == b.assembly and a.selector != b.selector)
    _require(payload[tail + 82:] == b"\0" * 16 + b"\xff\xfe\xff\0" * 2 + b"\0" * 4 + b"\xff" * 4)
    separation = tuple(y - x for x, y in zip(a.point, b.point, strict=True))
    projection = sum(x * y for x, y in zip(separation, a.axis, strict=True))
    _require(hypot(*(x - projection * axis for x, axis in zip(separation, a.axis, strict=True))) < 1e-9
             and hypot(*(x - y for x, y in zip(a.axis, b.axis, strict=True))) < 1e-8)
    return ConcentricMate(row.value, row.object_id, (a, b))


def decode(payload):
    """Read the measured unlocked face-to-face layout."""
    if len(payload) < 6 or unpack_from("<H", payload, 4)[0] != 1 or not payload.startswith(
            b"\xff\xff\x01\x00\x10\x00moMateConcentric", 6):
        return None
    try:
        return _decode(payload)
    except (ValueError, KeyError, IndexError, StructError):
        return None


def _part_owner(path, ref):
    _, streams = read_streams(path.read_bytes())
    xml = _parse_xml(streams["swXmlContents/Features"])
    file, = xml.findall(f"{_OWNER_NS}swHeader/{_OWNER_NS}swFile")
    _require(file.get("swDocType") == "PART" and file.get("swCreationTime") == str(ref.created))
    history = streams[_HISTORY]
    _require(pack("<II", *ref.producer) in history and any(
        row.value == ref.producer_name and row.object_id == ref.producer[0] for row in read_names(history)))


def read_bundle(path, root, leaves):
    """Qualify both native cylinder operands and their actual adjacent source parts."""
    if len(leaves) != 2 or any(component.config_name != "Default" for component, _ in leaves):
        return None, None
    _, streams = read_streams(Path(path).read_bytes())
    mate = decode(streams.get(MATES_STREAM, b""))
    if mate is None:
        return None, None
    components = {f"{component.name}-{component.instance}": component for component, _ in leaves}
    siblings = list(Path(path).parent.iterdir())
    files = {}
    try:
        for ref in mate.references:
            component = components[ref.component]
            recorded = PureWindowsPath(component.path)
            # A native resave may expand the XML path while leaving the mate's
            # own adjacent-part reference relative.
            same_part = (recorded == ref.part or recorded.name.casefold() == ref.part.name.casefold()
                         and (not recorded.parent.parts or not ref.part.parent.parts))
            _require(root.name.casefold() == ref.assembly.casefold()
                     and same_part)
            local, = [sibling for sibling in siblings if sibling.name.casefold() == ref.part.name.casefold()
                      and sibling.is_file() and not sibling.is_symlink()]
            _part_owner(local, ref)
            files[component.path] = str(local)
        _require(len(files) == 2)
    except (ValueError, KeyError, OSError, StructError, ParseError) as error:
        raise ValueError("The native concentric mate needs both original adjacent part owners") from error
    return mate, files


def _cylinder_face(link, ref):
    import FreeCAD as App

    from .mates import _parallel, _shape

    point, axis = App.Vector(*(1000 * v for v in ref.point)), App.Vector(*ref.axis)
    radius = ref.radius * 1000
    matched = []
    for index, face in enumerate(_shape(link).Faces, 1):
        surface = face.Surface
        if (surface.TypeId != "Part::GeomCylinder"
                or not isclose(surface.Radius, radius, rel_tol=0, abs_tol=_FACE_TOL_MM)
                or not _parallel(surface.Axis, axis) or (point - surface.Center).cross(axis).Length > _FACE_TOL_MM):
            continue
        start, end, _, _ = face.ParameterRange
        limits = [(vertex.Point - point).dot(axis) for vertex in face.Vertexes]
        if (limits and min(limits) < _FACE_TOL_MM and max(limits) > -_FACE_TOL_MM
                and isclose(end - start, tau, abs_tol=1e-8)):
            matched.append((link, f"Face{index}"))
    if len(matched) != 1:
        raise ValueError(f"The native cylindrical face on {link.Label} does not resolve uniquely")
    return matched[0]


def make(asm, links, mate):
    """Create a real FreeCAD joint and retain the file's original component poses."""
    import FreeCAD as App
    from swstyle import asmcore

    from .mates import _restore

    refs = [_cylinder_face(links[ref.component], ref) for ref in mate.references]
    before = {link: App.Placement(link.Placement) for link in links.values()}
    group = asmcore.joint_group(asm)
    original = set(group.Group)
    try:
        joint = asmcore.add_mate(asm, "Concentric", *refs, name=mate.name)
        _restore(asm, before)
        actual = [(ref[0], ref[1][0]) for ref in (joint.Reference1, joint.Reference2)]
        if (set(actual) != set(refs) or not asmcore.solve(asm) or not asmcore.satisfied(joint)
                or any(not link.Placement.isSame(pose, 1e-7) for link, pose in before.items())):
            raise ValueError("The native concentric mate does not solve at its stored component poses")
    except Exception:
        for candidate in set(group.Group) - original:
            asm.Document.removeObject(candidate.Name)
        _restore(asm, before)
        raise
    _restore(asm, before)
    return 1
