# SPDX-License-Identifier: LGPL-2.1-or-later
"""Save the upstream depth that drives a measured native Up to Vertex boss."""
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from math import dist, hypot
import re
from struct import error as StructError, pack_into, unpack_from

from . import native_archive_cache
from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, codecs, near, read_source, require, write_bounds
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _EXTRUSIONS, _length_format
from .native_ujoint_bundle import _model_state
from .native_vertex_pad_partition import rewrite_partition
from .part_save_version import format_from_streams
from .sldtree import read_tree
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.vertex_termination import selection, source_features

MARKER = "FreeWorksNativeVertexPad"
STATE = "FreeWorksNativeVertexPadState"


def _bounds(low, selected, other):
    high = other if low else selected
    if low:
        first = (.005,.010,high/2)
        last = (.016,.004,selected/2)
        first_radius = hypot(*first)
        delta = dist(first,last)
        radius = (first_radius + hypot(.004,.004,selected/2) + delta)/2
        centre = tuple(a+(b-a)*(radius-first_radius)/delta for a,b in zip(first,last))
    else:
        centre = (.010,.010,high/2)
        radius = hypot(*centre)
    return (*centre,.020,.020,high,0.,0.,0.,radius)


def _history(data, pads, low, version, old, new):
    output=bytearray(data)
    names=read_names(data)
    owners={r.value:r for r in names if r.object_id is not None}
    classes=read_classes(data)
    scalar_name="Boss-Extrude1" if low else "Boss-Extrude2"
    next_sketch="Sketch2" if low else "Sketch3"
    start,stop=owners[scalar_name].offset,owners[next_sketch].offset
    field,=[s for s in read_scalars(data,names,sw_version=version) if start<s.offset<stop]
    require(field.object_id==(29 if low else 39) and near(field.value,old),"Wrong native upstream Pad driver")
    for offset in _EXTRUSIONS["Front Plane",False].positive_depth:
        at=field.offset+offset
        require(near(unpack_from("<d",data,at)[0],old),"Unexpected Pad driving value cache")
        pack_into("<d",output,at,new)
    marker=int(pads[-1]["vertex_ref"].rsplit(":",1)[1])
    selectors,point,xyz=selection(data,marker)
    info=pads[-1]["selected_vertex"]
    require(info["faces"]==[list(x) for x in selectors] and near(xyz[2],old),"Wrong selected native point")
    second=point+(82 if version==14000 else 86)
    extra=b"" if version==14000 else b"\xff"*4
    prefix=b"\xb0\x36"+bytes(14)+extra
    require(data[second-len(prefix):second]==prefix and unpack_from("<3d",data,second)==xyz and
            data[second+24:second+30]==b"\x01\0\0\x01\0\0", "Unrecognized second native point cache")
    for at in (point,second):
        pack_into("<d",output,at+16,new)
    if low:
        # Sketch2 retains the first Pad's outer endpoint at (10,20,z) mm.
        at,=[at+141 for at,k in classes if k=="moVertexRef_c" and owners["Sketch2"].offset<at<owners["Boss-Extrude2"].offset]
        require(data[at-12:at]==b"\xb0\x36"+bytes(6)+b"\x01"+bytes(3) and
                all(near(a,b) for a,b in zip(unpack_from("<3d",data,at),(.01,.02,old))), "Unexpected early sketch vertex")
        pack_into("<d",output,at+16,new)
    else:
        for name,rel,expected in (("Top Plane",524,(.01,0.,old/2)),("Right Plane",528,(0.,.01,old/2))):
            at=owners[name].offset+rel
            require(data[at-3:at]==b"\xff\xff\0" and all(near(a,b) for a,b in zip(unpack_from("<3d",data,at),expected)),
                    "Unexpected projected reference plane centre")
            pack_into("<d",output,at+16,new/2)
    return bytes(output)


