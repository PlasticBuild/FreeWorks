# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the measured Upper Block part while changing its rib pitch."""

from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from math import isclose
from pathlib import Path
from re import compile as compile_pattern
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import fromstring
from zlib import compress, decompressobj


WORK = Path(__file__).resolve().parent
ARCHIVE = run_path(str(WORK / "standalone-feature-writer.py"))
GRAPH = run_path(str(WORK / "parasolid-13006-graph.py"))
HISTORY = "Contents/Config-0-ResolvedFeatures"
PARTITION = GRAPH["PARTITION"]
KEYWORDS = "swXmlContents/KeyWords"
FEATURES = "swXmlContents/Features"
RIB_THICKNESS = .003
COUNT = 15
POSITIONS = {29: "pvec", 30: "pvec", 31: "centre", 50: "pvec", 51: "pvec"}
PATTERN_CLASS = b"moLPattern_c"
NS = "{http://www.solidworks.com/sw2003/schema}"
SCOPE = compile_pattern(
    rb'<Feature id="64" Name="LPattern1" Type="LPattern">([^<>]*(?:<Dimension [^>]*>[^<]*</Dimension>)*)</Feature>'
)
PITCH_TAG = compile_pattern(rb'<Dimension Name="D3">([0-9]+(?:\.[0-9]+)?)</Dimension>')


@dataclass(frozen=True)
class Recipe:
    original_pitch: float
    pitch_offsets: tuple
    keyword_offsets: tuple | None


HISTORY_LAYOUTS = {
    "16000": (70710, (1288, 3094, 3157, 3483, 3507, 3653, 3677), 3094),
    "17000": (71612, (3163, 3226, 3552, 3576, 3722, 3746), 3163),
}


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def layout(native):
    streams = native.streams
    require(all(name in streams for name in (FEATURES, HISTORY, KEYWORDS, PARTITION)),
            "Expected the Upper Block native feature and partition streams")
    manifest = fromstring(streams[FEATURES].expanded)
    configuration = manifest.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    models = manifest.findall(f"{NS}swModelList/{NS}swModel")
    files = manifest.findall(f"{NS}swHeader/{NS}swFile")
    version = manifest.get("swVersion")
    require(manifest.tag == NS + "swSolidWorks" and version in HISTORY_LAYOUTS
            and len(configuration) == len(models) == len(files) == 1
            and configuration[0].get("swID") == "0" and configuration[0].get("swName") == "Default"
            and configuration[0].get("swMostRecentConfiguration") == "YES"
            and models[0].get("swConfigurationId") == "0" and files[0].get("swDocType") == "PART",
            "Expected one active Default Upper Block part configuration")
    history = streams[HISTORY].expanded
    history_size, relatives, driving = HISTORY_LAYOUTS[version]
    require(len(history) == history_size and history.count(PATTERN_CLASS) == 1,
            "Unrecognized Upper Block linear-pattern history")
    at = history.index(PATTERN_CLASS)
    require(at + max(relatives) + 8 <= len(history), "Incomplete Upper Block pattern data")
    pitch, = unpack_from("<d", history, at + driving)
    require(.0065 <= pitch <= .007, "Source pitch is outside the measured range")
    old = pack("<d", pitch)
    offsets = tuple(i for i in range(len(history) - 7) if history.startswith(old, i))
    require(offsets == tuple(at + offset for offset in relatives), "The measured native pitch copies do not agree")

    keywords = streams[KEYWORDS].expanded
    xml = fromstring(keywords[keywords.index(b"<?xml"):])
    pattern, = xml.findall('./Feature[@id="64"][@Name="LPattern1"][@Type="LPattern"]')
    first, = xml.findall('./Extrusion[@id="48"][@Name="Boss-Extrude1"]')
    second, = xml.findall('./Extrusion[@id="57"][@Name="Boss-Extrude2"]')
    require(xml.find('./Sketch[@id="26"][@Name="Sketch1"]') is not None
            and xml.find('./Sketch[@id="49"][@Name="Sketch2"]') is not None
            and pattern.findtext('./Dimension[@Name="D1"]') == "15"
            and first.findtext('./Dimension[@Name="D1"]') == "110"
            and second.findtext('./Dimension[@Name="D1"]') == "3",
            "The original editable Upper Block features changed")
    block, = SCOPE.finditer(keywords)
    value, = PITCH_TAG.finditer(keywords, block.start(1), block.end(1))
    keyword = float(value[1]) / 1000
    if version == "17000":
        require(isclose(keyword, pitch, rel_tol=0, abs_tol=1e-13),
                "The native pattern index disagrees with its driving value")
        return Recipe(pitch, offsets, value.span(1))
    # A legacy index keeps its original 7 mm entry across the native-compatible byte rewrite.
    require(keyword == .007, "The legacy pattern index differs from the measured layout")
    return Recipe(pitch, offsets, None)


