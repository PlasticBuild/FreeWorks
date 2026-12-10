# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the measured Config-23 U-Joint crank knob during a sweep edit."""

from dataclasses import dataclass
from math import cos, degrees, isclose, radians, sin, tau
from struct import pack_into, unpack_from

from . import native_ujoint_knob_geometry as geometry
from . import native_ujoint_knob_full_geometry as full_geometry
from .native_archive_cache import DISPLAY, omit_display
from .native_counterbore_pmi import MAP_HEAD, MAP_TAIL, VALUE, short_string
from .native_counterbore_write_records import tools
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.keywords import _parse_xml


HISTORY = "Contents/Config-23-ResolvedFeatures"
PMI = "Contents/PMISemanticDataDB"
KEYWORDS = "swXmlContents/KeyWords"
FEATURES = "swXmlContents/Features"
HEADER = "Contents/Config-23-ModelHeader"
BIOGRAPHY = "_MO_VERSION_17000/Biography"
NAMESPACE = "{http://www.solidworks.com/sw2003/schema}"
CLASSES = {0:"moRevEndSpec_c",72:"moDisplayAngularDim_c",760:"AngleDim_c",780:"moAngleParameter_c"}
KEYWORD_HEAD = b'<Dimension Name="D1">'
DEGREE = b"\xc2\xb0</Dimension>"
CAPTION = b"D1@Base-Revolve"


@dataclass(frozen=True)
class Angle:
    end_spec: int
    radians: float
    pmi: int
    keyword_span: tuple[int,int]


def require(condition,message):
    if not condition:
        raise ValueError(message)


def _degree_string(angle):
    value = round(degrees(angle))
    require((value==360 or 300<=value<=345) and isclose(angle,radians(value),rel_tol=0.,abs_tol=1e-12),
            "The knob sweep must be a whole degree in the measured angular range")
    return str(value).encode("ascii")


def operands(angle):
    """Return the measured angular-driver and display roles in the owner frame."""
    full = abs(angle-tau) < 1e-12
    axis_x, axis_z = (1.,0.) if full else (cos(angle),sin(angle))
    display_length = .001
    extent = .0005 if full else display_length
    return {836:angle,891:display_length*axis_x,907:0. if full else -display_length*axis_z,
            1107:extent,1179:display_length*(axis_x-1),1187:display_length*axis_z,1227:-extent,
            1349:angle if full else 2*display_length*sin(angle/2),1373:angle,
            1782:-axis_x,1790:0. if full else -axis_z,1830:-extent,1838:extent if full else 0.,
            1846:-extent,1854:extent if full else 0.}


def _history(payload):
    classes = dict(read_classes(payload))
    feature, = [at for at,name in classes.items() if name=="moRevolution_c"]
    end, = [at for at,name in classes.items() if name=="moRevEndSpec_c"]
    require(end-feature==2565 and end+1873==len(payload)
            and all(classes.get(end+relative)==name for relative,name in CLASSES.items()),
            "Unexpected Config-23 knob class layout")
    names = read_names(payload)
    selected, = [row for row in names if row.value=="Base-Revolve" and row.object_id==6]
    driver, = [row for row in read_scalars(payload,names) if row.object_id==16]
    require(selected.offset==feature+20 and driver.offset==end+836
            and any(row.value=="D1" and row.offset==driver.name_offset for row in names),
            "The original active knob revolution or its driving D1 changed")
    angle = driver.value
    full = abs(angle-tau)<1e-12
    _degree_string(angle)
    require(all(isclose(unpack_from("<d",payload,end+at)[0],value,rel_tol=0,abs_tol=1e-15)
                for at,value in operands(angle).items())
            and payload[end+1862:end+1873] == (bytes(11) if full else b"\4"+bytes(10)),
            "The stored knob angle or its display copies disagree")
    return end,angle


def _pmi(payload):
    owner = b"\xa7cadText"+short_string(CAPTION)
    require(payload.count(owner)==1,"Expected one native knob angular PMI owner")
    head = owner+MAP_HEAD+short_string(b"Angle")+MAP_TAIL+b"\2"+VALUE
    start = payload.find(head)
    require(start>=0 and len(payload)==12288 and payload.startswith(b"unqlite\xdb|'\x12"),
            "Wrong native knob PMI value schema")
    at = start+len(head)
    suffix = b"\xa7dimText\xa5<DIM>\xa7dimType\x01\xa8iDString\xaa<objID=18>\xadinstanceCount\x01"
    require(payload.startswith(suffix,at+8),"The original knob D1 PMI owner does not match")
    return at


