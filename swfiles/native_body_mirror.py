# SPDX-License-Identifier: LGPL-2.1-or-later
"""Retain the editable mirror while changing its origin plane or seed-pad depth."""

from collections import Counter
from functools import lru_cache
from hashlib import sha256
import json
from math import hypot, isfinite
from pathlib import Path
import re
from runpy import run_path
from struct import pack, pack_into, unpack_from
from xml.etree.ElementTree import ParseError
from zlib import compress, decompressobj

from .native_body_position import codecs, near, read_source, require, write_bounds
from .native_named_configuration_records import XML_PART, config_records
from .sldtree.archive import read_names, read_scalars
from .sldtree.body_mirror import LABELS, NORMALS, decode, rewrite as rewrite_history


BASE = "Contents/Config-0"
HEADER = BASE+"-ModelHeader"
HISTORY = BASE+"-ResolvedFeatures"
PARTITION = BASE+"-Partition"
WIDTH, HEIGHT = .030,.020
KEYWORDS = "swXmlContents/KeyWords"
DEPTH_COPIES = ((0,1),(71,1),(397,-1),(421,-1),(559,1),(583,1))
DEPTH_LABEL = re.compile(rb'(<Extrusion id="34" Name="Boss-Extrude1"[^>]*><Dimension Name="D1">)([0-9]+(?:\.[0-9]+)?)(</Dimension>)')
KEEP = (
    "Contents/CMgr", "Contents/CnfgObjs", BASE, HEADER, PARTITION, HISTORY,
    "Contents/Definition", "Contents/eModelLic", "_MO_VERSION_17000/Biography",
    "_MO_VERSION_17000/History", "swXmlContents/Features", "swXmlContents/KeyWords", "Header2",
)
VECTORS = {
    29:("pvec",), 30:("pvec","direction"), 31:("centre","normal","x_axis"),
    50:("pvec","normal","x_axis"), 51:("pvec","axis","x_axis"),
}
COUNTS = {29:8,30:12,31:2,50:6,51:1}
MARKER = "FreeWorksNativeBodyMirrorState"
SOURCE = "FreeWorksNativeBodyMirrorSource"


@lru_cache(maxsize=1)
def container():
    location = Path(__file__).resolve().with_name("native_trial") / "cylinder_core/source-less-native-structure/native-container.py"
    return run_path(str(location))


def bounds(axis, depth):
    lengths = (WIDTH,HEIGHT,depth)
    lower = tuple(-width if index==axis else 0. for index,width in enumerate(lengths))
    half = tuple((high-low)/2 for low,high in zip(lower,lengths,strict=True))
    center = tuple(value+extent for value,extent in zip(lower,half,strict=True))
    return (*center,*lengths,*lower,hypot(*half))


def body_geometry(graph, body, *, counts=COUNTS):
    result = {}
    roles = (("boundary_point",18,"point"),("boundary_curve",16,"curve"),("boundary_surface",14,"surface"))
    for field,owner_kind,back_reference in roles:
        target = graph.value(body,field).target
        while target:
            item = graph.nodes[target]
            owner = graph.nodes[graph.value(item,"owner").target]
            require(target not in result and item.kind in VECTORS and owner.kind==owner_kind
                    and graph.value(owner,back_reference).target==target,
                    "Unbound native mirror geometry")
            belongs = (graph.value(owner,"shell")==graph.value(body,"shell") if owner_kind==14
                       else graph.value(owner,"owner").target==body.identity.target)
            require(belongs,"Native analytic geometry is attached to a different solid")
            result[target] = item
            target = graph.value(item,"next").target
    require(Counter(node.kind for node in result.values())==counts,"Unexpected native analytic geometry roster")
    return result


def matches_seed(graph, nodes, depth, reflected_axis=None):
    for node in nodes.values():
        if node.kind in (31,51):
            allowed = ((.015,),(.010,),(0.,depth))
            if not near(graph.value(node,"radius"),.003):
                return False
        else:
            allowed = ((0.,WIDTH),(0.,HEIGHT),(0.,depth))
        position = graph.value(node,VECTORS[node.kind][0])
        if not all(any(near(-value if index==reflected_axis else value, choice) for choice in candidates)
                   for index,(value,candidates) in enumerate(zip(position,allowed,strict=True))):
            return False
    return True