def retarget_history(history, pitch, recipe):
    written = bytearray(history)
    for offset in recipe.pitch_offsets:
        pack_into("<d", written, offset, pitch)
    return bytes(written)


def split_frame(raw):
    require(len(raw) >= 36, "Incomplete native partition frame")
    frame, = unpack_from("<I", raw)
    length, packed = unpack_from("<II", raw, 20)
    require(raw[4:20] == GRAPH["ZLB_GUID"] and frame == packed + 32
            and frame + 4 <= len(raw) and 0 < length <= 500_000
            and raw[28+packed:frame+4] == bytes(8), "Unrecognized native partition frame")
    return raw[28:28+packed], length, raw[frame+4:]


def read_primary(raw):
    packed, length, delta = split_frame(raw)
    if delta:
        _, _, extra = split_frame(delta)
        require(not extra, "Unexpected extra native rollback data")
    decoder = decompressobj()
    primary = decoder.decompress(packed,length+1)
    require(decoder.eof and not decoder.unused_data and len(primary) == length,
            "Native primary frame failed exact decompression")
    return primary, delta


def patched_partition(xt, raw, pitch, recipe, retain_delta):
    primary, delta = read_primary(raw)
    graph = GRAPH["decode"](xt, primary)
    require(graph.encode(xt) == primary and sum(node.kind == 14 for node in graph.nodes.values()) == 190,
            "The expected Upper Block solid no longer round-trips into typed nodes")
    bands = [(index * recipe.original_pitch + thickness, index)
             for index in range(COUNT) for thickness in (0, RIB_THICKNESS)]
    bands.append((.11, 0))
    changes = Counter()
    for node in graph.nodes.values():
        field = POSITIONS.get(node.kind)
        if field is None:
            continue
        x, y, z = graph.value(node, field)
        nearest, index = min(bands, key=lambda band: abs(y - band[0]))
        require(isclose(y, nearest, abs_tol=1e-13, rel_tol=0),
                f"Native position {node.identity.target}.{field} lies outside the rib bands")
        if index:
            graph.set_value(node, field, [x, y + index*(pitch-recipe.original_pitch), z])
            changes[index,node.kind] += 1
    expected = {(index, kind): count for index in range(1, COUNT)
                for kind, count in {29:24, 30:22, 31:8, 50:5, 51:2}.items()}
    require(changes == expected, "The native rib positions no longer follow the measured topology")
    encoded = graph.encode(xt)
    require(len(encoded) == len(primary) and GRAPH["decode"](xt, encoded).nodes == graph.nodes,
            "The edited typed topology failed readback")
    packed = compress(encoded, 9)
    output = pack("<I", len(packed)+32) + GRAPH["ZLB_GUID"]
    output += pack("<II", len(encoded),len(packed)) + packed + bytes(8)
    return output + (delta if retain_delta else b"")


def rewrite(data, xt, pitch_mm, *, retain_delta=True):
    native = ARCHIVE["parse_archive"](data)
    recipe = layout(native)
    pitch = pitch_mm/1000
    require(6.5 <= pitch_mm <= 7 and not isclose(pitch,recipe.original_pitch,rel_tol=0,abs_tol=1e-13),
            "Pitch must be between 6.5 mm and 7 mm and different from the source")
    replacements = {
        HISTORY: retarget_history(native.streams[HISTORY].expanded,pitch,recipe),
        PARTITION: patched_partition(xt,native.streams[PARTITION].expanded,pitch,recipe,retain_delta),
    }
    if recipe.keyword_offsets is not None:
        keywords = native.streams[KEYWORDS].expanded
        first, last = recipe.keyword_offsets
        replacements[KEYWORDS] = keywords[:first] + format(pitch_mm, ".15g").encode("ascii") + keywords[last:]
    return ARCHIVE["rewrite_archive"](native,replacements,relocate=True)


def write(source, xt, pitch_mm, *, retain_delta=True):
    return rewrite(Path(source).read_bytes(), xt, pitch_mm, retain_delta=retain_delta)


if __name__ == "__main__":
    from argparse import ArgumentParser

    parser=ArgumentParser(description=__doc__)
    parser.add_argument("source",type=Path)
    parser.add_argument("target",type=Path)
    parser.add_argument("pitch_mm",type=float)
    parser.add_argument("--xt-reader",type=Path,required=True)
    parser.add_argument("--drop-rollback",action="store_true")
    args=parser.parse_args()
    typed=GRAPH["load_xt"](args.xt_reader)
    result=write(args.source,typed,args.pitch_mm,retain_delta=not args.drop_rollback)
    with args.target.open("xb") as output:
        output.write(result)
    print(sha256(result).hexdigest(),args.target)
