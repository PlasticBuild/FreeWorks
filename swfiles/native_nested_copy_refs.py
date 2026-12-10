# SPDX-License-Identifier: LGPL-2.1-or-later
"""Resolve measured SOLIDWORKS CopyDocument references without changing the source."""

from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from struct import error as StructError, unpack_from
from xml.etree.ElementTree import ParseError

from . import native_mates
from .native_nested_portability import CARRIER, FIXED, INNER, MOVING
from .native_nested_records import (
    HEADER, IDENTITY, NS, XML_ASSEMBLY, XML_PART, Occurrence, _archive, _check_assembly, _children,
    _index, _leaf, _part_dimensions, _radius_binding, matches, require,
)
from .sldtree.archive import read_classes, read_names
from .sldtree.keywords import _parse_xml


REPLACE = "SwDocMgrTempStorage/ReplaceRef"
HEADER_COPY = "Header2"
PREFIX = b"\xff\xfe\xff"
HEADER_CLASSES = ("moHeader_c", "suObList", "moLogs_c", "moStamp_c",
                  "moExtObjectList_c", "moExtObject_c", "moCStringHandle_c")
FIXED_ORIGIN = ("RadiusWorking.SLDPRT", "e56547e6571f485b9170d2cd1312cb783f95f19c37f98748881d1580645e2e02")


@dataclass(frozen=True)
class BoundOccurrence:
    logical: Occurrence
    physical: Path
    children: tuple["BoundOccurrence", ...] = ()


@dataclass(frozen=True)
class CopyLayout:
    source: Path
    logical_owner: str
    children: tuple[BoundOccurrence, ...]
    mates: tuple[native_mates.PlaneMate, ...]
    mate_ids: dict[str, int]
    pins: dict[Path, str]
    child_alias: str | None = None


def _wide(payload, offset):
    require(0 <= offset <= len(payload)-4 and payload[offset:offset+3] == PREFIX,
            "Expected a compact Unicode CopyDocument token")
    units = payload[offset+3]
    end = offset+4+2*units
    require(0 < units < 255 and end <= len(payload), "Truncated CopyDocument token")
    return payload[offset+4:end].decode("utf-16-le"), end


def _path(value, *, allow_relative_leaf=False):
    path = PureWindowsPath(value)
    relative_leaf = allow_relative_leaf and value == path.name and not path.anchor
    require((path.is_absolute() or relative_leaf) and ".." not in path.parts and _leaf(value) == path.name
            and all(char.isprintable() for char in value)
            and not PureWindowsPath(path.name).is_reserved()
            and path.suffix.casefold() in {".sldasm", ".sldprt"},
            "Expected an absolute CopyDocument path or a permitted bare destination filename")
    return path


def _replacement_pairs(payload):
    require(len(payload) >= 4 and unpack_from("<I", payload) == (2,),
            "Expected exactly two native CopyDocument reference pairs")
    offset = 4
    pairs = []
    for _ in range(2):
        prior, offset = _wide(payload, offset)
        target, offset = _wide(payload, offset)
        prior, target = _path(prior), _path(target, allow_relative_leaf=True)
        require(prior.suffix.casefold() == target.suffix.casefold()
                and prior.name.casefold() != target.name.casefold(), "Invalid typed CopyDocument replacement")
        pairs.append((prior, target))
    originals, targets = zip(*pairs, strict=True)
    require(offset == len(payload) and len({path.name.casefold() for path in originals}) == 2
            and len({path.name.casefold() for path in targets}) == 2
            and len({path.parent for path in originals}) == len({path.parent for path in targets}) == 1,
            "Ambiguous CopyDocument replacement count or directory")
    return pairs


