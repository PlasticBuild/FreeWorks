# SPDX-License-Identifier: LGPL-2.1-or-later
"""Edit the terminal free sketch on the measured 400 mm square SOLIDWORKS plate."""
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
from math import isfinite
import re
from struct import pack_into, unpack_from

from .native_body_position import CONFIG, HEADER, HISTORY, KEYWORDS, LIGHTWEIGHT, PARTITION, codecs, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_cylinder_2024_records import _length_format
from .native_loose_polyline import _DISPLAY, _LINE_STYLE, _TOL, _write
from .native_obround_thumbnails import omit_stale_thumbnails
from .native_patterned_pmi import read_hash_rows
from .sldtree.archive import read_classes, read_names, read_scalars
from .sldtree.legacy_markers import _curve_fields, _record_fields, _record_lists


# Both native source generations were cold-reopened with a six-face editable Pad.
# Accept only the untouched recorded partition; this feature never rewrites it.
_PARTITIONS = {
    "cfc521a0567c3dc5030e44d4eeb272a80a47d278cb33e60906eb0da004a0b726",
    "72c3b757e8ded0dfcf3c6b73e32e25027cc6e1653756fb20390a6f742e2f782e",
}


def _stock_partition(data):
    """Verify all active material and rollback bytes after rebasing correlated allocator counters."""
    if sha256(data).hexdigest() in _PARTITIONS:
        return
    from .native_cylinder_2022_parasolid import split_partition
    from .sw2fc import xt

    require(len(data)<65536, "Unexpected spare sketch stock partition size")
    active,tail=split_partition(data)
    rollback,end=split_partition(tail)
    require(not end and len(active)==6273 and len(rollback)==1076,
            "The original spare sketch stock partition layout changed")
    graph=codecs()[1]["decode"](xt,active)
    require(graph.schema_name=="SCH_3501256_35102_13006" and graph.encode(xt)==active,
            "Unrecognized square Pad material schema")
    items=((1,101,"highest_id",6,1),(2,12,"highest_node_id",175,8),
           (4,81,"node_id",169,8),(38,81,"node_id",168,8))
    require(all(i in graph.nodes and graph.nodes[i].kind==kind for i,kind,_,__,___ in items),
            "Unrecognized source Pad topology or attribute owner")
    generation=graph.value(graph.nodes[1],"highest_id")
    require(6<=generation<=0xffff and unpack_from(">I",rollback,106)[0]==generation,
            "The Pad material and rollback generations disagree")
    for i,_,field,baseline,step in items:
        node=graph.nodes[i]
        require(graph.value(node,field)==baseline+step*(generation-6),
                "Original stock material allocation and owned attributes disagree")
        graph.set_value(node,field,baseline)
    rollback=bytearray(rollback)
    pack_into(">I",rollback,106,6)
    require(sha256(graph.encode(xt)).hexdigest()=="2d6c6f793e1488f2047a24cc59d8f7838d8c0a5728304540ecf14094dd4fe499"
            and sha256(rollback).hexdigest()=="68b646995bb858d2467aeb25006b56bc1a77a49ae18a0008d11c029d316eb7d5",
            "The source is outside the measured square Pad and spare sketch family")


def _shape(history):
    names = read_names(history)
    owners = {n.value:n for n in names if n.object_id is not None}
    require(all(label in owners and owners[label].object_id==ident for label,ident in
                (("Sketch1",25),("Boss-Extrude1",35),("Spare guide",37))),
            "Missing source square Pad or spare sketch")
    start=owners["Spare guide"].offset
    require(owners["Sketch1"].offset<owners["Boss-Extrude1"].offset<start==
            max(n.offset for n in owners.values()), "Spare sketch order has changed")
    scalar=read_scalars(history,names,sw_version=17000)
    source={v.object_id:v for v in scalar}
    require(set(source)=={26,27,28,29,30,39} and source[29].value==.4 and
            source[30].value==.003175 and all(source[i].offset<start for i in (26,27,28,29,30)),
            "The original square or thickness is no longer the qualified source")
    driver=source[39]
    d=driver.offset
    cl=dict((v,k) for k,v in read_classes(history))
    require(any(rec.offset==driver.name_offset and rec.value=="D1" for rec in names)
            and cl.get("sgPntPntHorDist")==d-59 and cl.get("moSkDimHandleValG2_c",0)<start
            and driver.linear_axis=="x" and driver.linear_driving
            and unpack_from("<II",history,d+31)==(1,2)
            and tuple(unpack_from("<HHII",history,d+i) for i in (43,55))==
            ((0x80b0,0,0xffffffff,0),(0x80b0,1,0xffffffff,0)),
            "The original spare sketch horizontal dimension or operands changed")
    owned=history[start:]; groups=_record_lists(owned)
    require(len(groups)==1 and len(groups[0].points)==4 and len(groups[0].curves)==3,
            "The spare sketch is no longer an open chain")
    offsets=[]
    for p in groups[0].points:
        f=_record_fields(owned,p)
        require(f is not None and unpack_from("<H",owned,f)[0]==0x1e, "Unexpected spare sketch point")
        offsets.append(start+f+2)
    for i,c in enumerate(groups[0].curves):
        f=_curve_fields(owned,c)
        require(f is not None and unpack_from("<HH",owned,f)==(i,i+1),"Spare sketch topology changed")
    points=tuple(unpack_from("<2d",history,q) for q in offsets)
    require(abs(points[1][0]-points[0][0]-driver.value)<_TOL,"Spare sketch geometry and D1 disagree")
    return d,driver.value,offsets,points


