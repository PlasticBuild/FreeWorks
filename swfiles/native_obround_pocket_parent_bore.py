# SPDX-License-Identifier: LGPL-2.1-or-later
"""Update the original sketch bore and the Pocket's attached top-face record."""
from math import dist, isclose
from struct import pack_into, unpack_from

from .native_body_position import CONFIG, HISTORY, KEYWORDS, require
from .native_counterbore_pmi import PMI, caption_offset
from .native_obround_bore_records import rewrite_history as resize_circle
from .native_obround_bore_save import diameter_keywords
from .native_obround_hole_position import inside_straight_sides, inspect_history, resize_positioned_leader
from .native_obround_hole_position import rewrite_history as move_circle
from .native_obround_pocket_annotations import localize_pmi
from .native_obround_pocket_parent import _embedded_face
from .sldtree.archive import read_names, read_scalars
from .sldtree.obround_pocket_support import _face_owner, cut_timestamp


def rewrite_stock_profile(history, *, old_center_m, old_diameter_m, new_center_m, new_diameter_m,
                          pattern_followers=0):
    """Update the original sketch and bound top face in its four-feature prefix."""
    options=dict(attached_pocket=True,pattern_followers=pattern_followers)
    names=read_names(history)
    owners=[n for n in names if n.object_id is not None]
    rows=[s for s in read_scalars(history,names,sw_version=17000) if not s.retired]
    require([n.object_id for n in owners[-4:]]==[26,35,36,44] and
            [s.object_id for s in rows]==[28,29,27,30,37,39],"Unrecognized obround and face-mounted Pocket")
    sketch,pad,profile,cut=owners[-4:]
    bore,length=rows[1],rows[3]
    require(sketch.offset<bore.name_offset<pad.offset<length.offset<profile.offset<rows[4].offset<cut.offset and
            isclose(bore.value,old_diameter_m,rel_tol=0,abs_tol=2e-14),"The original hole dimension changed")
    diameter=bore.value
    label=next(n.value for n in names if n.offset==bore.name_offset)
    source=history[:profile.offset]
    before=inspect_history(source,sketch.value,pad.value,label,diameter,**options).center
    require(dist(before,old_center_m)<2e-14,"The original hole center changed")
    after=tuple(new_center_m)
    inside_straight_sides(after,new_diameter_m)
    _face_owner(history[profile.offset:cut.offset],length.value,4*pattern_followers)
    cut_timestamp(history[cut.offset:],4*pattern_followers)
    moved=dist(before,after)>1e-15
    resized=not isclose(diameter,new_diameter_m,rel_tol=0,abs_tol=1e-15)
    if not (moved or resized):
        return history,sketch.value,label,diameter,False
    if not moved:
        after=before
    if not resized:
        new_diameter_m=diameter
    def move(data,current):
        return move_circle(data,sketch.value,pad.value,label,current,before,after,**options)
    if moved and new_diameter_m>=diameter:
        source=move(source,diameter)
    if resized:
        source=resize_circle(source,sketch.value,pad.value,label,diameter,new_diameter_m,**options)
        if moved and new_diameter_m>diameter:
            source=resize_positioned_leader(source,sketch.value,pad.value,label,diameter,new_diameter_m,**options)
    if moved and new_diameter_m<diameter:
        source=move(source,new_diameter_m)
    require(len(source)==profile.offset,"The edited original sketch changed its native record layout")
    radius=new_diameter_m/2 if resized else None
    if pattern_followers:
        circle=inspect_history(source,sketch.value,pad.value,label,new_diameter_m,**options)
        radius=dist(circle.center,circle.radial)
    changed=_embedded_face(source+history[profile.offset:],profile.offset,cut.offset,length.value,length.value,
                           before,diameter/2,pad.value,pad.value,new_bore=(after,radius))
    return changed,sketch.value,label,diameter,resized


def edit_parent_bore(streams, *, old_center_m, old_diameter_m, new_center_m, new_diameter_m):
    """Return changed modeling records, in metres. The caller separately regenerates material and rollback."""
    from .native_obround_pocket_records import _config
    history=streams[HISTORY]
    changed,sketch,label,diameter,resized=rewrite_stock_profile(history,old_center_m=old_center_m,
        old_diameter_m=old_diameter_m,new_center_m=new_center_m,new_diameter_m=new_diameter_m)
    if changed==history:
        return {}
    result={HISTORY:changed}
    if resized:
        stem,_,_=_config(streams[CONFIG])
        pmi=bytearray(localize_pmi(streams[PMI],stem))
        at=caption_offset(pmi,(label+"@"+sketch).encode(),b"<MOD-DIAM><DIM>",b"Diameter",
                          object_id=12,reference_owner=b"<objID=12>")
        require(unpack_from(">d",pmi,at)[0]==diameter,"The original bore's semantic dimension changed")
        pack_into(">d",pmi,at,new_diameter_m)
        result[PMI]=bytes(pmi)
        result[KEYWORDS]=diameter_keywords(streams[KEYWORDS],streams[CONFIG],sketch,label,diameter,new_diameter_m)
    return result