def _model_header_fields(payload, *, allow_relative_dependencies=False):
    classes = read_classes(payload)
    require(tuple(name for _, name in classes) == HEADER_CLASSES and classes[0][0] == 0,
            "Unexpected native CopyDocument model header classes")
    list_end = classes[4][0]+6+len(HEADER_CLASSES[4])
    obj_end = classes[5][0]+6+len(HEADER_CLASSES[5])
    require(payload[list_end:classes[5][0]] == b"\x02\x00" and obj_end == classes[6][0],
            "Expected two typed external model-header occurrences")
    pos = classes[6][0]+6+len(HEADER_CLASSES[6])
    fields = []
    alias = None
    for tail in (61, 65, 289):
        value, end = _wide(payload, pos)
        path = _path(value, allow_relative_leaf=allow_relative_dependencies and len(fields) < 2)
        fields.append((path, pos, end))
        tag = unpack_from("<H", payload, end)[0]
        require(tag & 0x8000 and tag != 0xffff and (alias is None or tag == alias),
                "Unexpected model-header path and title alias")
        alias = tag
        title, pos = _wide(payload, end+2)
        require(title == path.stem, "The model-header path and title disagree")
        pos += tail
    require(pos == len(payload) and len({path for path, _, _ in fields}) == 3,
            "The model-header reference roster is ambiguous")
    return tuple(fields)


def _model_header_paths(payload, *, allow_relative_dependencies=False):
    return tuple(path for path, _, _ in _model_header_fields(
        payload, allow_relative_dependencies=allow_relative_dependencies))


def _owner(payload):
    root = _parse_xml(payload)
    rows = root.findall(f"{NS}swHeader/{NS}swFile")
    files = {row.attrib["id"]: row for row in rows}
    definitions = root.findall(f"{NS}swModelList/{NS}swModel")
    models = {row.attrib["id"]: row for row in definitions}
    config, = root.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    require(len(files) == len(rows) and len(models) == len(definitions), "Ambiguous native CopyDocument occurrence XML")
    file = files[models[config.attrib["swModelRef"]].attrib["swFileRef"]]
    return _leaf(file.attrib["swPath"]), file.attrib["swDocType"]


def _direct(archive, owner):
    top, models, files = _index(archive, XML_ASSEMBLY, "ASSEMBLY", owner)
    rows = _children(top, models, files)
    flat = tuple(node for node, _model in rows)
    expected = (FIXED, INNER) if owner == CARRIER else (FIXED, MOVING)
    expected_kinds = ("PART", "ASSEMBLY") if owner == CARRIER else ("PART", "PART")
    roster = {owner, *expected, *([MOVING] if owner == CARRIER else [])}
    require(len(files) == len(models) == len(roster)
            and {_leaf(item.attrib["swPath"]) for item in files.values()} == roster
            and tuple(node.leaf for node in flat) == expected
            and tuple(node.kind for node in flat) == expected_kinds
            and matches(flat[0].pose, IDENTITY),
            "The copied assembly lacks the measured direct and nested occurrence roles")
    _check_assembly(archive, flat)
    inlined = tuple(node for node, _ in _children(rows[1][1], models, files)) if owner == CARRIER else ()
    return flat, inlined


def _reference_targets(archive, owner, rows):
    old = _model_header_paths(archive[HEADER])
    new = _model_header_paths(archive[HEADER_COPY], allow_relative_dependencies=True)
    expected = tuple(node.leaf for node in rows)
    require(tuple(path.name for path in old) == (*expected, owner) and old[2] == new[2],
            "The active header does not retain its logical CopyDocument owner")
    pairs = _replacement_pairs(archive[REPLACE])
    order = expected[::-1] if owner == CARRIER else expected
    require(tuple(prior.name for prior, _ in pairs) == order, "Unexpected CopyDocument replacement owners")
    mapping = {prior.name: target for prior, target in pairs}
    require(tuple(mapping[name] for name in expected) == new[:2],
            "CopyDocument replacements disagree with the active model header")
    return mapping


def _reference_names(archive, owner, rows):
    return {prior: target.name for prior, target in _reference_targets(archive, owner, rows).items()}


def _adjacent(folder, leaf):
    candidates = [item for item in folder.iterdir() if item.name.casefold() == leaf.casefold()]
    require(len(candidates) == 1 and candidates[0].is_file() and candidates[0].resolve() == candidates[0],
            f"Missing or ambiguous adjacent CopyDocument dependency {leaf}")
    return candidates[0]


def _child_mates(archive, parts):
    payload = archive[native_mates.MATES_STREAM]
    mates = native_mates.decode_plane_mates(payload)
    require(mates is not None and {(row.kind, row.plane) for row in mates}
            == {("Angle", "Front Plane"), ("Coincident", "Right Plane")}
            and all(set(row.components) == {node.alias for node in parts} for row in mates),
            "Copied child mate bindings disagree with the two logical component identities")
    identities = {row.value: row.object_id for row in read_names(payload) if row.object_id is not None}
    require(identities.keys() == {row.name for row in mates} and set(identities.values()) == {26,28},
            "The copied child lost its measured native mate identities")
    return tuple(mates), identities


