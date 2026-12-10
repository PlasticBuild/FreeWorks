# SPDX-License-Identifier: LGPL-2.1-or-later
"""Rewrite the published and semantic dimension values of the two qualified sketches."""
from decimal import Decimal, ROUND_HALF_UP
from math import isclose
from re import escape, finditer, subn
from struct import pack_into,unpack_from
from xml.etree.ElementTree import fromstring
from .native_body_position import require
from .native_counterbore_pmi import caption_offset
from .native_cylinder_2024_records import _length_format
from .native_grid_labels import _xml
from .sldtree.archive import read_classes,read_names,read_scalars

def rewrite_annotations(history,config,index,pmi,before_mm,after_mm):
    names=read_names(history)
    scalar_names={n.offset:n.value for n in names}
    by_object={n.object_id:n.value for n in names}
    params={row.object_id:scalar_names[row.name_offset] for row in read_scalars(history,names,sw_version=17000)}
    tree=fromstring(index[index.index(b"<?xml"):])
    unit,places=_length_format(config,read_classes(config))
    quantum=Decimal(1).scaleb(-places)
    result=bytearray(pmi)

    for position,(sk,dimids) in enumerate(((26,(27,28)),(35,(36,37)))):
        owner=by_object[sk]
        node,=[o for o in tree if o.tag=="Sketch" and o.get("id")==str(sk) and o.get("Name")==owner]
        pat=rb'<Sketch\b[^>]*\bid="'+str(sk).encode()+rb'"[^>]*>[^<]*(?:<Dimension[^>]*>[^<]*</Dimension>)*</Sketch>'
        elem,=finditer(pat,index)
        text=elem.group()
        for j,dimid in enumerate(dimids,2*position):
            label=params[dimid];b=before_mm[j]/1000;a=after_mm[j]/1000
            dim,=[d for d in node if d.tag=="Dimension" and d.get("Name")==label]
            require(abs(float(dim.text)-b/unit)<=float(quantum)/2+1e-12,"Sketch display differs from stored size")
            at=caption_offset(pmi,(label+"@"+owner).encode(),b"<DIM>",dimension_type=0,object_id=10+j)
            require(isclose(unpack_from(">d",pmi,at)[0],b,rel_tol=0,abs_tol=1e-14),"Sketch annotation differs from driving size")
            if b!=a:
                pack_into(">d",result,at,a)
                display=format(Decimal(str(a/unit)).quantize(quantum,rounding=ROUND_HALF_UP).normalize(),"f").encode()
                tag=rb'(<Dimension Name="'+escape(_xml(label))+rb'">)([^<]*)(</Dimension>)'
                text,count=subn(tag,lambda m:m[1]+display+m[3],text)
                require(count==1,"Sketch dimension missing from the native index")
        index=index[:elem.start()]+text+index[elem.end():]
    return index,bytes(result)
