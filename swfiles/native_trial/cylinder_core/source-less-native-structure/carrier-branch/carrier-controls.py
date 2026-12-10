"""Build focused, byte-verified envelope probes for the delta-free native cylinder."""

from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from runpy import run_path
from struct import pack, unpack_from
from xml.etree import ElementTree as XML


BRANCH = Path(__file__).resolve().parent
WORK = BRANCH.parent.parent
API = run_path(str(WORK / "standalone-feature-writer.py"))
DELETIONS = run_path(str(WORK / "cadmpeg-native-probe/envelope-stream-controls.py"))
SW_NAMESPACE = "http://www.solidworks.com/sw2003/schema"
MODEL_STREAM = "swXmlContents/Features"
KEYWORDS_STREAM = "swXmlContents/KeyWords"
XML_STREAMS = {MODEL_STREAM, KEYWORDS_STREAM}
CREATION_TIME = 1795852175
NATIVE_RECORD_FORMAT = (20, 6, 8)
NAME_ROTATION = 4


def signatures(source):
    """Return the independent archive marker, two record markers and footer marker."""
    first = next(iter(source.streams.values()))
    return (source.data[:4], source.data[first.local:first.local + 4],
            source.data[first.central:first.central + 4],
            source.data[source.footer:source.footer + 4])


def typed_record_metadata(source, stream):
    local = unpack_from("<3H4I2H", source.data, stream.local + 4)
    central = unpack_from("<4H4I5H2I", source.data, stream.central + 4)
    time_word = local[3]
    internal = int(stream.name in XML_STREAMS)
    if (local[:3] != NATIVE_RECORD_FORMAT or local[-1] != 0
            or central[:5] != (0, *NATIVE_RECORD_FORMAT, time_word)
            or central[9:14] != (0, 0, 0, internal, 0)):
        raise ValueError(f"Unsupported metadata for {stream.name}")
    return time_word, internal


def build_fresh_envelope(source):
    """Encode archive records from typed fields while preserving exact compressed bodies."""
    manifest = sha256()
    for stream in source.streams.values():
        manifest.update(stream.name.encode("ascii") + b"\0")
        manifest.update(sha256(stream.expanded).digest())
    key = manifest.digest()
    marks = tuple(sha256(tag + key).digest()[:4] for tag in
                  (b"file", b"local", b"central", b"footer"))
    if (set(signatures(source)) & set(marks) or len(set(marks)) != 4
            or b"\0" * 4 in marks):
        raise ValueError("Generated marker collision")
    file_id, local_mark, central_mark, footer_mark = marks
    bodies = bytearray()
    directory = bytearray()
    for stream in source.streams.values():
        timestamp, internal = typed_record_metadata(source, stream)
        name = bytes((byte << 4 | byte >> 4) & 255 for byte in stream.name.encode("ascii"))
        fields = timestamp, stream.crc, stream.packed_size, stream.size, len(name)
        directory.extend(central_mark)
        directory.extend(pack("<4H4I5H2I", 0, *NATIVE_RECORD_FORMAT, *fields,
                              0, 0, 0, internal, 0, len(bodies)))
        directory.extend(name)
        bodies.extend(local_mark)
        bodies.extend(pack("<3H4I2H", *NATIVE_RECORD_FORMAT, *fields, 0))
        bodies.extend(name)
        bodies.extend(source.data[stream.payload:stream.end])
    count = len(source.streams)
    footer = footer_mark + pack("<4H2IH", 0, 0, count, count, len(directory), len(bodies), 0)
    return file_id + pack(">I", NAME_ROTATION) + bodies + directory + footer


def xml_stream(root, prefix=b""):
    body = XML.tostring(root, encoding="utf-8", short_empty_elements=True)
    return prefix + b'<?xml version="1.0" encoding="UTF-8"?>\r\n' + body + b"\r\n"