def _keyword_span(payload,angle):
    prefix = b'<Feature id="6" Name="Base-Revolve" Type="Revolve">'
    require(payload.count(prefix)==1,"The native keyword feature owner changed")
    start = payload.index(prefix)+len(prefix)
    stop = payload.index(b"</Feature>",start)
    body = payload[start:stop]
    value = _degree_string(angle)
    token = KEYWORD_HEAD+value+DEGREE
    require(body.count(token)==1,"The D1 angular keyword disagrees with Config-23")
    at = start+body.index(token)+len(KEYWORD_HEAD)
    return at,at+len(value)


def _inspect_metadata(streams):
    required = {FEATURES, HISTORY, PMI, KEYWORDS, HEADER, BIOGRAPHY, geometry.PARTITION, "Header2"}
    require(required <= streams.keys()
            and {key for key in streams if key.endswith("-ResolvedFeatures")} == {HISTORY}
            and streams[HEADER] == streams["Header2"],
            "Expected the one measured Config-23 crank knob")
    manifest = _parse_xml(streams[FEATURES])
    header = manifest.findall(f"{NAMESPACE}swHeader/{NAMESPACE}swFile")
    configs = manifest.findall(f"{NAMESPACE}swConfigurationList/{NAMESPACE}swConfiguration")
    require(manifest.get("swVersion") == "17000" and len(header) == len(configs) == 1
            and header[0].get("swDocType") == "PART"
            and all(configs[0].get(key) == value for key, value in (
                ("swID", "23"), ("swName", "Default"), ("swReference", "crank-knob"),
                ("swMostRecentConfiguration", "YES"), ("swDefeatureConfiguration", "NO"))),
            "The original crank-knob configuration binding changed")
    end,angle = _history(streams[HISTORY])
    at = _pmi(streams[PMI])
    require(unpack_from(">d",streams[PMI],at)[0]==angle,"Native crank-knob PMI disagrees with its driving angle")
    return Angle(end,angle,at,_keyword_span(streams[KEYWORDS],angle))


def _retarget_metadata(streams, old, target_degrees):
    target = radians(target_degrees)
    keyword = _degree_string(target)
    history = bytearray(streams[HISTORY])
    for offset,value in operands(target).items():
        pack_into("<d",history,old.end_spec+offset,value)
    history[old.end_spec+1862] = 4
    pmi = bytearray(streams[PMI])
    pack_into(">d",pmi,old.pmi,target)
    start,stop = old.keyword_span
    revised = {HISTORY:bytes(history),PMI:bytes(pmi),KEYWORDS:streams[KEYWORDS][:start]+keyword+streams[KEYWORDS][stop:]}
    checked = _inspect_metadata(streams | revised)
    require(checked.radians==target and checked.end_spec==old.end_spec,"The edited angle did not read back")
    return revised


def _expanded(archive):
    return {name: member.expanded for name, member in archive.streams.items()}


def _inspect_streams(streams):
    angle = _inspect_metadata(streams)
    native_degrees = round(degrees(angle.radians))
    return angle, native_degrees


def _qualify_geometry(streams, angle):
    if angle == 360.:
        full_geometry.qualify(streams)
    else:
        geometry.qualify(streams[geometry.PARTITION], angle)


def inspect(source_bytes):
    """Return the qualified original or partial crank knob sweep in degrees."""
    codec, _ = tools()
    streams = _expanded(codec["parse_archive"](source_bytes))
    _, angle = _inspect_streams(streams)
    _qualify_geometry(streams, angle)
    return float(angle)


def rewrite(source_bytes, target_degrees):
    """Write a partial-degree change while retaining the native part and face identities."""
    require(target_degrees == 360. or (300. <= target_degrees <= 345. and target_degrees == round(target_degrees)),
            "Choose a whole crank knob sweep angle from 300 to 345 degrees")
    codec, _ = tools()
    parse = codec["parse_archive"]
    archive = parse(source_bytes)
    streams = _expanded(archive)
    binding, angle = _inspect_streams(streams)
    if angle == target_degrees:
        _qualify_geometry(streams, angle)
        return source_bytes

    require(target_degrees != 360., "Closing an existing partial crank knob requires new native topology")
    edits = _retarget_metadata(streams, binding, target_degrees)
    if angle == 360.:
        edits.update(full_geometry.replacements(streams | edits, target_degrees))
    else:
        edits[geometry.PARTITION] = geometry.resize(streams[geometry.PARTITION], angle, target_degrees)
    rewritten = parse(codec["rewrite_archive"](archive, edits, relocate=True))
    result = omit_display(codec, rewritten)
    checked = parse(result)
    expected = streams | edits
    expected.pop(DISPLAY, None)
    require(_expanded(checked) == expected and _inspect_streams(expected)[1] == target_degrees,
            "The edited crank knob archive failed its typed readback")
    for name in archive.streams.keys() - edits.keys() - {DISPLAY}:
        before, after = archive.streams[name], checked.streams[name]
        require(archive.data[before.local:before.end] == result[after.local:after.end],
                f"The crank knob edit touched unrelated packed data in {name}")
    return result
