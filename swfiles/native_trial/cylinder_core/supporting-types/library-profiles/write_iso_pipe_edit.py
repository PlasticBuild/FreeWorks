"""Write the measured ISO pipe's 15.5 mm driven section as a native SLDLFP."""

from argparse import ArgumentParser
from hashlib import sha256
from math import hypot
from pathlib import Path
from runpy import run_path
from struct import pack, unpack_from
from xml.etree.ElementTree import fromstring


HERE = Path(__file__).resolve().parent
ARCHIVE = run_path(str(HERE.parents[1] / "standalone-feature-writer.py"))
SOURCE_SHA = "21b4bd5832947af5ec4650ce8f969260ef0659b9b51672845de2ac1f93e1d5b8"
OLD_INSIDE = .0167
NEW_INSIDE = .0155
OLD_NAME = "21.3 x 2.3"
NEW_NAME = "21.3 x 2.9"
RESOLVED = "Contents/Config-1-ResolvedFeatures"
DISPLAY = "Contents/DisplayLists"
CMGR = "Contents/CMgr"
CONFIGS = "Contents/CnfgObjs"
KEYWORDS = "swXmlContents/KeyWords"
INNER_DIAMETERS = (11712, 14145, 14379, 14403, 14411)
RADIAL_POSITION = 10158
OLD_RADIUS_POINT = (0.007985144712291345, 0.0024413037344348564)
OTHER_CONFIGURATIONS = ("26.9 x 3.2", "33.7 x 4.0")


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def at(data, offset, old, new):
    require(len(old) == len(new) and data[offset:offset + len(old)] == old,
            f"Unexpected native record at offset {offset}")
    data[offset:offset + len(old)] = new


def replace_count(data, old, new, count):
    require(len(old) == len(new) and data.count(old) == count,
            f"Expected {count} measured occurrences of {old!r}")
    return data.replace(old, new)


def decode_xml(data):
    return fromstring(data[data.index(b"<?xml"):])


def validated_keyword_values(payload, name, inner):
    keywords = decode_xml(payload)
    configs = [(row.get("id"), row.get("Name")) for row in keywords.findall("Configuration")]
    require(configs == [("1", name), ("2", OTHER_CONFIGURATIONS[0]), ("3", OTHER_CONFIGURATIONS[1])],
            "Configuration identities or order changed")
    for tag, index, owner in (("Feature", "23", "LibFeat1"), ("Sketch", "9", "Sketch1")):
        (row,) = [row for row in keywords.findall(tag) if row.get("id") == index]
        dims = [(node.get("Name"), node.text) for node in row.findall("Dimension")]
        require(row.get("Name") == owner and dims == [("In_dia", inner), ("Out_dia", "21.3")],
                "Unexpected library or sketch keyword ownership")


def replace_geometry(streams):
    before = pack("<d", OLD_INSIDE)
    after = pack("<d", NEW_INSIDE)
    old_point = pack("<2d", *OLD_RADIUS_POINT)
    require(abs(2 * hypot(*OLD_RADIUS_POINT) - OLD_INSIDE) < 1e-12, "Invalid stock circle radius")
    new_point = pack("<2d", *(value * NEW_INSIDE / OLD_INSIDE for value in OLD_RADIUS_POINT))
    values = bytearray(streams[RESOLVED])
    require(values[10174:10178] == pack("<HH", 2, 2) and values.count(before) == len(INNER_DIAMETERS),
            "Unexpected resolved profile references or diameter replicas")
    at(values, RADIAL_POSITION, old_point, new_point)
    for offset in INNER_DIAMETERS:
        at(values, offset, before, after)

    table = bytearray(streams[CONFIGS])
    require(table[114:132] == b"\x03\x80\xff\xfe\xff\x06" + "In_dia".encode("utf-16-le")
            and unpack_from("<IId", table, 140) == (0, 1, -1.0),
            "Unexpected active configuration length parameter")
    at(table, 132, before, after)

    display = bytearray(streams[DISPLAY])
    for offset in (3759, 3783):
        require(display[offset + 16:offset + 24] == bytes(8), "Unexpected display radial-point Z")
        at(display, offset, old_point, new_point)

    # PMI stores a separate MessagePack double in a fixed-length UnQLite value.
    pmi = streams["Contents/PMISemanticDataDB"]
    require(pmi.startswith(b"unqlite") and pmi[8286:8300] == b"In_dia@Sketch1",
            "Unexpected PMI diameter annotation owner")
    pmi = replace_count(pmi, b"\xa5value\xcb" + pack(">d", OLD_INSIDE),
                       b"\xa5value\xcb" + pack(">d", NEW_INSIDE), 1)
    return {RESOLVED: bytes(values), CONFIGS: bytes(table), DISPLAY: bytes(display),
            "Contents/PMISemanticDataDB": pmi}


