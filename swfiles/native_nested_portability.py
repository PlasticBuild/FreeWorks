# SPDX-License-Identifier: LGPL-2.1-or-later
"""Relativize the qualified nested assembly references without changing its CAD data."""

from dataclasses import dataclass
from functools import lru_cache
from hashlib import sha256
from pathlib import Path, PurePosixPath, PureWindowsPath
from runpy import run_path
from struct import error as StructError, pack_into, unpack_from
from xml.etree.ElementTree import ParseError

from .native_complex_assembly_records import wide, xml_attr
from .native_nested_records import CONFIG, HEADER, NS, XML_ASSEMBLY, _children, _index, discover, require
from .sldtree.archive import read_classes
from .sldtree.keywords import _parse_xml


CARRIER = "FreeWorks-Nested-Carrier.SLDASM"
INNER = "FreeWorks-Nested-Inner.SLDASM"
FIXED = "FreeWorks-Mate-Fixed-R10.SLDPRT"
MOVING = "FreeWorks-Mate-Moving-R12.SLDPRT"
INNER_HISTORY = "FreeWorks-Angle-Oracle-Active.SLDASM"
CMGR = "Contents/CMgr"
MANAGER = "SwDocContentMgr/SwDocContentMgrInfo"
HEADER_COPY = "Header2"
WIDE_PREFIX = b"\xff\xfe\xff"
MEMBERS = (CARRIER, INNER, FIXED, MOVING)


class UnsupportedPortability(ValueError):
    """The assembly does not have the measured reference-record framing."""


@dataclass(frozen=True)
class Layout:
    files: tuple
    manager_leaves: tuple
    manager_gaps: tuple
    manager_classes: tuple
    cmgr_leaves: tuple
    cmgr_gaps: tuple
    header_leaves: tuple
    header_gaps: tuple


MANAGER_PREFIX = ("moBCModeInfo_c", "moBCConfigurationInfo_c", "moBCConfigObjMapInfo_c", "moBCNode_c")
LAYOUTS = {
    CARRIER: Layout(
        (("3", CARRIER, "ASSEMBLY"), ("6", FIXED, "PART"), ("9", INNER, "ASSEMBLY"), ("13", MOVING, "PART")),
        (CARRIER, CARRIER, INNER, FIXED), (20, 269, 166, 954, 221),
        (*MANAGER_PREFIX, "moBCAssemblyNode_c", "moBCMate_c", "moConfigSpecificInfo", "moBCPartNode_c"),
        (CARRIER, CARRIER), (1434, 184, 697),
        (FIXED, INNER, CARRIER), ((1933, 115, 115, 343),),
    ),
    INNER: Layout(
        (("3", INNER, "ASSEMBLY"), ("6", FIXED, "PART"), ("9", MOVING, "PART")),
        (INNER, INNER, MOVING, FIXED), (20, 261, 834, 270, 221),
        (*MANAGER_PREFIX, "moBCMate_c", "moBCPartNode_c", "moConfigSpecificInfo"),
        (INNER, INNER_HISTORY), (1454, 186, 759),
        (FIXED, MOVING, INNER), ((2205, 115, 121, 339), (2237, 115, 121, 339)),
    ),
}


@dataclass(frozen=True)
class CountedPath:
    start: int
    end: int
    value: str
    leaf: str


@lru_cache(maxsize=1)
def archive_codec():
    return run_path(str(Path(__file__).with_name("native_trial") / "standalone-feature-writer.py"))


def _positions(payload, token):
    start = 0
    while (start := payload.find(token, start)) >= 0:
        yield start
        start += 1


def _path_leaf(path):
    leaf = PureWindowsPath(path).name
    require(leaf and all(char.isprintable() for char in path)
            and (path == leaf or PureWindowsPath(path).is_absolute() or PurePosixPath(path).is_absolute()),
            "Expected a compact absolute path or an adjacent filename")
    return leaf


def _counted_paths(payload):
    paths = []
    for start in _positions(payload, WIDE_PREFIX):
        if start + 4 >= len(payload):
            continue
        end = start + 4 + 2 * payload[start + 3]
        if end > len(payload):
            continue
        try:
            value = payload[start + 4:end].decode("utf-16-le")
        except UnicodeDecodeError:
            continue
        if value.lower().endswith((".sldasm", ".sldprt")):
            paths.append(CountedPath(start, end, value, _path_leaf(value)))
    return paths


def _gaps(payload, fields):
    end = 0
    for field in fields:
        require(end <= field.start < field.end <= len(payload), "Overlapping counted path records")
        yield payload[end:field.start]
        end = field.end
    yield payload[end:]


def _check_fields(payload, fields, expected):
    require(tuple(field.leaf for field in fields) == expected, "Unexpected native path roles, order or count")
    # Reject uncounted aliases of measured filenames, including a repeated same-leaf owner.
    folded = payload.lower()
    for leaf in set(expected) | set(MEMBERS):
        encoded = leaf.lower().encode("utf-16-le")
        slots = tuple(field.end - len(encoded) for field in fields if field.leaf == leaf)
        require(tuple(_positions(folded, encoded)) == slots and leaf.lower().encode("utf-8") not in folded,
                f"Unexpected uncounted native path for {leaf}")


