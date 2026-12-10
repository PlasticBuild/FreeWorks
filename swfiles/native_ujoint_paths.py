# SPDX-License-Identifier: LGPL-2.1-or-later
"""Typed local-path relocation for the measured ten-file U-Joint assembly family."""

from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from

from .native_complex_assembly_records import wide, xml_attr
from .native_nested_portability import _counted_paths, _gaps, archive_codec
from .sldtree.archive import read_classes, read_names
from .sldtree.keywords import _parse_xml


CONFIG = "Contents/Config-0"
CMGR = "Contents/CMgr"
MATES = CONFIG + "-MatesList"
MODEL = CONFIG + "-ModelHeader"
MANAGER = "SwDocContentMgr/SwDocContentMgrInfo"
HEADER = "Header2"
TREE = "swXmlContents/COMPINSTANCETREE"
NS = "{http://www.solidworks.com/sw2003/schema}"
TOP, CHILD, LEGACY = "UJoint.SLDASM", "crank sub.SLDASM", "Universal Joint.SLDASM"
PARTS = ("bracket.sldprt", "Yoke_male.sldprt", "spider.sldprt", "Yoke_female.sldprt", "pin.sldprt",
         "crank-shaft.sldprt", "crank-arm.sldprt", "crank-knob.sldprt")
BRACKET, MALE, SPIDER, FEMALE, PIN, SHAFT, ARM, KNOB = PARTS
MODERN_DIRECTORY = PureWindowsPath(r"F:\samplefiles\2024_SP0_converted\samples\learn\u-joint")
LEGACY_DIRECTORY = PureWindowsPath(r"G:\Lesson11\Case Study\Built Parts")
REFERENCE_DIRECTORY = PureWindowsPath(r"D:\SolidTester\CopyFilesHere2\Essentials\Lesson13\Exercises\UJoint")
ORIGINAL_FILES = {
    TOP: tuple(zip((3, 6, 9, 12, 15, 18, 24, 27, 30, 33), (TOP, *PARTS[:5], CHILD, *PARTS[5:]), strict=True)),
    CHILD: ((3, CHILD), (6, SHAFT), (9, ARM), (12, KNOB)),
}
CLOCKS = dict(zip((TOP, CHILD, *PARTS), (1057671968, 1057673975, 922206355, 835976634, 835989186, 835976634,
                                       908300422, 839357377, 839359010, 839360044), strict=True))
LAYOUT = {
    TOP: {
        CONFIG: ((TOP,), (531, 27754)),
        CMGR: ((TOP, LEGACY, MALE, BRACKET, SPIDER, FEMALE, PIN, SHAFT, ARM, MALE, SPIDER, FEMALE, SHAFT),
               (1454, 521, 2436, 99, 95, 93, 103, 154, 103, 99, 77, 77, 77, 187)),
        MANAGER: ((TOP, TOP, BRACKET, MALE, SPIDER, FEMALE, PIN, PIN, PIN, CHILD),
                  (20, 197, 2918, 168, 210, 220, 198, 214, 214, 252, 1217)),
        HEADER: ((BRACKET, MALE, SPIDER, FEMALE, PIN, CHILD, TOP), (3411, 81, 85, 79, 89, 73, 89, 293)),
        MATES: ((BRACKET, MALE, MALE, SPIDER, FEMALE, PIN, CHILD, SHAFT, SHAFT),
                (2268, 619, 210, 6873, 6653, 10121, 21055, 256, 121, 9940)),
    },
    CHILD: {
        CONFIG: ((CHILD,), (545, 24746)),
        CMGR: ((CHILD, CHILD, ARM, SHAFT, KNOB, SHAFT, ARM, KNOB), (1454, 535, 559, 99, 103, 101, 77, 77, 187)),
        MANAGER: ((CHILD, CHILD, SHAFT, ARM, KNOB), (20, 209, 1078, 168, 146, 293)),
        HEADER: ((LEGACY, SHAFT, ARM, KNOB, CHILD), (2181, 97, 89, 85, 91, 299)),
        MATES: ((SHAFT, SHAFT, ARM, ARM, KNOB), (2226, 250, 536, 6674, 2970, 4113)),
    },
}
MATE_IDS = {
    TOP: (("Concentric1", 15), ("Coincident1", 16), ("Concentric2", 21), ("Coincident2", 22),
          ("Concentric3", 25), ("Coincident3", 26), ("Parallel1", 29), ("Concentric4", 32),
          ("Tangent1", 33), ("Concentric5", 35), ("Tangent2", 36), ("Concentric8", 49),
          ("Tangent4", 50), ("Concentric7", 43), ("Parallel2", 45), ("Distance1", 48)),
    CHILD: (("Concentric1", 21), ("Parallel1", 25), ("Coincident2", 28), ("Concentric2", 29), ("Coincident3", 30)),
}
MATE_PATH_OWNER = {
    TOP: ("Concentric1", "Concentric1", "Concentric1", "Concentric2", "Concentric3", "Concentric4",
          "Concentric7", "Concentric7", "Concentric7"),
    CHILD: ("Concentric1", "Concentric1", "Concentric1", "Coincident2", "Concentric2"),
}


