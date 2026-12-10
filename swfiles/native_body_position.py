# SPDX-License-Identifier: LGPL-2.1-or-later
"""Preserve the editable native history when translating the measured body shapes."""

from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
from math import hypot, isclose, isfinite
from pathlib import Path
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import ParseError
from zlib import compress, decompressobj

from .body_transform import MoveCopyBody, matches_result
from .native_named_configuration_records import XML_PART, config_records
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.body_operations import _translation
from .sldtree.reader import MAX_FILE_SIZE


MARKER = "FreeWorksNativeBodyPositionState"
SOURCE = "FreeWorksNativeBodyPositionSource"
CONFIG = "Contents/Config-0"
HISTORY = CONFIG + "-ResolvedFeatures"
HEADER = CONFIG + "-ModelHeader"
LIGHTWEIGHT = CONFIG + "-LWDATA"
PARTITION = CONFIG + "-Partition"
KEYWORDS = "swXmlContents/KeyWords"
SEED = (.03, .02, .012)
POINTS = {29: ("pvec", 8), 30: ("pvec", 12), 31: ("centre", 2),
          50: ("pvec", 6), 51: ("pvec", 1)}
DIMENSION_INDEX = re.compile(rb'(<Dimension Name="D([123])">)([0-9]+(?:\.[0-9]+)?)(</Dimension>)')


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def near(a, b):
    return isclose(a, b, abs_tol=2e-13, rel_tol=0)


@lru_cache(maxsize=1)
def codecs():
    library = Path(__file__).resolve().with_name("native_trial")
    return (run_path(str(library / "standalone-feature-writer.py")),
            run_path(str(library / "parasolid-13006-graph.py")))


def read_source(path):
    with Path(path).open("rb") as stream:
        data = stream.read(MAX_FILE_SIZE + 1)
    require(0 < len(data) <= MAX_FILE_SIZE, "The native part exceeds the supported size")
    return data


def recipe(archive):
    expanded = {name: member.expanded for name, member in archive.streams.items()}
    configs, _, _, files = config_records(expanded, XML_PART, "PART", expected_slots=(0,))
    require(configs[0][0] == "Default" and len(files) == 1, "Expected a single Default native part")
    history = expanded[HISTORY]
    classes = read_classes(history)
    offsets = [offset for offset, kind in classes if kind == "moMoveCopyBodyData_c"]
    require(len(offsets) == 1, "Expected one typed native Move/Copy Body definition")
    start = offsets[0]
    mode = _translation(history, start)
    names = read_names(history)
    objects = {row.object_id: row.value for row in names if row.object_id is not None}
    require(mode is not None and [objects.get(i) for i in (26,34,35,42)] ==
            ["Sketch1","Boss-Extrude1","Sketch2","Cut-Extrude1"] and objects.get(46) in ("Control-move","Control-copy"),
            "Expected the measured editable pad, cut and terminal Move/Copy")
    copy = mode["copy"]
    label = objects[46]
    require(copy == (label == "Control-copy"), "The native copy state disagrees with the measured feature")
    old = unpack_from("<3d", history, start + 403)
    require(supported_vector(old), "The source translation is outside the supported fixture geometry")
    labels = {row.offset: row.value for row in names}
    named = read_scalars(history,names)
    axes = []
    for index,value in enumerate(old,1):
        candidates = [scalar for scalar in named if scalar.name_offset > start + 531
                      and labels.get(scalar.name_offset) == f"D{index}"]
        require(len(candidates) == 1 and candidates[0].value == value, "Unmatched editable native translation scalar")
        offset = candidates[0].offset
        require(unpack_from("<d",history,offset+583)[0] == value,"The persistent translation record disagrees")
        axes.append(offset)
    return expanded, old, copy, label, start, axes


def supported_vector(vector):
    return all(map(isfinite,vector)) and .035 <= vector[0] <= .090 and 0 < vector[1] <= .03 and 0 < vector[2] <= .03