def generate_index(model_path, *, revision=134, configuration_reference=None):
    model_title = PureWindowsPath(model_path).stem
    solidworks = XML.Element("swSolidWorks", xmlns=SW_NAMESPACE, swObjCount="3", swVersion="17000")
    header = XML.SubElement(solidworks, "swHeader", swObjCount="1")
    XML.SubElement(header, "swFile", id="3", swDocType="PART",
                   swCreationTime=str(CREATION_TIME), swPath=model_path)
    models = XML.SubElement(solidworks, "swModelList", swObjCount="1")
    XML.SubElement(models, "swModel", id="2", swName=model_path, swConfigurationName="Default",
                   swConfigurationId="0", swLastModifiedStamp=str(revision),
                   swConfigurationFlags="-2143288960", swFileRef="3")
    configurations = XML.SubElement(solidworks, "swConfigurationList", swObjCount="1")
    XML.SubElement(configurations, "swConfiguration", id="1", swName="Default", swID="0",
                   swReference=model_title if configuration_reference is None else configuration_reference,
                   swMostRecentConfiguration="YES",
                   swConfigurationNeedsUpdate="NO", swDefeatureConfiguration="NO", swModelRef="2")
    XML.SubElement(solidworks, "swExtFeatureList", swObjCount="0")
    return xml_stream(solidworks)


def generate_keywords(model_path, radius_mm, depth_mm):
    model_title = PureWindowsPath(model_path).stem
    keywords = XML.Element("Keywords", id=str(CREATION_TIME), Name=model_title)
    no_material = "Material <not specified>"
    XML.SubElement(keywords, "Configuration", id="0", Name="Default",
                   Type="ConfigurationManager", Material=no_material)
    extrusion = XML.SubElement(keywords, "Extrusion", id="33", Name="Boss-Extrude1", Type="Boss-Extrude")
    XML.SubElement(extrusion, "Dimension", Name="D1").text = f"{depth_mm / 25.4:.2f}"
    fixed_roles = (
        (1, "Annotations", "Annotations"), (10, "Surface Bodies", "Surface Bodies"),
        (11, no_material, "SOLIDWORKS Materials"), (12, "Ambient", "Ambient"),
        (13, "Directional1", "Directional"), (14, "Directional2", "Directional"),
        (15, "Directional3", "Directional"), (16, "Equations", "Equations"),
        (17, "Notes", "Notes"), (18, "Notes1___EndTag___", "Notes"), (19, "", "Exploded Views"),
        (2, "Front Plane", "Plane"), (21, "Markups", "Markups"), (22, "Sensors", "Sensors"),
        (23, "Favorites", "Favorites"), (24, "History", "History"),
        (25, "Selection Sets", "Selection Sets"), (3, "Top Plane", "Plane"),
        (4, "Right Plane", "Plane"), (6, "Lights and Cameras", "Lights and Cameras"),
        (7, "Design Binder", "Design Binder"), (8, "Comments", "Comments"),
        (9, "Solid Bodies", "Solid Bodies"),
    )
    for index, name, kind in fixed_roles:
        XML.SubElement(keywords, "Feature", id=str(index), Name=name, Type=kind)
    sketch = XML.SubElement(keywords, "Sketch", id="26", Name="Sketch1", Dissectable="true")
    XML.SubElement(sketch, "Dimension", Name="D1").text = f"R{radius_mm / 25.4:.2f}"
    XML.SubElement(keywords, "Sketch", id="5", Name="Origin", Type="Origin")
    return xml_stream(keywords, b"\x86")


def verify_payload_changes(source, result, replacements, check_local_records):
    if tuple(source.streams) != tuple(result.streams):
        raise ValueError("Stream order or selection changed")
    for name, old in source.streams.items():
        new = result.streams[name]
        expected = replacements.get(name, old.expanded)
        if new.expanded != expected:
            raise ValueError(f"Unexpected expanded payload for {name}")
        if name in replacements:
            continue
        old_start = old.local if check_local_records else old.payload
        new_start = new.local if check_local_records else new.payload
        if source.data[old_start:old.end] != result.data[new_start:new.end]:
            raise ValueError(f"Unexpected packed payload or local record change for {name}")


