# SPDX-License-Identifier: LGPL-2.1-or-later
"""Authenticate the single-config rigid nested assembly layout from native records."""

from dataclasses import dataclass, field
from hashlib import sha256
from math import isclose, isfinite
from pathlib import Path, PureWindowsPath
from struct import unpack_from

from . import native_mates
from .native_named_configuration_records import NS, XML_ASSEMBLY, XML_PART, require
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.container import read_streams
from .sldtree.keywords import _parse_xml, read_history
from .sldtree.reader import MAX_FILE_SIZE, read_tree


CONFIG = "Contents/Config-0"
HEADER = CONFIG+"-ModelHeader"
HISTORY = CONFIG+"-ResolvedFeatures"
KEYWORDS = "swXmlContents/KeyWords"
IDENTITY = (1,0,0,0, 0,1,0,0, 0,0,1,0, 0,0,0,1)
ASSEMBLY_CLASSES = frozenset("""
    moCommentsFolder_c moFavoriteFolder_c moHistoryFolder_c moSelectionSetFolder_c moSensorFolder_c
    moLiveSectionFolder_c moDocsFolder_c moDetailCabinet_c moNotesAreaFtrFolder_c moInkMarkupFolder_c
    moEqnFolder_c moRefPlane_c moDefaultRefPlnData_c moOriginProfileFeature_c sgSketch sgPointHandle
    moCompRefPlane_c moMateGroup_c
""".split())
PART_FEATURES = (
    ("Front Plane","RefPlane"), ("Top Plane","RefPlane"), ("Right Plane","RefPlane"),
    ("Sketch1","ProfileFeature"), ("Boss-Extrude1","Extrusion"),
)


@dataclass(frozen=True)
class Occurrence:
    leaf: str
    alias: str
    identifier: int
    pose: tuple
    kind: str
    bounds: tuple = field(compare=False)


@dataclass(frozen=True)
class Bundle:
    source: Path
    direct: Occurrence
    nested: Occurrence
    fixed: Occurrence
    moving: Occurrence
    mates: tuple
    fixed_dimensions: tuple
    moving_dimensions: tuple
    pins: dict


def matches(a,b,tolerance=1e-12):
    return len(a)==len(b) and all(isclose(x,y,rel_tol=0,abs_tol=tolerance) for x,y in zip(a,b))


def _archive(path):
    size=path.stat().st_size
    require(0<size<=MAX_FILE_SIZE,"Native archive is outside the supported file size")
    with path.open("rb") as source:
        payload=source.read(MAX_FILE_SIZE+1)
    require(len(payload)==size,"The native archive changed while reading")
    kind, streams=read_streams(payload)
    require(kind=="modern","Expected a current native archive")
    return streams,sha256(payload).hexdigest()


def _leaf(value):
    result=PureWindowsPath(value).name
    require(result and result==result.rstrip(" .") and not any(ch in result for ch in ':/\\<>|"?*'),
            "Invalid native sibling filename")
    return result


def _index(archive,key,kind,leaf):
    xml=_parse_xml(archive[key])
    require(xml.tag==NS+"swSolidWorks" and xml.get("swVersion")=="17000","Expected native version 17000")
    files={node.attrib["id"]:node for node in xml.findall(f"{NS}swHeader/{NS}swFile")}
    models={node.attrib["id"]:node for node in xml.findall(f"{NS}swModelList/{NS}swModel")}
    config,=xml.findall(f"{NS}swConfigurationList/{NS}swConfiguration")
    require(all(config.attrib.get(key)==value for key,value in (
        ("swID","0"),("swName","Default"),("swMostRecentConfiguration","YES"),("swDefeatureConfiguration","NO"))),
        "Expected one active Default configuration")
    top=models[config.attrib["swModelRef"]]
    file=files[top.attrib["swFileRef"]]
    require(file.get("swDocType")==kind and (kind=="PART" or _leaf(file.attrib["swPath"]).casefold()==leaf.casefold())
            and top.get("swConfigurationId")=="0" and top.get("swConfigurationName")=="Default",
            "Native archive identity and active configuration disagree")
    require(b"\xff\xfe\xff\x07D\x00e\x00f\x00a\x00u\x00l\x00t\x00" in archive[HEADER],
            "Indexed native header lost its Default configuration")
    return top,models,files