# M = current assembly, H = retained legacy location, R = historical mate reference.
_DIRECTORY = {"M": MODERN_DIRECTORY, "H": LEGACY_DIRECTORY, "R": REFERENCE_DIRECTORY}
DIRECTORIES = {
    owner: {stream: tuple(_DIRECTORY[code] for code in codes) for stream, codes in rows.items()}
    for owner, rows in {
        TOP: {CONFIG: "M", CMGR: "MHHHHHHHHRRRR", MANAGER: "MMMMMMMMMM",
              HEADER: "MMMMMMM", MATES: "HRHRRHMRH"},
        CHILD: {CONFIG: "M", CMGR: "MHHHHRRR", MANAGER: "MMMMM",
                HEADER: "HMMMM", MATES: "HRRHR"},
    }.items()
}

def require(condition, message):
    if not condition:
        raise ValueError(message)


def _xml_identity(payload, owner):
    require(b"<!" not in payload, "Unexpected native occurrence XML declaration")
    root = _parse_xml(payload)
    require(root.tag == NS + "swSolidWorks" and root.attrib.get("swVersion") == "17000", "Unexpected U-Joint XML version")
    rows = root.findall(f"{NS}swHeader/{NS}swFile")
    wanted = ORIGINAL_FILES[owner]
    require(len(rows) == len(wanted), "Unexpected U-Joint XML file roster")
    mapped = {}
    relative = rows[0].attrib["swPath"] == owner
    for node, (identity, leaf) in zip(rows, wanted, strict=True):
        path = node.attrib["swPath"]
        kind = "ASSEMBLY" if leaf in (TOP, CHILD) else "PART"
        expected = leaf if relative else str(MODERN_DIRECTORY / leaf)
        require(node.attrib["id"] == str(identity) and node.attrib["swDocType"] == kind
                and node.attrib["swCreationTime"] == str(CLOCKS[leaf])
                and (path == expected if relative else path.casefold() == expected.casefold()),
                f"Unexpected U-Joint XML reference for {leaf}")
        mapped[str(identity)] = (leaf, path)
    models = root.findall(f"{NS}swModelList/{NS}swModel")
    require(len(models) == len(rows) + (owner == TOP), "Unexpected U-Joint XML model roster")
    grouped = {}
    for node in models:
        identity = node.attrib["id"]
        leaf, _ = mapped[node.attrib["swFileRef"]]
        require(identity not in grouped and node.attrib["swName"].casefold() == PureWindowsPath(leaf).stem.casefold(),
                "U-Joint XML model disagrees with its file owner")
        grouped[identity] = node
    config, = root.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    owner_model = grouped[config.attrib["swModelRef"]]
    require(config.attrib["swName"] == "Default" and owner_model.attrib["swFileRef"] == "3", "Unexpected U-Joint active configuration")
    return owner_model, grouped, mapped, relative


def _relative_xml(payload, owner, paths):
    result = payload
    for identity, (leaf, previous) in paths.items():
        result = xml_attr(result, b"swFile", identity, b"swPath", previous, leaf)
    _, _, _, relative = _xml_identity(result, owner)
    require(relative, "U-Joint XML paths remain absolute")
    reconstructed = result
    for identity, (leaf, previous) in paths.items():
        reconstructed = xml_attr(reconstructed, b"swFile", identity, b"swPath", leaf, previous)
    require(reconstructed == payload, "U-Joint XML rewrite changed occurrence metadata")
    return result