def _check_bindings(fields, paths):
    for field in fields:
        indexed = paths[field.leaf]
        require(field.value == field.leaf or indexed == field.leaf or field.value == indexed,
                f"The counted path disagrees with its indexed native file {field.leaf}")


def _rewrite_fields(payload, fields, active):
    updated = bytearray(payload)
    for field in reversed(fields[:active]):
        if field.value != field.leaf:
            updated[field.start:field.end] = wide(field.leaf)
    rewritten = bytes(updated)
    check = _counted_paths(rewritten)
    _check_fields(rewritten, check, tuple(field.leaf for field in fields))
    require(tuple(field.value for field in check)
            == tuple(field.leaf for field in fields[:active]) + tuple(field.value for field in fields[active:])
            and tuple(_gaps(payload, fields)) == tuple(_gaps(rewritten, check)),
            "Counted path readback changed the unedited native spans")
    return rewritten


def _declaration_end(classes, name):
    offset, = [offset for offset, value in classes if value == name]
    return offset + 6 + len(name)


def _index_paths(streams, owner, layout):
    payload = streams[XML_ASSEMBLY]
    require(b"<!" not in payload, "Unexpected native occurrence XML declaration")
    xml = _parse_xml(payload)
    top, models, files = _index(streams, XML_ASSEMBLY, "ASSEMBLY", owner)
    require(len(xml.findall(f"{NS}swHeader/{NS}swFile")) == len(files)
            and len(xml.findall(f"{NS}swModelList/{NS}swModel")) == len(models) == len(layout.files),
            "Duplicate native file or model identity")
    require(tuple((identity, _path_leaf(row.attrib["swPath"]), row.attrib["swDocType"])
                  for identity, row in files.items()) == layout.files
            and top.attrib["swFileRef"] == "3",
            "Expected the qualified assembly owner and dependency file roster")
    require(len({model.attrib["swFileRef"] for model in models.values()}) == len(files)
            and all(model.get("swName") == _path_leaf(files[model.attrib["swFileRef"]].attrib["swPath"]).rsplit(".", 1)[0]
                    for model in models.values()),
            "The native model and file identities disagree")
    direct = _children(top, models, files)
    expected = (FIXED, INNER) if owner == CARRIER else (FIXED, MOVING)
    require(tuple(row.leaf for row, _ in direct) == expected, "The assembly occurrence roles changed")
    if owner == CARRIER:
        require(tuple(row.leaf for row, _ in _children(direct[1][1], models, files)) == (FIXED, MOVING),
                "The Carrier no longer inlines the qualified Inner dependencies")
    return {leaf: files[identity].attrib["swPath"] for identity, leaf, _ in layout.files}


def _relative_index(streams, owner, layout, paths):
    data = streams[XML_ASSEMBLY]
    for identity, leaf, _ in layout.files:
        if paths[leaf] != leaf:
            data = xml_attr(data, b"swFile", identity, b"swPath", paths[leaf], leaf)
    require(_index_paths({**streams, XML_ASSEMBLY: data}, owner, layout)
            == {leaf: leaf for leaf in paths}, "Relative occurrence XML failed readback")
    return data


def _configuration(payload, owner, paths):
    require(len(payload) >= 26, "Truncated native Config-0")
    boundary = unpack_from("<I", payload, 18)[0] + 22
    require(22 <= boundary <= len(payload) - 4 and unpack_from("<I", payload, boundary)[0] == len(payload) - boundary - 4,
            "Unexpected Config-0 prefix/tail length fields")
    classes = read_classes(payload)
    fields = _counted_paths(payload)
    _check_fields(payload, fields, (owner,))
    _check_bindings(fields, paths)
    field, = fields
    require(classes and classes[0] == (0, "moAssembly_c") and field.start == _declaration_end(classes, "moCStringHandle_c")
            and field.end <= boundary, "The Config-0 path is outside its typed assembly prefix")
    if field.value == field.leaf:
        return payload
    updated = bytearray(_rewrite_fields(payload, fields, 1))
    prefix = boundary + len(updated) - len(payload)
    pack_into("<I", updated, 18, prefix - 22)
    require(updated[prefix:] == payload[boundary:], "The Config-0 tail changed")
    return bytes(updated)


def _cmgr(payload, layout, paths):
    classes = read_classes(payload)
    fields = _counted_paths(payload)
    _check_fields(payload, fields, layout.cmgr_leaves)
    _check_bindings(fields[:1], paths)
    dormant = _declaration_end(classes, "moExtObject_c")
    require(classes and classes[0] == (0, "moConfigurationMgr_c")
            and fields[0].start == _declaration_end(classes, "moCStringHandle_c")
            and payload[dormant:fields[1].start] == b"\x17\x80"
            and tuple(map(len, _gaps(payload, fields))) == layout.cmgr_gaps,
            "Unexpected active and dormant CMgr owner path frames")
    return _rewrite_fields(payload, fields, 1)


