# SPDX-License-Identifier: LGPL-2.1-or-later
"""First SOLIDWORKS 2024 save of the independently constructed, fully constrained 608."""
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import tau
from pathlib import Path, PureWindowsPath
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import Element, SubElement, fromstring
from zipfile import ZipFile

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, require
from .native_corner_mirror_labels import _declaration, _string, model_leaf
from .native_counterbore_pmi import PMI
from .native_grid_labels import _wide
from .native_loft_author import _check_leaf, _encoders, _envelope
from .native_obround_config import reframe_title
from .native_patterned_pmi import _database, _record


SKETCH = "Bearing section"
REVOLUTION = "Bearing revolution"
MODEL = "FreeWorksBearing"
DRIVERS = (.004, .0035, .0005, .0013499999999999988, .0018799999999999997, .011)
_MEMBERS = (CONFIG, HEADER, HISTORY, LIGHTWEIGHT, PARTITION)


@lru_cache(maxsize=1)
def _model_records():
    resource = Path(__file__).with_name("native_trial") / "bearing-608-model-2024.bin"
    data = resource.read_bytes()
    require(sha256(data).hexdigest() == "5a76f22d8e9f282235378cee930630b4754e09a99be574abb4ff8e125f36399f",
            "The installed bearing model resource differs from the qualified blank-template model")
    with ZipFile(BytesIO(data)) as archive:
        require(sorted(archive.namelist()) == sorted(_MEMBERS), "Incomplete bearing resource")
        return {key: archive.read(key) for key in _MEMBERS}


def _set_birth(streams, birth, stem):
    old_values = []
    for key in (HISTORY, HEADER):
        data = bytearray(streams[key])
        first = _declaration(data, b"moCStringHandle_c")
        leaf, end = _string(data, first)
        alias, end = _string(data, end+2)
        require(PureWindowsPath(leaf).stem == alias == stem and
                data[end:end+3] == bytes((2,0,0)) and data[end+7:end+19] == b"\xff\xfe\xff\0"*3,
                "Unidentified bearing history or model-header file owner")
        old, = unpack_from("<I", data, end+3)
        old_values.append(old)
        pack_into("<I", data, end+3, birth)
        if key == HEADER:
            require(data[end+71:end+99] == pack("<7I", 105,0,0,old,0,0,0),
                    "The 608 model header does not confirm its file creation time")
            pack_into("<I", data, end+83, birth)
            prologue = _wide("Created") + bytes(4)
            expected = prologue + _wide(MODEL)
            require(data.count(expected) == 1, "Missing local 608 document creation record")
            data = data.replace(expected, prologue + _wide(stem), 1)
        streams[key] = bytes(data)
    require(len(set(old_values)) == 1, "The 608 history and header disagree on their document identity")
    streams["Header2"] = streams[HEADER]


def _semantic_dimensions(leaf):
    rows = [_record(leaf, f"D1@{REVOLUTION}".encode(), b"Angle", tau, b"<DIM>", 1, 0)]
    owners = (16,11,12,13,14,17)
    for i, (value, owner) in enumerate(zip(DRIVERS, owners, strict=True), 1):
        radial = i in (1,6)
        rows.append(_record(leaf, f"D{i}@{SKETCH}".encode(), b"Radial" if radial else b"Linear",
                            value, b"R<DIM>" if radial else b"<DIM>", 0, owner))
    return _database(rows)


def _indexes(codec, leaf, birth):
    generated = codec["generate_index"](leaf, revision=120)
    header = fromstring(generated)
    doc, = header.findall("./{*}swHeader/{*}swFile")
    old = b'swCreationTime="' + doc.get("swCreationTime").encode() + b'"'
    require(generated.count(old) == 1, "Missing SOLIDWORKS file creation record")
    index = generated.replace(old, b'swCreationTime="' + str(birth).encode() + b'"', 1)
    keys = fromstring(codec["generate_keywords"](MODEL + ".SLDPRT", 1, 1)[1:])
    keys.set("id", str(birth))
    keys.remove(keys.find("Extrusion"))
    sketch = keys.find("Sketch[@id='26']")
    sketch.set("Name", SKETCH)
    sketch.remove(sketch.find("Dimension"))
    # Native template has inch display units. The native scalar and PMI objects hold metres.
    for number, text in ((4,"0.05"),(5,"0.07"),(3,"0.02"),(2,"0.14"),(1,"R0.16"),(6,"R0.43")):
        SubElement(sketch, "Dimension", Name=f"D{number}").text = text
    revolution = Element("Feature", id="37", Name=REVOLUTION, Type="Revolve")
    SubElement(revolution, "Dimension", Name="D1").text = "360°"
    keys.insert(list(keys).index(sketch), revolution)
    return index, codec["xml_stream"](keys, b"\x86")


def build(leaf, birth):
    """Build a full-turn native file from the five project-authored model records."""
    _check_leaf(leaf)
    require(type(birth) is int and 0 < birth <= 0xffffffff, "Invalid FreeCAD document creation time")
    codec = _encoders()
    records = _model_records()
    index, keywords = _indexes(codec["index"], leaf, birth)
    streams = {**_envelope(codec), **records, KEYWORDS: keywords, "swXmlContents/Features": index}
    stem = PureWindowsPath(leaf).stem
    manager = codec["manager"]
    streams["Contents/CMgr"] = manager["encode"](manager["Configuration"](
        stem, body_id=101, producer_id=37, document_time=birth))
    streams["ModelStamps"] = pack("<3I", birth,120,105)
    streams = model_leaf(streams, leaf)
    original, streams[CONFIG] = reframe_title(records[CONFIG], streams[CONFIG])
    require(original == MODEL, "The installed 608 configuration refers to another document")
    _set_birth(streams, birth, stem)
    streams[PMI] = _semantic_dimensions(leaf)
    return codec["build"](dict(sorted(streams.items())))


def write(doc, body, target, same_solid):
    """Save As of a new FreeCAD 608 that matches the independent master: refuse rather than guess."""
    from .native_bearing_author_profile import measure

    measure(doc, body, DRIVERS)
    created = datetime.fromisoformat(doc.CreationDate)
    require(created.utcoffset() is not None, "Use a FreeCAD creation date with its time-zone offset")
    data = build(target.name, int(created.timestamp()))
    with target.open("xb") as stream:
        stream.write(data)
    require(same_solid(body, target), "The saved native bearing differs from the FreeCAD sketch and Revolution")
