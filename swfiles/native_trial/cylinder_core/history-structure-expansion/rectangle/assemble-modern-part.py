"""Assemble a version-17000 rectangular part around supplied typed history."""

from dataclasses import replace
from hashlib import sha256
from math import dist, isfinite
from pathlib import Path
from runpy import run_path
from struct import pack, pack_into
from xml.etree import ElementTree as XML
from zlib import compress


HERE = Path(__file__).resolve().parent
WORK = HERE.parent.parent
SOURCELESS = WORK / "source-less-native-structure"
BOX = run_path(str(HERE / "generate-box.py"))
CONFIG = run_path(str(HERE.parent / "write-structured-cylinder.py"))["configuration"]
MODEL_HEADER = run_path(str(SOURCELESS / "model-header-branch" / "model-header.py"))
XML_CARRIER = run_path(str(SOURCELESS / "carrier-branch" / "carrier-controls.py"))
DEFINITION = run_path(str(SOURCELESS / "definition.py"))
MANAGER = run_path(str(SOURCELESS / "config-manager.py"))
BIOGRAPHY = run_path(str(SOURCELESS / "biography.py"))
VERSION_HISTORY = run_path(str(SOURCELESS / "version-history.py"))
CONTAINER = run_path(str(SOURCELESS / "native-container.py"))
API = XML_CARRIER["API"]


def keywords(model_name, width, height, depth, sketch_id, boss_id):
    original = XML_CARRIER["generate_keywords"](model_name, radius_mm=1, depth_mm=depth)
    catalogue = XML.fromstring(original[1:])
    sketch = catalogue.find("Sketch[@Name='Sketch1']")
    boss = catalogue.find("Extrusion[@Name='Boss-Extrude1']")
    sketch.set("id", str(sketch_id))
    boss.set("id", str(boss_id))
    sketch.remove(sketch.find("Dimension"))
    for name, length in (("D2", width), ("D1", height)):
        XML.SubElement(sketch, "Dimension", Name=name).text = f"{length / 25.4:.2f}"
    return XML_CARRIER["xml_stream"](catalogue, b"\x86")


def model_header(model_name, width, height, depth, sketch_id, boss_id, next_object_id):
    model = MODEL_HEADER["cylinder_header"](model_name, "FreeWorks", radius_mm=1, depth_mm=depth)
    object_ids = {"Sketch1": sketch_id, "Boss-Extrude1": boss_id}
    log = tuple(replace(item, object_id=object_ids.get(item.name, item.object_id)) for item in model.log)
    data = bytearray(MODEL_HEADER["encode"](replace(model, log=log, next_object_id=next_object_id)))
    x, y, z = (length / 1000 for length in (width, height, depth))
    center = (x / 2, y / 2, z / 2)
    # The version-17000 record ends with 80 bytes of box values followed by 80 bytes of flags.
    pack_into("<10d", data, len(data) - 160, *center, x, y, z, 0.0, 0.0, 0.0, dist((0, 0, 0), center))
    return bytes(data)


def assemble(title, width, height, depth, schema_path, history, *, sketch_id=26, boss_id=36, next_object_id=37):
    """Generate native metadata and solid with the supplied rectangle history bytes."""
    if not title or not all(isfinite(value) and value > 0 for value in (width, height, depth)):
        raise ValueError("Expected a named rectangle and positive finite millimetre dimensions")
    if not isinstance(history, bytes) or not history.startswith(pack("<IH", 110, 19)):
        raise ValueError("Expected the rectangle feature stream for the generated single-config MFC map")
    model = f"{title}.SLDPRT"
    xt = BOX["GRAPH"]["load_xt"](schema_path)
    geometry = BOX["generate"](xt, width, height, depth)
    payload = compress(geometry, 9)
    frame = (pack("<I", len(payload) + 32) + BOX["GRAPH"]["ZLB_GUID"]
             + pack("<II", len(geometry), len(payload)) + payload + bytes(8))
    return {
        "Contents/CMgr": MANAGER["encode"](MANAGER["Configuration"](title)),
        "Contents/CnfgObjs": pack("<I", 0) + DEFINITION["wide"]("") * 2,
        "Contents/Config-0": CONFIG(title),
        "Contents/Config-0-ModelHeader": model_header(model, width, height, depth, sketch_id, boss_id, next_object_id),
        "Contents/Config-0-Partition": frame,
        "Contents/Config-0-ResolvedFeatures": history,
        "Contents/Definition": DEFINITION["encode"](template=False, minimal_styles=True),
        "Contents/eModelLic": pack("<I", 4),
        "_MO_VERSION_17000/Biography": BIOGRAPHY["encode"](record=False),
        "_MO_VERSION_17000/History": VERSION_HISTORY["encode"](),
        XML_CARRIER["MODEL_STREAM"]: XML_CARRIER["generate_index"](model),
        XML_CARRIER["KEYWORDS_STREAM"]: keywords(model, width, height, depth, sketch_id, boss_id),
    }


def emit(output, streams):
    if output.suffix.lower() != ".sldprt":
        raise ValueError("Expected a new .SLDPRT output path")
    data = CONTAINER["build"](streams)
    verified = API["parse_archive"](data)
    if {name: entry.expanded for name, entry in verified.streams.items()} != streams:
        raise ValueError("Generated archive did not decode to the requested records")
    with output.open("xb") as stream:
        stream.write(data)
    print(f"{output.name}: {len(streams)} generated archive streams, SHA-256 {sha256(data).hexdigest()}")
