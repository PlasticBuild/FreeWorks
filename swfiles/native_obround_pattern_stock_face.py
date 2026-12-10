# SPDX-License-Identifier: LGPL-2.1-or-later
"""The distinct Parasolid face stored inside the top-supported blind Pocket sketch."""
from hashlib import sha256
from struct import pack

from .native_body_position import codecs, require
from .native_corner_pattern_pitch_geometry import _decoded
from .native_mirror_body_names import set_active_name
from .native_obround_pattern_stock_outline import _near, _outline, _profile_fields
from .native_obround_pocket_parent import _FACE_WITNESS, _STOCK_NAME
from .sw2fc import xt


# Persistent IDs in the embedded surface differ from the corresponding stock body.
_SUPPORTS = {(50,3): (50,3), (29,40): (29,32), (29,37): (29,29), (29,34): (29,26), (29,31): (29,23),
             (30,15): (30,11), (30,23): (30,19), (31,11): (31,7), (31,19): (31,15)}
_ORIGINAL = ((0.,-.005),(.020,-.005),(.020,0.),(.020,.005),(0.,.005),(0.,0.))


def _material(partition):
    g,_,_ = _decoded(partition)
    return {(n.kind,g.value(n,"node_id")):(g,n) for n in g.nodes.values() if n.kind in (29,30,31,50)}


def rewrite_selected_face(raw, *, before_points_m, after_points_m, pad_name=None, height_m=None,
                          bore_center_m=None, bore_radius_m=None, source_partition=None, result_partition=None):
    """Change the attached face boundary with its original name, hole, support and topology intact."""
    require((source_partition is None)==(result_partition is None),
            "Provide both the source and resulting stocks when joining the attached face")
    require((bore_center_m is None)==(bore_radius_m is None), "Provide both the original bore center and radius")
    before,after = _outline(before_points_m),_outline(after_points_m)
    decode = codecs()[1]["decode"]
    g = decode(xt,raw)
    require(g.encode(xt)==raw,"Unknown encoding for the native attached face")
    nodes = {(n.kind,g.value(n,"node_id")):n for n in g.nodes.values() if n.kind in (29,30,31,50)}
    require(nodes.keys()==_SUPPORTS.keys()|{(31,49)}, "The original stock face boundary has other supports")
    height = g.value(nodes[50,3],"pvec")[2]
    require(height_m is None or abs(height-height_m)<2e-12, "The attached face belongs to another stock level")
    bore = nodes[31,49]
    if bore_center_m is not None:
        require(_near(g.value(bore,"centre"),[*bore_center_m,height]) and
                _near(g.value(bore,"radius"),bore_radius_m), "The attached face has another original bore")
    fields = {}
    for source,key in _SUPPORTS.items():
        node = nodes[source]
        prop = "centre" if node.kind==31 else "pvec"
        coord=g.value(node,prop)
        require(coord[2]==height,"An attached profile entity lies off the native top face")
        fields[key]={prop:coord}
    require(g.value(bore,"centre")[2]==height and height>0,"Unexpected native support height")
    old = _profile_fields(fields,before,height,0.,{})
    new = _profile_fields(fields,after,height,0.,{})
    neutral = _profile_fields(fields,_outline(_ORIGINAL),.008,0.,{})
    if source_partition is not None:
        src,dst=_material(source_partition),_material(result_partition)
        for (key,prop) in old:
            gs,source=src[key]
            gt,result=dst[key]
            before_value,after_value=gs.value(source,prop),gt.value(result,prop)
            require(_near(before_value,old[key,prop]) and _near(after_value,new[key,prop]),
                    "The Stock Pad's geometry differs from the attached face's solved sketch")
            old[key,prop],new[key,prop]=before_value,after_value
    canonical=decode(xt,raw)
    labels=[n for n in g.nodes.values() if n.kind==98]
    require(len(labels)==1,"The attached stock face has multiple or missing body names")
    label=labels[0]
    values=g.value(label,"values")
    owner=pack(f">{len(values)}h",*values).decode("utf-16-be")
    require(pad_name is None or owner==pad_name, "The attached top face belongs to a different Pad")
    set_active_name(canonical,label.identity.target,expected=owner,name=_STOCK_NAME)
    for source,key in _SUPPORTS.items():
        node=nodes[source]
        for prop in ("pvec","centre","radius","direction"):
            if (key,prop) not in old:
                continue
            current=g.value(node,prop)
            require(_near(current,old[key,prop]),"The attached native face no longer matches its original sketch")
            target=new[key,prop]
            if old[key,prop]!=target:
                g.set_value(node,prop,target)
            canonical_value=neutral[key,prop]
            if prop in ("pvec","centre"):
                canonical_value=[*canonical_value[:2],.008]
            canonical.set_value(canonical.nodes[node.identity.target],prop,canonical_value)
    original_hole=canonical.nodes[bore.identity.target]
    canonical.set_value(original_hole,"centre",[.01,0.,.008])
    canonical.set_value(original_hole,"radius",.0025)
    require(sha256(canonical.encode(xt)).hexdigest()==_FACE_WITNESS,
            "The embedded top face has unknown ownership, shape topology or nongeometric fields")
    return g.encode(xt)