def _mate_identity(payload, owner):
    rows = [record for record in read_names(payload) if record.object_id is not None]
    require(tuple((row.value, row.object_id) for row in rows) == MATE_IDS[owner]
            and unpack_from("<H", payload, 4)[0] == len(rows), "Unexpected U-Joint native mate roster")
    return rows


def _owner_record(data, field, leaf, stream, owner, ordinal):
    role = TOP if leaf == LEGACY else leaf
    clock = pack("<I", CLOCKS[role])
    kind = pack("<H", 3 if role in (TOP, CHILD) else 2)
    title = PureWindowsPath(leaf).stem
    if stream == HEADER:
        tag = b"\x75\x80" if owner == TOP else b"\x4c\x80"
        require(data[field.end:field.end + 2] == tag, "Missing header external title reference")
    elif stream in (CMGR, MATES):
        tag = b"\x17\x80" if stream == CMGR else (b"\x11\x80" if owner == TOP else b"\x0f\x80")
        if not (stream == CMGR and not ordinal):
            require(data[field.start - 2:field.start] == tag, "Missing counted external path class alias")
        if data[field.end:field.end + 2] != tag:
            require(data[field.end + 2:field.end + 9] == kind + b"\0" + clock,
                    "Untitled external path disagrees with its file type and creation time")
            return
    else:
        return
    title_at = field.end + 2
    raw = wide(title)
    require(data[title_at:title_at + len(raw)].lower() == raw.lower(), "Native external title and file path differ")
    end = title_at + len(raw)
    require(data[end:end + 7] == kind + b"\0" + clock, "Native external title and creation time differ")


def _rewrite_counted(payload, owner, stream, relative):
    roles, sizes = LAYOUT[owner][stream]
    fields = _counted_paths(payload)
    gaps = tuple(_gaps(payload, fields))
    require(tuple(field.leaf.casefold() for field in fields) == tuple(leaf.casefold() for leaf in roles)
            and tuple(map(len, gaps)) == sizes, f"Unexpected {stream} counted native path framing")
    replacement = []
    for ordinal, (field, leaf) in enumerate(zip(fields, roles, strict=True)):
        original_directory = DIRECTORIES[owner][stream][ordinal]
        expected = str(LEGACY_DIRECTORY / LEGACY) if leaf == LEGACY else leaf
        valid = (field.value == expected if relative
                 else field.value.casefold() == str(original_directory / leaf).casefold())
        require(valid and payload[field.start:field.end] == wide(field.value), "Unmeasured U-Joint counted path")
        _owner_record(payload, field, leaf, stream, owner, ordinal)
        replacement.extend((gaps[ordinal], wide(expected)))
    if stream == MATES:
        rows = _mate_identity(payload, owner)
        names = tuple([row.value for row in rows if row.offset < field.start][-1] for field in fields)
        require(names == MATE_PATH_OWNER[owner], "Unexpected U-Joint mate-relative external owner")
    result = b"".join((*replacement, gaps[-1]))
    relocated = _counted_paths(result)
    expected_values = tuple(str(LEGACY_DIRECTORY / LEGACY) if role == LEGACY else role for role in roles)
    require(tuple(_gaps(result, relocated)) == gaps
            and tuple(field.value for field in relocated) == expected_values,
            "U-Joint path rewrite changed data outside the measured strings")
    if stream == CONFIG:
        fields_end = unpack_from("<I", payload, 18)[0] + 22
        prefix = fields_end + len(result) - len(payload)
        require(fields[0].end < fields_end < len(payload) - 4
                and unpack_from("<I", payload, fields_end)[0] == len(payload) - fields_end - 4
                and result[prefix:] == payload[fields_end:], "Unexpected native Config-0 prefix boundary")
        adjusted = bytearray(result)
        pack_into("<I", adjusted, 18, prefix - 22)
        result = bytes(adjusted)
    if stream == MATES:
        _mate_identity(result, owner)
        require([name for _, name in read_classes(result)] == [name for _, name in read_classes(payload)],
                "Native mate classes changed on relocation")
    return result