def replace_catalog(streams, replacements):
    live_names = {
        CMGR: 2,
        "Contents/CMgrHdr2": 1,
        "Contents/Config-1-ModelHeader": 1,
        DISPLAY: 1,
        "Header2": 1,
        "SwDocContentMgr/SwDocContentMgrInfo": 11,
    }
    for name, count in live_names.items():
        replacements[name] = replace_count(replacements.get(name, streams[name]),
                                           OLD_NAME.encode("utf-16-le"), NEW_NAME.encode("utf-16-le"), count)
    require(replacements["Header2"] == replacements["Contents/Config-1-ModelHeader"],
            "Native model header replicas disagree")
    for name, count in (("docProps/ISolidWorksInformation.xml", 1),
                        ("swXmlContents/Features", 2), (KEYWORDS, 1)):
        replacements[name] = replace_count(streams[name], OLD_NAME.encode("ascii"),
                                           NEW_NAME.encode("ascii"), count)
    replacements[KEYWORDS] = replace_count(replacements[KEYWORDS],
                                           b'<Dimension Name="In_dia">16.7</Dimension>',
                                           b'<Dimension Name="In_dia">15.5</Dimension>', 2)
    validated_keyword_values(streams[KEYWORDS], OLD_NAME, "16.7")
    validated_keyword_values(replacements[KEYWORDS], NEW_NAME, "15.5")

    replacements[CMGR] = replace_count(replacements[CMGR],
                                       ' X 2.3'.encode("utf-16-le"), ' X 2.9'.encode("utf-16-le"), 2)
    props = "docProps/Config-1-Properties.xml"
    replacements[props] = replace_count(streams[props], b" X 2.3", b" X 2.9", 3)

    experience = "Contents/3DExperienceExchange2"
    require(streams[experience].startswith(b"unqlite"), "Unexpected 3DEX catalog store")
    key = b"\xa8configid\x01\xaaconfigname\xaa"
    replacements[experience] = replace_count(streams[experience], key + OLD_NAME.encode("ascii"),
                                              key + NEW_NAME.encode("ascii"), 1)


def write(source, output):
    require(source.name.casefold() == output.name.casefold() == "pipe.sldlfp",
            "Keep the native profile filename pipe.SLDLFP in a separate output folder")
    require(source.resolve() != output.resolve() and not output.exists(),
            "Choose a new file and preserve the native profile source")
    native = ARCHIVE["read_archive"](source)
    require(sha256(native.data).hexdigest() == SOURCE_SHA, "Expected the exact measured stock ISO profile")
    streams = {name: entry.expanded for name, entry in native.streams.items()}
    replacements = replace_geometry(streams)
    replace_catalog(streams, replacements)
    body = ARCHIVE["rewrite_archive"](native, replacements)
    written = ARCHIVE["parse_archive"](body)
    changed = {name for name, entry in written.streams.items() if entry.expanded != streams[name]}
    require(changed == replacements.keys()
            and all(len(written.streams[name].expanded) == len(streams[name]) for name in changed),
            "Repacked profile scope differs from the measured native record edits")
    for name, entry in native.streams.items():
        if name not in changed:
            packed = written.streams[name]
            require(native.data[entry.payload:entry.end] == body[packed.payload:packed.end],
                    f"Unedited archive stream changed {name}")
    require(source.read_bytes() == native.data, "The native source changed during authoring")
    with output.open("xb") as stream:
        stream.write(body)
    print(f"{output}: SHA-256 {sha256(body).hexdigest()}")
    print("Changed expanded streams:")
    for name in sorted(changed):
        print(name)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    write(**vars(parser.parse_args()))