def _rigid(pose):
    require(len(pose)==16 and all(map(isfinite,pose)) and matches(pose[3::4],(0,0,0,1)),
            "Invalid native occurrence matrix")
    a,b,c=(pose[i:i+3] for i in (0,4,8))
    cross=(a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0])
    require(matches(cross,c) and matches(tuple(sum(x*x for x in row) for row in (a,b,c)),(1,1,1)),
            "Expected a proper rigid native occurrence matrix")


def _children(model,models,files):
    occurrences=[]
    for ref in model.findall(NS+"swReference"):
        target=models[ref.attrib["swModelRef"]]
        file=files[target.attrib["swFileRef"]]
        attrs=ref.attrib
        require(all(attrs.get(key)=="NO" for key in ("swSuppressed","swHidden","swIsVirtualComponent","swFlexible"))
                and attrs.get("swConfigurationId")==target.get("swConfigurationId")=="0"
                and attrs.get("swConfigurationName")==target.get("swConfigurationName")=="Default",
                "Unsupported suppressed, hidden, virtual or configured nested occurrence")
        instance=int(attrs["swReferenceNumber"])
        identifier=int(attrs["swID"])
        require(instance>0 and identifier>0 and not target.get("swAssemblyFeatureEffectedComponents"),
                "Unsupported native occurrence or assembly feature binding")
        pose=tuple(map(float,attrs["swTransform"].split()))
        _rigid(pose)
        bounds=tuple(map(float,target.get("swBoundingBox","").split()))
        require(len(bounds)==6 and all(map(isfinite,bounds)),"Invalid cached occurrence dimensions")
        leaf=_leaf(file.attrib["swPath"])
        alias=f"{attrs['swName']}-{instance}"
        occurrences.append((Occurrence(leaf,alias,identifier,pose,file.attrib["swDocType"],bounds),target))
    require(len({row.identifier for row,_ in occurrences})==len(occurrences)
            and len({row.alias for row,_ in occurrences})==len(occurrences),"Duplicate native occurrence bindings")
    return occurrences