def changes(archive,pads,new):
    info=pads[-1]["selected_vertex"]
    low=info["driving_pad"]==pads[0]["name"]
    driver=pads[0 if low else 1]
    old=driver["depth"]/1000
    other=pads[1 if low else 0]["depth"]/1000
    streams={k:v.expanded for k,v in archive.streams.items()}
    version=format_from_streams(streams)
    require(version in (14000,17000) and (PMI in streams)==(version==17000) and
            sum(k.endswith("-ResolvedFeatures") for k in streams)==1,"Unknown vertex configuration")
    require(streams[HEADER]==streams["Header2"],"Model-header copies differ")
    before,after=_bounds(low,old,other),_bounds(low,new,other)
    cfg=streams[CONFIG];classes=read_classes(cfg)
    header=streams[HEADER];header=write_bounds(header,[len(header)-(124 if version==14000 else 160)],before,after)
    config_pos=[at+52 for at,k in classes if k=="moTransRefPlaneData_c"]
    name=driver["name"].encode()
    obj=b"34" if low else b"44"
    prefix=rb'(<Extrusion id="'+obj+rb'" Name="'+re.escape(name)+rb'"[^>]*><Dimension Name="D1">)'
    hits=list(re.finditer(prefix+rb'([0-9.]+)(</Dimension></Extrusion>)',streams[KEYWORDS]))
    unit,places=_length_format(cfg,classes); step=Decimal(1).scaleb(-places)
    require(len(hits)==1 and abs(float(hits[0][2])-old/unit)<=float(step)/2+1e-12,"Wrong native upstream depth caption")
    first,last=hits[0].span(2); caption=Decimal(str(new/unit)).quantize(step,rounding=ROUND_HALF_UP)
    result={HISTORY:_history(streams[HISTORY],pads,low,version,old,new),
            PARTITION:rewrite_partition(streams[PARTITION],low=low,before=old,after=new,other=other),
            HEADER:header,"Header2":header,CONFIG:write_bounds(cfg,config_pos,before,after),
            LIGHTWEIGHT:write_bounds(streams[LIGHTWEIGHT],[4],before,after),
            KEYWORDS:streams[KEYWORDS][:first]+format(caption.normalize(),"f").encode()+streams[KEYWORDS][last:]}
    if version==17000:
        pmi=bytearray(streams[PMI]); at=caption_offset(pmi,b"D1@"+name,b"<DIM>",dimension_type=1)
        require(near(unpack_from(">d",pmi,at)[0],old),"Unexpected annotation value")
        pack_into(">d",pmi,at,new);result[PMI]=bytes(pmi)
    return result


def state(doc, body, pads):
    features=[o for o in body.Group if o.TypeId=="PartDesign::Pad"]
    require([o.Label for o in features]==[f["name"] for f in pads] and body.Tip==features[-1],
            "Only the three original Pads are supported")
    selected=pads[-1]["selected_vertex"]
    driver,=[o for o in features if o.Label==selected["driving_pad"]]
    allowed={o.Name:{"Shape"} for o in doc.Objects if o.TypeId in ("PartDesign::Plane","Sketcher::SketchObject","PartDesign::Body")}
    for feature in features:
        allowed[feature.Name]={"Shape","AddSubShape"}
    allowed[driver.Name].add("Length")
    allowed[features[-1].Name].add("Length")
    # A driven Length is a derived value; the expression that selects its actual vertex remains fingerprinted.
    return driver,_model_state(doc,editable_properties=allowed,stable_body_link=True,stable_planar_attacher=True)


def remember(doc,body,path,tree):
    pads=source_features(tree)
    if not pads or "selected_vertex" not in pads[-1]:
        return
    try:
        raw=read_source(path)
        driver,fingerprint=state(doc,body,pads)
        changes(codecs()[0]["parse_archive"](raw),pads,driver.Length.Value/1000)
    except (ValueError,KeyError,IndexError,TypeError,OSError,StructError):
        return
    doc.Meta={**doc.Meta,MARKER:sha256(raw).hexdigest(),STATE:fingerprint}


def write(doc,body,source,target):
    raw=read_source(source)
    tree=read_tree(str(source));pads=source_features(tree)
    require(pads and "selected_vertex" in pads[-1],"The original vertex-selected boss is unavailable")
    driver,fingerprint=state(doc,body,pads)
    require(sha256(raw).hexdigest()==doc.Meta[MARKER] and fingerprint==doc.Meta[STATE],
            "Only the original Pad driving the selected vertex may be edited")
    new=driver.Length.Value/1000
    require(near(body.Tip.Length.Value/1000,new),"Vertex-driven pad length does not follow its driver")
    native=codecs()[0];archive=native["parse_archive"](raw)
    if near(new,pads[-1]["selected_vertex"]["point_mm"][2]/1000):
        output=raw
    else:
        updated=native["rewrite_archive"](archive,changes(archive,pads,new),relocate=True)
        output=native_archive_cache.omit_display(native,native["parse_archive"](updated))
    with target.open("xb") as handle:handle.write(output)
    after=source_features(read_tree(str(target)))
    require(after and after[-1].get("selected_vertex",{}).get("faces")==pads[-1]["selected_vertex"]["faces"]
            and near(after[-1]["selected_vertex"]["point_mm"][2]/1000,new),"Edited native vertex selection did not recover")
    from .sw2fc.convert import convert
    solids=[shape for _,shape,_ in convert(str(target),verbose=False)[0]]
    current=body.Shape.Solids
    require(len(solids)==len(current)==2 and body.Shape.isValid() and all(
            sum(s.isValid() and c.cut(s).Volume+s.cut(c).Volume<1e-7 for s in solids)==1 for c in current),
            "The saved native two-body solid disagrees with the editable feature tree")
    require(raw==read_source(source),"Source changed during export")
    return sha256(output).hexdigest()
