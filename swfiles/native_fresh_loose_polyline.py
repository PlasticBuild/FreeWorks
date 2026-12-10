# SPDX-License-Identifier: LGPL-2.1-or-later
"""Author a zero-body SOLIDWORKS 2024 document from a fresh FreeCAD sketch."""
from hashlib import sha256
from io import BytesIO
from pathlib import PureWindowsPath
from struct import pack, pack_into, unpack_from
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, require
from .native_corner_mirror_labels import _model_handle
from .native_counterbore_pmi import PMI, caption_string
from .native_loft_author import TRIAL, _encoders, _envelope, _check_leaf
from .native_loose_polyline import _geometry_records
from .native_patterned_pmi import _record, _database

_RESOURCE = "loose-three-lines-2024.bin"
_DIGEST = "1ee889e018c3d41128edd52ee50ea09ceac55c45ce01bd45583b6a52a93ed276"
_CREATION = 1796303766


def _wide(text):
    data = text.encode("utf-16le")
    require(0 < len(data) // 2 < 255 and all(ord(c) >= 32 for c in text), "Invalid native name")
    return b"\xff\xfe\xff" + bytes((len(data) // 2,)) + data


def _replace_owned(data, anchor, before, after):
    tag = anchor + _wide(before)
    require(data.count(tag) == 1, "Ambiguous sketch or model-name owner")
    return data.replace(tag, anchor + _wide(after))


def neutral_streams():
    """New private copies of the zero-solid, one-sketch model records and envelope."""
    resource = (TRIAL / _RESOURCE).read_bytes()
    require(sha256(resource).hexdigest() == _DIGEST, "The bundled sketch records changed")
    with ZipFile(BytesIO(resource)) as archive:
        streams = {**_envelope(_encoders()), **{key: archive.read(key) for key in archive.namelist()}}
    streams["Header2"] = streams[HEADER]
    streams["ModelStamps"] = pack("<III", _CREATION, 104, 101)
    streams["_DL_VERSION_17000/DLUpdateStamp"] = pack("<IH", 104, 0)
    return streams


def _semantic(leaf, name, length):
    key, row = _record(leaf, ("D1@" + name).encode(), b"Linear", length, b"<DIM>", 0, 10)
    local = caption_string(b"<objID=10>")
    qualified = ("<objID=10><config Name=Default,ID=0><component Name=" + leaf + ">").encode()
    require(row.count(local) == 1, "Ambiguous native sketch dimension owner")
    return _database(((key, row.replace(local, caption_string(qualified))),))


def finalize(streams, *, leaf, sketch_label, dimension_mm=None):
    """Bind the sketch, optional D1, native handle and file indices."""
    _check_leaf(leaf)
    require(sketch_label.strip() == sketch_label and "@" not in sketch_label, "Invalid SOLIDWORKS sketch name")
    stem = PureWindowsPath(leaf).stem
    index = _encoders()["index"]
    streams = dict(streams)
    header = _replace_owned(streams[HEADER], pack("<I", 26), "Sketch1", sketch_label)
    header = _replace_owned(header, _wide("Created") + bytes(4), "Untitled", stem)
    header, original = _model_handle(header, leaf)
    require(original == "Untitled", "The neutral sketch file handle changed")
    streams[HEADER] = streams["Header2"] = header
    streams[HISTORY] = _replace_owned(streams[HISTORY], b"moProfileFeature_c\x04\x80", "Sketch1", sketch_label)
    config = _replace_owned(streams[CONFIG], b"moNodeName_c", "Untitled", stem)
    if dimension_mm is None:
        require(PMI not in streams, "An undimensioned sketch must have no semantic dimension table")
        # This archive's leading configuration block counts the native title bytes.
        adjusted = bytearray(config)
        length = unpack_from("<I", config, 14)[0] + len(config) - len(streams[CONFIG])
        pack_into("<I", adjusted, 14, length)
        config = bytes(adjusted)
    else:
        streams[PMI] = _semantic(leaf, sketch_label, dimension_mm / 1000)
    streams[CONFIG] = config

    keywords = ET.fromstring(index["generate_keywords"](leaf, 1., 1.)[1:])
    keywords.set("id", str(_CREATION))
    keywords.remove(keywords.find("Extrusion"))
    sketch = keywords.find("Sketch[@id='26']")
    sketch.set("Name", sketch_label)
    sketch.set("DissectableRoot", "true")
    dimension = sketch.find("Dimension")
    if dimension_mm is None:
        sketch.remove(dimension)
    else:
        # The default document's keyword search display is in inches, at two decimal places.
        dimension.text = f"{dimension_mm / 25.4:.2f}"
    streams[KEYWORDS] = index["xml_stream"](keywords, b"\x86")

    model = ET.fromstring(index["generate_index"](leaf, revision=104))
    namespace = {"sw": model.tag.split("}")[0][1:]}
    model.find(".//sw:swFile", namespace).set("swCreationTime", str(_CREATION))
    model.find(".//sw:swModel", namespace).set("swName", stem)
    # Keep XML namespace registration local to this document.
    prefix = "{" + namespace["sw"] + "}"
    for element in model.iter():
        require(element.tag.startswith(prefix), "Unexpected native feature index namespace")
        element.tag = element.tag[len(prefix):]
    model.attrib = {"xmlns": namespace["sw"], **model.attrib}
    streams["swXmlContents/Features"] = index["xml_stream"](model)
    return _encoders()["build"](dict(sorted(streams.items())))


def require_xy_sketch(sketch):
    require(sketch.TypeId == "Sketcher::SketchObject" and sketch.Placement.isIdentity()
            and sketch.AttachmentOffset.isIdentity() and not sketch.MapReversed and not sketch.ExpressionEngine
            and not sketch.ExternalGeometry and not sketch.Exports,
            "The fresh sketch must be an untransformed XY sketch without external dependencies")
    body = sketch.getParentGeoFeatureGroup()
    require(body is None or body.TypeId == "PartDesign::Body" and body.Placement.isIdentity(),
            "The sketch must be top-level or belong to an untransformed Body")
    if sketch.MapMode == "Deactivated" and not sketch.AttachmentSupport:
        return
    require(body is not None and body.TypeId == "PartDesign::Body" and body.Placement.isIdentity()
            and sketch.MapMode in ("FlatFace", "ObjectXY") and len(sketch.AttachmentSupport) == 1,
            "The sketch must be independent or attached to its body's XY plane")
    plane, subelements = sketch.AttachmentSupport[0]
    require(plane in body.Origin.OriginFeatures and plane.TypeId == "App::Plane" and plane.Role == "XY_Plane"
            and not any(subelements), "The sketch support must be its own body's origin XY plane")


def _length(sketch):
    constraints = sketch.Constraints
    expected = {("Coincident", 0, 2, 1, 1), ("Coincident", 1, 2, 2, 1), ("Horizontal", 0, 0, -2000, 0)}
    drivers = []
    for i, c in enumerate(constraints):
        require(sketch.getActive(i) and not sketch.getVirtualSpace(i),
                "The horizontal dimension and sketch relations must be active and visible")
        field = (c.Type, c.First, c.FirstPos, c.Second, c.SecondPos)
        if field in expected and not c.Name:
            expected.remove(field)
        else:
            drivers.append((i, c, field))
    require(not expected and len(drivers) == 1, "Expected a horizontal first line and two coincident joins")
    i, driver, field = drivers[0]
    require(field in (("DistanceX",0,1,0,2), ("Distance",0,1,0,2), ("Distance",0,0,-2000,0))
            and driver.Name in ("", "D1") and sketch.getDriving(i),
            "The first line must have one horizontal driving length")
    return sketch.getDatum(i).Value


def build(sketch, leaf):
    from .native_loose_principal_planes import fresh_role
    return build_on_plane(sketch, leaf, role=fresh_role(sketch))


def line_vertices(sketch):
    import Part
    require(sketch.solve() == 0 and sketch.GeometryCount == 3, "Expected three solved sketch segments")
    lines = sketch.Geometry
    require(all(isinstance(g, Part.LineSegment) and not sketch.getConstruction(i) for i, g in enumerate(lines))
            and all((p.EndPoint - q.StartPoint).Length < 1e-7 for p, q in zip(lines, lines[1:])),
            "Expected three joined non-construction lines")
    vertices = (lines[0].StartPoint, *(g.EndPoint for g in lines))
    require(all(abs(p.z) < 1e-8 for p in vertices), "An open sketch vertex left the XY plane")
    return vertices


def build_on_plane(sketch, leaf, *, role):
    if role == "XY_Plane":
        require_xy_sketch(sketch)
    else:
        from .native_loose_principal_planes import attached_plane
        require(attached_plane(sketch)==role, "Another fresh sketch support was requested")
    vertices = line_vertices(sketch)
    length = _length(sketch)
    streams = neutral_streams()
    edits, _ = _geometry_records(streams, points_mm=[(p.x,-p.y if role=="XZ_Plane" else p.y) for p in vertices],
                                 dimension_mm=length, sketch_name="Sketch1")
    streams.update(edits)
    if role != "XY_Plane":
        from .native_fresh_loose_plane_graphics import orient_fresh
        streams=orient_fresh(streams,role,ellipse=False)
    return finalize(streams, leaf=leaf, sketch_label=sketch.Label, dimension_mm=length)