def transform_partition(xt, graph_codec, payload, before, after, old_depth, new_depth):
    guid = graph_codec["ZLB_GUID"]
    require(len(payload)>=36 and payload[4:20]==guid,"Missing native Body Mirror Parasolid frame")
    length, = unpack_from("<I",payload)
    expanded,packed = unpack_from("<II",payload,20)
    require(length==packed+32 and length+4<=len(payload) and 0<expanded<500_000
            and payload[28+packed:length+4]==bytes(8),"Unexpected native mirror solid framing")
    inflater = decompressobj()
    raw = inflater.decompress(payload[28:28+packed],expanded+1)
    require(inflater.eof and not inflater.unused_data and len(raw)==expanded,"Could not inflate the mirror solids")
    graph = graph_codec["decode"](xt,raw)
    bodies = [node for node in graph.nodes.values() if node.kind==12]
    require(graph.encode(xt)==raw and len(bodies)==2 and sum(node.kind==14 for node in graph.nodes.values())==14,
            "Expected two closed seven-face native mirror solids")
    geometries = [body_geometry(graph,body) for body in bodies]
    require(not (geometries[0].keys() & geometries[1].keys()),"The mirror solids share analytic geometry")
    pairs = [(retained,mirrored) for retained,mirrored in (geometries,geometries[::-1])
             if matches_seed(graph,retained,old_depth) and matches_seed(graph,mirrored,old_depth,before)]
    require(len(pairs)==1,"Expected one retained seed and one native reflected body")
    seed,reflected = pairs[0]
    if old_depth != new_depth:
        for body,sign in ((seed,1),(reflected,-1 if before==2 else 1)):
            for node in body.values():
                position = VECTORS[node.kind][0]
                vector = graph.value(node,position)
                if near(vector[2],sign*old_depth):
                    graph.set_value(node,position,[*vector[:2],sign*new_depth])
    if before!=after:
        for node in reflected.values():
            for field in VECTORS[node.kind]:
                vector = graph.value(node,field)
                require(all(map(isfinite,vector)),"Invalid native analytic vector")
                graph.set_value(node,field,[-value if index in (before,after) else value for index,value in enumerate(vector)])
    require(matches_seed(graph,seed,new_depth) and matches_seed(graph,reflected,new_depth,after),
            "Native mirror data disagrees with the new plane or seed depth")
    output = graph.encode(xt)
    require(graph_codec["decode"](xt,output).nodes==graph.nodes,"Native mirror graph failed typed readback")
    result = compress(output,9)
    return pack("<I",len(result)+32)+guid+pack("<II",len(output),len(result))+result+bytes(8)


def pad_depth(data, names):
    labels = {row.offset:row.value for row in names}
    drives = [row for row in read_scalars(data,names) if row.object_id==29 and labels.get(row.name_offset)=="D1"]
    bounds = [row.offset for row in names if row.object_id in (34,35)]
    require(len(drives)==1 and len(bounds)==2 and bounds[0]<drives[0].offset<bounds[1],
            "Expected the original driving pad depth")
    row = drives[0]
    require(isfinite(row.value) and row.value>0 and all(
        row.offset+delta+8<=bounds[1] and unpack_from("<d",data,row.offset+delta)==(sign*row.value,)
        for delta,sign in DEPTH_COPIES),"The resolved blind pad depth copies disagree")
    return row


def write_depth_index(data, before, after):
    matches = tuple(DEPTH_LABEL.finditer(data))
    require(len(matches)==1 and abs(float(matches[0][2])-before/.0254)<=.005000001,
            "The indexed pad depth disagrees with its editable native scalar")
    depth = matches[0]
    return data[:depth.start(2)]+f"{after/.0254:.2f}".encode("ascii")+data[depth.end(2):]


def recipe(data):
    archive_codec, _graph_codec = codecs()
    archive = archive_codec["parse_archive"](data)
    streams = {name:member.expanded for name,member in archive.streams.items()}
    configs,active,_,files = config_records(streams,XML_PART,"PART",expected_slots=(0,))
    require(configs[active][0]=="Default" and len(files)==1,"Expected one saved native part configuration")
    names = read_names(streams[HISTORY])
    layout = decode(streams[HISTORY],names)
    identities = {row.object_id:row.value for row in names if row.object_id is not None}
    require(layout is not None and identities.get(43)==layout.feature_name and layout.body_id==102
            and [identities.get(key) for key in (26,34,35,42)]==["Sketch1","Boss-Extrude1","Sketch2","Cut-Extrude1"],
            "Expected the measured terminal native MirrorSolid with the original sketch, pad and cut")
    return {name:streams[name] for name in KEEP}, layout, pad_depth(streams[HISTORY],names)