def envelope(vector, copy):
    lower = (0.,0.,0.) if copy else vector
    upper = tuple(x + size for x,size in zip(vector,SEED,strict=True))
    half = tuple((hi-lo)/2 for lo,hi in zip(lower,upper))
    center = tuple((hi+lo)/2 for lo,hi in zip(lower,upper))
    return (*center,*upper,*lower,hypot(*half))


def write_bounds(payload, locations, before, after):
    found = [offset for offset in locations
             if all(near(x,y) for x,y in zip(unpack_from("<10d",payload,offset),before,strict=True))]
    require(len(found) == 1, "Expected one source bounds record with the measured native extents")
    offset = found[0]
    result = bytearray(payload)
    for index,(old,new) in enumerate(zip(before,after,strict=True)):
        if not near(old,new):
            pack_into("<d",result,offset+8*index,new)
    return bytes(result)


def write_keyword_index(payload, label, old, new, *, identifier=46):
    anchor = f'<Feature id="{identifier}" Name="{label}" Type="Body-Move/Copy">'.encode()
    require(payload.count(anchor) == 1, "The native keyword index lost the original body operation")
    start = payload.index(anchor)+len(anchor)
    end = payload.index(b"</Feature>",start)
    block = payload[start:end]
    fields = list(DIMENSION_INDEX.finditer(block))
    require(len(fields)==3 and {int(field[2]) for field in fields}=={1,2,3},
            "Expected three indexed native translation dimensions")
    for field in fields:
        axis = int(field[2])-1
        require(abs(float(field[3]) - old[axis]/.0254) <= .005000001, "The indexed translation value disagrees")
    replaced = DIMENSION_INDEX.sub(lambda field: field[1] + f"{new[int(field[2])-1]/.0254:.2f}".encode()
                                   + field[4],block)
    return payload[:start]+replaced+payload[end:]


def write_partition(xt, archive_graph, payload, old, new, copy):
    guid = archive_graph["ZLB_GUID"]
    require(len(payload)>=36 and payload[4:20]==guid, "Missing native Parasolid frame")
    frame, = unpack_from("<I",payload)
    expanded,packed = unpack_from("<II",payload,20)
    require(frame==packed+32 and frame+4<=len(payload) and 0<expanded<500_000
            and payload[28+packed:frame+4]==bytes(8), "Unexpected native solid framing")
    inflater = decompressobj()
    raw = inflater.decompress(payload[28:28+packed],expanded+1)
    require(inflater.eof and not inflater.unused_data and len(raw)==expanded, "Could not inflate exact native solid")
    graph = archive_graph["decode"](xt,raw)
    mult = 2 if copy else 1
    require(graph.encode(xt)==raw and sum(node.kind==12 for node in graph.nodes.values())==mult
            and sum(node.kind==14 for node in graph.nodes.values())==7*mult, "Native body topology differs from the measured part")
    shift = tuple(b-a for a,b in zip(old,new))
    positions = Counter()
    for node in graph.nodes.values():
        if node.kind not in POINTS:
            continue
        field,_ = POINTS[node.kind]
        xyz = graph.value(node,field)
        moved = not copy or xyz[0]>=old[0]-2e-13
        seed = tuple(x-y for x,y in zip(xyz,old)) if moved else xyz
        circle = node.kind in (31,51)
        expected_x = (.015,) if circle else (0.,SEED[0])
        expected_y = (.010,) if circle else (0.,SEED[1])
        require(all(any(near(x,candidate) for candidate in allowed)
                    for x,allowed in zip(seed,(expected_x, expected_y, (0.,SEED[2]))))
                and (not circle or near(graph.value(node,"radius"),.003)), "Unmeasured native point in Move/Copy geometry")
        positions[node.kind,moved] += 1
        if moved:
            graph.set_value(node,field,[x+offset for x,offset in zip(xyz,shift)])
    require(all(positions[kind,True]==count and positions[kind,False]==(count if copy else 0)
                for kind,(_,count) in POINTS.items()), "Native translated and retained solid inventories disagree")
    raw = graph.encode(xt)
    require(archive_graph["decode"](xt,raw).nodes==graph.nodes, "Edited Parasolid graph failed typed readback")
    result = compress(raw,9)
    return pack("<I",len(result)+32)+guid+pack("<II",len(raw),len(result))+result+bytes(8)