def _manager(payload, layout, paths):
    classes = read_classes(payload)
    fields = _counted_paths(payload)
    _check_fields(payload, fields, layout.manager_leaves)
    _check_bindings(fields, paths)
    require(tuple(name for _, name in classes) == layout.manager_classes
            and fields[0].start == _declaration_end(classes, "moBCModeInfo_c")
            and tuple(map(len, _gaps(payload, fields))) == layout.manager_gaps,
            "Unexpected ContentMgr class sequence or path framing")
    return _rewrite_fields(payload, fields, len(fields))


def _header(payload, other, layout, paths):
    require(payload == other, "Native model headers disagree")
    classes = read_classes(payload)
    fields = _counted_paths(payload)
    _check_fields(payload, fields, layout.header_leaves)
    _check_bindings(fields, paths)
    require(classes and classes[0] == (0, "moHeader_c") and fields[0].start == _declaration_end(classes, "moCStringHandle_c")
            and tuple(map(len, _gaps(payload, fields))) in layout.header_gaps,
            "Unexpected native model-header path framing")
    return _rewrite_fields(payload, fields, len(fields))


def _replacements(streams, owner, carrier_header):
    require(owner in LAYOUTS, "Choose the qualified nested Carrier or Inner assembly")
    layout = LAYOUTS[owner]
    paths = _index_paths(streams, owner, layout)
    edited = {
        XML_ASSEMBLY: _relative_index(streams, owner, layout, paths),
        CONFIG: _configuration(streams[CONFIG], owner, paths),
        CMGR: _cmgr(streams[CMGR], layout, paths),
        MANAGER: _manager(streams[MANAGER], layout, paths),
    }
    header = _header(streams[HEADER], streams[HEADER_COPY], layout, paths)
    if owner != CARRIER or carrier_header:
        edited.update({HEADER: header, HEADER_COPY: header})
    return {name: payload for name, payload in edited.items() if payload != streams[name]}


def replacements(streams, owner, *, carrier_header=True):
    """Return only edited streams for the measured Carrier or Inner assembly."""
    try:
        return _replacements(streams, owner, carrier_header)
    except (KeyError, ParseError, StructError, ValueError) as error:
        raise UnsupportedPortability(str(error)) from error


def rewrite_assembly(data, owner, *, carrier_header=True):
    """Write the qualified relative paths while retaining the remaining archive members."""
    codec = archive_codec()
    archive = codec["parse_archive"](data)
    source = {name: row.expanded for name, row in archive.streams.items()}
    edited = replacements(source, owner, carrier_header=carrier_header)
    if not edited:
        return data
    result = codec["rewrite_archive"](archive, edited, relocate=True)
    checked = codec["parse_archive"](result)
    require(tuple(checked.streams) == tuple(archive.streams)
            and {name: row.expanded for name, row in checked.streams.items()} == {**source, **edited},
            "Relative archive readback disagrees with the measured replacements")
    for name in source.keys() - edited.keys():
        before, after = archive.streams[name], checked.streams[name]
        require(data[before.local:before.end] == result[after.local:after.end],
                f"Unexpected change to the packed native stream {name}")
    return result


def build_bundle(source, *, carrier_header=True):
    """Rewrite a four-file source bundle and return the output bytes by adjacent filename."""
    source = Path(source).resolve()
    require(source.name == CARRIER, "Choose the qualified nested Carrier assembly")
    paths = {name: source.with_name(name) for name in MEMBERS}
    resolved = [path.resolve(strict=True) for path in paths.values()]
    require(len(set(resolved)) == len(MEMBERS) and all(path.parent == source.parent for path in resolved)
            and all(not left.samefile(right) for index, left in enumerate(resolved) for right in resolved[index + 1:]),
            "Expected four distinct adjacent files in the native bundle")
    bundle = discover(source)
    require(bundle.pins.keys() == set(MEMBERS), "The nested assembly sibling roster changed")
    limit = archive_codec()["MAX_FILE"]
    output = {}
    for name, path in paths.items():
        with path.open("rb") as member:
            raw = member.read(limit + 1)
        require(0 < len(raw) <= limit and sha256(raw).hexdigest() == bundle.pins[name],
                f"The original native bundle changed while reading {name}")
        output[name] = (rewrite_assembly(raw, name, carrier_header=carrier_header)
                        if name in LAYOUTS else raw)
    return output


def write_bundle(source, target, *, carrier_header=True):
    """Publish a new four-file relative-path bundle in an unused directory."""
    members = build_bundle(source, carrier_header=carrier_header)
    folder = Path(target)
    folder.mkdir()
    files = []
    try:
        for name, data in members.items():
            path = folder / name
            with path.open("xb") as destination:
                files.append(path)
                destination.write(data)
    except OSError:
        for path in files:
            path.unlink()
        folder.rmdir()
        raise
    return {name: sha256(data).hexdigest() for name, data in members.items()}