def rewrite(data, xt, axis, depth=None):
    streams,layout,drive = recipe(data)
    depth = drive.value if depth is None else depth
    require(type(axis) is int and 0<=axis<3 and isfinite(depth) and depth>0,
            "Choose a supported origin plane and a positive pad depth")
    require(axis!=layout.axis or depth!=drive.value,"Choose a changed mirror plane or pad depth")
    before,after = bounds(layout.axis,drive.value),bounds(axis,depth)
    history = streams[HISTORY]
    if depth!=drive.value:
        history = bytearray(history)
        for offset,sign in DEPTH_COPIES:
            pack_into("<d",history,drive.offset+offset,sign*depth)
        streams[KEYWORDS] = write_depth_index(streams[KEYWORDS],drive.value,depth)
    streams[HISTORY] = (rewrite_history(history,layout,axis) if axis!=layout.axis else bytes(history))
    written = decode(streams[HISTORY],read_names(streams[HISTORY]))
    require(written is not None and written.axis==axis and written.body_id==layout.body_id,
            "New native MirrorSolid plane failed typed readback")
    streams[BASE] = write_bounds(streams[BASE],range(2390,2440),before,after)
    header = write_bounds(streams[HEADER],(len(streams[HEADER])-160,),before,after)
    streams[HEADER] = streams["Header2"] = header
    archive_codec,graph_codec = codecs()
    streams[PARTITION] = transform_partition(xt,graph_codec,streams[PARTITION],layout.axis,axis,drive.value,depth)
    output = container()["build"](streams)
    inspected = archive_codec["parse_archive"](output)
    require({name:member.expanded for name,member in inspected.streams.items()}==streams,
            "The standalone native Body Mirror archive failed exact readback")
    return output


def signature(body, *, include_depth=False):
    from . import fctree
    from .body_transform import BodyMirror

    tip = body.Tip
    require(isinstance(getattr(tip,"Proxy",None),BodyMirror) and getattr(tip,"BaseFeature",None),
            "Expected the original editable Body Mirror")
    state = fctree.body_data(body)
    state["features"][-1].pop("volume",None)
    if not include_depth:
        for feature in state["features"]:
            if feature["name"]=="Boss-Extrude1" and feature.get("type")=="Pad":
                feature.pop("length",None)
                feature.pop("volume",None)
            if feature["name"]=="Cut-Extrude1" and feature.get("type")=="Pocket":
                feature.pop("volume",None)
    placed = [(feature.Name,feature.Label,feature.TypeId,str(feature.Placement),list(feature.ExpressionEngine))
              for feature in (body,*body.Group)]
    return sha256(json.dumps([state,placed,tip.Name,tip.BaseFeature.Name,bool(tip.Suppressed),body.AllowCompound],
                             sort_keys=True).encode()).hexdigest()


def remember(doc, body, path):
    from .body_transform import BodyMirror

    if not isinstance(getattr(body.Tip,"Proxy",None),BodyMirror):
        return
    try:
        data = read_source(path)
        recipe(data)
        state = signature(body)
    except (AttributeError,KeyError,OSError,TypeError,ValueError,ParseError):
        return
    doc.Meta = {**doc.Meta,MARKER:state,SOURCE:sha256(data).hexdigest()}


def write(doc, body, output):
    import FreeCAD as App
    from . import part
    from .body_transform import matches_result
    from .sw2fc import xt

    baseline = doc.Meta.get(MARKER)
    require(signature(body)==baseline or signature(body,include_depth=True)==baseline,
            "Native Body Mirror Save As can change its origin plane and seed depth only")
    source = read_source(doc.Meta["FreeWorksSource"])
    require(sha256(source).hexdigest()==doc.Meta.get(SOURCE),"The native mirror source changed since opening")
    plane = body.Tip.MirrorPlane
    require(plane in body.Group and plane.TypeId=="PartDesign::Plane" and plane.Label in LABELS,
            "Choose one of the original native origin planes")
    axis = LABELS.index(plane.Label)
    normal = plane.Placement.Rotation.multVec(App.Vector(0,0,1))
    require(plane.Placement.Base.Length<1e-8 and abs(abs(normal.dot(App.Vector(*NORMALS[axis])))-1)<1e-10,
            "The selected native origin plane has a different placement")
    _streams,layout,drive = recipe(source)
    pad = body.Tip.BaseFeature.BaseFeature
    require(pad.TypeId=="PartDesign::Pad" and pad.Label=="Boss-Extrude1", "Expected the original blind seed pad")
    depth = pad.Length.Value/1000
    output.write_bytes(source if layout.axis==axis and drive.value==depth else rewrite(source,xt,axis,depth))
    native = part.reference_shape(part.exact_bodies(str(output),use_bridge=False))
    require(matches_result(body.Shape,native,{"copy":True}),"The written native Body Mirror solids differ from FreeCAD")