def rewrite(data, xt, coordinates_mm):
    archive_codec, graph_codec = codecs()
    archive = archive_codec["parse_archive"](data)
    streams, old, copy, label, start, axes = recipe(archive)
    new = tuple(value/1000 for value in coordinates_mm)
    require(len(new)==3 and supported_vector(new) and new!=old, "Choose a different supported XYZ translation")
    history = bytearray(streams[HISTORY])
    for relative in (403,495):
        pack_into("<3d",history,start+relative,*new)
    for offset,value in zip(axes,new,strict=True):
        pack_into("<d",history,offset,value)
        pack_into("<d",history,offset+583,value)
    before,after = envelope(old,copy),envelope(new,copy)
    header = write_bounds(streams[HEADER],(len(streams[HEADER])-160,),before,after)
    return archive_codec["rewrite_archive"](archive,{
        HISTORY: bytes(history),
        HEADER: header,
        "Header2": header,
        CONFIG: write_bounds(streams[CONFIG],range(2390,2450),before,after),
        LIGHTWEIGHT: write_bounds(streams[LIGHTWEIGHT],(4,),before,after),
        PARTITION: write_partition(xt,graph_codec,streams[PARTITION],old,new,copy),
        KEYWORDS: write_keyword_index(streams[KEYWORDS],label,old,new),
    },relocate=True)


def signature(body, *, include_depth=True):
    from . import fctree

    tip = body.Tip
    require(tip is not None and isinstance(getattr(tip,"Proxy",None),MoveCopyBody),
            "Expected the original editable Move/Copy Body")
    data = fctree.body_data(body)
    placed = [(obj.Name,obj.Label,obj.TypeId,str(obj.Placement),list(obj.ExpressionEngine))
              for obj in (body,*body.Group)]
    values = {"body":data,"placements":placed,"tip":tip.Name,"seed":tip.BaseFeature.Name,
              "copy":bool(tip.KeepOriginal)}
    # Feature export may add numeric results for an unsupported terminal proxy.
    values["body"]["features"][-1].pop("volume",None)
    if not include_depth:
        cut = tip.BaseFeature
        pad = cut.BaseFeature
        seen = {feature["name"]: feature for feature in data["features"]}
        require(cut.TypeId == "PartDesign::Pocket" and pad.TypeId == "PartDesign::Pad"
                and seen[cut.Label].get("type") == "Pocket" and seen[pad.Label].get("type") == "Pad",
                "Expected the original driving Pad and through Cut")
        seen[pad.Label].pop("length", None)
        seen[pad.Label].pop("volume", None)
        seen[cut.Label].pop("volume", None)
    return sha256(json.dumps(values,sort_keys=True).encode()).hexdigest()


def remember(doc, body, path):
    if not isinstance(getattr(body.Tip,"Proxy",None),MoveCopyBody):
        return
    try:
        data = read_source(path)
        recipe(codecs()[0]["parse_archive"](data))
        state = signature(body)
    except (AttributeError,KeyError,OSError,TypeError,ValueError,ParseError):
        return
    doc.Meta = {**doc.Meta,MARKER:state,SOURCE:sha256(data).hexdigest()}


def write(doc, body, target):
    from . import part
    from .sw2fc import xt

    require(signature(body)==doc.Meta.get(MARKER), "Native Move/Copy Save As can only change its original translation")
    data = read_source(doc.Meta["FreeWorksSource"])
    require(sha256(data).hexdigest()==doc.Meta.get(SOURCE), "The native source changed since Open")
    vector = tuple(body.Tip.Translation)
    target.write_bytes(rewrite(data,xt,vector))
    native = part.reference_shape(part.exact_bodies(str(target),use_bridge=False))
    require(matches_result(body.Shape,native,{"copy":bool(body.Tip.KeepOriginal)}), "Native written solid differs from FreeCAD")