def main():
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("delta_free_native", type=Path)
    parser.add_argument("model_path", help="Original Windows model path for the proven cylinder's XML identities")
    parser.add_argument("output_directory", nargs="?", default=BRANCH, type=Path)
    args = parser.parse_args()
    source = API["read_archive"](args.delta_free_native)
    all_names = source.streams.keys()
    if len(all_names) != 16:
        raise ValueError("Expected the 16-stream delta-free cylinder")
    compact = API["parse_archive"](bytes(DELETIONS["build_control"](source, all_names)))
    DELETIONS["verify_control"](source, compact, all_names)

    endings = {
        "02-no-custom-properties-dl-stamp": {"Contents/CusProps", "_DL_VERSION_17000/DLUpdateStamp"},
        "03-no-biography-history": {"_MO_VERSION_17000/Biography", "_MO_VERSION_17000/History"},
        "04-no-content-manager-info": {"SwDocContentMgr/SwDocContentMgrInfo"},
    }
    if not all(names <= all_names for names in endings.values()):
        raise ValueError("Targeted metadata is absent from source")

    fresh = API["parse_archive"](build_fresh_envelope(compact))
    verify_payload_changes(compact, fresh, {}, check_local_records=False)
    for name, stream in fresh.streams.items():
        before = compact.streams[name]
        if (typed_record_metadata(fresh, stream) != typed_record_metadata(compact, before)
                or before.local != stream.local or before.central != stream.central):
            raise ValueError(f"Generated record positions or flags drifted for {name}")
    token_positions = {0, compact.footer}
    for stream in compact.streams.values():
        token_positions.update((stream.local, stream.central))
    restored = bytearray(fresh.data)
    for position in token_positions:
        restored[position:position + 4] = compact.data[position:position + 4]
    if restored != compact.data:
        raise ValueError("Fresh envelope changed bytes outside the marker fields")
    files = {"01-generated-archive-records": fresh.data}

    for filename, omitted in endings.items():
        names = all_names - omitted
        data = DELETIONS["build_control"](compact, names)
        DELETIONS["verify_control"](compact, API["parse_archive"](data), names)
        files[filename] = data

    replacements = {
        MODEL_STREAM: generate_index(args.model_path),
        KEYWORDS_STREAM: generate_keywords(args.model_path, radius_mm=7.85, depth_mm=23.65),
    }
    for name, body in replacements.items():
        old = compact.streams[name].expanded
        prefix_size = int(name == KEYWORDS_STREAM)
        if body == old or XML.canonicalize(body[prefix_size:]) != XML.canonicalize(old[prefix_size:]):
            raise ValueError(f"Expected equal XML with newly generated wire bytes for {name}")
    xml_generated = API["rewrite_archive"](compact, replacements, relocate=True)
    verify_payload_changes(compact, API["parse_archive"](xml_generated), replacements,
                           check_local_records=True)
    files["05-generated-identity-matched-xml"] = xml_generated

    output_paths = {name: args.output_directory / f"{name}.SLDPRT" for name in files}
    if any(path.exists() for path in output_paths.values()):
        raise FileExistsError("Use a fresh directory for output candidates")
    for name, data in files.items():
        path = output_paths[name]
        with path.open("xb") as output:
            output.write(data)
        checked = API["read_archive"](path)
        if checked.data != data:
            raise ValueError(f"Disk round trip changed {path}")
        print(f"{path.name}: {len(checked.streams)} streams, {len(data)} bytes")
    print("original tokens:", " ".join(mark.hex() for mark in signatures(compact)))
    print("generated tokens:", " ".join(mark.hex() for mark in signatures(fresh)))


if __name__ == "__main__":
    main()
