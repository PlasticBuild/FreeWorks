# SPDX-License-Identifier: LGPL-2.1-or-later
"""Create a SOLIDWORKS 2024 sketch and Pad from an independent FreeCAD obround."""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
from math import dist, isclose
from pathlib import PureWindowsPath
from struct import pack
from xml.etree.ElementTree import fromstring, SubElement
from zipfile import ZipFile

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, require
from .native_corner_mirror_labels import model_leaf
from .native_counterbore_pmi import PMI
from .native_formed_recipient_metadata import DISPLAY_STAMP
from .native_loft_author import TRIAL, _check_leaf, _encoders, _envelope
from .native_obround_author_profile import measure
from .native_obround_bore_save import definition, edit_geometry
from .native_obround_config import reframe_title
from .native_obround_labels import relabel_obround
from .native_patterned_pmi import _database, _record
from .sldtree import read_tree
from .sldtree.archive import read_names, read_scalars


SKETCH = "ObroundHoleSketch"
PAD = "ObroundHolePad"
BORE = "D_HoleRadius"
END = "D_EndRadius"
SPAN = "D_ObroundSpan"
MODEL = "FreeWorksObround"


@lru_cache(maxsize=1)
def _records():
    data = (TRIAL / "obround-direct-pad-model-2024.bin").read_bytes()
    require(sha256(data).hexdigest() == "62012ff8443e1254a53ae012f576f786214fcda711c51327737a86e4472a6f40",
            "The bundled obround model records changed")
    with ZipFile(BytesIO(data)) as records:
        names = records.namelist()
        require(len(names) == 5 and set(names) == {CONFIG, HEADER, HISTORY, LIGHTWEIGHT, PARTITION},
                "Expected the five portable curved Pad records")
        return {key: records.read(key) for key in names}


def _envelope_for(leaf):
    codec = _encoders()
    index = codec["index"]
    manager = codec["manager"]
    streams = {**_envelope(codec), **_records()}
    revision = 118
    streams["ModelStamps"] = pack("<III", index["CREATION_TIME"], revision, 105)
    streams[DISPLAY_STAMP] = pack("<IH", revision, 0)
    owner = manager["Configuration"](PureWindowsPath(leaf).stem, body_id=101, producer_id=35)
    streams["Contents/CMgr"] = manager["encode"](owner)
    streams["swXmlContents/Features"] = index["generate_index"](leaf, revision=revision)
    keys = fromstring(index["generate_keywords"](MODEL+".SLDPRT", 2.5, 8)[1:])
    ext = keys.find("Extrusion")
    ext.set("id","35")
    ext.set("Name",PAD)
    sk = keys.find("Sketch[@id='26']")
    sk.set("Name",SKETCH)
    sk.remove(sk.find("Dimension"))
    history = streams[HISTORY]
    diameter, = [s.value for s in read_scalars(history, read_names(history), sw_version=17000)
                 if s.object_id == 29 and not s.retired]
    for label, prefix, length in ((SPAN,"",.020), (END,"R",.005), (BORE,"<MOD-DIAM>",diameter)):
        SubElement(sk, "Dimension", Name=label).text = prefix+format(length/.0254,".2f").rstrip("0").rstrip(".")
    streams[KEYWORDS] = index["xml_stream"](keys,b"\x86")
    config = streams[CONFIG]
    streams = model_leaf(streams, leaf)
    original, streams[CONFIG] = reframe_title(config, streams[CONFIG])
    require(original == MODEL, "Unexpected authoring resource title")
    rows = (("D1@"+PAD,b"Linear",.008,b"<DIM>",1,0),
            (BORE+"@"+SKETCH,b"Diameter",diameter,b"<MOD-DIAM><DIM>",0,12),
            (END+"@"+SKETCH,b"Radial",.005,b"R<DIM>",0,11),
            (SPAN+"@"+SKETCH,b"Linear",.02,b"<DIM>",0,10))
    streams[PMI] = _database(_record(leaf,label.encode(),subtype,value,caption,kind,owner_id)
                             for label,subtype,value,caption,kind,owner_id in rows)
    return streams, diameter


def build_profile_streams(profile, leaf):
    _check_leaf(leaf)
    streams, original_diameter = _envelope_for(leaf)
    edit_geometry(streams, SKETCH, PAD, BORE, original_diameter, .008,
                  profile.diameter_mm/1000, profile.depth_mm/1000, profile.center_mm)
    labels = {26:profile.sketch, 35:profile.pad, 27:profile.span, 28:profile.end_radius, 29:profile.bore}
    if labels != {26:SKETCH, 35:PAD, 27:SPAN, 28:END, 29:BORE}:
        streams = relabel_obround(streams, labels)
    return streams


def write(doc, body, target, same_solid):
    profile = measure(doc, body)
    streams = build_profile_streams(profile, target.name)
    with target.open("xb") as file:
        file.write(_encoders()["build"](dict(sorted(streams.items()))))
    tree = read_tree(str(target))
    sketch, pad, hole, native_diameter, native_depth = definition(tree)
    require((sketch,pad,hole) == (profile.sketch,profile.pad,profile.bore)
            and isclose(native_diameter,profile.diameter_mm/1000,abs_tol=1e-15,rel_tol=0)
            and isclose(native_depth,profile.depth_mm/1000,abs_tol=1e-15,rel_tol=0),
            "The authored obround lost an editable dimension")
    geometry = next(f["sketch"] for f in tree["features"] if f.get("sketch"))
    drivers = {kind:name for name,kind,_,_ in geometry["native_obround_drivers"]}
    require(drivers == {"Distance":profile.span, "Radius":profile.end_radius, "Diameter":profile.bore},
            "The authored obround lost its original dimension names")
    circle, = [g for g in geometry["segments"] if g.get("full_circle")]
    require(dist(circle["center"][:2],profile.center_mm) < 1e-7 and same_solid(body,target),
            "The authored obround differs from the FreeCAD Pad or its hole position")