def rewrite_archive(source_bytes, *, points_mm, dimension_mm):
    """Preserve the imported square Pad, its references and entire material/rollback partition."""
    codec,_=codecs(); arch=codec["parse_archive"](source_bytes)
    s={k:m.expanded for k,m in arch.streams.items()}
    require(sum(k.endswith("-ResolvedFeatures") for k in s)==1, "Expected a single spare sketch configuration")
    _stock_partition(s[PARTITION])
    h=bytearray(s[HISTORY]); d,old,offsets,before=_shape(h)
    after=tuple(tuple(q/1000 for q in pair) for pair in points_mm)
    length=dimension_mm/1000
    require(len(after)==4 and all(len(p)==2 and all(isfinite(v) for v in p) for p in after)
            and isfinite(length) and 0<length and abs(after[1][0]-after[0][0]-length)<_TOL
            and all(abs(after[i][1]-before[i][1])<_TOL for i in range(4))
            and 0<after[0][0]<after[1][0]<after[2][0]<after[3][0]<.4
            and all(abs(after[i][0]-before[i][0])<_TOL for i in (2,3)),
            "The spare sketch changed beyond the measured horizontal driver")
    # First edge endpoints move strictly inside the unchanged plate X envelope.
    # Original cap position and the spare sketch's highest Y stay unchanged.
    box=unpack_from("<10d",s[LIGHTWEIGHT],4)
    require(all(abs(x-y)<_TOL for x,y in zip(box[:9],(.2,.0015875,-.2,.4,max(p[1] for p in before),0.,0.,0.,-.4)))
            and s["Header2"]==s[HEADER] and s[HEADER][-160:-80]==s[LIGHTWEIGHT][4:84],
            "The original square Pad extent disagrees with its saved guide")
    for at,p,n in zip(offsets,before,after,strict=True):
        _write(h,at,p,n)
    for at in (0,1202,1226):
        _write(h,d+at,(old,),(length,))
    for j,at in enumerate((984,1008,1032,1056)):
        _write(h,d+at,(*before[j//2],0.),(*after[j//2],0.))
    dl=bytearray(s[_DISPLAY])
    lines=[m.end() for m in re.finditer(re.escape(_LINE_STYLE),dl)]
    require(len(lines)==3 and lines[1]-lines[0]==lines[2]-lines[1]==107, "Unknown spare sketch display roster")
    for i,p in enumerate(lines):
        for j in (0,1):
            _write(dl,p+j*24,(*before[i+j],0.),(*after[i+j],0.))
    db=bytearray(s[PMI]); rows=read_hash_rows(s[PMI])
    matches=[r for _,r in rows if b"D1@Spare guide" in r]
    require(len(rows)==3 and len(matches)==1 and db.count(matches[0])==1, "Unrecognized original PMI owners")
    off=caption_offset(matches[0],b"D1@Spare guide",b"<DIM>",object_id=14)
    require(abs(unpack_from(">d",matches[0],off)[0]-old)<_TOL,"Spare sketch PMI value changed independently")
    pack_into(">d",db,db.index(matches[0])+off,length)
    kw=s[KEYWORDS]; unit,prec=_length_format(s[CONFIG],read_classes(s[CONFIG]))
    mark=rb'<Sketch id="37" Name="Spare guide" Dissectable="true" DissectableRoot="true"><Dimension Name="D1">([.0-9]+)</Dimension></Sketch>'
    matches=list(re.finditer(mark,kw))
    require(len(matches)==1 and unit==.001 and prec==2 and abs(float(matches[0][1])-old/unit)<=.005000001,
            "Spare sketch dimension and index disagree")
    a,b=matches[0].span(1)
    caption=Decimal(str(dimension_mm)).quantize(Decimal(".01"),rounding=ROUND_HALF_UP)
    changes={HISTORY:bytes(h),_DISPLAY:bytes(dl),PMI:bytes(db),
             KEYWORDS:kw[:a]+format(caption.normalize(),"f").encode("ascii")+kw[b:]}
    raw=codec["rewrite_archive"](arch,changes,relocate=True)
    return omit_stale_thumbnails(codec,codec["parse_archive"](raw))