def _binary_components(stream, rows):
    require(read_classes(stream)[0]==(0,"moAssembly_c"),"Missing native assembly configuration")
    for row in rows:
        encoded=row.alias.encode("utf-16-le")
        marker=b"\xff\xfe\xff"+bytes((len(encoded)//2,))+encoded
        require(stream.count(marker)==2,"Native configuration lost its two instance alias bindings")
        end=stream.index(marker)+len(marker)
        require(stream[end+7]==0x40 and unpack_from("<I",stream,end+8)[0]==row.identifier,
                "Native configuration and XML occurrence IDs disagree")
        flags=stream[end+137:end+145]
        if matches(row.pose,IDENTITY):
            require(flags==bytes.fromhex("0500010000000100"),"The native identity occurrence contains a saved pose")
        else:
            expected=tuple(value for index,value in enumerate(row.pose) if index not in (3,7,11))
            require(flags==bytes.fromhex("0500010000000101")
                    and matches(unpack_from("<13d",stream,end+145),expected),
                    "Native configuration and XML occurrence poses disagree")


def _check_assembly(archive,rows):
    require(frozenset(name for _,name in read_classes(archive[HISTORY]))==ASSEMBLY_CLASSES,
            "Assembly feature history extends beyond the measured default folders and planes")
    keyed=read_history({KEYWORDS:archive[KEYWORDS]},[])
    names={(entry["source_id"],entry["name"]) for entry in keyed if entry["xml_tag"]=="Reference"}
    require(names=={(row.identifier,row.alias) for row in rows}
            and all(entry["xml_tag"] in {"Feature","Reference","Sketch"} for entry in keyed),
            "Native Keywords and component index disagree")
    _binary_components(archive[CONFIG], rows)
    for row in rows:
        require(row.leaf.casefold().encode("utf-16-le") in archive[HEADER].lower()
                or row.leaf.encode("utf-16-le") in archive[HEADER],
                "Native ModelHeader lost its linked file binding")


def _part_dimensions(path, archive):
    _index(archive,XML_PART,"PART",path.name)
    require(CONFIG+"-Partition" in archive,"Native linked part geometry is unavailable")
    raw=archive[HISTORY]
    names=read_names(raw)
    labels={row.offset:row.value for row in names}
    values={row.object_id:row for row in read_scalars(raw,names)}
    radius,depth=values[27],values[28]
    require(labels[radius.name_offset]==labels[depth.name_offset]=="D1"
            and all(isfinite(number.value) and number.value>0 for number in (radius,depth)),
            "The linked part lost its two driving dimensions")
    require(all(unpack_from("<d",raw,depth.offset+offset)[0]==depth.value for offset in (71,559,583)),
            "The native blind pad values disagree")
    tree=read_tree(str(path),configuration=0)
    require(tree is not None and tuple((row["name"],row["type"]) for row in tree["features"])==PART_FEATURES
            and not any(row.get("suppressed") for row in tree["features"])
            and tree["features"][-1].get("end")=="blind",
            "Expected one editable native circular sketch and blind pad")
    return radius.value*1000,depth.value*1000


def _radius_binding(radius,occurrences):
    r=radius/1000
    require(all(matches(tuple(row.bounds[index] for index in (0,1,3,4)),(-r,-r,r,r),1e-10)
                for row in occurrences),"Native reference radius and linked part geometry disagree")


def discover(path):
    """Verify both native assembly records and their two local sidecars."""
    root,root_hash=_archive(path)
    top,models,files=_index(root,XML_ASSEMBLY,"ASSEMBLY",path.name)
    (direct,_),(nested,nested_model)=_children(top,models,files)
    require(direct.kind=="PART" and nested.kind=="ASSEMBLY" and matches(direct.pose,IDENTITY),
            "Expected a grounded part followed by one rigid subassembly")
    _check_assembly(root,(direct,nested))
    empty_mates=root[native_mates.MATES_STREAM]
    require(len(empty_mates)==6 and empty_mates[4:]==bytes(2),"The parent has native mates outside this layout")
    inner_path=path.with_name(nested.leaf)
    inner,inner_hash=_archive(inner_path)
    index,inner_models,inner_files=_index(inner,XML_ASSEMBLY,"ASSEMBLY",inner_path.name)
    (fixed,_),(moving,_)=_children(index,inner_models,inner_files)
    inlined=[row for row,_ in _children(nested_model,models,files)]
    require(inlined==[fixed,moving] and fixed.kind==moving.kind=="PART"
            and direct.leaf.casefold()==fixed.leaf.casefold() and matches(fixed.pose,IDENTITY),
            "The nested file and parent disagree on the part identity or placement")
    _check_assembly(inner,(fixed,moving))
    mates=native_mates.decode_plane_mates(inner[native_mates.MATES_STREAM])
    require(mates is not None and {mate.kind for mate in mates}=={"Angle","Coincident"}
            and all(set(mate.components)=={fixed.alias,moving.alias} for mate in mates),
            "Expected the nested origin-plane coincidence and driving angle")
    pins={path.name:root_hash,inner_path.name:inner_hash}
    dimensions=[]
    for component,references in ((fixed,(direct,fixed,inlined[0])),(moving,(moving,inlined[1]))):
        part=path.with_name(component.leaf)
        require(part.suffix.casefold()==".sldprt" and part.name not in pins,"Invalid sibling part roster")
        archive,pins[part.name]=_archive(part)
        values=_part_dimensions(part,archive)
        _radius_binding(values[0],references)
        dimensions.append(values)
    return Bundle(path,direct,nested,fixed,moving,tuple(mates),*dimensions,pins)