DIRECT_OCCURRENCES = {
    TOP: ((12, "bracket-1"), (14, "yoke_male-1"), (18, "spider-1"), (24, "yoke_female-1"),
          (31, "pin-1"), (34, "pin-2"), (38, "pin-3"), (42, "crank sub-1")),
    CHILD: ((13, "crank-shaft-1"), (15, "crank-arm-1"), (19, "crank-knob-1")),
}


def fixed_components(streams, owner):
    """Return the fixed direct occurrences as (native ID, occurrence alias)."""
    require(owner in LAYOUT, "Unexpected U-Joint assembly owner")
    owner_model, models, _, _ = _xml_identity(streams[TREE], owner)
    raw, manager = streams[CONFIG], streams[CMGR]
    require(read_classes(raw)[:1] == [(0, "moAssembly_c")], "Missing native U-Joint configuration record")
    rows = {}
    fixed = []
    for occurrence in owner_model.findall(NS + "swReference"):
        attrs = occurrence.attrib
        identifier = int(attrs["swID"])
        alias = f"{attrs['swName']}-{attrs['swReferenceNumber']}"
        require(identifier not in rows and attrs["swFlexible"] == "NO", "Unexpected U-Joint occurrence state")
        rows[identifier] = alias
        token = wide(alias)
        require(raw.count(token) == 2 and manager.count(token) == 1, "Unexpected U-Joint occurrence framing")
        start = raw.index(token)
        end = start + len(token)
        repeat = raw.index(token, end)
        manager_start = manager.index(token)
        require(raw[end:end + 12] == pack("<7xBI", 0x40, identifier)
                and unpack_from("<I", raw, repeat - 6)[0] == identifier
                and manager[manager_start - 6:manager_start] == pack("<IH", identifier, 0x8017),
                "U-Joint configuration and manager occurrence IDs disagree")
        model = models[attrs["swModelRef"]].attrib
        name = attrs["swConfigurationName"]
        needle = wide(name)
        require(model["swName"] == attrs["swName"] and model["swConfigurationName"] == name
                and raw.count(needle, end, repeat) == 1,
                "Unexpected U-Joint occurrence configuration owner")
        marker = raw.index(needle, end, repeat)
        _, form, grounded, revision = unpack_from("<HHHI", raw, marker - 10)
        config_id = unpack_from("<H", raw, marker + len(needle))[0]
        transform = unpack_from("<I", raw, marker + len(needle) + 10)[0]
        require(form in (1, 3, 4) and grounded in (0, 1)
                and revision == int(model["swLastModifiedStamp"])
                and config_id == int(attrs["swConfigurationId"]) == int(model["swConfigurationId"])
                and transform == int(attrs["swTransformStamp"]),
                "U-Joint grounded record disagrees with its XML model/configuration")
        if grounded:
            fixed.append((identifier, alias))
    require(set(rows.items()) == set(DIRECT_OCCURRENCES[owner]),
            "Unexpected direct U-Joint occurrence roster")
    return tuple(sorted(fixed))


def replacements(streams, owner):
    """Return expanded path carriers to rewrite, or an empty map for the local kit."""
    require(owner in LAYOUT, "Unexpected U-Joint assembly owner")
    _, _, paths, relative = _xml_identity(streams[TREE], owner)
    require(tuple(_counted_paths(streams[HEADER])) == tuple(_counted_paths(streams[MODEL])),
            "U-Joint model headers disagree on native path carriers")
    changes = {key: _rewrite_counted(streams[key], owner, key, relative) for key in LAYOUT[owner]}
    changes[MODEL] = _rewrite_counted(streams[MODEL], owner, HEADER, relative)
    changes[TREE] = streams[TREE] if relative else _relative_xml(streams[TREE], owner, paths)
    require(fixed_components(streams | changes, owner) == fixed_components(streams, owner),
            "U-Joint relocation changed a grounded occurrence")
    require(not relative or all(value == streams[key] for key, value in changes.items()),
            "The portable U-Joint layout changed under repeated relocation")
    return {key: value for key, value in changes.items() if value != streams[key]}


def relocate(data, owner):
    """Write the measured adjacent paths and preserve every unrelated packed member."""
    codec = archive_codec()
    archive = codec["parse_archive"](data)
    streams = {name: member.expanded for name, member in archive.streams.items()}
    updated = replacements(streams, owner)
    return codec["rewrite_archive"](archive, updated, relocate=True) if updated else data