def _bound_parts(folder, parts, targets, additional, pins):
    physical = []
    for node in parts:
        local = _adjacent(folder, targets[node.leaf].name)
        require(not any(local.samefile(other) for other in pins), "Duplicate physical CopyDocument dependency")
        archive, pins[local] = _archive(local)
        identity, kind = _owner(archive[XML_PART])
        # The shared fixed part came from an earlier Save As and retains its older internal name.
        historical_fixed = node.leaf == FIXED and (identity, pins[local]) == FIXED_ORIGIN
        require(kind == "PART" and (identity == node.leaf or historical_fixed),
                "The renamed part's logical source identity disagrees")
        radius, depth = _part_dimensions(local, archive)
        references = (node, *additional.get(node.leaf, ()))
        _radius_binding(radius, references)
        require(all(matches((row.bounds[2], row.bounds[5]), (0., depth/1000), 1e-10)
                    for row in references), "The renamed part's driving Pad does not match its cached size")
        physical.append(BoundOccurrence(node, local))
    return tuple(physical)


def discover_copy(path):
    """Read the measured raw rename. Reserve its failures from the ordinary fallback."""
    path = Path(path).resolve()
    try:
        archive, digest = _archive(path)
    except (KeyError, OSError, ValueError, StructError):
        return None
    if REPLACE not in archive or XML_ASSEMBLY not in archive:
        return None
    index = archive[XML_ASSEMBLY]
    try:
        owner, kind = _owner(index)
    except (KeyError, ParseError, ValueError) as error:
        if any(name.encode("utf-8") in index for name in (CARRIER, INNER)):
            raise ValueError("Cannot authenticate the renamed native assembly's logical owner") from error
        return None
    if kind != "ASSEMBLY" or owner not in (CARRIER, INNER):
        return None

    rows, inlined = _direct(archive, owner)
    targets = _reference_targets(archive, owner, rows)
    pins = {path: digest}
    if owner == INNER:
        mates, ids = _child_mates(archive, rows)
        children = _bound_parts(path.parent, rows, targets, {}, pins)
        return CopyLayout(path, owner, children, mates, ids, pins)

    fixed_parent, container = rows
    inner_path = _adjacent(path.parent, targets[container.leaf].name)
    require(not inner_path.samefile(path), "The nested CopyDocument owner resolves to itself")
    inner, pins[inner_path] = _archive(inner_path)
    require(_owner(inner[XML_ASSEMBLY]) == (container.leaf, "ASSEMBLY") and REPLACE in inner,
            "The renamed child archive has the wrong logical identity")
    parts, _ = _direct(inner, INNER)
    expected_mates = archive[native_mates.MATES_STREAM]
    require(inlined == parts and len(expected_mates) == 6 and expected_mates[4:] == bytes(2),
            "The copied parent and child disagree on their inlined occurrence or mates")
    child_targets = _reference_targets(inner, INNER, parts)
    require(child_targets[FIXED] == targets[FIXED], "Parent and child disagree on the shared renamed part destination")
    mates, ids = _child_mates(inner, parts)
    children = _bound_parts(path.parent, parts, child_targets, {FIXED: (fixed_parent,)}, pins)
    direct = BoundOccurrence(fixed_parent, children[0].physical)
    nested = BoundOccurrence(container, inner_path, children)
    return CopyLayout(path, owner, (direct, nested), mates, ids, pins, container.alias)


def component_tree(layout):
    from .sw2fc.assembly import Component, IDENTITY, parse_transform

    def convert(bound):
        logical = bound.logical
        name, number = logical.alias.rsplit("-", 1)
        node = Component(name, str(bound.physical), logical.kind, "Default", 0,
                         parse_transform(" ".join(map(str, logical.pose))), False, False,
                         [convert(child) for child in bound.children], int(number))
        node.native_binding = bound
        return node

    return Component(layout.source.stem, str(layout.source), "ASSEMBLY", "Default", 0,
                     [row[:] for row in IDENTITY], False, False, [convert(row) for row in layout.children], 1)
